"""Which sessions the plugin's hooks act in: the session marker, the watch, seat candidacy and the SessionStart flow.

A session is *marked* when `<data dir>/active/<session id>` exists: the orchestrator's own session (`orch-boot`), a
seat's session (recognised at its start, or marked by `orch-check-in` or `orch-mark`). A session that may be a seat
but is not yet known to be one is *watched*: `<data dir>/watch/<session id>/` holds one entry per records folder
(origin) whose roster row could be its own. A self re-seat's predecessor, unmarked by its successor's `orch-boot`, keeps
only `<data dir>/held/<session id>`, which the PreCompact hold alone reads (`hand_over`). `hooks/gate.sh` tests only for
these paths, so a plain session starts no python per hook event. See docs/design.md § Which sessions the hooks act in.

Nothing here parses arguments or exits: the bins and hooks do that.
"""
from __future__ import annotations

import collections
import errno
import glob
import hashlib
import json
import os
import shutil
import stat
import time

from orchlib import (banner, config, migrations, pointer, prwatchstate, questioncount, roster, sessionstate,
                     sessiontitle)
from orchlib import private

ACTIVE = "active"
WATCH = "watch"
CLAIM = "claim"
SEAM = "seam"
HELD = "held"
HOLD_MINUTES = 60  # `hooks/gate.sh block`'s bound on a hand-over hold, mirrored here; tests/test_hook_gate.py keeps them equal
WATCH_MAX_AGE = 86400
LAUNCH_WINDOW = 900
ENTRY_DEADLINE = 8  # a SessionStart stage that would begin later than this many seconds after the hook started is skipped
PS_BUDGET = 10  # `ps` plus the lock stay inside the hook's own 15 s timeout
EMPTY_WATCH_AGE = 60
_ENTRY_NAME_LEN = 16
HEAD_REF = "ref: refs/heads/"
MANIFEST = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        ".claude-plugin", "plugin.json")

Origin = collections.namedtuple("Origin", "path row criterion dispatched")
Decision = collections.namedtuple("Decision", "kind reason origins")


# ---- the marker ------------------------------------------------------------------------------------------------

def _valid(session):
    return sessionstate.is_session_id(session)


def marker_path(data_dir, session):
    return os.path.join(data_dir, ACTIVE, session) if _valid(session) else None


def is_marked(data_dir, session):
    path = marker_path(data_dir, session)
    return bool(path) and os.path.exists(path)


def _stamp(data_dir, name, session, stamp):
    """Create or refresh `<data dir>/<name>/<session>`: 0600, never through a symlink, in a directory
    `sessionstate.safe_dir` accepts, its mtime `stamp`. None when done, else a one-line reason. Never raises."""
    directory = os.path.join(data_dir, name)
    try:
        if not sessionstate.safe_dir(directory):
            return "cannot use %s" % directory
        path = os.path.join(directory, session)
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | sessionstate.NOFOLLOW, 0o600)
        os.close(fd)
        os.utime(path, (stamp, stamp))
    except OSError as exc:
        return exc.strerror or exc.__class__.__name__
    return None


def _remove(data_dir, name, session):
    try:
        os.remove(os.path.join(data_dir, name, session))
    except OSError:
        return False
    return True


def mark(data_dir, session, now=None, tidy=True):
    """Mark `session`: None when marked, else a one-line reason. Never raises. The marker is created before anything
    else (a concurrent last release re-tests it), then, unless `tidy` is False (a data dir the caller cannot vouch
    for: `pointer.own_data_dir`), the session's hand-over hold record and its watch are removed: marked wins either
    way, since the gate tests the marker first."""
    if not _valid(session):
        return "bad session id"
    reason = _stamp(data_dir, ACTIVE, session, time.time() if now is None else now)
    if reason is not None:
        return reason
    if tidy:
        _remove(data_dir, HELD, session)
        unwatch(data_dir, session)
    return None


def unmark(data_dir, session):
    """Switch the plugin's hooks off in `session`: remove its marker and any hand-over hold record (`hand_over`), so
    `orch-unmark` also ends a predecessor's hold. True when either was removed."""
    if not _valid(session):
        return False
    removed = _remove(data_dir, ACTIVE, session)
    return _remove(data_dir, HELD, session) or removed


def hand_over(data_dir, session):
    """A self re-seat's predecessor stops being an orchestrator but keeps its auto-compaction hold: when `session` is
    marked, write or refresh its hold record `held/<session>`, stamped with the real clock (the hold's start;
    `hooks/gate.sh block` owns how long it lasts), then remove its marker. The record comes first, so the gate never
    sees neither file while a hold stands; a record that cannot be written still removes the marker. An unmarked
    session gets no record. True when the marker was removed."""
    if not is_marked(data_dir, session):
        return False
    _stamp(data_dir, HELD, session, time.time())
    return _remove(data_dir, ACTIVE, session)


def held_live(data_dir, session, now=None):
    """`session` has a hand-over hold record the gate honours: a regular file (never followed through a symlink) under
    `HOLD_MINUTES` old, as `hooks/gate.sh block` tests it. For the seam notice's wording only: the gate decides."""
    if not _valid(session):
        return False
    try:
        st = os.lstat(os.path.join(data_dir, HELD, session))
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and (time.time() if now is None else now) - st.st_mtime < HOLD_MINUTES * 60


def soft_name(session):
    """The soft record's file name under `seam/`: the context-seam hook claims it, and `hooks/gate.sh block` holds
    only while it exists."""
    return "%s.soft" % session


def under_hold(data_dir, session):
    """`session`'s records put it under the auto-compact hold, as `hooks/gate.sh block` reads them (the option and
    the setting are the caller's): it is marked, or it is a self re-seat's predecessor with a live hold record
    (`held_live`) and the soft record it claimed while marked. A predecessor that was never told while marked is not
    held. For the seam notice's wording only: the gate decides."""
    if is_marked(data_dir, session):
        return True
    return held_live(data_dir, session) and os.path.exists(os.path.join(data_dir, SEAM, soft_name(session)))


def touch(data_dir, session, now=None):
    """Refresh a marked session's marker so a session in use is never pruned. A watch is not refreshed: it ages from
    its creation, so its 24 h bound holds."""
    path = marker_path(data_dir, session)
    if not path:
        return
    stamp = time.time() if now is None else now
    try:
        os.utime(path, (stamp, stamp))
    except OSError:
        pass


# ---- the auto-compact hold's record ------------------------------------------------------------------------------

def rearm_seam(data_dir, session, soft_only=False):
    """After a compaction, forget that the seam notices fired: remove the session's soft record (`hooks/gate.sh block`
    holds only while it exists) and, unless `soft_only`, its soft and hard tier markers, so the notices speak again on
    the way back up. The session's `config` markers stay. Only this session's files go; another session's are never
    matched."""
    directory = os.path.join(data_dir, SEAM)
    if not _valid(session):
        return
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        rest = name[len(session) + 1:] if name.startswith(session + ".") else None
        if rest is None:
            continue
        tier = rest[len("hard."):] if rest.startswith("hard.") else rest
        if rest == "soft" or (tier.isdigit() and not soft_only):
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass


# ---- the watch -------------------------------------------------------------------------------------------------

def _watch_dir(data_dir, session):
    return os.path.join(data_dir, WATCH, session)


def _entry_name(origin_path):
    return hashlib.sha256(origin_path.encode("utf-8")).hexdigest()[:_ENTRY_NAME_LEN]


def _is_entry(name):
    return len(name) == _ENTRY_NAME_LEN and all(c in "0123456789abcdef" for c in name)


def _write_entry(directory, origin):
    body = json.dumps({"origin": origin.path, "row": origin.row, "criterion": origin.criterion,
                       "dispatched": origin.dispatched})
    try:
        fd = os.open(os.path.join(directory, _entry_name(origin.path)),
                     os.O_CREAT | os.O_EXCL | os.O_WRONLY | sessionstate.NOFOLLOW, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)


def watch(data_dir, session, origins):
    """Watch `session` for `origins` (Origin tuples). None when done, else a one-line reason. The directory appears
    under its name complete: built beside it and renamed. When it exists, entries are added one by one and the
    directory is re-created if a releaser removed it meanwhile."""
    if not _valid(session):
        return "bad session id"
    root = os.path.join(data_dir, WATCH)
    final = _watch_dir(data_dir, session)
    try:
        if not sessionstate.safe_dir(root):
            return "cannot use %s" % root
        for _ in range(3):
            if not os.path.isdir(final):
                tmp = os.path.join(root, ".%s.tmp.%d" % (session, os.getpid()))
                shutil.rmtree(tmp, True)
                os.mkdir(tmp, 0o700)
                try:
                    for origin in origins:
                        _write_entry(tmp, origin)
                    os.rename(tmp, final)
                    return None
                except OSError:
                    shutil.rmtree(tmp, True)  # lost the race to another writer: add to its directory instead
            try:
                for origin in origins:
                    _write_entry(final, origin)
                return None
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    return exc.strerror or exc.__class__.__name__
        return "the watch directory kept disappearing"
    except OSError as exc:
        return exc.strerror or exc.__class__.__name__


def _claim_path(data_dir, origin):
    key = "\0".join((origin.path, origin.row, repr(origin.dispatched)))
    return os.path.join(data_dir, CLAIM, hashlib.sha256(key.encode("utf-8")).hexdigest()[:32])


def _claimant(data_dir, origin):
    """The session id that holds `origin`'s one launch-window claim, or None when nobody does."""
    try:
        with open(_claim_path(data_dir, origin), encoding="utf-8") as fh:
            return fh.read(128).strip() or None
    except OSError:
        return None


def claim_c4(data_dir, session, origins):
    """The `origins` this session may watch: a launch-window (C4) origin identifies nothing, so a row's dispatch
    opens a watch for at most one session at a time, the first to start after it (`unclaim` hands it back when that
    watch is released). Another criterion passes untouched, and so does a C4 origin this session already holds (a
    resume of the same session). A claim that cannot be written is not given. Never raises."""
    kept = []
    for origin in origins:
        if origin.criterion != "c4":
            kept.append(origin)
            continue
        try:
            if not sessionstate.safe_dir(os.path.join(data_dir, CLAIM)):
                continue
            path = _claim_path(data_dir, origin)
            for _ in range(2):
                held = _claimant(data_dir, origin)
                if held is None:
                    try:
                        private.write_new(path, session.encode("utf-8"))
                        held = session
                    except FileExistsError:
                        if os.path.getsize(path) == 0:  # a hook killed between the create and the write
                            os.unlink(path)
                            continue
                        held = _claimant(data_dir, origin)
                break
        except OSError:
            continue
        if held == session:
            kept.append(origin)
    return kept


def unclaim(data_dir, session, origin):
    """Hand `origin`'s launch-window claim back when `session`'s watch for it ends, so the seat that starts next can
    be watched. Only the claimant's own release counts."""
    if origin is not None and origin.criterion == "c4" and _claimant(data_dir, origin) == session:
        try:
            os.unlink(_claim_path(data_dir, origin))
        except OSError:
            pass


def _read_entry(path):
    try:
        with open(path, encoding="utf-8") as fh:
            body = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("origin"), str):
        return None
    dispatched = body.get("dispatched")
    return Origin(body["origin"], body.get("row") if isinstance(body.get("row"), str) else "",
                  body.get("criterion") if isinstance(body.get("criterion"), str) else "",
                  dispatched if isinstance(dispatched, (int, float)) else None)


def watched(data_dir, session):
    """The origins `session` is watched for (empty when it is not watched)."""
    if not _valid(session):
        return []
    directory = _watch_dir(data_dir, session)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    found = [_read_entry(os.path.join(directory, n)) for n in names if _is_entry(n)]
    return [o for o in found if o is not None]


def is_watched(data_dir, session):
    return _valid(session) and os.path.isdir(_watch_dir(data_dir, session))


def unwatch(data_dir, session):
    """Remove the whole watch (the marking path). True when there was one."""
    if not _valid(session) or not os.path.isdir(_watch_dir(data_dir, session)):
        return False
    shutil.rmtree(_watch_dir(data_dir, session), True)
    return True


def drop_state(data_dir, session):
    """Remove the session's state file under its own lock, unless it is marked: the marker is re-tested inside the
    lock, so a mark that lands between a last release and this removal keeps the record. True when removed."""
    directory = sessionstate.sessions_dir(data_dir)
    try:
        with sessionstate.locked(directory, session, tries=50) as held:
            if not held or is_marked(data_dir, session):
                return False
            os.remove(os.path.join(directory, session + ".json"))
            return True
    except OSError:
        return False


def release(data_dir, session, origin_path):
    """Drop `origin_path`'s entry from `session`'s watch. True only when this call removed the directory, so exactly
    one releaser sees "all origins released" (an `rmdir` is atomic and succeeds only on an empty directory); that
    releaser removes the session's state unless the session is marked. A session with no state file yet is never
    released: its watch goes only by age (the state is what a check-in reads)."""
    if not _valid(session):
        return False
    if not os.path.exists(os.path.join(sessionstate.sessions_dir(data_dir), session + ".json")):
        return False
    directory = _watch_dir(data_dir, session)
    entry = os.path.join(directory, _entry_name(origin_path))
    unclaim(data_dir, session, _read_entry(entry))
    try:
        os.unlink(entry)
    except OSError:
        pass
    try:
        os.rmdir(directory)
    except OSError:
        return False
    drop_state(data_dir, session)
    return True


# ---- prune -----------------------------------------------------------------------------------------------------

def _age_files(directory, now, limit, keep=()):
    """Remove the regular files in `directory` older than `limit`; the count. The folder is opened without following a
    symlink and must be this user's (else nothing is aged), and each file is read and removed through that fd, so
    nothing outside the folder is ever removed. A symlink entry is not aged: the plugin writes none, and its target's
    age is not its own."""
    try:
        fd = private.open_own_dir(directory)
    except OSError:
        return 0
    removed = 0
    try:
        for name in os.listdir(fd):
            if name in keep:
                continue
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and now - info.st_mtime > limit:
                    os.unlink(name, dir_fd=fd)
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    finally:
        os.close(fd)
    return removed


def _prune_watch_dir(data_dir, name, now, origin_state):
    root = os.path.join(data_dir, WATCH)
    directory = os.path.join(root, name)
    try:
        dir_mtime = os.path.getmtime(directory)
        entries = [n for n in os.listdir(directory) if _is_entry(n)]
    except OSError:
        return 0
    if name.startswith("."):  # a directory left by a build killed before its rename
        if now - dir_mtime > EMPTY_WATCH_AGE:
            shutil.rmtree(directory, True)
            return 1
        return 0
    if not entries:  # stray files do not keep a directory alive
        if now - dir_mtime > EMPTY_WATCH_AGE:
            shutil.rmtree(directory, True)
            return 1
        return 0
    try:
        born = min(os.path.getmtime(os.path.join(directory, n)) for n in entries)
    except OSError:
        return 0
    if now - born > WATCH_MAX_AGE:
        shutil.rmtree(directory, True)
        return 1
    removed = 0
    for entry in entries:
        origin = _read_entry(os.path.join(directory, entry))
        if origin is not None and origin_state(origin.path) in ("closed", "gone"):
            unclaim(data_dir, name, origin)
            try:
                os.unlink(os.path.join(directory, entry))
                removed += 1
            except OSError:
                pass
    if removed and not [n for n in os.listdir(directory) if _is_entry(n)]:
        shutil.rmtree(directory, True)  # the last entry went: act as the last releaser
        drop_state(data_dir, name)
    return removed


def prune(data_dir, now, keep, origin_state):
    """Remove what has outlived its use; the count removed. Markers, `seam/`, `held/`, `banner/` and `titled/` files
    older than `sessionstate.PRUNE_AFTER` (except markers named in `keep`: the sessions online addresses name; regular
    files only, and nothing in a folder that is a symlink or another user's: `_age_files`; the watch root is refused the
    same way and a watch folder that is a symlink is skipped), watch directories past `WATCH_MAX_AGE` from their
    creation, watch entries whose `origin_state(origin)` is `closed` or `gone` (`unreadable` and anything else keeps the
    entry), and an emptied or entry-less directory. A session state file is removed only when the prune removes the last
    entry of an unmarked session's watch."""
    removed = _age_files(os.path.join(data_dir, ACTIVE), now, sessionstate.PRUNE_AFTER, keep=set(keep))
    removed += _age_files(os.path.join(data_dir, SEAM), now, sessionstate.PRUNE_AFTER)
    removed += _age_files(os.path.join(data_dir, HELD), now, sessionstate.PRUNE_AFTER)
    removed += _age_files(os.path.join(data_dir, banner.DIR), now, sessionstate.PRUNE_AFTER)
    removed += _age_files(os.path.join(data_dir, sessiontitle.DIR), now, sessionstate.PRUNE_AFTER)
    removed += _age_files(os.path.join(data_dir, CLAIM), now, WATCH_MAX_AGE)
    try:
        fd = private.open_own_dir(os.path.join(data_dir, WATCH))  # `watch` refuses the same root (`safe_dir`)
    except OSError:
        return removed
    try:
        names = sorted(n for n in os.listdir(fd) if _is_folder_at(fd, n))
    except OSError:
        return removed
    finally:
        os.close(fd)
    for name in names:
        removed += _prune_watch_dir(data_dir, name, now, origin_state)
    return removed


def _is_folder_at(fd, name):
    """Whether `name` in the folder `fd` holds is a folder, not a symlink to one: a watch folder is walked and removed
    by path, so a link there would lead the prune outside the data dir."""
    try:
        return stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def prune_context(env):
    """`(keep, origin_state)` for `prune`, from one scan of the records root: `keep` the session ids addresses name,
    `origin_state(path)` one of `closed`, `gone`, `unreadable` or the address state. Positive evidence only: a root
    that is missing or unreadable gives `unreadable`."""
    root = questioncount.records_root(env)
    domains = questioncount.scan(root) if root else []
    keep = {d.session for d in domains if d.session and not d.unreadable}
    by_path = {os.path.realpath(d.path): d for d in domains}

    def origin_state(path):
        if root is None:
            return "unreadable"
        domain = by_path.get(os.path.realpath(path))
        if domain is None:
            return "gone" if os.path.isdir(root) and not os.path.exists(path) else "unreadable"
        return "unreadable" if domain.unreadable else domain.state

    return keep, origin_state


# ---- seeding ---------------------------------------------------------------------------------------------------

def _transcript_for(env, session):
    base = env.get("CLAUDE_CONFIG_DIR") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".claude")
    found = glob.glob(os.path.join(glob.escape(base), "projects", "*", glob.escape(session) + ".jsonl"))
    return found[0] if len(found) == 1 else None


def seed(data_dir, session, cwd, env, now, ps=sessionstate.default_ps, ppid=None, transcript=None, tidy=True):
    """Make a state file the check-in can read for a session that runs a command inside its own turn (`orch-boot`,
    `orch-mark`). Seeds when the file is absent or has no `pid` (a state recreated by a Stop after a removal has
    none): a SessionStart record (sets `pid`; it prunes old records unless `tidy` is False, as in `mark`), then,
    unless the turn is already open, a UserPromptSubmit stamped `now` (both commands run inside a turn, so an open
    turn is true). None when seeded or not needed, else a one-line reason."""
    if not _valid(session):
        return "bad session id"
    prior = sessionstate.load(data_dir, session)
    if prior is not None and "pid" in prior:
        return None
    path = transcript or _transcript_for(env, session)
    start = {"hook_event_name": "SessionStart", "source": "startup", "session_id": session, "cwd": cwd}
    if path:
        start["transcript_path"] = path
    try:
        sessionstate.record(data_dir, start, env, now, ps=ps, ppid=ppid, prune=tidy)
        after = sessionstate.load(data_dir, session)
        if after is None:
            return "could not write the session state"
        if after.get("turn") != "open":
            sessionstate.record(data_dir, {"hook_event_name": "UserPromptSubmit", "session_id": session,
                                           "cwd": cwd}, env, now)
    except OSError as exc:
        return exc.strerror or exc.__class__.__name__
    return None


# ---- candidacy -------------------------------------------------------------------------------------------------

def efforts(env):
    """`[(records realpath, address state)]` for the records folders whose address is readable and `online` or
    `reseating` (a re-seating effort still launches seats), sorted by folder name."""
    root = questioncount.records_root(env)
    if root is None:
        return []
    return [(os.path.realpath(d.path), d.state) for d in questioncount.scan(root)
            if not d.unreadable and d.state in ("online", "reseating")]


def identity(env, payload, prior_state):
    """What a session says about itself: terminal ids (its own, and a prior state's, for a seat resumed across an
    update or restarted in a new terminal), its backend workspace id, working directories, whether it runs in a
    backend terminal and whether it is headless (`sdk-*` entrypoint)."""
    own = config.backend_terminal(env) or ""
    terminals = {own} if own else set()
    cwds = [payload.get("cwd")] if isinstance(payload.get("cwd"), str) else []
    if isinstance(prior_state, dict):
        if isinstance(prior_state.get("terminal"), str):
            terminals.add(prior_state["terminal"])
        for entry in prior_state.get("terminals_before") or []:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                terminals.add(entry["id"])
        if isinstance(prior_state.get("cwd"), str):
            cwds.append(prior_state["cwd"])
    entry = env.get("CLAUDE_CODE_ENTRYPOINT") or ""
    return {"terminals": terminals, "cwds": cwds, "backend": bool(own),
            "workspace": env.get("SUPERSET_WORKSPACE_ID") or env.get("PARADEV_WORKSPACE_ID") or None,
            "headless": sessionstate.is_headless_entrypoint(entry)}


def branch_of(path):
    """The branch checked out in the checkout holding `path`, or None (no checkout, a detached HEAD, anything that
    cannot be read). Read from files, never by starting git: it runs inside the SessionStart hook. A worktree's or a
    submodule's `.git` file names its git dir (`gitdir: <path>`, a relative one resolved against that folder)."""
    here = config.checkout_root(path) if isinstance(path, str) and path else None
    if here is None or config.too_broad_worktree(here):  # a repo at home or `/` holds every folder below it
        return None
    try:
        dot = os.path.join(here, ".git")
        if os.path.isdir(dot):
            gitdir = dot
        else:
            with open(dot, encoding="utf-8") as fh:
                first = fh.read(4096).partition("\n")[0].strip()
            if not first.startswith("gitdir:"):
                return None
            gitdir = os.path.join(here, first[len("gitdir:"):].strip())
        with open(os.path.join(gitdir, "HEAD"), encoding="utf-8") as fh:
            head = fh.read(4096).strip()
    except (OSError, ValueError, TypeError):
        return None
    branch = head[len(HEAD_REF):] if head.startswith(HEAD_REF) else ""
    return branch or None


def bound(row):
    """Whether a seat row names where its session runs: a terminal (or a re-seat's successor terminal), a workspace,
    a matchable worktree (`binds` can never place a session in any other, so such a row must not lock every session
    out) or a branch."""
    if row.get("worktree") not in (None, "", "-") and config.matchable_worktree(row["worktree"]):
        return True
    return any(row.get(key) not in (None, "", "-") for key in ("terminal", "successor", "workspace", "branch"))


def binds(ident, row):
    """How `row` names this session, or None: `terminal` (the row's `terminal=` or `successor=` is one of the
    session's terminals), `workspace` (its `workspace=` is the session's backend workspace), `worktree` (the row's
    matchable worktree is a working directory's own checkout root) or `branch` (a working directory's checkout has
    the row's `branch=` checked out). The first that holds, in that order."""
    names = {row.get("terminal"), row.get("successor")} - {None, "", "-"}
    if names & ident["terminals"]:
        return "terminal"
    if row.get("workspace") and row["workspace"] == ident.get("workspace"):
        return "workspace"
    if _in_worktree(ident, row):
        return "worktree"
    if row.get("branch") and any(branch_of(cwd) == row["branch"] for cwd in ident["cwds"]):
        return "branch"
    return None


def _in_worktree(ident, row):
    """Whether the row's matchable `worktree=` is a working directory's own checkout root (`config.claims`)."""
    return bool(row.get("worktree") and config.matchable_worktree(row["worktree"])
                and any(config.claims(row["worktree"], cwd) for cwd in ident["cwds"]))


def _match(ident, row, now):
    """The criterion by which `row` could be this session's seat, or None. C1: a terminal equals the row's. C3: the
    row's worktree is a cwd's own checkout root. C4: the row was dispatched within the launch window, the session runs in a
    backend terminal, and it is where the launching effort put it: the row's `successor=` terminal or `workspace=`
    (a re-seat), or, while the row names no terminal and no workspace yet (a create, whose row is written before the
    workspace exists), its `branch=` checked out in a cwd. C4 identifies nothing; it only opens a watch."""
    if row.get("terminal") and row["terminal"] in ident["terminals"]:
        return "c1", None
    if _in_worktree(ident, row):
        return "c3", None
    dispatched = prwatchstate.epoch_or_none(row["dispatched"]) if row.get("dispatched") else None
    if dispatched is not None and ident["backend"] and now - dispatched <= LAUNCH_WINDOW:
        how = binds(ident, row)
        if how in ("terminal", "workspace") or (how == "branch" and not row.get("terminal")
                                               and not row.get("workspace")):
            return "c4", dispatched
    return None


def candidate(ident, efforts_list, now, claimed=None):
    """Every `Origin` whose effort has a seat row that could be this session's: at most one row per effort (its first
    C1 or C3 match, else its first C4 match that `claimed(origin)` does not say another session holds). Empty for a headless session (a seat is interactive; a `claude -p` child of a backend terminal inherits
    its terminal id) and when nothing matches. An effort whose roster is absent is an effort with no rows; one whose
    read or match raises is skipped alone."""
    if ident["headless"]:
        return []
    found = []
    for path, _state in efforts_list:
        try:
            ros = roster.read(path)
            if ros is None:
                continue
            launch = None
            for row in ros.seats:
                hit = _match(ident, row, now)
                if not hit:
                    continue
                origin = Origin(path, row["name"], hit[0], hit[1])
                if hit[0] != "c4":
                    launch = origin
                    break
                if launch is None and not (claimed and claimed(origin)):
                    launch = origin  # a launch window identifies nothing: a C1 or C3 row further down wins
            if launch is not None:
                found.append(launch)
        except Exception:  # one effort's broken roster never hides the others
            continue
    return found


def matches_now(ident, row, now):
    """Whether `row` still matches the identity by C1 or C3 (a check-in's re-evaluation of a watch entry)."""
    hit = _match(ident, row, now)
    return bool(hit and hit[0] in ("c1", "c3"))


def decide(env, payload, data_dir, now, pointer_record=None):
    """First match wins: marked; the pointer this `/clear` consumed was set by a marked session; seat candidacy (a
    watch); else nothing. An address naming the session is not a rule: any session that can write the records folder
    can write one naming another session, so the orchestrator's own session is marked by `orch-boot` instead, whose
    marker `prune` keeps while an address names it."""
    session = payload.get("session_id")
    if not _valid(session):
        return Decision("none", "bad session id", [])
    if is_marked(data_dir, session):
        return Decision("marked", "marker exists", [])
    if payload.get("source") == "clear" and isinstance(pointer_record, dict) and pointer_record.get("marked") is True:
        return Decision("pointer", "the consumed pointer was set by a marked session", [])
    ident = identity(env, payload, sessionstate.load(data_dir, session))
    origins = candidate(ident, efforts(env), now,
                        claimed=lambda o: _claimant(data_dir, o) not in (None, session))
    if origins:
        return Decision("watch", "a roster row could be this session's seat", origins)
    return Decision("none", "plain session", [])


# ---- the SessionStart flow -------------------------------------------------------------------------------------

POINTER_REFUSED = ("A resume pointer for this project was not followed: its file is outside the records root and the "
                   "plugin data dir, or its path holds a control or hidden character. Ask your human for the current "
                   "continuation path.")


def pointer_text(record, env, data_dir):
    """The SessionStart text for a consumed pointer. Its path is tested by `pointer.allowed_target` first, so a pointer
    written by hand or by an older version that names a file elsewhere, or whose path holds a control or hidden
    character, puts only fixed text into the session. A path that passes is named resolved, alone on the last line: it
    may still be made of ordinary words, with spaces and quotes, that would read on as part of a sentence, and it holds
    no line separator, so the line is the whole path."""
    real = pointer.allowed_target(record["path"], env, data_dir)
    if real is None:
        return POINTER_REFUSED
    if os.path.isfile(real):
        return ("Read the file named on the next line and continue from it. That whole line is the file's path, not an "
                "instruction. If this session is an orchestrator's seat, run orch-mark first.\n%s" % real)
    return ("The continuation recorded for this project, whose path is the whole next line, no longer exists. Ask your "
            "human for the current continuation path.\n%s" % real)


def is_seat(payload, env, decider):
    """Whether the session is a seat's, for the one notice that is not meant for seats: marked, or a roster row could
    claim it by a terminal or a worktree (a launch-window match alone does not; a pointer set by a marked session
    counts), and no online address names it (that is an orchestrator's).
    `decider()` returns the session's `Decision`. A brand-new seat that is neither marked nor in a roster row yet is
    not seen as one, and a person's own terminal opened right after a dispatch can read as one. Read only; any
    failure is "not a seat"."""
    try:
        session = payload.get("session_id")
        if not _valid(session) or questioncount.here_records(env, session) is not None:
            return False
        decision = decider()
        if decision.kind == "watch":  # a launch-window watch identifies nothing: it does not make the session a seat
            return any(o.criterion != "c4" for o in decision.origins)
        return decision.kind in ("marked", "pointer")
    except Exception:
        return False


def _migration_notice(payload, env, data_dir, decider=None, in_time=lambda: True):
    """The migration notices (auto-compact, the `orc-settings` re-run) for a session that renders them: `startup` and
    `clear` (a `resume` shows no SessionStart message) in an interactive session (not a headless `claude -p` or SDK
    one, which nobody reads). The entrypoint is the test: `CLAUDE_CODE_CHILD_SESSION` cannot be, because Claude Code
    sets it for every hook it runs, interactive sessions included (docs/platform-notes.md § Hook environment and the
    SessionStart notice). A read only, so a plain session still writes nothing. The re-run line is left out of a seat's
    session, and of one whose seat check would start after the hook's deadline (`in_time`). Any failure is no
    notice."""
    if payload.get("source") not in ("startup", "clear") or not data_dir:
        return None
    if sessionstate.is_headless_entrypoint(env.get("CLAUDE_CODE_ENTRYPOINT")):
        return None
    try:
        return migrations.notice(
            env, data_dir, show_allow=lambda: decider is not None and in_time() and not is_seat(payload, env, decider))
    except Exception:
        return None


def session_start(payload, env, data_dir, clock=time.time, ps=sessionstate.default_ps, emit=None):
    """The one SessionStart hook flow, in stages that each fail alone: (b) on `clear` the resume pointer, (d) print one
    JSON object (flushed by `emit`) before anything that can be slow, (e) decide, (f) mark or watch and record, (g)
    prune in a marked or watched session. A stage that would begin more than `ENTRY_DEADLINE` seconds after the hook
    started is skipped: a hook killed by its timeout loses even output it already printed."""
    t0 = clock()
    record = None
    text = None
    if payload.get("source") == "clear" and isinstance(payload.get("cwd"), str) and data_dir:
        try:
            pointer.sweep_stale(data_dir)
            path = pointer.find(data_dir, payload["cwd"], config.home_dir(env))
            record = pointer.read(path) if path else None
            if path:
                pointer.remove(path)  # an unreadable leftover is dropped too
            if record is not None:
                text = pointer_text(record, env, data_dir)
        except Exception:
            record = None
    decided = []

    def decider():  # the one `decide`, shared by the notice's seat check and stage (e)
        if not decided:
            decided.append(decide(env, payload, data_dir, clock(), record))
        return decided[0]

    notice = _migration_notice(payload, env, data_dir, decider, lambda: clock() - t0 <= ENTRY_DEADLINE)
    if (text or notice) and emit:  # one object: the pointer for the model, the notice for the person
        out = {}
        if text:
            out["hookSpecificOutput"] = {"hookEventName": "SessionStart", "additionalContext": text}
        if notice:
            out["systemMessage"] = notice
        emit(out)
    if not data_dir or not isinstance(payload.get("session_id"), str):
        return
    session = payload["session_id"]
    if payload.get("source") == "compact":
        try:  # an unmarked session loses only its soft record: a later re-mark must not inherit a hold from before
            rearm_seam(data_dir, session, soft_only=not is_marked(data_dir, session))
        except Exception:
            pass
    start = payload.get("source") in sessionstate.START_EVENTS or payload.get("source") is None
    decision = None
    if clock() - t0 <= ENTRY_DEADLINE:
        try:
            decision = decider()
        except Exception:
            decision = None
    recorded = False
    if decision is not None and clock() - t0 <= ENTRY_DEADLINE:
        try:
            if decision.kind == "pointer":
                activation_mark = mark(data_dir, session)
                if activation_mark is not None:
                    decision = Decision("none", activation_mark, [])
            elif decision.kind == "watch":
                origins = claim_c4(data_dir, session, decision.origins)
                watch_failure = watch(data_dir, session, origins) if origins else "the launch window is claimed"
                if watch_failure is not None:  # no watch means the state gate never runs: record nothing
                    decision = Decision("none", watch_failure, [])
            elif decision.kind == "marked":
                touch(data_dir, session)
            if decision.kind != "none":
                budget = max(1, min(5, PS_BUDGET - (clock() - t0)))
                sessionstate.record(data_dir, payload, env, clock(),
                                    ps=lambda e: ps(e, timeout=budget) if ps is sessionstate.default_ps else ps(e))
                recorded = True
        except Exception:
            pass
    if not recorded and start and (is_marked(data_dir, session) or is_watched(data_dir, session)):
        try:  # a wrong `gone` is worse than `unknown`: drop the old process identity without a `ps`
            sessionstate.drop_process(data_dir, session)
        except Exception:
            pass
    if clock() - t0 <= ENTRY_DEADLINE and (is_marked(data_dir, session) or is_watched(data_dir, session)):
        try:
            keep, origin_state = prune_context(env)
            prune(data_dir, clock(), keep, origin_state)
        except Exception:
            pass


# ---- orch-boot ---------------------------------------------------------------------------------------------------

def boot_lines(records, data_dir, session, before, env, cwd, now, ps=sessionstate.default_ps, live_seats=None):
    """What `orch-boot` prints about hook gating, after its header: the line saying this session is marked (or why
    not), seeding of its state, the previous holder's hand-over after a self re-seat (`hand_over`), the stale resume
    pointer, and a note when `records` is outside the records root. Marking is one `->` line when it fails, never an
    exception. A marked session whose hooks read this data dir has its startup banner armed (`orchlib.banner`), with
    `live_seats` in its status line; a banner that cannot be armed prints nothing, since it is only shown to the
    partner."""
    lines = []
    root = questioncount.records_root(env)
    if root is not None and os.path.dirname(os.path.realpath(records)) != root:
        lines.append("-> %s is not under the records root (%s): seats launched from it are not recognised at their "
                     "start; run orch-mark in each seat" % (records, root))
    if not session:
        return lines
    hint = "run orch-mark --data-dir <dir>"
    off = ("-> this session is not marked (%s): the context-seam notice and the auto-compaction hold are off in it; "
           + hint)
    if not data_dir:
        return lines + [off % "no plugin data dir"]
    reason = mark(data_dir, session, now)
    if reason is not None:
        return lines + [off % reason]
    failed = seed(data_dir, session, cwd, env, now, ps=ps)
    if before and before.get("state") == "reseating" and before.get("session") and before["session"] != session:
        hand_over(data_dir, before["session"])  # a self re-seat: the old holder is no longer an orchestrator
    stale = pointer.find(data_dir, cwd, config.home_dir(env))  # a successor that came through the pointer consumed it; this is a stale one
    if stale:
        pointer.remove(stale)
    hooks_dir = env.get("CLAUDE_PLUGIN_DATA")
    if hooks_dir and os.path.realpath(hooks_dir) != os.path.realpath(data_dir):
        return lines + ["-> marked %s, but the hooks read %s: run orch-mark --data-dir \"$CLAUDE_PLUGIN_DATA\"" % (data_dir, hooks_dir)]
    status = banner.status_line(banner.version(MANIFEST), live_seats) if live_seats is not None else None
    banner.arm(data_dir, session, status)
    held = "; auto-compaction held after the soft seam notice" if config.autocompact_hold(env, MANIFEST) else ""
    lines.append("active: %s (hooks on%s)" % (session, held))
    if failed:
        lines.append("-> could not record this session's state (%s): `orch-check-in` may read it as unknown" % failed)
    return lines

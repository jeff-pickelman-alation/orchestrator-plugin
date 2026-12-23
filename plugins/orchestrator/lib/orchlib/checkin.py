"""The check-in: one line per roster seat saying what the seat is really doing, from the hook-written session state,
one batched process probe, the inbox and the backend's liveness command; one line per roster PR from `orch-pr-watch`.

Nothing here defaults to a healthy value: a read that failed prints as unknown and is flagged. The comparison key that
decides whether a row prints again holds no age, no argv text and no etime, so a quiet run costs one line.
`runner` has `subprocess.run`'s signature and stands in for every child process (the tests pass a fake).
"""
import concurrent.futures
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

from orchlib import (activation, address, config, contextseam, ghrun, inbox, private, procs, prwatchstate, roster,
                     seatreg, seatwait, sessionstate)

PROC_ROOT = "/proc"
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PRWATCH = os.path.join(PLUGIN_ROOT, "bin", "orch-pr-watch")

GRACE_S = 300  # an unreadable seat is not flagged until `dispatched` is this old
LOG_MAX_BYTES = 1 << 20
WORKING_Q_S = 120  # a transcript this much newer than the state file's last write, turn closed: `working?`
AGENT_IDLE_QUIET_S = 120
SEAT_TIMEOUT = 40  # three 10 s `superset` calls
PR_TIMEOUT = 100  # the mergeability re-read sleeps up to 60 s
GIT_TIMEOUT = 10
NOT_OWN = ("-> no plugin data dir found, so --data-dir %s was taken as given: nothing in it was released or pruned, "
           "and its states moved no waiting entry")
GH_TIMEOUT = 30
WORKERS = 8
SUBAGENT_FILES = 5000

_ITEM_FAIL = re.compile(r"^PR \S+#\d+ (GH-FAIL|PARSE-FAIL)\s*(.*)$")
_HEX = re.compile(r"^[0-9a-f]{7,40}$")
_SHA = re.compile(r"^[0-9a-f]{4,40}$")
_AGENT = re.compile(r"\bagent=(\S+)")
_MODE = re.compile(r"[A-Za-z]{1,30}")
_SESSION_KINDS = ("alive", "alive-unshown", "no-session", "unknown")


def _age(seconds):
    return prwatchstate.age(seconds)


def _clean(text, limit):
    return sessionstate.sanitise(text if isinstance(text, str) else "", limit)


def _pipe(timeout):
    return dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                errors="replace", timeout=timeout)


# ---- the session file -------------------------------------------------------------------------------------------

def _terminals_before(state):
    before = state.get("terminals_before")
    return [t for t in before if isinstance(t, dict) and isinstance(t.get("id"), str)] if isinstance(before, list) else []


def candidates(states, row):
    """The state files that could be this seat's session: matched by the row's terminal (or, with none, its worktree),
    seen since it was dispatched, and not headless. `choose` picks among them and the marking marks them."""
    terminal = row.get("terminal")
    worktree = row.get("worktree")
    dispatched = prwatchstate.epoch_or_none(row["dispatched"]) if row.get("dispatched") else None
    usable = bool(worktree) and config.matchable_worktree(worktree)  # one look, not one per state file
    cands = []
    for st in states:
        if terminal:
            ids = [st.get("terminal")] + [t["id"] for t in _terminals_before(st)]
            if terminal not in ids:
                continue
        elif not (usable and isinstance(st.get("cwd"), str) and config.claims(worktree, st["cwd"])):
            continue
        at = prwatchstate.epoch_or_none(st.get("at"))
        if at is None or (dispatched is not None and at < dispatched):
            continue
        if sessionstate.interactive(st) is False:
            continue
        cands.append(st)
    return cands


def terminals_of(states, row):
    """The terminal ids (cleaned, sorted) of a row's live candidate sessions: the ids a backend hint can offer."""
    return sorted({sessionstate.stored(c["terminal"], 128) for c in candidates(states, row)
                   if c.get("event") != "end" and isinstance(c.get("terminal"), str) and c["terminal"]})


def choose(states, row, snap):
    """(state or None, "ok" | "none" | "ambiguous", n): the seat's session file."""
    terminal = row.get("terminal")
    cands = candidates(states, row)
    if not cands:
        return None, "none", 0
    if len(cands) == 1:
        return cands[0], "ok", 1
    # With a terminal on the row the rank below tells the live holder from an ended earlier session, so an unknown
    # marker needs no extra doubt; with only a worktree match nothing ranks them, so several live files stay ambiguous.
    if not terminal:
        live = [st for st in cands if st.get("event") != "end"]
        if len(live) == 1:  # the others ended (a `/clear`'s old file): the one live session is the seat's
            return live[0], "ok", 1
        return None, "ambiguous", len(cands)
    ranked = []
    for st in cands:
        at = prwatchstate.epoch_or_none(st.get("at"))
        holds = (st.get("terminal") == terminal and st.get("event") != "end"
                 and procs.proc_state(snap, st.get("pid"), st.get("pid_start")) != "gone")
        if holds:
            rank = (1, at)
        else:
            left = at  # an ended or dead holder leaves at its last write
            if st.get("terminal") != terminal:
                for entry in _terminals_before(st):
                    if entry["id"] == terminal:
                        left = prwatchstate.epoch_or_none(entry.get("until")) or at
            rank = (0, left)
        ranked.append((rank, st))
    best = max(rank for rank, _ in ranked)
    top = [st for rank, st in ranked if rank == best]
    if len(top) > 1:
        return None, "ambiguous", len(top)
    return top[0], "ok", 1


def _newest_mtime(path):
    """Newest mtime of the transcript and of anything under its sibling directory (the subagent files); None when the
    transcript is absent or unreadable."""
    if not isinstance(path, str) or not path:
        return None
    try:
        newest = os.stat(path).st_mtime
    except OSError:
        return None
    base = path[:-len(".jsonl")] if path.endswith(".jsonl") else path
    seen = 0
    for root, _dirs, files in os.walk(base):
        for name in files:  # files only: a directory's own mtime moves when a file is added
            seen += 1
            if seen > SUBAGENT_FILES:
                return newest
            try:
                newest = max(newest, os.stat(os.path.join(root, name)).st_mtime)
            except OSError:
                continue
    return newest


def activity_of(st, now):
    """{"kind", "text", "quiet_s", "quiet_unknown", "idle_since", "turn_s"} from the chosen state file."""
    at = prwatchstate.epoch_or_none(st.get("at"))
    turn_at = prwatchstate.epoch_or_none(st.get("turn_at")) or at
    out = {"kind": None, "text": "", "quiet_s": None, "quiet_unknown": False, "idle_since": None, "turn_s": None}
    if st.get("event") == "end":
        out["kind"] = "ended"
        out["text"] = "ended %s %s" % (_clean(st.get("reason"), 30) or "-", _age(now - at))
        return out
    newest = _newest_mtime(st.get("transcript_path"))
    if st.get("turn") == "open":
        out["kind"] = "working"
        out["turn_s"] = now - turn_at
        out["text"] = "working %s" % _age(now - turn_at)
        if newest is None:
            out["quiet_unknown"] = True
            out["text"] += " quiet=unknown"
        else:
            out["quiet_s"] = now - newest
            out["text"] += " quiet=%s" % _age(now - newest)
        return out
    error = _clean(st.get("error"), 30)
    if error:
        out["kind"] = "failed"
        out["error"] = error
        out["text"] = 'failed:"%s" %s' % (error, _age(now - turn_at))
        return out
    if newest is not None and newest - at > WORKING_Q_S:  # a turn the hook did not see open
        out["kind"] = "working?"
        out["quiet_s"] = now - newest
        out["text"] = "working? quiet=%s" % _age(now - newest)
        return out
    out["kind"] = "idle"
    out["idle_since"] = turn_at
    out["text"] = "idle %s" % _age(now - turn_at)
    return out


# ---- the permission mode -----------------------------------------------------------------------------------------

WIDE_TAIL_BYTES = 8 << 20  # a long turn can add over 1 MiB of tool output after the last record (1 of 80 measured)


def mode_of(transcript):
    """The last permission mode the transcript's tail records, or None (unknown). Only a parsed top-level record
    counts, so text that quotes one does not; the session can write its own transcript, so only one short word does.
    Only a regular file is read (an open of a FIFO would block); a tail with no record is followed by one wider tail."""
    if not isinstance(transcript, str) or not transcript or not os.path.isfile(transcript):
        return None
    for nbytes in (contextseam.TAIL_BYTES, WIDE_TAIL_BYTES):
        try:
            lines = contextseam.tail_lines(transcript, nbytes)
        except (OSError, ValueError):
            return None
        found, mode = _last_mode(lines)
        if found:
            return mode
    return None


def _last_mode(lines):
    """(True, mode or None) for the last permission-mode record in `lines`, else (False, None)."""
    for line in reversed(lines):
        if "permission-mode" not in line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and entry.get("type") == "permission-mode":
            mode = entry.get("permissionMode")
            return True, (mode if isinstance(mode, str) and _MODE.fullmatch(mode) else None)
    return False, None


def orchestrator_mode(records, states):
    """The mode of the session the address names, or None: no address, no session on it, or no state file for it."""
    try:
        session = (address.read(records) or {}).get("session")
    except (address.BadInput, OSError, ValueError):
        return None
    return next((mode_of(st.get("transcript_path")) for st in states if session and st.get("session") == session), None)


# ---- the inbox ---------------------------------------------------------------------------------------------------

def read_reports(records):
    """({from: (epoch, item name)}, None), or (None, why) when the inbox cannot be listed."""
    newest = {}
    try:
        with address.locked(records, shared=True):
            dirs = inbox.item_dirs(records)
            for directory in dirs:
                try:
                    names = os.listdir(directory)
                except FileNotFoundError:
                    continue
                for name in names:
                    match = inbox.ITEM_RE.match(name)
                    if not match or name.startswith("."):
                        continue
                    try:
                        stamp = inbox.parse_stamp(match.group("stamp"))
                    except ValueError:
                        continue
                    seat = match.group("seat")
                    if seat not in newest or (stamp, name) > newest[seat]:
                        newest[seat] = (stamp, name)
    except OSError as exc:
        return None, _clean(exc.strerror or exc.__class__.__name__, 30) or "unreadable"
    return newest, None


# ---- liveness, local, running ------------------------------------------------------------------------------------

def liveness(row, terminal, runner):
    """The backend line: its own `alive agent=..` / `alive-unshown ..` / `no-session ..` / `unknown ..`, or `n/a`."""
    workspace = row.get("workspace")
    if not workspace or not terminal:
        return "n/a"
    try:
        proc = runner(["orch-session-alive", "--workspace", workspace, "--terminal", terminal], **_pipe(SEAT_TIMEOUT))
    except subprocess.TimeoutExpired:
        return "unknown timeout"
    except FileNotFoundError:
        return "n/a"
    except (OSError, subprocess.SubprocessError):
        return "unknown failed to run"
    lines = [l for l in (proc.stdout or "").splitlines() if l.strip()]
    line = _clean(lines[0], 80) if lines else ""
    kind = line.split(" ")[0] if line else ""
    if proc.returncode != 0 or kind not in _SESSION_KINDS:
        return "unknown unreadable answer"
    return line


def local_of(worktree, runner):
    """("ok" | "detached" | "unknown", text)."""
    if not worktree:
        return "unknown", "local=unknown"
    try:
        proc = runner(["git", "-C", worktree, "rev-parse", "--short", "HEAD"], **_pipe(GIT_TIMEOUT))
        words = (proc.stdout or "").split()
        sha = words[0][:7] if words else ""
        if proc.returncode != 0 or not _SHA.match(sha):
            return "unknown", "local=unknown"
        sym = runner(["git", "-C", worktree, "symbolic-ref", "-q", "HEAD"], **_pipe(GIT_TIMEOUT))
    except (OSError, subprocess.SubprocessError):
        return "unknown", "local=unknown"
    if sym.returncode != 0:
        return "detached", "local=%s detached" % sha
    return "ok", "local=%s" % sha


def _identity(proc):
    return [proc["pid"], proc["start"]]


def running_of(snap, st, proc_state, row, long_s, prior):
    """The `running` facts for one seat. `prior` is the list of detached identities already flagged for it."""
    out = {"text": "", "kind": None, "key": [], "flags": [], "watch": None, "other": 0, "infra": 0, "misc": 0,
           "identities": [list(i) for i in prior]}
    pid = st.get("pid") if st else None
    if not snap.ps_ok:
        out.update(text="running=unknown ps failed", kind="unknown", key=["unknown"], flags=["running-unknown"])
        return out
    if pid is None:
        out.update(text="running=unclassified (no pid)", kind="unclassified", key=["unclassified"])
        return out
    if not snap.cwd_ok:
        out.update(text="running=unknown", kind="unknown", key=["unknown"], flags=["running-unknown"])
        return out
    if proc_state != "alive":
        out.update(text="running=unclassified (proc %s)" % proc_state, kind="unclassified", key=["unclassified"])
        return out
    cls = procs.classify(snap, row.get("worktree"), os.getpid(), pid)
    out["infra"], out["misc"], out["other"] = cls["infra"], cls["misc"], cls["other_session"]
    if cls["watch"]:
        out["watch"] = _age(cls["watch"][0]["etime_s"])
    present = set((p["pid"], p["start"]) for p in snap.procs)
    kept = [i for i in prior if (i[0], i[1]) in present]
    new_ids = []
    items = []
    key = []
    flags = []
    for proc in cls["tools"]:
        argv = procs.tool_argv(proc["argv"])
        items.append((proc["etime_s"], argv, False))
        if proc["etime_s"] > long_s:
            flags.append("long-tool")
            key.append("long-tool:" + hashlib.sha1(argv.encode("utf-8", "replace")).hexdigest()[:12])
    for proc in cls["detached"]:
        ident = _identity(proc)
        listed = ident in [list(i) for i in prior]
        items.append((proc["etime_s"], proc["argv"], listed))
        if proc["etime_s"] > long_s:
            key.append("long-detached:%d:%s" % (proc["pid"], proc["start"]))
            if not listed:
                flags.append("long-detached")
                new_ids.append(ident)
    items.sort(key=lambda i: -i[0])
    if items:
        etime, argv, listed = items[0]
        text = 'running=%s "%s"' % (_age(etime), _clean(argv, 60))
        if listed:
            text += " (listed)"
        if len(items) > 1:
            text += " (+%d)" % (len(items) - 1)
    else:
        text = "running=none"
    out.update(text=text, kind="ok", key=sorted(key), flags=flags,
               identities=[list(i) for i in kept] + new_ids)
    return out


# ---- one seat ----------------------------------------------------------------------------------------------------

def _agent_state(line):
    match = _AGENT.search(line) if line.startswith("alive ") else None
    return match.group(1) if match else None


def seat_io(row, terminal, runner):
    return liveness(row, terminal, runner), local_of(row.get("worktree"), runner)


def mark_seats(data_dir, states, seats, choices, now, own=True):
    """Mark the session each seat row chose. `{seat name: True}` when its session was marked: `ok` rows only; a `none`
    or `ambiguous` row, or a failed mark, reads False (the row prints `marker=no`). An `ambiguous` row marks nothing
    even when it has no terminal (several live sessions match its worktree, and marking each would mark one that is
    not the seat's); `build_seat` prints the hint that settles it. Outside the own data dir a mark removes nothing
    (`activation.mark`'s `tidy`)."""
    marked = {}
    for seat, (st, status, _n) in zip(seats, choices):
        failed = False
        if st is not None:
            failed = activation.mark(data_dir, st.get("session"), now, tidy=own) is not None
        marked[seat["name"]] = status == "ok" and not failed
    return marked


def _entry_alive(origin, state, ros, now):
    """Whether this effort's watch entry still holds. C1 or C3 re-evaluated from the state file keeps it; a `c4` entry
    (a launch window, which identifies nothing) holds until `LAUNCH_WINDOW` after the dispatch the entry recorded, and a
    later fresh row never extends it."""
    row = ros.seat(origin.row)
    if row is not None and activation.matches_now(activation.identity({}, {}, state), row, now):
        return True
    return (origin.criterion == "c4" and origin.dispatched is not None
            and now - origin.dispatched <= activation.LAUNCH_WINDOW)


def release_watches(records, data_dir, states, ros, now):
    """Release this effort's entry from the watch of each unmarked session it no longer claims. Only states that
    exist are visited: a watch with no state file yet goes by age. The last entry's release removes the state."""
    me = os.path.realpath(records)
    for st in states:
        sid = st.get("session")
        if not isinstance(sid, str) or activation.is_marked(data_dir, sid):
            continue
        for origin in activation.watched(data_dir, sid):
            if origin.path == me and not _entry_alive(origin, st, ros, now):
                activation.release(data_dir, sid, origin.path)


def ended_sessions(states, snap):
    """The session ids whose seat can no longer be waiting on its partner: the session ended other than by a `/clear`
    (whose seat re-registers), or its process is gone."""
    out = set()
    for st in states:
        sid = st.get("session")
        if not isinstance(sid, str):
            continue
        if st.get("event") == "end" and st.get("reason") != "clear":
            out.add(sid)
        elif st.get("pid") is not None and procs.proc_state(snap, st.get("pid"), st.get("pid_start")) == "gone":
            out.add(sid)
    return out


def waiting_since(records):
    """`{from: mtime}` for each seat waiting on its partner in `records`; empty when the folder cannot be read."""
    return {seat: mtime for seat, state, _fields, mtime in seatwait.entries(records) if state == "waiting"}


def build_seat(row, records, states_choice, snap, reports, io, prior_identities, now, limits, marker_ok=True,
               waiting=None, candidate_terminals=(), modes=None):
    long_s, idle_s, quiet_s = limits
    name = _clean(row["name"], 64)
    st, status, n = states_choice
    terminal = row.get("terminal")
    dispatched = prwatchstate.epoch_or_none(row["dispatched"]) if row.get("dispatched") else None
    moved = None
    if st is not None and terminal and isinstance(st.get("terminal"), str) and st["terminal"] != terminal:
        moved = (terminal, sessionstate.stored(st["terminal"], 128))
    session, (local_kind, local_text) = io
    flags = []

    if st is None:
        act = {"kind": "unknown" if status == "none" else "ambiguous", "quiet_s": None, "quiet_unknown": False,
               "idle_since": None, "turn_s": None}
        act["text"] = "unknown" if status == "none" else "ambiguous(%d)" % n
        if dispatched is None or now - dispatched > GRACE_S:
            flags.append("activity-unknown" if status == "none" else "ambiguous")
    else:
        act = activity_of(st, now)
        if act["kind"] in ("failed", "ended"):
            flags.append(act["kind"])

    # proc
    pid = st.get("pid") if st else None
    if pid is None:
        proc_enum, proc_text = "unknown", "unknown no pid"
    else:
        proc_enum = procs.proc_state(snap, pid, st.get("pid_start"))
        proc_text = proc_enum if proc_enum != "unknown" else "unknown ps failed"

    session_kind = session.split(" ")[0] if session != "n/a" else "n/a"
    agent = _agent_state(session)

    # report
    if reports[0] is None:
        report_text, report_name, report_epoch = "unknown %s" % reports[1], "unknown", None
        flags.append("report-unknown")
    else:
        found = reports[0].get(row.get("from"))
        if found is None:
            report_text, report_name, report_epoch = "none", "none", None
        else:
            report_epoch, report_name = found
            report_text = _age(now - report_epoch)
            if dispatched is not None and report_epoch < dispatched:
                report_text += " before-dispatch"

    # quiet
    if act["kind"] in ("working", "working?"):
        if act["quiet_s"] is not None and act["quiet_s"] > quiet_s:
            flags.append("quiet")
        elif act["quiet_unknown"] and act["turn_s"] is not None and act["turn_s"] > quiet_s:
            flags.append("quiet-unknown")
        elif (act["kind"] == "working" and agent == "idle" and act["quiet_s"] is not None
              and act["quiet_s"] > AGENT_IDLE_QUIET_S):
            flags.append("agent-idle")

    # idle without a report
    idle_since = act["idle_since"]
    if act["kind"] == "working?" and act["quiet_s"] is not None and act["quiet_s"] > quiet_s:
        idle_since = now - act["quiet_s"]
    if idle_since is not None and not (st.get("background_tasks") or 0) and not (st.get("session_crons") or 0):
        if now - idle_since > idle_s:
            ref = prwatchstate.epoch_or_none(st.get("prompt_at")) or dispatched
            if report_epoch is None or (ref is not None and report_epoch < ref):
                flags.append("idle-no-report")

    # proc and session
    if proc_enum == "gone":
        flags.append("proc-gone")
    if proc_enum == "unknown" and _agent_state(session) is None:
        flags.append("proc-unknown")
    if session_kind == "no-session":
        flags.append("no-session")
    if session_kind == "unknown" and proc_enum != "alive":
        flags.append("session-unknown")

    # moved, running, local
    if moved:
        flags.append("moved")
    run = running_of(snap, st, proc_enum, row, long_s, prior_identities)
    flags.extend(run["flags"])
    if local_kind == "unknown":
        flags.append("local-unknown")
    elif local_kind == "detached":
        flags.append("local-detached")
    # messages between two sessions in different modes may be held for approval; an unread side is unknown, never a flag
    mode_text = None
    if modes is not None and (None in modes or modes[0] != modes[1]):
        mode_text = "mode=%s orchestrator=%s" % tuple(mode or "unknown" for mode in modes)
        if None not in modes:
            flags.append("mode-differs")
    flags = sorted(set(flags))

    parts = [name, "activity=" + act["text"]]
    bg, crons = (config.count_or_none(st.get("background_tasks")), config.count_or_none(st.get("session_crons"))) if st else (None, None)
    if bg or crons:
        parts.append("bg=%d crons=%d" % (bg or 0, crons or 0))
    parts += ["proc=" + proc_text, "session=" + session, "report=" + report_text]
    if mode_text:
        parts.append(mode_text)
    if waiting is not None:  # outside the key: its age changes every run
        parts.append("partner=waiting " + _age(now - waiting))
    parts.append(run["text"])
    if run["watch"]:
        parts.append("watch=" + run["watch"])
    if run["other"]:
        parts.append("other=%d" % run["other"])
    parts.append(local_text)
    if not marker_ok:
        parts.append("marker=no")
    if moved:
        parts.append("moved %s -> %s" % (_clean(moved[0], 128)[:8], _clean(moved[1], 128)[:8]))
    if st and st.get("last"):
        parts.append('last="%s"' % _clean(st["last"], 80))
    lines = []
    head = " ".join(parts)
    if flags:
        head += " flags=" + ",".join(flags)
    lines.append(("! " if flags else "") + head)
    if moved:
        lines.append("  -> orch-roster set --dir %s %s terminal=%s" % (
            shlex.quote(records), shlex.quote(row["name"]), shlex.quote(moved[1])))
    elif st is None and status == "ambiguous" and not terminal:
        if candidate_terminals:  # a backend: the row can name the seat's terminal
            lines.append("  -> orch-roster set --dir %s %s terminal=<id> (one of: %s)" % (
                shlex.quote(records), shlex.quote(row["name"]), ", ".join(candidate_terminals)))
        else:  # a plain worktree has no terminal id
            lines.append("  -> end the stale session in the worktree, or have the seat run orch-mark itself")
    key = {"a": act["kind"], "e": act.get("error"), "bg": bg or 0, "cr": crons or 0, "s": session_kind,
           "p": proc_enum, "r": report_name, "m": list(moved) if moved else None, "mk": marker_ok, "run": run["kind"] + ":" +
           ",".join(run["key"]) if run["kind"] == "ok" else run["kind"], "l": local_kind, "f": flags}
    if mode_text:  # only when printed: a change on both sides at once is not news
        key["mode"] = mode_text
    return {"id": row["name"], "kind": "seat", "name": row["name"], "lines": lines, "flags": flags,
            "key": json.dumps(key, sort_keys=True), "identities": run["identities"],
            "log": "%s infra=%d misc=%d" % (name, run["infra"], run["misc"])}


# ---- one PR ------------------------------------------------------------------------------------------------------

def _pr_unknown(number, why):
    return {"text": "pr #%d unknown %s" % (number, why), "flags": ["pr-unknown"],
            "key": {"unknown": why, "f": ["pr-unknown"]}}


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _green_unreported(store, head, bangs):
    """True when this reader's stored read of `head` shows every check context settled green: the structured fields, not
    line 1's text. A missing record or field, or one that does not parse, is "no". A read from Actions (`src=runs`) is
    green only when it saw every context: `unseen=0` and no `src=runs/` flag on this read (`bangs`)."""
    try:
        fields = store.load()["readers"]["check-in"]["fields"]
        total, pending, failing = (_int(fields.get(k)) for k in ("all-total", "all-pending", "all-failing"))
        if fields.get("src", "rollup") != "rollup" and (fields.get("unseen") != "0"
                                                         or any(b.startswith("src=runs/") for b in bangs)):
            return False
        return (fields.get("head") == head[:7] and total is not None and total > 0 and pending == 0 and failing == 0)
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        return False


def _bangs(token, ready):
    """Whether a `!` line of `orch-pr-watch` (by its first token) flags the PR. The `src=runs` label never does: on a
    repo whose token cannot read check runs it never ends. What that read cannot see (`src=runs/...`) and a missing
    baseline flag only a PR reported ready."""
    if token == "src=runs":
        return False
    if token.startswith("src=runs/") or token.startswith("baseline=none"):
        return ready
    return True


def read_pr(records, row, now, runner):
    number = int(row["number"])
    repo = row["repo"]
    ready = row.get("ready") == "yes"
    try:
        home, recs = prwatchstate.state_home(records, None, None, os.environ, PRWATCH)
        store = prwatchstate.Store(home, recs, repo, number)
        record = store.load()
        baseline = record.get("baseline")
        armed = baseline["head"] if isinstance(baseline, dict) else None
        if armed is not None and not (isinstance(armed, str) and _HEX.match(armed)):
            raise ValueError("bad baseline head")
        watch = record.get("watch")
        view, _ = prwatchstate.watch_view(watch, now, bool(watch) and prwatchstate.pid_alive(watch["pid"]))
    except (ValueError, KeyError, TypeError, OSError):
        return _pr_unknown(number, "state unreadable")
    head = armed
    if head is None:
        # `api repos/<o>/<r>/...` goes to gh's configured host: `pr view --repo` would read a host out of the value
        proc, _ = ghrun.run_gh(runner, os.environ, ["api", "repos/%s/pulls/%d" % (repo, number), "--jq", ".head.sha"],
                               GH_TIMEOUT)
        head = (proc.stdout or "").strip() if proc is not None else ""
        if proc is None or proc.returncode != 0 or not _HEX.match(head):
            return _pr_unknown(number, "gh failed")
    argv = [sys.executable, PRWATCH, str(number), "--head", head, "--repo", repo, "--dir", records, "--reader",
            "check-in"]
    try:
        proc = runner(argv, **_pipe(PR_TIMEOUT))
    except subprocess.TimeoutExpired:
        return _pr_unknown(number, "timeout")
    except (OSError, subprocess.SubprocessError):
        return _pr_unknown(number, "spawn failed")
    if proc.returncode not in (0, 4):
        return _pr_unknown(number, "exit %d" % proc.returncode)
    out = proc.stdout or ""
    if not out.strip():
        return _pr_unknown(number, "empty")
    triggers, bangs, fails = [], [], []
    for line in out.splitlines():
        if line.startswith("TRIGGER "):
            words = line.split()
            if len(words) > 1:
                triggers.append(_clean(words[1], 30))
        elif line.startswith("! "):
            bangs.append(_clean(line[2:], 60))
        else:
            match = _ITEM_FAIL.match(line)
            if match:
                fails.append(_clean("%s %s" % (match.group(1), match.group(2)), 60).strip())
    if proc.returncode == 4 and not fails:
        return _pr_unknown(number, "exit 4")
    flags = []
    if triggers:
        flags.append("trigger")
    if any(_bangs(b.split(" ")[0], ready) for b in bangs):
        flags.append("bang")
    if fails:
        flags.append("pr-fail")
    if ready and (armed is None or not prwatchstate.is_post_readiness(view)):
        flags.append("ready-unwatched")
    # green with nobody waiting on it: not reported ready (no baseline armed on the head: arming is the ready report), no
    # trigger, no live watcher of any mode, and this very read completed (a failed read leaves the previous fields stored)
    if (not ready and armed is None and proc.returncode == 0 and not triggers and not view.startswith("running")
            and _green_unreported(store, head, bangs)):
        flags.append("green-unreported")
    items = triggers + fails + ["[%s]" % b for b in bangs] + (["[green-unreported]"] if "green-unreported" in flags else [])
    items = items or ["ok"]
    text = "pr #%d %s %s watch=%s" % (number, "armed=" + armed[:7] if armed else "unarmed", " ".join(items),
                                      _clean(view, 40))
    flags = sorted(set(flags))
    key = {"armed": armed or "unarmed", "t": sorted(triggers), "b": sorted(b.split(" ")[0] for b in bangs),
           "x": sorted(f.split(" ")[0] for f in fails), "f": flags}
    return {"text": text, "flags": flags, "key": key}


# ---- output ------------------------------------------------------------------------------------------------------

def _no_roster(records):
    path = roster.path(records)
    return ["no roster file at %s" % path,
            "  -> orch-roster me --dir %s --name <orchestrator session> --terminal <terminal id> "
            "--workspace \"$SUPERSET_WORKSPACE_ID\"" % shlex.quote(records),
            "  -> orch-roster add --dir %s <seat> from=<--from name> terminal=<terminal id> worktree=<absolute path> "
            "dispatched=now" % shlex.quote(records)]


def _load_last(records):
    return config.load_json_object(os.path.join(records, "check-in", "last.json")) or {}


def _save(records, now, rows, detached, log_lines):
    """last.json and the log, under the records lock, held only around these two writes. Both are written through an
    fd on `check-in/` from `private.open_own_dir`, so a `check-in` folder that is a link, or a link at `log`, is
    refused (one line), never written through."""
    state = {"v": 1, "at": prwatchstate.iso(now),
             "rows": {r["id"]: {"key": r["key"], "flags": r["flags"]} for r in rows}, "detached": detached}
    try:
        with address.locked(records):
            folder = private.open_own_dir(os.path.join(records, "check-in"), root=records, create=True)
            try:
                _save_in(folder, state, now, log_lines)
            finally:
                os.close(folder)
    except OSError as exc:
        return "check-in: could not save its state: %s" % _clean(exc.strerror or exc.__class__.__name__, 40)
    return None


def _save_in(folder, state, now, log_lines):
    tmp = "last-%s.tmp" % os.urandom(8).hex()
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | private.NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, "last.json", src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=folder)
        except OSError:
            pass
        raise
    try:
        if os.stat("log", dir_fd=folder, follow_symlinks=False).st_size > LOG_MAX_BYTES:
            # one older generation: the log never grows without bound
            os.replace("log", "log.1", src_dir_fd=folder, dst_dir_fd=folder)
    except OSError:
        pass
    with os.fdopen(private.open_append("log", dir_fd=folder), "a", encoding="utf-8") as fh:
        stamp = prwatchstate.iso(now)
        for line in log_lines:
            fh.write("%s %s\n" % (stamp, line))


def run(records, data_dir, now, full, long_minutes, idle_minutes, quiet_minutes, runner=subprocess.run, env=None,
        own=True):
    """(lines, exit code): 0 nothing flagged, 1 something flagged, 2 a roster or read error. `own` False is a data dir
    taken as given (`pointer.own_data_dir`, a plugin loaded in place): nothing in it is removed (no watch release, no
    prune, marks that remove nothing), its states move no waiting entry, and a last line says so."""
    try:
        ros = roster.read(records)
    except roster.RosterError as exc:
        return [str(exc)], 2
    except OSError as exc:
        return ["cannot read the roster: %s" % _clean(exc.strerror or "", 40)], 2
    if ros is None:
        return _no_roster(records), 2
    limits = (long_minutes * 60, idle_minutes * 60, quiet_minutes * 60)

    states, unreadable = sessionstate.load_all(data_dir)
    snap = procs.snapshot(run=runner, proc_root=PROC_ROOT)
    reports = read_reports(records)
    last = _load_last(records)
    prior_rows = last.get("rows") if isinstance(last.get("rows"), dict) else {}
    prior_detached = last.get("detached") if isinstance(last.get("detached"), dict) else {}

    choices = [choose(states, seat, snap) for seat in ros.seats]
    try:  # marking, releasing and pruning never change the check-in's result or exit code
        marked = mark_seats(data_dir, states, ros.seats, choices, now, own)
    except Exception:
        marked = {seat["name"]: False for seat in ros.seats}
    try:  # a release or prune failure leaves the marks already made as they are
        if own:
            release_watches(records, data_dir, states, ros, now)
            keep, origin_state = activation.prune_context(os.environ if env is None else env)
            activation.prune(data_dir, now, keep, origin_state)
    except Exception:
        pass
    try:  # the seats' waiting entries: a dead seat's goes idle, a retired or unknown `from`'s goes
        seatreg.prune(records, ended_sessions(states, snap) if own else set(), now)
    except Exception:
        pass
    try:
        waits = waiting_since(records)
    except Exception:
        waits = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        seat_futures = []
        for seat, choice in zip(ros.seats, choices):
            st = choice[0]
            moved_to = st.get("terminal") if st and st.get("terminal") else None
            terminal = moved_to if (moved_to and seat.get("terminal") and moved_to != seat["terminal"]) else seat.get("terminal")
            seat_futures.append(pool.submit(seat_io, seat, terminal, runner))
        pr_futures = [pool.submit(read_pr, records, pr, now, runner) for pr in ros.prs]
        ios = [f.result() for f in seat_futures]
        prs = [f.result() for f in pr_futures]

    own_mode = orchestrator_mode(records, states)
    seat_rows = {}
    detached = {}
    for seat, choice, io in zip(ros.seats, choices, ios):
        prior = prior_detached.get(seat["name"])
        prior = [i for i in prior if isinstance(i, list) and len(i) == 2] if isinstance(prior, list) else []
        st = choice[0]
        modes = (mode_of(st.get("transcript_path")), own_mode) if st and st.get("event") != "end" else None
        row = build_seat(seat, records, choice, snap, reports, io, prior, now, limits, marked.get(seat["name"], False),
                         waits.get(seat.get("from")), terminals_of(states, seat) if choice[1] == "ambiguous" else (),
                         modes)
        seat_rows[seat["name"]] = row
        detached[seat["name"]] = row["identities"]

    pr_rows = []
    for pr, result in zip(ros.prs, prs):
        owner = pr.get("seat")
        text = result["text"] + ((" seat=" + _clean(owner, 64)) if owner and owner != "-" else "")
        flags = result["flags"]
        line = ("! " if flags else "") + text + ((" flags=" + ",".join(flags)) if flags else "")
        pr_rows.append({"id": "pr %s#%s" % (pr["repo"], pr["number"]), "kind": "pr", "seat": owner,
                        "lines": [line], "flags": flags, "key": json.dumps(result["key"], sort_keys=True),
                        "log": None})

    ordered = []
    for seat in ros.seats:
        ordered.append(seat_rows[seat["name"]])
        ordered.extend(r for r in pr_rows if r["seat"] == seat["name"])
    ordered.extend(r for r in pr_rows if r["seat"] not in seat_rows)

    flagged = new = still = calm = 0
    shown = []
    for row in ordered:
        before = prior_rows.get(row["id"]) if isinstance(prior_rows.get(row["id"]), dict) else None
        same = before is not None and before.get("key") == row["key"]
        if row["flags"]:
            flagged += 1
            if same:
                still += 1
            if not set(row["flags"]) <= set(before.get("flags") or [] if before else []):
                new += 1
        else:
            calm += 1
        if full or not same:
            shown.extend(row["lines"])

    log_lines = []
    for row in ordered:
        log_lines.extend(row["lines"])
        if row["log"]:
            log_lines.append(row["log"])
    problem = _save(records, now, ordered, detached, log_lines)

    head = "CHECK-IN %s data=%s files=%d%s seats=%d flagged=%d new=%d still=%d calm=%d; log %s" % (
        time.strftime("%H:%MZ", time.gmtime(now)), data_dir, len(states),
        (" unreadable=%d" % unreadable) if unreadable else "", len(ros.seats), flagged, new, still, calm,
        os.path.join(records, "check-in", "log"))
    lines = [head] + shown
    if problem:
        lines.append(problem)
    if not own:
        lines.append(NOT_OWN % data_dir)
    return lines, 1 if flagged else 0

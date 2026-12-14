"""The `? ` on the orchestrator's own sidebar row: the gate, the mark, the hook's run, the retrier and its lock. Also
the seat mark (`orcname.SEAT_MARK`) on a waiting seat's own row: the seat's hook mirrors its own state, and the
orchestrator's hook puts every seat row right at its own turn end.

`bin/orch-workspace-mark` (by hand) and `hooks/question_mark.py` (the hooks and the retrier) both call this; the bin
and the hook print. A failure is `paradevws.Stop`; `transient` says whether trying again later can fix it (the
`superset` call failed, timed out or printed nothing usable), as against a failure that needs a fix first (no
`superset`, no such row, a name that cannot be marked).
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import orcname
import privatefs
from paradevws import EXIT_FAILED, EXIT_REFUSED, Stop, entries, find, run, tag_set

PREFIX = orcname.MARK
SEAT_MARK = orcname.SEAT_MARK
HOOK_TIMEOUT = 8
RETRY_INTERVAL = 60
RETRY_ATTEMPTS = 240
WORKSPACE_ENV = "ORCH_MARK_WORKSPACE"  # the row a by-hand run took from the roster hands its retrier; a hook's has none


def holds(records, token, timeout=60):
    """The by-hand gate: `orch-inbox address get` (on the Bash tool's PATH) says this token holds it online."""
    proc = run(["orch-inbox", "address", "get", "--dir", records, "--token", token], timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_REFUSED, "cannot read the address: %s" % (proc.stderr.strip() or proc.returncode))
    fields = {}
    for line in proc.stdout.splitlines():  # the last `holder:` line is the real one; an extra key may print earlier
        key, sep, value = line.partition(": ")
        if sep:
            fields[key.strip()] = value.strip()
    return fields.get("holder") == "yes" and fields.get("state") == "online"


def target(records, flag, env, call=run):
    """The one row the bin may mark, resolved before anything is counted, listed or renamed: the command runs with no
    prompt, and the rename and its retrier would otherwise reach any row in `workspaces list`.

    `$SUPERSET_WORKSPACE_ID` set: that row, and `flag` (the bin's `--workspace`) must name it. Unset (a plain
    terminal): the `workspace=` of the roster's `orchestrator` row, read only from a records folder under the policy's
    root whose address names this session (`orch-inbox address find --session`), so a folder the session wrote or one
    another session holds names nothing; `flag` must name that row. Never the current directory: a `cd` into a
    seat's worktree would make the seat's row the target. Every refusal, a check that failed or timed out included,
    is Stop(EXIT_REFUSED), so the bin starts no retrier for a row nothing checked."""
    here = env.get("SUPERSET_WORKSPACE_ID")
    if here:
        if flag and flag != here:
            raise Stop(EXIT_REFUSED, "--workspace %s is not this session's own workspace ($SUPERSET_WORKSPACE_ID is %s)"
                       % (flag, here))
        return here
    try:
        own = _orchestrator_row(records, env, call)
    except Stop as stop:
        raise Stop(EXIT_REFUSED, "cannot tell which row is this session's own, so none is marked: %s" % stop)
    if flag and flag != own:
        raise Stop(EXIT_REFUSED, "--workspace %s is not this session's own workspace (the roster's orchestrator row "
                                 "names %s)" % (flag, own))
    return own


def _orchestrator_row(records, env, call):
    """The `orchestrator` row's `workspace=` in `records`, once the policy root's address scan shows `records` held
    online by this session. Stop (any code: the caller refuses) when it cannot be tied to this session or names no
    single workspace."""
    session = env.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        raise Stop(EXIT_REFUSED, "$SUPERSET_WORKSPACE_ID and $CLAUDE_CODE_SESSION_ID are unset")
    proc = call(["orch-inbox", "address", "find", "--session", session])
    held = False
    for line in (proc.stdout or "").splitlines():
        if not line.startswith("match "):
            continue
        folder, _, rest = line[len("match "):].rpartition(" state=")
        state, _, key = rest.partition(" key=")
        if (state, key) == ("online", "session") and os.path.realpath(folder) == os.path.realpath(records):
            held = True
    if not held:
        raise Stop(EXIT_REFUSED, "no records folder under the policy's records root is %s held online by this session"
                   % records)
    import closerun  # here, not at the top: the hook imports this module on every event it follows
    try:
        rows = closerun.read_roster(call, records)
    except closerun.Refused as exc:
        raise Stop(EXIT_REFUSED, str(exc))
    named = set(fields.get("workspace") for kind, fields in rows if kind == "orchestrator" and fields.get("workspace"))
    if len(named) != 1:
        raise Stop(EXIT_REFUSED, "the roster's orchestrator row names %s workspace= (it must name one)"
                   % ("no" if not named else "more than one"))
    return named.pop()


def count_by_hand(records, timeout=60):
    """The open count for the bin, by `orch-questions list --count` on the Bash tool's PATH. A hook never calls this:
    a hook's PATH holds no plugin `bin/`, so it takes the count from `hook-sync`."""
    proc = run(["orch-questions", "list", "--dir", records, "--count"], timeout=timeout)
    try:
        if proc.returncode != 0:
            raise ValueError(proc.stderr.strip() or proc.returncode)
        return int(proc.stdout.strip())
    except ValueError as exc:
        raise Stop(EXIT_FAILED, "cannot count the open questions: %s" % exc)


def rename(entry, name, timeout=60):
    if name.startswith("-"):  # the unmark path renames `? -x` to `-x`; superset would read it as an option
        raise Stop(EXIT_REFUSED, "a workspace name starting with '-' is not passed to superset")
    proc = run(["superset", "workspaces", "update", str(entry.get("id")), "--local", "--name", name, "--json"],
               timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "the rename failed, so the name was not changed: %s"
                   % (proc.stderr.strip() or proc.returncode), transient=True)
    try:
        back = json.loads(proc.stdout)
    except ValueError:
        back = None
    if not isinstance(back, dict) or back.get("name") != name:
        raise Stop(EXIT_FAILED, "the update did not confirm the name %r" % name, transient=True)


def mark(count, workspace=None, timeout=60, listing=None):
    """Make the row match the count: `? ` in front while `count` > 0, stripped at 0. Returns `(status, name)` with
    status `marked`, `unmarked` or `unchanged`. The tag set is never passed, so it is never replaced. `listing` is a
    `workspaces list` the caller already holds (the hook's, shared with the seat reconcile)."""
    entry = find(entries(timeout=timeout) if listing is None else listing, workspace)
    name = entry.get("name")
    if not isinstance(name, str):
        raise Stop(EXIT_FAILED, "the workspace has no name")
    if count > 0 and not name.startswith(PREFIX):
        if name.startswith("-"):  # the unmark would have to restore it, and a name like that is never passed to superset
            raise Stop(EXIT_REFUSED, "a workspace name starting with '-' is not marked: it could not be restored")
        rename(entry, PREFIX + name, timeout)
        return "marked", PREFIX + name
    if count == 0 and name.startswith(PREFIX):
        if not name[len(PREFIX):]:
            raise Stop(EXIT_FAILED, "the name is only the prefix; not renaming it to an empty name")
        rename(entry, name[len(PREFIX):], timeout)
        return "unmarked", name[len(PREFIX):]
    return "unchanged", name


def retry(attempt, sleep, interval=RETRY_INTERVAL, attempts=RETRY_ATTEMPTS):
    """Run `attempt()` until it returns something other than `again`, at most `attempts` times, `sleep(interval)`
    between tries. Counted, not timed: a laptop asleep past four hours wakes to one more attempt, not an exit.
    Returns the last result."""
    if interval <= 0 or attempts < 1:
        raise ValueError("retry needs interval > 0 and attempts >= 1 (interval %r, attempts %r)" % (interval, attempts))
    result = "again"
    for index in range(attempts):
        result = attempt()
        if result != "again":
            return result
        if index < attempts - 1:
            sleep(interval)
    return result


def derive_data_dir(script_path):
    """The plugin data dir implied by a cached install layout, or None (a copy of the core's `pointer.derive_data_dir`:
    plugins install separately)."""
    parts = os.path.realpath(script_path).split(os.sep)
    for i in range(len(parts) - 4):
        if parts[i] == "plugins" and parts[i + 1] == "cache" and i + 4 < len(parts):
            ident = re.sub(r"[^A-Za-z0-9_-]", "-", "%s@%s" % (parts[i + 3], parts[i + 2]))
            return os.sep.join(parts[:i] + ["plugins", "data", ident])
    return None


def data_dir(script_path, env):
    """The install layout's data dir first, so the hook and the bin agree on a cached install (the bin's environment
    has no `CLAUDE_PLUGIN_DATA`, a hook's does); then `CLAUDE_PLUGIN_DATA`; then a per-user folder under the temp dir.
    Never a records folder. A plugin loaded in place has no install layout, so there the hook and the bin can hold
    different retry locks and two retriers can run; each re-checks the holder and writes the same name."""
    found = derive_data_dir(script_path) or env.get("CLAUDE_PLUGIN_DATA")
    if found:
        return found
    fallback = os.path.join(tempfile.gettempdir(), "orchestrator-paradev-%d" % os.getuid())
    if not privatefs.safe_dir(fallback):  # an OSError, not None from take_lock: that one reads as "another holder"
        raise OSError("%s is a link or another user's folder; not written through" % fallback)
    return fallback


def retry_lock_path(script_path, env, records, session, workspace=None):
    """One lock per records folder, session and row: a retrier sleeping for a predecessor session is no coverage for
    its successor, which starts its own (the predecessor's exits at its next attempt, on the changed session), and a
    retrier for the env/cwd row is no coverage for a row the bin took from the roster. With no workspace the key is records and
    session alone, the key every hook's retrier uses."""
    key = "%s\0%s" % (os.path.realpath(records), session)
    if workspace:
        key += "\0" + workspace
    digest = _digest(key)
    return os.path.join(data_dir(script_path, env), "mark-retry", digest + ".lock")


def take_lock(path):
    """An open file holding an exclusive lock on `path`, or None when another process holds it."""
    privatefs.make_dirs(os.path.dirname(path))
    fh = os.fdopen(privatefs.open_lock(path), "r+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def lock_held(path):
    """True when another process holds the lock at `path`. Raises OSError when the lock cannot be written."""
    fh = take_lock(path)
    if fh is None:
        return True
    fh.close()
    return False


def start_retrier(hook_script, records, session, env, workspace=None):
    """Start the detached retrier for `records`, `session` and row unless one holds its lock. Returns `started`, `running`, or
    `unavailable: <why>` when the lock cannot be written or the child cannot start (a retrier there could never take
    the lock). The child gets the session id in its environment, never a token, and holds nothing of the caller's:
    no stdio, own session, so a hook or a command that starts it never waits on it. `workspace` (the row the bin
    resolved from the roster) is handed to the child as `ORCH_MARK_WORKSPACE`."""
    try:
        if lock_held(retry_lock_path(hook_script, env, records, session, workspace)):
            return "running"
        child_env = dict(env, ORCH_MARK_SESSION=session)
        child_env.pop(WORKSPACE_ENV, None)  # the row is this call's to name, never one inherited from the caller
        if workspace:
            child_env[WORKSPACE_ENV] = workspace
        subprocess.Popen([sys.executable, hook_script, "--retry", records], env=child_env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except OSError as exc:
        return "unavailable: %s" % exc
    return "started"


def core_bin(plugin_root, env, marker="orch-questions"):
    """The core plugin's bin/ directory holding `marker` (a core command), or None. From installed_plugins.json
    (`orchestrator@<marketplace>`), else the sibling of this plugin (a marketplace loaded in place). A copy of
    `orchestrator-nx`'s lookup: plugins install separately."""
    cfg = env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    plugins = data.get("plugins") if isinstance(data, dict) and isinstance(data.get("plugins"), dict) else {}
    for name, items in sorted(plugins.items()):
        if name.split("@")[0] != "orchestrator" or not isinstance(items, list):
            continue
        for item in items:
            path = item.get("installPath") if isinstance(item, dict) else None
            if path and os.path.isfile(os.path.join(path, "bin", marker)):
                return os.path.join(path, "bin")
    sibling = os.path.join(os.path.dirname(plugin_root), "orchestrator", "bin")
    return sibling if os.path.isfile(os.path.join(sibling, marker)) else None


def hook_sync(core, payload_text, env, timeout=10, context=False, seats=False):
    """Run the core's `orch-questions hook-sync` by its full path with `payload_text` on stdin. Returns
    `(records, count, line, seats)` when this session is the online holder (`line`: the model's line for a form
    question when `context` asked for it and this call said it first, else None; `seats`: `{workspace id: waiting}`
    when `seats` asked for it and the core printed it, else None: an older core omits it); None when it is not (exit
    3). The lines after the count are JSON, told apart by type: a string is the model's line, an object the seats.
    Raises Stop for an exit 2 (an older core without the subcommand, or a payload it cannot read) or anything else
    unreadable."""
    if context:
        env = dict(env, ORCH_HOOK_SYNC_CONTEXT="1")
    if seats:
        env = dict(env, ORCH_HOOK_SYNC_SEATS="1")
    try:
        proc = subprocess.run([sys.executable, os.path.join(core, "orch-questions"), "hook-sync"], input=payload_text,
                              capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise Stop(EXIT_FAILED, "orch-questions hook-sync timed out", transient=True)
    except OSError as exc:
        raise Stop(EXIT_FAILED, "could not run orch-questions hook-sync: %s" % exc)
    if proc.returncode == 3:
        return None
    lines = proc.stdout.splitlines()
    said = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
    if proc.returncode == 0 and 2 <= len(lines) <= 4 and lines[1].strip().isdigit():
        line, rows = None, None
        for extra in lines[2:]:
            try:
                value = json.loads(extra)
            except ValueError:
                continue
            if isinstance(value, str):
                line = value
            elif isinstance(value, dict):
                rows = {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, bool)}
        return lines[0], int(lines[1]), line, rows
    if proc.returncode in (0, 2):  # an older core without the subcommand, or output it cannot parse
        raise Stop(EXIT_FAILED, "the core plugin at %s gave no hook-sync answer (exit %s%s): update it"
                   % (core, proc.returncode, ": " + said if said else ""))
    raise Stop(EXIT_FAILED, said or "orch-questions hook-sync failed (exit %s)" % proc.returncode)


RETRIER_STARTED = ("-> a retrier re-tries the mark every 60 s, up to 240 times, and stops once the row is right or you "
                   "no longer hold the address. It is not a task of this session: it never holds a turn end or a "
                   "re-seat. Nothing to do")
RETRIER_RUNNING = "-> a retrier is already running for these records: nothing to do"
NO_SESSION = "-> no session id here, so no retrier: run this command again later"
NOT_HERE = ("-> no retrier (this session is not the online holder the hooks act for): run this command again later")
NEEDS_FIX = "-> the mark cannot succeed until that is fixed; then run this command once"
NOT_CHECKED = "-> no retrier (the failure came before any row was checked): run this command again later"


def after_failure(stop, hook_script, plugin_root, records, env, workspace=None):
    """The one `->` line the bin prints after an exit-1 failure. Transient: start the retrier, gated on this
    session's id (from the Bash tool's environment), and only when that session is the online holder the hooks act
    for, since the retrier's every attempt is gated the same way. Deterministic: say it needs a fix first. `workspace`
    is the row the bin resolved from the roster (None for the env row); the retrier marks that row."""
    if not stop.transient:
        return NEEDS_FIX
    session = env.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        return NO_SESSION
    core = core_bin(plugin_root, env)
    try:
        synced = hook_sync(core, json.dumps({"session_id": session, "hook_event_name": "Retry"}), env) if core else None
    except Stop:
        synced = None
    if synced is None or os.path.realpath(synced[0]) != os.path.realpath(records):
        return NOT_HERE
    started = start_retrier(hook_script, records, session, env, workspace)
    if started.startswith("unavailable"):
        return "-> no retrier (%s): run this command again later" % started
    return RETRIER_STARTED if started == "started" else RETRIER_RUNNING


# --- The hook (`hooks/question_mark.py`): which payloads it follows, its run, and the retrier's run. ---------------

FORM_TOOL = "AskUserQuestion"
CONTEXT_EVENTS = ("PreToolUse", "PostToolUse")
TURN_END_EVENTS = ("Stop", "StopFailure")
REPORTED_KEEP_SECONDS = 14 * 86400


def wanted(data):
    """Whether this payload is one the mark follows."""
    event, tool = data.get("hook_event_name"), data.get("tool_name")
    if event in TURN_END_EVENTS:
        return True
    if event not in CONTEXT_EVENTS:
        return False
    if tool == FORM_TOOL:
        return not data.get("agent_id")  # a subagent's form is not the orchestrator's question
    if tool == "Bash" and event == "PostToolUse":
        command = (data.get("tool_input") or {}).get("command") if isinstance(data.get("tool_input"), dict) else None
        return isinstance(command, str) and re.search(r"orch?-questions", command) is not None  # a subagent's call counts too
    return False


def prune_older(folder, keep_seconds, now):
    """Delete the files in `folder` last changed more than `keep_seconds` before `now`; a file that goes meanwhile or
    cannot be removed is skipped."""
    for name in os.listdir(folder):
        try:
            if now - os.path.getmtime(os.path.join(folder, name)) > keep_seconds:
                os.unlink(os.path.join(folder, name))
        except OSError:
            pass


def report_once(folder_root, session, channel, reason, now=None):
    """True the first time this session reports this reason on this channel (an O_EXCL marker); prunes markers older
    than 14 days."""
    folder = os.path.join(folder_root, "mark-reported")
    privatefs.make_dirs(folder)
    now = time.time() if now is None else now
    prune_older(folder, REPORTED_KEEP_SECONDS, now)
    key = _digest("%s\0%s\0%s" % (session, channel, reason))
    try:
        os.close(privatefs.open_new(os.path.join(folder, key)))
    except FileExistsError:
        return False
    return True


def hook_output(event, text):
    """The one JSON object the hook prints: `systemMessage` for the partner at a turn end, `additionalContext` for the
    model at the question tool."""
    if event in TURN_END_EVENTS:
        return {"systemMessage": text}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def run_hook(raw, hook_script, plugin_root, env):
    """One hook payload (`raw`, the stdin text): the object to print, or None. The holder's path first: when this
    session is the online holder it marks its own row (and puts the seat rows right), every time. Not the holder:
    the seat path mirrors this session's own seat state onto its row, and prints nothing."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        return None
    holder, seat = wanted(data), seat_wanted(data)
    if not (holder or seat):
        return None
    session = data.get("session_id")
    core = core_bin(plugin_root, env)
    if not core or not isinstance(session, str) or not session:
        return None
    if holder:
        out = run_holder(raw, data, core, hook_script, env)
        if out is not NOT_HOLDER:
            return out
    if seat:
        run_seat(raw, data, core, hook_script, env)
    return None


NOT_HOLDER = object()


def run_holder(raw, data, core, hook_script, env):
    """The holder's path: the object to print, None, or NOT_HOLDER when this session is not the online holder. Marks
    every time (the mark is idempotent and bounded), then, at a turn end only, reconciles the seat rows from the same
    listing, so the question tool's hooks add only a bounded listing-and-rename pass at a turn end; a transient failure starts the retrier, and a
    failure that needs a fix is said once per session, reason and channel."""
    session, event = data.get("session_id"), data.get("hook_event_name")
    started_at = monotonic()
    records, line, unreconciled = None, None, False
    try:
        synced = hook_sync(core, raw, env, context=True, seats=event in TURN_END_EVENTS)
        if synced is None:
            return NOT_HOLDER
        records, count, line, seats = synced
        listing = entries(timeout=HOOK_TIMEOUT)
        try:  # the entry the reconcile reads, resolved as the mark resolves its own (`find`), not from the env alone
            own = find(listing, None)
        except Stop:  # the mark below fails the same way and says why
            own = None
        try:
            mark(count, None, timeout=HOOK_TIMEOUT, listing=listing)
        finally:  # seats is None off a turn end: the seats line was not asked for
            budget = min(RECONCILE_BUDGET, HOLDER_DEADLINE - (monotonic() - started_at))
            rows = effort_rows(listing, own)
            for wid, _status in reconcile_seats(seats, rows, budget):
                drop_row_caches(hook_script, env, wid)  # a seat's cache may hold a state this snapshot raced
            if seats and not rows:
                unreconciled = True  # said after the try: a Stop in the mark would drop the line and use up the once
    except Stop as stop:
        if stop.transient:  # a hook-sync that timed out has no records yet: the next hook or turn end tries again
            said = line
            if records:
                started = start_retrier(hook_script, records, session, env)
                if started.startswith("unavailable"):  # no retrier will ever run: say so, though the store may fail
                    note = ("orch-workspace-mark: the sidebar mark failed and no retrier could start (%s): run "
                            "orch-workspace-mark --dir %s --token <yours> once" % (started[len("unavailable: "):], records))
                    said = "%s %s" % (line, note) if line else note
            return hook_output(event, said) if said else None
        channel = "system" if event in TURN_END_EVENTS else "context"
        if _first_report(hook_script, env, session, channel, str(stop)):
            failed = ("orch-workspace-mark: the sidebar mark failed: %s. It cannot succeed until that is fixed; then "
                      "run orch-workspace-mark --dir %s --token <yours> once." % (stop, records or "<records>"))
            return hook_output(event, "%s %s" % (line, failed) if line else failed)
        return hook_output(event, line) if line else None
    note = _unreconciled_note(hook_script, env, session, records) if unreconciled else None
    said = " ".join(t for t in (line, note) if t)
    return hook_output(event, said) if said else None


def _first_report(hook_script, env, session, channel, reason):
    """Whether this session has not yet reported `reason` on `channel`; an unwritable marker store says it again
    rather than lose it."""
    try:
        return report_once(data_dir(hook_script, env), session, channel, reason)
    except OSError:
        return True


def _unreconciled_note(hook_script, env, session, records):
    """The one line (once per session) saying the seat rows were not reconciled: the holder's own workspace is not
    named `[orc] <tag>` and tagged `<tag>`, so no row is known to belong to this effort. None after the first time."""
    reason = "seat rows not reconciled: the own workspace is not named and tagged for the effort"
    if not _first_report(hook_script, env, session, "system", reason):
        return None
    return ("orch-workspace-mark: the seat rows in the sidebar are not kept in step: this session's own workspace is "
            "not named `[orc] <tag>` and tagged `<tag>`, so no seat's workspace is known to belong to this effort (%s). "
            "Name it `[orc] <tag>` and tag it (`superset workspaces update <id> --local --name <name> --tag <tag>`; "
            "`--tag` replaces the whole tag set) and the next turn end reconciles."
            % (records or "<records>"))


# --- The seat mark: a seat's own row while it waits on the partner. ------------------------------------------------

SEAT_EVENTS = TURN_END_EVENTS + ("UserPromptSubmit",)
SEAT_CACHE = "seat-mark"
SEAT_CACHE_KEEP_SECONDS = 14 * 86400
SEAT_STATES = ("waiting", "idle")
# All the seat renames of one turn end share at most RECONCILE_BUDGET seconds, and only what is left of
# HOLDER_DEADLINE after hook-sync (up to 10 s), the listing and the holder's own rename (up to HOOK_TIMEOUT each): the
# holder path's worst case, which stays inside the hook's 30 s timeout. Rows left over wait for the next one.
RECONCILE_BUDGET = HOOK_TIMEOUT
HOLDER_DEADLINE = 10 + 2 * HOOK_TIMEOUT
NOT_SEAT = "not-seat"
monotonic = time.monotonic  # a module name, so a test can move the clock without touching `time`


def seat_wanted(data):
    """Whether this payload is one the seat path follows: a turn end, a prompt, the question tool (not a subagent's),
    or a Bash call that ran `orch-inbox waiting` (a prose ask's explicit on or off)."""
    event, tool = data.get("hook_event_name"), data.get("tool_name")
    if event in SEAT_EVENTS:
        return True
    if event not in CONTEXT_EVENTS:
        return False
    if tool == FORM_TOOL:
        return not data.get("agent_id")
    if tool == "Bash" and event == "PostToolUse":
        command = (data.get("tool_input") or {}).get("command") if isinstance(data.get("tool_input"), dict) else None
        return isinstance(command, str) and re.search(r"orch?-inbox\s+waiting", command) is not None
    return False


def seat_mark(entry, waiting, timeout=60):
    """Make a seat's row match `waiting`: one `SEAT_MARK` in front while it waits, stripped when not. Returns `marked`,
    `unmarked` or `unchanged`. Refuses (Stop, not transient) a row that is not a seat's: an orchestrator's name, one
    carrying the orchestrator's `? `, or one starting with `-`, with or without the seat mark in front. Never touches
    `? `, so a seat's unmark can never strip the orchestrator's mark."""
    name = entry.get("name")
    if not isinstance(name, str):
        raise Stop(EXIT_FAILED, "the workspace has no name")
    has = name.startswith(SEAT_MARK)
    bare = name[len(SEAT_MARK):] if has else name
    if not bare or orcname.parse(bare) is not None or bare.startswith(PREFIX) or bare.startswith("-"):
        raise Stop(EXIT_REFUSED, "%r is not a seat's row: the seat mark is not put on or taken off it" % name)
    if waiting and not has:
        rename(entry, SEAT_MARK + name, timeout)
        return "marked"
    if not waiting and has:
        rename(entry, bare, timeout)
        return "unmarked"
    return "unchanged"


def effort_rows(listing, mine):
    """The rows of `listing` that carry this effort's tag: the tag `T` of the holder's own workspace entry `mine`
    (`find`'s answer), whose name is
    `[orc] T` (or the legacy `T-orchestrator`, either with the mark in front) and which is tagged `T`. A roster row's
    `workspace=` is plain text any session can write, so the turn end renames only a row carrying this domain's tag
    (`create.md` tags each seat's workspace with it); a row naming an untagged workspace is left alone. The tag is the
    domain, not the effort: another effort in the same domain, or one whose workspaces kept the tag, carries it too,
    and its rows' seat mark can be flipped here (a name prefix only; their own hook puts it back). Empty when the own
    workspace is not in the listing or carries no tag it is named for: nothing is renamed on a guess."""
    parsed = orcname.parse(mine.get("name")) if mine else None
    if parsed is None or parsed[0] not in tag_set(mine.get("tags")):
        return []
    return [e for e in listing if parsed[0] in tag_set(e.get("tags"))]


def reconcile_seats(seats, listing, budget=RECONCILE_BUDGET, clock=time.monotonic):
    """The orchestrator's turn end: make every listed seat row match `seats` (`{workspace id: waiting}` from the core),
    so a mark a seat's own hook missed, or one left on a seat that died, is put right. Every rename shares `budget`
    seconds; no rename starts with less than one left. Never raises: a row that fails or is left over is tried again
    at the next turn end. Returns `[(workspace id, status)]` for each row it renamed."""
    done = []
    if not seats:
        return done
    end = clock() + budget
    for entry in listing:
        wid = entry.get("id")
        if not isinstance(wid, str) or wid not in seats:
            continue
        left = end - clock()
        if left < 1:
            break
        try:
            status = seat_mark(entry, seats[wid], min(HOOK_TIMEOUT, left))
        except Stop:
            continue
        if status != "unchanged":
            done.append((wid, status))
    return done


def core_data_dir(env):
    """The core plugin's data dir, from this plugin's (`.../orchestrator-paradev-<marketplace>` ->
    `.../orchestrator-<marketplace>`, the rule `hooks/gate.sh` uses), or None. The core's `waiting hook-sync` reads
    its session state there (a prompt's pending cron digests)."""
    head, sep, tail = (env.get("CLAUDE_PLUGIN_DATA") or "").rpartition(os.sep + "orchestrator-paradev-")
    return head + os.sep + "orchestrator-" + tail if sep and tail and os.sep not in tail else None


def waiting_sync(core, payload_text, env, timeout=10):
    """Run the core's `orch-inbox waiting hook-sync` by its full path with `payload_text` on stdin, in the core's data
    dir. Returns `(state, workspace)` (`workspace` None when the roster row names none) when this session is a
    registered seat; NOT_SEAT when it is not (exit 3), or the core is older than the subcommand (exit 2); None for a
    failure or a timeout, when the seat's state is unknown. Each is silent."""
    child = {k: v for k, v in env.items() if k != "CLAUDE_PLUGIN_DATA"}
    data = core_data_dir(env)
    if data:
        child["CLAUDE_PLUGIN_DATA"] = data
    try:
        proc = subprocess.run([sys.executable, os.path.join(core, "orch-inbox"), "waiting", "hook-sync"],
                              input=payload_text, capture_output=True, text=True, timeout=timeout, env=child)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode in (2, 3):
        return NOT_SEAT
    words = proc.stdout.split()
    if proc.returncode != 0 or len(words) != 2 or words[0] not in SEAT_STATES:
        return None
    return words[0], (None if words[1] == "-" else words[1])


def _digest(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def seat_cache_path(hook_script, env, workspace, session):
    """The mirror cache of `session` for `workspace`'s row: the state this session last put on it, or `idle` for a
    session that is not a seat there. Per session, so a second session in the same workspace never overwrites the
    seat's; the workspace's digest first, so `drop_row_caches` finds a row's caches. Named by digests, so no id is
    ever a path."""
    return os.path.join(data_dir(hook_script, env), SEAT_CACHE, "%s-%s" % (_digest(workspace), _digest(session)))


def drop_row_caches(hook_script, env, workspace):
    """Forget every session's cached state for `workspace`'s row, after the orchestrator's reconcile renamed it: its
    snapshot may have raced a seat's own rename, and a seat whose cache matches its state would never look again."""
    prefix = _digest(workspace) + "-"
    try:  # an unsafe data dir raises too: this runs in a `finally` and must not replace the holder's own result
        folder = os.path.join(data_dir(hook_script, env), SEAT_CACHE)
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.startswith(prefix):
            drop_cache(os.path.join(folder, name))


def read_cache(path):
    """The cached state, or None: missing, a link, unreadable or not a state."""
    try:
        fd = os.open(path, os.O_RDONLY | privatefs.NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            text = fh.read(64).decode("utf-8", "replace").strip()
    except OSError:
        return None
    return text if text in SEAT_STATES else None


def write_cache(path, state, now=None):
    """Store `state` for the row; prunes entries older than 14 days (a workspace archived long ago). A cache that
    cannot be written costs one `superset` listing per hook, nothing else."""
    try:
        folder = os.path.dirname(path)
        privatefs.make_dirs(folder)
        prune_older(folder, SEAT_CACHE_KEEP_SECONDS, time.time() if now is None else now)
        privatefs.write_replace(path, state.encode("utf-8"))
    except OSError:
        pass


def drop_cache(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def run_seat(raw, data, core, hook_script, env):
    """The seat path: ask the core for this session's seat state and the roster row's workspace, and make that row
    match, only when it is the row this session runs in (`SUPERSET_WORKSPACE_ID`): the row the roster gives the seat
    AND the session's own, so no session marks another's row. A `superset` call only when the state differs from the
    mirror cache. A prompt only ever answers, so it skips the core only when the cache says `idle`: a missing cache
    (a failure dropped it, the prune, or the orchestrator's reconcile) asks, so a mark the reconcile put on is still
    stripped. A session whose own mark is on a row it no longer holds takes it off; it never strips one it did not
    put on. Silent on every path: the orchestrator's turn end puts a missed row right."""
    here, session = env.get("SUPERSET_WORKSPACE_ID"), data.get("session_id")
    if not here:
        return
    cache = seat_cache_path(hook_script, env, here, session)
    cached = read_cache(cache)
    if data.get("hook_event_name") == "UserPromptSubmit" and cached == "idle":
        return
    got = waiting_sync(core, raw, env)
    if got is None:
        drop_cache(cache)  # the state is unknown: the next prompt asks again
        return
    if got == NOT_SEAT or got[1] != here:
        if cached != "waiting":  # nothing of this session's on this row, so a prompt here asks nothing
            if cached != "idle":
                write_cache(cache, "idle")
            return
        state = "idle"  # this session's own mark on a row it no longer holds (retired, or its row moved): take it off
    else:
        state = got[0]
    if cached == state:
        return
    try:
        listing = entries(timeout=HOOK_TIMEOUT)
        if not any(e.get("id") == here for e in listing):
            drop_cache(cache)  # archived or gone: nothing to mirror
            return
        seat_mark(find(listing, here), state == "waiting", HOOK_TIMEOUT)
    except Stop as stop:
        if stop.code == EXIT_REFUSED:  # not a seat's row: no rename can change that, so do not list again
            write_cache(cache, state)
        else:
            drop_cache(cache)  # unknown: the next event, a prompt included, tries again
        return
    write_cache(cache, state)


def run_retrier(records, hook_script, plugin_root, env, sleep=time.sleep):
    """The detached retrier for `records`: one per folder, session and row (its lock), gated on the session id it was
    started with (`ORCH_MARK_SESSION`), marking the row `ORCH_MARK_WORKSPACE` names when a by-hand run that took its
    row from the roster started it, else the env/cwd row; stops once the row is right, the session no longer holds the address online, a failure
    needs a fix, or the attempts run out."""
    session = env.get("ORCH_MARK_SESSION")
    core = core_bin(plugin_root, env)
    if not session or not core:
        return
    workspace = env.get(WORKSPACE_ENV) or None
    try:
        lock = take_lock(retry_lock_path(hook_script, env, records, session, workspace))
    except OSError:
        return  # the lock folder is not ours or not writable: no retrier, as on any other lock failure
    if lock is None:
        return  # one retrier per records folder, session and row
    attempt = retry_attempt(core, json.dumps({"session_id": session, "hook_event_name": "Retry"}), records, env,
                            workspace)
    with lock:
        retry(attempt, sleep)


VERIFY_ROUNDS = 3


def retry_attempt(core, payload, records, env=None, workspace=None):
    """The retrier's `attempt()`: read the count, mark, then read the count and the row again, and say `done` only
    when the row matches the count read after the write. A question filed between the first read and the write
    would otherwise leave the form open with no mark (the stale count wins the write). A mismatch re-marks at once,
    up to `VERIFY_ROUNDS` times, then `again` (the next try is a minute on)."""
    env = os.environ if env is None else env

    def synced():
        got = hook_sync(core, payload, env)
        if got is None or os.path.realpath(got[0]) != os.path.realpath(records):
            return None
        return got[1]

    def attempt():
        try:
            count = synced()
            if count is None:
                return "refused"  # a re-seat, a clear, a close: this session no longer holds the address online
            for _ in range(VERIFY_ROUNDS):
                mark(count, workspace, timeout=HOOK_TIMEOUT)
                count = synced()
                if count is None:
                    return "refused"
                name = find(entries(timeout=HOOK_TIMEOUT), workspace).get("name")
                if isinstance(name, str) and name.startswith(PREFIX) == (count > 0):
                    return "done"  # the row matches the count read after the write (0 open needs no prefix)
            return "again"
        except Stop as stop:
            return "again" if stop.transient else "failed"
    return attempt

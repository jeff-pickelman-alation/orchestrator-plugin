"""Per-session state files, written by the session-state hook and read by the check-in.

One file per session: <data dir>/sessions/<session_id>.json (the directory 0700, each file 0600: they hold the last
assistant line). The hook calls `record`; readers call `load_all` and `interactive`. See docs/design.md for what the
fields mean and docs/platform-notes.md for the hook inputs they come from.
"""
from __future__ import annotations

import calendar
import contextlib
import fcntl
import json
import os
import re
import subprocess
import time

from . import config, pointer, private, seatwait

VERSION = 1
SESSION_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
PRUNE_AFTER = 14 * 86400
TERMINALS_KEPT = 5
# Headless runs: `sdk-cli` is the print-mode entrypoint probed on Claude Code 2.1.335; the SDK entrypoints share it.
PRINT_ENTRYPOINT_PREFIX = "sdk-"
LOCK_TRIES = 200
LOCK_WAIT = 0.01  # about 2 s in all: a dropped stop or prompt leaves the turn wrong until the next event
MAX_COUNT = 10 ** 6
NOFOLLOW = private.NOFOLLOW
# The latest Stop's pending cron prompts, kept as digests: a later prompt equal to one is a timer fire, not the partner
# (docs/platform-notes.md, "Turn starts"). Capped so a session with many crons keeps a small file.
CRON_PROMPTS_KEPT = 20
_DIGEST = re.compile(r"[0-9a-f]{40}")

START_EVENTS = {"startup": "start", "resume": "resume", "clear": "clear", "compact": "compact", "fork": "fork"}
HOOK_EVENTS = {
    "UserPromptSubmit": "prompt",
    "Stop": "stop",
    "StopFailure": "stop-failure",
    "SessionEnd": "end",
}
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]")
# C0 and C1 controls, bidi overrides and isolates, line and paragraph separators, zero-width and BOM characters
_CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u200b-\\u200f\\u2028-\\u202e\\u2060-\\u2069\\ufeff]")
_PS_ROW = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\w{3} \w{3} +\d{1,2} \d\d:\d\d:\d\d \d{4})\s+(.*)$")


def is_session_id(value):
    """Whether `value` is a session id the plugin's files may be named by: 1-64 letters, digits and hyphens, so it is
    never a path. `gate.sh` (`named`) holds the same rule in shell."""
    return isinstance(value, str) and SESSION_ID.fullmatch(value) is not None


def session_path(data_dir, folder, session):
    """`<data_dir>/<folder>/<session>`, the per-session file a marker or record is kept in, or None when there is no
    `data_dir` or `session` is not an id that can name a file (`is_session_id`)."""
    if not data_dir or not is_session_id(session):
        return None
    return os.path.join(data_dir, folder, session)


def is_headless_entrypoint(entry):
    """Whether a `CLAUDE_CODE_ENTRYPOINT` value names a headless (print or SDK) session. The one place the prefix
    is tested, so the seat detection and the migration notice cannot disagree."""
    return isinstance(entry, str) and entry.startswith(PRINT_ENTRYPOINT_PREFIX)


def sessions_dir(data_dir):
    return os.path.join(data_dir, "sessions")


def _cleaned(text, pattern, limit):
    if not isinstance(text, str):
        return ""
    text = pattern.sub("", _ANSI.sub("", text))
    if len(text) > limit:
        text = text[: max(limit - 1, 0)] + "\u2026"
    return text


def sanitise(text, limit):
    """`text` to show: ANSI escape sequences, control characters and every character with no glyph (`pointer.HIDDEN`)
    removed, then cut with an ellipsis to `limit` characters. A removed character takes no room in the limit. An emoji
    spelled with a variation selector or a joiner loses it. A value that is compared or opened later goes through
    `stored`."""
    return _cleaned(text, pointer.HIDDEN, limit)


def stored(text, limit):
    """`text` to keep and compare later (a folder, a terminal id, an entrypoint): as `sanitise`, but only the characters of
    `_CONTROL` are removed, so a folder whose name holds a variation selector, as many emoji do, still names it."""
    return _cleaned(text, _CONTROL, limit)


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def default_ps(env, timeout=10):
    """The one `ps` call: every process's pid, ppid, start and argv. None when it fails. `timeout` bounds it in seconds
    (the SessionStart dispatcher passes a smaller one so its whole run stays inside the hook's own timeout)."""
    full = dict(os.environ)
    full.update(env)
    try:
        proc = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,ppid=,lstart=,args="], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=full, universal_newlines=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _claude_process(ps, ppid):
    """(pid, lstart) of the Claude process: the hook's parent when it is `claude`, else the nearest ancestor that
    is. None when `ps` fails or no such process is found."""
    text = ps({"LC_ALL": "C", "TZ": "UTC"})  # lstart is zone-dependent; the check-in reads it the same way
    if not text:
        return None
    table = {}
    for line in text.splitlines():
        match = _PS_ROW.match(line)
        if match:
            table[int(match.group(1))] = (int(match.group(2)), match.group(3), match.group(4))
    cur = ppid
    for _ in range(64):
        row = table.get(cur)
        if row is None:
            return None
        parent, lstart, args = row
        argv = args.split()  # an executable path containing a space is not recognised (known limitation)
        if argv and os.path.basename(argv[0]) == "claude":
            return cur, lstart
        if parent == cur or parent <= 0:
            return None
        cur = parent
    return None


def _prune(directory, now):
    try:
        names = os.listdir(directory)
    except OSError:
        return
    present = set(names)
    for name in names:
        path = os.path.join(directory, name)
        try:
            if now - os.path.getmtime(path) <= PRUNE_AFTER:
                continue
            if name.endswith(".json"):
                os.remove(path)
                try:
                    os.remove(path[: -len(".json")] + ".lock")  # a lock goes with its own file
                except OSError:
                    pass
            elif ".json.tmp." in name:  # left by a write killed before its rename
                os.remove(path)
            elif name.endswith(".lock") and name[: -len(".lock")] + ".json" not in present:
                os.remove(path)  # an orphan: its file is gone; a lock beside a live file is never pruned alone
        except OSError:
            continue


def _count(value):
    if isinstance(value, list):
        value = len(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return min(max(value, 0), MAX_COUNT)
    return None


_STR_KEYS = ("event", "at", "turn_at", "prompt_at", "error", "reason", "last", "transcript_path", "terminal", "cwd",
             "pid_start", "session")


def _normalise(prior):
    """The prior file with every wrong-typed field dropped (a hand-edited or corrupt file must not freeze the
    session's state: the next write repairs it)."""
    out = {}
    for key in _STR_KEYS:
        if isinstance(prior.get(key), str):
            out[key] = prior[key]
    out["turn"] = prior["turn"] if prior.get("turn") in ("open", "closed") else "closed"
    for key in ("pid", "background_tasks", "session_crons"):
        value = prior.get(key)
        if config.count_or_none(value) is not None:
            out[key] = value
    crons = prior.get("cron_prompts")
    if isinstance(crons, list):
        kept = [h for h in crons if isinstance(h, str) and _DIGEST.fullmatch(h)][:CRON_PROMPTS_KEPT]
        if kept:
            out["cron_prompts"] = kept
    before = prior.get("terminals_before")
    if isinstance(before, list):
        kept = [{"id": stored(t["id"], 128), "until": t["until"]} for t in before
                if isinstance(t, dict) and isinstance(t.get("id"), str) and isinstance(t.get("until"), str)]
        if kept:
            out["terminals_before"] = kept
    marker = prior.get("marker")
    if isinstance(marker, dict):
        entry = marker.get("entrypoint")
        scratch = marker.get("scratchpad")
        out["marker"] = {"scratchpad": scratch if isinstance(scratch, bool) else None,
                         "entrypoint": entry if isinstance(entry, str) else None}
    return out


def _build(prior, payload, env, at, event, found):
    prior = _normalise(prior)
    state = dict(prior)
    state["v"] = VERSION
    state["session"] = payload["session_id"]
    state["event"] = event
    state["at"] = at
    state.setdefault("turn", "closed")

    if event == "prompt":
        state["turn"] = "open"
        state["turn_at"] = at
        state["prompt_at"] = at
        state.pop("error", None)
    elif event in ("stop", "stop-failure", "end"):
        if event != "end" and state["turn"] == "closed" and prior.get("turn_at"):
            state["prompt_at"] = prior["turn_at"]  # no prompt fired for this turn: it began at the previous close
        state["turn"] = "closed"
        state["turn_at"] = at
        if event == "stop":
            state.pop("error", None)
        if event == "stop-failure":
            error = sanitise(payload.get("error"), 30)
            if error:
                state["error"] = error
            else:
                state.pop("error", None)
        if event == "end":
            reason = sanitise(payload.get("reason"), 30)
            if reason:
                state["reason"] = reason
            else:
                state.pop("reason", None)
    if event in ("stop", "stop-failure"):
        message = payload.get("last_assistant_message")
        state.pop("last", None)  # the latest Stop's line, or none
        if isinstance(message, str):
            for line in message[:4096].splitlines():
                line = sanitise(line, 80)
                if line.strip():  # tested once cleaned: a line may hold only characters that show nothing
                    state["last"] = line
                    break
    if event == "stop":
        for key in ("background_tasks", "session_crons"):  # from the latest Stop: absent there, absent here
            count = _count(payload.get(key))
            if count is None:
                state.pop(key, None)
            else:
                state[key] = count
        crons = payload.get("session_crons")
        digests = [seatwait.prompt_hash(c["prompt"]) for c in crons if isinstance(c, dict)
                   and isinstance(c.get("prompt"), str)] if isinstance(crons, list) else []
        if digests:
            state["cron_prompts"] = digests[:CRON_PROMPTS_KEPT]
        else:
            state.pop("cron_prompts", None)

    if isinstance(payload.get("transcript_path"), str):
        # kept as given (a path is compared and opened later), length-capped; the check-in sanitises it on print
        state["transcript_path"] = payload["transcript_path"][:1024]
    if isinstance(payload.get("cwd"), str):
        state["cwd"] = stored(payload["cwd"], 512)

    terminal = stored(config.backend_terminal(env) or "", 128) or None
    before = list(prior.get("terminals_before", []))
    old = prior.get("terminal")
    if terminal and old and old != terminal:
        before = [t for t in before if t["id"] != old] + [{"id": old, "until": at}]
    before = [t for t in before if t["id"] != terminal]  # the current terminal is never also an earlier one
    if before:
        state["terminals_before"] = before[-TERMINALS_KEPT:]
    else:
        state.pop("terminals_before", None)
    if terminal:
        state["terminal"] = terminal
    else:
        state.pop("terminal", None)

    if event in ("start", "resume", "clear", "compact", "fork"):  # every SessionStart: a resume is a new process
        state.pop("pid", None)
        state.pop("pid_start", None)
        if found:
            state["pid"], state["pid_start"] = found

    old_marker = prior.get("marker") if isinstance(prior.get("marker"), dict) else {}
    entry = env.get("CLAUDE_CODE_ENTRYPOINT") or old_marker.get("entrypoint") or None
    if payload.get("scratchpad_dir") or old_marker.get("scratchpad") is True:
        scratchpad = True
    elif is_headless_entrypoint(entry):
        scratchpad = False
    else:
        # An absent key proves nothing: later Claude Code versions omit it for interactive sessions. A `false` stored
        # by an earlier version is recomputed here on the session's next hook event; there is no migration.
        scratchpad = None
    state["marker"] = {"scratchpad": scratchpad,
                       "entrypoint": stored(entry, 64) if entry else None}
    return state


def record(data_dir, payload, env, now, ps=default_ps, ppid=None, prune=True):
    """Fold one hook event into the session's state file. Never raises for a bad session id; a lock that stays
    held skips the write silently. A start event also prunes the folder's old records unless `prune` is False (a data
    dir the caller cannot vouch for: `pointer.own_data_dir`)."""
    if not isinstance(payload, dict):
        return
    sid = payload.get("session_id")
    if not is_session_id(sid):
        return
    name = payload.get("hook_event_name")
    if name == "SessionStart":
        source = payload.get("source")
        # a payload's source can be any JSON value, and only a string can key the table
        event = START_EVENTS.get(source, "start") if isinstance(source, str) else "start"
    elif isinstance(name, str) and name in HOOK_EVENTS:
        event = HOOK_EVENTS[name]
    else:
        return
    directory = sessions_dir(data_dir)
    if not safe_dir(directory):
        return
    starts = event in ("start", "resume", "clear", "compact", "fork")
    found = _claude_process(ps, os.getppid() if ppid is None else ppid) if starts else None  # before the lock
    if starts and prune:
        _prune(directory, now)
    tmp = None
    with locked(directory, sid) as held:
        if not held:
            return
        path = os.path.join(directory, sid + ".json")
        try:
            state = _build(config.load_json_object(path) or {}, payload, env, _iso(now), event, found)
            tmp = "%s.tmp.%d" % (path, os.getpid())
            try:
                os.unlink(tmp)
            except OSError:
                pass
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            os.replace(tmp, path)
            tmp = None
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


@contextlib.contextmanager
def locked(directory, sid, tries=LOCK_TRIES):
    """Hold the session's own lock file (`<sid>.lock`, beside its state file) for the block; yields True when held,
    False when it stayed held by someone else for `tries` attempts of `LOCK_WAIT` seconds."""
    lock_fd = os.open(os.path.join(directory, sid + ".lock"), os.O_CREAT | os.O_RDWR | NOFOLLOW, 0o600)
    try:
        for _ in range(tries):
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(LOCK_WAIT)
        else:
            yield False
            return
        yield True
    finally:
        os.close(lock_fd)


safe_dir = private.safe_dir  # one home and one semantic: a symlink or another user's folder is refused, ours is made 0700


def load(data_dir, session):
    """The session's state file as a dict, or None: no file, an unsafe session id, or a file that does not parse."""
    if not is_session_id(session):
        return None
    return config.load_json_object(os.path.join(sessions_dir(data_dir), session + ".json"))


def drop_process(data_dir, session, tries=20):
    """Remove `pid` and `pid_start` from the session's state (a restart or resume is a new process, and a `ps` that
    was skipped cannot say which). Waits at most `tries` x `LOCK_WAIT` for the lock; a state that does not exist or
    a lock that stays held is left alone."""
    directory = sessions_dir(data_dir)
    path = os.path.join(directory, session + ".json")
    if not os.path.exists(path):
        return
    with locked(directory, session, tries=tries) as held:
        state = config.load_json_object(path) if held else None
        if state is None or ("pid" not in state and "pid_start" not in state):
            return
        state.pop("pid", None)
        state.pop("pid_start", None)
        tmp = "%s.tmp.%d" % (path, os.getpid())
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, path)


def prompt_at(data_dir, session):
    """When the session's current turn began (the state file's `prompt_at`, `YYYY-MM-DDTHH:MM:SSZ`), or None: no
    file, an unsafe session id, or a value that is not text."""
    if not is_session_id(session):
        return None
    state = config.load_json_object(os.path.join(sessions_dir(data_dir), session + ".json"))
    value = state.get("prompt_at") if state else None
    return value if isinstance(value, str) else None


def process_started(state):
    """When the session's Claude process started, in seconds since the epoch: its `pid_start` (`ps -o lstart=` under
    PS's `LC_ALL=C TZ=UTC`, as `record` wrote it at the last SessionStart), or None when the state has none or it does
    not parse. Whole seconds: `lstart` drops the fraction."""
    return lstart_seconds(state.get("pid_start") if isinstance(state, dict) else None)


def lstart_seconds(value):
    """A `ps -o lstart=` string read as UTC (`Fri Dec 18 22:38:41 2026`), in seconds since the epoch, or None when it
    is not text or does not parse. The form `record` writes and Claude Code's session registry keeps (`procStart`)."""
    if not isinstance(value, str):
        return None
    try:
        return calendar.timegm(time.strptime(" ".join(value.split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def load_all(data_dir):
    """(states, unreadable): every readable state file; files that do not parse as an object are counted."""
    directory = sessions_dir(data_dir)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return [], 0
    states, unreadable = [], 0
    for name in names:
        if not name.endswith(".json"):
            continue
        data = config.load_json_object(os.path.join(directory, name))
        if data is None:
            unreadable += 1
        else:
            states.append(data)
    return states, unreadable


def interactive(state):
    """True for an interactive session, False for a headless one, None when the state cannot tell.

    Probed rule (Claude Code 2.1.335): `scratchpad_dir` is in the stdin of every interactive event and of no
    headless one, and the headless runs carry the print-mode entrypoint. A later version omits `scratchpad_dir` from
    interactive sessions, so `record` marks a session headless only on an `sdk-*` (print-mode) entrypoint and
    otherwise leaves it unknown.
    """
    marker = state.get("marker") if isinstance(state, dict) else None
    if not isinstance(marker, dict) or not isinstance(marker.get("scratchpad"), bool):
        return None
    return marker["scratchpad"]

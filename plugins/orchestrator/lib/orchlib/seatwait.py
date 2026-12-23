"""A seat waiting on the partner in its own pane: the state the orchestrator's footer counts.

A seat registers once per session (`orch-mark --dir <records> --from <seat>`), and the hooks of that session move its
entry between two folders of the records folder:

  <records>/waiting/<from>          waiting on the partner (the footer counts these names, opening nothing)
  <records>/waiting/.idle/<from>    registered, not waiting

The entry's text is fixed at registration (`session:`, `mode:`, `registered:`); its state is the folder it is in and
the time it entered that state is its mtime. A move is one `os.rename`, so an entry is always in exactly one place, and
two writers that race (two hooks of one session firing close together, or a hook and the check-in's prune) never leave
it in both folders or in neither. Nothing
here takes the records lock: a caller that must be consistent with the roster (a registration, a retire, the
check-in's prune) holds `address.locked` around the call, and the hooks need none. Names are the roster row's `from`,
held to `SEAT_RE`; a dot name (`.idle`, `.tmp`) never matches it, so neither is ever counted.

Light on purpose: the footer imports it (`count_waiting`) on every status-line render.
"""
from __future__ import annotations

import hashlib
import os
import re
import time

from orchlib import private

SEAT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FOLDER = "waiting"
IDLE = ".idle"
STAGE = ".tmp"
MODES = ("ask", "every-turn")
FORM_TOOL = "AskUserQuestion"
# A turn the partner did not type: a background task's exit and a peer message start with these (docs/platform-notes.md,
# "Turn starts"). A timer fire carries its cron's own prompt, so it is told apart by `cron_hashes` instead.
NOT_THE_PARTNER = ("<task-notification>", "<cross-session-message")


def waiting_dir(records):
    return os.path.join(records, FOLDER)


def idle_dir(records):
    return os.path.join(records, FOLDER, IDLE)


def valid(seat):
    return isinstance(seat, str) and SEAT_RE.match(seat) is not None


def prompt_hash(text):
    """The digest the session state keeps for a pending cron's prompt (and compares a prompt with)."""
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def count_waiting(records):
    """How many seats wait in `records`: the `SEAT_RE` names in `waiting/`. 0 when the folder is missing; an unlistable
    folder raises OSError."""
    try:
        return sum(1 for name in os.listdir(waiting_dir(records)) if SEAT_RE.match(name))
    except FileNotFoundError:
        return 0


def _parse(text):
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("session", "mode", "registered"):
            fields[key.strip()] = value.strip()
    return fields


def _read_file(path):
    """The entry's fields, or None when it is missing, not a regular file or unreadable. A link is never followed."""
    try:
        fd = os.open(path, os.O_RDONLY | private.NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            text = fh.read(4096).decode("utf-8", "replace")
    except OSError:
        return None
    return _parse(text)


def read(records, seat):
    """`(state, fields, mtime)` for `seat` (`state` `waiting` or `idle`), or None when it has no entry or an invalid
    name. Looks in `waiting/` first: a move is a rename, so at most one of the two holds it."""
    if not valid(seat):
        return None
    for state, folder in (("waiting", waiting_dir(records)), ("idle", idle_dir(records))):
        path = os.path.join(folder, seat)
        fields = _read_file(path)
        if fields is not None:
            try:
                mtime = os.lstat(path).st_mtime
            except OSError:
                continue
            return state, fields, mtime
    return None


def entries(records):
    """Every entry in `records`, sorted by seat: `(seat, state, fields, mtime)`. Missing folders are empty."""
    found = {}
    for state, folder in (("idle", idle_dir(records)), ("waiting", waiting_dir(records))):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not SEAT_RE.match(name):
                continue
            path = os.path.join(folder, name)
            fields = _read_file(path)
            if not fields or not fields.get("session"):
                continue  # not an entry this module wrote
            try:
                found[name] = (name, state, fields, os.lstat(path).st_mtime)  # waiting is read last and wins
            except OSError:
                pass
    return [found[k] for k in sorted(found)]


def register(records, seat, session, mode, now=None):
    """Write `seat`'s entry, idle, for `session`, replacing any earlier one (a `/clear` gives a new session id). The
    caller has checked the seat against the roster under the records lock. Raises ValueError for a bad name or mode."""
    if not valid(seat):
        raise ValueError("not a seat name: %r" % seat)
    if mode not in MODES:
        raise ValueError("not a mode: %r" % mode)
    now = time.time() if now is None else now
    stage = os.path.join(waiting_dir(records), STAGE)
    private.make_dirs(stage)
    private.make_dirs(idle_dir(records))
    text = "session: %s\nmode: %s\nregistered: %s\n" % (
        session, mode, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)))
    private.write_replace(os.path.join(idle_dir(records), seat), text.encode("utf-8"), stage_dir=stage)
    try:
        os.unlink(os.path.join(waiting_dir(records), seat))
    except FileNotFoundError:
        pass


def move(records, seat, state, now=None):
    """Move `seat`'s entry to `state` (`waiting` or `idle`) and stamp its mtime. Returns True when it moved, False
    when it was already there or has no entry."""
    if not valid(seat):
        return False
    src, dst = ((idle_dir(records), waiting_dir(records)) if state == "waiting"
                else (waiting_dir(records), idle_dir(records)))
    try:
        os.rename(os.path.join(src, seat), os.path.join(dst, seat))
    except OSError:
        return False
    try:
        os.utime(os.path.join(dst, seat), None if now is None else (now, now))
    except OSError:
        pass  # moved on again by another hook in between: its state stands
    return True


def remove(records, seat):
    """Delete `seat`'s entry from both folders (a retire). Returns how many files went; a bad name removes nothing."""
    if not valid(seat):
        return 0
    gone = 0
    for folder in (waiting_dir(records), idle_dir(records)):
        try:
            os.unlink(os.path.join(folder, seat))
            gone += 1
        except OSError:
            pass
    return gone


def rename(records, old, new):
    """Carry `old`'s entry to the name `new` in the state it is in (the roster row's `from` changed); an entry already
    under `new` gives way. Returns True when one moved; a bad name, the same name or no entry moves nothing."""
    if not (valid(old) and valid(new)) or old == new:
        return False
    if read(records, old) is None:
        return False
    remove(records, new)
    for folder in (waiting_dir(records), idle_dir(records)):
        try:
            os.rename(os.path.join(folder, old), os.path.join(folder, new))
            return True
        except OSError:
            continue  # not in this folder, or a hook moved it meanwhile: try the other one
    return False


def target(event, payload, mode, cron_hashes=()):
    """The state a hook event moves a registered seat to: `waiting`, `idle`, or None (no change).

    The question tool opening (not a subagent's) is a wait and its return an answer; a turn end is a wait for a seat in
    `every-turn` mode (an interactive seat, whose turns end on a question or a step for the partner); a prompt the partner typed is an answer,
    and a session end leaves nobody to wait on. A prompt that is a background task's exit, a peer message or a pending
    cron's prompt (`cron_hashes`: the digests the session's previous Stop listed) changes nothing."""
    tool = payload.get("tool_name")
    if event in ("PreToolUse", "PostToolUse"):
        if tool != FORM_TOOL or payload.get("agent_id"):
            return None
        return "waiting" if event == "PreToolUse" else "idle"
    if event in ("Stop", "StopFailure"):
        return "waiting" if mode == "every-turn" else None
    if event == "UserPromptSubmit":
        prompt = payload.get("prompt")
        if isinstance(prompt, str):
            if prompt.lstrip().startswith(NOT_THE_PARTNER):
                return None
            if prompt_hash(prompt) in set(cron_hashes or ()):
                return None
        return "idle"
    if event == "SessionEnd":
        return "idle"
    return None


def apply(domains, payload, cron_hashes=(), now=None):
    """Apply one hook payload to every entry registered for its session across `domains` (records folder paths).
    Returns `[(records, seat, state)]` for each entry that moved. Never raises for a bad payload."""
    if not isinstance(payload, dict):
        return []
    session, event = payload.get("session_id"), payload.get("hook_event_name")
    if not isinstance(session, str) or not session or not isinstance(event, str):
        return []
    moved = []
    for records in domains:
        for seat, state, fields, _mtime in entries(records):
            if fields.get("session") != session:
                continue
            want = target(event, payload, fields.get("mode"), cron_hashes)
            if want and want != state and move(records, seat, want, now):
                moved.append((records, seat, want))
    return moved

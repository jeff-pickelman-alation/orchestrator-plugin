"""A backend preset's view of the seats waiting on the partner, for a mark on each seat's own sidebar row.

Two readers, one per side of the mark:

- `orch-inbox waiting hook-sync` (`hook_sync_main`): a seat session's hook asks for its own state. It applies the
  payload's transition first (`seatwait.apply`, idempotent with the core's own hooks, so the order the hooks of one
  event run in does not matter), then prints `<state> <workspace>`: `waiting` or `idle`, and the roster row's
  `workspace=` (`-` when the row has none).
- `orch-questions hook-sync` with `ORCH_HOOK_SYNC_SEATS=1` (`seats_waiting`): the orchestrator's hook reads every seat
  row's state at its own turn end and puts the sidebar right, so a seat that died with its row marked is cleared there.

Light until it has work: `hook_sync_main` runs at every turn end of every marked session with a backend preset, so
this module imports only `json`, `os`, `questioncount` and `seatwait` at the top. The session state (a prompt's cron
digests) and the roster (the row's workspace) load only once an entry registered for the payload's session is found.
"""
from __future__ import annotations

import json
import os

from orchlib import config, questioncount, seatwait


def domains(env):
    """The real paths of every records folder under the records root (the footer's own scan). Empty with no root."""
    root = questioncount.records_root(env)
    if root is None:
        return []
    return [os.path.realpath(d.path) for d in questioncount.scan(root)]


def cron_hashes(payload, data_dir):
    """The digests of the pending cron prompts the session's previous Stop listed, for a `UserPromptSubmit` payload
    (a timer fire's prompt is not the partner's answer); empty for any other event or with no data dir."""
    if payload.get("hook_event_name") != "UserPromptSubmit" or not data_dir:
        return ()
    from orchlib import sessionstate  # only a prompt needs it

    state = sessionstate.load(data_dir, payload.get("session_id")) or {}
    return state.get("cron_prompts") or ()


def registered(found, session):
    """`(records, seat)` for the entry registered to `session` in one of the folders `found`, or None. A registration
    drops the session's entries everywhere else, so there is at most one."""
    for records in found:
        for seat, _state, fields, _mtime in seatwait.entries(records):
            if fields.get("session") == session:
                return records, seat
    return None


def seat_workspace(records, seat):
    """The `workspace=` of the live seat row whose `from` is `seat`, or None."""
    from orchlib import roster  # only a registered seat needs it

    r = roster.read(records)
    for row in (r.seats if r is not None else ()):
        if row.get("from") == seat and row.get("workspace"):
            return row["workspace"]
    return None


def seats_waiting(records):
    """`{workspace id: waiting}` for every roster row that names a workspace: a live seat row is True while its
    `from` has a waiting entry, and a retired row is False, so a mark left on a retired seat's row is stripped. Two
    rows on one workspace: True when either waits."""
    from orchlib import roster

    r = roster.read(records)
    out = {}
    if r is None:
        return out
    for row in r.retired:
        if row.get("workspace"):
            out.setdefault(row["workspace"], False)
    for row in r.seats:
        workspace = row.get("workspace")
        if not workspace:
            continue
        got = seatwait.read(records, row["from"]) if row.get("from") else None
        out[workspace] = out.get(workspace, False) or (got is not None and got[0] == "waiting")
    return out


def hook_sync_main(raw, env, script):
    """`orch-inbox waiting hook-sync` on the hook payload `raw`: `(exit code, stdout, stderr)`. 0 with one line,
    `<state> <workspace>`, when the payload's session is a registered seat; 3 and nothing when it is not (or there is
    no records root, or it is not the session this runs in); 2 for a payload that is not a JSON object; 1 and one line for any other failure, so a preset's
    hook reads a reason, never a traceback. `script` locates the core's data dir when `CLAUDE_PLUGIN_DATA` is unset."""
    try:
        payload = json.loads(raw or "null")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return 2, "", "orch-inbox: waiting hook-sync reads a hook payload (a JSON object) on stdin\n"
    session = payload.get("session_id")
    # a payload naming another session than the one this runs in is forged: seat ids are readable in the records
    if not isinstance(session, str) or not session or config.foreign_session(session, env):
        return 3, "", ""
    try:
        found = registered(domains(env), session)
        if found is None:
            return 3, "", ""
        records, seat = found
        from orchlib import pointer

        seatwait.apply([records], payload, cron_hashes(payload, pointer.data_dir_for(None, env, script)))
        got = seatwait.read(records, seat)
        if got is None or got[1].get("session") != session:  # retired or re-registered in between
            return 3, "", ""
        workspace = seat_workspace(records, seat)
    except Exception as exc:  # one line for the preset's hook
        return 1, "", "orch-inbox: waiting hook-sync failed: %s: %s\n" % (type(exc).__name__, exc)
    return 0, "%s %s\n" % (got[0], workspace or "-"), ""

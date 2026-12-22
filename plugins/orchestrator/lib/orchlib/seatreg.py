"""A seat's waiting entry against the rest of the records folder: who may register one, how the hooks keep it true,
and what the check-in prunes. `seatwait` holds the entry itself and stays light for the footer; this module reads the
roster, the address and the session state, so the footer never imports it.

A registration binds a session to a live `seat` row's `from` in a records folder under the records root (the only
folders the footer and the hooks look in). It is refused for an unmarked session, for the session the address names
(the orchestrator asks through `orch-questions`), for a `from` no live seat row carries, for a row that names where
its session runs (`activation.bound`) when this session is not there (`activation.binds`), and for a seat a live other
session holds unless the row places this session by terminal or workspace (a re-seat's successor).
"""
from __future__ import annotations

import os
import time

from orchlib import activation, address, procs, roster, seathook, seatwait, sessionstate

# How a row may place a session that then takes the seat from a live holder: where a re-seat starts the successor, as
# the backend reports it. A worktree or branch match comes from the caller's own directory, which a `cd` sets, so it
# binds a session to a free seat but never displaces a running one.
DISPLACES = ("terminal", "workspace")


class Refused(Exception):
    """The registration is not allowed: one line saying why."""


domains = seathook.domains


def live_froms(r):
    """The `from` of every live seat row of roster `r` (a retired row keeps no `from`)."""
    return {row["from"] for row in r.seats if row.get("from")}


def register(records, seat, session, mode, data_dir, env, cwd=None, now=None, snapshot=procs.snapshot,
             trusted=True):
    """Register `session` as seat `seat` (a roster `from`) in `records`, idle, under the records lock. Any other entry
    of the same session goes, in this folder and in every other one under the records root: a session holds one seat.
    `env` and `cwd` say where the session runs (`activation.identity`); `data_dir` holds the session states the
    holder's liveness is read from, so the caller passes the hooks' own; `trusted` False says it could not tell that
    `data_dir` is theirs, and then any other holder counts as running. `snapshot()` probes the processes, outside
    the lock: it runs `ps` and a cwd probe, and every question and waiting hook contends on that lock. Raises Refused
    (one line) when it is not allowed, ValueError for a bad seat name or mode."""
    if mode not in seatwait.MODES:
        raise ValueError("not a mode: %r" % mode)
    if not seatwait.valid(seat):
        raise ValueError("not a seat name: %r" % seat)
    if not activation.is_marked(data_dir, session):
        raise Refused("session %s is not marked: run orch-mark without --from first" % session)
    real = os.path.realpath(records)
    found = domains(env)
    if real not in found:
        raise Refused("%s is not a records folder under the records root, where the footer looks" % records)
    ident = activation.identity(env, {"cwd": cwd} if cwd else {}, None)
    holder = _holder(real, seat)
    live = holder not in (None, session) and (not trusted or _live(data_dir, holder, session, snapshot))
    with address.locked(real):
        try:
            addr = address.read(real)
        except (address.BadInput, OSError, UnicodeDecodeError) as exc:
            raise Refused("cannot read the address file: %s" % exc)
        if addr and addr.get("session") == session:
            raise Refused("session %s is the orchestrator's (the address names it): it asks through orch-questions"
                          % session)
        try:
            r = roster.read(real)
        except (roster.RosterError, OSError) as exc:
            raise Refused("cannot read the roster: %s" % exc)
        rows = [row for row in (r.seats if r is not None else []) if row.get("from") == seat]
        if not rows:
            raise Refused("no live seat row has from=%s in the roster" % seat)
        how = next((h for h in (activation.binds(ident, row) for row in rows) if h), None)
        if how is None and any(activation.bound(row) for row in rows):
            raise Refused("the seat row with from=%s names where its session runs (terminal, workspace, worktree or "
                          "branch) and this session is in none of them" % seat)
        if _holder(real, seat) != holder:
            raise Refused("seat %s was registered by another session while this one checked: run orch-mark again"
                          % seat)
        if live and how not in DISPLACES:
            raise Refused("seat %s is held by session %s, which is still running%s: only a session in the row's "
                          "terminal or workspace takes a running seat over; run orch-mark again once it has ended"
                          % (seat, holder, "" if trusted else " (or cannot be read: the hooks' data dir is unknown)"))
        _drop_session(real, session, keep=seat)
        seatwait.register(real, seat, session, mode, now)
    for other in found:  # each folder under its own lock, one at a time: two locks are never held together
        if other != real:
            with address.locked(other):
                _drop_session(other, session)


def _holder(records, seat):
    """The session registered for `seat` in `records`, or None."""
    got = seatwait.read(records, seat)
    return got[1].get("session") if got else None


def _live(data_dir, holder, session, snapshot):
    """Whether `holder` still runs: its state records a process that has not ended, is not the caller's own (after a
    `/clear` the old and the new session are one `claude` process), and `ps` shows alive. No state, no recorded
    process or a `ps` that cannot be trusted is not live: such a holder would otherwise block its seat until the
    state is pruned."""
    st = sessionstate.load(data_dir, holder)
    if not st or st.get("event") == "end" or st.get("pid") is None:
        return False
    mine = sessionstate.load(data_dir, session) or {}
    if (mine.get("pid"), mine.get("pid_start")) == (st.get("pid"), st.get("pid_start")):
        return False
    return procs.proc_state(snapshot(), st.get("pid"), st.get("pid_start")) == "alive"


def _drop_session(records, session, keep=None):
    for seat, _state, fields, _mtime in seatwait.entries(records):
        if seat != keep and fields.get("session") == session:
            seatwait.remove(records, seat)


def sync(env, payload, data_dir=None, now=None):
    """Apply one hook payload to the waiting entries registered for its session in every records folder. A prompt is
    compared with the pending cron prompts the session's previous Stop listed (`data_dir`'s state file). Returns what
    moved (`seatwait.apply`); never raises for a bad payload."""
    if not isinstance(payload, dict):
        return []
    found = domains(env)
    return seatwait.apply(found, payload, seathook.cron_hashes(payload, data_dir), now) if found else []


def waiting_session(what, seat, env):
    """The session an `orch-inbox waiting on|off` acts for ($CLAUDE_CODE_SESSION_ID); address.BadInput without a
    usable `--from` or outside a session."""
    if not seat or not seatwait.valid(seat):
        raise address.BadInput("waiting %s needs --from <seat> (a roster `from`)" % what)
    session = env.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        raise address.BadInput("waiting %s runs inside the seat's session: no $CLAUDE_CODE_SESSION_ID" % what)
    return session


def set_state(records, seat, session, state, now=None):
    """`orch-inbox waiting on|off`: move `seat`'s entry to `state` (`waiting` or `idle`), only when `session` is the
    one registered for it. Raises Refused (one line, with the registration to run) otherwise."""
    got = seatwait.read(records, seat)
    hint = "register this session first: orch-mark --dir %s --from %s" % (records, seat)
    if got is None:
        raise Refused("%s has no waiting entry in %s; %s" % (seat, records, hint))
    if got[1].get("session") != session:
        raise Refused("%s is registered to another session; %s" % (seat, hint))
    seatwait.move(records, seat, state, now)


def list_rows(records, now=None):
    """`orch-inbox waiting list`: one row per entry (`<seat> <state> since=<ISO> age=<n>m mode=<m> session=<id>`),
    or `none`."""
    now = time.time() if now is None else now
    rows = []
    for seat, state, fields, mtime in seatwait.entries(records):
        rows.append("%s %s since=%s age=%dm mode=%s session=%s" % (
            seat, state, address.stamp(mtime), max(0, int(now - mtime)) // 60,
            sessionstate.sanitise(fields.get("mode"), 16) or "?", sessionstate.sanitise(fields.get("session"), 64)))
    return rows or ["none"]


def prune(records, ended, now=None):
    """The check-in's prune, under the records lock: an entry whose `from` no live seat row of the roster carries goes;
    a waiting entry whose session is in `ended` (ended other than by a `/clear`, or its process gone) moves to idle. An
    entry whose session the caller knows nothing of is left as it is. The roster is read here, under the lock, not
    taken from the caller: a check-in's own read is older, and a seat added and registered since would be removed.
    With no readable roster nothing is removed. Returns `[(seat, what)]`."""
    done = []
    with address.locked(records):
        try:
            r = roster.read(records)
        except (roster.RosterError, OSError, ValueError):
            r = None
        live = live_froms(r) if r is not None else None
        for seat, state, fields, _mtime in seatwait.entries(records):
            if live is not None and seat not in live:
                seatwait.remove(records, seat)
                done.append((seat, "removed"))
            elif state == "waiting" and fields.get("session") in ended and seatwait.move(records, seat, "idle", now):
                done.append((seat, "idle"))
    return done

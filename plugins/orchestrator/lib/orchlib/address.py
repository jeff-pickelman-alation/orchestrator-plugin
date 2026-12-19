"""The orchestrator's address file and the lock that orders every change to it and to the inbox.

`<records>/ORCHESTRATOR` is line-oriented, so a seat that only needs the name reads line 1:

    <bare session name>
    state: online|reseating|closed
    ref: <the session's ref, so a send goes to `<name> [<ref>]`, never to whoever holds the bare name now>
    token: sha256:<64 hex: SHA-256 of the holder's token, never the token itself>
    epoch: <integer, +1 each time a new token goes online>
    since: <UTC ISO 8601, when this state was written>
    bound_minutes: <how long a reseating may stand before seats escalate>
    prev_terminal: <the terminal a successor closes>
    session: <the Claude Code session id the holder booted in, so a status line can tell its own pane>
    handover_since: <UTC ISO 8601, when a new token went online over a reseating: the hand-over's own time>
    closed_session: <the session id of the holder that closed the effort, kept after `session` is dropped>
    prev_session: <the session id of the holder a new token replaced, beside `prev_terminal`>

The file holds only a hash of the fencing token, because seats read it before every send and the token must never
reach one. `is_holder` is the one place a presented token is compared with the stored value. A stored value without
the `sha256:` prefix is a raw token written by an older version: it is compared raw, and the next write by its holder
stores the hashed form.

An older version reading a hashed file compares the raw token with the hash and never matches, so it refuses a
holder's claim, done, reseating, closed and rename. One older-version write is accepted: `online` with the holder's own
token at the current epoch, which that version reads as a new token going online. It moves the epoch by one (the
newer holder's next action is then refused and it boots again) and writes the raw token back, until the next write by a
newer version stores the hash. That is no wider than any new token going online at the current epoch, which `set_state`
accepts today: the epoch, not the token, fences a takeover.

Unknown keys are kept in order on every write, so a later field is additive. A file with no `token` is legacy
(the hand-written one-line form): it reads as epoch 0, and the first `online` set upgrades it to epoch 1.

A ref names one session. The holder's own sets keep it; a new token going online replaces it with its own `--ref`,
or drops it when none is given, so a successor never inherits its predecessor's ref. A name names one session too,
so a new token must pass `--name`. Each `reseating` set writes `prev_terminal` afresh (cleared when not given), so a
successor never reads an earlier reseating's terminal; a new token going `online` over a state that is not `reseating`
(a clear or a restart, not a hand-over) clears it too, unless that set passes one. A session id names one session too: the holder keeps it
and a new holder that passes none drops it.

`handover_since` is stamped by one write only: a new token going `online` over a `reseating` address, which is the
hand-over. No other write sets, moves or clears it (the holder's own sets move `since`, never this), except that a new
token going `online` over a state that is not `reseating` drops it together with `prev_terminal`. It is what bounds the
age of the hand-over for `orch-own-workspace`; an address with a `prev_terminal` and no `handover_since` (a file written
before the field) is not a recorded hand-over.

`closed` is terminal: the holder sets it from `online` when the effort is over (`inbox.close_address`, which first
checks that nothing is left to process), it moves the session id to `closed_session` (so the closed effort is nobody's
pane: no footer or claim reads that key, they read `session`), and nothing leaves it except a NEW token going
`online` with `reopen` (the partner's call), which increments the epoch like any new holder and drops
`closed_session`. One value, not a list.

`prev_session` is the outgoing holder's session id, kept beside `prev_terminal` so the close guard still names a
predecessor that ran nothing while it held the address. It is written by one write only: a new token going `online`
whose outgoing `session` is set and differs from the incoming one. A second boot in the same session, a reopen (the
outgoing holder is none on a closed address) and a first write leave it as it was. One id is kept: a successor's own
re-boot with a new token replaces its predecessor's, and a reopen leaves the session that closed the effort named by
nothing. An older core carries both keys as unknown keys and keeps them on every write (`extra`), so its reopen or
hand-over leaves a stale id.

Every change happens under `fcntl.flock` on `<records>/ORCHESTRATOR.lock` and lands by temp file + `os.replace`,
so a lock-free reader sees the old file or the new one, never a mix.
"""
from __future__ import annotations

import binascii
import datetime
import fcntl
import hashlib
import hmac
import os
import time
from contextlib import contextmanager

from orchlib import private

FILE_NAME = "ORCHESTRATOR"
LOCK_NAME = "ORCHESTRATOR.lock"
STATES = ("online", "reseating", "closed")
KNOWN_KEYS = ("state", "ref", "token", "epoch", "since", "bound_minutes", "prev_terminal", "session",
              "handover_since", "closed_session", "prev_session")


class Refused(Exception):
    """The change is not allowed now: a stale epoch, a token that isn't the holder's, or a state that forbids it.

    `cause` names why, for a command that prints what to do next: `no-address`, `closed`, `not-holder` and
    `not-online` (reseating) from `require_holder`; `stale-epoch` and `closed` from `set_state`; a caller sets its own
    (`inbox.NEXT_STEP` lists the inbox's). It is decided by the read that refused, never by a second one."""

    def __init__(self, message="", cause=None):
        super().__init__(message)
        self.cause = cause


class BadInput(Exception):
    """The request or the file on disk can't be understood."""


def address_path(records):
    return os.path.join(records, FILE_NAME)


@contextmanager
def locked(records, shared=False):
    """Hold the records lock. Readers that need a consistent view with the inbox take it shared."""
    private.make_dirs(records)
    fd = private.open_lock(os.path.join(records, LOCK_NAME))
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def stamp(ts=None):
    return datetime.datetime.utcfromtimestamp(time.time() if ts is None else ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_since(value):
    """Seconds since the epoch for a `since:` value, or None when absent or unreadable."""
    if not value:
        return None
    try:
        parsed = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return (parsed - datetime.datetime(1970, 1, 1)).total_seconds()


def _single_line(label, value):
    if value is None:
        return None
    value = str(value)
    if not value or "\n" in value or "\r" in value or value != value.strip():
        raise BadInput("%s must be one non-empty line with no surrounding spaces: %r" % (label, value))
    return value


HASH_PREFIX = "sha256:"


def new_token():
    """A fresh fencing token: 32 hex characters from the OS's random source."""
    return binascii.hexlify(os.urandom(16)).decode("ascii")


def token_hash(token):
    """The stored form of a token: `sha256:` and the hex SHA-256 of its UTF-8 bytes."""
    return HASH_PREFIX + hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_holder(addr, token):
    """Whether `token` (a presented, raw token) is the one the address records. The one comparison of a presented
    token with the stored value. A stored value without the hash prefix is a raw token from an older version and is
    compared raw. `hmac.compare_digest` keeps the comparison constant-time; hashing both sides gives it equal lengths."""
    stored = addr.get("token") if addr else None
    if not stored or not isinstance(token, str):
        return False
    if not stored.startswith(HASH_PREFIX):
        stored = token_hash(stored)
    return hmac.compare_digest(stored.encode("utf-8"), token_hash(token).encode("utf-8"))


def parse(text):
    """The address as a dict: name, the known keys (epoch as int, bound_minutes as int or None), `extra` (unknown
    keys in order), and `legacy` (no token)."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise BadInput("the address file is empty")
    name = lines[0].strip()
    if ":" in name and name.split(":", 1)[0] in KNOWN_KEYS:
        raise BadInput("line 1 must be the session name, found %r" % lines[0])
    fields = {}
    extra = []
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key or " " in key:
            raise BadInput("not a `key: value` line: %r" % line)
        if key in KNOWN_KEYS:
            fields[key] = value
        else:
            extra.append((key, value))
    state = fields.get("state")
    if state is not None and state not in STATES:
        raise BadInput("state must be one of %s, found %r" % ("|".join(STATES), state))
    try:
        epoch = int(fields.get("epoch", "0"))
        bound = int(fields["bound_minutes"]) if fields.get("bound_minutes") else None
    except ValueError as exc:
        raise BadInput("epoch and bound_minutes must be integers (%s)" % exc)
    token = fields.get("token") or None
    return {
        "name": name,
        "state": state,
        "ref": fields.get("ref") or None,
        "token": token,
        "epoch": epoch if token else 0,
        "since": fields.get("since") or None,
        "bound_minutes": bound,
        "prev_terminal": fields.get("prev_terminal") or None,
        "session": fields.get("session") or None,
        "handover_since": fields.get("handover_since") or None,
        "closed_session": fields.get("closed_session") or None,
        "prev_session": fields.get("prev_session") or None,
        "extra": extra,
        "legacy": token is None,
    }


def render(addr):
    lines = [addr["name"]]
    for key in KNOWN_KEYS:
        value = addr.get(key)
        if value is not None:
            lines.append("%s: %s" % (key, value))
    lines.extend("%s: %s" % kv for kv in addr.get("extra", []))
    return "\n".join(lines) + "\n"


def read(records):
    """The parsed address, or None when there is no file."""
    try:
        with open(address_path(records), encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return None
    return parse(text)


def _write_atomic(records, addr):
    path = address_path(records)
    private.write_replace(path, render(addr).encode("utf-8"))


def _ref(value):
    value = _single_line("ref", value)
    if value is not None and (any(c.isspace() for c in value) or "[" in value or "]" in value):
        raise BadInput("ref must be the bare ref, one token with no brackets or spaces: %r" % value)
    return value


def _session(value):
    value = _single_line("session", value)
    if value is not None and any(c.isspace() for c in value):
        raise BadInput("session must be one token with no spaces: %r" % value)
    return value


def check_session(value):
    """`value` as a session id for a lookup: one non-empty token. BadInput otherwise."""
    return _session(value)


def set_state(records, token, expected_epoch, state, name=None, bound_minutes=None, prev_terminal=None, now=None,
              ref=None, session=None, reopen=False):
    """Compare-and-swap on the epoch, under the exclusive records lock. Returns the new address; raises Refused or
    BadInput. `closed` is set only through `inbox.close_address`, which checks what is left to process under the same
    lock; here it is BadInput. The rules are `set_state_locked`'s."""
    if state == "closed":
        raise BadInput("closed is set with `orch-inbox address set --state closed` (inbox.close_address), which first "
                       "checks that nothing is left to process")
    with locked(records):
        return set_state_locked(records, token, expected_epoch, state, name=name, bound_minutes=bound_minutes,
                                prev_terminal=prev_terminal, now=now, ref=ref, session=session, reopen=reopen)


def closed_line(records, addr):
    """What a seat is told when the effort it reports to is closed: one line, naming the records folder."""
    return ("the %s effort was closed at %s: nobody holds its address, so nothing here is read; report to your "
            "partner instead" % (os.path.basename(os.path.abspath(records)), addr.get("since") or "?"))


def closed_refusal(addr):
    """The refusal for any change to a closed address. It carries the close time it read as `since`, so a caller
    names the time the refusing read saw, never one from an earlier read."""
    exc = Refused("the effort was closed at %s: nothing leaves closed except a new session going online with "
                  "--reopen, and reopening is the partner's call" % (addr.get("since") or "?"), cause="closed")
    exc.since = addr.get("since")
    return exc


def set_state_locked(records, token, expected_epoch, state, name=None, bound_minutes=None, prev_terminal=None,
                     now=None, ref=None, session=None, reopen=False, before_write=None):
    """`set_state`'s body; the caller holds the exclusive records lock (a second `locked` here would block on it).

    - Any set on a `closed` address is refused (cause `closed`, ahead of a stale epoch), except `online` with
      `reopen` and a new token. `reopen` anywhere else (another state on file, another target, the holder's own
      token) is BadInput.
    - Any set whose expected epoch isn't the current one is refused (cause `stale-epoch`): the caller's view is stale.
    - `reseating` is only for the current holder (its token), and needs a bound (given, or already on file).
    - `closed` is only for the current holder, only from `online`; it keeps the epoch and the ref and moves the
      session id to `closed_session` (a closed effort is nobody's pane). `before_write` runs once these pass, just before the
      write.
    - `online` with a new token makes that token the holder and increments the epoch. `online` with the holder's
      own token keeps the epoch, and is refused while the address is `reseating`: once reseating is written a
      successor may be booting, so neither the old session nor one that reused its token may go back online.
    """
    token = _single_line("token", token)
    name = _single_line("name", name)
    prev_terminal = _single_line("prev_terminal", prev_terminal)
    ref = _ref(ref)
    session = _session(session)
    if state not in STATES:
        raise BadInput("state must be one of %s" % "|".join(STATES))
    if bound_minutes is not None and (not isinstance(bound_minutes, int) or bound_minutes <= 0):
        raise BadInput("bound_minutes must be a positive integer")
    if reopen and state != "online":
        raise BadInput("--reopen goes with --state online only")
    current = read(records)
    current_state = current["state"] if current else None
    holder = current["token"] if current else None
    is_current = is_holder(current, token)  # the one comparison: every `token == holder` below reads this
    if current_state == "closed" and not reopen:
        raise closed_refusal(current)
    if reopen:
        if current_state != "closed":
            raise BadInput("--reopen is only for a closed address; this one is %s" % (
                current_state or ("missing" if current is None else "legacy")))
        if is_current:
            raise BadInput("--reopen needs a new token (`orch-inbox token`): the closing session never goes back "
                           "online")
    current_epoch = current["epoch"] if current else 0
    if expected_epoch != current_epoch:
        raise Refused("stale epoch: expected %d, the address is at %d" % (expected_epoch, current_epoch),
                      cause="stale-epoch")
    new = dict(current) if current else {"name": None, "extra": []}
    if state == "reseating":
        if holder is None or not is_current:
            raise Refused("only the current holder can set reseating", cause="not-holder")
        bound = bound_minutes if bound_minutes is not None else new.get("bound_minutes")
        if bound is None:
            raise BadInput("reseating needs --bound-minutes (none is on file)")
        new["bound_minutes"] = bound
        epoch = current_epoch
    elif state == "closed":
        if holder is None:
            raise Refused("no tokened address to close", cause="no-address")
        if not is_current:
            raise Refused("token is not the current holder's (epoch %d): only the holder closes the effort"
                          % current_epoch, cause="not-holder")
        if current_state != "online":
            raise Refused("the address is %s, not online: only an online holder closes the effort (a re-seat in "
                          "flight finishes first)" % (current_state or "unknown"), cause="not-online")
        epoch = current_epoch
        if bound_minutes is not None:
            new["bound_minutes"] = bound_minutes
    else:
        if is_current and current_state == "reseating":
            raise Refused("the address is reseating: a successor may be booting, so its holder never goes "
                          "back online. A session goes online with a new token (`orch-inbox token`)",
                          cause="not-online")
        epoch = current_epoch if is_current else current_epoch + 1
        if bound_minutes is not None:
            new["bound_minutes"] = bound_minutes
    if not is_current and name is None:
        raise BadInput("a new holder must pass --name: a name names one session, so it is never inherited")
    new["name"] = name or new.get("name")
    if not new["name"]:
        raise BadInput("no session name: pass --name")
    if state == "reseating":
        new["prev_terminal"] = prev_terminal  # this reseating's terminal, or none: never an earlier one's
    elif prev_terminal is not None:
        new["prev_terminal"] = prev_terminal
    elif state == "online" and not is_current and current_state != "reseating":
        # a new token going online over anything but a reseating is a clear or a restart, not a hand-over: the
        # terminal an earlier reseating named is not this holder's predecessor (orch-own-workspace trusts the field)
        new["prev_terminal"] = None
    if ref is not None:
        new["ref"] = ref
    elif not is_current:
        new["ref"] = None  # a ref names one session; a new holder never inherits it
    outgoing = current.get("session") if current else None  # read before the assignments below replace it
    if state == "closed":
        new["session"] = None  # a closed effort is nobody's pane: no footer reads it as "here"
        new["closed_session"] = outgoing  # the one record of who closed it; only a reopen drops it
    elif session is not None:
        new["session"] = session
    elif not is_current:
        new["session"] = None  # a session id names one session too
    at = stamp(now)
    if state == "online" and reopen:
        new["closed_session"] = None
    if state == "online" and not is_current:
        if outgoing is not None and outgoing != session:
            new["prev_session"] = outgoing  # otherwise the old value stays: a re-boot or a reopen is no hand-over
        # the hand-over's own time: stamped only by a new token going online over a reseating, dropped (with
        # prev_terminal) by one going online over anything else; no other write touches it
        new["handover_since"] = at if current_state == "reseating" else None
    if before_write is not None:
        before_write()
    new.update({"state": state, "token": token_hash(token), "epoch": epoch, "since": at, "legacy": False})
    _write_atomic(records, new)
    return new


def case_variant_only(folder, name):
    """True when `folder/name` is not there by its exact name: a case-insensitive volume (the macOS default) answers
    a lookup of `name` with an entry whose name differs only in case, such as a skill folder `orchestrator/` beside
    no `ORCHESTRATOR`. Only a finder's skip of a non-file entry asks: a regular file is read as it is, the way every
    other reader opens it by path. False when the folder cannot be listed, so that entry is still a skip."""
    try:
        return name not in os.listdir(folder)
    except OSError:
        return False


def find_session(root, session_id):
    """The records folders under `root` that name `session_id`, as `(matches, skipped)`.

    Reads each `<root>/*/ORCHESTRATOR` that is a regular file with `parse`. `matches` is a list of
    `(folder, state, key)`, `key` being the first of `session`, `closed_session`, `prev_session` that holds the id;
    `skipped` is a list of `(folder, reason)` for an address that is not a regular file, cannot be read, is not UTF-8
    or does not parse. A skip never ends the scan: the guard must still see the folders it can read. A folder with no
    address file is nothing, not a skip, and neither is one whose only match is an entry differing in case
    (`case_variant_only`). Folders come in name order."""
    matches, skipped = [], []
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        path = address_path(folder)
        if not os.path.isdir(folder) or not os.path.lexists(path):
            continue
        if not os.path.isfile(path):
            if not case_variant_only(folder, FILE_NAME):
                skipped.append((folder, "not a regular file"))
            continue
        try:
            addr = read(folder)
        except BadInput as exc:
            skipped.append((folder, "does not parse (%s)" % exc))
            continue
        except UnicodeDecodeError:
            skipped.append((folder, "not valid UTF-8"))
            continue
        except OSError as exc:
            skipped.append((folder, "unreadable (%s)" % (exc.strerror or exc)))
            continue
        if addr is None:
            # the file went away after the isfile check: a folder with no address file is nothing, not a skip
            continue
        for key in ("session", "closed_session", "prev_session"):
            if addr.get(key) == session_id:
                matches.append((folder, addr["state"] or "unknown", key))
                break
    return matches, skipped


def rename(records, token, name, ref=None, session=None):
    """The holder, while online, changes its name and ref (a resumed session gets new ones while its token still
    holds). The epoch and `since` never move. No `ref` drops the old one (a ref names one session); the session id
    is kept unless one is given. Raises Refused (`require_holder`'s causes) or BadInput."""
    name = _single_line("name", name)
    if name is None:
        raise BadInput("rename needs --name")
    ref = _ref(ref)
    session = _session(session)
    with locked(records):
        current = read(records)
        require_holder(current, token)
        new = dict(current)
        new["token"] = token_hash(token)  # a legacy raw token is replaced by its hash on this write
        new["name"] = name
        new["ref"] = ref
        if session is not None:
            new["session"] = session
        _write_atomic(records, new)
        return new


def require_holder(addr, token):
    """Raise Refused unless `token` holds the address and the state is online. A closed address is refused as
    closed, whoever asks: no session holds a closed effort."""
    if addr is None or addr["token"] is None:
        raise Refused("no tokened address: the orchestrator must set itself online first", cause="no-address")
    if addr["state"] == "closed":
        raise closed_refusal(addr)
    if not is_holder(addr, token):
        raise Refused("token is not the current holder's (epoch %d)" % addr["epoch"], cause="not-holder")
    if addr["state"] != "online":
        raise Refused("the address is %s, not online" % addr["state"], cause="not-online")


def _since(addr, records, clock=time.time):
    """When the address's state was written: its `since:`, else the file's mtime, else now."""
    since = parse_since(addr["since"])
    if since is None:
        try:
            since = os.path.getmtime(address_path(records))
        except OSError:
            since = clock()
    return since


def bound_passed(addr, records, bound_minutes=None, clock=time.time):
    """True when `since + bound` has passed, False when not, None when there is no bound to judge (none on the
    address, none given). The one place the bound arithmetic lives: `wait_online` and the questions' orphan view
    both use it."""
    bound = addr["bound_minutes"] if addr["bound_minutes"] is not None else bound_minutes
    if bound is None:
        return None
    return clock() > _since(addr, records, clock) + bound * 60


def stalled(addr, records, clock=time.time):
    """`(since, bound_minutes)` for a `reseating` address whose bound has passed (`since` in seconds since the epoch, as
    `_since` reads it), else None: another state, no bound on the address, or the bound not yet passed. Past its bound
    nobody holds the effort and nobody is coming, so the footer and `orch-notify send` both report it from here as the
    partner's problem. `addr` needs only `state`, `since` and `bound_minutes`. A bound that is not a positive number of
    minutes, or too large to add to a time, is not judged: it is another effort's file, and one bad value must not
    raise in every reader's footer and send."""
    bound = addr.get("bound_minutes")
    if addr.get("state") != "reseating" or not isinstance(bound, int) or bound <= 0:
        return None
    try:
        if not bound_passed(addr, records, clock=clock):
            return None
    except OverflowError:
        return None
    return _since(addr, records, clock), bound


def past_bound_text(since_text, bound_minutes):
    """`reseating since <since>, past its <N>-minute bound`: what `wait_online` logs and `orch-notify send` prints for
    a stalled hand-over. `since_text` is shown only when it parses as a `since:` value; otherwise `_since` fell back to
    the file's mtime, and that is what the text says. The text is another effort's, so an unparsed value is never
    printed."""
    shown = since_text if parse_since(since_text) is not None else "(file mtime)"
    return "reseating since %s, past its %d-minute bound" % (shown, bound_minutes)


def wait_online(records, interval=10.0, bound_minutes=None, clock=time.time, sleep=time.sleep, log=None):
    """Block until the address is online (return 0) or a reseating outlives its bound (return 2).

    A legacy file with no state counts as online. A missing file, an unreadable one, a closed one, or a reseating
    with no bound (on file or given) returns 2 at once: there is nobody to wait for, so the seat escalates.
    """
    while True:
        try:
            addr = read(records)
        except BadInput as exc:
            _say(log, "address file unreadable: %s" % exc)
            return 2
        if addr is None:
            _say(log, "no address file at %s" % address_path(records))
            return 2
        if addr["state"] in (None, "online"):
            _say(log, "online: %s" % addr["name"])
            return 0
        if addr["state"] == "closed":
            _say(log, closed_line(records, addr))
            return 2
        bound = addr["bound_minutes"] if addr["bound_minutes"] is not None else bound_minutes
        passed = bound_passed(addr, records, bound_minutes=bound_minutes, clock=clock)
        if passed is None:
            _say(log, "reseating with no bound on file or given")
            return 2
        since = _since(addr, records, clock)
        if passed:
            _say(log, past_bound_text(addr["since"], bound))
            return 2
        # Never sleep past the bound: a long interval would otherwise report an expired reseating a whole interval late.
        sleep(min(interval, max(since + bound * 60 - clock(), 0.01)))


def _say(log, message):
    if log is not None:
        log(message)

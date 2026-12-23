"""The disk inbox: the source of truth for seat reports. A message is only the doorbell.

Layout under the records dir:

    inbox/<seat>-<stamp>-<pid>-<nonce>.md   pending, published complete or not at all
    inbox/.tmp/                             staging; a crashed write leaves its file here, never in inbox/
    inbox/claimed/<epoch>/                  taken by the holder of that epoch, not yet acted on to completion
    inbox/done/                             acted on

Writers (seats) take the records lock SHARED: they read the address and publish inside that one lock, so a close
(which takes it exclusively) can't land between the read and the publish. Only a parsed `state: closed` refuses; a
missing, legacy, online, reseating or unreadable address publishes. A write waits while the lock is held
exclusively, with no bound: every exclusive holder is a short read-and-move. Within the lock they stage, fsync, then
publish with `os.link`, which fails on an existing name rather than overwriting. Claim and done take the records lock
exclusively, check the holder's token and `online` against the same read of the address file, and move with a rename
that is checked for a free target under that lock. `close_address` sets `closed` under that same exclusive lock, and
only while nothing is left to process.
"""
from __future__ import annotations

import binascii
import datetime
import os
import re
import time

from orchlib import address, private
from orchlib.questioncount import questions_dir
from orchlib.seatwait import SEAT_RE

ITEM_RE = re.compile(r"^(?P<seat>.+)-(?P<stamp>\d{8}T\d{6}\.\d{6}Z)-(?P<pid>\d+)-(?P<nonce>[0-9a-f]+)\.md$")
STAMP_FORMAT = "%Y%m%dT%H%M%S.%fZ"
PUBLISH_ATTEMPTS = 100

# Seams the tests replace.
_utcnow = time.time
_pid = os.getpid
_before_publish = lambda: None  # called inside the write's lock, just before it publishes


# What `claim` and `done` print on exit 3, one line per refusal cause (`address.Refused.cause`), so the reader acts on
# the cause the refusing read found rather than guessing it from a second read.
NEXT_STEP = {
    "no-address": "-> stop: no session holds this address with a token. If you never went online, run `orch-boot` "
                  "first; otherwise act on nothing, leave the item where it is and tell your partner, with its path",
    "not-holder": "-> stop: that token does not hold the address. If it is not the token your own boot printed, "
                  "re-run with that one; otherwise a successor holds the address, so you no longer do. Act on nothing "
                  "and never work around the refusal; leave the item where it is (the holder processes it) and tell "
                  "your partner, with its path",
    "not-online": "-> stop: the address is reseating: you or your own `orch-reseat` set it, or a successor is booting. "
                  "Act on nothing and never work around the refusal; leave the item where it is and tell your partner, "
                  "with its path",
    "closed": "-> stop: this effort is closed, so no session holds its address. Act on nothing; leave the item where "
              "it is and tell your partner, with its path; reopening is their call (`orch-boot --reopen`)",
    "already-claimed": "-> skip: this epoch already claimed it, so it is already being acted on; don't act on it "
                       "again (run `done` once its action has happened)",
    "already-done": "-> skip: it is already done; don't act on it again",
    "claim-first": "-> claim first: it is pending; run `orch-inbox claim` on it, act, then `done`",
    "reconcile-first": "-> claim first: an earlier holder claimed it (it lists as `reconcile`); claim it, check "
                       "whether its action happened, act only if it didn't, then `done`",
    "no-item": "-> check the path: no such item; run `orch-inbox list` and use a path it prints. Never act on a "
               "guessed item",
    "target-exists": "-> report: the item's target already exists; act on nothing for this item and tell your "
                     "partner, with both paths",
}


def _nonce():
    return binascii.hexlify(os.urandom(4)).decode("ascii")


def _copy(data, fh):
    fh.write(data)


def fresh_name(prefix, ext):
    """`<prefix>-<UTC stamp>-<pid>-<nonce>.<ext>`: a name no two writers pick together. The tests replace the clock,
    the pid and the nonce, so this is the one place those seams are read."""
    return "%s-%s-%d-%s.%s" % (prefix, format_stamp(_utcnow()), _pid(), _nonce(), ext)


def inbox_dir(records):
    return os.path.join(records, "inbox")


def _dirs(records):
    root = inbox_dir(records)
    return root, os.path.join(root, ".tmp"), os.path.join(root, "claimed"), os.path.join(root, "done")


def format_stamp(ts):
    return datetime.datetime.utcfromtimestamp(ts).strftime(STAMP_FORMAT)


def parse_stamp(text):
    parsed = datetime.datetime.strptime(text, STAMP_FORMAT)
    return (parsed - datetime.datetime(1970, 1, 1)).total_seconds()


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def publish(staged, final):
    """Give the staged file its final name. Raises FileExistsError, touching neither file, if the name is taken."""
    os.link(staged, final)
    try:
        os.unlink(staged)
    except OSError:
        pass  # published already; a leftover in .tmp/ is harmless, and raising would make the seat write it twice


def publish_data(tmp_dir, final_dir, data, make_name, tag, attempts=None):
    """Stage `data` (bytes) in `tmp_dir`, publish it into `final_dir` under `make_name()`, and return the absolute
    path. A taken name is retried with a fresh `make_name()` up to `attempts` times (default PUBLISH_ATTEMPTS); with
    `attempts=1` the `FileExistsError` is raised (a fixed name). Nothing is overwritten, and a failure leaves no
    staged file behind (a process that dies outright still leaves it in `tmp_dir`, never in `final_dir`)."""
    attempts = PUBLISH_ATTEMPTS if attempts is None else attempts
    private.make_dirs(tmp_dir)
    private.make_dirs(final_dir)
    staged = os.path.join(tmp_dir, "%s.%d.%s.part" % (tag, os.getpid(), binascii.hexlify(os.urandom(8)).decode()))
    try:
        with os.fdopen(private.open_new(staged), "wb") as fh:
            _copy(data, fh)
            fh.flush()
            os.fsync(fh.fileno())
        for _ in range(attempts):
            final = os.path.join(final_dir, make_name())
            try:
                publish(staged, final)
            except FileExistsError:
                if attempts == 1:
                    raise
                continue
            _fsync_dir(final_dir)
            return os.path.abspath(final)
        raise address.BadInput("could not find a free item name after %d tries" % attempts)
    except BaseException:
        try:
            os.unlink(staged)
        except OSError:
            pass
        raise


def check_seat(seat):
    """address.BadInput unless `seat` is a usable `--from` name."""
    if not SEAT_RE.fullmatch(seat or ""):
        raise address.BadInput("--from must be letters, digits, '.', '_' or '-' (at most 64): %r" % seat)


def report_roots(records, env):
    """The resolved folders a report file may be read from: the records root, and `records` when it is a records folder,
    neither of them too broad (`config.allow_roots`). `records` is the caller's `--dir`, which may name any folder, so it
    counts only when it lies below that records root or holds an address (`_holds_address`): a project folder does not,
    and a file the project denies is not copied to a name none of its rules match. The test stops an ordinary folder,
    not a prepared one: whoever can write in a folder, or a repo that ships the file, can give it an address. A temp
    folder is a root only the same way (it holds other sessions' and other programs' files)."""
    from orchlib import config, questioncount
    top = config.allow_roots((questioncount.records_root(env),), env)
    if any(config.resolved_inside(records, root) for root in top) or _holds_address(records):
        return config.allow_roots([records] + top, env)
    return top


def _holds_address(records):
    """Whether `records` holds an address file a session went online with: it parses and carries a token. A file only
    called so does not count: on a case-insensitive volume a project's own `orchestrator` answers to the name, and
    `address.parse` reads any one-line text as a tokenless address. An unreadable one is none, which only refuses more."""
    try:
        addr = address.read(records)
    except (address.BadInput, OSError, ValueError):
        return False
    return addr is not None and not addr["legacy"]


def read_report(path, records, env):
    """The bytes of a report `orch-inbox write --file` publishes. `orch-inbox write` runs with no prompt, and the inbox
    is read with no prompt, so a file is read only when it resolves below one of `report_roots` and is a regular file
    of this user's with one link, read by `private.read_regular` through the folders below that root: any other file
    (`~/.ssh/...`, a symlink or hard link to it, a FIFO) is address.BadInput naming the rule."""
    from orchlib import config
    real = os.path.realpath(path)
    for root in report_roots(records, env):
        if real != root and config.resolved_inside(real, root):
            try:
                return private.read_regular(real, root=root, own_only=True)
            except OSError as exc:
                raise address.BadInput("--file %s: %s" % (path, exc.strerror or exc.__class__.__name__))
    raise address.BadInput("--file must lie in the records folder or under the records root (a file of yours, not a "
                           "link): %s; pipe it in with --file -, or write it there first (a --dir outside the records "
                           "root is a records folder only once a session went online in it: its ORCHESTRATOR file)"
                           % path)


def write_item(records, seat, data, log=None):
    """Stage `data` (bytes), publish it under a fresh name in inbox/, and return the absolute path.

    The address is read and the item published inside one shared lock. A parsed `closed` raises Refused (cause
    `closed`) and publishes nothing; an unreadable address publishes, with one line to `log`."""
    check_seat(seat)
    root, tmp_dir, _, _ = _dirs(records)
    with address.locked(records, shared=True):
        try:
            addr = address.read(records)
        except (address.BadInput, OSError, ValueError) as exc:
            if log is not None:
                log("note: the address file is unreadable (%s); published anyway" % " ".join(str(exc).split()))
        else:
            if addr is not None and addr["state"] == "closed":
                raise address.Refused(address.closed_line(records, addr), cause="closed")
        _before_publish()
        return publish_data(tmp_dir, root, data, lambda: fresh_name(seat, "md"), seat)


def _close_blockers(records):
    """Raise Refused (cause `close-blocked`) while anything is left for the holder to process: a pending item, an item
    claimed in any epoch and not done, or an answered question not acted on. The caller holds the exclusive lock, so
    the folders are read directly (never `list_items`, which takes the lock itself)."""
    from orchlib import questions  # function-local: questions imports inbox
    questions.repair(records)  # an interrupted `acted` leaves an id in answered/ and acted/: the action is recorded
    root, _, claimed, _ = _dirs(records)
    left = []
    pending = _files(root)
    if pending:
        left.append("%d pending item(s) in %s" % (len(pending), root))
    held = sum(len(_files(os.path.join(claimed, str(e)))) for e in _claimed_epochs(records))
    if held:
        left.append("%d claimed item(s) not done in %s" % (held, claimed))
    answered_dir = os.path.join(questions_dir(records), "answered")
    answered = [n for n in _files(answered_dir) if n.endswith(".json")]
    if answered:
        left.append("%d answered question(s) not acted on in %s" % (len(answered), answered_dir))
    if left:
        raise address.Refused("not closing: %s; process them first (claim, act, done; act, then `orch-questions "
                              "acted`)" % "; ".join(left), cause="close-blocked")


def close_address(records, token, expected_epoch, now=None):
    """Set the address `closed`: the holder only, from `online`, at the current epoch, and only while nothing is left
    to process (`_close_blockers`). One exclusive lock covers the check and the write."""
    with address.locked(records):
        return address.set_state_locked(records, token, expected_epoch, "closed", now=now,
                                        before_write=lambda: _close_blockers(records))


def _published_at(path, name):
    match = ITEM_RE.match(name)
    if match:
        try:
            return parse_stamp(match.group("stamp"))
        except ValueError:
            pass
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _files(directory):
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    return [n for n in names if not n.startswith(".") and os.path.isfile(os.path.join(directory, n))]


def _claimed_epochs(records):
    _, _, claimed, _ = _dirs(records)
    try:
        names = os.listdir(claimed)
    except FileNotFoundError:
        return []
    return sorted(int(n) for n in names if n.isdigit() and os.path.isdir(os.path.join(claimed, n)))


def item_dirs(records):
    """Every folder an item can sit in, newest state last: the pending folder, each `claimed/<epoch>/` (numeric
    order), then `done/`. The folders are not required to exist. An unreadable `claimed/` raises OSError."""
    root, _, claimed, done = _dirs(records)
    return [root] + [os.path.join(claimed, str(e)) for e in _claimed_epochs(records)] + [done]


def list_items(records):
    """[(kind, absolute path, epoch or None)], oldest first: `pending` items in inbox/, then `reconcile` items
    still claimed under an epoch older than the current one (their holder stopped before `done`)."""
    root, _, claimed, _ = _dirs(records)
    with address.locked(records, shared=True):
        addr = address.read(records)
        current = addr["epoch"] if addr else 0
        pending = [(os.path.join(root, n), n) for n in _files(root)]
        stale = []
        for epoch in _claimed_epochs(records):
            if epoch < current:
                directory = os.path.join(claimed, str(epoch))
                stale.extend((os.path.join(directory, n), n, epoch) for n in _files(directory))
    rows = [("pending", os.path.abspath(p), None, _published_at(p, n), n) for p, n in pending]
    rows.sort(key=lambda r: (r[3], r[4]))
    later = [("reconcile", os.path.abspath(p), e, _published_at(p, n), n) for p, n, e in stale]
    later.sort(key=lambda r: (r[3], r[4]))
    return [(kind, path, epoch) for kind, path, epoch, _, _ in rows + later]


def _locate(records, item):
    """Where an item named by path or bare name lives now: ('pending'|'claimed'|'done', path, epoch or None)."""
    name = os.path.basename(item.rstrip("/"))
    if not name or name.startswith(".") or name in (".", ".."):
        raise address.BadInput("not an inbox item: %r" % item)
    root, _, claimed, done = _dirs(records)
    if os.path.isfile(os.path.join(root, name)):
        return "pending", os.path.join(root, name), None
    for epoch in _claimed_epochs(records):
        path = os.path.join(claimed, str(epoch), name)
        if os.path.isfile(path):
            return "claimed", path, epoch
    if os.path.isfile(os.path.join(done, name)):
        return "done", os.path.join(done, name), None
    return None, None, None


def _move(src, dst_dir):
    """Rename `src` into `dst_dir`. Callers hold the records lock, so the free-target check can't be raced by
    another mover; writers only ever create names in inbox/ itself."""
    private.make_dirs(dst_dir)
    dst = os.path.join(dst_dir, os.path.basename(src))
    if os.path.lexists(dst):
        raise address.Refused("%s already exists; not overwriting it" % dst, cause="target-exists")
    os.rename(src, dst)
    _fsync_dir(dst_dir)
    return os.path.abspath(dst)


def claim(records, item, token):
    """Move a pending item (or one left claimed by an older epoch) into claimed/<current epoch>/."""
    _, _, claimed, _ = _dirs(records)
    with address.locked(records):
        addr = address.read(records)
        address.require_holder(addr, token)
        where, path, epoch = _locate(records, item)
        if where == "pending" or (where == "claimed" and epoch < addr["epoch"]):
            return _move(path, os.path.join(claimed, str(addr["epoch"])))
        if where == "claimed":
            raise address.Refused("already claimed in epoch %d: %s" % (epoch, path), cause="already-claimed")
        if where == "done":
            raise address.Refused("already done: %s" % path, cause="already-done")
        raise address.Refused("no such item in %s: %s" % (inbox_dir(records), item), cause="no-item")


def done(records, item, token):
    """Move an item claimed in the current epoch into done/. A pending item, or one an older epoch claimed, must be
    claimed first."""
    _, _, _, done_dir = _dirs(records)
    with address.locked(records):
        addr = address.read(records)
        address.require_holder(addr, token)
        where, path, epoch = _locate(records, item)
        if where == "claimed" and epoch == addr["epoch"]:
            return _move(path, done_dir)
        if where == "pending":
            raise address.Refused("not claimed yet: claim it before acting on it: %s" % path, cause="claim-first")
        if where == "claimed":
            raise address.Refused("claimed by epoch %d, not yours: claim it (it lists as `reconcile`) before marking "
                                  "it done: %s" % (epoch, path), cause="reconcile-first")
        if where == "done":
            raise address.Refused("already done: %s" % path, cause="already-done")
        raise address.Refused("no such claimed item: %s" % item, cause="no-item")

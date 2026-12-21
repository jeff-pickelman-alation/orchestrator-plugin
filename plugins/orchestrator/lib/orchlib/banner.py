"""The orchestrator's startup banner: the war-chief in `war-chief.txt`, shown to the partner once per `orch-boot`.

`orch-boot` arms a one-shot flag, `<plugin data dir>/banner/<session id>`, holding the status line, once it has marked
the session (`activation.boot_lines`). The hook that follows that same Bash call (`hooks/banner.py` on `PostToolUse`,
or on `PostToolUseFailure` when `orch-boot` exits non-zero; `gate.sh banner` starts it only while the flag exists)
takes it and prints the banner as a `systemMessage`. Claude Code shows a
`systemMessage` to the partner and does not send it to the model (docs/platform-notes.md § Hook messages on screen), so
the banner costs no context and asks the model for nothing. Seats (`orch-mark`) and plain sessions never arm it.
"""
from __future__ import annotations

import errno
import os
import stat
import time

from orchlib import config, private, sessionstate

DIR = "banner"
ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "war-chief.txt")
# 40 columns on screen: Claude Code indents every line of a multi-line systemMessage after the first by 5.
WIDTH = 35
MAX_FLAG = 1024
# A flag older than this is dropped unseen: the Bash call it was armed for showed nothing (a background `orch-boot`
# runs its PostToolUse hook at launch, before the flag exists), and a banner much later is no longer a start.
FRESH_SECONDS = 600


def art():
    with open(ART, encoding="utf-8") as fh:
        return fh.read().rstrip("\n")


def version(manifest_path):
    """The `version` of a plugin manifest, or None when it is unreadable or not a string."""
    data = config.load_json_object(manifest_path)
    value = data.get("version") if data else None
    return value if isinstance(value, str) and value else None


def status_line(plugin_version, live_seats):
    seats = "%d seat%s" % (live_seats, "" if live_seats == 1 else "s")
    name = "orchestrator v%s" % plugin_version if plugin_version else "orchestrator"
    return "%s · %s" % (name, seats)


def _fit(line):
    return line if len(line) <= WIDTH else line[:WIDTH - 1] + "…"


def message(status):
    """The banner's text. It opens with a newline: Claude Code draws the first line after its `<event> says: ` label,
    which would push the art's first row out of line with the rest."""
    text = "\n" + art()
    first = (status or "").split("\n", 1)[0].strip()
    return text + "\n" + _fit(first) if first else text


def _flag(data_dir, session):
    return sessionstate.session_path(data_dir, DIR, session)


def arm(data_dir, session, status):
    """Arm the banner for `session`'s next Bash call: None when armed, else a one-line reason. Never raises."""
    if not data_dir:
        return "no plugin data dir"
    path = _flag(data_dir, session)
    if path is None:
        return "bad session id"
    try:
        if not private.safe_dir(os.path.dirname(path)):
            return "cannot use %s" % os.path.dirname(path)
        private.write_replace(path, (status or "").encode("utf-8"))
    except OSError as exc:
        return exc.strerror or exc.__class__.__name__
    return None


def take(data_dir, session, now=None):
    """The banner armed for `session`, removing the flag so it shows once; None when none is armed, the flag is older
    than `FRESH_SECONDS`, or on any failure. A symlink at the flag's name is never followed, and any entry there that
    is not a regular file is removed unread. Of two calls that race, only the one whose unlink succeeds shows it."""
    path = _flag(data_dir, session)
    if path is None:
        return None
    try:
        # O_NONBLOCK: a FIFO at the flag's name would otherwise hold the hook in open() until its timeout.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | private.NOFOLLOW)
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
            try:
                os.unlink(path)  # a link or an unreadable entry is dropped, never shown
            except OSError:
                pass
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            # A folder or other entry at the flag's name opens but never reads as a flag; left in place, the gate
            # (`test -e`) would start Python on every Bash call of the session until the prune.
            os.close(fd)
            (os.rmdir if stat.S_ISDIR(info.st_mode) else os.unlink)(path)
            return None
        with os.fdopen(fd, "rb") as fh:
            age = (time.time() if now is None else now) - info.st_mtime
            status = fh.read(MAX_FLAG).decode("utf-8", "replace")
        os.unlink(path)
    except OSError:
        return None
    return message(status) if age <= FRESH_SECONDS else None

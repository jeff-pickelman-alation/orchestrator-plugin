"""Make a hidden terminal draw its whole screen again, by a size change on its own tty.

After an app restart the host registers a hidden session again with an empty screen and sees only the cells drawn from
then on, so a read of an idle Claude Code session lacks the input box's rules. Claude Code draws everything again when its
terminal changes size (SIGWINCH). The size is a property of the tty device, so any process of the same user can set it:
no byte reaches the session, no pane moves, and the size ends where it was. `superset terminals attach` would resize too,
but it also writes focus reports into the session (docs/platform-notes.md § A read that lost the input box).
"""
import fcntl
import os
import re
import signal
import stat
import struct
import termios
import time

HOLD = 0.1  # how long the smaller size stands; the shortest wait probed, and it drew the whole screen again
DEVICE = re.compile(r"^(?:tty[A-Za-z0-9]+|pts/\d+)$")
# Held back while the size is off by one, so a stopped run cannot leave it there. SIGTTOU is what a size change on the
# caller's own terminal raises from a background job.
HELD = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTTOU)


def _size(fd):
    return struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))


def _resize(fd, size):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", *size))


def nudge(tty, rows, cols, sleep=time.sleep):
    """Set `/dev/<tty>` one row and one column smaller, then back to `rows` x `cols`, the size the host's read reported.
    None when done, else why nothing was changed. A tty found exactly one smaller in both is what a run killed between the
    two steps leaves: it is set to the read's size, which redraws and repairs it. Any other difference refuses, since the
    tty may not be the one that was read. The size is put back only while it is still the one set here: the app may have
    resized the terminal meanwhile."""
    if not DEVICE.match(tty or ""):
        return "%r is not a tty name" % tty
    if not all(isinstance(n, int) and not isinstance(n, bool) and 2 < n < 10000 for n in (rows, cols)):
        return "the read reported no usable size"
    try:
        fd = os.open("/dev/" + tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as exc:
        return "%s could not be opened (%s)" % (tty, exc.strerror)
    try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
            return "%s is not a device" % tty
        found = _size(fd)
        whole, less = (rows, cols) + found[2:], (rows - 1, cols - 1) + found[2:]
        if found not in (whole, less):
            return "%s is %d x %d, not the %d x %d of the read" % (tty, found[0], found[1], rows, cols)
        before = signal.pthread_sigmask(signal.SIG_BLOCK, HELD)
        try:
            if found == whole:
                _resize(fd, less)
                sleep(HOLD)
            if _size(fd) == less:
                _resize(fd, whole)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
    except OSError as exc:
        return "the size of %s could not be changed (%s)" % (tty, exc.strerror)
    finally:
        os.close(fd)
    return None

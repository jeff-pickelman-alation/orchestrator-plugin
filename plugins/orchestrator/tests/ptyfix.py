"""A session on a pty the test owns, for the tests of the redraw (`redraw.nudge` and the re-seat gate that calls it).

`PtySession(folder, rows, cols, cwd)` starts a process that leads its own session on a new pty of that size, as a shell in a
terminal does. It writes into `folder`: `tty` (its tty's name, once it is ready), `resized` (one `<rows> <cols>` line per size
change it is told of) and `typed` (every byte that reaches its input, which a redraw must never send).
"""
import fcntl
import os
import pty
import signal
import struct
import sys
import termios
import time

CHILD = r'''
import fcntl, os, select, signal, struct, sys, termios, tty
folder, rows, cols = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
def path(name):
    return os.path.join(folder, name)
def told(*_):
    size = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))
    with open(path("resized"), "a") as fh:
        fh.write("%d %d\n" % size[:2])
tty.setraw(0)
fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 7, 9))
signal.signal(signal.SIGWINCH, told)
with open(path("tty.new"), "w") as fh:
    fh.write(os.ttyname(0))
os.rename(path("tty.new"), path("tty"))
parent = os.getppid()
while os.getppid() == parent:
    if select.select([0], [], [], 0.2)[0]:
        data = os.read(0, 1024)
        if not data:
            break
        with open(path("typed"), "ab") as fh:
            fh.write(data)
'''


class PtySession(object):
    def __init__(self, folder, rows, cols, cwd):
        self.folder = folder
        self.pid, self.master = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(cwd)
                os.execv(sys.executable, [sys.executable, "-c", CHILD, folder, str(rows), str(cols)])
            finally:
                os._exit(127)
        self.wait_for("tty")
        with open(os.path.join(folder, "tty")) as fh:
            self.tty = fh.read()[len("/dev/"):]

    def wait_for(self, name, limit=20):
        deadline = time.monotonic() + limit
        while not os.path.exists(os.path.join(self.folder, name)):
            if time.monotonic() > deadline:
                raise AssertionError("the pty session wrote no %s" % name)
            time.sleep(0.02)  # a file written by another process: no event to wait on short of a pipe the child would need

    def size(self):
        """(rows, cols, xpixel, ypixel) of the pty now."""
        return struct.unpack("HHHH", fcntl.ioctl(self.master, termios.TIOCGWINSZ, b"\0" * 8))

    def resize(self, rows, cols):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 7, 9))

    def told(self, count=None):
        """The sizes the session was told of, waiting until there are `count`."""
        deadline = time.monotonic() + 20
        while True:
            try:
                with open(os.path.join(self.folder, "resized")) as fh:
                    lines = [tuple(int(n) for n in line.split()) for line in fh]
            except OSError:
                lines = []
            if count is None or len(lines) >= count or time.monotonic() > deadline:
                return lines
            time.sleep(0.02)  # the child writes the pty asynchronously: a poll of its output, no event to wait on

    def typed(self):
        """What reached the session's input. A byte typed here first shows that the session reads it."""
        os.write(self.master, b"!")
        self.wait_for("typed")
        with open(os.path.join(self.folder, "typed"), "rb") as fh:
            return fh.read()[:-1]

    def close(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except (OSError, ChildProcessError):
            pass
        os.close(self.master)

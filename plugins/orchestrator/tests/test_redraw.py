"""Unit tests of `redraw.nudge` (the orchestrator-paradev plugin): the size change that makes a hidden terminal draw its
whole screen again. Each runs on a pty the test owns (`ptyfix`); no terminal of the machine is ever touched."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev", "lib")
sys.path.insert(0, HERE)
sys.path.insert(0, LIB)

import ptyfix
import redraw

PIXELS = (7, 9)


class NudgeTests(unittest.TestCase):

    def session(self, rows=32, cols=120):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        s = ptyfix.PtySession(folder, rows, cols, folder)
        self.addCleanup(s.close)
        return s

    def test_the_session_is_told_twice_the_size_is_back_and_no_byte_is_sent(self):
        s = self.session()
        self.assertIsNone(redraw.nudge(s.tty, 32, 120))
        self.assertEqual(s.told(2), [(31, 119), (32, 120)])
        self.assertEqual(s.size(), (32, 120) + PIXELS)
        self.assertEqual(s.typed(), b"")

    def test_another_size_than_the_reads_is_refused_untouched(self):
        for rows, cols in ((33, 120), (32, 121), (31, 119), (31, 120)):
            with self.subTest((rows, cols)):
                s = self.session()
                self.assertIn("32 x 120, not the %d x %d" % (rows, cols), redraw.nudge(s.tty, rows, cols))
                self.assertEqual(s.size(), (32, 120) + PIXELS)
                self.assertEqual(s.told(), [])

    def test_a_terminal_left_one_smaller_is_put_right(self):
        s = self.session(31, 119)
        self.assertIsNone(redraw.nudge(s.tty, 32, 120, sleep=self.fail))
        self.assertEqual(s.told(1), [(32, 120)])
        self.assertEqual(s.size(), (32, 120) + PIXELS)

    def test_a_size_the_app_set_meanwhile_stands(self):
        s = self.session()
        self.assertIsNone(redraw.nudge(s.tty, 32, 120, sleep=lambda _: s.resize(55, 150)))
        self.assertEqual(s.size(), (55, 150) + PIXELS)

    def test_a_run_stopped_between_the_two_steps_puts_the_size_back_first(self):
        s = self.session()
        code = ("import os, signal, sys; sys.path.insert(0, sys.argv[1]); import redraw; "
                "redraw.nudge(sys.argv[2], 32, 120, sleep=lambda _: os.kill(os.getpid(), signal.SIGTERM)); print('alive')")
        proc = subprocess.run([sys.executable, "-c", code, LIB, s.tty], capture_output=True, text=True, timeout=30)
        self.assertEqual((proc.returncode, proc.stdout), (-signal.SIGTERM, ""), proc.stderr)
        self.assertTrue(s.told(1), "the size never changed")  # with no hold the two signals may arrive as one
        self.assertEqual(s.size(), (32, 120) + PIXELS)

    def test_what_is_no_tty_or_no_size_is_refused(self):
        for name in ("", None, "null", "../etc/passwd", "ttys001/../../x", "??"):
            with self.subTest(name):
                self.assertIn("is not a tty name", redraw.nudge(name, 32, 120))
        for size in ((None, 120), (32, None), (2, 120), (True, 120), ("32", 120), (32, 100000)):
            with self.subTest(size):
                self.assertIn("no usable size", redraw.nudge("ttys001", *size))
        self.assertIn("could not be opened", redraw.nudge("ttyNoSuchDevice0", 32, 120))


if __name__ == "__main__":
    unittest.main()

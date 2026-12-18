"""A lock or log file that is a symlink is refused, and every caller reports it as one line, never a traceback.

The helpers open lock and append-only files with `NOFOLLOW`, so a link raises one `OSError(ELOOP, "a symlink is
refused", path)`. One test per caller family: the helper, the records lock (a bin subprocess), the PR watcher's lock and
log, the re-seat lock, the mark retry lock and the close guard's log.
"""
import errno
import os
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))

from orchlib import private, prwatchstate
import closehook
import privatefs
import seatreseat
import workspacemark

BIN = os.path.join(PLUGINS, "orchestrator", "bin")


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        open(os.path.join(self.root, "real"), "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def link(self, *parts):
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(os.path.join(self.root, "real"), path)
        return path

    def assertLinkRefused(self, ctx, path):
        self.assertEqual(ctx.exception.errno, errno.ELOOP)
        self.assertIn("symlink", str(ctx.exception))
        self.assertIn(path, str(ctx.exception))


class HelperTests(LinkCase):
    def test_both_helpers_refuse_a_link_with_the_path_and_the_reason(self):
        for mod in (private, privatefs):
            for fn in (mod.open_lock, mod.open_append):
                path = self.link("%s-%s" % (mod.__name__, fn.__name__))
                with self.assertRaises(OSError) as ctx:
                    fn(path)
                self.assertLinkRefused(ctx, path)


class OwnDirTests(LinkCase):
    def test_a_linked_folder_is_refused_with_the_path_and_the_reason(self):
        os.mkdir(os.path.join(self.root, "target"))
        path = os.path.join(self.root, "linked")
        os.symlink(os.path.join(self.root, "target"), path)
        with self.assertRaises(OSError) as ctx:
            private.open_own_dir(path)
        self.assertLinkRefused(ctx, path)

    def test_a_real_folder_opens_and_a_file_or_a_missing_name_does_not(self):
        fd = private.open_own_dir(self.root)
        try:
            self.assertIn("real", os.listdir(fd))
        finally:
            os.close(fd)
        with self.assertRaises(OSError) as ctx:
            private.open_own_dir(os.path.join(self.root, "real"))
        self.assertEqual(ctx.exception.errno, errno.ENOTDIR)
        with self.assertRaises(FileNotFoundError):
            private.open_own_dir(os.path.join(self.root, "absent"))

    def test_another_users_folder_is_refused(self):
        real = os.getuid
        private.os.getuid = lambda: real() + 1  # the folder's owner, read by fstat, is now someone else
        try:
            with self.assertRaises(OSError) as ctx:
                private.open_own_dir(self.root)
        finally:
            private.os.getuid = real
        self.assertEqual(ctx.exception.errno, errno.EPERM)
        self.assertIn("another user", str(ctx.exception))
        self.assertIn(self.root, str(ctx.exception))

    def test_with_a_root_a_path_not_below_it_is_refused(self):
        for path in (self.root, os.path.dirname(self.root), os.path.join(os.path.dirname(self.root), "elsewhere")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                private.open_own_dir(path, self.root)

    def test_with_a_root_a_file_or_another_users_folder_on_the_way_is_refused_by_its_path(self):
        with self.assertRaises(OSError) as ctx:
            private.open_own_dir(os.path.join(self.root, "real", "below"), self.root)
        self.assertEqual((ctx.exception.errno, ctx.exception.filename), (errno.ENOTDIR, os.path.join(self.root, "real")))
        below = os.path.join(self.root, "a", "b")
        os.makedirs(below)
        os.close(private.open_own_dir(below, self.root))  # control: this user's folders open
        real = os.getuid
        private.os.getuid = lambda: real() + 1
        try:
            with self.assertRaises(OSError) as ctx:
                private.open_own_dir(below, self.root)
        finally:
            private.os.getuid = real
        self.assertEqual((ctx.exception.errno, ctx.exception.filename), (errno.EPERM, os.path.join(self.root, "a")))


class RecordsLockBinTests(LinkCase):
    def test_a_linked_records_lock_is_one_stderr_line_and_exit_2(self):
        records = os.path.join(self.root, "rec")
        path = self.link("rec", "ORCHESTRATOR.lock")
        proc = subprocess.run([sys.executable, os.path.join(BIN, "orch-inbox"), "list", "--dir", records],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("symlink", proc.stderr)
        self.assertIn(path, proc.stderr)


class WatcherTests(LinkCase):
    def test_a_linked_watcher_lock_raises_the_refusal(self):
        lock = self.link("home", "pr-watch.lock")
        with self.assertRaises(OSError) as ctx:
            with prwatchstate._flock(lock):
                pass
        self.assertLinkRefused(ctx, lock)

    def test_a_linked_watcher_log_raises_the_refusal(self):
        store = prwatchstate.Store(os.path.join(self.root, "home"), None, "o/r", 5)
        log = self.link("home", "o", "r", "pr-5.log")
        self.assertEqual(log, store.log_path)
        with self.assertRaises(OSError) as ctx:
            store.log(["x"], 0)
        self.assertLinkRefused(ctx, log)


class ReseatLockTests(LinkCase):
    def test_a_linked_reseat_lock_is_a_refusal_not_a_traceback(self):
        ctx = types.SimpleNamespace(records=os.path.join(self.root, "rec"), opts=types.SimpleNamespace(seat="s1"))
        path = self.link("rec", ".seat-reseat-s1.lock")
        with self.assertRaises(seatreseat.Stop) as caught:
            seatreseat.take_lock(ctx)
        self.assertEqual(caught.exception.code, seatreseat.EXIT_REFUSED)
        self.assertIn("symlink", str(caught.exception))
        self.assertIn(path, str(caught.exception))


class MarkLockTests(LinkCase):
    def test_a_linked_retry_lock_raises_the_refusal_not_none(self):
        lock = self.link("mark-retry", "x.lock")
        with self.assertRaises(OSError) as ctx:
            workspacemark.take_lock(lock)
        self.assertLinkRefused(ctx, lock)


class CloseGuardLogTests(LinkCase):
    def test_a_linked_would_refuse_log_raises_and_the_hook_caller_catches_it(self):
        env = {"CLAUDE_PLUGIN_DATA": self.root}
        log = self.link(closehook.LOG_DIR, closehook.LOG_NAME)
        with self.assertRaises(OSError) as ctx:
            closehook.append_log(env, "line")
        self.assertLinkRefused(ctx, log)


if __name__ == "__main__":
    unittest.main()

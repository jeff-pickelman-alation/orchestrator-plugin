"""Tests for sessionlocate and `orch-roster locate`: a session is located in a terminal only on a positive match of the
plugin's session state, a live process with the same start, and Claude Code's registry naming that session now."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import procs, sessionlocate

import envfix

ROSTER = os.path.join(PLUGIN, "bin", "orch-roster")
SID = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-8888-7777-6666-555555555555"
START = "Fri Dec 18 22:38:41 2026"


def snap(*rows, ok=True):
    return procs.Snapshot([{"pid": pid, "ppid": 1, "etime_s": 5, "start": start, "argv": "claude", "cwd": None}
                           for pid, start in rows], True, ok)


class LocateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = envfix.isolate(self, self.tmp)
        self.data = os.path.join(self.tmp, "data")
        self.registry = os.path.join(self.config, "sessions")
        os.makedirs(os.path.join(self.data, "sessions"))
        os.makedirs(self.registry)

    def state(self, session=SID, **fields):
        body = {"terminal": "T-pred", "pid": 4242, "pid_start": START}
        body.update(fields)
        body = {k: v for k, v in body.items() if v is not None}
        with open(os.path.join(self.data, "sessions", session + ".json"), "w") as fh:
            json.dump(body, fh)

    def reg(self, pid=4242, name=None, **fields):
        body = {"pid": pid, "sessionId": SID, "procStart": START, "kind": "interactive"}
        body.update(fields)
        with open(os.path.join(self.registry, name or "%d.json" % pid), "w") as fh:
            json.dump(body, fh)

    def locate(self, snapshot=None):
        return sessionlocate.locate(self.data, self.registry, SID, snapshot or snap((4242, START)))


class LocateTests(LocateCase):
    def test_located_on_every_check(self):
        self.state()
        self.reg()
        self.assertEqual(self.locate(), ("located", "T-pred"))

    def test_a_clear_in_the_same_process_is_unlocated(self):
        # Claude Code rewrites the registry's sessionId on /clear; the plugin's state (unmarked: no longer updated)
        # still names the process. The terminal now runs another session: never closed as this one.
        self.state()
        self.reg(sessionId=OTHER)
        verdict, why = self.locate()
        self.assertEqual(verdict, "unlocated")
        self.assertIn("another session", why)

    def test_an_exited_process_is_unlocated(self):
        self.state()
        self.reg()
        for snapshot, needle in ((snap(), "gone"), (snap((4242, "Fri Dec 18 22:00:00 2026")), "gone"),
                                 (snap((4242, START), ok=False), "not known alive")):
            with self.subTest(needle=needle):
                verdict, why = self.locate(snapshot)
                self.assertEqual(verdict, "unlocated")
                self.assertIn(needle, why)

    def test_no_registry_entry_is_unlocated(self):
        # /exit removes the registry file while the terminal stays listed (as a shell)
        self.state()
        verdict, why = self.locate()
        self.assertEqual(verdict, "unlocated")
        self.assertIn("no readable entry", why)

    def test_a_registry_entry_for_another_start_is_unlocated(self):
        self.state()
        self.reg(procStart="Fri Dec 18 22:38:44 2026")
        self.assertEqual(self.locate()[0], "unlocated")
        self.reg(procStart="Fri Dec 18 22:38:42 2026")  # within the slack: one reader crossed a second boundary
        self.assertEqual(self.locate(), ("located", "T-pred"))

    def test_a_registry_entry_naming_another_pid_is_unlocated(self):
        self.state()
        self.reg(pid=4243, name="4242.json")
        self.assertEqual(self.locate()[0], "unlocated")

    def test_a_second_registry_entry_naming_the_session_is_unlocated(self):
        # a resume elsewhere: another process runs the same session, so the state's terminal is not proved
        self.state()
        self.reg()
        self.reg(pid=5151, procStart="Fri Dec 18 23:00:00 2026")
        verdict, why = self.locate()
        self.assertEqual(verdict, "unlocated")
        self.assertIn("5151.json", why)

    def test_a_state_without_terminal_or_process_is_unlocated(self):
        self.reg()
        for fields, needle in (({"terminal": None}, "no terminal"), ({"pid": None}, "no process"),
                               ({"pid_start": None}, "no process"), ({"pid": "4242"}, "no process"),
                               ({"pid": True}, "no process")):
            with self.subTest(fields=fields):
                self.state(**fields)
                verdict, why = self.locate()
                self.assertEqual(verdict, "unlocated")
                self.assertIn(needle, why)

    def test_no_state_is_unlocated(self):
        self.reg()
        self.assertEqual(self.locate()[0], "unlocated")
        self.assertEqual(sessionlocate.locate(None, self.registry, SID, snap((4242, START)))[0], "unlocated")

    def test_an_unlistable_registry_is_unlocated(self):
        self.state()
        self.reg()
        verdict, why = sessionlocate.locate(self.data, os.path.join(self.tmp, "absent"), SID, snap((4242, START)))
        self.assertEqual(verdict, "unlocated")


class LocateCliTests(LocateCase):
    """`orch-roster locate` against a real live process: the test's own child stands in for a Claude process."""

    def start_child(self):
        # the child only has to stay alive while the test reads it; the cleanup kills it, so nothing waits the minute
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(child.pid)], capture_output=True, text=True,
                             env=dict(os.environ, **procs.PS_ENV)).stdout
        return child.pid, " ".join(out.split())

    def run_cli(self, *args):
        return subprocess.run([sys.executable, ROSTER, "locate"] + list(args), capture_output=True, text=True,
                              timeout=30)

    def test_located_then_unlocated_after_a_clear(self):
        pid, start = self.start_child()
        self.state(pid=pid, pid_start=start)
        self.reg(pid=pid, procStart=start)
        proc = self.run_cli("--session", SID, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout), (0, "located T-pred\n"), proc.stderr)
        self.reg(pid=pid, procStart=start, sessionId=OTHER)
        proc = self.run_cli("--session", SID, "--data-dir", self.data)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(proc.stdout.startswith("unlocated "), proc.stdout)

    def test_bad_input(self):
        for args in (("--session", "a b", "--data-dir", self.data), ("--session", "../x", "--data-dir", self.data),
                     ("--session", SID)):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
                self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()

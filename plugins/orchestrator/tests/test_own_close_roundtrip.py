"""The `close:` line `orch-own-workspace` prints is a command `orch-close` accepts. Each case builds the world with the
`OwnCase` fixtures of test_own_workspace, takes the printed line, fills the token placeholder and runs it with
`--dry-run` under the same environment: the verdict must be `allowed:`. A line the printer emits that the guard
refuses (a flag it does not take, a classification it does not share) would strand the orchestrator at close time."""
import os
import shlex
import subprocess
import sys
import unittest

from test_own_workspace import (OwnCase, ME, OWN, PANE_OWN, PANE_PREV, PREV, WS, layout, session)

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev")
ORCH_CLOSE = os.environ.get("ORCH_CLOSE_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-close")
TOKEN = "t" * 32


class RoundTrip(OwnCase):
    def close_lines(self, lines):
        found = [l.strip()[len("close: "):] for l in lines if l.strip().startswith("close: ")]
        self.assertTrue(found, lines)
        return found

    def dry_run(self, line):
        self.assertTrue(line.startswith("orch-close "), line)
        self.assertIn(" --token <yours> ", line)
        argv = shlex.split(line.replace("<yours>", TOKEN))[1:]
        proc = subprocess.run([sys.executable, ORCH_CLOSE] + argv + ["--dry-run"], capture_output=True, text=True,
                              env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith("allowed:"), proc.stdout)
        return proc

    def acted_on(self):
        return [c for c in self.calls() if c[:2] in (["panes", "close"], ["terminals", "close"])]

    def test_finished_by_screen_with_a_pane(self):
        self.world(reads={PREV: [self.screen("finished.txt")]})
        for line in self.close_lines(self.out(self.run_own())):
            self.assertIn("--pane %s" % PANE_PREV, line)
            self.dry_run(line)
        self.assertEqual(self.acted_on(), [])  # a dry run acts on nothing

    def test_a_terminal_no_pane_shows(self):
        self.world(reads={PREV: [self.screen("finished.txt")]}, panes=layout([[(PANE_OWN, OWN)]]))
        for line in self.close_lines(self.out(self.run_own())):
            self.assertIn("--terminal %s" % PREV, line)
            self.dry_run(line)
        self.assertEqual(self.acted_on(), [])

    def test_an_exited_predecessor(self):
        self.world(sessions=[session(OWN), session(PREV, exited=True)])
        for line in self.close_lines(self.out(self.run_own())):
            self.dry_run(line)

    def test_a_me_line_candidate(self):
        self.world(prev=None, me=ME, sessions=[session(OWN), session(ME)], reads={ME: [self.screen("finished.txt")]},
                   panes=layout([[(PANE_OWN, OWN)], [("pane-me", ME)]]))
        lines = self.close_lines(self.out(self.run_own()))
        self.assertTrue(any("pane-me" in l for l in lines), lines)
        for line in lines:
            self.dry_run(line)

    def test_an_older_orchestrators_terminal_is_allowed_by_orch_close_and_a_guessed_one_is_refused(self):
        """The older path's close line passes the guard (the guard re-reads the same classes); with the handed= mark
        removed the same line is refused, since the terminal then reads `other` there too."""
        self.older_world()
        lines = self.out(self.hand())
        line = [l for l in self.close_lines(lines) if self.PANE_OLD in l][0]
        self.dry_run(line)
        self.older_world(rows=["retired-terminal terminal=%s of=orch-a" % self.OLD])
        argv = shlex.split(line.replace("<yours>", TOKEN))[1:]
        proc = subprocess.run([sys.executable, ORCH_CLOSE] + argv + ["--dry-run", "--read-gap", "0"],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith("refused:"), proc.stdout)

    def test_a_located_hand_handover_is_allowed_by_orch_close_and_refused_once_unlocated(self):
        """A human-path hand-over's prev_terminal, located by the address's prev_session: the close line passes the
        guard (it reads the same candidates through `predecessor_classes`). With `locate` answering unlocated the same
        line is refused: the guard does not close on the recorded terminal alone."""
        self.hand_world(by="hand", prev_session=self.PREV_SESS, locate=self.located_at(PREV))
        line = self.close_lines(self.out(self.hand()))[0]
        self.assertIn("--pane %s" % PANE_PREV, line)
        self.dry_run(line + " --read-gap 0")
        self.put("locate.json", {self.PREV_SESS: [1, "unlocated its process 4242 is gone"]})
        self.setUp_reset()
        argv = shlex.split(line.replace("<yours>", TOKEN))[1:]
        proc = subprocess.run([sys.executable, ORCH_CLOSE] + argv + ["--dry-run", "--read-gap", "0"],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith("refused:"), proc.stdout)

    def test_a_line_naming_another_workspace_is_refused(self):
        """The control: the dry run is not a rubber stamp. The same line with the workspace changed is refused."""
        self.world(reads={PREV: [self.screen("finished.txt")]})
        line = self.close_lines(self.out(self.run_own()))[0].replace("--workspace %s" % WS, "--workspace ws-elsewhere")
        argv = shlex.split(line.replace("<yours>", TOKEN))[1:]
        proc = subprocess.run([sys.executable, ORCH_CLOSE] + argv + ["--dry-run"], capture_output=True, text=True,
                              env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith("refused:"), proc.stdout)


# The base's own tests are test_own_workspace's: only the round-trip cases run here.
for _name in dir(OwnCase):
    if _name.startswith("test") and _name not in RoundTrip.__dict__:
        setattr(RoundTrip, _name, None)
del OwnCase  # the imported base is not collected again in this module

if __name__ == "__main__":
    unittest.main()

"""Tests for `hooks/kill_guard.py` run as a subprocess, the way the gate starts it: a refusal is exit 2 with the stderr text and
nothing on stdout; an allowed call is exit 0 and silent; the hook's own failures are a `systemMessage` note and exit 0."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
HOOK = os.path.join(PLUGIN, "hooks", "kill_guard.py")


def payload(command, tool="Bash"):
    return json.dumps({"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": tool,
                       "tool_input": {"command": command}})


class HookTests(unittest.TestCase):
    def run_hook(self, stdin, root=None):
        env = {"PATH": os.environ["PATH"]}
        if root:
            env["CLAUDE_PLUGIN_ROOT"] = root
        return subprocess.run([sys.executable, HOOK], input=stdin, capture_output=True, text=True, env=env, timeout=30,
                              cwd=tempfile.gettempdir())

    def test_a_broad_kill_is_refused_with_the_reason_on_stderr(self):
        proc = self.run_hook(payload("pkill -f x"))
        self.assertEqual((proc.returncode, proc.stdout), (2, ""))
        self.assertIn("kill guard:", proc.stderr)
        self.assertIn("harness task id", proc.stderr)

    def test_a_refusal_prints_nothing_on_stdout_even_for_a_raw_read(self):
        proc = self.run_hook(payload("a=pkill; $a x"))
        self.assertEqual((proc.returncode, proc.stdout), (2, ""))
        self.assertIn("Matched on the call's text because", proc.stderr)

    def test_a_call_that_only_names_the_word_is_allowed_silently(self):
        proc = self.run_hook(payload("grep pkill notes"))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_a_recorded_pid_kill_is_allowed(self):
        proc = self.run_hook(payload("kill $PID"))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_another_tool_is_not_judged(self):
        proc = self.run_hook(payload("pkill x", tool="Read"))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_malformed_input_is_a_note_and_exit_0(self):
        for stdin in ("{not json", "[]", "null", "", '{"tool_name":"Bash","tool_input":5}',
                      '{"tool_name":"Bash","tool_input":{"command":7}}'):
            with self.subTest(stdin=stdin):
                proc = self.run_hook(stdin)
                self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                if proc.stdout:
                    self.assertEqual(list(json.loads(proc.stdout)), ["systemMessage"])

    def test_input_over_1_mib_is_refused_when_it_names_the_word(self):
        proc = self.run_hook(payload("pkill x" + " " * (1 << 20)))
        self.assertEqual((proc.returncode, proc.stdout), (2, ""))
        self.assertIn("over 1 MiB", proc.stderr)

    def test_input_over_1_mib_without_the_word_is_allowed_with_a_note(self):
        proc = self.run_hook(payload("echo hi" + " " * (1 << 20)))
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertIn("over 1 MiB", json.loads(proc.stdout)["systemMessage"])

    def test_a_missing_lib_is_a_note_and_exit_0(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        hooks = os.path.join(tmp, "hooks")
        os.makedirs(hooks)
        copy = os.path.join(hooks, "kill_guard.py")
        shutil.copy(HOOK, copy)
        proc = subprocess.run([sys.executable, copy], input=payload("pkill x"), capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "CLAUDE_PLUGIN_ROOT": tmp}, timeout=30)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertIn("internal error", json.loads(proc.stdout)["systemMessage"])


if __name__ == "__main__":
    unittest.main()

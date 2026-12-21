"""Tests for the session title a launch prompt asks for: `orchlib.sessiontitle`, the `title` mode of `gate.sh` and the
`session_title.py` hook."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
from orchlib import sessiontitle

HOOK = os.path.join(PLUGIN, "hooks", "session_title.py")
GATE = os.path.join(PLUGIN, "hooks", "gate.sh")


def marker(title):
    return "(%s%s)" % (sessiontitle.MARKER, title)


def submit(prompt, **extra):
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": prompt}
    payload.update(extra)
    return payload


class LibTests(unittest.TestCase):
    def test_a_marker_round_trips_through_a_prompt(self):
        prompt = "Read /x/continuation.md. Then go. " + marker("[orc] my-effort")
        self.assertEqual(sessiontitle.title_from_prompt(prompt), "[orc] my-effort")

    def test_the_title_is_the_hooks_session_title_output(self):
        out = sessiontitle.hook_output(submit("go " + marker("[orc] d")))
        self.assertEqual(out, {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": "[orc] d"}})

    def test_a_title_already_set_is_never_replaced(self):
        prompt = "go " + marker("[orc] d")
        self.assertIsNotNone(sessiontitle.hook_output(submit(prompt)))  # control: the same prompt, no title yet
        self.assertIsNone(sessiontitle.hook_output(submit(prompt, session_title="renamed by hand")))

    def test_other_events_and_prompts_with_no_marker_give_nothing(self):
        self.assertIsNone(sessiontitle.hook_output(submit("Read x and follow it.")))
        self.assertIsNone(sessiontitle.hook_output(dict(submit("go (orch-session-title=t)"), hook_event_name="Stop")))

    def test_an_unusable_title_is_dropped(self):
        for bad in ("", "  ", "a(b", "a)b", "x" * 81, "a\x07b", None, 5):
            self.assertIsNone(sessiontitle.clean(bad), repr(bad))
        self.assertIsNone(sessiontitle.title_from_prompt("go (orch-session-title=)"))
        self.assertIsNone(sessiontitle.title_from_prompt(7))

    def test_only_a_closing_marker_counts(self):
        quoted = "Here is the launch text: (orch-session-title=[orc] d) and more words after it"
        self.assertIsNone(sessiontitle.title_from_prompt(quoted))
        self.assertEqual(sessiontitle.title_from_prompt(quoted + " " + marker("t") + "\n"), "t")

    def test_a_session_is_titled_once(self):
        with tempfile.TemporaryDirectory() as data:
            payload = submit("go " + marker("[orc] d"), session_id="s1")
            self.assertIsNotNone(sessiontitle.hook_output(payload, data))
            self.assertTrue(sessiontitle.claim(data, "s1"))
            self.assertIsNone(sessiontitle.hook_output(payload, data))  # the same session's later prompt
            self.assertFalse(sessiontitle.claim(data, "s1"))
            self.assertIsNotNone(sessiontitle.hook_output(dict(payload, session_id="s2"), data))  # control: another one
            self.assertFalse(sessiontitle.claim(data, "../x"))  # an id that names no file


class HookTests(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)

    def run_hook(self, payload, via_gate=False):
        cmd = ["sh", GATE, "title", HOOK] if via_gate else [sys.executable, HOOK]
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(cmd, input=raw, capture_output=True, text=True, timeout=30,
                              env={"PATH": os.environ["PATH"], "CLAUDE_PLUGIN_DATA": self.data})

    def test_the_hook_prints_one_object_for_a_marked_prompt(self):
        proc = self.run_hook(submit("go " + marker("[orc] d")))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["sessionTitle"], "[orc] d")

    def test_a_hook_with_no_data_dir_still_prints_the_title(self):
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps(submit("go " + marker("[orc] d"))),
                              capture_output=True, text=True, timeout=30, env={"PATH": os.environ["PATH"], "HOME": "/nonexistent"})
        self.assertIn('"sessionTitle": "[orc] d"', proc.stdout)

    def test_a_title_that_was_never_printed_is_not_recorded(self):
        payload = submit("go " + marker("[orc] d"), session_id="never")
        self.assertIsNotNone(sessiontitle.hook_output(payload, self.data))
        self.assertIsNotNone(sessiontitle.hook_output(payload, self.data))  # asking records nothing: only `claim` does
        self.assertTrue(sessiontitle.claim(self.data, "never"))
        self.assertIsNone(sessiontitle.hook_output(payload, self.data))

    def test_the_hook_titles_a_session_once(self):
        payload = submit("go " + marker("[orc] d"), session_id="once")
        self.assertIn("sessionTitle", self.run_hook(payload).stdout)
        self.assertEqual(self.run_hook(payload).stdout, "")

    def test_the_gate_starts_python_only_for_the_marker(self):
        with_marker = self.run_hook(submit("go " + marker("[orc] d")), via_gate=True)
        self.assertIn("sessionTitle", with_marker.stdout)  # control: the gate does start the hook
        without = self.run_hook(submit("Read x and follow it."), via_gate=True)
        self.assertEqual((without.returncode, without.stdout, without.stderr), (0, "", ""))

    def test_a_missing_script_exits_0_and_blocks_nothing(self):
        proc = subprocess.run(["sh", GATE, "title", os.path.join(self.data, "absent.py")],
                              input=json.dumps(submit("go " + marker("t"))), capture_output=True, text=True, timeout=30,
                              env={"PATH": os.environ["PATH"], "CLAUDE_PLUGIN_DATA": self.data})
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))

    def test_a_plain_session_writes_only_its_own_private_record(self):
        payload = submit("go " + marker("[orc] d"), session_id="plain-1")
        self.assertIn("sessionTitle", self.run_hook(payload).stdout)
        entries = sorted(os.listdir(self.data))
        self.assertEqual(entries, ["titled"])
        self.assertEqual(os.listdir(os.path.join(self.data, "titled")), ["plain-1"])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.data, "titled")).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.data, "titled", "plain-1")).st_mode), 0o600)

    def test_a_malformed_payload_prints_nothing_and_exits_0(self):
        for raw in ("", "{not json", "[]", "null"):
            proc = self.run_hook(raw)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""), raw)


if __name__ == "__main__":
    unittest.main()

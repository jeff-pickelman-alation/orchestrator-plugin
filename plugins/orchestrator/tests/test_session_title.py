"""Tests for the session title a launch prompt asks for: `orchlib.sessiontitle`, the `title` mode of `gate.sh` and the
`session_title.py` hook."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
from orchlib import sessiontitle  # noqa: E402

HOOK = os.path.join(PLUGIN, "hooks", "session_title.py")
GATE = os.path.join(PLUGIN, "hooks", "gate.sh")


def submit(prompt, **extra):
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": prompt}
    payload.update(extra)
    return payload


class LibTests(unittest.TestCase):
    def test_a_marker_round_trips_through_a_prompt(self):
        prompt = "Read /x/continuation.md. Then go. " + sessiontitle.marker("[orc] my-effort")
        self.assertEqual(sessiontitle.title_from_prompt(prompt), "[orc] my-effort")

    def test_the_title_is_the_hooks_session_title_output(self):
        out = sessiontitle.hook_output(submit("go " + sessiontitle.marker("[orc] d")))
        self.assertEqual(out, {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": "[orc] d"}})

    def test_a_title_already_set_is_never_replaced(self):
        prompt = "go " + sessiontitle.marker("[orc] d")
        self.assertIsNotNone(sessiontitle.hook_output(submit(prompt)))  # control: the same prompt, no title yet
        self.assertIsNone(sessiontitle.hook_output(submit(prompt, session_title="renamed by hand")))

    def test_other_events_and_prompts_with_no_marker_give_nothing(self):
        self.assertIsNone(sessiontitle.hook_output(submit("Read x and follow it.")))
        self.assertIsNone(sessiontitle.hook_output(dict(submit("go (orch-session-title=t)"), hook_event_name="Stop")))

    def test_an_unusable_title_is_dropped(self):
        for bad in ("", "  ", "a(b", "a)b", "x" * 81, "a\x07b", None, 5):
            self.assertEqual(sessiontitle.marker(bad), "", repr(bad))
        self.assertIsNone(sessiontitle.title_from_prompt("go (orch-session-title=)"))
        self.assertIsNone(sessiontitle.title_from_prompt(7))

    def test_the_last_marker_wins(self):
        prompt = "(orch-session-title=first) later (orch-session-title=second)"
        self.assertEqual(sessiontitle.title_from_prompt(prompt), "second")

    def test_resume_text_carries_the_rename_command(self):
        text = sessiontitle.resume_text("/r/eff", "[orc] d", "abc123")
        self.assertIn("orch-inbox address rename --dir /r/eff --token <your token>", text)
        self.assertIn("[orc] d [abc123]", text)
        self.assertIn("[orc] d", sessiontitle.resume_text("/r/eff", "[orc] d", None))


class HookTests(unittest.TestCase):
    def run_hook(self, payload, via_gate=False):
        cmd = ["sh", GATE, "title", HOOK] if via_gate else [sys.executable, HOOK]
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(cmd, input=raw, capture_output=True, text=True, timeout=30,
                              env={"PATH": os.environ["PATH"]})

    def test_the_hook_prints_one_object_for_a_marked_prompt(self):
        proc = self.run_hook(submit("go " + sessiontitle.marker("[orc] d")))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["sessionTitle"], "[orc] d")

    def test_the_gate_starts_python_only_for_the_marker(self):
        with_marker = self.run_hook(submit("go " + sessiontitle.marker("[orc] d")), via_gate=True)
        self.assertIn("sessionTitle", with_marker.stdout)  # control: the gate does start the hook
        without = self.run_hook(submit("Read x and follow it."), via_gate=True)
        self.assertEqual((without.returncode, without.stdout, without.stderr), (0, "", ""))

    def test_a_malformed_payload_prints_nothing_and_exits_0(self):
        for raw in ("", "{not json", "[]", "null"):
            proc = self.run_hook(raw)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""), raw)


if __name__ == "__main__":
    unittest.main()

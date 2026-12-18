"""Tests for the question tool's hook (`hooks/question_form.py`) and `orch-questions hook-sync`, run as subprocesses
with the payload shapes Claude Code sends (probed: PreToolUse and PostToolUse carry `session_id`, `tool_use_id`,
`tool_input.questions`; PostToolUse's `tool_response.answers` is keyed by question text).

HOME and CLAUDE_CONFIG_DIR point into a scratch dir; PATH holds only python3's own directory, so nothing here depends
on a plugin `bin/` being on a hook's PATH (it is not).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
HOOK = os.path.join(PLUGIN, "hooks", "question_form.py")
CLI = os.path.join(PLUGIN, "bin", "orch-questions")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, seatwait

SESSION = "sess-1"


def item(text="Which way?", header="Pick", labels=("A", "B")):
    return {"question": text, "header": header, "multiSelect": False,
            "options": [{"label": l, "description": "the %s way" % l} for l in labels]}


def payload(event, items, answers=None, session=SESSION, call="toolu_1", **extra):
    data = {"session_id": session, "hook_event_name": event, "tool_name": "AskUserQuestion", "tool_use_id": call,
            "tool_input": {"questions": items}}
    if answers is not None:
        data["tool_response"] = {"questions": items, "answers": answers, "annotations": {}}
    data.update(extra)
    return data


class HookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "effort")
        os.makedirs(self.records)
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg)
        self.env = {"HOME": self.tmp, "CLAUDE_CONFIG_DIR": cfg, "PATH": os.path.dirname(sys.executable)}
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        address.set_state(self.records, "tok", 0, "online", name="orch-01", session=SESSION)

    def run_script(self, argv, data):
        stdin = data if isinstance(data, str) else json.dumps(data)
        return subprocess.run([sys.executable] + argv, input=stdin, capture_output=True, text=True, timeout=60,
                              env=self.env)

    def hook(self, data):
        proc = self.run_script([HOOK], data)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        return proc.stdout

    def context(self, out, event):
        data = json.loads(out)
        self.assertEqual(data["hookSpecificOutput"]["hookEventName"], event)
        return data["hookSpecificOutput"]["additionalContext"]

    def names(self, folder):
        d = os.path.join(self.records, "questions", folder)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []


class QuestionFormHookTests(HookCase):
    def test_pre_files_and_names_the_id(self):
        line = self.context(self.hook(payload("PreToolUse", [item()])), "PreToolUse")
        self.assertEqual(len(self.names("open")), 1)
        self.assertIn(self.names("open")[0][:-len(".json")], line)
        self.assertIn("on disk before the form showed", line)

    def test_post_records_and_names_acted(self):
        self.hook(payload("PreToolUse", [item()]))
        qid = self.names("open")[0][:-len(".json")]
        line = self.context(self.hook(payload("PostToolUse", [item()], {"Which way?": "B"})), "PostToolUse")
        self.assertEqual(self.names("answered"), [qid + ".json"])
        self.assertIn("orch-questions acted <id>", line)
        self.assertIn("%s Pick = B" % qid, line)

    def test_post_records_an_empty_pick_list_as_none_picked(self):
        fruit = dict(item("Which fruit?", "Fruit", ("Apple", "Pear")), multiSelect=True)
        self.hook(payload("PreToolUse", [fruit]))
        qid = self.names("open")[0][:-len(".json")]
        line = self.context(self.hook(payload("PostToolUse", [fruit], {})), "PostToolUse")
        self.assertEqual(self.names("answered"), [qid + ".json"])
        self.assertIn("%s Fruit = (none picked)" % qid, line)

    def test_post_without_answers_records_nothing(self):  # no `tool_response`: not a submitted form
        fruit = dict(item("Which fruit?", "Fruit", ("Apple", "Pear")), multiSelect=True)
        self.hook(payload("PreToolUse", [fruit]))
        line = self.context(self.hook(payload("PostToolUse", [fruit])), "PostToolUse")
        self.assertEqual(self.names("answered"), [])
        self.assertEqual(len(self.names("open")), 1)
        self.assertIn("Left open", line)

    def test_not_here_prints_nothing_and_writes_nothing(self):
        self.assertEqual(self.hook(payload("PreToolUse", [item()], session="other")), "")
        self.assertEqual(self.names("open"), [])

    def test_a_folder_held_by_another_session_is_never_written(self):
        address.set_state(self.records, "tok2", 1, "online", name="orch-02", session="sess-2")
        self.assertEqual(self.hook(payload("PreToolUse", [item()])), "")
        self.assertEqual(self.names("open"), [])
        self.hook(payload("PreToolUse", [item()], session="sess-2"))  # control: the holder's own session files
        self.assertEqual(len(self.names("open")), 1)

    def test_subagent_payload_is_ignored(self):
        self.assertEqual(self.hook(payload("PreToolUse", [item()], agent_id="a1")), "")
        self.assertEqual(self.names("open"), [])

    def test_garbage_and_other_tools(self):
        for data in ("{not json", "[]", "", json.dumps(dict(payload("PreToolUse", [item()]), tool_name="Bash"))):
            self.assertEqual(self.hook(data), "")
        self.assertEqual(self.names("open"), [])

    def test_post_failure_names_answer_and_the_bound_ids(self):
        self.hook(payload("PreToolUse", [item()]))
        qid = self.names("open")[0][:-len(".json")]
        with open(os.path.join(self.records, "questions", "open", qid + ".json"), "w") as fh:
            fh.write("{broken")
        line = self.context(self.hook(payload("PostToolUse", [item()], {"Which way?": "A"})), "PostToolUse")
        self.assertIn("NOT recorded", line)
        self.assertIn("orch-questions answer %s" % qid, line)

    def test_pre_failure_says_not_on_disk(self):
        line = self.context(self.hook(payload("PreToolUse", [item()], call="../bad")), "PreToolUse")
        self.assertIn("NOT on disk", line)
        self.assertIn("orch-questions add", line)
        self.assertEqual(self.names("open"), [])

    def test_missing_lib_exits_zero_silently(self):
        hooks = os.path.join(self.tmp, "copy", "hooks")
        os.makedirs(hooks)
        shutil.copy(HOOK, hooks)
        env = dict(self.env)
        proc = subprocess.run([sys.executable, os.path.join(hooks, "question_form.py")],
                              input=json.dumps(payload("PreToolUse", [item()])), capture_output=True, text=True,
                              timeout=60, env=env)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))


class SeatWaitingTests(HookCase):
    """A registered seat's form moves its waiting entry; the seat files nothing (it is not the address's session)."""

    def test_a_seat_form_waits_while_open_and_clears_on_return(self):
        seatwait.register(self.records, "seat-a", "seat-sess", "ask")
        seatwait.register(self.records, "seat-b", "other-sess", "ask")
        out = self.hook(payload("PreToolUse", [item()], session="seat-sess"))
        self.assertEqual(out, "")
        self.assertEqual(seatwait.count_waiting(self.records), 1)
        self.assertEqual(seatwait.read(self.records, "seat-a")[0], "waiting")
        self.assertEqual(self.names("open"), [])
        self.hook(payload("PostToolUse", [item()], answers={"Which way?": "A"}, session="seat-sess"))
        self.assertEqual(seatwait.count_waiting(self.records), 0)
        self.assertEqual(seatwait.read(self.records, "seat-b")[0], "idle")

    def test_a_broken_waiting_folder_still_files_the_holders_form(self):
        os.makedirs(os.path.join(self.records, "waiting"))
        os.chmod(os.path.join(self.records, "waiting"), 0)
        self.addCleanup(os.chmod, os.path.join(self.records, "waiting"), 0o700)
        self.context(self.hook(payload("PreToolUse", [item()])), "PreToolUse")
        self.assertEqual(len(self.names("open")), 1)


class HookSyncTests(HookCase):
    def sync(self, data):
        return self.run_script([CLI, "hook-sync"], data)

    def test_holder_gets_records_and_count(self):
        proc = self.sync(payload("PreToolUse", [item()]))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [self.records, "1"])  # it filed the question, then counted it
        self.assertTrue(os.path.isfile(os.path.join(self.records, "mark-hook-seen")))

    def test_same_call_with_the_core_hook_files_once(self):
        self.hook(payload("PreToolUse", [item()]))
        self.assertEqual(self.sync(payload("PreToolUse", [item()])).stdout.splitlines(), [self.records, "1"])
        self.assertEqual(len(self.names("open")), 1)

    def test_other_events_count_only(self):
        proc = self.sync({"session_id": SESSION, "hook_event_name": "Stop"})
        self.assertEqual(proc.stdout.splitlines(), [self.records, "0"])

    def test_retry_payload_does_not_stamp(self):
        self.sync({"session_id": SESSION, "hook_event_name": "Retry"})
        self.assertFalse(os.path.exists(os.path.join(self.records, "mark-hook-seen")))

    def test_not_here_is_exit_3(self):
        proc = self.sync({"session_id": "other", "hook_event_name": "Stop"})
        self.assertEqual((proc.returncode, proc.stdout), (3, ""))

    def test_bad_stdin_is_exit_2(self):
        proc = self.sync("{nope")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)


class AnswerMarkLineTests(HookCase):
    def test_answer_prints_the_mark_line(self):
        qid = os.path.basename(subprocess.run(
            [sys.executable, CLI, "add", "--dir", self.records, "--token", "tok", "--file", "-"],
            input=json.dumps(dict(item(), header="Pick")), capture_output=True, text=True, env=self.env,
            timeout=60).stdout.strip())[:-len(".json")]
        proc = subprocess.run([sys.executable, CLI, "answer", qid, "--dir", self.records, "--token", "tok", "--choice",
                               "A"], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("mark step by hand", proc.stderr)


if __name__ == "__main__":
    unittest.main()

"""Tests for orchlib.seathook: a backend preset's view of the seats waiting on the partner (`orch-inbox waiting
hook-sync` for a seat's own row, and the `ORCH_HOOK_SYNC_SEATS` line of `orch-questions hook-sync` for the
orchestrator's reconcile)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
INBOX = os.path.join(PLUGIN, "bin", "orch-inbox")
QUESTIONS = os.path.join(PLUGIN, "bin", "orch-questions")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import activation, seathook, seatreg, seatwait, sessionstate

S1 = "11111111-1111-1111-1111-111111111111"
S2 = "22222222-2222-2222-2222-222222222222"
ORCH = "33333333-3333-3333-3333-333333333333"
ROSTER = ("orchestrator name=o\n"
          "seat name=slice-a from=seat-a workspace=ws-a\n"
          "seat name=slice-b from=seat-b workspace=ws-b\n"
          "seat name=slice-c from=seat-c\n"
          "retired name=old workspace=ws-old\n")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.root = os.path.join(self.home, "orch-records")
        self.rec = os.path.join(self.root, "effort")
        os.makedirs(self.rec)
        with open(os.path.join(self.rec, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch-name\nstate: online\nsession: %s\n" % ORCH)
        with open(os.path.join(self.rec, "roster"), "w") as fh:
            fh.write(ROSTER)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        self.env = {"HOME": self.home, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}
        for sid in (S1, S2, ORCH):
            self.assertIsNone(activation.mark(self.data, sid))

    def register(self, seat="seat-a", session=S1, mode="ask"):
        # A registration takes only a session its row places, so each seat registers from its row's own workspace.
        ws = {"seat-a": "ws-a", "seat-b": "ws-b"}.get(seat)
        seatreg.register(self.rec, seat, session, mode, self.data,
                         dict(self.env, SUPERSET_WORKSPACE_ID=ws) if ws else self.env)

    def state(self, seat):
        got = seatwait.read(self.rec, seat)
        return got[0] if got else None

    def child_env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "ORCH_"))}
        env.update(self.env, CLAUDE_PLUGIN_DATA=self.data)
        env.update(extra)
        return env

    def sync(self, payload, *args, **extra):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([sys.executable] + list(args) + [INBOX, "waiting", "hook-sync"], input=text,
                              capture_output=True, text=True, timeout=60, env=self.child_env(**extra))


def event(name, session=S1, **extra):
    payload = {"session_id": session, "hook_event_name": name}
    payload.update(extra)
    return payload


class HookSyncTests(Case):
    def test_a_registered_seat_prints_its_state_and_its_rows_workspace(self):
        self.register()
        proc = self.sync(event("Stop"))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "idle ws-a\n", ""))

    def test_a_payload_naming_another_session_is_refused(self):
        """Run inside one session, a payload naming another is exit 3 and moves nothing: a forged payload must not
        mark another seat waiting or answered. Control: the payload under its own session's variable moves it."""
        self.register()
        ask = event("PreToolUse", tool_name="AskUserQuestion")
        proc = self.sync(ask, CLAUDE_CODE_SESSION_ID=S2)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (3, "", ""))
        self.assertEqual(self.state("seat-a"), "idle")
        self.assertEqual(self.sync(ask, CLAUDE_CODE_SESSION_ID=S1).stdout, "waiting ws-a\n")

    def test_the_event_is_applied_before_the_state_is_read(self):
        self.register()
        proc = self.sync(event("PreToolUse", tool_name="AskUserQuestion"))
        self.assertEqual(proc.stdout, "waiting ws-a\n")
        self.assertEqual(self.state("seat-a"), "waiting")
        self.assertEqual(self.sync(event("UserPromptSubmit", prompt="the answer")).stdout, "idle ws-a\n")
        self.assertEqual(self.state("seat-a"), "idle")

    def test_an_every_turn_seat_waits_at_a_turn_end_and_an_ask_seat_does_not(self):
        self.register("seat-a", S1, mode="every-turn")
        self.register("seat-b", S2, mode="ask")
        self.assertEqual(self.sync(event("Stop")).stdout, "waiting ws-a\n")
        self.assertEqual(self.sync(event("Stop", session=S2)).stdout, "idle ws-b\n")

    def test_a_notification_or_a_peer_message_is_not_an_answer(self):
        self.register(mode="every-turn")
        self.sync(event("Stop"))
        for prompt in ("<task-notification>done</task-notification>", "<cross-session-message from=x>hi"):
            self.assertEqual(self.sync(event("UserPromptSubmit", prompt=prompt)).stdout, "waiting ws-a\n", prompt)

    def test_a_pending_cron_prompt_is_read_from_the_data_dir_it_is_handed(self):
        self.register(mode="every-turn")
        sessionstate.record(self.data, {"session_id": S1, "hook_event_name": "Stop",
                                        "session_crons": [{"prompt": "Reply TICK."}]}, {}, 1000.0, lambda env: None)
        self.sync(event("Stop"))
        self.assertEqual(self.sync(event("UserPromptSubmit", prompt="Reply TICK.")).stdout, "waiting ws-a\n")
        empty = os.path.join(self.tmp, "empty")  # control: without the session state the same prompt answers
        os.makedirs(empty)
        self.assertEqual(self.sync(event("UserPromptSubmit", prompt="Reply TICK."), CLAUDE_PLUGIN_DATA=empty).stdout,
                         "idle ws-a\n")

    def test_a_row_without_a_workspace_prints_a_dash(self):
        self.register("seat-c")
        self.assertEqual(self.sync(event("Stop")).stdout, "idle -\n")

    def test_not_a_registered_seat_is_exit_3_and_silent(self):
        self.register()
        for payload in (event("Stop", session=S2), event("Stop", session=ORCH), {"hook_event_name": "Stop"}):
            proc = self.sync(payload)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (3, "", ""), payload)

    def test_no_records_root_is_exit_3(self):
        self.register()
        shutil.rmtree(self.root)
        self.assertEqual(self.sync(event("Stop")).returncode, 3)

    def test_a_payload_that_is_not_an_object_is_exit_2_with_one_line(self):
        for text in ("", "nope", "[]"):
            proc = self.sync(text)
            self.assertEqual(proc.returncode, 2, text)
            self.assertEqual(len(proc.stderr.splitlines()), 1)

    def test_an_argument_is_bad_input(self):
        proc = subprocess.run([sys.executable, INBOX, "waiting", "hook-sync", "--dir", self.rec], input="{}",
                              capture_output=True, text=True, timeout=60, env=self.child_env())
        self.assertEqual((proc.returncode, len(proc.stderr.splitlines())), (2, 1))

    def test_an_unreadable_roster_is_exit_1_with_one_line(self):
        self.register()
        with open(os.path.join(self.rec, "roster"), "wb") as fh:
            fh.write(b"seat name=slice-a from=seat-a \xff\n")
        proc = self.sync(event("Stop"))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(len(proc.stderr.splitlines()), 1)
        self.assertIn("waiting hook-sync failed", proc.stderr)

    def test_imports_stay_light_until_the_session_is_a_seat(self):
        self.register()
        heavy = (" orchlib.roster\n", " orchlib.address\n", " orchlib.inbox\n", " orchlib.sessionstate\n",
                 " orchlib.seatreg\n", " orchlib.notify\n")
        proc = self.sync(event("Stop", session=S2), "-X", "importtime")
        self.assertEqual(proc.returncode, 3)
        self.assertIn(" orchlib.seathook\n", proc.stderr)  # control: the probe sees imports
        for name in heavy:
            self.assertNotIn(name, proc.stderr, name)
        seat = self.sync(event("UserPromptSubmit", prompt="x"), "-X", "importtime")
        self.assertEqual(seat.returncode, 0)
        self.assertIn(" orchlib.roster\n", seat.stderr)  # control: a registered seat's call does load them
        self.assertIn(" orchlib.sessionstate\n", seat.stderr)


class SeatsWaitingTests(Case):
    def test_every_row_that_names_a_workspace(self):
        self.register("seat-a", S1)
        self.register("seat-b", S2)
        seatwait.move(self.rec, "seat-b", "waiting")
        self.assertEqual(seathook.seats_waiting(self.rec), {"ws-a": False, "ws-b": True, "ws-old": False})

    def test_an_unregistered_seat_is_not_waiting(self):
        self.assertEqual(seathook.seats_waiting(self.rec), {"ws-a": False, "ws-b": False, "ws-old": False})

    def test_a_live_row_beats_a_retired_row_on_the_same_workspace(self):
        with open(os.path.join(self.rec, "roster"), "w") as fh:
            fh.write("retired name=before workspace=ws-a\nseat name=slice-a from=seat-a workspace=ws-a\n")
        self.register()
        seatwait.move(self.rec, "seat-a", "waiting")
        self.assertEqual(seathook.seats_waiting(self.rec), {"ws-a": True})

    def test_no_roster_is_empty(self):
        os.unlink(os.path.join(self.rec, "roster"))
        self.assertEqual(seathook.seats_waiting(self.rec), {})


class QuestionsHookSyncSeatsLineTests(Case):
    def setUp(self):
        Case.setUp(self)
        os.unlink(os.path.join(self.rec, "ORCHESTRATOR"))  # the holder check needs a real address, token and all
        proc = subprocess.run([sys.executable, INBOX, "address", "set", "--dir", self.rec, "--token", "tok", "--epoch",
                               "0", "--state", "online", "--name", "orch-name", "--session", ORCH],
                              capture_output=True, text=True, timeout=60, env=self.child_env())
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def run_sync(self, **extra):
        cfg = self.env["CLAUDE_CONFIG_DIR"]
        os.makedirs(cfg, exist_ok=True)
        return subprocess.run([sys.executable, QUESTIONS, "hook-sync"], input=json.dumps(event("Stop", session=ORCH)),
                              capture_output=True, text=True, timeout=60, env=self.child_env(**extra))

    def test_the_seats_line_comes_only_when_asked(self):
        self.register()
        seatwait.move(self.rec, "seat-a", "waiting")
        plain = self.run_sync()
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(len(plain.stdout.splitlines()), 2)  # an older preset reads two lines, as before
        asked = self.run_sync(ORCH_HOOK_SYNC_SEATS="1")
        lines = asked.stdout.splitlines()
        self.assertEqual(lines[:2], plain.stdout.splitlines())
        self.assertEqual(json.loads(lines[-1]), {"ws-a": True, "ws-b": False, "ws-old": False})

    def test_an_unreadable_roster_drops_only_the_seats_line(self):
        with open(os.path.join(self.rec, "roster"), "wb") as fh:
            fh.write(b"seat name=x \xff\n")
        proc = self.run_sync(ORCH_HOOK_SYNC_SEATS="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stdout.splitlines()), 2)


if __name__ == "__main__":
    unittest.main()

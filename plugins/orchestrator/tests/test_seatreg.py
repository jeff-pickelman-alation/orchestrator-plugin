"""Tests for orchlib.seatreg: a seat's registration against the roster and address, and the hooks' sync."""
import os
import shutil
import subprocess
import sys
import contextlib
import json
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
INBOX = os.path.join(PLUGIN, "bin", "orch-inbox")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import activation, procs, seatreg, seatwait, sessionstate

S1 = "11111111-1111-1111-1111-111111111111"
S2 = "22222222-2222-2222-2222-222222222222"
ORCH = "33333333-3333-3333-3333-333333333333"
ROSTER = "orchestrator name=o\nseat name=slice-a from=seat-a\nseat name=slice-b from=seat-b\nretired name=old\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.root = os.path.join(self.home, "orch-records")
        self.rec = self.records("effort")
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        self.env = {"HOME": self.home, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}
        for sid in (S1, S2, ORCH):
            self.assertIsNone(activation.mark(self.data, sid))

    def records(self, name, roster=ROSTER, session=ORCH):
        rec = os.path.join(self.root, name)
        os.makedirs(rec)
        with open(os.path.join(rec, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch-name\nstate: online\nsession: %s\n" % session)
        with open(os.path.join(rec, "roster"), "w") as fh:
            fh.write(roster)
        return rec

    def register(self, seat="seat-a", session=S1, mode="ask", rec=None):
        return seatreg.register(rec or self.rec, seat, session, mode, self.data, self.env)

    def state(self, seat, rec=None):
        got = seatwait.read(rec or self.rec, seat)
        return got[0] if got else None


class RegisterTests(Case):
    def test_a_live_seat_row_registers_idle(self):
        self.register()
        self.assertEqual(self.state("seat-a"), "idle")
        self.assertEqual(seatwait.read(self.rec, "seat-a")[1]["session"], S1)

    def test_registers_by_from_not_by_name(self):
        with self.assertRaises(seatreg.Refused):
            self.register(seat="slice-a")
        self.assertIsNone(self.state("slice-a"))

    def test_refusals(self):
        cases = (
            ("seat-x", S1, "no live seat row"),        # not in the roster
            ("old", S1, "no live seat row"),           # a retired row is not live
            ("seat-a", ORCH, "the orchestrator's"),    # the address's own session
            ("seat-a", "44444444-4444-4444-4444-444444444444", "not marked"),
        )
        for seat, session, words in cases:
            with self.assertRaises(seatreg.Refused) as cm:
                self.register(seat=seat, session=session)
            self.assertIn(words, str(cm.exception))
        self.assertEqual(seatwait.entries(self.rec), [])

    def test_a_folder_outside_the_records_root_is_refused(self):
        outside = os.path.join(self.tmp, "elsewhere")
        shutil.copytree(self.rec, outside)
        with self.assertRaises(seatreg.Refused) as cm:
            self.register(rec=outside)
        self.assertIn("records root", str(cm.exception))
        self.assertEqual(seatwait.entries(outside), [])

    def test_no_roster_is_refused(self):
        os.unlink(os.path.join(self.rec, "roster"))
        with self.assertRaises(seatreg.Refused):
            self.register()

    def test_a_session_holds_one_seat(self):
        self.register("seat-a")
        self.register("seat-b")
        self.assertIsNone(self.state("seat-a"))
        self.assertEqual(self.state("seat-b"), "idle")

    def test_a_bad_mode_is_bad_input(self):
        with self.assertRaises(ValueError):
            self.register(mode="often")

    def test_a_session_holds_one_seat_across_records_folders(self):
        other = self.records("other")
        self.register("seat-a")
        self.register("seat-b", rec=other)
        self.assertIsNone(self.state("seat-a"))  # re-pointed: the first folder no longer counts it
        self.assertEqual(self.state("seat-b", rec=other), "idle")


ALIVE = procs.Snapshot([{"pid": 4242, "start": "Mon Jan  1 00:00:00 2024", "cwd": None, "argv": "claude"},
                        {"pid": 5151, "start": "Tue Jan  2 00:00:00 2024", "cwd": None, "argv": "claude"}], True, True)


class BindingTests(Case):
    """A session registers only as a seat whose row it is in (the row's terminal, workspace, worktree or branch), or
    a row that names none of them; and it never displaces a live holder unless it is in the row's terminal, workspace
    or worktree (a re-seat's successor)."""

    def setUp(self):
        Case.setUp(self)
        self.snaps = 0

    def roster(self, text):
        with open(os.path.join(self.rec, "roster"), "w") as fh:
            fh.write("orchestrator name=o\n" + text)

    def seed(self, session, pid=4242, start="Mon Jan  1 00:00:00 2024", event="start"):
        sessionstate.safe_dir(sessionstate.sessions_dir(self.data))
        state = {"v": 1, "session": session, "event": event, "turn": "open"}
        if pid is not None:
            state.update(pid=pid, pid_start=start)
        with open(os.path.join(self.data, "sessions", session + ".json"), "w") as fh:
            json.dump(state, fh)

    def snapshot(self, snap=ALIVE):
        def take():
            self.snaps += 1
            return snap
        return take

    def reg(self, session, env=None, cwd=None, snap=ALIVE, seat="seat-a"):
        return seatreg.register(self.rec, seat, session, "ask", self.data, dict(self.env, **(env or {})), cwd=cwd,
                                snapshot=self.snapshot(snap))

    def holder(self, seat="seat-a"):
        got = seatwait.read(self.rec, seat)
        return got[1]["session"] if got else None

    def test_a_row_naming_a_terminal_refuses_a_session_elsewhere(self):
        self.roster("seat name=slice-a from=seat-a terminal=T1 workspace=W1\n")
        for env in ({}, {"SUPERSET_TERMINAL_ID": "T9"}, {"SUPERSET_WORKSPACE_ID": "W9"}):
            with self.assertRaises(seatreg.Refused) as cm:
                self.reg(S2, env)
            self.assertIn("none of them", str(cm.exception))
        self.assertIsNone(self.holder())
        self.reg(S2, {"SUPERSET_TERMINAL_ID": "T1"})  # control: the row's own terminal
        self.assertEqual(self.holder(), S2)

    def test_a_row_naming_a_worktree_or_branch_binds_a_session_there(self):
        tree = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(tree, ".git"))
        with open(os.path.join(tree, ".git", "HEAD"), "w") as fh:
            fh.write("ref: refs/heads/feat/x\n")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        for row in ("worktree=%s" % tree, "branch=feat/x"):
            self.roster("seat name=slice-a from=seat-a %s\n" % row)
            with self.assertRaises(seatreg.Refused):
                self.reg(S2, cwd=elsewhere)
            self.reg(S2, cwd=tree)
            self.assertEqual(self.holder(), S2, row)

    def test_the_first_registration_of_a_row_naming_nothing_works(self):
        self.roster("seat name=slice-a from=seat-a\n")
        self.reg(S1)
        self.assertEqual(self.holder(), S1)
        self.assertEqual(self.snaps, 0)  # no holder: nothing to probe

    def test_a_live_holder_is_not_displaced_by_a_session_the_row_does_not_place(self):
        """Own-id takeover: a second session names the seat while its holder runs."""
        self.roster("seat name=slice-a from=seat-a\n")
        self.seed(S1)
        self.reg(S1)
        self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
        with self.assertRaises(seatreg.Refused) as cm:
            self.reg(S2)
        self.assertIn("still running", str(cm.exception))
        self.assertEqual(self.holder(), S1)

    def test_a_branch_match_never_displaces_a_live_holder(self):
        tree = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(tree, ".git"))
        with open(os.path.join(tree, ".git", "HEAD"), "w") as fh:
            fh.write("ref: refs/heads/feat/x\n")
        self.roster("seat name=slice-a from=seat-a branch=feat/x\n")
        self.seed(S1)
        self.reg(S1, cwd=tree)
        self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
        with self.assertRaises(seatreg.Refused):
            self.reg(S2, cwd=tree)
        self.assertEqual(self.holder(), S1)

    def test_a_worktree_match_never_displaces_a_live_holder(self):
        # the worktree match comes from the caller's directory, which a `cd` sets
        tree = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(tree, ".git"))
        self.roster("seat name=slice-a from=seat-a worktree=%s\n" % tree)
        self.seed(S1)
        self.reg(S1, cwd=tree)
        self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
        with self.assertRaises(seatreg.Refused) as cm:
            self.reg(S2, cwd=tree)
        self.assertIn("still running", str(cm.exception))
        self.assertEqual(self.holder(), S1)

    def test_a_row_naming_a_worktree_no_session_can_match_does_not_lock_every_session_out(self):
        plain = os.path.join(self.tmp, "plain")  # no `.git`: `binds` never places a session there
        os.makedirs(plain)
        self.roster("seat name=slice-a from=seat-a worktree=%s\n" % plain)
        self.reg(S2, cwd=plain)
        self.assertEqual(self.holder(), S2)

    def test_a_reseat_successor_in_the_rows_workspace_or_terminal_displaces_the_live_holder(self):
        for key, env in (("workspace=W1", {"SUPERSET_WORKSPACE_ID": "W1"}),
                         ("successor=T2", {"SUPERSET_TERMINAL_ID": "T2"})):
            self.roster("seat name=slice-a from=seat-a terminal=T1 %s\n" % key)
            seatwait.remove(self.rec, "seat-a")
            self.seed(S1)
            self.reg(S1, {"SUPERSET_TERMINAL_ID": "T1"})
            self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
            self.reg(S2, env)
            self.assertEqual(self.holder(), S2, key)

    def test_a_holder_that_ended_or_whose_process_is_gone_is_replaced(self):
        self.roster("seat name=slice-a from=seat-a\n")
        gone = procs.Snapshot([{"pid": 5151, "start": "Tue Jan  2 00:00:00 2024", "cwd": None, "argv": "claude"}],
                              True, True)
        for kwargs, snap in (({"event": "end"}, ALIVE), ({}, gone)):
            seatwait.remove(self.rec, "seat-a")
            self.seed(S1, **kwargs)
            self.reg(S1, snap=snap)
            self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
            self.reg(S2, snap=snap)
            self.assertEqual(self.holder(), S2, kwargs)

    def test_a_clear_successor_in_the_holders_own_process_replaces_it(self):
        """After a `/clear` the old and the new session are one `claude` process: the holder's recorded process is
        the caller's own, so it is superseded, not live."""
        self.roster("seat name=slice-a from=seat-a\n")
        self.seed(S1)
        self.reg(S1)
        self.seed(S2)  # the same pid and start
        self.reg(S2)
        self.assertEqual(self.holder(), S2)

    def test_a_holder_with_no_recorded_process_or_no_usable_ps_is_not_live(self):
        self.roster("seat name=slice-a from=seat-a\n")
        blind = procs.Snapshot([], False, False)
        for seed_pid, snap in ((None, ALIVE), (4242, blind)):
            seatwait.remove(self.rec, "seat-a")
            self.seed(S1, pid=seed_pid)
            self.reg(S1, snap=snap)
            self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
            self.reg(S2, snap=snap)
            self.assertEqual(self.holder(), S2, seed_pid)

    def test_the_process_probe_runs_outside_the_records_lock(self):
        self.roster("seat name=slice-a from=seat-a\n")
        self.seed(S1)
        self.reg(S1)
        self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
        held = []
        real = seatreg.address.locked

        @contextlib.contextmanager
        def locked(records, *a, **k):
            with real(records, *a, **k):
                held.append(True)
                try:
                    yield
                finally:
                    held.pop()

        def probe():
            self.assertEqual(held, [], "the probe ran under the records lock")
            return ALIVE
        with mock.patch.object(seatreg.address, "locked", locked):
            with self.assertRaises(seatreg.Refused):
                seatreg.register(self.rec, "seat-a", S2, "ask", self.data, self.env, snapshot=probe)

    def test_a_holder_that_changes_while_the_probe_runs_refuses(self):
        # The probe reads the first holder as gone, so only the re-read under the lock sees the session that
        # registered meanwhile: without it this session would take that one's seat.
        self.roster("seat name=slice-a from=seat-a\n")
        self.seed(S1)
        self.reg(S1)
        gone = procs.Snapshot([{"pid": 5151, "start": "Tue Jan  2 00:00:00 2024", "cwd": None, "argv": "claude"}],
                              True, True)

        def probe():
            seatwait.register(self.rec, "seat-a", ORCH, "ask")  # registered meanwhile
            return gone
        self.seed(S2, pid=5151, start="Tue Jan  2 00:00:00 2024")
        with self.assertRaises(seatreg.Refused) as cm:
            seatreg.register(self.rec, "seat-a", S2, "ask", self.data, self.env, snapshot=probe)
        self.assertIn("while this one checked", str(cm.exception))
        self.assertEqual(self.holder(), ORCH)


class PruneTests(Case):
    def test_reads_the_roster_under_the_lock(self):
        # a check-in's own roster read is older than its prune: a row added and registered in between must survive
        seatwait.register(self.rec, "seat-c", S2, "ask")
        seatwait.register(self.rec, "gone", S1, "ask")
        real = seatreg.address.locked

        @contextlib.contextmanager
        def row_added_first(records, shared=False):
            with open(os.path.join(records, "roster"), "a") as fh:
                fh.write("seat name=slice-c from=seat-c\n")
            with real(records, shared) as held:
                yield held

        with mock.patch.object(seatreg.address, "locked", row_added_first):
            done = seatreg.prune(self.rec, set())
        self.assertEqual(done, [("gone", "removed")])
        self.assertEqual(self.state("seat-c"), "idle")

    def test_an_unreadable_roster_removes_nothing(self):
        seatwait.register(self.rec, "gone", S1, "ask")
        seatwait.move(self.rec, "gone", "waiting")
        os.unlink(os.path.join(self.rec, "roster"))
        self.assertEqual(seatreg.prune(self.rec, {S1}), [("gone", "idle")])
        self.assertEqual(self.state("gone"), "idle")


class SyncTests(Case):
    def sync(self, event, session=S1, **extra):
        payload = {"session_id": session, "hook_event_name": event}
        payload.update(extra)
        return seatreg.sync(self.env, payload, self.data)

    def test_a_form_opening_and_closing_moves_the_entry(self):
        self.register()
        self.sync("PreToolUse", tool_name="AskUserQuestion")
        self.assertEqual(self.state("seat-a"), "waiting")
        self.sync("PostToolUse", tool_name="AskUserQuestion")
        self.assertEqual(self.state("seat-a"), "idle")

    def test_only_this_sessions_entry_moves(self):
        self.register("seat-a", S1)
        self.register("seat-b", S2, mode="every-turn")
        self.sync("Stop", session=S2)
        self.sync("Stop", session=S1)
        self.assertEqual((self.state("seat-a"), self.state("seat-b")), ("idle", "waiting"))

    def test_a_prompt_equal_to_a_pending_cron_prompt_does_not_clear(self):
        self.register(mode="every-turn")
        sessionstate.record(self.data, {"session_id": S1, "hook_event_name": "Stop",
                                        "session_crons": [{"prompt": "Reply TICK."}]}, {}, 1000.0, lambda env: None)
        self.sync("Stop")
        self.sync("UserPromptSubmit", prompt="Reply TICK.")
        self.assertEqual(self.state("seat-a"), "waiting")
        self.sync("UserPromptSubmit", prompt="the answer")
        self.assertEqual(self.state("seat-a"), "idle")

    def test_no_records_root_is_a_no_op(self):
        self.register()
        shutil.rmtree(self.root)
        self.assertEqual(self.sync("PreToolUse", tool_name="AskUserQuestion"), [])

    def test_a_bad_payload_is_a_no_op(self):
        self.register()
        for payload in (None, [], {"session_id": S1}, {"hook_event_name": "Stop"}):
            self.assertEqual(seatreg.sync(self.env, payload, self.data), [])


class ExplicitTests(Case):
    def test_on_and_off_move_this_sessions_own_entry(self):
        self.register()
        seatreg.set_state(self.rec, "seat-a", S1, "waiting")
        self.assertEqual(self.state("seat-a"), "waiting")
        seatreg.set_state(self.rec, "seat-a", S1, "idle")
        self.assertEqual(self.state("seat-a"), "idle")

    def test_another_session_or_no_entry_is_refused_with_the_register_hint(self):
        self.register()
        for seat, session in (("seat-a", S2), ("seat-b", S1)):
            with self.assertRaises(seatreg.Refused) as cm:
                seatreg.set_state(self.rec, seat, session, "waiting")
            self.assertIn("orch-mark --dir", str(cm.exception))
        self.assertEqual(self.state("seat-a"), "idle")

    def test_rows(self):
        self.register()
        self.register("seat-b", S2)
        seatreg.set_state(self.rec, "seat-b", S2, "waiting", now=1000)
        rows = seatreg.list_rows(self.rec, now=1000 + 600)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].startswith("seat-a idle since="), rows)
        self.assertEqual(rows[1], "seat-b waiting since=1970-01-01T00:16:40Z age=10m mode=ask session=%s" % S2)
        self.assertEqual(seatreg.list_rows(self.records("empty")), ["none"])

    def test_a_character_with_no_glyph_is_not_shown_in_a_row(self):
        entry = ("seat-a", "waiting", {"mode": "a\u00ads\U000e0041k", "session": "s\ufe0f1"}, 1000)
        with mock.patch.object(seatreg.seatwait, "entries", return_value=[entry]):
            self.assertTrue(seatreg.list_rows(self.rec, now=1000)[0].endswith("mode=ask session=s1"))


class WaitingCliTests(Case):
    def cli(self, *args, session=S1, expect=0):
        env = dict(self.env, PATH=os.environ["PATH"])
        if session:
            env["CLAUDE_CODE_SESSION_ID"] = session
        proc = subprocess.run([sys.executable, INBOX, "waiting"] + list(args), capture_output=True, text=True,
                              env=env, timeout=30)
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        if expect:
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        return proc

    def test_on_off_list(self):
        self.register()
        self.assertEqual(self.cli("on", "--dir", self.rec, "--from", "seat-a").stdout, "waiting: seat-a\n")
        self.assertIn("seat-a waiting since=", self.cli("list", "--dir", self.rec).stdout)
        self.assertEqual(self.cli("off", "--dir", self.rec, "--from", "seat-a").stdout, "idle: seat-a\n")

    def test_refusals_and_bad_input(self):
        self.register()
        proc = self.cli("on", "--dir", self.rec, "--from", "seat-a", session=S2, expect=3)
        self.assertIn("orch-mark --dir", proc.stderr)
        self.cli("on", "--dir", self.rec, "--from", "seat-a", session=None, expect=2)
        self.cli("on", "--dir", self.rec, expect=2)
        self.cli("on", "--dir", self.rec, "--from", "../x", expect=2)
        self.assertEqual(self.state("seat-a"), "idle")


if __name__ == "__main__":
    unittest.main()

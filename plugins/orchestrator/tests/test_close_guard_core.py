"""Tests for the core records the close guard reads: `closed_session` and `prev_session` on the address, the finders
`orch-inbox address find --session` and `orch-roster find --terminal`, the seat-trail and launch rows of the roster, and
`orch-roster me`'s refusal on a closed address.

The real bins run under `subprocess` against a temp records root; nothing here reads a real records folder. A test that
guards a rule has a planted violation beside it: the same fixture the guard must catch (see PlantedViolations).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
INBOX = os.path.join(CORE, "bin", "orch-inbox")
ROSTER = os.path.join(CORE, "bin", "orch-roster")
sys.path.insert(0, os.path.join(CORE, "lib"))

from orchlib import address, roster

EXIT_BAD = 2
EXIT_REFUSED = 3


class Root(unittest.TestCase):
    """A records root with helpers that drive the real bins."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "cfg"))
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)

    def folder(self, name):
        path = os.path.join(self.root, name)
        os.makedirs(path, exist_ok=True)
        return path

    def run_bin(self, bin_path, *args):
        return subprocess.run([sys.executable, bin_path] + list(args), capture_output=True, text=True, env=self.env)

    def inbox(self, *args):
        return self.run_bin(INBOX, *args)

    def roster(self, records, *args):
        return self.run_bin(ROSTER, "--dir", records, *args)

    def online(self, records, token, epoch, session=None, name="orch", reopen=False):
        args = ["address", "set", "--dir", records, "--token", token, "--epoch", str(epoch), "--state", "online",
                "--name", name]
        if session:
            args += ["--session", session]
        if reopen:
            args.append("--reopen")
        out = self.inbox(*args)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def close(self, records, token, epoch):
        out = self.inbox("address", "set", "--dir", records, "--token", token, "--epoch", str(epoch),
                         "--state", "closed")
        self.assertEqual(out.returncode, 0, out.stderr)

    def addr(self, records):
        return address.read(records)

    def raw(self, records):
        with open(os.path.join(records, "ORCHESTRATOR"), encoding="utf-8") as fh:
            return fh.read()

    def put_roster(self, records, text):
        with open(os.path.join(records, "roster"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def get_roster(self, records):
        with open(os.path.join(records, "roster"), encoding="utf-8") as fh:
            return fh.read()


class ClosedSession(Root):
    def test_the_closed_write_keeps_the_holders_session_and_drops_session(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.close(r, "t1", 1)
        a = self.addr(r)
        self.assertEqual(a["state"], "closed")
        self.assertIsNone(a["session"])
        self.assertEqual(a["closed_session"], "S1")
        self.assertIn("closed_session: S1", self.raw(r))

    def test_a_holder_with_no_session_leaves_no_closed_session(self):
        r = self.folder("e1")
        self.online(r, "t1", 0)
        self.close(r, "t1", 1)
        self.assertIsNone(self.addr(r)["closed_session"])

    def test_reopen_drops_closed_session_and_the_new_session_is_the_holder(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.close(r, "t1", 1)
        self.online(r, "t2", 1, session="S2", reopen=True)
        a = self.addr(r)
        self.assertIsNone(a["closed_session"])
        self.assertEqual(a["session"], "S2")
        self.assertNotIn("closed_session", self.raw(r))

    def test_address_get_prints_the_new_keys(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.close(r, "t1", 1)
        out = self.inbox("address", "get", "--dir", r)
        self.assertIn("closed_session: S1", out.stdout.splitlines())


class PrevSession(Root):
    def test_a_new_token_over_another_online_session_records_the_old_session(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        self.assertEqual(self.addr(r)["prev_session"], "S1")
        self.assertEqual(self.addr(r)["session"], "S2")

    def test_a_new_token_over_a_reseating_address_records_the_old_session(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        out = self.inbox("address", "set", "--dir", r, "--token", "t1", "--epoch", "1", "--state", "reseating",
                         "--bound-minutes", "10")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.online(r, "t2", 1, session="S2")
        self.assertEqual(self.addr(r)["prev_session"], "S1")

    def test_the_same_session_booting_again_with_a_new_token_leaves_it_unchanged(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        self.online(r, "t3", 2, session="S2")
        self.assertEqual(self.addr(r)["prev_session"], "S1")

    def test_a_reopen_leaves_it_unchanged(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        self.close(r, "t2", 2)
        self.online(r, "t3", 2, session="S3", reopen=True)
        a = self.addr(r)
        self.assertEqual(a["prev_session"], "S1")
        self.assertIsNone(a["closed_session"])

    def test_a_new_token_replaces_it(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        self.online(r, "t3", 2, session="S3")
        self.assertEqual(self.addr(r)["prev_session"], "S2")

    def test_a_first_boot_writes_no_prev_session(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.assertIsNone(self.addr(r)["prev_session"])
        self.assertNotIn("prev_session", self.raw(r))

    def test_the_holders_own_set_keeps_it(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        out = self.inbox("address", "set", "--dir", r, "--token", "t2", "--epoch", "2", "--state", "reseating",
                         "--bound-minutes", "10")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.addr(r)["prev_session"], "S1")

    def test_a_new_token_with_no_session_still_records_the_outgoing_one(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1)
        self.assertEqual(self.addr(r)["prev_session"], "S1")
        self.assertIsNone(self.addr(r)["session"])

    def test_the_key_survives_the_next_write(self):
        # a key listed in KNOWN_KEYS but missing from parse()'s dict is dropped by the next write (reverify 3, N7)
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        out = self.inbox("address", "rename", "--dir", r, "--token", "t2", "--name", "orch2")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.addr(r)["prev_session"], "S1")


class FindSession(Root):
    def find(self, session, *extra):
        return self.inbox("address", "find", "--session", session, "--root", self.root, *extra)

    def test_a_session_named_only_in_closed_session_is_found(self):
        # the planted violation: a `find` that reads `session` only fails this
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.close(r, "t1", 1)
        out = self.find("S1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), ["match %s state=closed key=closed_session" % r])

    def test_session_and_prev_session_are_found_with_their_key(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        self.online(r, "t2", 1, session="S2")
        out = self.find("S2")
        self.assertEqual(out.stdout.splitlines(), ["match %s state=online key=session" % r])
        out = self.find("S1")
        self.assertEqual(out.stdout.splitlines(), ["match %s state=online key=prev_session" % r])

    def test_no_match_prints_none_first_and_exits_1(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        out = self.find("nobody")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines()[0], "none")

    def test_an_unreadable_folder_is_skipped_and_the_scan_goes_on(self):
        os.makedirs(os.path.join(self.folder("a-dir"), "ORCHESTRATOR"))  # a directory named ORCHESTRATOR
        with open(os.path.join(self.folder("b-bad"), "ORCHESTRATOR"), "w") as fh:
            fh.write("name\nnot a key value line\n")
        with open(os.path.join(self.folder("c-bytes"), "ORCHESTRATOR"), "wb") as fh:
            fh.write(b"name\nsession: \xff\xfe\n")
        r = self.folder("d-good")
        self.online(r, "t1", 0, session="S1")
        self.close(r, "t1", 1)
        self.folder("e-none")  # no address file at all: not a skip
        out = self.find("S1")
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[0], "match %s state=closed key=closed_session" % r)
        skipped = [l for l in lines if l.startswith("skipped ")]
        self.assertEqual(len(skipped), 3, lines)
        self.assertTrue(skipped[0].startswith("skipped %s: " % os.path.join(self.root, "a-dir")))
        self.assertTrue(any("c-bytes" in l for l in skipped))
        self.assertFalse(any("e-none" in l for l in lines))

    def test_skipped_lines_print_beside_none(self):
        os.makedirs(os.path.join(self.folder("a-dir"), "ORCHESTRATOR"))
        out = self.find("S1")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines()[0], "none")
        self.assertTrue(out.stdout.splitlines()[1].startswith("skipped "))

    def test_no_root_is_exit_1_with_none(self):
        out = self.inbox("address", "find", "--session", "S1")  # HOME has no orch-records
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines()[0], "none")

    def test_the_policy_root_is_used_when_no_root_is_given(self):
        r = self.folder("e1")
        self.online(r, "t1", 0, session="S1")
        os.makedirs(os.path.join(self.tmp, "cfg"))
        with open(os.path.join(self.tmp, "cfg", "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        out = self.inbox("address", "find", "--session", "S1")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_a_blank_or_spaced_session_is_bad_input(self):
        for bad in ("", "a b"):
            out = self.inbox("address", "find", "--session", bad, "--root", self.root)
            self.assertEqual(out.returncode, EXIT_BAD, bad)
            self.assertEqual(len(out.stderr.strip().splitlines()), 1)

    def test_a_root_that_is_not_a_directory_is_bad_input(self):
        out = self.inbox("address", "find", "--session", "S1", "--root", os.path.join(self.tmp, "nope"))
        self.assertEqual(out.returncode, EXIT_BAD)
        self.assertNotIn("Traceback", out.stderr)

    def test_an_older_core_refuses_find_with_exit_2(self):
        # the hook treats exit 2 as "update the plugin"; this pins that the verb sits under `address`
        out = self.inbox("address", "find")
        self.assertEqual(out.returncode, EXIT_BAD)


class OlderCoreCarriesTheKeys(unittest.TestCase):
    def test_the_keys_are_listed_where_the_parse_and_the_render_read_them(self):
        for key in ("closed_session", "prev_session"):
            self.assertIn(key, address.KNOWN_KEYS)
        text = "orch\nstate: closed\nclosed_session: S1\nprev_session: S0\n"
        parsed = address.parse(text)
        self.assertEqual((parsed["closed_session"], parsed["prev_session"]), ("S1", "S0"))
        self.assertIn("closed_session: S1", address.render(parsed))
        self.assertIn("prev_session: S0", address.render(parsed))


class SeatTrail(Root):
    def test_set_terminal_over_an_old_value_writes_a_trail_row(self):
        r = self.folder("e1")
        self.put_roster(r, "orchestrator name=o terminal=T0 workspace=W0\n"
                           "seat name=a from=a terminal=Ta workspace=Wa\n")
        out = self.roster(r, "set", "a", "terminal=Tb")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.get_roster(r).splitlines(), [
            "orchestrator name=o terminal=T0 workspace=W0",
            "retired-terminal terminal=Ta seat=a",
            "seat name=a from=a terminal=Tb workspace=Wa",
        ])

    def test_the_trail_names_the_seat_as_it_is_after_a_rename_in_the_same_set(self):
        r = self.folder("e1")
        self.put_roster(r, "seat name=a from=a terminal=Ta\n")
        out = self.roster(r, "set", "a", "name=b", "terminal=Tb")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.get_roster(r).splitlines()[0], "retired-terminal terminal=Ta seat=b")

    def test_no_trail_when_the_terminal_is_new_or_unchanged(self):
        r = self.folder("e1")
        self.put_roster(r, "seat name=a from=a\nseat name=b from=b terminal=Tb\n")
        self.roster(r, "set", "a", "terminal=Ta")
        self.roster(r, "set", "b", "terminal=Tb")
        self.assertNotIn("retired-terminal", self.get_roster(r))

    def test_me_then_set_terminal_leaves_the_predecessor_candidate(self):
        # the old reader takes the LAST retired-terminal row: it must still be the orchestrator's own
        r = self.folder("e1")
        self.put_roster(r, "seat name=a from=a terminal=Ta\n")
        self.roster(r, "me", "--name", "o", "--terminal", "T1")
        self.roster(r, "me", "--name", "o", "--terminal", "T2")  # T1 retires
        self.roster(r, "set", "a", "terminal=Tb")
        self.assertEqual(self.get_roster(r).splitlines(), [
            "orchestrator name=o terminal=T2",
            "retired-terminal terminal=Ta seat=a",
            "retired-terminal terminal=T1 of=o",
            "seat name=a from=a terminal=Tb",
        ])
        self.assertEqual(self.old_reader_last(r), "T1")

    def test_later_orchestrator_rows_stay_the_last_of_their_kind(self):
        r = self.folder("e1")
        self.put_roster(r, "seat name=a from=a terminal=Ta\n")
        self.roster(r, "me", "--name", "o", "--terminal", "T1")
        self.roster(r, "set", "a", "terminal=Tb")
        self.roster(r, "set", "a", "terminal=Tc")
        self.roster(r, "me", "--name", "o", "--terminal", "T2")
        rows = self.get_roster(r).splitlines()
        self.assertEqual(self.old_reader_last(r), "T1")
        self.assertEqual(rows[1:3], ["retired-terminal terminal=Ta seat=a", "retired-terminal terminal=Tb seat=a"])

    def test_with_no_orchestrator_row_the_trail_goes_where_me_would_insert(self):
        r = self.folder("e1")
        self.put_roster(r, "# top\nseat name=a from=a terminal=Ta\n")
        self.roster(r, "set", "a", "terminal=Tb")
        self.assertEqual(self.get_roster(r).splitlines()[:2], ["# top", "retired-terminal terminal=Ta seat=a"])

    def test_with_no_orchestrator_terminal_row_the_old_reader_reads_the_trail(self):
        # P10, accepted: the last retired-terminal row is then a seat's
        r = self.folder("e1")
        self.put_roster(r, "orchestrator name=o terminal=T0\nseat name=a from=a terminal=Ta\n")
        self.roster(r, "set", "a", "terminal=Tb")
        self.assertEqual(self.old_reader_last(r), "Ta")

    def old_reader_last(self, records):
        """What `ownworkspace.roster_terminals` takes today: the terminal of the last `retired-terminal` row."""
        last = None
        for kind, row in roster.read(records).rows:
            if kind == "retired-terminal":
                last = row["terminal"]
        return last

    def test_an_older_parse_accepts_the_new_rows(self):
        # an older reader keeps unknown keys on a known kind; the same text parses and renders unchanged
        text = ("retired-terminal terminal=T1 seat=a\n"
                "retired-terminal terminal=T2 of=o workspace=W launched=2026-12-01T10:00:00Z\n")
        self.assertEqual(roster.render(roster.parse(text)), text)


class LaunchedVerb(Root):
    def setUp(self):
        super().setUp()
        self.r = self.folder("e1")
        self.put_roster(self.r, "orchestrator name=o terminal=T0 workspace=W0\nseat name=a from=a\n")

    def test_it_stamps_its_own_time_and_writes_after_the_orchestrator_row(self):
        out = self.roster(self.r, "launched", "TL", "of=o", "workspace=W1")
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = self.get_roster(self.r).splitlines()
        self.assertEqual(rows[0], "orchestrator name=o terminal=T0 workspace=W0")
        self.assertRegex(rows[1], r"^retired-terminal terminal=TL of=o workspace=W1 "
                                  r"launched=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        row = dict(t.split("=", 1) for t in rows[1].split()[1:])
        self.assertTrue(roster.valid_iso(row["launched"]))

    def test_workspace_is_optional(self):
        out = self.roster(self.r, "launched", "TL", "of=a")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("workspace=W1", self.get_roster(self.r))

    def test_a_launch_row_goes_before_the_orchestrators_own_rows(self):
        self.roster(self.r, "me", "--name", "o", "--terminal", "T9")  # T0 retires as an of= row
        self.roster(self.r, "launched", "TL", "of=o")
        rows = self.get_roster(self.r).splitlines()
        self.assertTrue(rows[1].startswith("retired-terminal terminal=TL "))
        self.assertEqual(rows[2], "retired-terminal terminal=T0 of=o")

    def test_fields_the_verb_owns_are_bad_input(self):
        for field in ("launched=2026-12-01T10:00:00Z", "seat=a", "closed=now", "colour=red"):
            before = self.get_roster(self.r)
            out = self.roster(self.r, "launched", "TL", "of=o", field)
            self.assertEqual(out.returncode, EXIT_BAD, field)
            self.assertEqual(len(out.stderr.strip().splitlines()), 1, out.stderr)
            self.assertEqual(self.get_roster(self.r), before)

    def test_a_terminal_find_could_not_look_up_is_bad_input(self):
        for bad in ("a b", "x=y"):
            before = self.get_roster(self.r)
            out = self.roster(self.r, "launched", bad, "of=o")
            self.assertEqual(out.returncode, EXIT_BAD, bad)
            self.assertEqual(self.get_roster(self.r), before)

    def test_of_is_required_and_a_blank_terminal_is_bad_input(self):
        self.assertEqual(self.roster(self.r, "launched", "TL").returncode, EXIT_BAD)
        self.assertEqual(self.roster(self.r, "launched", "", "of=o").returncode, EXIT_BAD)
        self.assertEqual(self.roster(self.r, "launched", "TL", "of=").returncode, EXIT_BAD)
        self.assertEqual(self.roster(self.r, "launched", "TL", "workspace=").returncode, EXIT_BAD)

    def test_a_second_launched_for_the_terminal_is_refused_and_never_restamped(self):
        self.assertEqual(self.roster(self.r, "launched", "TL", "of=o").returncode, 0)
        first = self.get_roster(self.r)
        out = self.roster(self.r, "launched", "TL", "of=a", "workspace=W2")
        self.assertEqual(out.returncode, EXIT_REFUSED)
        self.assertEqual(len(out.stderr.strip().splitlines()), 1)
        self.assertEqual(self.get_roster(self.r), first)

    def test_a_terminal_any_roster_row_names_is_refused(self):
        # the planted violation: a launch row for a live seat's terminal would mislabel it
        for text in ("seat name=a from=a terminal=TL\n", "seat name=a from=a successor=TL\n",
                     "orchestrator name=o terminal=TL\n", "retired name=old terminal=TL\n",
                     "seat name=a from=a setup_terminal=TL\n", "retired name=old setup_terminal=TL\n"):
            self.put_roster(self.r, text)
            out = self.roster(self.r, "launched", "TL", "of=o")
            self.assertEqual(out.returncode, EXIT_REFUSED, text)
            self.assertEqual(self.get_roster(self.r), text)

    def test_a_terminal_that_has_a_trail_row_is_refused_too(self):
        self.put_roster(self.r, "orchestrator name=o\nretired-terminal terminal=TL of=o\n")
        self.assertEqual(self.roster(self.r, "launched", "TL", "of=o").returncode, EXIT_REFUSED)

    def test_check_row_validates_launched_as_iso(self):
        for bad in ("yesterday", "2026-12-01", "2026-13-40T10:00:00Z"):
            with self.assertRaises(roster.RosterError, msg=bad):
                roster.parse("retired-terminal terminal=T of=o launched=%s\n" % bad)
        roster.parse("retired-terminal terminal=T of=o launched=2026-12-01T10:00:00Z\n")

    def test_a_hand_written_bad_launched_fails_the_next_read(self):
        self.put_roster(self.r, "retired-terminal terminal=T of=o launched=soon\n")
        self.assertEqual(self.roster(self.r, "check").returncode, EXIT_BAD)


class MeOnAClosedAddress(Root):
    def setUp(self):
        super().setUp()
        self.r = self.folder("e1")
        self.online(self.r, "t1", 0, session="S1")
        self.roster(self.r, "me", "--name", "o", "--terminal", "T1", "--workspace", "WA")

    def test_me_workspace_on_a_closed_address_leaves_the_row_as_it_was(self):
        self.close(self.r, "t1", 1)
        before = self.get_roster(self.r)
        out = self.roster(self.r, "me", "--name", "o", "--workspace", "WB")
        self.assertEqual(out.returncode, EXIT_REFUSED)
        self.assertEqual(len(out.stderr.strip().splitlines()), 1)
        self.assertEqual(self.get_roster(self.r), before)

    def test_adding_a_workspace_to_a_row_that_has_none_is_refused_too(self):
        self.put_roster(self.r, "orchestrator name=o terminal=T1\n")
        self.close(self.r, "t1", 1)
        out = self.roster(self.r, "me", "--name", "o", "--workspace", "WB")
        self.assertEqual(out.returncode, EXIT_REFUSED)
        self.assertNotIn("workspace", self.get_roster(self.r))

    def test_the_same_value_is_not_a_change(self):
        self.close(self.r, "t1", 1)
        self.assertEqual(self.roster(self.r, "me", "--name", "o", "--workspace", "WA").returncode, 0)

    def test_me_without_workspace_is_unaffected_on_a_closed_address(self):
        self.close(self.r, "t1", 1)
        self.assertEqual(self.roster(self.r, "me", "--name", "o2").returncode, 0)

    def test_an_online_address_takes_a_new_workspace(self):
        self.assertEqual(self.roster(self.r, "me", "--name", "o", "--workspace", "WB").returncode, 0)
        self.assertIn("workspace=WB", self.get_roster(self.r))

    def test_a_reopened_effort_takes_it_again(self):
        self.close(self.r, "t1", 1)
        self.online(self.r, "t2", 1, session="S2", reopen=True)
        self.assertEqual(self.roster(self.r, "me", "--name", "o", "--workspace", "WB").returncode, 0)

    def test_an_empty_workspace_is_bad_input_and_changes_nothing(self):
        before = self.get_roster(self.r)
        out = self.roster(self.r, "me", "--name", "o", "--workspace", "")
        self.assertEqual(out.returncode, EXIT_BAD)
        self.assertEqual(len(out.stderr.strip().splitlines()), 1)
        self.assertEqual(self.get_roster(self.r), before)

    def test_a_folder_with_no_address_takes_it(self):
        r = self.folder("e2")
        self.assertEqual(self.roster(r, "me", "--name", "o", "--workspace", "WB").returncode, 0)


class FindTerminal(Root):
    def find(self, terminal, *extra, root=True):
        args = ["find", "--terminal", terminal] + (["--root", self.root] if root else []) + list(extra)
        return self.run_bin(ROSTER, *args)

    def test_a_terminal_on_a_roster_row_of_any_kind_matches(self):
        r = self.folder("e1")
        self.put_roster(r, "orchestrator name=o terminal=T0\nseat name=a from=a terminal=T1 successor=T2\n"
                           "retired name=old terminal=T3\nretired-terminal terminal=T4 of=o\n")
        for terminal in ("T0", "T1", "T2", "T3", "T4"):
            out = self.find(terminal)
            self.assertEqual(out.returncode, 0, (terminal, out.stderr))
            self.assertEqual(out.stdout.splitlines(), ["match %s" % r], terminal)

    def test_the_planted_violation_a_setup_terminal_on_a_seat_or_retired_row_matches(self):
        # a finder that reads no `setup_terminal=` fails this: another folder's archive would then take a setup
        # terminal this folder still names for one nobody else names
        r = self.folder("e1")
        self.put_roster(r, "seat name=a from=a terminal=T1 setup_terminal=TS1\n"
                           "retired name=old terminal=T3 setup_terminal=TS3\n")
        for terminal in ("TS1", "TS3"):
            out = self.find(terminal)
            self.assertEqual(out.returncode, 0, (terminal, out.stderr))
            self.assertEqual(out.stdout.splitlines(), ["match %s" % r], terminal)

    def test_an_addresss_prev_terminal_matches(self):
        r = self.folder("e1")
        self.online(r, "t1", 0)
        self.inbox("address", "set", "--dir", r, "--token", "t1", "--epoch", "1", "--state", "reseating",
                   "--bound-minutes", "10", "--prev-terminal", "TP")
        out = self.find("TP")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), ["match %s" % r])

    def test_the_planted_violation_a_terminal_named_by_another_folder_must_match(self):
        # a finder that scans no other folder, or reads only `terminal=`, fails this
        self.folder("mine")
        other = self.folder("other")
        self.put_roster(other, "seat name=a from=a successor=TX\n")
        out = self.find("TX", "--except", os.path.join(self.root, "mine"))
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout.splitlines(), ["match %s" % other])

    def test_none_prints_a_none_line_and_exits_1(self):
        r = self.folder("e1")
        self.put_roster(r, "seat name=a from=a terminal=T1\n")
        out = self.find("T9")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines(), ["none"])

    def test_the_own_folder_is_left_out_by_realpath(self):
        mine = self.folder("mine")
        self.put_roster(mine, "seat name=a from=a terminal=T1\n")
        link = os.path.join(self.tmp, "link")
        os.symlink(mine, link)
        for spelling in (mine, link, os.path.join(mine, "..", "mine")):
            out = self.find("T1", "--except", spelling)
            self.assertEqual(out.returncode, 1, spelling)
            self.assertEqual(out.stdout.splitlines(), ["none"], spelling)

    def test_an_unreadable_roster_is_skipped_and_the_scan_goes_on(self):
        self.put_roster(self.folder("a-bad"), "seat name=a from=a terminal=T1\nnonsense row\n")
        os.makedirs(os.path.join(self.folder("b-dir"), "roster"))
        with open(os.path.join(self.folder("c-bytes"), "roster"), "wb") as fh:
            fh.write(b"seat name=a from=a terminal=\xff\n")
        good = self.folder("d-good")
        self.put_roster(good, "seat name=a from=a terminal=T1\n")
        out = self.find("T1")
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[0], "match %s" % good)
        skipped = [l for l in lines if l.startswith("skipped ")]
        self.assertEqual(len(skipped), 3, lines)

    def test_a_skipped_folder_prints_beside_none(self):
        self.put_roster(self.folder("a-bad"), "nonsense row\n")
        out = self.find("T1")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines()[0], "none")
        self.assertTrue(out.stdout.splitlines()[1].startswith("skipped "))

    def test_an_unparsable_address_is_a_skip_and_the_roster_beside_it_still_counts(self):
        r = self.folder("e1")
        with open(os.path.join(r, "ORCHESTRATOR"), "w") as fh:
            fh.write("name\nnot a key value line\n")
        self.put_roster(r, "seat name=a from=a terminal=T1\n")
        out = self.find("T1")
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout.splitlines()[0], "match %s" % r)
        self.assertTrue(any(l.startswith("skipped ") for l in out.stdout.splitlines()))

    def test_no_root_is_exit_1_with_none(self):
        out = self.find("T1", root=False)  # HOME has no orch-records
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines()[0], "none")

    def test_dir_is_not_needed_and_bad_input_is_one_line(self):
        out = self.run_bin(ROSTER, "find", "--root", self.root)
        self.assertEqual(out.returncode, EXIT_BAD)
        out = self.find("T 1")
        self.assertEqual(out.returncode, EXIT_BAD)
        self.assertEqual(len(out.stderr.strip().splitlines()), 1)
        out = self.run_bin(ROSTER, "find", "--terminal", "T1", "--root", os.path.join(self.tmp, "nope"))
        self.assertEqual(out.returncode, EXIT_BAD)
        self.assertNotIn("Traceback", out.stderr)

    def test_the_other_commands_still_need_dir(self):
        out = self.run_bin(ROSTER, "check")
        self.assertEqual(out.returncode, EXIT_BAD)
        self.assertEqual(len(out.stderr.strip().splitlines()), 1)


class FindWorkspace(Root):
    """`find --workspace`: the records folders whose roster names the workspace on any row. The archive guard's launch
    route asks it whether another effort names a workspace this folder launched into."""

    def find(self, workspace, *extra):
        return self.run_bin(ROSTER, "find", "--workspace", workspace, "--root", self.root, *extra)

    def test_a_workspace_on_a_roster_row_of_any_kind_matches(self):
        r = self.folder("e1")
        self.put_roster(r, "orchestrator name=o terminal=T0 workspace=W0\nseat name=a from=a terminal=T1 workspace=W1\n"
                           "retired name=old terminal=T3 workspace=W3\nretired-terminal terminal=T4 of=o workspace=W4\n")
        for workspace in ("W0", "W1", "W3", "W4"):
            out = self.find(workspace)
            self.assertEqual(out.returncode, 0, (workspace, out.stderr))
            self.assertEqual(out.stdout.splitlines(), ["match %s" % r], workspace)

    def test_the_planted_violation_a_workspace_named_by_another_folder_must_match(self):
        # a finder that reads only `terminal=`, or scans no other folder, fails this
        mine = self.folder("mine")
        self.put_roster(mine, "retired-terminal terminal=T1 of=o workspace=WX\n")
        other = self.folder("other")
        self.put_roster(other, "seat name=a from=a terminal=T2 workspace=WX\n")
        out = self.find("WX", "--except", mine)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), ["match %s" % other])

    def test_the_planted_violation_a_roster_with_a_comment_or_blank_line_still_matches(self):
        # a comment or blank line is a row of no kind: a reader that treats it as a row crashes, and a crash is no match
        r = self.folder("e1")
        self.put_roster(r, "# notes\n\nseat name=a from=a terminal=T1 workspace=W1\n")
        out = self.find("W1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), ["match %s" % r])
        self.assertEqual(out.stderr, "")

    def test_a_terminal_id_is_not_a_workspace_match(self):
        self.put_roster(self.folder("e1"), "seat name=a from=a terminal=W1\n")
        out = self.find("W1")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout.splitlines(), ["none"])

    def test_an_unreadable_roster_is_a_skip_printed_beside_none(self):
        self.put_roster(self.folder("a-bad"), "seat name=a from=a workspace=W1\nnonsense row\n")
        out = self.find("W1")
        self.assertEqual(out.returncode, 1)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[0], "none")
        self.assertTrue(lines[1].startswith("skipped "), lines)

    def test_both_flags_or_neither_or_a_spaced_id_is_bad_input(self):
        for args in (["find", "--root", self.root],
                     ["find", "--terminal", "T1", "--workspace", "W1", "--root", self.root],
                     ["find", "--workspace", "W 1", "--root", self.root],
                     ["find", "--workspace", "", "--root", self.root]):
            out = self.run_bin(ROSTER, *args)
            self.assertEqual(out.returncode, EXIT_BAD, args)
            self.assertEqual(len(out.stderr.strip().splitlines()), 1, (args, out.stderr))
            self.assertNotIn("Traceback", out.stderr)


class CaseVariantEntries(Root):
    """A case-insensitive volume (the macOS default) answers a lookup of `ORCHESTRATOR` or `roster` with any entry
    whose name differs only in case, such as a skill folder named `orchestrator/`. Such an entry is not the file, so
    the finders print no skip for it. The lookup is simulated here so the test can fail on a case-sensitive volume too:
    the probe answers `exists, not a regular file` for the target while the folder lists only the case-swapped entry."""

    def case_folding(self, folder, name):
        """Patch os.path.lexists/isfile so `folder/name` behaves as it does on a case-insensitive volume holding only
        `folder/<name with its case swapped>/`."""
        from unittest import mock
        target = os.path.join(folder, name)
        real_lexists, real_isfile = os.path.lexists, os.path.isfile
        lexists = mock.patch("os.path.lexists", side_effect=lambda p: True if p == target else real_lexists(p))
        isfile = mock.patch("os.path.isfile", side_effect=lambda p: False if p == target else real_isfile(p))
        os.makedirs(os.path.join(folder, name.swapcase()))
        return lexists, isfile

    def test_a_case_variant_folder_is_no_address_and_no_skip_for_either_finder(self):
        folder = self.folder("skills")
        lexists, isfile = self.case_folding(folder, address.FILE_NAME)
        with lexists, isfile:
            self.assertEqual(address.find_session(self.root, "S1"), ([], []))
            self.assertEqual(roster.find_terminal(self.root, "T1"), ([], []))

    def test_a_case_variant_folder_is_no_roster_and_no_skip(self):
        folder = self.folder("skills")
        lexists, isfile = self.case_folding(folder, roster.ROSTER_NAME)
        with lexists, isfile:
            self.assertEqual(roster.find_terminal(self.root, "T1"), ([], []))

    def test_the_planted_violation_an_exact_name_folder_is_still_a_skip(self):
        # a fix that drops every non-file entry would pass the tests above and fail this one
        os.makedirs(os.path.join(self.folder("a-dir"), address.FILE_NAME))
        matches, skipped = address.find_session(self.root, "S1")
        self.assertEqual([folder for folder, _ in skipped], [os.path.join(self.root, "a-dir")])
        matches, skipped = roster.find_terminal(self.root, "T1")
        self.assertEqual([folder for folder, _ in skipped], [os.path.join(self.root, "a-dir")])

    def test_a_folder_that_cannot_be_listed_is_still_a_skip(self):
        from unittest import mock
        folder = self.folder("locked")
        lexists, isfile = self.case_folding(folder, address.FILE_NAME)
        real_listdir = os.listdir

        def listdir(path):
            if path == folder:
                raise OSError("denied")
            return real_listdir(path)

        with lexists, isfile, mock.patch("os.listdir", side_effect=listdir):
            matches, skipped = address.find_session(self.root, "S1")
        self.assertEqual([f for f, _ in skipped], [folder])


if __name__ == "__main__":
    unittest.main()

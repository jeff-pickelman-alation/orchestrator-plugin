"""Tests for the roster file (orchlib.roster) and its CLI (orch-roster).

Every test works in a temp records dir; nothing here touches a real records folder.
"""
import fcntl
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-roster")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import roster, seatwait

BASE = (
    "# the roster\n"
    "orchestrator name=orch terminal=T1 workspace=W1 pane=P1\n"
    "seat name=a from=a-from session=a-sess workspace=Wa terminal=Ta worktree=/a/wt branch=b1 base=abc123 "
    "dispatch=/a/d.md dispatched=2026-12-01T10:00:00Z model=big slice=one\n"
    "seat name=b from=b-from\n"
    "retired name=old workspace=Wo terminal=To archived=2026-11-30T09:00:00Z\n"
    "retired-terminal terminal=Tx of=prev\n"
    "pr number=7 repo=o/r seat=a ready=no\n"
)


def line_of(text, needle):
    for n, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return n
    raise AssertionError(needle)


class Records(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def put(self, text):
        with open(os.path.join(self.dir, "roster"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def get(self):
        with open(os.path.join(self.dir, "roster"), encoding="utf-8") as fh:
            return fh.read()

    def run_cli(self, *args):
        return subprocess.run([sys.executable, CLI, "--dir", self.dir] + list(args), capture_output=True,
                              text=True)


class ParseTests(Records):
    def test_round_trip_keeps_unknown_keys(self):
        text = BASE + "seat name=c from=c-from colour=red\n"
        self.assertEqual(roster.render(roster.parse(text)), text)
        self.assertEqual(roster.parse(text).seat("c")["colour"], "red")

    def test_equals_sign_allowed_in_value(self):
        r = roster.parse("seat name=a from=x=y\n")
        self.assertEqual(r.seat("a")["from"], "x=y")

    def test_accessors(self):
        r = roster.parse(BASE)
        self.assertEqual(r.orchestrator["name"], "orch")
        self.assertEqual([s["name"] for s in r.seats], ["a", "b"])
        self.assertEqual([s["name"] for s in r.retired], ["old"])
        self.assertEqual(r.retired_terminals[0]["terminal"], "Tx")
        self.assertEqual(r.pr("o/r", 7)["seat"], "a")
        self.assertIsNone(r.pr("o/r", 8))
        self.assertIsNone(r.seat("zzz"))

    def test_parse_errors_name_the_line(self):
        cases = [
            ("seat name=a from=f\nseat name=a from=g\n", 2, "seat name 'a' is used twice"),
            ("seat name=a from=f\nseat name=b from=f\n", 2, "seat from 'f' is used twice"),
            ("# c\n\nseat name=a from=f slice=5%zz\n", 3, "not followed by two hex digits"),
            ("seat name=a from=f\nsea name=b\n", 2, "unknown row kind 'sea'"),
            ("seat name=a\n", 1, "seat row needs from"),
            ("orchestrator name=o\norchestrator name=p\n", 2, "a second orchestrator row"),
            ("seat name=a from=f\norchestrator name=o\n", 2, "orchestrator must be the first row"),
            ("seat name=a from=f dispatched=yesterday\n", 1, "dispatched must be"),
            ("seat name=a from=f\npr number=x repo=o/r\n", 2, "number must be an integer"),
            ("seat name=a from=f\npr number=08 repo=o/r\n", 2, "number must be an integer"),
            ("pr number=1 repo=o/r\nseat name=a from=f\npr number=1 repo=o/r\n", 3, "listed twice"),
            ("seat name=a from=f worktree=rel/wt\n", 1, "worktree must be an absolute path"),
            ("seat name=a from=f dispatched=2026-1-1T1:1:1Z\n", 1, "dispatched must be"),
        ]
        for text, line, why in cases:
            with self.subTest(text=text):
                with self.assertRaises(roster.RosterError) as cm:
                    roster.parse(text)
                self.assertEqual(cm.exception.line, line)
                self.assertIn("roster line %d" % line, str(cm.exception))
                self.assertIn(why, cm.exception.why)

    def test_non_utf8_file_is_a_roster_error_exit_2(self):
        with open(os.path.join(self.dir, "roster"), "wb") as fh:
            fh.write(b"seat name=a from=\xff\n")
        with self.assertRaises(roster.RosterError):
            roster.read(self.dir)
        for cmd in ("check", "show"):
            res = self.run_cli(cmd)
            self.assertEqual(res.returncode, 2)
            self.assertNotIn("Traceback", res.stderr)

    def test_unreadable_roster_path_exits_2_without_traceback(self):
        os.mkdir(os.path.join(self.dir, "roster"))
        res = self.run_cli("check")
        self.assertEqual(res.returncode, 2)
        self.assertNotIn("Traceback", res.stderr)

    def test_control_characters_are_encoded_on_write(self):
        r = roster.parse("seat name=a from=f slice=x%00y%7Fz\n")
        self.assertEqual(r.seat("a")["slice"], "x\x00y\x7fz")
        self.assertEqual(roster.render(r), "seat name=a from=f slice=x%00y%7Fz\n")

    def test_values_with_spaces_round_trip(self):
        text = "seat name=a from=f worktree=/a/my%20wt slice=100%25\n"
        r = roster.parse(text)
        self.assertEqual(r.seat("a")["worktree"], "/a/my wt")
        self.assertEqual(r.seat("a")["slice"], "100%")
        self.assertEqual(roster.render(r), text)

    def test_set_with_a_space_writes_percent_20(self):
        self.put("seat name=a from=f\n")
        res = self.run_cli("set", "a", "worktree=/a/my wt")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("worktree=/a/my%20wt", self.get())

    def test_pr_seat_may_name_a_retired_row(self):
        roster.parse("retired name=old\npr number=1 repo=o/r seat=old\n")
        with self.assertRaises(roster.RosterError) as cm:
            roster.parse("seat name=a from=f\npr number=1 repo=o/r seat=nobody\n")
        self.assertEqual(cm.exception.line, 2)

    def test_seat_row_keys_session_base(self):
        self.put("")
        res = self.run_cli("add", "n", "from=f", "session=s", "base=abc")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.get(), "seat name=n from=f session=s base=abc\n")
        self.assertEqual(roster.read(self.dir).seat("n")["session"], "s")

    def test_add_warns_on_a_peer_labelled_from(self):
        self.put("")
        res = self.run_cli("add", "n", "from=peer-x")
        self.assertEqual(res.returncode, 0, res.stderr)  # a warning, not a refusal
        self.assertIn("peer-", res.stderr)
        self.assertIn("warning", res.stderr)
        res = self.run_cli("add", "m", "from=f")
        self.assertEqual(res.stderr, "")  # control: an ordinary name warns nothing

    def test_add_warns_on_the_bare_peer_from(self):
        self.put("")
        res = self.run_cli("add", "n", "from=peer")  # its items would be named peer-<stamp>-..., a peer's label
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("warning", res.stderr)
        res = self.run_cli("add", "m", "from=peers")
        self.assertEqual(res.stderr, "")  # control: only `peer` and `peer-…` are the label

    def test_set_warns_on_a_peer_labelled_from_and_a_refused_edit_does_not(self):
        self.put("seat name=n from=f\nseat name=m from=g\n")
        res = self.run_cli("set", "n", "from=peer-x")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("warning", res.stderr)
        res = self.run_cli("set", "m", "from=peer-x")  # a clash: the edit is refused, so nothing to warn about
        self.assertEqual(res.returncode, 3)
        self.assertNotIn("warning", res.stderr)

    def test_missing_file_reads_none_and_check_exits_2(self):
        self.assertIsNone(roster.read(self.dir))
        res = self.run_cli("check")
        self.assertEqual(res.returncode, 2)


class WriteTests(Records):
    def test_write_is_atomic_under_lock(self):
        roster.write(self.dir, roster.parse(BASE))
        self.assertEqual(sorted(os.listdir(self.dir)), ["ORCHESTRATOR.lock", "roster"])
        self.assertEqual(self.get(), BASE)

    def test_write_holds_the_records_lock_at_replace_time(self):
        real = os.replace
        seen = []

        def probe(src, dst):
            fd = os.open(os.path.join(self.dir, "ORCHESTRATOR.lock"), os.O_RDWR)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    seen.append("free")
                except BlockingIOError:
                    seen.append("held")
            finally:
                os.close(fd)
            real(src, dst)

        with mock.patch("os.replace", probe):
            roster.write(self.dir, roster.parse(BASE))
        self.assertEqual(seen, ["held"])

    def test_failed_replace_leaves_no_temp_and_the_old_file(self):
        self.put("seat name=old from=f\n")
        with mock.patch("os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                roster.write(self.dir, roster.parse(BASE))
        self.assertEqual(self.get(), "seat name=old from=f\n")
        self.assertEqual([n for n in os.listdir(self.dir) if "tmp" in n], [])

    def test_dispatched_now_resolves_to_the_clock(self):
        r = roster.Roster()
        with mock.patch.object(roster, "now_iso", return_value="2026-12-03T01:02:03Z"):
            roster.add(r, "n", {"from": "f", "dispatched": "now"})
        self.assertEqual(r.seat("n")["dispatched"], "2026-12-03T01:02:03Z")


class BroadWorktreeTests(Records):
    """A row's `worktree=` is plain text any session can write; a hook later matches every session's cwd against it,
    so a worktree that covers every project is refused, as `orch-resume-pointer` refuses one."""

    def broad(self):
        home = os.path.expanduser("~")
        config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
        return ["/", os.path.dirname(home), home, config]

    def test_the_edit_refuses_a_worktree_that_covers_every_project_in_any_spelling(self):
        home = os.path.expanduser("~")
        spellings = self.broad() + [home + "/", os.path.join(home, "x", ".."), "/nonexistent/../", "//"]
        for path in spellings:
            r = roster.parse(BASE)
            for call in (lambda r=r, path=path: roster.add(r, "c", {"from": "c", "worktree": path}),
                         lambda r=r, path=path: roster.set_seat(r, "a", {"worktree": path})):
                with self.assertRaises(roster.RosterError, msg=path) as raised:
                    call()
                self.assertIn("worktree", str(raised.exception))
        # control: a project folder below home is taken
        roster.add(roster.parse(BASE), "c", {"from": "c", "worktree": os.path.join(home, "proj")})

    def test_add_and_set_refuse_it_and_leave_the_file_alone(self):
        self.put(BASE)
        for path in self.broad():
            for args in (("add", "c", "from=c-from", "worktree=" + path), ("set", "a", "worktree=" + path)):
                res = self.run_cli(*args)
                self.assertEqual(res.returncode, 2, args)
                self.assertIn("worktree", res.stderr)
        self.assertEqual(self.get(), BASE)

    def test_a_hand_written_row_still_reads_so_it_hides_no_other_seat(self):
        """The hooks skip such a row; refusing it at parse would make the whole effort's roster unreadable."""
        self.put("seat name=a from=a worktree=/\nseat name=b from=b worktree=/b/wt\n")
        res = self.run_cli("check")
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "roster ok: 2 seats, 0 retired, 0 prs"))


class MatchableWorktreeTests(unittest.TestCase):
    def test_only_a_checkout_root_may_claim_sessions(self):
        from orchlib import config
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "worktrees")
            os.makedirs(os.path.join(folder, "one", ".git"))
            self.assertFalse(config.matchable_worktree(folder))  # a folder of worktrees: no `.git` of its own
            self.assertTrue(config.matchable_worktree(os.path.join(folder, "one")))
            self.assertFalse(config.matchable_worktree(os.path.join(tmp, "absent")))  # not yet created
            self.assertFalse(config.matchable_worktree("/"))


class DirAfterVerbTests(Records):
    """A permission rule matches the command text by prefix, so the verb comes first and `--dir` after it; the older
    `--dir` before the verb still works."""

    def run_after(self, verb, *args):
        return subprocess.run([sys.executable, CLI, verb, "--dir", self.dir] + list(args), capture_output=True,
                              text=True)

    def test_every_verb_takes_dir_after_it(self):
        self.put(BASE)
        for verb, args in (("check", ()), ("show", ()), ("me", ("--name", "orch")), ("add", ("c", "from=c-from")),
                           ("set", ("c", "slice=s")), ("retire", ("c",)), ("purge", ("c",)),
                           ("launched", ("T77", "of=a")), ("pr add", ("9", "repo=o/r")),
                           ("pr set", ("9", "ready=yes")), ("pr remove", ("9",))):
            res = self.run_after(*verb.split(), *args)
            self.assertEqual(res.returncode, 0, (verb, res.stderr))

    def test_both_orders_give_the_same_result(self):
        self.put(BASE)
        before = self.run_cli("set", "b", "slice=x")
        mid = self.get()
        self.put(BASE)
        after = self.run_after("set", "b", "slice=x")
        self.assertEqual((before.returncode, after.returncode, self.get()), (0, 0, mid))

    def test_two_different_dirs_after_the_verb_are_refused(self):
        self.put(BASE)
        res = self.run_after("set", "b", "slice=x", "--dir", self.dir + "-other")
        self.assertEqual((res.returncode, "--dir given twice" in res.stderr), (2, True))
        self.assertEqual(self.get(), BASE)
        same = self.run_after("set", "b", "slice=x", "--dir", self.dir)  # the same value twice is no conflict
        self.assertEqual(same.returncode, 0, same.stderr)

    def test_a_dir_before_the_verb_survives_a_verb_without_one(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("show").stdout, BASE)  # `--dir` given only before the verb
        res = subprocess.run([sys.executable, CLI, "show"], capture_output=True, text=True)
        self.assertEqual((res.returncode, "--dir is required" in res.stderr), (2, True))

    def test_two_different_dirs_are_refused(self):
        self.put(BASE)
        res = subprocess.run([sys.executable, CLI, "--dir", self.dir, "set", "--dir", self.dir + "x", "b", "slice=x"],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 2)
        self.assertIn("twice", res.stderr)
        self.assertEqual(self.get(), BASE)

    def test_dir_cannot_be_abbreviated_after_a_verb(self):
        self.put(BASE)
        self.assertEqual(self.run_after("set", "b", "slice=x").returncode, 0)
        res = subprocess.run([sys.executable, CLI, "set", "--di", self.dir, "b", "slice=y"], capture_output=True,
                             text=True)
        self.assertEqual(res.returncode, 2)

    def test_dir_between_the_name_and_the_fields_is_refused_not_misread(self):
        self.put(BASE)
        res = subprocess.run([sys.executable, CLI, "set", "b", "--dir", self.dir, "slice=x"], capture_output=True,
                             text=True)
        self.assertEqual(res.returncode, 2)
        self.assertEqual(self.get(), BASE)

    def test_find_needs_no_dir_either_way(self):
        res = subprocess.run([sys.executable, CLI, "find", "--terminal", "T1", "--root", self.dir],
                             capture_output=True, text=True)
        self.assertEqual((res.returncode, res.stdout.strip()), (1, "none"))


class CliTests(Records):
    def test_check_and_show(self):
        self.put(BASE)
        res = self.run_cli("check")
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "roster ok: 2 seats, 1 retired, 1 prs"))
        self.assertEqual(self.run_cli("show").stdout, BASE)

    def test_check_reports_parse_error_exit_2(self):
        self.put("seat name=a\n")
        res = self.run_cli("check")
        self.assertEqual(res.returncode, 2)
        self.assertIn("roster line 1", res.stderr + res.stdout)

    def test_number_with_trailing_newline_is_not_valid(self):
        self.assertFalse(roster.valid_number("5\n"))
        self.assertTrue(roster.valid_number("5"))

    def test_repo_dot_components_refused(self):
        """A `repo` of `../..` would make the PR state path leave its folder (review of the branch)."""
        for repo in ("../..", "./x", "x/..", "./."):
            self.put("pr number=1 repo=%s\n" % repo)
            res = self.run_cli("check")
            self.assertEqual(res.returncode, 2, repo)
            self.assertIn("repo must be owner/name", res.stderr + res.stdout)

    def test_repo_naming_another_host_refused(self):
        """A pre-allowed `pr add` must not plant a repo that `gh --repo` reads as another host (`git@h:o/r`, a URL)
        or as an option: check-in passes the row's repo to gh. Control: a plain owner/repo with dots, dashes and
        underscores in the name, and an underscore in the owner (a GitHub Enterprise Managed User login), stays
        valid."""
        for repo in ("git@h:x/r", "https://evil.example/x/r", "h:x/r", "-x/r", "x/-r", "a@b/r", "x/r?y",
                     "x/r%2f"):
            self.put("pr number=1 repo=%s\n" % repo)
            res = self.run_cli("check")
            self.assertEqual(res.returncode, 2, repo)
            self.assertIn("repo must be owner/name", res.stderr + res.stdout)
        for repo in ("my-org/my_repo.v2-x", "mona_corp/tool"):
            self.put("pr number=1 repo=%s\n" % repo)
            self.assertEqual(self.run_cli("check").returncode, 0, repo)

    def test_me_keeps_terminal_workspace_pane(self):
        res = self.run_cli("me", "--name", "orch", "--terminal", "T1", "--workspace", "W1", "--pane", "P1")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.get(), "orchestrator name=orch terminal=T1 workspace=W1 pane=P1\n")
        row = roster.read(self.dir).orchestrator
        self.assertNotIn("ref", row)
        self.assertNotIn("session", row)
        res = self.run_cli("me", "--name", "orch", "--ref", "x")
        self.assertEqual(res.returncode, 2)
        self.assertIn("--ref", res.stderr)
        self.assertEqual(self.get(), "orchestrator name=orch terminal=T1 workspace=W1 pane=P1\n")

    def test_me_merges_over_the_previous_row(self):
        self.put("orchestrator name=o terminal=T1 workspace=W colour=red\n")
        self.assertEqual(self.run_cli("me", "--name", "o", "--pane", "P").returncode, 0)
        self.assertEqual(self.get(), "orchestrator name=o terminal=T1 workspace=W colour=red pane=P\n")
        self.assertEqual(self.run_cli("me", "--name", "p", "--terminal", "T2").returncode, 0)
        r = roster.read(self.dir)
        self.assertEqual(r.orchestrator, {"name": "p", "terminal": "T2", "workspace": "W", "colour": "red"})
        self.assertEqual(r.retired_terminals, [{"terminal": "T1", "of": "o"}])

    def test_me_retires_previous_terminal(self):
        self.put("orchestrator name=old terminal=T1\nseat name=a from=f\n")
        res = self.run_cli("me", "--name", "new", "--terminal", "T2")
        self.assertEqual(res.returncode, 0, res.stderr)
        r = roster.read(self.dir)
        self.assertEqual(r.orchestrator["terminal"], "T2")
        self.assertEqual(r.orchestrator["name"], "new")
        self.assertEqual(r.retired_terminals, [{"terminal": "T1", "of": "old"}])
        # `orchestrator` stays the first row, so the retired-terminal row follows it
        self.assertEqual(self.get().splitlines()[1], "retired-terminal terminal=T1 of=old")

    def put_address(self, prev_terminal, handover_by=None):
        lines = ["orch", "state: online"] + (["prev_terminal: %s" % prev_terminal] if prev_terminal else [])
        lines += ["handover_by: %s" % handover_by] if handover_by else []
        with open(os.path.join(self.dir, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def test_me_stamps_handed_when_the_retired_terminal_is_the_addresss_prev_terminal(self):
        self.put("orchestrator name=old terminal=T1\n")
        self.put_address("T1")
        self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T2").returncode, 0)
        row = roster.read(self.dir).retired_terminals[0]
        self.assertEqual((row["terminal"], row["of"]), ("T1", "old"))
        self.assertRegex(row["handed"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_me_stamps_handed_only_after_a_hand_over_a_command_made(self):
        # a human-path reseating records the outgoing pane as prev_terminal, but a successor started by hand was never
        # shown to have replaced that pane (it may be the same pane after a /clear): no `handed=` for a `hand` one
        for by, stamped in (("command", True), ("hand", False), (None, True)):
            with self.subTest(handover_by=by):
                self.put("orchestrator name=old terminal=T1\n")
                self.put_address("T1", by)
                self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T2").returncode, 0)
                row = roster.read(self.dir).retired_terminals[0]
                self.assertEqual((row["terminal"], row["of"]), ("T1", "old"))
                self.assertEqual("handed" in row, stamped, row)

    def test_me_without_terminal_keeps_the_row_after_a_hand_over_started_by_hand(self):
        # the human path records its own pane as prev_terminal and a /clear leaves the successor in it: `me` with no
        # --terminal must not retire that live pane. Control: after a command's hand-over the stored terminal is the
        # predecessor's, which the re-seat closed, so it is dropped and retired.
        for by, kept in (("hand", True), ("command", False)):
            with self.subTest(handover_by=by):
                self.put("orchestrator name=old terminal=T1 pane=P1\n")
                self.put_address("T1", by)
                self.assertEqual(self.run_cli("me", "--name", "new").returncode, 0)
                r = roster.read(self.dir)
                self.assertEqual(r.orchestrator.get("terminal") == "T1", kept, r.orchestrator)
                self.assertEqual(r.orchestrator.get("pane") == "P1", kept, r.orchestrator)
                self.assertEqual(bool(r.retired_terminals), not kept, r.retired_terminals)

    def test_me_does_not_stamp_a_terminal_the_address_does_not_name(self):
        # the guessed-id case: `me` takes any --terminal, so only the address's prev_terminal proves a hand-over
        for prev in ("Tother", None):
            with self.subTest(prev=prev):
                self.put("orchestrator name=old terminal=T1\n")
                self.put_address(prev)
                self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T2").returncode, 0)
                self.assertEqual(roster.read(self.dir).retired_terminals, [{"terminal": "T1", "of": "old"}])

    def test_a_handed_value_that_is_not_a_time_is_bad_input(self):
        self.put("orchestrator name=o terminal=T\nretired-terminal terminal=T1 of=a handed=yes\n")
        res = self.run_cli("check")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("handed must be YYYY-MM-DDTHH:MM:SSZ", res.stderr)

    def test_me_survives_an_address_that_is_not_utf8(self):
        self.put("orchestrator name=old terminal=T1\n")
        with open(os.path.join(self.dir, "ORCHESTRATOR"), "wb") as fh:
            fh.write(b"orch\nstate: online\nprev_terminal: \xff\xfe\n")
        res = self.run_cli("me", "--name", "new", "--terminal", "T2")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(roster.read(self.dir).retired_terminals, [{"terminal": "T1", "of": "old"}])

    def test_handed_survives_a_later_write(self):
        self.put("orchestrator name=old terminal=T1\n")
        self.put_address("T1")
        self.run_cli("me", "--name", "new", "--terminal", "T2")
        stamped = roster.read(self.dir).retired_terminals[0]
        self.assertEqual(self.run_cli("add", "s", "from=f").returncode, 0)
        self.assertEqual(roster.read(self.dir).retired_terminals[0], stamped)

    def test_me_changed_terminal_with_a_pane_keeps_the_given_pane(self):
        self.put("orchestrator name=old terminal=T1 pane=P1\n")
        self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T2", "--pane", "P2").returncode, 0)
        self.assertEqual(roster.read(self.dir).orchestrator, {"name": "new", "terminal": "T2", "pane": "P2"})

    def test_me_same_terminal_keeps_the_pane(self):
        self.put("orchestrator name=old terminal=T1 pane=P1\n")
        self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T1").returncode, 0)
        self.assertEqual(roster.read(self.dir).orchestrator, {"name": "new", "terminal": "T1", "pane": "P1"})

    def test_me_without_terminal_drops_the_predecessors_ids_and_marks_the_hand_over(self):
        self.put("orchestrator name=old terminal=T1 workspace=W pane=P1\n")
        self.put_address("T1")
        self.assertEqual(self.run_cli("me", "--name", "new", "--workspace", "W").returncode, 0)
        r = roster.read(self.dir)
        self.assertEqual(r.orchestrator, {"name": "new", "workspace": "W"})
        self.assertEqual(len(r.retired_terminals), 1)
        row = r.retired_terminals[0]
        self.assertEqual((row["terminal"], row["of"]), ("T1", "old"))  # of= is the previous row's name
        self.assertIn("handed", row)

    def test_me_without_terminal_keeps_a_pane_given_in_the_call(self):
        self.put("orchestrator name=old terminal=T1 pane=P1\n")
        self.put_address("T1")
        self.assertEqual(self.run_cli("me", "--name", "new", "--pane", "P2").returncode, 0)
        self.assertEqual(roster.read(self.dir).orchestrator, {"name": "new", "pane": "P2"})

    def test_me_new_terminal_drops_a_pane_when_no_terminal_was_stored(self):
        self.put("orchestrator name=old pane=P1\n")
        self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T2").returncode, 0)
        self.assertEqual(roster.read(self.dir).orchestrator, {"name": "new", "terminal": "T2"})

    def test_me_refuses_an_empty_terminal_or_pane(self):
        self.put("orchestrator name=old terminal=T1\n")
        for flag in ("--terminal", "--pane"):
            res = self.run_cli("me", "--name", "new", flag, "")
            self.assertEqual(res.returncode, 2, flag)
            self.assertIn("must not be empty", res.stderr)
        self.assertEqual(self.get(), "orchestrator name=old terminal=T1\n")

    def test_me_recovery_run_after_a_dropped_terminal_adds_no_second_row(self):
        self.put("orchestrator name=old terminal=T1\n")
        self.put_address("T1")
        self.run_cli("me", "--name", "new")
        self.run_cli("me", "--name", "new", "--terminal", "T2")
        r = roster.read(self.dir)
        self.assertEqual(r.orchestrator, {"name": "new", "terminal": "T2"})
        self.assertEqual([(t["terminal"], t["of"]) for t in r.retired_terminals], [("T1", "old")])

    def test_me_without_terminal_keeps_ids_the_address_does_not_name(self):
        for prev in ("Tother", None):
            with self.subTest(prev=prev):
                self.put("orchestrator name=old terminal=T1 pane=P1\n")
                self.put_address(prev)
                self.assertEqual(self.run_cli("me", "--name", "new").returncode, 0)
                self.assertEqual(roster.read(self.dir).orchestrator, {"name": "new", "terminal": "T1", "pane": "P1"})
                self.assertEqual(roster.read(self.dir).retired_terminals, [])

    def test_me_same_terminal_adds_no_retired_terminal(self):
        self.put("orchestrator name=old terminal=T1\n")
        self.assertEqual(self.run_cli("me", "--name", "new", "--terminal", "T1").returncode, 0)
        self.assertEqual(roster.read(self.dir).retired_terminals, [])

    def test_me_on_a_file_without_orchestrator_row_puts_it_first(self):
        self.put("# c\nseat name=a from=f\n")
        self.assertEqual(self.run_cli("me", "--name", "o", "--terminal", "T").returncode, 0)
        self.assertEqual(self.get().splitlines()[:2], ["# c", "orchestrator name=o terminal=T"])

    def test_retire_moves_row(self):
        self.put(BASE)
        res = self.run_cli("retire", "a")
        self.assertEqual(res.returncode, 0, res.stderr)
        r = roster.read(self.dir)
        self.assertIsNone(r.seat("a"))
        row = [x for x in r.retired if x["name"] == "a"][0]
        self.assertEqual((row["workspace"], row["terminal"]), ("Wa", "Ta"))
        self.assertNotIn("worktree", row)
        self.assertNotIn("setup_terminal", row)  # none on the seat row, none on the retired one

    def test_retire_keeps_the_setup_terminal(self):
        """A retired row still names the setup terminal, so no other effort's archive closes it while the workspace
        it belongs to may still exist."""
        self.put(BASE.replace("terminal=Ta ", "terminal=Ta setup_terminal=Tsa "))
        res = self.run_cli("retire", "a")
        self.assertEqual(res.returncode, 0, res.stderr)
        row = [x for x in roster.read(self.dir).retired if x["name"] == "a"][0]
        self.assertEqual((row["terminal"], row["setup_terminal"]), ("Ta", "Tsa"))
        self.assertEqual(self.run_cli("check").returncode, 0)

    def test_retire_drops_the_seats_waiting_entry_by_from(self):
        self.put(BASE + "seat name=c from=../x\n")
        seatwait.register(self.dir, "a-from", "s-a", "ask")
        seatwait.move(self.dir, "a-from", "waiting")
        seatwait.register(self.dir, "b-from", "s-b", "ask")
        seatwait.register(self.dir, "a", "s-x", "ask")  # an entry named like the row's name, not its from
        self.assertEqual(self.run_cli("retire", "nobody").returncode, 3)
        self.assertEqual(seatwait.read(self.dir, "a-from")[0], "waiting")  # a refused retire leaves it
        res = self.run_cli("retire", "a")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIsNone(seatwait.read(self.dir, "a-from"))
        self.assertEqual(seatwait.read(self.dir, "b-from")[0], "idle")
        self.assertEqual(seatwait.read(self.dir, "a")[0], "idle")
        self.assertEqual(self.run_cli("retire", "c").returncode, 0)  # a from that is no seat name is skipped

    def test_set_from_carries_the_waiting_entry_to_the_new_from(self):
        self.put(BASE)
        seatwait.register(self.dir, "a-from", "s-a", "ask")
        seatwait.move(self.dir, "a-from", "waiting")
        seatwait.register(self.dir, "a-new", "s-stale", "ask")  # a stale entry under the new name gives way
        seatwait.register(self.dir, "b-from", "s-b", "ask")
        res = self.run_cli("set", "a", "from=a-new")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIsNone(seatwait.read(self.dir, "a-from"))
        state, fields, _mtime = seatwait.read(self.dir, "a-new")
        self.assertEqual((state, fields["session"]), ("waiting", "s-a"))
        self.assertEqual(self.run_cli("set", "b", "workspace=Wb").returncode, 0)  # `from` unchanged: left as it is
        self.assertEqual(seatwait.read(self.dir, "b-from")[0], "idle")

    def test_retire_leaves_pr_rows(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("retire", "a").returncode, 0)
        self.assertEqual(roster.read(self.dir).pr("o/r", 7)["seat"], "a")
        self.assertEqual(self.run_cli("check").returncode, 0)

    def test_retire_with_archived(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("retire", "b", "archived=2026-12-02T00:00:00Z").returncode, 0)
        row = [x for x in roster.read(self.dir).retired if x["name"] == "b"][0]
        self.assertEqual(row["archived"], "2026-12-02T00:00:00Z")

    def test_set_unknown_name_exits_3(self):
        self.put(BASE)
        res = self.run_cli("set", "nobody", "model=x")
        self.assertEqual(res.returncode, 3)
        self.assertEqual(self.get(), BASE)

    def test_add_duplicate_exits_3(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("add", "a", "from=zz").returncode, 3)
        self.assertEqual(self.run_cli("add", "z", "from=a-from").returncode, 3)
        self.assertEqual(self.get(), BASE)

    def test_set_changes_a_key(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("set", "b", "model=small", "branch=x").returncode, 0)
        self.assertEqual(roster.read(self.dir).seat("b")["model"], "small")

    def test_purge_refuses_while_pr_names_row(self):
        self.put(BASE + "pr number=9 repo=o/r seat=old\n")
        before = self.get()
        self.assertEqual(self.run_cli("purge", "old").returncode, 3)
        self.assertEqual(self.get(), before)
        self.assertEqual(self.run_cli("pr", "remove", "9").returncode, 0)
        self.assertEqual(self.run_cli("purge", "old").returncode, 0)
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertEqual(roster.read(self.dir).retired, [])

    def test_purge_non_retired_exits_3(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("purge", "a").returncode, 3)
        self.assertEqual(self.run_cli("purge", "nobody").returncode, 3)

    def test_dispatched_now_through_the_cli_is_iso(self):
        self.put("")
        self.assertEqual(self.run_cli("add", "n", "from=f", "dispatched=now").returncode, 0)
        self.assertRegex(roster.read(self.dir).seat("n")["dispatched"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(self.run_cli("set", "n", "dispatched=now").returncode, 0)

    def test_set_rename_of_a_row_a_pr_names_exits_3(self):
        self.put(BASE)
        res = self.run_cli("set", "a", "name=z")
        self.assertEqual(res.returncode, 3)
        self.assertEqual(self.get(), BASE)
        self.assertEqual(self.run_cli("set", "b", "name=z").returncode, 0)

    def test_pr_number_is_ascii_digits_without_leading_zero(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("pr", "add", "8", "repo=o/r").returncode, 0)
        for bad in ("08", "\u0663", "x"):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_cli("pr", "add", bad, "repo=o/r").returncode, 2)
        self.assertEqual(len(roster.read(self.dir).prs), 2)

    def test_dispatched_must_be_padded_iso(self):
        self.put("")
        self.assertEqual(self.run_cli("add", "q", "from=f", "dispatched=2026-1-1T1:1:1Z").returncode, 2)

    def test_bad_value_on_add_exits_2(self):
        self.put("")
        self.assertEqual(self.run_cli("add", "n", "from=f", "worktree=rel").returncode, 2)

    def test_pr_add_set_remove(self):
        self.put(BASE)
        self.assertEqual(self.run_cli("pr", "add", "8", "repo=o/r", "seat=b").returncode, 0)
        self.assertEqual(roster.read(self.dir).pr("o/r", 8)["seat"], "b")
        self.assertEqual(self.run_cli("pr", "add", "8", "repo=o/r").returncode, 3)
        self.assertEqual(self.run_cli("pr", "add", "9", "repo=o/r", "seat=nobody").returncode, 3)
        self.assertEqual(self.run_cli("pr", "set", "8", "ready=yes").returncode, 0)
        self.assertEqual(roster.read(self.dir).pr("o/r", 8)["ready"], "yes")
        self.assertEqual(self.run_cli("pr", "remove", "8").returncode, 0)
        self.assertIsNone(roster.read(self.dir).pr("o/r", 8))
        self.assertEqual(self.run_cli("pr", "remove", "8").returncode, 3)

    def test_pr_number_under_two_repos_needs_repo(self):
        self.put("pr number=5 repo=o/r\npr number=5 repo=o/s\n")
        self.assertEqual(self.run_cli("pr", "set", "5", "ready=yes").returncode, 2)
        self.assertEqual(self.run_cli("pr", "set", "5", "repo=o/s", "ready=yes").returncode, 0)
        self.assertEqual(roster.read(self.dir).pr("o/s", 5)["ready"], "yes")
        self.assertIsNone(roster.read(self.dir).pr("o/r", 5).get("ready"))
        self.assertEqual(self.run_cli("pr", "remove", "5").returncode, 2)
        self.assertEqual(self.run_cli("pr", "remove", "5", "repo=o/r").returncode, 0)


class RetiredNameTests(unittest.TestCase):
    """`add` over a name whose only row is retired is refused, in one line that names the purge step to run, quoted,
    for the records folder given; the line says whether the row records an archive."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = os.path.join(self._tmp.name, "my records")  # a space: the printed step must quote it
        os.mkdir(self.dir)

    def put(self, text):
        with open(os.path.join(self.dir, "roster"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, CLI, "--dir", self.dir] + list(args), capture_output=True, text=True)

    def test_an_archived_retired_row_prints_the_quoted_purge_step_and_purge_then_add_works(self):
        self.put("retired name=watch workspace=Ww terminal=Tw archived=2026-12-01T10:00:00Z\n")
        proc = self.run_cli("add", "watch", "from=watch")
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(proc.stdout, "")
        lines = proc.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertIn("a retired row named 'watch' exists (workspace 'Ww', archived '2026-12-01T10:00:00Z')", lines[0])
        step = "orch-roster purge --dir '%s' -- watch" % self.dir
        self.assertIn(step, lines[0])
        self.assertIn("copy the row to the history file", lines[0])
        self.assertIn("or add under another name", lines[0])
        argv = subprocess.run(["sh", "-c", "printf '%s\\n' " + step], capture_output=True, text=True).stdout.split("\n")
        self.assertEqual(argv[:6], ["orch-roster", "purge", "--dir", self.dir, "--", "watch"])  # the step parses back
        # the printed step itself runs (its `--` included)
        purged = subprocess.run([sys.executable, CLI] + argv[1:6], capture_output=True, text=True)
        self.assertEqual(purged.returncode, 0, purged.stderr)
        self.assertEqual(self.run_cli("add", "watch", "from=watch").returncode, 0)

    def test_a_retired_row_with_no_archive_says_its_workspace_may_still_exist(self):
        self.put("retired name=watch workspace=Ww terminal=Tw\n")
        proc = self.run_cli("add", "watch", "from=watch")
        self.assertEqual(proc.returncode, 3, proc.stderr)
        line = proc.stderr.strip()
        self.assertNotIn("\n", line)
        self.assertIn("(workspace 'Ww', no archived=: it may still exist)", line)
        self.assertIn("once its workspace is archived", line)

    def test_a_name_with_a_shell_character_is_quoted_in_the_step(self):
        self.put("retired name=w$x archived=2026-12-01T10:00:00Z\n")
        proc = self.run_cli("add", "w$x", "from=w")
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertIn("orch-roster purge --dir '%s' -- 'w$x'" % self.dir, proc.stderr)

    def test_a_decoded_line_break_in_the_row_stays_on_one_line(self):
        self.put("retired name=watch workspace=W%0Apartner:%20!%20rm archived=2026-12-01T10:00:00Z\n")
        proc = self.run_cli("add", "watch", "from=watch")
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertIn("workspace 'W\\npartner: ! rm', archived '2026-12-01T10:00:00Z'", proc.stderr)

    def test_a_name_that_starts_with_a_dash_purges_through_the_printed_step(self):
        self.put("retired name=-w archived=2026-12-01T10:00:00Z\n")
        proc = self.run_cli("add", "--", "-w", "from=w")
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertIn("purge --dir '%s' -- -w" % self.dir, proc.stderr)
        self.assertEqual(self.run_cli("purge", "--", "-w").returncode, 0)


class RetiredNameStepTests(unittest.TestCase):
    """`RetiredName.step` in process: the text for each row shape (the lib layer under the CLI tests above)."""

    def step(self, row, name="watch", records="/r d"):
        return roster.RetiredName(name, row).step(records)

    def test_the_refusal_text_leads_the_step(self):
        self.assertTrue(self.step({"workspace": "W"}).startswith("a retired row named 'watch' exists (workspace 'W', "))

    def test_no_workspace_and_no_archive(self):
        self.assertIn("(no workspace named, no archived=: it may still exist)", self.step({}))

    def test_an_archive_is_named_and_the_purge_step_is_quoted(self):
        text = self.step({"workspace": "W", "archived": "2026-12-01T10:00:00Z"}, name="a b")
        self.assertIn("(workspace 'W', archived '2026-12-01T10:00:00Z')", text)
        self.assertIn("orch-roster purge --dir '/r d' -- 'a b'", text)

    def test_a_line_break_in_a_value_is_escaped(self):
        self.assertNotIn("\n", self.step({"workspace": "W\nx", "archived": "y\nz"}))


if __name__ == "__main__":
    unittest.main()

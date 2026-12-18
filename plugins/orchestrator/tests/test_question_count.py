"""Tests for the footer's count (`orch-questions count` and orchlib.questioncount).

Each output row of the count has a test. HOME and CLAUDE_CONFIG_DIR point into a
scratch dir; nothing reads a real config.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-questions")
LIB = os.path.join(PLUGIN, "lib")
sys.path.insert(0, LIB)
sys.path.insert(0, HERE)

from orchlib import address, questioncount
from test_profile_lines import POLICY_SPELLINGS

SEP = " · "
ROW = "ask:auto (/orch-ask-mode)"


class CountCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.cfg = os.path.join(self.tmp, "cfg")
        self.root = os.path.join(self.tmp, "root")
        for d in (self.home, self.cfg, self.root):
            os.makedirs(d)
        self.env = {"HOME": self.home, "CLAUDE_CONFIG_DIR": self.cfg}
        self.policy(self.root)
        self.counter = 0

    def policy(self, root):
        with open(os.path.join(self.cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % root)

    def domain(self, name, opens=0, session=None, state="online", address=None, with_address=True):
        d = os.path.join(self.root, name)
        os.makedirs(os.path.join(d, "questions", "open"), exist_ok=True)
        if with_address:
            lines = ["orch-%s" % name]
            if state:
                lines.append("state: %s" % state)
            if session:
                lines.append("session: %s" % session)
            text = address if address is not None else "\n".join(lines) + "\n"
            with open(os.path.join(d, "ORCHESTRATOR"), "w") as fh:
                fh.write(text)
        for _ in range(opens):
            self.counter += 1
            open(os.path.join(d, "questions", "open", "q-20261122T0000%02d.000001Z-1-%08x.json" % (
                self.counter, self.counter)), "w").close()
        return d

    def seg(self, session=None, payload=None, env=None):
        payload = payload if payload is not None else ({"session_id": session} if session else {})
        return questioncount.segment(env or self.env, payload)

    def stamp(self, d):
        return os.path.join(d, "footer-seen")


class TableTests(CountCase):
    def test_root_missing_prints_questions_unknown(self):
        self.policy(os.path.join(self.tmp, "nowhere"))
        self.assertEqual(self.seg("s1"), "")

    def test_no_policy_line_and_no_default_folder(self):
        os.unlink(os.path.join(self.cfg, "orchestrator-policy.md"))
        self.assertEqual(self.seg("s1"), "")
        d = os.path.join(self.home, "orch-records", "a")  # control: the default folder holds an orchestrator's pane
        os.makedirs(os.path.join(d, "questions", "open"))
        with open(os.path.join(d, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch\nstate: online\nsession: s1\n")
        self.assertEqual(self.seg("s1"), ROW)

    def test_nothing_open_prints_nothing(self):
        self.domain("a", 0, session="s1")
        self.assertEqual(self.seg("other"), "")  # a pane that is not the orchestrator's
        self.assertEqual(self.seg("s1"), ROW)  # control: the orchestrator's own pane always shows its row

    def test_here_with_questions(self):
        self.domain("a", 2, session="s1")
        self.domain("b", 3, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "5 across 2")

    def test_here_without_questions_but_others_have(self):
        self.domain("a", 0, session="s1")
        self.domain("b", 3, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 3 across 1")

    def test_here_reseating(self):
        self.domain("a", 2, session="s1", state="reseating")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 2 here (reseating) (/orch-questions)" + SEP + "2 across 1")

    def test_here_reseating_with_none_open_but_others_have(self):
        self.domain("a", 0, session="s1", state="reseating")
        self.domain("b", 1, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 1 across 1")

    def test_not_here_in_any_other_pane(self):
        self.domain("a", 2, session="s1")
        self.assertEqual(self.seg("other"), "")
        self.assertEqual(self.seg(None), "")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "2 across 1")  # control

    def test_unreadable_domain_is_counted_unreadable(self):
        self.domain("a", 1, session="s1")
        self.domain("bad", 5, address="state: online\n")  # line 1 is a key: not an address file
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1" + SEP + "1 unreadable")

    def test_only_unreadable(self):
        self.domain("bad", 0, address="\n")
        self.assertEqual(self.seg("s1"), "")  # no pane is an orchestrator's
        self.domain("a", 0, session="s1")  # control: the orchestrator's own pane sees it
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 1 unreadable")

    def waiting(self, d, *names):
        for name in names:
            folder = os.path.join(d, "waiting", os.path.dirname(name))
            os.makedirs(folder, exist_ok=True)
            open(os.path.join(d, "waiting", name), "w").close()

    def test_seats_waiting_here(self):
        d = self.domain("a", 2, session="s1")
        self.waiting(d, "seat-a", "seat-b", ".idle/seat-c", ".tmp/x", ".hidden", "bad name")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "2 across 1"
                         + SEP + "seats waiting on you: 2")

    def test_seats_waiting_with_nothing_else_to_show(self):
        self.waiting(self.domain("a", 0, session="s1"), "seat-a")
        self.assertEqual(self.seg("s1"), ROW + SEP + "seats waiting on you: 1")

    def test_seats_waiting_count_here_only_and_never_in_another_pane(self):
        self.domain("a", 0, session="s1")
        self.waiting(self.domain("b", 0, session="s2"), "seat-a")
        self.assertEqual(self.seg("s1"), ROW)
        self.assertEqual(self.seg("seat-session"), "")  # a seat's own pane is in no address
        self.assertEqual(self.seg("s2"), ROW + SEP + "seats waiting on you: 1")  # control

    def test_unlistable_waiting_is_a_question_mark_and_leaves_the_rest(self):
        d = self.domain("a", 1, session="s1")
        self.waiting(d, "seat-a")
        blocked, real = os.path.join(d, "waiting"), os.listdir

        def listdir(path="."):  # a refused listing, faked: chmod 000 does not stop root, who runs the Linux CI
            if os.fspath(path) == blocked:
                raise PermissionError(13, "Permission denied", path)
            return real(path)

        with mock.patch("os.listdir", listdir):
            got = self.seg("s1")
        self.assertEqual(got, ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1"
                         + SEP + "seats waiting on you: ?")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1"
                         + SEP + "seats waiting on you: 1")  # control: listable again, it counts

    @unittest.skipIf(os.geteuid() == 0, "chmod 000 does not stop root")
    def test_unlistable_open_is_unreadable_not_zero(self):
        d = self.domain("a", 1, session="s1")
        self.domain("b", 2, session="s2")
        os.chmod(os.path.join(d, "questions", "open"), 0)
        self.addCleanup(os.chmod, os.path.join(d, "questions", "open"), 0o755)
        self.assertEqual(self.seg("s2"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "2 across 1" + SEP + "1 unreadable")

    def test_domain_with_questions_and_no_address_file(self):
        self.domain("a", 2, with_address=False)
        self.assertEqual(self.seg("s1"), "")

    def test_domain_with_no_questions_folder_counts_zero(self):
        os.makedirs(os.path.join(self.root, "a"))
        with open(os.path.join(self.root, "a", "ORCHESTRATOR"), "w") as fh:
            fh.write("orch\nstate: online\nsession: s1\n")
        self.assertEqual(self.seg("s1"), ROW)  # here, nothing open: just the row (a count of zero, not unreadable)

    def test_garbage_payloads_are_not_here(self):
        self.domain("a", 1, session="s1")
        for payload in ({}, {"session_id": ""}, {"session_id": 7}, {"session_id": None}, [], "x"):
            with self.subTest(payload=payload):
                self.assertEqual(self.seg(payload=payload), "")

    def test_many_domains_all_counted(self):
        for i in range(70):
            self.domain("d%02d" % i, 1 if i == 69 else 0, session="s%d" % i)
        self.assertEqual(self.seg("s69"), ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1")


class ScopeTests(CountCase):
    """The count belongs to an orchestrator's own pane: a pane no address names (a plain session, a seat) shows nothing."""

    def test_plain_session_shows_nothing_whatever_is_open(self):
        self.domain("a", 2, session="orch")
        self.domain("b", 3, session="orch2")
        self.assertEqual(self.seg("plain"), "")
        self.assertEqual(self.seg(None), "")
        self.assertEqual(self.seg("orch"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "5 across 2")  # control

    def test_seat_session_shows_nothing(self):
        self.domain("a", 2, session="orch")  # a seat's session id is never an address's `session:` line
        self.assertEqual(self.seg("seat1"), "")
        self.assertEqual(self.seg("orch"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "2 across 1")  # control

    def test_plain_session_sees_neither_unreadable_nor_unknown_root(self):
        self.domain("bad", 0, address="\n")
        self.assertEqual(self.seg("plain"), "")
        self.policy(os.path.join(self.tmp, "nowhere"))
        self.assertEqual(self.seg("plain"), "")


class HereTests(CountCase):
    def test_second_session_in_same_folder_is_not_here_and_does_not_stamp(self):
        d = self.domain("a", 2, session="s1")
        self.assertEqual(self.seg("s2"), "")  # a second pane in the orchestrator's folder
        self.assertFalse(os.path.exists(self.stamp(d)))
        self.assertTrue(self.seg("s1").startswith(ROW + SEP + "questions: 2 here"))  # control: the matching id is here...
        self.assertTrue(os.path.exists(self.stamp(d)))  # ...and stamps

    def test_a_payload_naming_another_session_does_not_stamp(self):
        """`count` is pre-allowed and reads its payload from stdin: run inside one session with a payload naming the
        holder, it must not stamp `footer-seen` (which tells `how` the partner sees the footer). Control: the
        holder's own variable stamps."""
        d = self.domain("a", 2, session="s1")
        self.seg("s1", env=dict(self.env, CLAUDE_CODE_SESSION_ID="s2"))
        self.assertFalse(os.path.exists(self.stamp(d)))
        self.seg("s1", env=dict(self.env, CLAUDE_CODE_SESSION_ID="s1"))
        self.assertTrue(os.path.exists(self.stamp(d)))

    def test_domain_without_session_line_never_here(self):
        d = self.domain("a", 2)
        self.assertEqual(self.seg("s1"), "")
        self.assertFalse(os.path.exists(self.stamp(d)))

    def test_stamp_beside_address_file(self):
        d = self.domain("a", 0, session="s1")
        self.seg("s1")
        self.assertTrue(os.path.isfile(os.path.join(d, "footer-seen")))
        self.assertFalse(os.path.exists(os.path.join(d, "questions", "footer-seen")))

    def test_stamp_written_when_here_even_with_nothing_to_print(self):
        d = self.domain("a", 0, session="s1")
        self.assertEqual(self.seg("s1"), ROW)
        self.assertTrue(os.path.exists(self.stamp(d)))

    def test_stamp_written_only_when_here(self):
        a = self.domain("a", 1, session="s1")
        b = self.domain("b", 1, session="s2")
        self.seg("s1")
        self.assertTrue(os.path.exists(self.stamp(a)))
        self.assertFalse(os.path.exists(self.stamp(b)))
        os.unlink(self.stamp(a))
        self.seg("s2")  # the other domain is here now: only it is stamped
        self.assertTrue(os.path.exists(self.stamp(b)))
        self.assertFalse(os.path.exists(self.stamp(a)))
        self.seg("nobody")
        self.assertFalse(os.path.exists(self.stamp(a)))

    def test_stamp_not_rewritten_within_60s(self):
        d = self.domain("a", 0, session="s1")
        self.seg("s1")
        fresh = time.time() - 30
        os.utime(self.stamp(d), (fresh, fresh))
        self.seg("s1")
        self.assertAlmostEqual(os.path.getmtime(self.stamp(d)), fresh, delta=1)
        old = time.time() - 120  # control: an older stamp is refreshed
        os.utime(self.stamp(d), (old, old))
        self.seg("s1")
        self.assertGreater(os.path.getmtime(self.stamp(d)), old + 100)

    def test_stamp_failure_is_silent(self):
        d = self.domain("a", 1, session="s1")
        os.chmod(d, 0o555)
        self.addCleanup(os.chmod, d, 0o755)
        if os.geteuid() != 0:
            self.assertTrue(self.seg("s1").startswith(ROW + SEP + "questions: 1 here"))


class FooterRowTests(CountCase):
    """The here pane's row: the mode first, plain text, then the plain text of the open-question count. One test per output row."""

    def at(self, name, since):
        """A domain's address with an explicit `since`."""
        d = self.domain(name, 0, session="s1", address="orch-%s\nstate: online\nsession: s1\nsince: %s\n" % (name, since)
                        if since else "orch-%s\nstate: online\nsession: s1\n" % name)
        return d

    def test_here_nothing_open(self):
        self.domain("a", 0, session="s1")
        self.assertEqual(self.seg("s1"), ROW)

    def test_here_with_questions(self):
        self.domain("a", 2, session="s1")
        self.domain("b", 1, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "3 across 2")

    def test_here_zero_here_others_have(self):
        self.domain("a", 0, session="s1")
        self.domain("b", 3, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 3 across 1")

    def test_here_reseating(self):
        self.domain("a", 2, session="s1", state="reseating")
        self.domain("b", 1, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 2 here (reseating) (/orch-questions)" + SEP + "3 across 2")

    def test_here_reseating_none_here(self):
        self.domain("a", 0, session="s1", state="reseating")
        self.domain("b", 3, session="s2")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 3 across 1")

    def test_here_only_unreadable(self):
        self.domain("a", 0, session="s1")
        self.domain("bad", 0, address="\n")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 1 unreadable")

    def test_here_with_questions_and_unreadable(self):
        self.domain("a", 0, session="s1")
        self.domain("b", 3, session="s2")
        self.domain("bad", 0, address="\n")
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 3 across 1" + SEP + "1 unreadable")

    def test_here_mode_unknown(self):
        d = self.domain("a", 0, session="s1")
        with open(os.path.join(d, "ask-mode"), "w") as fh:
            fh.write("loud\n")
        self.assertEqual(self.seg("s1"), "ask:? (/orch-ask-mode)")

    def test_here_shows_the_resolved_mode(self):
        d = self.domain("a", 0, session="s1")
        with open(os.path.join(d, "ask-mode"), "w") as fh:
            fh.write("footer\n")
        self.assertEqual(self.seg("s1"), "ask:footer (/orch-ask-mode)")

    def test_not_here_nothing_open_prints_nothing(self):  # the control for the row: the row is the here pane's only
        self.domain("a", 0, session="s1")
        self.assertEqual(self.seg("other"), "")
        self.assertEqual(self.seg(None), "")
        self.assertEqual(self.seg("s1"), ROW)

    def test_not_here_with_questions_shows_nothing(self):
        self.domain("a", 2, session="s1")
        self.assertEqual(self.seg("other"), "")

    def test_no_row_when_the_root_is_missing(self):
        self.policy(os.path.join(self.tmp, "nowhere"))
        self.assertEqual(self.seg("s1"), "")

    def test_mode_read_only_for_here(self):
        self.domain("a", 1, session="s1")
        with mock.patch.object(questioncount, "ask_mode", return_value=("auto", "default")) as spy:
            self.seg("other")
            self.seg(None)
            self.assertEqual(spy.call_count, 0)
            self.seg("s1")
            self.assertEqual(spy.call_count, 1)

    def test_two_domains_same_session_newest_since_is_here(self):
        a = self.at("a", "2026-11-20T00:00:00Z")
        b = self.at("b", "2026-11-22T00:00:00Z")
        with open(os.path.join(b, "ask-mode"), "w") as fh:
            fh.write("form\n")
        self.assertEqual(self.seg("s1"), "ask:form (/orch-ask-mode)")
        self.assertTrue(os.path.exists(self.stamp(b)))
        self.assertFalse(os.path.exists(self.stamp(a)))

    def test_two_domains_same_session_newest_since_not_first_by_name(self):  # control: the order of names is not it
        a = self.at("a", "2026-11-22T00:00:00Z")
        b = self.at("b", "2026-11-20T00:00:00Z")
        self.assertEqual(self.seg("s1"), ROW)
        self.assertTrue(os.path.exists(self.stamp(a)))
        self.assertFalse(os.path.exists(self.stamp(b)))

    def test_two_domains_same_session_tie_is_unknown(self):
        a = self.at("a", "2026-11-22T00:00:00Z")
        b = self.at("b", "2026-11-22T00:00:00Z")
        self.assertEqual(self.seg("s1"), "ask:?")
        self.assertFalse(os.path.exists(self.stamp(a)))
        self.assertFalse(os.path.exists(self.stamp(b)))

    def test_two_domains_missing_since_is_unknown(self):
        a = self.at("a", "2026-11-22T00:00:00Z")
        self.at("b", None)
        self.assertEqual(self.seg("s1"), "ask:?")
        self.assertFalse(os.path.exists(self.stamp(a)))

    def test_two_domains_unreadable_since_is_unknown(self):
        self.at("a", "2026-11-22T00:00:00Z")
        self.at("b", "yesterday")
        self.assertEqual(self.seg("s1"), "ask:?")

    def test_unknown_here_keeps_the_question_text(self):
        self.at("a", "2026-11-22T00:00:00Z")
        self.at("b", "2026-11-22T00:00:00Z")
        self.domain("c", 3, session="s2")
        self.assertEqual(self.seg("s1"), "ask:?" + SEP + "questions: 3 across 1")

    def test_no_escape_bytes(self):
        self.domain("a", 1, session="s1")
        self.domain("b", 2, session="s2")
        self.assertNotIn("\x1b", self.seg("s1"))


class ModeTests(CountCase):
    """`questioncount.ask_mode`: the one resolver the footer and `orch-questions how` both call."""

    def mode_file(self, content, name="a"):
        d = os.path.join(self.root, name)
        os.makedirs(d, exist_ok=True)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        with open(os.path.join(d, "ask-mode"), "wb") as fh:
            fh.write(data)
        return d

    def policy_text(self, text):
        with open(os.path.join(self.cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n%s" % (self.root, text))

    def resolve(self, records=None):
        return questioncount.ask_mode(self.env, records or os.path.join(self.root, "a"))

    def test_mode_default_auto(self):
        self.assertEqual(self.resolve(), ("auto", "default"))

    def test_mode_from_policy(self):
        self.policy_text("- ask-mode: footer\n")
        self.assertEqual(self.resolve(), ("footer", "policy"))

    def test_mode_policy_last_bullet_wins(self):
        self.policy_text("- ask-mode: footer\n- ask-mode: form\n")
        self.assertEqual(self.resolve(), ("form", "policy"))

    def test_mode_file_beats_policy(self):
        self.policy_text("- ask-mode: footer\n")
        d = self.mode_file("form")
        self.assertEqual(self.resolve(d), ("form", "file"))

    def test_mode_file_normalised(self):
        for text in ("Footer", "footer\n", " form ", "form\r\n"):
            with self.subTest(text=text):
                d = self.mode_file(text)
                self.assertEqual(self.resolve(d)[1], "file")
                self.assertEqual(self.resolve(d)[0], text.strip().lower())

    def test_mode_file_empty_is_unknown(self):
        self.assertEqual(self.resolve(self.mode_file("")), ("?", "file"))

    def test_mode_file_garbage_is_unknown(self):
        self.assertEqual(self.resolve(self.mode_file(b"\xff\xfe\x00form")), ("?", "file"))

    def test_mode_file_directory_is_unknown(self):
        d = os.path.join(self.root, "a")
        os.makedirs(os.path.join(d, "ask-mode"))
        self.assertEqual(self.resolve(d), ("?", "file"))

    def test_mode_file_fifo_is_unknown_and_never_blocks(self):
        import signal
        d = os.path.join(self.root, "a")
        os.makedirs(d)
        os.mkfifo(os.path.join(d, "ask-mode"))

        def stuck(*_):
            raise AssertionError("ask_mode blocked on a FIFO")
        old = signal.signal(signal.SIGALRM, stuck)
        signal.alarm(5)
        try:
            self.assertEqual(self.resolve(d), ("?", "file"))
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)

    def test_mode_file_bom_is_unknown(self):
        self.assertEqual(self.resolve(self.mode_file(b"\xef\xbb\xbfform")), ("?", "file"))

    def test_mode_file_two_lines_is_unknown(self):
        self.assertEqual(self.resolve(self.mode_file("form\nfooter\n")), ("?", "file"))

    def test_mode_file_read_is_bounded(self):
        # Only the first 64 bytes are read: a second line past them is never seen (unbounded, it would be `?`).
        d = self.mode_file("auto" + " " * 100 + "\nx")
        self.assertEqual(self.resolve(d), ("auto", "file"))

    def test_mode_policy_unknown_is_unknown(self):
        for text in ("- ask-mode: `form`\n", "- ask-mode: (c) form\n",
                     "- ask-mode: form: the form, accepting the watch gap\n", "- ask-mode: \n", "- ask-mode: loud\n"):
            with self.subTest(text=text):
                self.policy_text(text)
                self.assertEqual(self.resolve(), ("?", "policy"))
        self.policy_text("- ask-mode: form\n")  # control: the bare word resolves
        self.assertEqual(self.resolve(), ("form", "policy"))

    def test_policy_read_once(self):
        self.domain("a", 1, session="s1")
        real = open
        reads = []

        def spy(path, *args, **kwargs):
            if str(path).endswith("orchestrator-policy.md"):
                reads.append(path)
            return real(path, *args, **kwargs)

        with mock.patch("builtins.open", spy):
            self.seg("s1")
        self.assertEqual(len(reads), 1)


class ScanTests(CountCase):
    """Only a real records folder (an address file or a questions folder) is a domain."""

    def qid(self):
        self.counter += 1
        return "q-20261122T0000%02d.000001Z-1-%08x.json" % (self.counter, self.counter)

    def test_scan_skips_folder_whose_ORCHESTRATOR_is_a_directory(self):
        os.makedirs(os.path.join(self.root, "stray", "ORCHESTRATOR"))
        self.assertEqual(questioncount.scan(self.root), [])

    def test_scan_skips_folder_with_neither_address_nor_questions(self):
        os.makedirs(os.path.join(self.root, "stray"))
        open(os.path.join(self.root, "stray", "notes.md"), "w").close()
        self.assertEqual(questioncount.scan(self.root), [])

    def test_scan_keeps_folder_with_questions_but_no_address(self):
        d = os.path.join(self.root, "d", "questions", "open")
        os.makedirs(d)
        name = self.qid()
        open(os.path.join(d, name), "w").close()
        found = questioncount.scan(self.root)
        self.assertEqual([(x.name, x.open_names, x.unreadable) for x in found], [("d", [name], False)])

    def test_directory_address_with_questions_is_not_unreadable(self):
        os.makedirs(os.path.join(self.root, "d", "ORCHESTRATOR"))
        d = os.path.join(self.root, "d", "questions", "open")
        os.makedirs(d)
        name = self.qid()
        open(os.path.join(d, name), "w").close()
        found = questioncount.scan(self.root)
        self.assertEqual([(x.name, x.open_names, x.unreadable) for x in found], [("d", [name], False)])

    def test_scan_still_marks_a_malformed_address_unreadable(self):
        os.makedirs(os.path.join(self.root, "d"))
        with open(os.path.join(self.root, "d", "ORCHESTRATOR"), "w") as fh:
            fh.write("state: online\n")
        found = questioncount.scan(self.root)
        self.assertEqual([(x.name, x.unreadable) for x in found], [("d", True)])

    def test_a_real_domain_beside_a_stray_folder_still_counts(self):  # positive control for the skips
        self.domain("real", 1, session="s1")
        os.makedirs(os.path.join(self.root, "stray", "ORCHESTRATOR"))
        self.assertEqual([x.name for x in questioncount.scan(self.root)], ["real"])


class RootTests(CountCase):
    def test_root_spellings_resolve_same(self):
        self.domain("a", 1, session="s1")
        link = os.path.join(self.tmp, "link")
        os.symlink(self.root, link)
        want = ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1"
        os.symlink(self.root, os.path.join(self.home, "viahome"))
        for label, spelling in (("plain", self.root), ("trailing slash", self.root + "/"), ("symlink", link),
                                ("tilde", "~/viahome"), ("$HOME", "$HOME/viahome"), ("${HOME}", "${HOME}/viahome")):
            with self.subTest(label):
                self.policy(spelling)
                self.assertEqual(questioncount.records_root(self.env), os.path.realpath(self.root))
                self.assertEqual(self.seg("s1"), want)

    def test_policy_table_parity_with_profilelines(self):
        for label, text, _expected in POLICY_SPELLINGS:
            if "records-root" not in text:
                continue
            with self.subTest(label):
                real = os.path.join(self.tmp, "t-" + label.replace(" ", "_").replace(",", ""))
                os.makedirs(real)
                text = text.replace("/r/fenced", real).replace("/r/x", real).replace("/r/b", real).replace("/r/a", self.tmp + "/none")
                with open(os.path.join(self.cfg, "orchestrator-policy.md"), "w") as fh:
                    fh.write(text)
                got = questioncount.records_root(self.env)
                if "`/" in text:  # a backticked value is not a path: both readers keep the backticks, so no root
                    self.assertIsNone(got)
                else:
                    self.assertEqual(got, os.path.realpath(real))


class StalledTests(CountCase):
    """A domain whose address has stood `reseating` past `since + bound_minutes`: every orchestrator's footer names it."""

    SINCE = "2026-11-22T00:00:00Z"
    T0 = 1795305600  # SINCE in seconds since the epoch

    def reseating(self, name, bound=120, since=SINCE, opens=0):
        lines = ["orch-%s" % name, "state: reseating", "session: old-%s" % name]
        if bound is not None:
            lines.append("bound_minutes: %d" % bound)
        if since is not None:
            lines.append("since: %s" % since)
        return self.domain(name, opens, address="\n".join(lines) + "\n")

    def seg_at(self, session, now):
        return questioncount.segment(self.env, {"session_id": session}, now=now)

    def test_the_epoch_constant_is_since(self):
        self.assertEqual(address.parse_since(self.SINCE), self.T0)

    def test_past_its_bound_shows_in_another_orchestrators_pane(self):
        self.domain("a", 0, session="s1")
        self.reseating("st")
        self.assertEqual(self.seg_at("s1", self.T0 + 30 * 3600), ROW + SEP + "hand-over stalled: st 1d (bound 120m)")

    def test_within_its_bound_shows_nothing(self):  # the control: the same domain, one second inside the bound
        self.domain("a", 0, session="s1")
        self.reseating("st")
        self.assertEqual(self.seg_at("s1", self.T0 + 120 * 60), ROW)
        self.assertIn("hand-over stalled", self.seg_at("s1", self.T0 + 120 * 60 + 1))

    def test_shows_in_its_own_pane_after_its_questions(self):
        self.domain("st", 1, address="orch\nstate: reseating\nsession: s1\nbound_minutes: 20\nsince: %s\n" % self.SINCE)
        self.assertEqual(self.seg_at("s1", self.T0 + 3600),
                         ROW + SEP + "questions: 1 here (reseating) (/orch-questions)" + SEP + "1 across 1" + SEP
                         + "hand-over stalled: st 1h (bound 20m)")

    def test_comes_after_this_panes_own_counts(self):  # a narrow row cuts other efforts' text, never this pane's
        d = self.domain("a", 2, session="s1")
        os.makedirs(os.path.join(d, "waiting"))
        open(os.path.join(d, "waiting", "seat-a"), "w").close()
        self.reseating("st")
        self.assertEqual(self.seg_at("s1", self.T0 + 86400),
                         ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "2 across 1" + SEP
                         + "seats waiting on you: 1" + SEP + "hand-over stalled: st 1d (bound 120m)")

    def test_three_are_all_named(self):  # the control for the next test: at the cap nothing is counted
        self.domain("a", 0, session="s1")
        for name in ("b1", "b2", "b3"):
            self.reseating(name, bound=20)
        self.assertEqual(self.seg_at("s1", self.T0 + 2 * 3600),
                         ROW + SEP + "hand-overs stalled: b1 2h (bound 20m), b2 2h (bound 20m), b3 2h (bound 20m)")

    def test_past_three_the_rest_are_counted(self):
        self.domain("a", 0, session="s1")
        for name in ("b1", "b2", "b3", "b4", "b5"):
            self.reseating(name, bound=20)
        self.assertEqual(self.seg_at("s1", self.T0 + 2 * 3600),
                         ROW + SEP + "hand-overs stalled: b1 2h (bound 20m), b2 2h (bound 20m), b3 2h (bound 20m), "
                                     "+2 more")
        self.assertEqual(questioncount.STALLED_MAX, 3)

    def test_several_are_joined(self):
        self.domain("a", 0, session="s1")
        self.reseating("b1", bound=20)
        self.reseating("b2", bound=60)
        self.reseating("b3", bound=60 * 24 * 30)  # within its bound: not listed
        self.assertEqual(self.seg_at("s1", self.T0 + 2 * 3600),
                         ROW + SEP + "hand-overs stalled: b1 2h (bound 20m), b2 2h (bound 60m)")

    def test_no_bound_is_not_judged(self):  # `orch-reseat` and `address set` always write one; a hand edit may not
        self.domain("a", 0, session="s1")
        self.reseating("st", bound=None)
        self.assertEqual(self.seg_at("s1", self.T0 + 86400 * 9), ROW)

    def test_no_since_falls_back_to_the_file_mtime(self):
        self.domain("a", 0, session="s1")
        d = self.reseating("st", bound=20, since=None)
        os.utime(os.path.join(d, "ORCHESTRATOR"), (self.T0, self.T0))
        self.assertEqual(self.seg_at("s1", self.T0 + 21 * 60), ROW + SEP + "hand-over stalled: st 21m (bound 20m)")

    def test_other_states_past_any_time_show_nothing(self):
        self.domain("a", 0, session="s1")
        for state in ("online", "closed"):
            self.domain("x-" + state, address="orch\nstate: %s\nbound_minutes: 1\nsince: %s\n" % (state, self.SINCE))
        self.assertEqual(self.seg_at("s1", self.T0 + 86400), ROW)

    def test_plain_and_seat_panes_still_show_nothing(self):
        self.domain("a", 0, session="s1")
        self.reseating("st")
        self.assertEqual(self.seg_at("not-an-orchestrator", self.T0 + 86400), "")
        self.assertEqual(questioncount.segment(self.env, {}, now=self.T0 + 86400), "")

    def test_shows_when_here_is_unknown(self):
        self.domain("a", 0, address="orch\nstate: online\nsession: s1\n")
        self.domain("b", 0, address="orch\nstate: online\nsession: s1\n")  # a tie: here is unknown
        self.reseating("st")
        self.assertEqual(self.seg_at("s1", self.T0 + 86400), "ask:?" + SEP + "hand-over stalled: st 1d (bound 120m)")

    def test_a_name_that_does_not_print_is_replaced_and_capped(self):
        self.domain("a", 0, session="s1")
        self.reseating("x\x1b[31my" + "z" * 60)
        seg = self.seg_at("s1", self.T0 + 86400)
        self.assertNotIn("\x1b", seg)
        self.assertIn("hand-over stalled: x?[31my" + "z" * 33 + " 1d (bound 120m)", seg)  # 40 characters

    def test_the_bound_prints_in_whole_minutes(self):  # never floored to a larger unit: 90 minutes is not `1h`
        self.domain("a", 0, session="s1")
        self.reseating("st", bound=90)
        self.assertEqual(self.seg_at("s1", self.T0 + 119 * 60), ROW + SEP + "hand-over stalled: st 1h (bound 90m)")

    def test_a_failure_in_the_stalled_part_drops_only_its_text(self):  # planted: the bound arithmetic raises
        self.domain("a", 2, session="s1")
        self.reseating("st")
        want = ROW + SEP + "questions: 2 here (/orch-questions)" + SEP + "2 across 1"
        with mock.patch.object(address, "stalled", side_effect=RuntimeError("planted")):
            self.assertEqual(self.seg_at("s1", self.T0 + 86400), want)
        self.assertEqual(self.seg_at("s1", self.T0 + 86400),  # control: without the fault the stalled text shows
                         want + SEP + "hand-over stalled: st 1d (bound 120m)")

    def test_a_name_that_is_not_utf8_prints_as_a_question_mark(self):
        self.assertEqual(questioncount.printable_name("st-\udcff"), "st-?")  # what os.listdir gives for a bad byte
        self.assertEqual(questioncount.printable_name("a · task"), "a ? task")  # the segment separator never prints
        self.domain("a", 0, session="s1")
        try:
            os.makedirs(os.path.join(os.fsencode(self.root), b"st-\xff"))
        except OSError as exc:  # a file system that refuses the name (APFS) cannot hold the case
            self.skipTest("the file system refuses a non-UTF-8 name: %s" % exc)
        with open(os.path.join(os.fsencode(self.root), b"st-\xff", b"ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write("orch\nstate: reseating\nbound_minutes: 20\nsince: %s\n" % self.SINCE)
        self.assertEqual(self.seg_at("s1", self.T0 + 3600), ROW + SEP + "hand-over stalled: st-? 1h (bound 20m)")

    def test_the_command_prints_it(self):  # the status line's own path: `orch-questions count` on stdin
        self.domain("a", 0, session="s1")
        self.reseating("st")
        proc = subprocess.run([sys.executable, CLI, "count"], input=json.dumps({"session_id": "s1"}),
                              capture_output=True, text=True, timeout=60, env=dict(os.environ, **self.env))
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertRegex(proc.stdout, r"^%s%shand-over stalled: st \d+[smhd] \(bound 120m\)\n$" % (
            re.escape(ROW), re.escape(SEP)))

    def test_the_address_module_loads_only_while_something_is_reseating(self):
        self.domain("a", 0, session="s1")
        code = ("import sys, json; sys.path.insert(0, %r); from orchlib import questioncount; "
                "questioncount.segment(json.loads(sys.argv[1]), {'session_id': 's1'}); "
                "print('orchlib.address' in sys.modules)" % LIB)
        run = lambda: subprocess.run([sys.executable, "-c", code, json.dumps(self.env)], stdout=subprocess.PIPE,
                                     universal_newlines=True, check=True).stdout.strip()
        self.assertEqual(run(), "False")
        self.reseating("st")
        self.assertEqual(run(), "True")  # the control: the probe can see the import


class ReaderTests(CountCase):
    FIXTURES = {
        "online": "orch\nstate: online\ntoken: t\nepoch: 1\nsession: s\n",
        "legacy one line": "orch\n",
        "legacy no state": "orch\nref: abc\n",
        "reseating": "orch\nstate: reseating\nbound_minutes: 20\nsince: 2026-11-22T00:00:00Z\n",
        "unknown key": "orch\nstate: online\nfuture-key: whatever\n",
        "repeated key": "orch\nstate: reseating\nstate: online\n",
        "blank lines": "\n\norch\n\nstate: online\n",
        "empty": "",
        "only blanks": "\n  \n",
        "line one is a key": "state: online\nsession: s\n",
        "no colon": "orch\nstate online\n",
        "bad state": "orch\nstate: sleeping\n",
        "key with space": "orch\nsome key: x\n",
        "bad epoch": "orch\ntoken: t\nepoch: one\n",
        "bad bound": "orch\nbound_minutes: soon\n",
        "colon in name": "orch:one\nstate: online\n",
    }

    def test_address_reader_agrees_with_address_parse(self):
        for label, text in self.FIXTURES.items():
            with self.subTest(label):
                d = os.path.join(self.root, "dom")
                shutil.rmtree(d, ignore_errors=True)
                os.makedirs(os.path.join(d, "questions", "open"))
                with open(os.path.join(d, "ORCHESTRATOR"), "w") as fh:
                    fh.write(text)
                try:
                    parsed = address.parse(text)
                except address.BadInput:
                    parsed = None
                (dom,) = questioncount.scan(self.root)
                self.assertEqual(dom.unreadable, parsed is None, label)
                if parsed is not None:
                    self.assertEqual((dom.address_name, dom.state, dom.session, dom.since_text, dom.bound_minutes),
                                     (parsed["name"], parsed["state"], parsed["session"], parsed["since"],
                                      parsed["bound_minutes"]))

    def test_known_keys_match_the_address_module(self):
        self.assertEqual(questioncount.KNOWN_KEYS, address.KNOWN_KEYS)

    def test_address_file_that_cannot_be_read_is_unreadable(self):
        self.domain("a", 1, session="s1")
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            (dom,) = questioncount.scan(self.root)
        self.assertTrue(dom.unreadable)
        (dom,) = questioncount.scan(self.root)  # control: readable again
        self.assertFalse(dom.unreadable)

    def test_stray_names_not_counted(self):
        d = self.domain("a", 1, session="s1")
        for stray in (".tmp.123", "foo.json", "q-bad.json", "q-20261122T000001.000001Z-1-nothex!!.json", "notes.md"):
            open(os.path.join(d, "questions", "open", stray), "w").close()
        os.makedirs(os.path.join(d, "questions", ".tmp"))
        open(os.path.join(d, "questions", ".tmp", "q-20261122T000001.000001Z-1-aaaaaaaa.json.part"), "w").close()
        self.assertEqual(self.seg("s1"), ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1")

    def test_hidden_directories_in_the_root_are_not_domains(self):
        self.domain(".hidden", 3, session="s9")
        os.makedirs(os.path.join(self.root, ".git"))
        self.assertEqual(self.seg("s9"), "")

    def test_no_question_file_opened(self):
        self.domain("a", 3, session="s1")
        real_open = open
        seen = []

        def spy(path, *a, **kw):
            seen.append(str(path))
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", spy):
            self.assertTrue(self.seg("s1").startswith(ROW + SEP + "questions: 3 here"))
        self.assertTrue([p for p in seen if p.endswith("ORCHESTRATOR")])  # control: the spy sees opens
        self.assertEqual([p for p in seen if os.sep + "open" + os.sep in p], [])


class CliTests(CountCase):
    def run_count(self, stdin=None, *args, env=None):
        e = dict(os.environ, **self.env)
        e.update(env or {})
        return subprocess.run([sys.executable, CLI, "count"] + list(args), input=stdin, capture_output=True,
                              text=True, timeout=60, env=e)

    def test_prints_segment_and_newline(self):
        self.domain("a", 1, session="s1")
        proc = self.run_count(json.dumps({"session_id": "s1"}))
        self.assertEqual((proc.returncode, proc.stdout), (0, ROW + SEP + "questions: 1 here (/orch-questions)" + SEP + "1 across 1\n"))

    def test_no_bytes_when_nothing_to_show(self):
        self.domain("a", 0, session="s1")
        proc = self.run_count(json.dumps({"session_id": "other"}))  # not the orchestrator's pane
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        proc = self.run_count(json.dumps({"session_id": "s1"}))  # control: the orchestrator's own pane prints its row
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, ROW + "\n", ""))

    def test_exit_zero_on_bad_stdin(self):
        self.domain("a", 2, session="s1")
        for bad in ("", "{not json", "[1,2]", "null", "\x00\xff"):
            with self.subTest(bad=bad):
                proc = self.run_count(bad)
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, "")  # no session id: not an orchestrator's pane
        self.assertEqual(self.run_count(json.dumps({"session_id": "s1"})).stdout.count("questions: 2 here"), 1)  # control

    def test_exit_zero_on_a_traceback(self):
        with mock.patch.object(questioncount, "segment", side_effect=RuntimeError("boom")), \
                mock.patch("sys.stdin", mock.Mock(isatty=lambda: False, read=lambda: "{}")), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(questioncount.print_segment(None), 0)
        out.write.assert_not_called()
        with mock.patch.object(questioncount, "segment", return_value="x"), \
                mock.patch("sys.stdin", mock.Mock(isatty=lambda: False, read=lambda: "{}")), \
                mock.patch("sys.stdout") as out:  # control: without the fault it writes
            questioncount.print_segment(None)
        out.write.assert_called_once_with("x\n")

    def test_payload_file(self):
        self.domain("a", 1, session="s1")
        path = os.path.join(self.tmp, "payload.json")
        with open(path, "w") as fh:
            json.dump({"session_id": "s1"}, fh)
        proc = self.run_count(None, "--payload-file", path)
        self.assertIn("1 here", proc.stdout)

    def test_payload_file_with_no_value_is_silent_exit_zero(self):
        self.domain("a", 1, session="s1")
        proc = self.run_count(json.dumps({"session_id": "s1"}), "--payload-file")
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        # control: the same stdin without the flag prints the segment
        self.assertIn("1 here", self.run_count(json.dumps({"session_id": "s1"})).stdout)

    def test_payload_file_with_an_empty_value_reads_stdin(self):
        self.domain("a", 1, session="s1")
        proc = self.run_count(json.dumps({"session_id": "s1"}), "--payload-file", "")
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertIn("1 here", proc.stdout)

    def test_payload_file_that_does_not_exist_is_the_empty_payload(self):
        self.domain("a", 1, session="s1")
        proc = self.run_count(json.dumps({"session_id": "s1"}), "--payload-file", os.path.join(self.tmp, "nope.json"))
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertEqual(proc.stdout, "")  # no session id in an empty payload: not an orchestrator's pane
        self.assertEqual(proc.stdout, self.run_count("{}").stdout)

    def test_tty_stdin_is_not_read(self):
        self.domain("a", 1, session="s1")
        code = ("import os, pty, subprocess, sys\n"
                "master, slave = pty.openpty()\n"
                "p = subprocess.Popen([sys.executable, %r, 'count'], stdin=slave, stdout=subprocess.PIPE, "
                "stderr=subprocess.PIPE, text=True)\n"
                "out, err = p.communicate(timeout=20)\n"
                "print(p.returncode, repr(out))\n" % CLI)
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, **self.env))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "0 " + repr(""))  # a terminal sends no payload: no session, no output

    def test_imports(self):
        self.domain("a", 1, session="s1")
        heavy = ("orchlib.address", "orchlib.inbox", "orchlib.profilelines", "orchlib.settingsmerge", "orchlib.questions",
                 "orchlib.roster", "orchlib.seatreg")
        proc = subprocess.run([sys.executable, "-X", "importtime", CLI, "count"], input='{"session_id": "s1"}',
                              capture_output=True, text=True, timeout=60, env=dict(os.environ, **self.env))
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(proc.stdout.startswith("ask:"), proc.stdout)  # the orchestrator's pane: the whole path ran
        self.assertIn("orchlib.questioncount", proc.stderr)  # control: the probe sees imports
        self.assertIn("orchlib.config", proc.stderr)
        self.assertIn("orchlib.seatwait", proc.stderr)
        for name in heavy:
            self.assertNotIn(" " + name + "\n", proc.stderr, name)
        listing = subprocess.run([sys.executable, "-X", "importtime", CLI, "list", "--dir", os.path.join(self.root, "a")],
                                 capture_output=True, text=True, timeout=60, env=dict(os.environ, **self.env))
        self.assertIn(" orchlib.address\n", listing.stderr)  # control: other commands do import them


if __name__ == "__main__":
    unittest.main()

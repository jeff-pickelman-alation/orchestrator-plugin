"""Tests for orch-questions: the question files, the movers under the address fence, `how`, and `list --all`.

Every test runs against a scratch records dir. HOME and CLAUDE_CONFIG_DIR point into the scratch dir, so nothing
reads or writes a real config.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-questions")
LIB = os.path.join(PLUGIN, "lib")
sys.path.insert(0, LIB)

from orchlib import address, bootrows, inbox, questions

EXIT_BAD, EXIT_REFUSED = 2, 3


def question(header="Pick", text="Which way?", labels=("A (Recommended)", "B")):
    return {"question": text, "header": header, "multiSelect": False,
            "options": [{"label": l, "description": "the %s way" % l} for l in labels]}


class QuestionsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "effort")
        os.makedirs(self.records)
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "cfg"))
        self.env.pop("ORCH_MANAGED_SETTINGS", None)
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)  # the hooks verdict reads it: no session here unless a test sets one
        os.makedirs(self.env["CLAUDE_CONFIG_DIR"])
        with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        self.online("tok")

    def online(self, token, epoch=None, name="orch-01", session=None):
        current = address.read(self.records)
        epoch = (current["epoch"] if current else 0) if epoch is None else epoch
        return address.set_state(self.records, token, epoch, "online", name=name, session=session)

    def cli(self, *args, expect=None, input=None, records=None):
        proc = subprocess.run([sys.executable, CLI] + list(args[:1]) + ["--dir", records or self.records]
                              + list(args[1:]), capture_output=True, text=True, timeout=60, env=self.env,
                              input=input)
        if expect is not None:
            self.assertEqual(proc.returncode, expect, "%r\nstdout:%s\nstderr:%s" % (args, proc.stdout, proc.stderr))
        return proc

    def add_q(self, q=None, token="tok", expect=0, *extra):
        proc = self.cli("add", "--token", token, "--file", "-", *extra, input=json.dumps(q or question()),
                        expect=expect)
        return proc.stdout.strip()

    def names(self, folder):
        d = os.path.join(self.records, "questions", folder)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def load(self, path):
        with open(path) as fh:
            return json.load(fh)

    def hold_lock(self, seconds):
        """A process that holds the records lock until released; returns (proc, release function)."""
        ready, release = os.path.join(self.tmp, "ready"), os.path.join(self.tmp, "release")
        for p in (ready, release):
            if os.path.exists(p):
                os.unlink(p)
        code = textwrap.dedent("""
            import os, sys, time
            sys.path.insert(0, %r)
            from orchlib import address
            with address.locked(%r):
                open(%r, "w").close()
                end = time.time() + %f
                while not os.path.exists(%r) and time.time() < end:
                    time.sleep(0.01)
        """ % (LIB, self.records, ready, seconds, release))
        proc = subprocess.Popen([sys.executable, "-c", code])
        deadline = time.time() + 10
        while not os.path.exists(ready) and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(os.path.exists(ready))
        self.addCleanup(proc.wait)
        return proc, lambda: open(release, "w").close()


class AddTests(QuestionsCase):
    def test_add_publishes_one_file_in_open(self):
        path = self.add_q(question(), "tok", 0, "--context", "A unblocks the build; see the plan")
        names = self.names("open")
        self.assertEqual(len(names), 1)
        self.assertTrue(questions.ID_RE.match(names[0]))
        self.assertEqual(path, os.path.join(self.records, "questions", "open", names[0]))
        data = self.load(path)
        self.assertEqual(data["question"], question())
        self.assertIs(data["blocking"], False)
        self.assertEqual(data["context"], "A unblocks the build; see the plan")
        self.assertEqual(data["id"], names[0][:-len(".json")])
        self.assertIsNone(data["notified_at"])
        self.assertNotIn("domain", data)
        self.assertEqual(self.names(".tmp"), [])

    def test_add_blocking_flag(self):
        self.assertIs(self.load(self.add_q(question(), "tok", 0, "--blocking"))["blocking"], True)

    def test_add_rejects_bad_questions(self):
        good = question()
        cases = {
            "long header": dict(good, header="x" * 13),
            "one option": dict(good, options=good["options"][:1]),
            "five options": dict(good, options=[{"label": str(i), "description": "d"} for i in range(5)]),
            "duplicate labels": dict(good, options=[good["options"][0], dict(good["options"][0])]),
            "no question mark": dict(good, question="Which way."),
            "multiSelect not a boolean": dict(good, multiSelect="yes"),
            "multiSelect label with edge spaces": dict(good, multiSelect=True, options=[
                {"label": " One", "description": "d"}, {"label": "B", "description": "d"}]),
            "multiSelect label with a comma": dict(good, multiSelect=True, options=[
                {"label": "Null check, line 40", "description": "d"}, {"label": "B", "description": "d"}]),
            "empty description": dict(good, options=[good["options"][0], {"label": "B", "description": " "}]),
        }
        for label, bad in cases.items():
            with self.subTest(label):
                self.add_q(bad, "tok", EXIT_BAD)
                self.assertEqual(self.names("open"), [])
                self.assertEqual(self.names(".tmp"), [])
        self.add_q(good, "tok", 0)  # control: the unmodified question is accepted
        self.add_q(dict(good, multiSelect=True), "tok", 0)  # control: a pick list is accepted
        self.add_q(dict(good, options=[{"label": "Null check, line 40", "description": "d"},
                                       {"label": "B", "description": "d"}]), "tok", 0)  # a comma is fine single-select

    def test_add_checks_paths_named_in_the_question(self):
        real = os.path.join(self.tmp, "plan.md")
        spaced = os.path.join(self.tmp, "My Docs", "a.md")
        os.makedirs(os.path.dirname(spaced))
        for f in (real, spaced):
            open(f, "w").close()
        missing = os.path.join(self.tmp, "gone.md")
        bad = {
            "path runs into the closing ?": ("Is the sheet %s?" % real, "runs into a question mark"),
            "path runs into an interior ?": ("Approve %s? It replaces the old one, right?" % real,
                                             "runs into a question mark"),
            "path that does not exist": ("Does %s hold the answer here?" % missing, "was not found"),
            "nonexistent path in backticks": ("Does `%s` hold the answer here?" % missing, "was not found"),
            "good path then a missing one": ("Does %s or %s hold it?" % (real, missing), "was not found"),
            "a line suffix on a missing file": ("Is %s:12 the line to fix?" % missing, "was not found"),
            "a route is refused too": ("Serve /api/v1/users from cache?", "was not found"),
            "tilde path": ("Is ~/notes/plan.md the sheet to run?", "does not resolve"),
            "variable path": ("Is $PRIVATE/plan.md the sheet to run?", "does not resolve"),
            "braced variable path": ("Is ${PRIVATE}/plan.md the sheet to run?", "does not resolve"),
            "variable path in curly quotes": ("Is \u201c$PRIVATE/plan.md\u201d the sheet?", "does not resolve"),
        }
        for label, (text, reason) in bad.items():
            with self.subTest(label):
                proc = self.cli("add", "--token", "tok", "--file", "-", input=json.dumps(question(text=text)), expect=EXIT_BAD)
                self.assertEqual(self.names("open"), [])
                self.assertIn(reason, proc.stderr)
        good = {
            "existing path mid-sentence": "Does %s hold the answer, or is it stale?" % real,
            "existing path then a comma": "Is %s, the draft, ready?" % real,
            "existing path with a line suffix": "Is %s:12 the line to fix?" % real,
            "path in parentheses before the ?": "Is the sheet (%s)?" % real,
            "path with a space in backticks": "Is `%s` the sheet to run?" % spaced,
            "path in backticks before the ?": "Is the sheet `%s`?" % real,
            "slash command": "Run /clear before the next stretch?",
            "and/or": "Merge and/or hold this?",
            "a URL": "Is https://example.com/a/b the right link to use?",
        }
        for label, text in good.items():
            with self.subTest(label):
                self.add_q(question(text=text), "tok", 0)

    def test_add_wrong_token_refused(self):
        self.add_q(question(), "not-the-holder", EXIT_REFUSED)
        self.assertEqual(self.names("open"), [])
        self.add_q(question(), "tok", 0)  # control

    def test_add_while_reseating_refused(self):
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        self.add_q(question(), "tok", EXIT_REFUSED)
        self.assertEqual(self.names("open"), [])

    def test_add_two_in_same_microsecond_both_publish(self):
        # Both adds pick the same stamp and pid; the first nonce is the same too, so the second add's first name is
        # taken and it must retry with the next nonce.
        nonces = iter(["aaaaaaaa", "aaaaaaaa", "bbbbbbbb"])
        saved = inbox._utcnow, inbox._nonce, inbox._pid
        try:
            inbox._utcnow, inbox._nonce, inbox._pid = (lambda: 1700000000.0), (lambda: next(nonces)), (lambda: 4242)
            first = questions.add(self.records, "tok", question("One"))
            second = questions.add(self.records, "tok", question("Two"))
            self.assertEqual(next(nonces, "drained"), "drained")  # all three nonces were drawn: a retry happened
        finally:
            inbox._utcnow, inbox._nonce, inbox._pid = saved
        self.assertNotEqual(first, second)
        self.assertEqual(self.load(first)["question"]["header"], "One")
        self.assertEqual(self.load(second)["question"]["header"], "Two")
        self.assertTrue(first.endswith("-aaaaaaaa.json") and second.endswith("-bbbbbbbb.json"))

    def test_failed_write_leaves_nothing_in_open(self):
        saved = inbox._copy

        def dying(data, fh):
            fh.write(data[: len(data) // 2])
            raise OSError("disk full")

        inbox._copy = dying
        try:
            with self.assertRaises(OSError):
                questions.add(self.records, "tok", question())
        finally:
            inbox._copy = saved
        self.assertEqual(self.names("open"), [])
        self.assertEqual(self.names(".tmp"), [])
        questions.add(self.records, "tok", question())  # control: the same call without the fault publishes
        self.assertEqual(len(self.names("open")), 1)

    def test_add_reads_a_file_only_below_the_folder_or_the_records_root(self):
        outside = os.path.join(self.tmp, "q.json")
        with open(outside, "w") as fh:
            json.dump(question(), fh)
        link = os.path.join(self.records, "link.json")
        os.symlink(outside, link)
        for path in (outside, link):
            with self.subTest(path=path):
                proc = self.cli("add", "--token", "tok", "--file", path, expect=EXIT_BAD)
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
                self.assertIn("records folder or under the records root", proc.stderr)
        self.assertEqual(self.names("open"), [])
        inside = os.path.join(self.root, "q.json")  # control: under the records root, beside the folder
        shutil.copy(outside, inside)
        self.cli("add", "--token", "tok", "--file", inside, expect=0)
        self.assertEqual(len(self.names("open")), 1)

    def test_add_reads_no_file_from_a_folder_with_no_address(self):
        """Refused at the read, before the token is looked at, so nothing of the file is echoed or kept."""
        project = os.path.join(self.tmp, "project")
        os.makedirs(project)
        path = os.path.join(project, ".env")
        with open(path, "w") as fh:
            fh.write("KEY=1\n")
        proc = self.cli("add", "--token", "tok", "--file", path, records=project, expect=EXIT_BAD)
        self.assertIn("records folder or under the records root", proc.stderr)
        self.assertNotIn("KEY", proc.stderr)
        self.assertEqual(os.listdir(project), [".env"])

    def test_the_disk_step_names_stdin_first(self):
        """`--file -` never asks, where a write of the question file does on default permissions."""
        for blocking in (False, True):
            step = questions.how_steps(self.records, ["disk", "footer: seen 0m ago", "mode: auto (default)"], blocking)[0]
            self.assertIn("--file -", step)
            self.assertLess(step.index("--file -"), step.index("records root"))

    def test_add_takes_the_lock(self):
        proc, release = self.hold_lock(20)
        qfile = os.path.join(self.records, "q.json")  # `add --file` reads only below --dir or the records root
        with open(qfile, "w") as fh:
            json.dump(question(), fh)
        run = subprocess.Popen([sys.executable, CLI, "add", "--dir", self.records, "--token", "tok", "--file", qfile],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        time.sleep(1.0)
        self.assertIsNone(run.poll())  # waiting on the lock
        self.assertEqual(self.names("open"), [])
        release()
        run.communicate(timeout=30)
        self.assertEqual(run.returncode, 0)
        proc.wait()
        self.assertEqual(len(self.names("open")), 1)

    def test_add_warns_when_outside_root(self):
        other = os.path.join(self.tmp, "elsewhere", "effort")
        os.makedirs(other)
        address.set_state(other, "tok", 0, "online", name="o")
        proc = self.cli("add", "--token", "tok", "--file", "-", input=json.dumps(question()), records=other, expect=0)
        self.assertIn("footer: will NOT show this (the footer reads the records root %s)" % self.root, proc.stderr)

    def test_add_silent_inside_root(self):
        # Amended on purpose: `add` now prints its next step on stderr; inside the root it still
        # prints no footer warning, and every stderr line is a `->` step.
        proc = self.cli("add", "--token", "tok", "--file", "-", input=json.dumps(question()), expect=0)
        self.assertNotIn("footer: will NOT show", proc.stderr)
        self.assertTrue(proc.stderr.strip(), "the next step is printed")
        self.assertEqual([l for l in proc.stderr.splitlines() if not l.startswith("-> ")], [])

    def test_add_warns_with_no_records_root(self):
        os.unlink(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"))
        self.env["HOME"] = os.path.join(self.tmp, "nohome")
        os.makedirs(self.env["HOME"])
        proc = self.cli("add", "--token", "tok", "--file", "-", input=json.dumps(question()), expect=0)
        self.assertIn("no records root found", proc.stderr)


def pick_list():
    return dict(question(labels=("One", "Two", "Three")), multiSelect=True)


class PickListTests(QuestionsCase):
    def asked(self, q=None):
        return self.add_q(q or pick_list())

    def test_two_picks_store_choices_in_option_order_and_a_joined_choice(self):
        path = self.asked()
        out = self.cli("answer", path, "--token", "tok", "--choice", "Three", "--choice", "One", expect=0)
        answer = self.load(out.stdout.strip())["answer"]
        self.assertEqual(answer["choices"], ["One", "Three"])
        self.assertEqual(answer["choice"], "One, Three")
        self.assertIs(answer["other"], False)

    def test_one_pick_on_a_pick_list_still_stores_choices(self):
        out = self.cli("answer", self.asked(), "--token", "tok", "--choice", "Two", expect=0)
        answer = self.load(out.stdout.strip())["answer"]
        self.assertEqual((answer["choice"], answer["choices"]), ("Two", ["Two"]))

    def test_refused_picks(self):
        path = self.asked()
        for label, args in {"duplicate": ["--choice", "One", "--choice", "One"],
                            "unknown": ["--choice", "One", "--choice", "Nine"],
                            "other": ["--choice", "One", "--other"]}.items():
            with self.subTest(label):
                self.cli("answer", path, "--token", "tok", *args, expect=EXIT_BAD)
                self.assertEqual(self.names("answered"), [])
        self.cli("answer", path, "--token", "tok", "--choice", "One", "--choice", "Two", expect=0)  # control

    def test_empty_and_blank_picks_refused(self):
        path = self.asked()
        with self.assertRaises(questions.BadInput):
            questions.answer(self.records, path, "tok", [])
        self.cli("answer", path, "--token", "tok", "--choice", " ", expect=EXIT_BAD)
        self.assertEqual(self.names("answered"), [])

    def test_none_records_an_empty_pick(self):
        out = self.cli("answer", self.asked(), "--token", "tok", "--none", "--notes", "none fit", expect=0)
        answer = self.load(out.stdout.strip())["answer"]
        self.assertEqual((answer["choice"], answer["choices"]), (questions.NONE_PICKED, []))
        self.assertEqual((answer["notes"], answer["other"]), ("none fit", False))
        self.assertIn(questions.NONE_PICKED, self.cli("list", expect=0).stdout)

    def test_none_refused_off_a_pick_list_and_with_other_flags(self):
        single = self.add_q(question())
        proc = self.cli("answer", single, "--token", "tok", "--none", expect=EXIT_BAD)
        self.assertEqual(len(proc.stderr.splitlines()), 1)
        path = self.asked()
        for label, args in {"with choice": ["--none", "--choice", "One"], "with other": ["--none", "--other"],
                            "neither": []}.items():
            with self.subTest(label):
                proc = self.cli("answer", path, "--token", "tok", *args, expect=EXIT_BAD)
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertEqual(self.names("answered"), [])
        with self.assertRaises(questions.BadInput):
            questions.answer(self.records, path, "tok", ["One"], none=True)
        self.cli("answer", path, "--token", "tok", "--none", expect=0)  # control

    def test_typed_text_goes_in_notes(self):
        out = self.cli("answer", self.asked(), "--token", "tok", "--choice", "One", "--notes", "and also the typo",
                       expect=0)
        self.assertEqual(self.load(out.stdout.strip())["answer"]["notes"], "and also the typo")

    def test_single_select_with_two_choices_refused(self):
        path = self.add_q(question())
        self.cli("answer", path, "--token", "tok", "--choice", "B", "--choice", "A (Recommended)", expect=EXIT_BAD)
        self.assertEqual(self.names("answered"), [])
        out = self.cli("answer", path, "--token", "tok", "--choice", "B", expect=0)  # control
        self.assertNotIn("choices", self.load(out.stdout.strip())["answer"])

    def test_acted_and_list_work_on_a_pick_list_answer(self):
        path = self.asked()
        self.cli("answer", path, "--token", "tok", "--choice", "One", "--choice", "Two", expect=0)
        listing = self.cli("list", expect=0).stdout
        self.assertIn("One, Two", listing)
        self.assertEqual(len(questions.list_answered(self.records)), 1)
        self.cli("acted", path, "--token", "tok", expect=0)
        self.assertEqual(len(self.names("acted")), 1)


class MoveTests(QuestionsCase):
    def asked(self, q=None):
        return self.add_q(q or question())

    def test_answer_moves_to_answered_with_epoch_and_name(self):
        path = self.asked()
        out = self.cli("answer", os.path.basename(path), "--token", "tok", "--choice", "B", "--notes", "go",
                       expect=0).stdout.strip()
        self.assertEqual(self.names("open"), [])
        self.assertEqual(out, os.path.join(self.records, "questions", "answered", os.path.basename(path)))
        answer = self.load(out)["answer"]
        self.assertEqual((answer["choice"], answer["notes"], answer["epoch"], answer["session_name"]),
                         ("B", "go", 1, "orch-01"))
        self.assertEqual(self.names(".tmp"), [])

    def test_answer_by_path_and_by_bare_id(self):
        a, b = self.asked(question("One")), self.asked(question("Two"))
        self.cli("answer", a, "--token", "tok", "--choice", "B", expect=0)
        self.cli("answer", os.path.basename(b)[:-len(".json")], "--token", "tok", "--choice", "B", expect=0)
        self.assertEqual(len(self.names("answered")), 2)

    def test_answer_unknown_label_is_bad_input(self):
        path = self.asked()
        self.cli("answer", path, "--token", "tok", "--choice", "C", expect=EXIT_BAD)
        self.assertEqual(self.names("answered"), [])
        self.cli("answer", path, "--token", "tok", "--choice", "B", expect=0)  # control: a real label

    def test_answer_other_takes_free_text(self):
        path = self.asked()
        out = self.cli("answer", path, "--token", "tok", "--choice", "something else", "--other", expect=0)
        data = self.load(out.stdout.strip())
        self.assertEqual((data["answer"]["choice"], data["answer"]["other"]), ("something else", True))

    def test_answer_wrong_token_refused_and_stays_open(self):
        path = self.asked()
        self.cli("answer", path, "--token", "nobody", "--choice", "B", expect=EXIT_REFUSED)
        self.assertEqual(len(self.names("open")), 1)
        self.assertEqual(self.names("answered"), [])

    def test_answer_while_reseating_refused(self):
        path = self.asked()
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        proc = self.cli("answer", path, "--token", "tok", "--choice", "B", expect=EXIT_REFUSED)
        self.assertIn("reseating", proc.stderr)
        self.assertEqual(len(self.names("open")), 1)
        # a successor online: the old pane's token is stale, the question is still open
        self.online("tok2", epoch=1, name="orch-02")
        self.cli("answer", path, "--token", "tok", "--choice", "B", expect=EXIT_REFUSED)
        self.assertEqual(len(self.names("open")), 1)
        self.cli("answer", path, "--token", "tok2", "--choice", "B", expect=0)  # control: the new holder can

    def test_answer_twice_interleaved(self):
        path = self.asked()
        proc, release = self.hold_lock(20)
        runs = [subprocess.Popen([sys.executable, CLI, "answer", path, "--dir", self.records, "--token", "tok",
                                  "--choice", choice], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 env=self.env) for choice in ("A (Recommended)", "B")]
        time.sleep(1.0)
        # Both are waiting on the lock: neither has moved the question while it is held.
        self.assertEqual([r.poll() for r in runs], [None, None])
        self.assertEqual(len(self.names("open")), 1)
        self.assertEqual(self.names("answered"), [])
        release()
        outs = []
        for r in runs:
            out, err = r.communicate(timeout=30)
            outs.append((r.returncode, out, err))
        proc.wait()
        self.assertEqual(sorted(o[0] for o in outs), [0, EXIT_REFUSED], outs)
        winner = [o for o in outs if o[0] == 0][0]
        data = self.load(winner[1].strip())
        self.assertEqual(self.names("open"), [])
        self.assertEqual(len(self.names("answered")), 1)
        self.assertIn(data["answer"]["choice"], ("A (Recommended)", "B"))

    def test_acted_moves_answered_to_acted(self):
        path = self.asked()
        self.cli("acted", path, "--token", "tok", expect=EXIT_REFUSED)  # not answered yet
        self.cli("answer", path, "--token", "tok", "--choice", "B", expect=0)
        out = self.cli("acted", path, "--token", "tok", expect=0).stdout.strip()
        self.assertEqual(self.names("answered"), [])
        self.assertIn("acted_at", self.load(out))

    def test_list_shows_answered_not_acted(self):
        a = self.asked(question("One"))
        self.asked(question("Two"))
        self.cli("answer", a, "--token", "tok", "--choice", "B", expect=0)
        out = self.cli("list", expect=0).stdout.splitlines()
        self.assertTrue(out[0].startswith("answered "), out)
        self.assertIn(" One B", out[0])
        self.assertTrue(out[1].startswith("open ") and " Two " in out[1], out)
        self.cli("acted", a, "--token", "tok", expect=0)
        self.assertFalse([l for l in self.cli("list", expect=0).stdout.splitlines() if l.startswith("answered")])

    def test_list_count_prints_one_integer_of_open_names(self):
        self.assertEqual(self.cli("list", "--count", expect=0).stdout, "0\n")  # control: an empty folder is 0
        a = self.asked(question("One"))
        self.asked(question("Two"))
        self.assertEqual(self.cli("list", "--count", expect=0).stdout, "2\n")
        self.cli("answer", a, "--token", "tok", "--choice", "B", expect=0)  # answered is not open
        self.assertEqual(self.cli("list", "--count", expect=0).stdout, "1\n")

    def test_unreadable_question_file_counts_as_open(self):
        d = os.path.join(self.records, "questions", "open")
        os.makedirs(d)
        with open(os.path.join(d, "q-20261122T000001.000001Z-1-00000001.json"), "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.cli("list", "--count", expect=0).stdout, "1\n")

    def test_list_count_ignores_a_context_line_that_starts_with_open(self):
        self.add_q(question("One"), "tok", 0, "--context", "line\nopen /x y 1s")
        self.assertEqual(self.cli("list", "--count", expect=0).stdout, "1\n")

    def test_list_count_takes_no_lock_and_creates_nothing(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        self.assertEqual(self.cli("list", "--count", records=empty, expect=0).stdout, "0\n")
        self.assertEqual(os.listdir(empty), [])

    def test_list_count_needs_dir(self):
        proc = subprocess.run([sys.executable, CLI, "list", "--count"], capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, EXIT_BAD)

    def test_list_prints_context_and_oldest_first(self):
        self.add_q(question("First"), "tok", 0, "--context", "unblocks the merge")
        time.sleep(0.01)
        self.add_q(question("Second"))
        lines = self.cli("list", expect=0).stdout.splitlines()
        self.assertTrue(" First " in lines[0] and lines[1] == "  context: unblocks the merge", lines)
        self.assertIn(" Second ", lines[2])

    def test_withdraw_needs_holder(self):
        path = self.asked()
        self.cli("withdraw", path, "--reason", "no longer needed", "--token", "nobody", expect=EXIT_REFUSED)
        self.assertEqual(len(self.names("open")), 1)
        out = self.cli("withdraw", path, "--reason", "no longer needed", "--token", "tok", expect=0).stdout.strip()
        withdrawn = self.load(out)["withdrawn"]
        self.assertEqual((withdrawn["reason"], withdrawn["orphan"]), ("no longer needed", False))

    def test_withdraw_answered_refused(self):
        path = self.asked()
        self.cli("answer", path, "--token", "tok", "--choice", "B", expect=0)
        proc = self.cli("withdraw", path, "--reason", "x", "--token", "tok", expect=EXIT_REFUSED)
        self.assertIn("answered", proc.stderr)
        self.assertEqual(len(self.names("answered")), 1)

    def test_withdraw_reason_required(self):
        path = self.asked()
        self.cli("withdraw", path, "--reason", " ", "--token", "tok", expect=EXIT_BAD)
        self.assertEqual(len(self.names("open")), 1)

    def test_orphan_withdraw_allowed_while_online(self):
        path = self.asked()
        out = self.cli("withdraw", path, "--reason", "partner: that session is gone", "--orphan",
                       expect=0).stdout.strip()
        withdrawn = self.load(out)["withdrawn"]
        self.assertEqual((withdrawn["orphan"], withdrawn["reason"]), (True, "partner: that session is gone"))
        self.assertEqual(self.names("open"), [])

    def test_orphan_withdraw_allowed_reseating_and_with_no_address(self):
        a = self.asked(question("One"))
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        self.cli("withdraw", a, "--reason", "partner: gone", "--orphan", expect=0)
        # no address file at all
        b = os.path.join(self.root, "ghost")
        os.makedirs(os.path.join(b, "questions", "open"))
        name = "q-20261122T000000.000001Z-1-aaaaaaaa.json"
        with open(os.path.join(b, "questions", "open", name), "w") as fh:
            json.dump({"id": name[:-5], "created": "2026-11-22T00:00:00Z", "question": question()}, fh)
        self.cli("withdraw", name, "--reason", "partner: gone", "--orphan", records=b, expect=0)
        self.assertTrue(os.path.exists(os.path.join(b, "questions", "withdrawn", name)))

    def test_orphan_rows_listed_until_acted(self):
        path = self.asked(question("Taken"))
        self.cli("withdraw", path, "--reason", "partner: gone", "--orphan", expect=0)
        out = self.cli("list", expect=0).stdout
        self.assertIn("orphan-withdrawn ", out)
        self.assertIn("Taken partner: gone", out)
        self.cli("acted", path, "--token", "tok", expect=0)  # the holder acknowledges
        self.assertNotIn("orphan-withdrawn", self.cli("list", expect=0).stdout)
        self.assertEqual(len(self.names("acted")), 1)
        # a withdrawal the holder made itself is not listed and has nothing to acknowledge
        mine = self.asked(question("Mine"))
        self.cli("withdraw", mine, "--reason", "done", "--token", "tok", expect=0)
        self.assertNotIn("orphan-withdrawn", self.cli("list", expect=0).stdout)
        self.cli("acted", mine, "--token", "tok", expect=EXIT_REFUSED)

    def test_orphan_takes_the_lock(self):
        path = self.asked()
        proc, release = self.hold_lock(20)
        run = subprocess.Popen([sys.executable, CLI, "withdraw", path, "--dir", self.records, "--reason", "partner: x",
                                "--orphan"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        time.sleep(1.0)
        self.assertIsNone(run.poll())
        self.assertEqual(len(self.names("open")), 1)
        release()
        run.communicate(timeout=30)
        self.assertEqual(run.returncode, 0)
        proc.wait()
        self.assertEqual(self.names("open"), [])

    def test_notified_once(self):
        path = self.asked()
        self.cli("notified", path, "--token", "tok", expect=0)
        first = self.load(path)["notified_at"]
        self.assertTrue(first)
        proc = self.cli("notified", path, "--token", "tok", expect=EXIT_REFUSED)
        self.assertIn("already notified", proc.stderr)
        self.assertEqual(self.load(path)["notified_at"], first)
        self.cli("notified", self.asked(question("Other")), "--token", "nobody", expect=EXIT_REFUSED)

    def test_crash_between_publish_and_unlink_is_repaired(self):
        path = self.asked()
        name = os.path.basename(path)

        def crash():
            raise RuntimeError("stopped between publish and unlink")

        saved = questions._after_publish
        questions._after_publish = crash
        try:
            with self.assertRaises(RuntimeError):
                questions.answer(self.records, name, "tok", "B")
        finally:
            questions._after_publish = saved
        # The id is in both folders: a status line would count it for ever.
        self.assertEqual((self.names("open"), self.names("answered")), ([name], [name]))
        rows = questions.list_open(self.records)  # the next list repairs
        self.assertEqual(rows, [])
        self.assertEqual((self.names("open"), self.names("answered")), ([], [name]))
        # a second answer is refused cleanly, never a FileExistsError
        self.cli("answer", name, "--token", "tok", "--choice", "B", expect=EXIT_REFUSED)
        # the same for answered + acted
        questions._after_publish = crash
        try:
            with self.assertRaises(RuntimeError):
                questions.acted(self.records, name, "tok")
        finally:
            questions._after_publish = saved
        self.assertEqual((self.names("answered"), self.names("acted")), ([name], [name]))
        self.cli("list", expect=0)
        self.assertEqual((self.names("answered"), self.names("acted")), ([], [name]))
        # and for open + withdrawn
        other = self.asked(question("Third"))
        questions._after_publish = crash
        try:
            with self.assertRaises(RuntimeError):
                questions.withdraw(self.records, other, "x", token="tok")
        finally:
            questions._after_publish = saved
        self.assertEqual(len(self.names("open")), 1)
        self.cli("list", expect=0)
        self.assertEqual(self.names("open"), [])

    def test_a_taken_target_is_refused_not_overwritten(self):
        # Under the lock, after the repair, a taken target cannot happen; if it ever does, the mover refuses.
        from unittest import mock
        path = self.asked()
        with mock.patch.object(inbox, "publish_data", side_effect=FileExistsError(17, "exists")):
            with self.assertRaises(questions.Refused):
                questions.answer(self.records, path, "tok", "B")
        self.assertEqual(len(self.names("open")), 1)
        questions.answer(self.records, path, "tok", "B")  # control: without the fault it moves

    def test_a_mover_repairs_before_it_moves(self):
        path = self.asked()
        name = os.path.basename(path)
        os.makedirs(os.path.join(self.records, "questions", "answered"), exist_ok=True)
        shutil.copy(path, os.path.join(self.records, "questions", "answered", name))
        # open/<id> and answered/<id> both exist; an `answer` must refuse cleanly (the later state wins), not crash
        self.cli("answer", name, "--token", "tok", "--choice", "B", expect=EXIT_REFUSED)
        self.assertEqual(self.names("open"), [])


class ListAllTests(QuestionsCase):
    def test_list_all_rows(self):
        self.add_q(question("One"))
        # a second domain whose address is absent, with one open question
        ghost = os.path.join(self.root, "ghost")
        os.makedirs(os.path.join(ghost, "questions", "open"))
        name = "q-20260101T000000.000001Z-1-aaaaaaaa.json"
        with open(os.path.join(ghost, "questions", "open", name), "w") as fh:
            fh.write("{}")
        # a third domain with nothing open: not listed
        os.makedirs(os.path.join(self.root, "quiet", "questions", "open"))
        out = self.cli("list", "--all", expect=0).stdout.splitlines()
        self.assertEqual(len(out), 2, out)
        effort = [l for l in out if l.startswith("domain effort ")][0]
        self.assertIn("name=orch-01 state=online open=1", effort)
        ghostrow = [l for l in out if l.startswith("domain ghost ")][0]
        self.assertIn("name=none state=none open=1", ghostrow)
        self.assertNotIn("oldest=?", ghostrow)  # the age comes from the file name, not from opening the file
        self.assertFalse([l for l in out if "quiet" in l])


class ModeTests(QuestionsCase):
    """`orch-questions mode`: read, set and toggle the ask mode under the address fence."""

    def mode_path(self):
        return os.path.join(self.records, "ask-mode")

    def policy(self, text):
        with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"), "a") as fh:
            fh.write(text)

    def write_mode(self, text):
        with open(self.mode_path(), "w") as fh:
            fh.write(text)

    def read_mode(self):
        with open(self.mode_path()) as fh:
            return fh.read()

    def set_cli(self, mode, token="tok", expect=0):
        return self.cli("mode", "--token", token, "--set", mode, expect=expect)

    def toggle_cli(self, token="tok", expect=0):
        return self.cli("mode", "--token", token, "--toggle", expect=expect)

    def test_mode_get_prints_source(self):
        self.assertEqual(self.cli("mode", expect=0).stdout, "mode: auto (default)\n")
        self.policy("- ask-mode: footer\n")
        self.assertEqual(self.cli("mode", expect=0).stdout, "mode: footer (policy)\n")
        self.write_mode("form\n")
        self.assertEqual(self.cli("mode", expect=0).stdout, "mode: form (file)\n")

    def test_mode_set_writes_file(self):
        proc = self.set_cli("footer")
        self.assertEqual(proc.stdout, "mode: footer (file)\n")
        self.assertEqual(self.read_mode(), "footer\n")
        self.assertEqual(self.cli("mode", expect=0).stdout, "mode: footer (file)\n")  # a read sees it

    def test_mode_set_over_a_directory_is_bad_input_naming_the_path(self):
        os.mkdir(self.mode_path())
        proc = self.set_cli("footer", expect=EXIT_BAD)
        self.assertIn(self.mode_path(), proc.stderr)
        self.assertTrue(os.path.isdir(self.mode_path()))
        self.assertEqual(os.listdir(self.records).count("ask-mode"), 1)
        self.assertEqual([n for n in os.listdir(self.records) if ".tmp." in n], [])

    def test_mode_set_unknown_bad_input(self):
        proc = self.set_cli("loud", expect=EXIT_BAD)
        self.assertFalse(os.path.exists(self.mode_path()))
        self.assertIn("auto", proc.stderr)
        self.assertIn("footer", proc.stderr)
        self.assertIn("form", proc.stderr)

    def test_mode_toggle_auto_to_footer(self):
        self.assertEqual(self.toggle_cli().stdout, "mode: footer (file)\n")

    def test_mode_toggle_footer_to_auto(self):
        self.write_mode("footer")
        self.assertEqual(self.toggle_cli().stdout, "mode: auto (file)\n")

    def test_mode_toggle_form_to_auto(self):
        self.write_mode("form")
        self.assertEqual(self.toggle_cli().stdout, "mode: auto (file)\n")

    def test_mode_toggle_unknown_to_auto(self):
        self.write_mode("loud")
        self.assertEqual(self.toggle_cli().stdout, "mode: auto (file)\n")

    def test_mode_toggle_from_policy_value(self):
        self.policy("- ask-mode: footer\n")
        self.assertEqual(self.toggle_cli().stdout, "mode: auto (file)\n")
        self.assertEqual(self.read_mode(), "auto\n")

    def test_mode_two_toggles_return_to_auto(self):
        self.toggle_cli()
        self.toggle_cli()
        self.assertEqual(self.cli("mode", expect=0).stdout, "mode: auto (file)\n")

    def test_mode_set_wrong_token_refused_names_holder(self):
        proc = self.set_cli("footer", token="not-the-holder", expect=EXIT_REFUSED)
        self.assertFalse(os.path.exists(self.mode_path()))
        self.assertIn("orch-01", proc.stderr)
        self.assertIn("online", proc.stderr)

    def test_mode_toggle_wrong_token_refused(self):
        self.toggle_cli(token="not-the-holder", expect=EXIT_REFUSED)
        self.assertFalse(os.path.exists(self.mode_path()))

    def test_mode_set_no_token_is_exit_2_one_line(self):
        proc = self.cli("mode", "--set", "footer", expect=EXIT_BAD)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("--token", proc.stderr)
        proc = self.cli("mode", "--toggle", expect=EXIT_BAD)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertFalse(os.path.exists(self.mode_path()))

    def test_mode_no_address_refused(self):
        other = os.path.join(self.root, "empty")
        os.makedirs(other)
        proc = self.cli("mode", "--token", "tok", "--set", "form", records=other, expect=EXIT_REFUSED)
        self.assertIn("no address", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(other, "ask-mode")))

    def test_mode_corrupt_address_is_bad_input(self):
        with open(address.address_path(self.records), "w") as fh:
            fh.write("state: online\n")  # line 1 must be the session name
        self.set_cli("form", expect=EXIT_BAD)
        self.assertFalse(os.path.exists(self.mode_path()))

    def test_mode_set_while_reseating_refused(self):
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=5)
        proc = self.set_cli("form", expect=EXIT_REFUSED)
        self.assertIn("reseating", proc.stderr)
        self.assertFalse(os.path.exists(self.mode_path()))

    def test_mode_set_directory_is_bad_input(self):
        os.makedirs(self.mode_path())
        self.set_cli("form", expect=EXIT_BAD)
        self.assertEqual([n for n in os.listdir(self.records) if "tmp" in n], [])  # no temp left

    def test_mode_write_is_atomic(self):
        self.write_mode("footer\n")
        real = os.replace

        def boom(src, dst):
            raise OSError("disk full")

        os.replace = boom
        try:
            with self.assertRaises(OSError):
                questions.set_mode(self.records, "tok", "form")
        finally:
            os.replace = real
        self.assertEqual(self.read_mode(), "footer\n")
        self.assertEqual([n for n in os.listdir(self.records) if "tmp" in n], [])

    def test_mode_toggle_reads_and_writes_under_one_lock(self):
        # A holder of the lock blocks a toggle; the toggle lands only after release (the read is inside the lock).
        proc, release = self.hold_lock(30)
        try:
            blocked = subprocess.Popen([sys.executable, CLI, "mode", "--dir", self.records, "--token", "tok",
                                        "--toggle"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            time.sleep(0.5)
            self.assertIsNone(blocked.poll())
            self.assertFalse(os.path.exists(self.mode_path()))
        finally:
            release()
            proc.wait()
        blocked.communicate(timeout=30)
        self.assertEqual(blocked.returncode, 0)
        self.assertEqual(self.read_mode(), "footer\n")


class HowTests(QuestionsCase):
    def stamp(self, age):
        path = os.path.join(self.records, "footer-seen")
        open(path, "w").close()
        os.utime(path, (time.time() - age, time.time() - age))

    def how(self, seats, *extra):
        return self.cli("how", "--live-seats", str(seats), *extra, expect=0).stdout.splitlines()

    def test_how_no_seats_form(self):
        self.stamp(5)
        self.assertEqual(self.how(0)[0], "form")
        self.assertEqual(self.how(0, "--blocking")[0], "form")

    def test_how_seats_disk(self):
        self.stamp(5)
        self.assertEqual(self.how(2)[0], "disk")

    def test_how_seats_blocking_notify(self):
        self.stamp(5)
        self.assertEqual(self.how(2, "--blocking")[0], "disk+notify")

    def test_how_seats_footer_not_seen_notify(self):
        self.assertEqual(self.how(2)[0], "disk+notify")  # no stamp at all
        self.stamp(7 * 3600)
        self.assertEqual(self.how(2)[0], "disk+notify")

    def test_how_footer_line_seen_age(self):
        self.stamp(8)
        line = self.how(1)[1]
        self.assertRegex(line, r"^footer: seen \d+s ago$")

    def test_how_footer_line_old_stamp(self):
        self.stamp(7 * 3600 + 60)
        self.assertEqual(self.how(1)[1], "footer: not seen (last 7h ago)")

    def test_how_footer_line_no_stamp(self):
        self.assertEqual(self.how(1)[1], "footer: not seen (no stamp yet)")

    def test_how_window_is_six_hours(self):
        self.stamp(5 * 3600 + 3000)
        self.assertTrue(self.how(1)[1].startswith("footer: seen"))
        self.stamp(6 * 3600 + 60)
        self.assertTrue(self.how(1)[1].startswith("footer: not seen"))

    def test_how_requires_live_seats(self):
        self.cli("how", expect=EXIT_BAD)


class HowModeTests(QuestionsCase):
    """`how` by the partner's mode. The table in the plan is the test list (one row per case)."""

    def stamp(self, age):
        path = os.path.join(self.records, "footer-seen")
        open(path, "w").close()
        os.utime(path, (time.time() - age, time.time() - age))

    def set_mode_file(self, mode):
        path = os.path.join(self.records, "ask-mode")
        if mode is None:
            if os.path.exists(path):
                os.unlink(path)
        else:
            with open(path, "w") as fh:
                fh.write(mode + "\n")

    def how(self, seats, *extra, records=None):
        return self.cli("how", "--live-seats", str(seats), *extra, records=records, expect=0).stdout.splitlines()

    def run_case(self, mode, seats, seen, blocking):
        self.set_mode_file("loud" if mode == "?" else mode)
        if seen:
            self.stamp(5)
        else:
            self.set_stamp_absent()
        return self.how(seats, *(("--blocking",) if blocking else ()))

    def set_stamp_absent(self):
        path = os.path.join(self.records, "footer-seen")
        if os.path.exists(path):
            os.unlink(path)

    # (mode, seats > 0, footer seen, blocking) -> line 1; None in a slot means both values give the same answer
    TABLE = [
        ("auto", False, None, None, "form"),
        ("?", False, None, None, "form"),
        ("auto", True, True, False, "disk"),
        ("?", True, True, False, "disk"),
        ("auto", True, True, True, "disk+notify"),
        ("?", True, True, True, "disk+notify"),
        ("auto", True, False, None, "disk+notify"),
        ("?", True, False, None, "disk+notify"),
        ("footer", False, False, None, "form"),
        ("footer", False, True, False, "disk"),
        ("footer", False, True, True, "disk+notify"),
        ("footer", True, True, False, "disk"),
        ("footer", True, True, True, "disk+notify"),
        ("footer", True, False, None, "disk+notify"),
        ("form", False, None, None, "form"),
        ("form", True, None, None, "form"),
    ]

    def test_how_table(self):
        for mode, live, seen, blocking, want in self.TABLE:
            for seen_v in ((True, False) if seen is None else (seen,)):
                for blocking_v in ((False, True) if blocking is None else (blocking,)):
                    with self.subTest(mode=mode, live=live, seen=seen_v, blocking=blocking_v):
                        lines = self.run_case(mode, 2 if live else 0, seen_v, blocking_v)
                        self.assertEqual(lines[0], want)

    def test_how_never_form_with_seats(self):
        for mode in ("auto", "?", "footer"):
            for seen in (True, False):
                for blocking in (False, True):
                    with self.subTest(mode=mode, seen=seen, blocking=blocking):
                        self.assertNotEqual(self.run_case(mode, 1, seen, blocking)[0], "form")

    def test_how_form_mode_is_form_with_seats(self):  # the inverse
        for seen in (True, False):
            for blocking in (False, True):
                with self.subTest(seen=seen, blocking=blocking):
                    self.assertEqual(self.run_case("form", 3, seen, blocking)[0], "form")

    def test_how_three_lines_from_a_file(self):
        lines = self.run_case("footer", 2, True, False)
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "disk")
        self.assertRegex(lines[1], r"^footer: seen \d+s ago$")
        self.assertEqual(lines[2], "mode: footer (file)")

    def test_how_three_lines_from_the_policy(self):
        self.set_mode_file(None)
        with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"), "a") as fh:
            fh.write("- ask-mode: footer\n")
        self.stamp(5)
        lines = self.how(2)
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "disk")
        self.assertEqual(lines[2], "mode: footer (policy)")

    def test_how_three_lines_from_the_default(self):
        self.set_mode_file(None)
        lines = self.how(0)
        self.assertEqual(lines, ["form", "footer: not seen (no stamp yet)", "mode: auto (default)"])

    def test_how_unknown_mode_line(self):
        lines = self.run_case("?", 0, False, False)
        self.assertEqual(lines[2], "mode: ? (file)")

    def test_how_form_mode_names_the_watch_gap_with_seats(self):
        self.assertEqual(self.run_case("form", 2, True, False)[2], "mode: form (file) (watch gap: seats are running)")
        self.assertEqual(self.run_case("form", 0, True, False)[2], "mode: form (file)")

    def test_how_footer_mode_no_seats_footer_missing_says_so(self):
        lines = self.run_case("footer", 0, False, False)
        self.assertEqual(lines[0], "form")
        self.assertEqual(lines[2], "mode: footer (file) (footer not showing: form)")

    def test_how_follows_a_switch_at_the_next_ask(self):
        self.stamp(5)
        self.assertEqual(self.how(0)[0], "form")  # default auto, no seats
        self.cli("mode", "--token", "tok", "--set", "footer", expect=0)
        self.assertEqual(self.how(0)[0], "disk")
        self.cli("mode", "--token", "tok", "--toggle", expect=0)
        self.assertEqual(self.how(0)[0], "form")

    # The footer and `how` read the mode through the one resolver.

    def patched(self, argv, stdin=""):
        code = ("import runpy, sys\nsys.path.insert(0, %r)\nfrom orchlib import questioncount\n"
                "questioncount.ask_mode = lambda *a, **k: ('form', 'file')\n"
                "sys.argv = [%r] + %r\nrunpy.run_path(%r, run_name='__main__')\n" % (LIB, CLI, argv, CLI))
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=self.env,
                              input=stdin, timeout=60)

    def test_sentinel_patching_the_resolver_changes_footer_and_how(self):
        self.online("tok", session="s1")
        self.set_mode_file("footer")
        self.stamp(5)
        payload = json.dumps({"session_id": "s1"})
        real_how = self.cli("how", "--live-seats", "1", expect=0).stdout.splitlines()
        real_count = subprocess.run([sys.executable, CLI, "count"], capture_output=True, text=True, env=self.env,
                                    input=payload, timeout=60).stdout
        self.assertEqual(real_how[2], "mode: footer (file)")
        self.assertIn("ask:footer (/orch-ask-mode)", real_count)  # control: unpatched, the file's value shows
        fake_how = self.patched(["how", "--dir", self.records, "--live-seats", "1"]).stdout.splitlines()
        fake_count = self.patched(["count"], stdin=payload).stdout
        self.assertEqual(fake_how[2], "mode: form (file) (watch gap: seats are running)")
        self.assertIn("ask:form (/orch-ask-mode)", fake_count)

    def test_how_and_footer_agree(self):
        from orchlib import questioncount
        self.online("tok", session="s1")
        self.stamp(5)
        cases = [(None, None, "auto"), ("footer", None, "footer"), ("form", None, "form"), ("Footer\n", None, "footer"),
                 ("loud", None, "?"), ("", None, "?"), (None, "- ask-mode: form\n", "form"),
                 ("auto", "- ask-mode: form\n", "auto"), (None, "- ask-mode: `form`\n", "?")]
        base = "- records-root: %s\n" % self.root
        for file_text, policy, want in cases:
            with self.subTest(file=file_text, policy=policy):
                if file_text is None:
                    self.set_mode_file(None)
                else:
                    with open(os.path.join(self.records, "ask-mode"), "w") as fh:
                        fh.write(file_text)
                with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"), "w") as fh:
                    fh.write(base + (policy or ""))
                row = questioncount.segment(self.env, {"session_id": "s1"})
                self.assertIn("ask:%s (/orch-ask-mode)" % want, row)
                line3 = self.how(1)[2]
                self.assertTrue(line3.startswith("mode: %s (" % want), line3)

    def test_how_and_footer_agree_with_two_domains_for_one_session(self):
        from orchlib import questioncount
        other = os.path.join(self.root, "older")
        os.makedirs(other)
        address.set_state(other, "tok2", 0, "online", name="orch-02", session="s1", now=1000)
        address.set_state(self.records, "tok", 1, "online", name="orch-01", session="s1", now=2000)
        with open(os.path.join(self.records, "ask-mode"), "w") as fh:
            fh.write("form\n")
        with open(os.path.join(other, "ask-mode"), "w") as fh:
            fh.write("footer\n")
        row = questioncount.segment(self.env, {"session_id": "s1"})
        self.assertIn("ask:form (/orch-ask-mode)", row)  # the newest `since` is here: self.records
        self.assertTrue(self.how(1)[2].startswith("mode: form ("))


class MalformedFileTests(QuestionsCase):
    """A hand-edited or truncated open file (review findings): bad input and a working list, never a traceback."""

    def plant(self, path, data):
        with open(path, "w") as fh:
            json.dump(data, fh)

    def test_answer_on_a_file_without_options_is_bad_input(self):
        path = self.add_q()
        self.cli("answer", path, "--token", "tok", "--choice", "B", expect=0)  # control: a well-formed file answers
        for label, data in (("empty object", {}), ("null question", {"question": None})):
            with self.subTest(label):
                path = self.add_q()
                self.plant(path, data)
                proc = self.cli("answer", path, "--token", "tok", "--choice", "B", expect=EXIT_BAD)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertTrue(os.path.exists(path))

    def test_list_survives_a_non_string_created(self):
        good = self.add_q()
        bad = self.add_q()
        data = self.load(bad)
        data["created"] = 5
        self.plant(bad, data)
        rows = questions.list_open(self.records)
        self.assertEqual(len(rows), 2)
        self.assertIn(os.path.abspath(good), [r["path"] for r in rows])

    def test_notified_write_failure_leaves_no_staged_file(self):
        path = self.add_q()
        saved = os.replace

        def failing(src, dst):
            raise OSError("disk full")

        questions.os.replace = failing
        try:
            with self.assertRaises(OSError):
                questions.mark_notified(self.records, os.path.basename(path), "tok")
        finally:
            questions.os.replace = saved
        self.assertEqual(self.names(".tmp"), [])
        self.assertIsNone(self.load(path).get("notified_at"))
        questions.mark_notified(self.records, os.path.basename(path), "tok")  # control: without the fault it marks
        self.assertTrue(self.load(path)["notified_at"])


class QuestionFileShapeTests(QuestionsCase):
    """A question file with no `id`, a field of the wrong shape, or an `id` that is not its name: read through one
    function, never a traceback, no row dropped, none shown as data it is not."""

    STEM = "q-20261122T000001.000001Z-1-00000001"

    def plant(self, folder, data, stem=None):
        d = os.path.join(self.records, "questions", folder)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, (stem or self.STEM) + ".json")
        with open(path, "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def rows(self):
        return bootrows.question_rows(self.records, time.time())

    Q = {"header": "h", "question": "?", "options": [{"label": "B", "description": "b"}]}

    def test_a_file_with_no_id_is_a_normal_row_in_each_folder(self):
        cases = (("open", {"question": self.Q, "created": "2026-11-22T00:00:00Z"}, "open", "open %s h "),
                 ("answered", {"question": self.Q, "answer": {"choice": "B"}}, "answered", "answered %s h B"),
                 ("withdrawn", {"question": self.Q, "withdrawn": {"reason": "dead", "orphan": True}},
                  "orphan-withdrawn", "orphan-withdrawn %s h dead"))
        for folder, data, kind, line in cases:
            with self.subTest(folder):
                path = self.plant(folder, data)
                found = self.rows()
                self.assertEqual([(k, folder_) for k, _, folder_ in found], [(kind, kind)])
                self.assertTrue(found[0][1][0].startswith(line % path), found)
                os.unlink(path)

    def test_a_wrong_shape_or_mismatched_id_is_an_unreadable_row_under_its_folder(self):
        cases = (("open", {"question": "text"}, "open"),
                 ("open", {"question": ["text"]}, "open"),
                 ("answered", {"question": self.Q, "answer": "B"}, "answered"),
                 ("withdrawn", {"question": self.Q, "withdrawn": "dead"}, "orphan-withdrawn"),
                 ("open", {"id": "q-other", "question": self.Q}, "open"),
                 ("open", {"id": 5, "question": self.Q}, "open"),
                 ("answered", {"id": "q-other", "question": self.Q, "answer": {"choice": "B"}}, "answered"),
                 ("withdrawn", {"id": "q-other", "question": self.Q, "withdrawn": {"reason": "x", "orphan": True}},
                  "orphan-withdrawn"))
        for folder, data, want in cases:
            with self.subTest(folder=folder, data=data):
                path = self.plant(folder, data)
                self.assertEqual(self.rows(), [("unreadable", ["unreadable %s" % path], want)])
                os.unlink(path)

    def test_a_holders_own_withdrawal_with_a_bad_id_stays_out(self):
        self.plant("withdrawn", {"id": "q-other", "question": self.Q, "withdrawn": {"reason": "x", "orphan": False}})
        self.assertEqual(self.rows(), [])
        self.plant("withdrawn", {"question": self.Q, "withdrawn": {"reason": "x", "orphan": False}}, "q-20261122T000002.000001Z-1-00000002")
        self.assertEqual(self.rows(), [])  # control: a well-formed own withdrawal is out too

    def test_a_null_field_reads_as_absent(self):
        path = self.plant("answered", {"question": self.Q, "answer": None})
        found = self.rows()
        self.assertEqual([k for k, _, _ in found], ["answered"])
        self.assertEqual(found[0][1], ["answered %s h ?" % path])

    def test_read_open_returns_a_mismatched_id_as_unreadable(self):
        self.plant("open", {"id": "q-other", "question": self.Q})
        (row,) = questions.read_open(self.records)
        self.assertTrue(row.get("unreadable"), row)
        self.assertEqual(row["id"], self.STEM)

    def test_list_over_every_planted_file_exits_0_and_count_counts_the_open_ones(self):
        self.plant("open", {"question": "text"})
        self.plant("open", {"question": self.Q}, "q-20261122T000002.000001Z-1-00000002")
        self.plant("answered", {"question": self.Q, "answer": "B"}, "q-20261122T000003.000001Z-1-00000003")
        self.plant("withdrawn", {"question": self.Q, "withdrawn": "dead"}, "q-20261122T000004.000001Z-1-00000004")
        proc = self.cli("list", expect=0)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(len([l for l in proc.stdout.splitlines() if l.startswith("unreadable ")]), 3, proc.stdout)
        self.assertEqual(self.cli("list", "--count", expect=0).stdout, "2\n")

    def test_acted_over_a_wrong_shape_withdrawn_file_is_one_line_exit_2(self):
        self.plant("withdrawn", {"question": self.Q, "withdrawn": "dead"})
        proc = self.cli("acted", self.STEM + ".json", "--token", "tok", expect=EXIT_BAD)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)


class NextStepCase(QuestionsCase):
    def stamp(self, age=5):
        path = os.path.join(self.records, "footer-seen")
        open(path, "w").close()
        os.utime(path, (time.time() - age, time.time() - age))

    def set_mode_file(self, mode):
        with open(os.path.join(self.records, "ask-mode"), "w") as fh:
            fh.write(mode + "\n")

    def steps(self, text):
        return [l for l in text.splitlines() if l.startswith("-> ")]


class HowNextStepTests(NextStepCase):
    """`how` prints its three lines on stdout, unchanged (the library's `how()`), and on stderr one `->` line for the
    way it chose plus one per note that applies. Everything after `add` is `add`'s to print."""

    def how(self, seats, *extra):
        return self.cli("how", "--live-seats", str(seats), *extra, expect=0)

    def test_stdout_is_still_the_three_library_lines(self):
        self.stamp(9000)  # seen 2h30m ago: the age prints `2h` throughout, so no second ticks between the calls
        proc = self.how(2)
        self.assertEqual(proc.stdout.splitlines(), questions.how(self.records, False, 2, env=self.env))
        self.assertTrue(self.steps(proc.stderr))  # control: the steps exist, on the other stream
        self.assertEqual(self.steps(proc.stdout), [])

    def test_form_step(self):
        self.stamp()
        steps = self.steps(self.how(0).stderr)
        self.assertEqual(len(steps), 1, steps)
        self.assertIn("put up the form", steps[0])
        self.assertIn("prose mirror", steps[0])

    def test_disk_step_names_add_and_hands_over_to_it(self):
        self.stamp()
        steps = self.steps(self.how(2).stderr)
        self.assertEqual(len(steps), 1, steps)
        self.assertIn("orch-questions add --dir", steps[0])
        self.assertIn("do what `add` prints", steps[0])
        self.assertNotIn("--blocking", steps[0])

    def test_blocking_step_passes_blocking(self):
        self.stamp()
        steps = self.steps(self.how(2, "--blocking").stderr)
        self.assertEqual(len(steps), 1, steps)
        self.assertIn("--blocking", steps[0])

    def test_footer_not_seen_step(self):
        steps = self.steps(self.how(2).stderr)  # no stamp
        self.assertEqual(len(steps), 2, steps)
        self.assertIn("footer is not showing", steps[1])
        self.assertIn("orch-questions snippet", steps[1])
        self.assertIn("never write their script or settings", steps[1])

    def test_watch_gap_step(self):
        self.stamp()
        self.set_mode_file("form")
        steps = self.steps(self.how(2).stderr)
        self.assertTrue(any("nothing watches the seats" in s for s in steps), steps)

    def test_footer_not_showing_form_step(self):
        self.set_mode_file("footer")
        steps = self.steps(self.how(0).stderr)  # no stamp, no seat
        self.assertTrue(any("footer` mode with no seat" in s for s in steps), steps)
        # what to tell the partner rides on the footer-not-seen note, which this state always prints too
        self.assertTrue(any(s.startswith("-> the footer is not showing: tell your partner") for s in steps), steps)

    def test_mode_unknown_step(self):
        self.stamp()
        self.set_mode_file("loud")
        steps = self.steps(self.how(2).stderr)
        hit = [s for s in steps if "unreadable" in s]
        self.assertEqual(len(hit), 1, steps)
        self.assertIn("behaves as `auto`", hit[0])
        self.assertIn("/orch-ask-mode auto", hit[0])


class OutsideRootTests(NextStepCase):
    """A records folder outside the policy's records root: the footer never counts it and the hooks never find it
    (`here_records` scans the root), so `how` must not answer `disk` or `disk+notify` for a question with no
    notification behind it, and `add` must not end the turn on a question nothing announces."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tmp, "elsewhere", "effort")
        os.makedirs(self.outside)
        address.set_state(self.outside, "tok", 0, "online", name="orch-01")

    def how(self, seats, blocking=False, notify=True, mode=None):
        if mode:
            with open(os.path.join(self.outside, "ask-mode"), "w") as fh:
                fh.write(mode + "\n")
        return questions.how(self.outside, blocking, seats, env=self.env, notify=notify)

    def test_never_disk_with_seats_non_blocking(self):
        for mode in (None, "footer", "form"):
            with self.subTest(mode=mode):
                self.assertEqual(self.how(2, mode=mode)[0], "form")

    def test_blocking_keeps_disk_notify_only_when_a_notification_can_go(self):
        self.assertEqual(self.how(2, True)[0], "disk+notify")
        self.assertEqual(self.how(2, True, notify=False)[0], "form")

    def test_footer_line_says_it_will_not_show(self):
        lines = self.how(2)
        self.assertTrue(lines[1].startswith("footer: will not show this folder"), lines)

    def test_inside_root_unchanged_and_no_notify_drops_the_notification(self):
        self.stamp()
        self.assertEqual(questions.how(self.records, False, 2, env=self.env)[0], "disk")
        self.assertEqual(questions.how(self.records, True, 2, env=self.env)[0], "disk+notify")
        self.assertEqual(questions.how(self.records, True, 2, env=self.env, notify=False)[0], "disk")
        os.unlink(os.path.join(self.records, "footer-seen"))  # footer not showing: nothing would announce a disk question
        self.assertEqual(questions.how(self.records, False, 2, env=self.env, notify=False)[0], "form")
        path = os.path.join(self.records, "open", "q.json")
        self.assertIn("put up the form", questions.add_steps(self.records, path, False, env=self.env, notify=False)[-1])

    def test_stale_stamp_outside_the_root_is_not_seen(self):
        open(os.path.join(self.outside, "footer-seen"), "w").close()
        self.assertTrue(self.how(2)[1].startswith("footer: will not show this folder"))
        self.assertEqual(self.how(2)[0], "form")

    def test_missing_records_root_reads_as_unreachable_with_its_own_reason(self):
        shutil.rmtree(self.root)
        lines = questions.how(self.outside, False, 2, env=self.env)
        self.assertEqual(lines[0], "form")
        self.assertIn("no records root found", lines[1])

    def test_add_steps_end_with_the_form_not_the_turn(self):
        path = os.path.join(self.outside, "open", "q.json")
        steps = questions.add_steps(self.outside, path, False, env=self.env)
        self.assertIn("put up the form", steps[-1])
        self.assertIn("orch-questions answer", steps[-1])
        self.assertFalse(any("end the turn" in s for s in steps), steps)
        self.assertFalse(any("notified" in s for s in steps), steps)

    def test_add_steps_blocking(self):
        path = os.path.join(self.outside, "open", "q.json")
        steps = questions.add_steps(self.outside, path, True, env=self.env)
        self.assertTrue(any("orch-questions notified" in s for s in steps), steps)
        self.assertIn("end the turn", steps[-1])
        steps = questions.add_steps(self.outside, path, True, env=self.env, notify=False)
        self.assertIn("put up the form", steps[-1])
        self.assertFalse(any("notified" in s for s in steps), steps)

    def test_add_steps_inside_root_unchanged(self):
        self.stamp()
        path = os.path.join(self.records, "open", "q.json")
        steps = questions.add_steps(self.records, path, False, env=self.env)
        self.assertIn("end the turn", steps[-1])

    def test_bin_how_outside_root(self):
        proc = self.cli("how", "--live-seats", "2", records=self.outside, expect=0)
        self.assertEqual(proc.stdout.splitlines()[0], "form")
        steps = self.steps(proc.stderr)
        self.assertIn("record each question with orch-questions add first", steps[0])
        self.assertIn("look for the records only under the records root", steps[0])
        proc = self.cli("how", "--live-seats", "2", "--blocking", "--no-notify", records=self.outside, expect=0)
        self.assertEqual(proc.stdout.splitlines()[0], "form")

    def test_bin_add_no_notify_prints_the_form_step(self):
        proc = self.cli("add", "--token", "tok", "--file", "-", "--context", "x", "--blocking", "--no-notify",
                        records=self.outside, input=json.dumps(question()), expect=0)
        self.assertIn("put up the form", self.steps(proc.stderr)[-1])


class AddNextStepTests(NextStepCase):
    """`add` prints its own next step on success, on stderr: the mirror, the mark step, the notify step when `how`'s
    own predicate says so (it blocks, or the footer is not seen), and end the turn. Stdout stays the path."""

    def add(self, *extra):
        return self.cli("add", "--token", "tok", "--file", "-", "--context", "unblocks X", *extra,
                        input=json.dumps(question()), expect=0)

    def test_add_success_steps(self):
        self.stamp()
        proc = self.add()
        self.assertEqual(proc.stdout.splitlines(), [self.names_path("open")])
        steps = self.steps(proc.stderr)
        text = "\n".join(steps)
        self.assertIn("prose line", text)
        self.assertIn("mark step", text)
        self.assertIn("never blocks", text)
        self.assertIn("end the turn", steps[-1])
        self.assertIn("the footer shows the count", steps[-1])  # why ending the turn is safe
        self.assertNotIn("notified", text)

    def test_add_blocking_steps(self):
        self.stamp()
        text = "\n".join(self.steps(self.add("--blocking").stderr))
        self.assertIn("orch-questions notified", text)
        self.assertIn("PushNotification", text)

    def test_add_footer_not_seen_steps(self):  # N1: not blocking, but the footer is not seen
        text = "\n".join(self.steps(self.add().stderr))
        self.assertIn("orch-questions notified", text)
        self.assertIn("PushNotification", text)

    def test_notify_step_names_the_question(self):
        proc = self.add("--blocking")
        qid = os.path.basename(proc.stdout.strip())[:-len(".json")]
        self.assertIn("orch-questions notified %s" % qid, proc.stderr)

    def names_path(self, folder):
        names = self.names(folder)
        self.assertEqual(len(names), 1, names)
        return os.path.join(self.records, "questions", folder, names[0])


class NotifiedNextStepTests(NextStepCase):
    """`notified` prints one `->` line per exit-3 cause."""

    def asked(self):
        return self.cli("add", "--token", "tok", "--file", "-", "--context", "c", input=json.dumps(question()),
                        expect=0).stdout.strip()

    def refused(self, path, token="tok"):
        proc = self.cli("notified", path, "--token", token, expect=EXIT_REFUSED)
        steps = self.steps(proc.stderr)
        self.assertEqual(len(steps), 1, proc.stderr)
        return steps[0]

    def test_already_notified_skips_the_push(self):
        path = self.asked()
        self.cli("notified", path, "--token", "tok", expect=0)
        step = self.refused(path)
        self.assertIn("skip the push", step)
        self.assertIn("already marked as notified", step)
        self.assertIn("delivery is unconfirmed", step)
        self.assertNotIn("already sent", step)

    def test_not_open_skips_the_push(self):
        path = self.asked()
        self.cli("withdraw", path, "--token", "tok", "--reason", "gone", expect=0)
        step = self.refused(path)
        self.assertIn("skip the push", step)
        self.assertIn("no longer open", step)

    def test_not_the_holder_stops(self):
        path = self.asked()
        step = self.refused(path, token="nobody")
        self.assertIn("-> stop:", step)
        self.assertNotIn("skip the push", step)


class WithdrawNextStepTests(NextStepCase):
    def test_withdraw_prints_mark_step(self):
        path = self.cli("add", "--token", "tok", "--file", "-", "--context", "c", input=json.dumps(question()),
                        expect=0).stdout.strip()
        proc = self.cli("withdraw", path, "--token", "tok", "--reason", "gone", expect=0)
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        steps = self.steps(proc.stderr)
        self.assertEqual(len(steps), 1, proc.stderr)
        self.assertIn("mark step", steps[0])


if __name__ == "__main__":
    unittest.main()

"""Tests for the terminal `closed` address state: every cell of the transition table, the close precondition, what
each consumer does on a closed address, and the holder-only `address rename`.

The real bins run under `subprocess` against a temp records dir; a few cells call the library directly. `HOME` and
`CLAUDE_CONFIG_DIR` point into the temp dir: nothing here reads a real config or records folder.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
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
CORE = os.path.dirname(HERE)
BIN = os.path.join(CORE, "bin")
LIB = os.path.join(CORE, "lib")
INBOX = os.path.join(BIN, "orch-inbox")
BOOT = os.path.join(BIN, "orch-boot")
QUESTIONS = os.path.join(BIN, "orch-questions")
OWN_LIB = os.path.join(os.path.dirname(os.path.dirname(CORE)), "plugins", "orchestrator-paradev", "lib")
sys.path.insert(0, LIB)
from orchlib import address, inbox, questioncount, questions

EXIT_BAD = 2
EXIT_REFUSED = 3


def question():
    return {"question": "Which way?", "header": "Pick", "multiSelect": False,
            "options": [{"label": l, "description": "the %s way" % l} for l in ("A (Recommended)", "B")]}


class ClosedCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "effort-x")
        os.makedirs(self.records)
        self.address = os.path.join(self.records, "ORCHESTRATOR")
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "cfg"))
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        os.makedirs(self.env["CLAUDE_CONFIG_DIR"])
        with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        self.report = os.path.join(self.records, "report.md")  # `write --file` reads only below --dir or the records root
        with open(self.report, "w") as fh:
            fh.write("# Report\n")

    # --- helpers -------------------------------------------------------------------------------------------

    def call(self, argv, input=None, timeout=30):
        return subprocess.run([sys.executable] + argv, capture_output=True, text=True, env=self.env, input=input,
                              timeout=timeout)

    def inbox(self, *args, timeout=30):
        """`orch-inbox <cmd> --dir <records> <rest>`; `address <sub>` keeps its two words."""
        head = list(args[:2]) if args[0] == "address" else list(args[:1])
        rest = list(args[2:]) if args[0] == "address" else list(args[1:])
        return self.call([INBOX] + head + ["--dir", self.records] + rest, timeout=timeout)

    def set_(self, token, epoch, state, *extra):
        return self.inbox("address", "set", "--token", token, "--epoch", str(epoch), "--state", state, *extra)

    def ok(self, proc):
        self.assertEqual(proc.returncode, 0, "stdout:%s\nstderr:%s" % (proc.stdout, proc.stderr))
        return proc

    def refused(self, proc, code=EXIT_REFUSED):
        self.assertEqual(proc.returncode, code, "stdout:%s\nstderr:%s" % (proc.stdout, proc.stderr))
        return proc

    def text(self):
        with open(self.address, "rb") as fh:
            return fh.read()

    def online(self, token="t1", epoch=0, name="orch-01", *extra):
        return self.ok(self.set_(token, epoch, "online", "--name", name, *extra))

    def orchestrator_pane(self):
        """The session id of another effort's online orchestrator: the footer shows counts only in such a pane."""
        other = os.path.join(self.root, "effort-pane")
        os.makedirs(other)
        with open(os.path.join(other, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch-pane\nstate: online\nsession: pane-session\n")
        return "pane-session"

    def closed(self, token="t1", epoch=1):
        """Online at `epoch` with `token`, then closed."""
        self.online(token, epoch - 1)
        return self.ok(self.set_(token, epoch, "closed"))

    def write(self):
        return self.inbox("write", "--from", "seat-a", "--file", self.report)

    def pending(self):
        d = os.path.join(self.records, "inbox")
        return sorted(n for n in os.listdir(d) if not n.startswith(".") and os.path.isfile(os.path.join(d, n))) \
            if os.path.isdir(d) else []


class TransitionTableTests(ClosedCase):
    """Every cell: into `closed` only the holder, from `online`; out of `closed` only a new token going `online` with
    `--reopen`; `--reopen` on any other state is bad input."""

    def test_holder_closes_from_online_keeping_the_epoch_and_dropping_the_session(self):
        self.online("t1", 0, "orch-01", "--session", "sess-1", "--ref", "abc")
        before = address.read(self.records)
        out = self.ok(self.set_("t1", 1, "closed")).stdout
        self.assertIn("state: closed", out)
        after = address.read(self.records)
        self.assertEqual((after["state"], after["epoch"], after["token"], after["name"]), ("closed", 1, address.token_hash("t1"), "orch-01"))
        self.assertIsNone(after["session"])  # a closed domain is never "here" in a footer
        self.assertIsNotNone(after["since"])
        self.assertEqual(after["ref"], before["ref"])

    def test_control_online_set_by_the_holder_still_works(self):
        self.online("t1", 0)
        self.ok(self.set_("t1", 1, "online"))

    def test_non_holder_cannot_close(self):
        self.online("t1", 0)
        before = self.text()
        proc = self.refused(self.set_("t2", 1, "closed"))
        self.assertIn("not the current holder", proc.stderr)
        self.assertEqual(self.text(), before)

    def test_close_with_a_stale_epoch_is_refused(self):
        self.online("t1", 0)
        before = self.text()
        self.assertIn("stale epoch", self.refused(self.set_("t1", 0, "closed")).stderr)
        self.assertEqual(self.text(), before)

    def test_holder_cannot_close_from_reseating(self):
        self.online("t1", 0)
        self.ok(self.set_("t1", 1, "reseating", "--bound-minutes", "20"))
        before = self.text()
        self.assertIn("reseating", self.refused(self.set_("t1", 1, "closed")).stderr)
        self.assertEqual(self.text(), before)

    def test_close_with_no_address_is_refused(self):
        self.refused(self.set_("t1", 0, "closed"))
        self.assertFalse(os.path.exists(self.address))
        with self.assertRaises(address.Refused) as ctx:
            inbox.close_address(self.records, "t1", 0)
        self.assertEqual(ctx.exception.cause, "no-address")

    def test_close_on_a_legacy_address_is_refused(self):
        with open(self.address, "w") as fh:
            fh.write("orch-old\n")
        before = self.text()
        self.refused(self.set_("t1", 0, "closed"))
        self.assertEqual(self.text(), before)

    def test_close_takes_no_flag_it_would_drop(self):
        self.online("t1", 0)
        before = self.text()
        for extra in (("--bound-minutes", "5"), ("--name", "x"), ("--ref", "r"), ("--session", "s")):
            with self.subTest(extra[0]):
                proc = self.refused(self.set_("t1", 1, "closed", *extra), EXIT_BAD)
                self.assertIn(extra[0], proc.stderr)
                self.assertEqual(self.text(), before)

    def test_every_set_on_closed_without_reopen_is_refused(self):
        cells = [("t1", "online", ()), ("t2", "online", ("--name", "orch-02")),
                 ("t1", "reseating", ("--bound-minutes", "20")), ("t2", "reseating", ("--bound-minutes", "20")),
                 ("t1", "closed", ()), ("t2", "closed", ())]
        self.closed("t1", 1)
        before = self.text()
        for token, state, extra in cells:
            with self.subTest(token=token, state=state):
                proc = self.refused(self.set_(token, 1, state, *extra))
                self.assertIn("closed", proc.stderr)
                self.assertIn("--reopen", proc.stderr)
                self.assertEqual(self.text(), before)

    def test_closed_refusal_wins_over_a_stale_epoch(self):
        self.closed("t1", 1)
        proc = self.refused(self.set_("t2", 0, "online", "--name", "orch-02"))
        self.assertIn("closed", proc.stderr)
        self.assertNotIn("stale epoch", proc.stderr)

    def test_reopen_takes_a_new_token_and_increments_the_epoch(self):
        self.closed("t1", 1)
        out = self.ok(self.set_("t2", 1, "online", "--name", "orch-02", "--reopen")).stdout
        self.assertIn("epoch: 2", out)
        after = address.read(self.records)
        self.assertEqual((after["state"], after["token"], after["name"]), ("online", address.token_hash("t2"), "orch-02"))

    def test_reopen_still_needs_the_current_epoch(self):
        self.closed("t1", 1)
        before = self.text()
        self.assertIn("stale epoch", self.refused(self.set_("t2", 0, "online", "--name", "x", "--reopen")).stderr)
        self.assertEqual(self.text(), before)

    def test_reopen_with_the_holders_own_token_is_bad_input(self):
        self.closed("t1", 1)
        before = self.text()
        self.assertIn("new token", self.refused(self.set_("t1", 1, "online", "--reopen"), EXIT_BAD).stderr)
        self.assertEqual(self.text(), before)

    def test_reopen_with_another_target_state_is_bad_input(self):
        self.closed("t1", 1)
        before = self.text()
        self.refused(self.set_("t2", 1, "reseating", "--bound-minutes", "20", "--reopen"), EXIT_BAD)
        self.assertEqual(self.text(), before)

    def test_reopen_on_any_other_state_is_bad_input(self):
        with self.subTest("no address"):
            self.refused(self.set_("t1", 0, "online", "--name", "x", "--reopen"), EXIT_BAD)
            self.assertFalse(os.path.exists(self.address))
        with self.subTest("online"):
            self.online("t1", 0)
            before = self.text()
            self.refused(self.set_("t2", 1, "online", "--name", "x", "--reopen"), EXIT_BAD)
            self.assertEqual(self.text(), before)
        with self.subTest("reseating"):
            self.ok(self.set_("t1", 1, "reseating", "--bound-minutes", "20"))
            before = self.text()
            self.refused(self.set_("t2", 1, "online", "--name", "x", "--reopen"), EXIT_BAD)
            self.assertEqual(self.text(), before)

    def test_refusals_carry_their_cause(self):
        self.online("t1", 0)
        with self.assertRaises(address.Refused) as ctx:
            address.set_state(self.records, "t1", 0, "online")
        self.assertEqual(ctx.exception.cause, "stale-epoch")
        self.ok(self.set_("t1", 1, "closed"))
        with self.assertRaises(address.Refused) as ctx:
            address.set_state(self.records, "t2", 1, "online", name="x")
        self.assertEqual(ctx.exception.cause, "closed")


class ClosePreconditionTests(ClosedCase):
    """`closed` is refused while anything is left for the holder to process: a pending item, any claimed item not done
    (this epoch's or an older one's), or an answered question not acted on."""

    def test_pending_item_blocks_the_close(self):
        self.online("t1", 0)
        self.ok(self.write())
        before = self.text()
        proc = self.refused(self.set_("t1", 1, "closed"))
        self.assertIn("pending", proc.stderr)
        self.assertEqual(self.text(), before)

    def test_claimed_item_of_this_epoch_blocks_the_close(self):
        self.online("t1", 0)
        item = self.ok(self.write()).stdout.strip()
        self.ok(self.inbox("claim", item, "--token", "t1"))
        self.assertIn("claimed", self.refused(self.set_("t1", 1, "closed")).stderr)

    def test_reconcile_item_of_an_older_epoch_blocks_the_close(self):
        self.online("t1", 0)
        item = self.ok(self.write()).stdout.strip()
        self.ok(self.inbox("claim", item, "--token", "t1"))
        self.online("t2", 1, "orch-02")  # a successor: the claim is now a `reconcile` row
        self.assertIn("claimed", self.refused(self.set_("t2", 2, "closed")).stderr)

    def test_answered_question_not_acted_blocks_the_close(self):
        self.online("t1", 0)
        path = questions.add(self.records, "t1", question())
        questions.answer(self.records, os.path.basename(path)[:-5], "t1", choice="A (Recommended)")
        self.assertIn("answered", self.refused(self.set_("t1", 1, "closed")).stderr)

    def test_a_stale_answered_copy_of_an_acted_question_does_not_block_the_close(self):
        # `acted` crashed after publishing into acted/ and before unlinking from answered/: the action is recorded,
        # so the leftover is repaired (as every question reader does) instead of counted.
        self.online("t1", 0)
        path = questions.add(self.records, "t1", question())
        qid = os.path.basename(path)[:-5]
        questions.answer(self.records, qid, "t1", choice="A (Recommended)")
        stale = os.path.join(questions.questions_dir(self.records), "answered", qid + ".json")
        acted = os.path.join(questions.questions_dir(self.records), "acted")
        os.makedirs(acted, exist_ok=True)
        shutil.copy(stale, os.path.join(acted, qid + ".json"))
        self.ok(self.set_("t1", 1, "closed"))
        self.assertFalse(os.path.exists(stale))

    def test_control_close_succeeds_once_everything_is_done(self):
        self.online("t1", 0)
        item = self.ok(self.write()).stdout.strip()
        claimed = self.ok(self.inbox("claim", item, "--token", "t1")).stdout.strip()
        self.ok(self.inbox("done", claimed, "--token", "t1"))
        self.ok(self.set_("t1", 1, "closed"))

    def test_open_question_does_not_block_the_close(self):
        # Withdrawing open questions is a close-out step in the skill, not a code gate; an orphan withdrawal still
        # works after the close (ClosedConsumerTests.test_orphan_withdrawal_works_on_closed).
        self.online("t1", 0)
        questions.add(self.records, "t1", question())
        self.ok(self.set_("t1", 1, "closed"))

    def test_the_close_never_deadlocks_on_its_own_lock(self):
        # The precondition runs under the same exclusive lock the state change takes: one lock, never two.
        self.online("t1", 0)
        self.ok(self.write())
        proc = self.inbox("address", "set", "--token", "t1", "--epoch", "1", "--state", "closed", timeout=15)
        self.assertEqual(proc.returncode, EXIT_REFUSED)


class WriteOnClosedTests(ClosedCase):
    """`write` reads the address under the shared lock and publishes inside the same lock: only a parsed `closed`
    refuses; a missing, legacy, online, reseating or unreadable address publishes."""

    def test_write_on_closed_refuses_with_one_line_and_publishes_nothing(self):
        self.closed("t1", 1)
        proc = self.refused(self.write())
        lines = proc.stderr.splitlines()
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertIn("effort-x", lines[0])
        self.assertIn("closed", lines[0])
        self.assertIn("report to your partner instead", lines[0])
        self.assertEqual(proc.stdout, "")
        self.assertEqual(self.pending(), [])

    def test_write_publishes_on_every_other_address(self):
        cases = {
            "missing": None,
            "legacy": "orch-old\n",
            "online": "orch\nstate: online\ntoken: t\nepoch: 1\n",
            "reseating": "orch\nstate: reseating\ntoken: t\nepoch: 1\nbound_minutes: 20\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                shutil.rmtree(os.path.join(self.records, "inbox"), ignore_errors=True)
                if os.path.exists(self.address):
                    os.unlink(self.address)
                if text is not None:
                    with open(self.address, "w") as fh:
                        fh.write(text)
                proc = self.ok(self.write())
                self.assertEqual(proc.stderr, "")
                self.assertEqual(len(self.pending()), 1)

    def test_write_on_an_unreadable_address_publishes_with_a_note(self):
        for label, text in (("garbage", "state: online\n"), ("unknown state", "orch\nstate: paused\n")):
            with self.subTest(label):
                shutil.rmtree(os.path.join(self.records, "inbox"), ignore_errors=True)
                with open(self.address, "w") as fh:
                    fh.write(text)
                proc = self.ok(self.write())
                self.assertIn("unreadable", proc.stderr)
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
                self.assertEqual(len(self.pending()), 1)

    def hold_exclusive(self, then_close=False):
        """A process that holds the records lock exclusively until a release file appears; with `then_close` it
        rewrites the address to `closed` (as a close would) just before releasing. Returns (proc, release)."""
        ready, release = os.path.join(self.tmp, "ready"), os.path.join(self.tmp, "release")
        script = textwrap.dedent("""
            import fcntl, os, sys, time
            sys.path.insert(0, %r)
            from orchlib import address
            records, ready, release, then_close = %r, %r, %r, %r
            fd = os.open(os.path.join(records, address.LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(fd, fcntl.LOCK_EX)
            open(ready, "w").close()
            while not os.path.exists(release):
                time.sleep(0.01)
            if then_close:
                addr = address.read(records)
                addr.update(state="closed", session=None)
                address._write_atomic(records, addr)
            os.close(fd)
        """ % (LIB, self.records, ready, release, then_close))
        proc = subprocess.Popen([sys.executable, "-c", script])
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.time() + 10
        while not os.path.exists(ready):
            self.assertLess(time.time(), deadline, "the lock holder never started")
            time.sleep(0.01)
        return proc, lambda: open(release, "w").close()

    def start_writer(self):
        """A seat's write in its own process, which touches a marker as it enters `address.locked` (before the flock
        call). The test releases the holder only once the marker exists, so a write that read the address before
        taking the lock has already read it, whatever the machine's load; one that takes no lock never marks."""
        marker = os.path.join(self.tmp, "writer-at-lock")
        script = textwrap.dedent("""
            import contextlib, sys
            sys.path.insert(0, %r)
            from orchlib import address, inbox
            real = address.locked

            @contextlib.contextmanager
            def locked(records, shared=False):
                open(%r, "w").close()
                with real(records, shared=shared):
                    yield

            address.locked = locked
            try:
                inbox.write_item(%r, "seat-a", b"report\\n")
            except address.Refused:
                sys.exit(3)
        """ % (LIB, marker, self.records))
        writer = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True)
        self.addCleanup(lambda: writer.poll() is None and writer.kill())
        deadline = time.time() + 10
        while not os.path.exists(marker) and writer.poll() is None:
            self.assertLess(time.time(), deadline, "the writer never reached the lock")
            time.sleep(0.01)
        return writer

    def test_write_waits_for_an_exclusive_holder_then_publishes(self):
        self.online("t1", 0)
        holder, release = self.hold_exclusive()
        writer = self.start_writer()
        time.sleep(0.2)
        self.assertIsNone(writer.poll(), "write must wait while the lock is held exclusively")
        self.assertEqual(self.pending(), [])
        release()
        out, err = writer.communicate(timeout=20)
        holder.wait(timeout=10)
        self.assertEqual(writer.returncode, 0, err)
        self.assertEqual(len(self.pending()), 1)

    def test_write_reads_the_address_inside_the_lock(self):
        # The close lands while the writer waits on the lock: the writer must see it and refuse, never publish.
        self.online("t1", 0)
        holder, release = self.hold_exclusive(then_close=True)
        writer = self.start_writer()
        release()
        out, err = writer.communicate(timeout=20)
        holder.wait(timeout=10)
        self.assertEqual(writer.returncode, EXIT_REFUSED, err)
        self.assertEqual(self.pending(), [])

    def test_write_publishes_inside_the_lock_it_read_under(self):
        # At the moment of publishing, the shared lock is still held: an exclusive try fails.
        self.online("t1", 0)
        seen = []

        def probe():
            fd = os.open(os.path.join(self.records, address.LOCK_NAME), os.O_RDWR)
            try:
                code = subprocess.run([sys.executable, "-c", textwrap.dedent("""
                    import fcntl, os, sys
                    fd = os.open(sys.argv[1], os.O_RDWR)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        sys.exit(9)
                """), os.path.join(self.records, address.LOCK_NAME)]).returncode
                seen.append(code)
            finally:
                os.close(fd)

        old = inbox._before_publish
        inbox._before_publish = probe
        try:
            inbox.write_item(self.records, "seat-a", b"report\n")
        finally:
            inbox._before_publish = old
        self.assertEqual(seen, [9], "the exclusive lock was free while the item was published")
        self.assertEqual(len(self.pending()), 1)


class ClosedConsumerTests(ClosedCase):
    def test_wait_online_on_closed_returns_2_at_once(self):
        self.closed("t1", 1)
        start = time.time()
        proc = self.refused(self.inbox("address", "wait-online", "--interval", "30", timeout=20), EXIT_BAD)
        self.assertLess(time.time() - start, 10)
        self.assertIn("closed", proc.stderr)
        self.assertIn("report to your partner instead", proc.stderr)

    def test_claim_and_done_on_closed_say_closed_not_reseating(self):
        self.online("t1", 0)
        item = self.ok(self.write()).stdout.strip()
        claimed = self.ok(self.inbox("claim", item, "--token", "t1")).stdout.strip()
        self.ok(self.inbox("done", claimed, "--token", "t1"))
        self.ok(self.set_("t1", 1, "closed"))
        # A file placed by hand after the close: the refusal names the closed effort.
        os.makedirs(os.path.join(self.records, "inbox"), exist_ok=True)
        stray = os.path.join(self.records, "inbox", "seat-b-20261130T000000.000000Z-1-ab.md")
        with open(stray, "w") as fh:
            fh.write("x\n")
        for cmd in ("claim", "done"):
            with self.subTest(cmd):
                proc = self.refused(self.inbox(cmd, stray, "--token", "t1"))
                lines = proc.stderr.splitlines()
                self.assertEqual(len(lines), 2, proc.stderr)
                self.assertIn("closed", lines[0])
                self.assertTrue(lines[1].startswith("-> stop:"), proc.stderr)
                self.assertIn("closed", lines[1])
                self.assertNotIn("reseating", lines[1])

    def test_require_holder_cause_is_closed(self):
        self.closed("t1", 1)
        with self.assertRaises(address.Refused) as ctx:
            address.require_holder(address.read(self.records), "t1")
        self.assertEqual(ctx.exception.cause, "closed")

    def test_question_commands_refuse_on_closed(self):
        self.closed("t1", 1)
        proc = self.call([QUESTIONS, "add", "--dir", self.records, "--token", "t1", "--file", "-"],
                        input=json.dumps(question()))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("closed", proc.stderr)

    def test_mode_switch_on_closed_keeps_the_closed_cause(self):
        self.closed("t1", 1)
        for call in (lambda: questions.set_mode(self.records, "t1", "footer"),
                     lambda: questions.toggle_mode(self.records, "t1", env=self.env)):
            with self.assertRaises(address.Refused) as ctx:
                call()
            self.assertEqual(ctx.exception.cause, "closed")

    def test_notified_next_step_on_closed(self):
        self.online("t1", 0)
        qid = os.path.basename(questions.add(self.records, "t1", question()))[:-5]
        self.ok(self.set_("t1", 1, "closed"))
        proc = self.call([QUESTIONS, "notified", qid, "--dir", self.records, "--token", "t1"])
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("-> stop:", proc.stderr)
        self.assertIn("closed", proc.stderr.splitlines()[-1])

    def test_orphan_withdrawal_works_on_closed(self):
        self.online("t1", 0)
        qid = os.path.basename(questions.add(self.records, "t1", question()))[:-5]
        self.ok(self.set_("t1", 1, "closed"))
        proc = self.call([QUESTIONS, "withdraw", qid, "--dir", self.records, "--orphan", "--reason",
                         "partner: effort closed"])
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_footer_reads_closed_as_a_state_not_unreadable(self):
        self.online("t1", 0)
        questions.add(self.records, "t1", question())
        self.ok(self.set_("t1", 1, "closed"))
        (dom,) = questioncount.scan(self.root)
        self.assertFalse(dom.unreadable)
        self.assertEqual(dom.state, "closed")
        seg = questioncount.segment(self.env, {"session_id": self.orchestrator_pane()})
        self.assertIn("1 across 1", seg)
        self.assertNotIn("unreadable", seg)
        out = self.call([QUESTIONS, "list", "--all", "--root", self.root]).stdout
        self.assertIn("state=closed", out)

    def test_footer_states_match_the_address_module(self):
        self.assertEqual(questioncount.STATES, address.STATES)

    def test_an_unknown_state_reads_as_unreadable_not_a_crash(self):
        """Version skew (a session on an older plugin meets a state it does not know, as an old one meets `closed`):
        the footer counts the domain unreadable and `address get` refuses with BadInput, never a traceback."""
        with open(self.address, "w") as fh:
            fh.write("orch\nstate: paused\n")
        (dom,) = questioncount.scan(self.root)
        self.assertTrue(dom.unreadable)
        self.assertIn("1 unreadable", questioncount.segment(self.env, {"session_id": self.orchestrator_pane()}))
        proc = self.refused(self.inbox("address", "get"), EXIT_BAD)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("paused", proc.stderr)

    def test_own_workspace_reason_on_closed(self):
        sys.path.insert(0, OWN_LIB)
        try:
            import ownworkspace as mod
        finally:
            sys.path.remove(OWN_LIB)
        stamp, why = mod.since_epoch({"state": "closed", "since": "2026-11-30T00:00:00Z"})
        self.assertIsNone(stamp)
        self.assertIn("closed", why)
        self.assertNotIn("reseating stamp", why)


class BootOnClosedTests(ClosedCase):
    def boot(self, *extra):
        return self.call([BOOT, "--dir", self.records, "--name", "orch-02", "--live-seats", "0"] + list(extra))

    def test_boot_on_closed_stops_with_the_closed_line(self):
        self.closed("t1", 1)
        before = self.text()
        proc = self.refused(self.boot())
        self.assertNotIn("token:", proc.stdout)
        self.assertIn("this effort was closed at", proc.stdout)
        self.assertIn("tell your partner", proc.stdout)
        self.assertIn("--reopen", proc.stdout)
        self.assertNotIn("someone else went online", proc.stdout)
        self.assertEqual(self.text(), before)

    def test_boot_names_the_close_time_the_refusing_read_saw(self):
        # The address was online at orch-boot's first read and closed before its set: the line names the close
        # time from the read that refused, not the earlier read's `since`.
        self.closed("t1", 1)
        real = address.read
        closed_since = real(self.records)["since"]
        stale = dict(real(self.records), state="online", since="2000-01-01T00:00:00Z")
        calls = []

        def read(records):
            calls.append(records)
            return stale if len(calls) == 1 else real(records)

        loader = importlib.machinery.SourceFileLoader("orch_boot_under_test", BOOT)
        spec = importlib.util.spec_from_loader("orch_boot_under_test", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        out = io.StringIO()
        address.read = read
        try:
            with contextlib.redirect_stdout(out):
                code = mod.main(["--dir", self.records, "--name", "orch-02", "--live-seats", "0"])
        finally:
            address.read = real
        self.assertEqual(code, EXIT_REFUSED)
        self.assertGreater(len(calls), 1, "the set never re-read the address")
        self.assertIn("closed at %s" % closed_since, out.getvalue())
        self.assertNotIn("2000-01-01", out.getvalue())

    def test_boot_with_reopen_goes_online_at_a_new_epoch(self):
        self.closed("t1", 1)
        proc = self.ok(self.boot("--reopen"))
        self.assertIn("epoch: 2 (was 1)", proc.stdout)
        self.assertEqual(address.read(self.records)["state"], "online")

    def test_boot_with_reopen_on_an_open_effort_is_bad_input(self):
        self.online("t1", 0)
        before = self.text()
        self.refused(self.boot("--reopen"), EXIT_BAD)
        self.assertEqual(self.text(), before)

    def test_control_boot_on_online_still_goes_online(self):
        self.online("t1", 0)
        self.assertIn("epoch: 2 (was 1)", self.ok(self.boot()).stdout)


class RenameTests(ClosedCase):
    """`address rename`: the holder, while online, changes its name and ref; the epoch and `since` never move."""

    def rename(self, token, *extra):
        return self.inbox("address", "rename", "--token", token, *extra)

    def test_holder_rename_keeps_epoch_and_since(self):
        self.online("t1", 0, "orch-01", "--ref", "aaa111", "--session", "s1")
        before = address.read(self.records)
        time.sleep(1.1)  # `since` has one-second resolution: a rewrite would show
        self.ok(self.rename("t1", "--name", "orch-01b", "--ref", "bbb222"))
        after = address.read(self.records)
        self.assertEqual((after["name"], after["ref"]), ("orch-01b", "bbb222"))
        self.assertEqual((after["epoch"], after["since"], after["token"], after["state"], after["session"]),
                         (before["epoch"], before["since"], address.token_hash("t1"), "online", "s1"))

    def test_rename_without_ref_drops_the_old_ref(self):
        self.online("t1", 0, "orch-01", "--ref", "aaa111")
        self.ok(self.rename("t1", "--name", "orch-01b"))
        self.assertIsNone(address.read(self.records)["ref"])

    def test_non_holder_rename_is_refused_and_the_file_is_unchanged(self):
        self.online("t1", 0)
        before = self.text()
        self.refused(self.rename("t2", "--name", "orch-x", "--ref", "ccc"))
        self.assertEqual(self.text(), before)

    def test_rename_while_reseating_or_closed_is_refused(self):
        self.online("t1", 0)
        self.ok(self.set_("t1", 1, "reseating", "--bound-minutes", "20"))
        before = self.text()
        self.refused(self.rename("t1", "--name", "orch-x"))
        self.assertEqual(self.text(), before)
        shutil.rmtree(self.records)
        os.makedirs(self.records)
        self.closed("t1", 1)
        before = self.text()
        self.assertIn("closed", self.refused(self.rename("t1", "--name", "orch-x")).stderr)
        self.assertEqual(self.text(), before)

    def test_rename_inside_a_session_refuses_another_sessions_id(self):
        """A pre-allowed rename must not point the address, and with it another session's question hooks, at a
        session it does not run in: inside a session `--session` must be that session's own id."""
        self.online("t1", 0, "orch-01", "--session", "s1")
        self.env["CLAUDE_CODE_SESSION_ID"] = "s1"
        before = self.text()
        proc = self.refused(self.rename("t1", "--name", "orch-x", "--session", "s2"), code=2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("not this session", proc.stderr)
        self.assertEqual(self.text(), before)
        self.ok(self.rename("t1", "--name", "orch-01b", "--session", "s1"))  # control: its own id still renames
        self.assertEqual(address.read(self.records)["session"], "s1")

    def test_rename_inside_a_session_without_session_keeps_the_one_on_file(self):
        self.online("t1", 0, "orch-01", "--session", "s1")
        self.env["CLAUDE_CODE_SESSION_ID"] = "s9"
        self.ok(self.rename("t1", "--name", "orch-01b"))
        self.assertEqual(address.read(self.records)["session"], "s1")

    def test_rename_outside_a_session_takes_the_flag(self):
        self.online("t1", 0, "orch-01", "--session", "s1")
        self.ok(self.rename("t1", "--name", "orch-01b", "--session", "s2"))
        self.assertEqual(address.read(self.records)["session"], "s2")

    def test_rename_with_no_address_is_refused(self):
        self.refused(self.rename("t1", "--name", "orch-x"))
        self.assertFalse(os.path.exists(self.address))


if __name__ == "__main__":
    unittest.main()

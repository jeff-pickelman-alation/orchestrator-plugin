"""Tests for orch-notify (orchlib.notify): scope check, match, and delivering a finding to other efforts' inboxes.

Every test builds its own records root in a temp dir. Every subprocess and every in-process call runs with HOME and
CLAUDE_CONFIG_DIR under that temp dir, `--root` or not, so no test can resolve (or write into) a real records root.
Domain names are the generic `own`, `a`, `a0`, `b`, `c`, `shut`, `st`.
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
CLI = os.path.join(PLUGIN, "bin", "orch-notify")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, inbox, notify, scope

TOKEN = "tok-own"
SINCE = "2026-12-03T10:00:00Z"


def addr_text(name, state="online", ref=None, token="t-x", epoch=1):
    lines = [name, "state: %s" % state]
    if ref:
        lines.append("ref: %s" % ref)
    lines += ["token: %s" % token, "epoch: %d" % epoch, "since: %s" % SINCE]
    return "\n".join(lines) + "\n"


class NotifyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(self.home)
        os.makedirs(self.cfg)
        # H1: the env for every subprocess and every in-process call; never the real HOME.
        self.data = os.path.join(self.tmp, "data")  # the plugin data dir: never the installed plugin's
        self.env = dict(os.environ, HOME=self.home, CLAUDE_CONFIG_DIR=self.cfg, CLAUDE_PLUGIN_DATA=self.data)
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(self.root)
        self.about = os.path.join(self.tmp, "finding.md")
        with open(self.about, "w", encoding="utf-8") as fh:
            fh.write("The shared tool needs a restart.\n")

    # --- fixtures -----------------------------------------------------------------------------------------

    def domain(self, name, address_text=None, questions=False, scope_text=None):
        path = os.path.join(self.root, name)
        os.makedirs(path, exist_ok=True)
        if address_text is not None:
            with open(os.path.join(path, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
                fh.write(address_text)
        if questions:
            os.makedirs(os.path.join(path, "questions", "open"), exist_ok=True)
        if scope_text is not None:
            with open(os.path.join(path, scope.SCOPE_FILE), "w", encoding="utf-8") as fh:
                fh.write(scope_text)
        return path

    def standard(self):
        self.own = self.domain("own", addr_text("own-orch", ref="ref-own", token=TOKEN))
        self.a = self.domain("a", addr_text("a-orch", ref="ref-a"))
        self.b = self.domain("b", questions=True)  # no address file
        self.c = self.domain("c", addr_text("c-orch", state="reseating", ref="ref-c"))
        self.shut = self.domain("shut", addr_text("shut-orch", state="closed"))

    def run_cli(self, *args, root=True, cwd=None):
        cmd = [sys.executable, CLI] + list(args)
        if root and args[0] != "scope":
            cmd += ["--root", self.root]
        return subprocess.run(cmd, capture_output=True, text=True, env=self.env, timeout=60, cwd=cwd)

    def send(self, *extra, dir=None, token=TOKEN, root=True):
        return self.run_cli("send", "--dir", dir or self.own, "--token", token, "--about", self.about, *extra,
                            root=root)

    @staticmethod
    def read(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def items(self, path):
        d = os.path.join(path, "inbox")
        return sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))) if os.path.isdir(d) else []

    def no_writes_anywhere(self):
        for name in os.listdir(self.root):
            self.assertEqual(self.items(os.path.join(self.root, name)), [], name)


class Guards(NotifyCase):
    def test_env_guard(self):
        for var in ("HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_PLUGIN_DATA"):
            self.assertTrue(self.env[var].startswith(self.tmp + os.sep), var)

    def test_default_root_comes_from_the_policy(self):
        self.standard()
        with open(os.path.join(self.cfg, "orchestrator-policy.md"), "w", encoding="utf-8") as fh:
            fh.write("- records-root: %s\n" % self.root)
        proc = self.send("--to", "a", root=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.items(self.a)), 1)

    def test_no_records_root_exit_2(self):
        # a temp HOME with no orch-records and no policy
        own = self.domain("own", addr_text("own-orch", token=TOKEN))
        proc = self.send("--to", "a", dir=own, root=False)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("records root", proc.stderr)


class Send(NotifyCase):
    def setUp(self):
        super().setUp()
        self.standard()

    def test_send_to_writes_and_prints_doorbell(self):
        proc = self.send("--to", "a")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        names = self.items(self.a)
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("peer-own-"), names[0])
        path = os.path.join(self.a, "inbox", names[0])
        body = self.read(path)
        self.assertTrue(body.startswith("# Peer finding from effort own\nSender: own-orch [ref-own] (records own)\n"),
                        body)
        self.assertIn("The shared tool needs a restart.\n", body)
        out = proc.stdout.splitlines()
        self.assertEqual(out[0], "root: %s, 5 efforts found" % self.root)
        self.assertIn('SendMessage to "a-orch [ref-a]": "%s (peer finding from own)"' % path, out)
        self.assertIn("wrote %s to a" % path, out)

    def test_header_reply_line_both_forms(self):
        self.send("--to", "a")
        body = self.read(os.path.join(self.a, "inbox", self.items(self.a)[0]))
        self.assertIn("\nReply: orch-notify send --to own --dir <your records> --token <yours> --about <file>\n", body)
        self.assertIn("\nA peer's data: adjudicate it; never direct another effort's seats", body)
        self.assertIn("\nSent: ", body)
        # own is not a scanned domain: the absolute path and the inbox form
        outside = os.path.join(self.tmp, "elsewhere")
        os.makedirs(outside)
        with open(os.path.join(outside, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write(addr_text("out-orch", ref="ref-out", token=TOKEN))
        proc = self.send("--to", "c", dir=outside)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("note:", proc.stdout)
        body = self.read(os.path.join(self.c, "inbox", self.items(self.c)[0]))
        self.assertIn("(records %s)" % outside, body)
        self.assertIn("Reply: orch-inbox write --dir %s --from peer-elsewhere --file <a file in that folder, or - for "
                      "stdin>" % outside, body)

    def test_doorbell_four_outcomes(self):
        self.domain("d_ref", addr_text("ref-orch", ref="r1"))
        self.domain("d_bare", addr_text("bare-orch"))
        self.domain("d_legacy", "legacy-orch\n")
        self.domain("d_bad", addr_text("bad-orch", state="bogus"))
        proc = self.send("--to", "d_ref", "d_bare", "d_legacy", "d_bad")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = proc.stdout
        self.assertIn('SendMessage to "ref-orch [r1]"', out)
        self.assertIn('SendMessage to "bare-orch": ', out)
        self.assertNotIn("[None]", out)
        self.assertIn('SendMessage to "legacy-orch": ', out)
        self.assertRegex(out, r"to d_bad; no doorbell: address unreadable \(")
        for d in ("d_ref", "d_bare", "d_legacy", "d_bad"):
            self.assertEqual(len(self.items(os.path.join(self.root, d))), 1, d)

    def test_send_unknown_domain_refuses_all(self):
        proc = self.send("--to", "a", "nope")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.items(self.a), [])
        self.assertIn("nope", proc.stderr)
        for name in ("a", "own", "shut"):  # the message lists the folder names
            self.assertIn(name, proc.stderr)

    def test_send_own_domain_refused(self):
        proc = self.send("--to", "a", "own")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.items(self.a), [])

    def test_own_is_refused_by_samefile_not_by_name(self):
        # an unrelated effort named like the sender's records folder is not "own"
        mine = os.path.join(self.tmp, "wt", "own")
        os.makedirs(mine)
        with open(os.path.join(mine, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write(addr_text("mine-orch", ref="ref-m", token=TOKEN))
        proc = self.send("--to", "own", dir=mine)  # `own` under the root is a different effort
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len(self.items(self.own)), 1)

    def test_to_a_symlink_of_own_is_refused(self):
        link = os.path.join(self.root, "alias")
        os.symlink(self.own, link)
        proc = self.send("--to", "alias")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.items(self.own), [])

    def test_unreadable_own_address_is_bad_input_not_a_crash(self):
        with open(os.path.join(self.own, "ORCHESTRATOR"), "wb") as fh:
            fh.write(b"own-orch\nstate: online\nref: \xff\xfe\n")
        proc = self.send("--to", "a")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.items(self.a), [])

    def test_retry_line_quotes_paths_with_spaces(self):
        spaced = os.path.join(self.tmp, "a finding.md")
        shutil.copy(self.about, spaced)
        out = []

        def boom(records, seat, data, log=None):
            raise OSError("disk full")

        with mock.patch.object(notify.inbox, "write_item", boom):
            code = notify.send(self.own, TOKEN, spaced, ["a"], False, self.root, self.env, out.append)
        self.assertEqual(code, 4)
        self.assertIn("--about '%s'" % spaced, out[-1])

    def test_send_closed_skipped_exit_1(self):
        proc = self.send("--to", "a", "shut")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(len(self.items(self.a)), 1)
        self.assertEqual(self.items(self.shut), [])
        self.assertIn("skipped shut: closed", proc.stdout)

    def test_closed_race_via_before_publish(self):
        # the scan saw `a` online; it closes (through the write seam) before the write publishes
        def close_it():
            with open(os.path.join(self.a, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
                fh.write(addr_text("a-orch", state="closed"))

        def seam_after_read():
            close_it()

        out = []
        real_write = inbox.write_item

        def write_then_race(records, seat, data, log=None):
            if records == self.a:
                close_it()  # before write_item's own read: the refusal decides, not the scan
            return real_write(records, seat, data, log=log)

        with mock.patch.object(notify.inbox, "write_item", write_then_race):
            code = notify.send(self.own, TOKEN, self.about, ["a"], False, self.root, self.env, out.append)
        self.assertEqual(code, 1, out)
        self.assertIn("skipped a: closed", out)
        self.assertEqual(self.items(self.a), [])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_unwritable_receiver_failed_exit_4(self):
        os.makedirs(os.path.join(self.a, "inbox"))
        os.chmod(os.path.join(self.a, "inbox"), 0o500)
        self.addCleanup(os.chmod, os.path.join(self.a, "inbox"), 0o700)
        proc = self.send("--to", "a", "c")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"failed a: ")
        self.assertEqual(len(self.items(self.c)), 1)
        last = proc.stdout.strip().splitlines()[-1]
        self.assertTrue(last.startswith("retry: orch-notify send "), last)
        self.assertEqual(last.split(" --to ")[1].split(), ["a"], last)

    def test_duplicate_to_delivers_once(self):
        proc = self.send("--to", "a", "a")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(self.items(self.a)), 1)

    def test_rows_flushed_as_they_happen(self):
        out = []
        real = inbox.write_item
        seen = []

        def spy(records, seat, data, log=None):
            seen.append(list(out))  # what was already printed when the next write starts
            return real(records, seat, data, log=log)

        with mock.patch.object(notify.inbox, "write_item", spy):
            notify.send(self.own, TOKEN, self.about, ["a", "c"], False, self.root, self.env, out.append)
        self.assertEqual(len(seen), 2)
        self.assertTrue(any(l.startswith("wrote ") for l in seen[1]), seen[1])

    def test_send_reseating_no_doorbell(self):
        proc = self.send("--to", "c")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(self.items(self.c)), 1)
        self.assertRegex(proc.stdout, r"to c; no doorbell: .*reseating")
        self.assertNotIn("SendMessage", proc.stdout)

    def test_send_no_address_no_doorbell(self):
        proc = self.send("--to", "b")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(self.items(self.b)), 1)
        self.assertRegex(proc.stdout, r"to b; no doorbell: no address")

    def test_all_excludes_own_closed_and_no_address(self):
        proc = self.send("--all")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(len(self.items(self.a)), 1)
        self.assertEqual(len(self.items(self.c)), 1)
        for path in (self.own, self.shut, self.b):
            self.assertEqual(self.items(path), [])
        self.assertIn("skipped b: no address", proc.stdout)
        self.assertIn("skipped shut: closed", proc.stdout)
        self.assertRegex(proc.stdout, r"to a \(since %s\)" % re.escape(SINCE))

    def test_all_excludes_own_through_relative_slash_and_symlink(self):
        variants = [self.own + "/", os.path.join(self.root, "own", "..", "own") + "/"]
        link = os.path.join(self.tmp, "link-to-own")
        os.symlink(self.own, link)
        variants.append(link)
        for v in variants:
            proc = self.send("--all", dir=v)
            self.assertIn(proc.returncode, (0, 1), (v, proc.stdout, proc.stderr))
            self.assertEqual(self.items(self.own), [], v)
        rel = os.path.relpath(self.own, self.tmp)
        proc = self.run_cli("send", "--dir", rel, "--token", TOKEN, "--about", self.about, "--all", cwd=self.tmp)
        self.assertEqual(self.items(self.own), [], proc.stderr)

    def test_all_excludes_own_case_variant(self):
        probe = os.path.join(self.root, "OWN")
        if not os.path.exists(probe):
            self.skipTest("case-sensitive filesystem")
        self.send("--all", dir=probe)
        self.assertEqual(self.items(self.own), [])

    def test_root_as_symlink_and_relative(self):
        link = os.path.join(self.tmp, "rootlink")
        os.symlink(self.root, link)
        proc = subprocess.run([sys.executable, CLI, "send", "--dir", self.own, "--token", TOKEN, "--about",
                               self.about, "--to", "a", "--root", link], capture_output=True, text=True,
                              env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = subprocess.run([sys.executable, CLI, "send", "--dir", self.own, "--token", TOKEN, "--about",
                               self.about, "--all", "--root", "root"], capture_output=True, text=True,
                              env=self.env, cwd=self.tmp)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertEqual(self.items(self.own), [])

    def test_token_wrong_reseating_closed_exit_3(self):
        proc = self.send("--to", "a", token="wrong")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("token", proc.stderr)
        with open(os.path.join(self.own, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write(addr_text("own-orch", state="reseating", token=TOKEN))
        proc = self.send("--to", "a")
        self.assertEqual(proc.returncode, 3)
        self.assertIn("reseating", proc.stderr)
        with open(os.path.join(self.own, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write(addr_text("own-orch", state="closed", token=TOKEN))
        proc = self.send("--to", "a")
        self.assertEqual(proc.returncode, 3)
        self.no_writes_anywhere()

    def test_label_sanitised(self):
        long_name = "9" + "x y" * 23 + "z" * 2  # a leading digit, spaces, over 64 characters
        path = self.domain(long_name, addr_text("long-orch", ref="ref-long", token=TOKEN))
        proc = self.send("--to", "a", dir=path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for item in self.items(self.a):
            m = inbox.ITEM_RE.match(item)
            self.assertTrue(m, item)
            self.assertTrue(inbox.SEAT_RE.fullmatch(m.group("seat")), m.group("seat"))
            self.assertLessEqual(len(m.group("seat")), 64)
            self.assertTrue(m.group("seat").startswith("peer-"))
        # the not-scanned fallback: a dot-name folder
        dot = os.path.join(self.root, ".x y" + "q" * 70)
        os.makedirs(dot)
        with open(os.path.join(dot, "ORCHESTRATOR"), "w", encoding="utf-8") as fh:
            fh.write(addr_text("dot-orch", ref="ref-dot", token=TOKEN))
        proc = self.send("--to", "c", dir=dot)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        m = inbox.ITEM_RE.match(self.items(self.c)[0])
        self.assertTrue(inbox.SEAT_RE.fullmatch(m.group("seat")), m.group("seat"))
        self.assertLessEqual(len(m.group("seat")), 64)

    def test_is_peer_item(self):
        self.assertTrue(notify.is_peer_item("peer-own-20261203T100000.000000Z-1-ab.md"))
        self.assertTrue(notify.is_peer_item("/some/dir/peer-own-20261203T100000.000000Z-1-ab.md"))
        self.assertFalse(notify.is_peer_item("seat-a-20261203T100000.000000Z-1-ab.md"))
        self.assertFalse(notify.is_peer_item("xpeer-a-20261203T100000.000000Z-1-ab.md"))

    def test_about_missing_or_empty_refused(self):
        proc = self.run_cli("send", "--dir", self.own, "--token", TOKEN, "--about", os.path.join(self.tmp, "no"),
                            "--to", "a")
        self.assertEqual(proc.returncode, 2)
        empty = os.path.join(self.tmp, "empty.md")
        open(empty, "w").close()
        proc = self.run_cli("send", "--dir", self.own, "--token", TOKEN, "--about", empty, "--to", "a")
        self.assertEqual(proc.returncode, 2)
        self.no_writes_anywhere()

    def test_to_and_all_are_exclusive_and_one_is_required(self):
        self.assertEqual(self.send().returncode, 2)
        self.assertEqual(self.send("--to", "a", "--all").returncode, 2)


class Stalled(NotifyCase):
    """A receiver whose address has stood `reseating` past its bound: the row says so and a `stalled:` line follows."""

    def test_past_its_bound_is_named_for_the_partner(self):
        self.standard()
        self.domain("st", addr_text("st-orch", state="reseating", ref="ref-st") + "bound_minutes: 20\n")
        proc = self.send("--to", "st")
        self.assertEqual(proc.returncode, 0, proc.stderr)  # the item was written: the exit table counts writes
        self.assertEqual(len(self.items(os.path.join(self.root, "st"))), 1)
        self.assertRegex(proc.stdout, r"to st; no doorbell: its hand-over is stalled \(reseating since %s, past its "
                                      r"20-minute bound\)\n" % re.escape(SINCE))
        self.assertIn("stalled: st has no orchestrator and none is coming: tell your partner", proc.stdout)
        self.assertNotIn("SendMessage", proc.stdout)

    def test_within_its_bound_stays_the_quiet_skip(self):  # the control: the same address with a bound not yet reached
        self.standard()
        self.domain("st", addr_text("st-orch", state="reseating") + "bound_minutes: %d\n" % (60 * 24 * 365 * 50))
        proc = self.send("--to", "st")
        self.assertIn("to st; no doorbell: the orchestrator is reseating", proc.stdout)
        self.assertNotIn("stalled", proc.stdout)

    def test_under_all_too(self):
        self.standard()
        self.domain("st", addr_text("st-orch", state="reseating") + "bound_minutes: 20\n")
        proc = self.send("--all")
        self.assertIn("stalled: st has no orchestrator", proc.stdout)
        self.assertNotIn("stalled: c ", proc.stdout)  # c is reseating with no bound: nothing to judge

    def test_a_bound_too_large_to_judge_loses_no_receiver(self):  # planted: a 400-digit bound on one receiver
        self.standard()
        self.domain("a0", addr_text("a0-orch", state="reseating") + "bound_minutes: %s\n" % ("9" * 400))
        proc = self.send("--all")
        self.assertEqual(proc.returncode, 1, proc.stderr)  # 1: b has no address under --all; no traceback
        self.assertNotIn("Traceback", proc.stderr)
        self.assertRegex(proc.stdout, r"to a0 \(since [^)]*\); no doorbell: the orchestrator is reseating")
        self.assertIn("skipped shut: closed", proc.stdout)  # a receiver after it (domains run in name order)
        self.assertLess(proc.stdout.index("to a0 "), proc.stdout.index("skipped shut"))

    def test_a_name_with_an_escape_prints_without_it(self):  # planted: a folder name carrying a terminal escape
        self.standard()
        self.domain("x\x1b[31my", addr_text("x-orch", state="reseating") + "bound_minutes: 20\n")
        proc = self.send("--all")
        self.assertIn("stalled: x?[31my has no orchestrator", proc.stdout)  # as the footer prints it
        self.assertNotIn("stalled: x\x1b", proc.stdout)


class StaleTarget(NotifyCase):
    """A doorbell whose target may be from before a restart: the plugin's session-state file for the address's
    `session:` says the session ended, or its process started after the address file was last written."""

    T0 = 1796000000

    def target(self, session="sess-a"):
        path = self.domain("a", addr_text("a-orch", ref="ref-a") + "session: %s\n" % session)
        os.utime(os.path.join(path, "ORCHESTRATOR"), (self.T0, self.T0))
        return path

    def state(self, session="sess-a", **fields):
        d = os.path.join(self.data, "sessions")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, session + ".json"), "w", encoding="utf-8") as fh:
            json.dump(dict({"v": 1, "session": session, "event": "stop", "at": "2026-12-01T00:00:00Z"}, **fields), fh)

    @staticmethod
    def lstart(seconds):  # the form `ps -o lstart=` prints under LC_ALL=C TZ=UTC, as the hook records it
        return time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(seconds))

    def send_a(self, *extra):
        self.own = self.domain("own", addr_text("own-orch", ref="ref-own", token=TOKEN))
        proc = self.send("--to", "a", *extra)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('SendMessage to "a-orch [ref-a]"', proc.stdout)  # the line is still printed: the name may hold
        return proc.stdout

    def test_restarted_after_the_address_was_written(self):
        self.target()
        self.state(pid=42, pid_start=self.lstart(self.T0 + 3600))
        out = self.send_a()
        self.assertIn("check: a's session restarted at %s, after its address was last written at %s: the name and "
                      "ref below may reach no live session (unchanged ones mean its holder has not re-stamped the "
                      "address); send it as printed, never to a name picked from ListAgents" % (
                          address.stamp(self.T0 + 3600), address.stamp(self.T0)), out)
        self.assertLess(out.index("check: "), out.index("SendMessage"))  # read before the line it qualifies

    def test_started_before_the_address_was_written_says_nothing(self):  # the control: a boot, then the address
        self.target()
        self.state(pid=42, pid_start=self.lstart(self.T0 - 5))
        self.assertNotIn("check:", self.send_a())

    def test_a_rename_after_the_restart_clears_it(self):
        path = self.target()
        self.state(pid=42, pid_start=self.lstart(self.T0 + 3600))
        os.utime(os.path.join(path, "ORCHESTRATOR"), (self.T0 + 3700, self.T0 + 3700))  # rewritten, `since` unchanged
        self.assertNotIn("check:", self.send_a())

    def test_a_resumed_holder_that_re_stamps_the_same_name_clears_it(self):
        # A resume keeps the name and ref; the holder re-stamps the address with them anyway (the skill's restart
        # step), through the real `address rename`, and the line goes.
        from orchlib import address
        path = self.domain("a")
        address.set_state(path, "tok-a", 0, "online", name="a-orch", ref="ref-a", session="sess-a")
        old = time.time() - 7200
        os.utime(address.address_path(path), (old, old))
        self.state(pid=42, pid_start=self.lstart(old + 3600))
        self.assertIn("check:", self.send_a())  # control: resumed after the address was written, not yet re-stamped
        address.rename(path, "tok-a", "a-orch", ref="ref-a")
        self.assertNotIn("check:", self.send_a())

    def test_a_name_with_an_escape_prints_without_it(self):  # planted: a folder name carrying a terminal escape
        path = self.domain("y\x1b[2Jz", addr_text("y-orch", ref="ref-y") + "session: sess-y\n")
        os.utime(os.path.join(path, "ORCHESTRATOR"), (self.T0, self.T0))  # written before the end below
        self.state(session="sess-y", event="end", at="2026-12-02T03:04:05Z", reason="clear")
        self.own = self.domain("own", addr_text("own-orch", ref="ref-own", token=TOKEN))
        out = self.send("--to", "y\x1b[2Jz").stdout
        self.assertIn("check: the session y?[2Jz's address names ended", out)
        self.assertNotIn("check: the session y\x1b", out)
        path = self.domain("w\x1b[2Jv", addr_text("w-orch", ref="ref-w") + "session: sess-w\n")
        os.utime(os.path.join(path, "ORCHESTRATOR"), (self.T0, self.T0))
        self.state(session="sess-w", pid=42, pid_start=self.lstart(self.T0 + 3600))
        out = self.send("--to", "w\x1b[2Jv").stdout
        self.assertIn("check: w?[2Jv's session restarted", out)
        self.assertNotIn("check: w\x1b", out)

    def test_an_end_before_the_address_was_written_says_nothing(self):  # its holder re-stamped after the end
        self.target()
        self.state(event="end", at="2026-11-29T00:00:00Z", reason="other")  # before T0, the address file's mtime
        self.assertNotIn("check:", self.send_a())
        self.state(event="end", at="not a time", reason="other")  # control: an end with no readable time still counts
        self.assertIn("check: the session a's address names ended", self.send_a())

    def test_ended_session(self):
        self.target()
        self.state(event="end", at="2026-12-02T03:04:05Z", reason="clear", pid=42, pid_start=self.lstart(self.T0 - 5))
        out = self.send_a()
        self.assertIn("check: the session a's address names ended at 2026-12-02T03:04:05Z (clear)", out)
        self.assertLess(out.index("check: "), out.index("SendMessage"))

    def test_a_character_with_no_glyph_is_not_shown_in_the_reason(self):
        self.target()
        self.state(event="end", at="2026-12-02T03:04:05Z", reason="cl\u00ad\U000e0041ear")
        self.assertIn("ended at 2026-12-02T03:04:05Z (clear)", self.send_a())

    def test_a_later_event_than_end_says_nothing(self):  # `end`, then the session resumed and took a prompt
        self.target()
        self.state(event="prompt", at="2026-12-02T03:04:05Z", pid=42, pid_start=self.lstart(self.T0 - 5))
        self.assertNotIn("check:", self.send_a())

    def test_a_compact_keeps_the_process_and_says_nothing(self):  # a compact is a SessionStart with the same process
        self.target()
        self.state(event="compact", pid=42, pid_start=self.lstart(self.T0 - 5))
        self.assertNotIn("check:", self.send_a())

    def test_a_skipped_start_record_says_nothing(self):  # best effort: no `pid_start` left to compare
        self.target()
        self.state(event="stop")
        self.assertNotIn("check:", self.send_a())

    def test_malformed_state_fields_never_break_the_send(self):
        for fields in ({"event": "end", "at": 5, "reason": ["x"]}, {"pid_start": 7}, {"pid_start": ["Thu"]},
                       {"pid_start": "Thu Dec 17 21:58:58 99999"}):
            self.target()
            self.state(**fields)
            out = self.send_a()
            if fields.get("event") == "end":
                self.assertIn("ended at ? (no reason)", out)
            else:
                self.assertNotIn("check:", out)

    def test_a_failing_check_loses_no_receiver(self):  # planted: the read raises; both items and doorbells still go
        self.own = self.domain("own", addr_text("own-orch", ref="ref-own", token=TOKEN))
        self.target()
        self.domain("b", addr_text("b-orch", ref="ref-b") + "session: sess-b\n")
        out = []
        with mock.patch.object(notify.sessionstate, "load", side_effect=ValueError("planted")):
            code = notify.send(self.own, TOKEN, self.about, ["a", "b"], False, self.root, self.env, out.append,
                               data_dir=self.data)
        self.assertEqual(code, 0)
        bells = [line for line in out if line.startswith("SendMessage")]
        self.assertEqual(len(bells), 2, out)
        self.assertIn('"a-orch [ref-a]"', bells[0])
        self.assertIn('"b-orch [ref-b]"', bells[1])
        for name in ("a", "b"):
            self.assertEqual(len(self.items(os.path.join(self.root, name))), 1, name)
        self.assertFalse([line for line in out if line.startswith("check:")])

    def test_a_session_id_with_a_path_opens_nothing_outside_sessions(self):
        self.target(session="../escape")
        os.makedirs(os.path.join(self.data, "sessions"))  # so `sessions/../escape.json` resolves to the planted file
        with open(os.path.join(self.data, "escape.json"), "w", encoding="utf-8") as fh:  # what a hand-built path reads
            json.dump({"event": "end", "at": "x", "reason": "planted"}, fh)
        self.assertNotIn("check:", self.send_a())

    def test_an_escape_in_the_reason_is_not_printed(self):
        self.target()
        self.state(event="end", at="2026-12-02T03:04:05Z", reason="cl\x1b[31mear\x07")
        out = self.send_a()
        self.assertIn("(clear)", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)

    def test_all_gives_a_reseating_receiver_no_check_line(self):
        self.target()
        self.state(pid=42, pid_start=self.lstart(self.T0 + 3600))
        self.domain("r", addr_text("r-orch", state="reseating") + "session: sess-a\n")  # same restarted session
        self.own = self.domain("own", addr_text("own-orch", ref="ref-own", token=TOKEN))
        self.domain("shut", addr_text("shut-orch", state="closed") + "session: sess-a\n")
        out = self.send("--all").stdout
        self.assertEqual(out.count("check: "), 1, out)  # a's only
        self.assertIn("check: a's session", out)

    def test_a_data_dir_flag_that_is_not_a_directory_is_refused_before_any_write(self):
        self.target()
        self.own = self.domain("own", addr_text("own-orch", ref="ref-own", token=TOKEN))
        proc = self.send("--to", "a", "--data-dir", os.path.join(self.tmp, "typo"))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr.count("\n"), 1, proc.stderr)
        self.assertIn("--data-dir is not a directory", proc.stderr)
        self.assertEqual(self.items(os.path.join(self.root, "a")), [])

    def test_no_state_file_or_no_session_line_says_nothing(self):
        self.target()
        self.assertNotIn("check:", self.send_a())
        self.domain("a", addr_text("a-orch", ref="ref-a"))  # no `session:` line
        self.state(event="end")
        self.assertNotIn("check:", self.send_a())

    def test_unparsable_pid_start_says_nothing(self):
        self.target()
        self.state(pid=42, pid_start="yesterday")
        self.assertNotIn("check:", self.send_a())

    def test_data_dir_flag_wins_over_the_environment(self):
        self.target()
        self.state(pid=42, pid_start=self.lstart(self.T0 + 3600))
        empty = os.path.join(self.tmp, "empty-data")
        os.makedirs(empty)
        self.assertNotIn("check:", self.send_a("--data-dir", empty))  # the flag names a dir with no state file
        self.assertIn("check:", self.send_a())  # control: the environment's dir holds it

    def test_process_started_reads_the_hook_form(self):
        from orchlib import sessionstate
        self.assertEqual(sessionstate.process_started({"pid_start": "Thu Dec 17 21:58:58 2026"}), 1797544738)
        self.assertEqual(sessionstate.process_started({"pid_start": "Thu Dec  3 01:02:03 2026"}), 1796259723)
        for bad in (None, 5, "", "Thu Dec 17 2026"):
            self.assertIsNone(sessionstate.process_started({"pid_start": bad}), bad)
        self.assertIsNone(sessionstate.process_started(None))


class OriginLine(unittest.TestCase):
    STAMP = "20261210T000000.000000Z-1-ab.md"

    def test_a_peer_item_names_its_label(self):
        line = notify.origin_line("/r/inbox/peer-some-domain-" + self.STAMP)
        self.assertTrue(line.startswith("origin: peer item named as from some-domain "), line)

    def test_other_items_and_unparsed_names_get_no_domain(self):
        self.assertIsNone(notify.origin_line("/r/inbox/seat-a-" + self.STAMP))
        for name in ("peer-x.md", "peer--" + self.STAMP, "peer-bad name-" + self.STAMP):
            self.assertTrue(notify.origin_line("/r/inbox/" + name).startswith("origin: peer item (the name did not parse"),
                            name)


class Match(NotifyCase):
    GOOD = "repo: acme/widgets\nnow: %s\nwants: findings\nkeywords: widgets\nupdated: 2026-12-03\n"

    def setUp(self):
        super().setUp()
        self.standard()

    def test_match_ranks_and_writes_nothing(self):
        self.domain("a", scope_text=self.GOOD % ("release checks " + "x" * 80))
        self.domain("c", scope_text="repo: other/thing\nnow: widgets release\nwants: z\n")
        self.domain("shut", scope_text="repo: acme/widgets\nnow: x\nwants: y\nkeywords: widgets\n")
        self.domain("d_bad", addr_text("bad-orch", state="bogus"), scope_text="this is prose\n")
        proc = self.run_cli("match", "--dir", self.own, "--words", "widgets release")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[0].startswith("root: %s, " % self.root), lines[0])
        self.assertIn("private data", lines[1])
        rows = [l for l in lines[2:] if re.match(r"^\d+ ", l)]
        self.assertEqual([r.split()[1] for r in rows][:3], ["a", "shut", "c"])
        a_row = [r for r in rows if r.split()[1] == "a"][0]
        self.assertNotIn("x" * 70, a_row)  # now truncated
        self.assertIn("matched: widgets", a_row)
        self.assertRegex(a_row, r"\(scope \d+[smhd]\)")
        self.assertTrue(any(re.match(r"^0 b none no scope file", r) for r in rows), rows)
        self.assertTrue(any(re.match(r"^0 d_bad unreadable scope unreadable: ", r) for r in rows), rows)
        self.assertFalse(any(" None" in r or r.endswith("  ") for r in rows), rows)
        ready = [l for l in lines if l.startswith("orch-notify send ")]
        self.assertEqual(len(ready), 1)
        picked = ready[0].split(" --to ")[1].split()
        self.assertEqual(picked[0], "a")
        self.assertNotIn("shut", picked)  # closed
        self.assertNotIn("own", picked)
        self.no_writes_anywhere()

    def test_a_closed_top_score_does_not_empty_the_ready_line(self):
        self.domain("shut", scope_text="repo: acme/widgets\nnow: x\nwants: y\nkeywords: widgets\n")  # closed, high
        self.domain("c", scope_text="repo: o/r\nnow: widgets\nwants: y\n")                           # open, 1
        proc = self.run_cli("match", "--dir", self.own, "--words", "widgets")
        ready = [l for l in proc.stdout.splitlines() if l.startswith("orch-notify send ")]
        self.assertEqual(len(ready), 1, proc.stdout)
        self.assertEqual(ready[0].split(" --to ")[1].split(), ["c"])

    def test_ready_line_keeps_only_at_least_half_the_top_score(self):
        self.domain("a", scope_text="repo: acme/widgets\nnow: x\nwants: y\n")        # 4
        self.domain("c", scope_text="repo: o/r\nnow: widgets\nwants: y\n")           # 1
        proc = self.run_cli("match", "--dir", self.own, "--words", "widgets")
        ready = [l for l in proc.stdout.splitlines() if l.startswith("orch-notify send ")][0]
        self.assertEqual(ready.split(" --to ")[1].split(), ["a"])

    def test_no_candidate_prints_no_send_line(self):
        proc = self.run_cli("match", "--dir", self.own, "--words", "zzzz")
        self.assertEqual(proc.returncode, 0)
        self.assertFalse([l for l in proc.stdout.splitlines() if l.startswith("orch-notify send ")])


class ScopeCmd(NotifyCase):
    def test_scope_check_and_template(self):
        self.standard()
        proc = self.run_cli("scope", "--dir", self.own, "--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)  # no file: reported, not an error
        self.assertIn("no scope file", proc.stdout)
        tmpl = self.run_cli("scope", "--dir", self.own, "--template")
        self.assertEqual(tmpl.returncode, 0)
        self.assertIn("own", tmpl.stdout)
        with open(os.path.join(self.own, "SCOPE.md"), "w", encoding="utf-8") as fh:
            fh.write("repo: none\nnow: x\nwants: y\nowner: z\n")
        proc = self.run_cli("scope", "--dir", self.own, "--check")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("OK", proc.stdout)
        self.assertIn("owner", proc.stdout)  # the warning
        with open(os.path.join(self.own, "SCOPE.md"), "w", encoding="utf-8") as fh:
            fh.write("repo: none\nnow: x\n")
        proc = self.run_cli("scope", "--dir", self.own, "--check")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("wants", proc.stdout + proc.stderr)

    def test_scope_write_creates_the_template_and_prints_the_path(self):
        self.standard()
        proc = self.run_cli("scope", "--dir", self.own, "--write")
        path = os.path.join(self.own, "SCOPE.md")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), path)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertEqual(text, self.run_cli("scope", "--dir", self.own, "--template").stdout)
        self.assertIn("<what this effort is working on now", text)  # the placeholders stay for the orchestrator to fill

    def test_scope_write_never_overwrites_a_filled_in_scope(self):
        self.standard()
        path = os.path.join(self.own, "SCOPE.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("repo: none\nnow: real work\nwants: y\n")
        proc = self.run_cli("scope", "--dir", self.own, "--write")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
        self.assertIn("already exists", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        with open(path, encoding="utf-8") as fh:
            self.assertIn("real work", fh.read())

    def test_scope_write_into_a_missing_folder_is_bad_input(self):
        proc = self.run_cli("scope", "--dir", os.path.join(self.tmp, "nope"), "--write")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_scope_template_still_only_prints(self):
        self.standard()
        self.run_cli("scope", "--dir", self.own, "--template")
        self.assertFalse(os.path.exists(os.path.join(self.own, "SCOPE.md")))

    def test_scope_flags_are_mutually_exclusive(self):
        self.standard()
        self.assertEqual(self.run_cli("scope", "--dir", self.own, "--write", "--template").returncode, 2)


if __name__ == "__main__":
    unittest.main()

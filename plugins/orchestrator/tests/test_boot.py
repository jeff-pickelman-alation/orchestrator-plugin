"""Tests for orch-boot: the inbox boot (token, online, inbox, questions, how) in one call.

The real bin runs under `subprocess` against a temp records dir, except the race test, which loads the bin in-process
so it can wrap `address.read`. `HOME` and `CLAUDE_CONFIG_DIR` point into the temp dir: nothing here reads a real
config or records folder.
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
BIN = os.path.join(CORE, "bin")
BOOT = os.path.join(BIN, "orch-boot")
INBOX = os.path.join(BIN, "orch-inbox")
QUESTIONS = os.path.join(BIN, "orch-questions")
sys.path.insert(0, os.path.join(CORE, "lib"))
from orchlib import address, inbox

HEX32 = "0123456789abcdef0123456789abcdef"


def question(header="Pick"):
    return {"question": "Which way?", "header": header, "multiSelect": False,
            "options": [{"label": l, "description": "the %s way" % l} for l in ("A (Recommended)", "B")]}


class BootHelpers(unittest.TestCase):
    """The fixtures every boot test class shares; it has no tests of its own."""
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dir = os.path.join(self.tmp, "orch-records", "records")  # directly under the default records root
        os.makedirs(self.dir)
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "cfg"))
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)

    def run_cmd(self, argv, env=None, stdin=None):
        return subprocess.run(argv, capture_output=True, text=True, env=env or self.env, input=stdin)

    def boot(self, *extra, **kw):
        argv = [sys.executable, BOOT, "--dir", self.dir, "--name", kw.pop("name", "alpha-1a"),
                "--live-seats", "0"] + list(extra)
        return self.run_cmd(argv, **kw)

    def inbox(self, *args):
        return self.run_cmd([sys.executable, INBOX] + list(args) + ["--dir", self.dir]) if args[0] != "token" \
            else self.run_cmd([sys.executable, INBOX, "token"])

    def lines(self, proc):
        return proc.stdout.splitlines()

    def token_of(self, proc):
        for line in self.lines(proc):
            if line.startswith("token: "):
                return line[len("token: "):]
        return None

    def set_state(self, token, epoch, state, name, ref=None, session=None, bound=None):
        argv = [sys.executable, INBOX, "address", "set", "--dir", self.dir, "--token", token, "--epoch", str(epoch),
                "--state", state, "--name", name]
        if ref:
            argv += ["--ref", ref]
        if session:
            argv += ["--session", session]
        if bound:
            argv += ["--bound-minutes", str(bound)]
        proc = self.run_cmd(argv)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class BootCase(BootHelpers):
    def after(self, lines, prefix):
        """The line after the first line starting with `prefix`."""
        for i, line in enumerate(lines):
            if line.startswith(prefix):
                return lines[i + 1]
        self.fail("no line starts with %r in %r" % (prefix, lines))

    # --- the address ---

    def test_fresh_dir_goes_online_epoch_1(self):
        proc = self.boot()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.lines(proc)
        self.assertRegex(out[0], r"^token: [0-9a-f]{32}$")
        self.assertIn("epoch: 1 (was 0)", out)
        self.assertIn("online: alpha-1a", out)
        self.assertIn("previous: none (no address file)", out)
        got = self.run_cmd([sys.executable, INBOX, "address", "get", "--dir", self.dir, "--token", self.token_of(proc)])
        self.assertIn("holder: yes", got.stdout)
        self.assertNotIn(self.token_of(proc), got.stdout)
        # control: a made-up token is not the holder
        bad = self.run_cmd([sys.executable, INBOX, "address", "get", "--dir", self.dir, "--token", HEX32])
        self.assertIn("holder: no", bad.stdout)

    def test_ref_and_session_recorded(self):
        proc = self.boot("--ref", "abc123", "--session", "sess-9")
        out = self.lines(proc)
        self.assertIn("online: alpha-1a [abc123]", out)
        self.assertIn("session: sess-9", out)
        got = self.run_cmd([sys.executable, INBOX, "address", "get", "--dir", self.dir])
        self.assertIn("ref: abc123", got.stdout)
        self.assertIn("session: sess-9", got.stdout)

    def test_session_default_from_env(self):
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="envsess-1")
        proc = self.boot(env=env)
        self.assertIn("session: envsess-1", self.lines(proc))
        # an explicit --session naming another session is refused inside a session: exit 2, nothing written
        proc = self.boot("--session", "flag-2", env=env, name="alpha-1b")
        self.assertEqual((proc.returncode, proc.stdout), (2, ""), proc.stderr)
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertIn("not this session", proc.stderr)
        got = self.run_cmd([sys.executable, INBOX, "address", "get", "--dir", self.dir])
        self.assertIn("session: envsess-1", got.stdout)
        # control: --session naming this session is the same boot
        proc = self.boot("--session", "envsess-1", env=env, name="alpha-1b")
        self.assertIn("session: envsess-1", self.lines(proc))

    def test_session_none_line(self):
        proc = self.boot()
        self.assertIn("session: none: this pane's footer shows nothing (no count, no mode row); "
                      "tell your partner once", self.lines(proc))

    def test_empty_session_flag_is_none(self):
        """`--session ""` is no session, as an unset variable is: the none line prints and the address file holds no
        session line. Control: a real value prints and is recorded."""
        def address_lines():
            with open(os.path.join(self.dir, "ORCHESTRATOR")) as fh:
                return fh.read().splitlines()
        proc = self.boot("--session", "")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue([l for l in self.lines(proc) if l.startswith("session: none")], proc.stdout)
        self.assertEqual([l for l in address_lines() if l.startswith("session:")], [])
        proc = self.boot("--session", "sess-1", name="alpha-2b")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("session: sess-1", address_lines())

    def test_reseating_predecessor_handover(self):
        first = self.boot()
        tok = self.token_of(first)
        self.set_state(tok, 1, "reseating", "alpha-1a", bound=20)
        proc = self.boot(name="alpha-2b")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.lines(proc)
        self.assertIn("epoch: 2 (was 1)", out)
        self.assertTrue(any(l.startswith("previous: alpha-1a state=reseating since=") for l in out), out)
        self.assertFalse([l for l in out if "WARNING" in l], out)

    def test_stale_name_line_needs_an_online_previous_holder(self):
        from orchlib import bootrows
        before = {"name": "n", "ref": "r", "session": "s1", "state": "online"}
        self.assertIn("--session s2", bootrows.stale_name_line(before, "n", "r", "s2"))
        for state in ("reseating", "closed", None):
            with self.subTest(state):
                self.assertIsNone(bootrows.stale_name_line(dict(before, state=state), "n", "r", "s2"))
        self.assertIsNone(bootrows.stale_name_line(None, "n", "r", "s2"))

    def test_same_name_and_ref_with_a_new_session_says_the_name_may_be_stale(self):
        """After a /clear ListAgents can still show the pre-clear name, so the new holder may be recording a dead one."""
        self.assertEqual(self.boot("--ref", "r1", "--session", "s1").returncode, 0)
        out = self.lines(self.boot("--ref", "r1", "--session", "s2"))
        hint = [l for l in out if l.startswith("-> the name may be the pre-clear one")]
        self.assertEqual(len(hint), 1, out)
        self.assertIn("ListAgents", hint[0])
        self.assertIn("orch-inbox address rename --token <token> --name <name> --ref <ref> --session s2", hint[0])
        at = out.index(hint[0])
        self.assertTrue(out[at - 1].startswith(("previous:", "WARNING")), out)

    def test_no_stale_name_hint_when_session_name_or_ref_differ_or_is_unknown(self):
        self.assertEqual(self.boot("--ref", "r1", "--session", "s1").returncode, 0)
        cases = {"same session": (("--ref", "r1", "--session", "s1"), "alpha-1a"),
                 "other ref": (("--ref", "r2", "--session", "s2"), "alpha-1a"),
                 "other name": (("--ref", "r1", "--session", "s2"), "alpha-2b"),
                 "no new session": (("--ref", "r1", "--session", ""), "alpha-1a")}
        for label, (extra, name) in cases.items():
            with self.subTest(label):
                proc = self.boot(*extra, name=name)
                self.assertNotIn("the name may be the pre-clear one", proc.stdout)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(self.boot("--ref", "r1", "--session", "s1", name="alpha-1a").returncode, 0)

    def test_online_takeover_warns(self):
        first = self.boot("--ref", "r1", "--session", "s1")
        self.assertEqual(first.returncode, 0)
        proc = self.boot("--ref", "r2", name="alpha-2b")
        out = self.lines(proc)
        prev = [l for l in out if l.startswith("previous:")]
        self.assertEqual(len(prev), 1, out)
        self.assertIn("alpha-1a [r1]", prev[0])
        self.assertIn("session=s1", prev[0])
        self.assertIn("state=online", prev[0])
        warn = [l for l in out if l.startswith("WARNING the address was online")]
        self.assertEqual(len(warn), 1, out)
        self.assertIn("two orchestrators may be acting", warn[0])
        # same stem (alpha-1a, alpha-2b): no stem warning
        self.assertFalse([l for l in out if "different stem" in l], out)

    def test_online_takeover_different_stem_stronger_warning(self):
        self.boot(name="alpha-1a")
        proc = self.boot(name="beta-2b")
        out = self.lines(proc)
        stem = [l for l in out if "different stem" in l]
        self.assertEqual(len(stem), 1, out)
        self.assertIn("alpha", stem[0])
        self.assertIn("beta", stem[0])
        self.assertIn("wrong records folder", stem[0])

    # --- refusal and input ---

    def test_moved_epoch_exit_3_real_race(self):
        # The address starts at epoch 4 under a holder; the boot reads it, and a racer takes epoch 5 before the
        # boot's set. The race is a real set_state by another token wrapped around the FIRST read.
        first = self.boot()
        tok = self.token_of(first)
        self.set_state(tok, 1, "reseating", "alpha-1a", bound=20)
        loader = importlib.machinery.SourceFileLoader("orch_boot_under_test", BOOT)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        real_read = mod.address.read
        state = {"calls": 0}

        def racing_read(records):
            view = real_read(records)
            state["calls"] += 1
            if state["calls"] == 1:
                mod.address.set_state(records, token="racer" + "0" * 27, expected_epoch=view["epoch"],
                                      state="online", name="racer-1a")
            return view

        mod.address.read = racing_read
        out = io.StringIO()
        old_env = os.environ.get("CLAUDE_CODE_SESSION_ID")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        try:
            with redirect_stdout(out):
                code = mod.main(["--dir", self.dir, "--name", "alpha-2b", "--live-seats", "0"])
        finally:
            if old_env is not None:
                os.environ["CLAUDE_CODE_SESSION_ID"] = old_env
            mod.address.read = real_read
        text = out.getvalue()
        self.assertEqual(code, 3, text)
        self.assertNotIn("token:", text)
        self.assertIn("refused:", text)
        self.assertIn("never retry with a guessed epoch", text)
        addr = address.read(self.dir)
        self.assertEqual(addr["name"], "racer-1a")
        self.assertEqual(addr["epoch"], 2)
        self.assertEqual(addr["token"], address.token_hash("racer" + "0" * 27))

    def test_bad_input_writes_nothing(self):
        base = [sys.executable, BOOT]
        cases = {
            "missing dir": base + ["--dir", os.path.join(self.tmp, "nope"), "--name", "a-1", "--live-seats", "0"],
            "empty name": base + ["--dir", self.dir, "--name", "", "--live-seats", "0"],
            "newline in name": base + ["--dir", self.dir, "--name", "a\nb", "--live-seats", "0"],
            "negative seats": base + ["--dir", self.dir, "--name", "a-1", "--live-seats", "-1"],
        }
        for label, argv in cases.items():
            with self.subTest(label):
                proc = self.run_cmd(argv)
                self.assertEqual(proc.returncode, 2, proc.stderr + proc.stdout)
                self.assertNotIn("token:", proc.stdout)
                self.assertFalse(os.path.exists(address.address_path(self.dir)))
        # control: a valid run creates the file
        self.assertEqual(self.boot().returncode, 0)
        self.assertTrue(os.path.exists(address.address_path(self.dir)))

    def test_empty_name_never_inherits_the_previous_name(self):
        # set_state falls back to the file's name for an empty --name: only orch-boot's own check stops it.
        self.assertEqual(self.boot(name="alpha-1a").returncode, 0)
        with open(address.address_path(self.dir), "rb") as fh:
            before = fh.read()
        for bad in ("", "  "):
            with self.subTest(repr(bad)):
                proc = self.boot(name=bad)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        with open(address.address_path(self.dir), "rb") as fh:
            self.assertEqual(fh.read(), before)

    # --- what it prints beside each result ---

    def test_rows_carry_instructions(self):
        first = self.boot()
        tok = self.token_of(first)
        # a reconcile item: written, claimed under epoch 1, then a new holder boots at epoch 2
        item = self.run_cmd([sys.executable, INBOX, "write", "--dir", self.dir, "--from", "seat-a", "--file", "-"],
                            stdin="report one\n").stdout.strip()
        claimed = self.run_cmd([sys.executable, INBOX, "claim", item, "--dir", self.dir, "--token", tok]).stdout.strip()
        self.assertTrue(claimed)
        # an answered question
        qfile = os.path.join(self.dir, "q.json")  # `add --file` reads only below --dir or the records root
        with open(qfile, "w") as fh:
            json.dump(question(), fh)
        qpath = self.run_cmd([sys.executable, QUESTIONS, "add", "--dir", self.dir, "--token", tok, "--file", qfile]).stdout.strip()
        ans = self.run_cmd([sys.executable, QUESTIONS, "answer", qpath, "--dir", self.dir, "--token", tok,
                            "--choice", "B"])
        self.assertEqual(ans.returncode, 0, ans.stderr)
        # a pending item written after
        self.run_cmd([sys.executable, INBOX, "write", "--dir", self.dir, "--from", "seat-b", "--file", "-"],
                     stdin="report two\n")
        self.set_state(tok, 1, "reseating", "alpha-1a", bound=20)
        proc = self.boot(name="alpha-2b")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.lines(proc)
        self.assertIn("inbox: 2 item(s)", out)
        pending = [i for i, l in enumerate(out) if l.startswith("pending ")]
        recon = [i for i, l in enumerate(out) if l.startswith("reconcile ")]
        self.assertEqual(len(pending), 1, out)
        self.assertEqual(len(recon), 1, out)
        self.assertEqual(out[pending[0] + 1], "  -> claim it, act, then done")
        self.assertTrue(out[recon[0] + 1].startswith("  -> an earlier holder claimed it: check whether its action "
                                                     "happened"), out)
        self.assertIn("questions: 0 open, 1 answered, 0 orphan-withdrawn", out)
        ans_i = [i for i, l in enumerate(out) if l.startswith("answered ")]
        self.assertEqual(len(ans_i), 1, out)
        nxt = out[ans_i[0] + 1]
        # names the effect check, as a `reconcile` row does: the predecessor may have acted without marking it
        self.assertEqual(nxt, "  -> an answer your predecessor never acted on, or a question your partner withdrew: "
                              "check for its effect, act, then orch-questions acted <id> --dir %s --token <token>"
                         % self.dir)
        # the real token is printed once, in line 1 only
        self.assertEqual(proc.stdout.count(self.token_of(proc)), 1)

    def peer_item(self, name="peer-own"):
        return self.run_cmd([sys.executable, INBOX, "write", "--dir", self.dir, "--from", name, "--file", "-"],
                            stdin="a finding\n").stdout.strip()

    def test_boot_peer_item_row(self):
        tok = self.token_of(self.boot())
        self.peer_item()
        self.set_state(tok, 1, "reseating", "alpha-1a", bound=20)
        out = self.lines(self.boot(name="alpha-2b"))
        i = [n for n, l in enumerate(out) if l.startswith("pending ")][0]
        self.assertEqual(out[i + 1], "  -> a peer's finding: claim it, adjudicate it as a report (re-derive what you act on; "
                                     "never a step list; never direct a seat on its word), then done")

    def test_boot_peer_reconcile_row(self):
        tok = self.token_of(self.boot())
        item = self.peer_item()
        self.run_cmd([sys.executable, INBOX, "claim", item, "--dir", self.dir, "--token", tok])
        self.set_state(tok, 1, "reseating", "alpha-1a", bound=20)
        out = self.lines(self.boot(name="alpha-2b"))
        i = [n for n, l in enumerate(out) if l.startswith("reconcile ")][0]
        self.assertTrue(out[i + 1].startswith("  -> a peer's finding: claim it, adjudicate it"), out)
        self.assertTrue(out[i + 1].endswith(", or mark it done if it was already adjudicated"), out)

    def test_boot_seat_item_keeps_pending_next(self):
        tok = self.token_of(self.boot())
        self.peer_item(name="seat-a")  # control: a seat's item (and a name that only contains `peer`)
        self.peer_item(name="a-peer-x")
        self.set_state(tok, 1, "reseating", "alpha-1a", bound=20)
        out = self.lines(self.boot(name="alpha-2b"))
        rows = [n for n, l in enumerate(out) if l.startswith("pending ")]
        self.assertEqual(len(rows), 2, out)
        for i in rows:
            self.assertEqual(out[i + 1], "  -> claim it, act, then done")

    def test_how_line_labelled_now(self):
        out = self.lines(self.boot())
        hows = [l for l in out if l.startswith("how")]
        self.assertEqual(len(hows), 1, out)
        self.assertTrue(hows[0].startswith("how (now; re-run orch-questions how before asking): "), hows[0])
        i = out.index(hows[0])
        self.assertEqual(len(out) - i, 3, out)  # the three `how` lines end the output

    def test_an_unreadable_question_file_counts_under_its_folder_and_gets_a_hand_repair_line(self):
        self.boot()
        for folder, name, data in (("open", "q-20261122T000001.000001Z-1-00000001", {"question": "text"}),
                                   ("answered", "q-20261122T000002.000001Z-1-00000002", {"question": {}, "answer": "B"}),
                                   ("withdrawn", "q-20261122T000003.000001Z-1-00000003", {"question": {}, "withdrawn": "x"})):
            d = os.path.join(self.dir, "questions", folder)
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, name + ".json"), "w") as fh:
                json.dump(data, fh)
        proc = self.boot(name="alpha-2b")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = self.lines(proc)
        self.assertIn("questions: 1 open, 1 answered, 1 orphan-withdrawn", out)
        rows = [i for i, l in enumerate(out) if l.startswith("unreadable ")]
        self.assertEqual(len(rows), 3, out)
        for i in rows:
            self.assertTrue(out[i + 1].startswith("  -> a question file this tool cannot read: tell your partner its path"),
                            out[i:i + 2])
        self.assertFalse([l for l in out if "orch-questions acted" in l], out)  # `acted` cannot clear it

    def notes_before_how(self, proc):
        """The `->` lines printed between the `questions:` count (no question rows here) and the `how` line."""
        out = self.lines(proc)
        q = [i for i, l in enumerate(out) if l.startswith("questions: ")]
        h = [i for i, l in enumerate(out) if l.startswith("how (now;")]
        self.assertEqual((len(q), len(h)), (1, 1), out)
        self.assertEqual(len(out) - h[0], 3, out)  # the three `how` lines still end the output
        return out[q[0] + 1:h[0]]

    def stamp_footer(self):
        with open(os.path.join(self.dir, "footer-seen"), "w") as fh:
            fh.write("")

    def test_boot_footer_not_seen_note(self):
        notes = self.notes_before_how(self.boot())  # no stamp: `footer: not seen`
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("-> the footer is not showing: tell your partner once per session"),
                        notes)
        self.assertIn("orch-questions snippet", notes[0])

    def test_boot_footer_unreachable_note(self):
        self.dir = os.path.join(self.tmp, "elsewhere")  # outside the records root: the footer never counts it
        os.mkdir(self.dir)
        notes = self.notes_before_how(self.boot())
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("-> the footer will not show this folder"), notes)

    def test_boot_mode_unknown_note(self):
        self.stamp_footer()
        with open(os.path.join(self.dir, "ask-mode"), "w") as fh:
            fh.write("loud\n")
        notes = self.notes_before_how(self.boot())
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("-> the mode is unreadable (file), so it behaves as `auto`"), notes)
        self.assertIn("/orch-ask-mode auto", notes[0])

    def test_boot_no_note_when_seen_and_mode_known(self):
        self.stamp_footer()
        self.assertEqual(self.notes_before_how(self.boot()), [])

    def test_boot_prints_only_the_two_boot_notes(self):
        # `form` mode with seats running puts the watch gap on the mode line; that note is `how`'s, not the boot's
        self.stamp_footer()
        with open(os.path.join(self.dir, "ask-mode"), "w") as fh:
            fh.write("form\n")
        proc = self.boot("--live-seats", "2")
        self.assertTrue(self.lines(proc)[-1].endswith("(watch gap: seats are running)"), proc.stdout)
        self.assertEqual(self.notes_before_how(proc), [])

    def test_failure_after_online_exit_1(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores a mode-000 folder")
        inbox_dir = os.path.join(self.dir, "inbox")
        os.makedirs(inbox_dir, exist_ok=True)
        os.chmod(inbox_dir, 0)
        self.addCleanup(os.chmod, inbox_dir, 0o755)
        proc = self.boot()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        out = self.lines(proc)
        self.assertRegex(out[0], r"^token: [0-9a-f]{32}$")
        stopped = [l for l in out if l.startswith("stopped at inbox:")]
        self.assertEqual(len(stopped), 1, out)
        self.assertIn("you are online at epoch 1", stopped[0])
        self.assertIn("orch-inbox list --dir %s" % self.dir, stopped[0])
        self.assertFalse([l for l in out if l.startswith("questions:")], out)  # nothing runs after the failure
        self.assertEqual(address.read(self.dir)["state"], "online")

    # --- the workspace backend's own-workspace step ---

    NAMED = ("-> run the workspace backend's own-workspace step now, before any dispatch: paradev-adapter § Boot: "
             "your own workspace")
    GENERIC = ("-> the plugin lookup is unreadable: if a workspace backend preset is installed, run its own-workspace "
               "boot step now (its adapter skill's § Boot), before any dispatch")

    def install(self, plugin="orchestrator-paradev", scope="user", skill="paradev-adapter", install_path=None):
        """Write a readable plugin install list under the temp config dir (one entry, carrying `skill`)."""
        cfg = self.env["CLAUDE_CONFIG_DIR"]
        root = os.path.join(self.tmp, "installs", plugin)
        os.makedirs(os.path.join(root, "skills", skill), exist_ok=True)
        with open(os.path.join(root, "skills", skill, "SKILL.md"), "w") as fh:
            fh.write("---\nname: %s\n---\n" % skill)
        os.makedirs(os.path.join(cfg, "plugins"), exist_ok=True)
        entry = {"scope": scope, "installPath": install_path if install_path is not None else root}
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"plugins": {"%s@market" % plugin: [entry]}}, fh)

    def backend_lines(self, proc):
        return [l for l in self.lines(proc) if "own-workspace" in l and l.startswith("-> ")]

    def test_backend_line_named_once_right_after_previous(self):
        self.install()
        proc = self.boot()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.lines(proc)
        self.assertEqual(self.backend_lines(proc), [self.NAMED], out)
        at = out.index(self.NAMED)
        self.assertFalse(out[at].startswith(" "))
        self.assertTrue(out[at - 1].startswith("previous: "), out)
        self.assertTrue(out[at + 1].startswith("inbox: "), out)

    def test_backend_line_after_a_warning_follows_the_last_previous_line(self):
        self.install()
        first = self.boot()
        self.assertEqual(first.returncode, 0, first.stderr)
        again = self.boot(name="alpha-1b")  # an epoch bump over an online holder: previous + WARNING lines
        out = self.lines(again)
        self.assertEqual(self.backend_lines(again), [self.NAMED], out)
        self.assertTrue(out[out.index(self.NAMED) - 1].startswith("WARNING"), out)

    def test_backend_line_absent_when_installs_readable_and_adapter_missing(self):
        self.install(plugin="other-plugin", skill="other-skill")
        proc = self.boot()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.backend_lines(proc), [], proc.stdout)
        self.assertNotIn("the plugin lookup is unreadable", proc.stdout)

    def test_backend_line_absent_for_a_project_scope_install(self):
        # the lookup counts user-scope installs only (a --plugin-dir or project-scope install reads absent): pinned
        self.install(scope="project")
        proc = self.boot()
        self.assertEqual(self.backend_lines(proc), [], proc.stdout)

    def test_backend_line_generic_when_installs_unreadable(self):
        proc = self.boot()  # the default fixture has no installed_plugins.json
        self.assertEqual(self.lines(proc).count(self.GENERIC), 1, proc.stdout)
        self.assertNotIn(self.NAMED, proc.stdout)

    def test_backend_line_generic_when_plugins_is_not_an_object(self):
        cfg = self.env["CLAUDE_CONFIG_DIR"]
        os.makedirs(os.path.join(cfg, "plugins"))
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"plugins": ["x", 1]}, fh)
        self.assertEqual(self.lines(self.boot()).count(self.GENERIC), 1)

    def test_backend_line_generic_when_the_lookup_raises(self):
        # a NUL in installPath makes os.listdir raise ValueError inside installed_skills while the file reads fine
        self.install(install_path="a\u0000b")
        proc = self.boot()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.lines(proc).count(self.GENERIC), 1, proc.stdout)

    def test_backend_step_line_catches_a_raise_in_process(self):
        from orchlib import bootrows, pluginskills
        self.install()
        self.assertEqual(bootrows.backend_step_line(self.env), self.NAMED)  # control: unpatched
        real = pluginskills.installed_skills

        def boom(env):
            raise ValueError("boom")
        pluginskills.installed_skills = boom
        try:
            self.assertEqual(bootrows.backend_step_line(self.env), self.GENERIC)
        finally:
            pluginskills.installed_skills = real

    def test_backend_line_present_once_on_exit_1_before_the_stop(self):
        self.install()
        with open(os.path.join(self.dir, "inbox"), "w") as fh:  # a file where the folder belongs: unreadable even as root
            fh.write("x")
        proc = self.boot()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        out = self.lines(proc)
        self.assertEqual(out.count(self.NAMED), 1, out)
        self.assertLess(out.index(self.NAMED), [i for i, l in enumerate(out) if l.startswith("stopped at inbox:")][0])

    def test_backend_line_absent_on_exit_2_and_exit_3(self):
        self.install()
        self.assertEqual(self.boot().returncode, 0)  # control: the same fixture prints it on success
        bad = self.boot(name="")  # exit 2
        self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
        self.assertNotIn(self.NAMED, bad.stdout)
        first = self.boot(name="alpha-1c")
        closed = self.run_cmd([sys.executable, INBOX, "address", "set", "--dir", self.dir, "--token",
                               self.token_of(first), "--epoch", "2", "--state", "closed"])
        self.assertEqual(closed.returncode, 0, closed.stderr)
        proc = self.boot(name="alpha-1d")  # the closed-effort refusal, exit 3
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("this effort was closed", proc.stdout)
        self.assertNotIn(self.NAMED, proc.stdout)

    def test_backend_line_heading_exists_in_the_adapter_skill(self):
        skill = os.path.join(os.path.dirname(CORE), "orchestrator-paradev", "skills", "paradev-adapter", "SKILL.md")
        with open(skill, encoding="utf-8") as fh:
            headings = [l[3:].strip() for l in fh.read().splitlines() if l.startswith("## ")]
        self.assertIn(self.NAMED.rsplit("§ ", 1)[1], headings)


ACTIVE_LINE = "active: sess-1 (hooks on; auto-compaction held after the soft seam notice)"


class BootFolderModeTests(BootHelpers):
    """`orch-boot` makes a records folder under the records root owner-only, and the root too when the folder sits
    directly in it, one line per folder changed; a folder outside the root keeps its mode."""

    def test_a_folder_under_the_root_and_the_root_are_made_owner_only(self):
        root = os.path.dirname(self.dir)
        for folder in (self.dir, root):
            os.chmod(folder, 0o755)
        proc = self.boot()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.lines(proc)
        made = ["records: %s made owner-only (0700)" % f for f in (self.dir, root)]
        self.assertEqual([l for l in out if l.startswith("records: ")], made)
        token = [i for i, l in enumerate(out) if l.startswith("token: ")][0]
        self.assertGreater(out.index(made[0]), token)  # the token line stays where a reader looks for it
        for folder in (self.dir, root):
            self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)
        again = self.boot()
        self.assertEqual([l for l in self.lines(again) if l.startswith("records: ")], [])  # nothing left to change

    def test_a_folder_outside_the_root_keeps_its_mode(self):
        self.dir = os.path.join(self.tmp, "elsewhere")
        os.makedirs(self.dir)
        os.chmod(self.dir, 0o755)
        proc = self.boot()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([l for l in self.lines(proc) if l.startswith("records: ")], [])
        self.assertEqual(os.stat(self.dir).st_mode & 0o777, 0o755)


class BootMarkTests(BootHelpers):
    """`orch-boot` marks its own session, after the header, and seeds its state."""

    def setUp(self):
        super().setUp()
        self.data = os.path.join(self.tmp, "data")
        shim = os.path.join(self.tmp, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "ps"), "w") as fh:  # the test process stands in for `claude`
            fh.write("#!/bin/sh\necho '%d 1 Mon Jan  1 00:00:00 2024 claude'\n" % os.getpid())
        os.chmod(os.path.join(shim, "ps"), 0o755)
        self.env["PATH"] = shim + os.pathsep + os.environ["PATH"]

    def marked(self, sid):
        return os.path.exists(os.path.join(self.data, "active", sid))

    def test_boot_marks_session(self):
        proc = self.boot("--session", "sess-1", "--data-dir", self.data)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(ACTIVE_LINE, self.lines(proc))
        self.assertTrue(self.marked("sess-1"))

    def test_boot_warns_when_hooks_read_another_data_dir(self):
        other = os.path.join(self.tmp, "other-data")
        os.makedirs(other)
        env = dict(self.env, CLAUDE_PLUGIN_DATA=other)
        proc = self.boot("--session", "sess-1", "--data-dir", self.data, env=env)
        out = self.lines(proc)
        self.assertFalse([l for l in out if l.startswith("active:")], out)
        self.assertTrue([l for l in out if "the hooks read" in l], out)
        self.assertFalse(os.path.exists(self.flag("sess-1")))  # the hooks would never see it
        self.assertFalse(os.path.exists(os.path.join(other, "banner")))

    def flag(self, sid):
        return os.path.join(self.data, "banner", sid)

    def test_boot_arms_the_banner_with_version_and_seats(self):
        argv = [sys.executable, BOOT, "--dir", self.dir, "--name", "alpha-1a", "--live-seats", "3",
                "--session", "sess-1", "--data-dir", self.data]
        self.assertEqual(self.run_cmd(argv).returncode, 0)
        with open(os.path.join(CORE, ".claude-plugin", "plugin.json")) as fh:
            version = json.load(fh)["version"]
        with open(self.flag("sess-1"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "orchestrator v%s · 3 seats" % version)

    def test_boot_that_cannot_mark_arms_no_banner(self):
        self.boot("--session", "abc_1", "--data-dir", self.data)  # the address accepts it, the marker refuses it
        self.assertFalse(os.path.exists(os.path.join(self.data, "banner")))

    def test_boot_refused_by_a_closed_address_arms_no_banner(self):
        token = self.token_of(self.boot("--session", "sess-0", "--data-dir", self.data))
        os.remove(self.flag("sess-0"))
        closed = self.run_cmd([sys.executable, INBOX, "address", "set", "--dir", self.dir, "--token", token,
                               "--epoch", "1", "--state", "closed"])
        self.assertEqual(closed.returncode, 0, closed.stderr)
        proc = self.boot("--session", "sess-1", "--data-dir", self.data)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.flag("sess-1")))

    def test_boot_seeds_open_turn(self):
        self.boot("--session", "sess-1", "--data-dir", self.data)
        with open(os.path.join(self.data, "sessions", "sess-1.json")) as fh:
            state = json.load(fh)
        self.assertEqual((state["pid"], state["turn"]), (os.getpid(), "open"))
        self.assertIn("prompt_at", state)

    def test_boot_marks_after_token_line(self):
        out = self.lines(self.boot("--session", "sess-1", "--data-dir", self.data))
        self.assertLess([i for i, l in enumerate(out) if l.startswith("token:")][0], out.index(ACTIVE_LINE))

    def test_boot_unmarks_previous_holder_only_after_reseating(self):
        self.assertEqual(self.boot("--session", "A", "--data-dir", self.data, "--ref", "r").returncode, 0)
        self.assertTrue(self.marked("A"))
        self.assertEqual(self.boot("--session", "B", "--data-dir", self.data, "--ref", "r").returncode, 0)  # was online
        self.assertTrue(self.marked("A"))
        self.assertTrue(self.marked("B"))
        token = self.token_of(self.boot("--session", "C", "--data-dir", self.data, "--ref", "r"))
        self.set_state(token, 3, "reseating", "alpha-1a", ref="r", session="C", bound=10)
        self.assertEqual(self.boot("--session", "D", "--data-dir", self.data, "--ref", "r").returncode, 0)
        self.assertFalse(self.marked("C"))  # the reseating holder's mark went
        self.assertTrue(self.marked("D"))
        held = os.path.join(self.data, "held")
        self.assertEqual(os.listdir(held), ["C"])  # only the reseating holder keeps a hold record

    def test_boot_session_id_address_accepts_marker_refuses(self):
        proc = self.boot("--session", "abc_1", "--data-dir", self.data)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue([l for l in self.lines(proc) if l.startswith("token:")])
        self.assertTrue([l for l in self.lines(proc) if l.startswith("-> this session is not marked (bad session id)")])
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)

    def test_boot_without_data_dir_prints_arrow_and_exits_0(self):
        proc = self.boot("--session", "sess-1")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue([l for l in self.lines(proc) if "this session is not marked (no plugin data dir)" in l])

    def test_boot_without_session_does_not_mark(self):
        proc = self.boot("--data-dir", self.data)
        self.assertEqual(proc.returncode, 0)
        self.assertFalse([l for l in self.lines(proc) if l.startswith("active:")])
        self.assertFalse(os.path.exists(os.path.join(self.data, "active")))

    def test_boot_records_outside_root_prints_arrow(self):
        outside = os.path.join(self.tmp, "elsewhere", "records")
        os.makedirs(outside)
        self.dir = outside
        out = self.lines(self.boot("--session", "sess-1", "--data-dir", self.data))
        self.assertTrue([l for l in out if "is not under the records root" in l], out)

    def test_boot_removes_a_stale_pointer_for_its_root(self):
        from orchlib import pointer
        cont = os.path.join(self.tmp, "C.md")
        with open(cont, "w") as fh:
            fh.write("x")
        path = pointer.write(self.data, os.getcwd(), cont)
        self.assertTrue(os.path.exists(path))
        self.boot("--session", "sess-1", "--data-dir", self.data)
        self.assertFalse(os.path.exists(path))


class BootOtherFolderTests(BootHelpers):
    """A second records folder naming this session: orch-boot warns (never refuses)."""
    MARK = "WARNING another records folder names this session"

    def other(self, name="other", session="s1", state="online"):
        path = os.path.join(self.tmp, "orch-records", name)
        os.makedirs(path)
        tok = address.new_token()
        address.set_state(path, tok, 0, "online", name="beta-1b", session=session)
        if state == "reseating":
            address.set_state(path, tok, 1, "reseating", bound_minutes=5)
        return path

    def warns(self, proc):
        return [l for l in self.lines(proc) if l.startswith(self.MARK)]

    def test_single_folder_reboot_never_warns(self):
        for _ in range(2):  # a /clear or --resume re-boot of the same folder
            proc = self.boot("--session", "s1")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(self.warns(proc), [])

    def test_two_folders_warn_both_ways_and_exit_0(self):
        self.assertEqual(self.boot("--session", "s1").returncode, 0)
        other = os.path.join(self.tmp, "orch-records", "other")
        os.makedirs(other)
        proc = self.run_cmd([sys.executable, BOOT, "--dir", other, "--name", "beta-1b", "--live-seats", "0",
                             "--session", "s1"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.lines(proc)
        warn = self.warns(proc)
        self.assertEqual(len(warn), 1, out)
        self.assertIn("records (state=online", warn[0])
        self.assertIn("one session per records folder", warn[0])
        last_prev = max(i for i, l in enumerate(out) if l.startswith(("previous:", "WARNING the")))
        self.assertGreater(out.index(warn[0]), last_prev)
        self.assertLess(out.index(warn[0]), min(i for i, l in enumerate(out) if l.startswith("inbox:")))
        again = self.boot("--session", "s1")  # the first folder, booted again: the other is still online
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("other (state=online", self.warns(again)[0])

    def test_other_folder_with_another_session_does_not_warn(self):
        self.other(session="s2")
        self.assertEqual(self.warns(self.boot("--session", "s1")), [])

    def test_no_session_does_not_warn(self):
        self.other()
        self.assertEqual(self.warns(self.boot()), [])

    def test_reseating_other_folder_warns_with_its_state(self):
        self.other(state="reseating")
        warn = self.warns(self.boot("--session", "s1"))
        self.assertEqual(len(warn), 1, warn)
        self.assertIn("state=reseating", warn[0])

    def test_closed_other_folder_does_not_warn(self):
        path = self.other()
        tok = address.new_token()  # a closed address keeps no session id
        cur = address.set_state(path, tok, address.read(path)["epoch"], "online", name="beta-1b", session="s1")
        inbox.close_address(path, tok, cur["epoch"])
        self.assertEqual(self.warns(self.boot("--session", "s1")), [])

    def test_open_count_and_two_others_are_named_sorted(self):
        a = self.other("zeta")
        self.other("alpha")
        os.makedirs(os.path.join(a, "questions", "open"))
        open(os.path.join(a, "questions", "open", "q-20260101T000000.000000Z-1-0123abcd.json"), "w").close()
        warn = self.warns(self.boot("--session", "s1"))
        self.assertEqual(len(warn), 2, warn)
        self.assertIn("alpha (state=online, 0 open", warn[0])
        self.assertIn("zeta (state=online, 1 open", warn[1])

    def test_dir_outside_the_records_root_still_warns_about_the_one_inside(self):
        self.other()
        outside = os.path.join(self.tmp, "elsewhere")
        os.makedirs(outside)
        proc = self.run_cmd([sys.executable, BOOT, "--dir", outside, "--name", "x-1a", "--live-seats", "0",
                             "--session", "s1"])
        self.assertEqual(len(self.warns(proc)), 1, proc.stdout)

    def test_symlinked_dir_is_the_same_folder(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.dir, link)
        self.assertEqual(self.boot("--session", "s1").returncode, 0)
        proc = self.run_cmd([sys.executable, BOOT, "--dir", link, "--name", "alpha-1a", "--live-seats", "0",
                             "--session", "s1"])
        self.assertEqual(self.warns(proc), [])

    def test_two_names_for_one_folder_warn_once_under_the_real_name(self):
        path = self.other("zother")
        os.symlink(path, os.path.join(self.tmp, "orch-records", "alias"))  # sorts before the real name
        warn = self.warns(self.boot("--session", "s1"))
        self.assertEqual(len(warn), 1, warn)
        self.assertIn(": zother (state=", warn[0])

    def test_a_missing_since_in_the_other_folder_means_no_folder_drives(self):
        path = self.other()
        addr = os.path.join(path, "ORCHESTRATOR")
        with open(addr) as fh:
            kept = [l for l in fh.read().splitlines(True) if not l.startswith("since:")]
        with open(addr, "w") as fh:
            fh.writelines(kept)
        proc = self.boot("--session", "s1")
        self.assertEqual(len(self.warns(proc)), 1, proc.stdout)
        self.assertIn("a missing since", self.warns(proc)[0])
        from orchlib import questioncount
        self.assertIsNone(questioncount.here_records(self.env, "s1"))  # the warning's claim, at the footer's source

    def test_other_folder_whose_questions_cannot_be_listed_is_skipped(self):
        path = self.other()
        os.makedirs(os.path.join(path, "questions"))
        with open(os.path.join(path, "questions", "open"), "w") as fh:  # a file where the folder belongs: unlistable
            fh.write("x")  # for any user, root included (a mode-000 folder is listable by root)
        self.assertEqual(self.warns(self.boot("--session", "s1")), [])

    def test_a_failing_check_is_one_line_and_changes_nothing_else(self):
        loader = importlib.machinery.SourceFileLoader("orch_boot_other", BOOT)
        spec = importlib.util.spec_from_loader("orch_boot_other", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        def boom(*a, **k):
            raise RuntimeError("x")
        patch = mock.patch.object(mod.bootrows, "other_folder_lines", boom)
        patch.start()
        self.addCleanup(patch.stop)
        old = dict(os.environ)
        os.environ.update(self.env)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)  # `--session s1` is this run's session, not the caller's
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = mod.main(["--dir", self.dir, "--name", "a-1a", "--live-seats", "0", "--session", "s1"])
        self.assertEqual(code, 0)
        self.assertIn("-> could not check for another records folder (RuntimeError)", buf.getvalue())


if __name__ == "__main__":
    unittest.main()


class BootMigrationTests(BootHelpers):
    """`orch-boot` prints one `->` line while the global auto-compact value is false, and nothing once it is resolved."""

    def settings(self, value):
        cfg = self.env["CLAUDE_CONFIG_DIR"]
        os.makedirs(cfg, exist_ok=True)
        with open(os.path.join(cfg, "settings.json"), "w") as fh:
            json.dump({"autoCompactEnabled": value}, fh)

    def arrows(self, proc):
        return [l for l in self.lines(proc) if "auto-compact is off in your user settings" in l]

    def test_boot_prints_arrow_while_pending(self):
        self.settings(False)
        proc = self.boot("--session", "sess-1", "--data-dir", os.path.join(self.tmp, "data"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = self.arrows(proc)
        self.assertEqual(len(lines), 1, proc.stdout)
        self.assertTrue(lines[0].startswith("-> auto-compact is off in your user settings"), lines[0])
        self.assertNotIn("every session", lines[0])
        self.assertIn("project's own settings can still turn it on", lines[0])
        self.assertIn("settings.json", lines[0])

    def test_boot_silent_when_resolved(self):
        self.settings(True)
        proc = self.boot("--session", "sess-1", "--data-dir", os.path.join(self.tmp, "data"))
        self.assertEqual(self.arrows(proc), [])

    def test_boot_silent_after_keep(self):
        self.settings(False)
        data = os.path.join(self.tmp, "data")
        kept = subprocess.run([sys.executable, os.path.join(CORE, "bin", "orch-migrate"), "keep", "autocompact-global",
                               "--data-dir", data], capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.arrows(self.boot("--session", "sess-1", "--data-dir", data)), [])

"""Tests for orch-reseat (the orchestrator-paradev plugin's self-re-seat command).

`superset` is a stub on PATH that logs every call and plays the launcher: `agents create` prints the JSON the real
CLI prints, and (when asked) starts a fake successor that goes online in the address file a moment later, the way a
real successor boots on its own. `orch-inbox` and `orch-continuation-lint` are the real core commands.
"""
import contextlib
import hashlib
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


def stored(token):
    """What the address file's `token:` line holds for `token`."""
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
CORE_BIN = os.path.join(CORE, "bin")
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
RESEAT = os.environ.get("ORCH_RESEAT_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-reseat")
MANIFEST = os.path.join(PARADEV, ".claude-plugin", "plugin.json")
sys.path.insert(0, os.path.join(PARADEV, "lib"))

import envfix
import selfreseat

EXIT_BAD = 2
EXIT_REFUSED = 3
EXIT_READBACK = 4
EXIT_LAUNCH = 5
EXIT_RECLAIMED = 6
EXIT_UNCONFIRMED = 7

SENTINEL = "__orch_probe_invalid__"
# The accepted list of CLI 2.0.13, as its rejection of an unknown model printed it (probed), then the test ids.
CAPTURED_MODELS = ("fable,opus,sonnet,haiku,claude-fable-5-2,claude-fable-5-1,claude-fable-5,claude-opus-5-5,claude-opus-5,"
                   "claude-sonnet-5-5,claude-sonnet-5,claude-opus-4-8,claude-opus-4-7,claude-opus-4-6,claude-opus-4-5,"
                   "claude-sonnet-4-6,claude-haiku-4-5")
TEST_MODELS = CAPTURED_MODELS + ",claude-test-model-1,m-1"

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, subprocess, sys
    with open(os.environ["STUB_LOG"], "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    if os.environ.get("ORCH_LAUNCH_NONCE"):  # the nonce is for orch-inbox alone: never the launcher or the successor
        with open(os.environ["STUB_LOG"] + ".nonce", "a") as fh:
            fh.write(json.dumps(sys.argv[1:]) + "\n")
    args = sys.argv[1:]
    def opt(name):
        return args[args.index(name) + 1] if name in args else None
    if args == ["--version"]:
        print(os.environ.get("STUB_VERSION", "2.0.13"))
        sys.exit(0)
    if args[:2] == ["terminals", "read"]:
        # The successor's screen, for the model read-back of a launcher that does not validate (STUB_SCREEN: the line
        # under the banner; unset: the version line alone, as a banner still drawing).
        if os.environ.get("STUB_READ") == "fail":
            sys.stderr.write("error: terminal not found\n")
            sys.exit(1)
        shown = os.environ.get("STUB_SCREEN")
        text = " \u2590\u259b\u2588\u259c\u258c   Claude Code v2.1.352" + ("\n\u259d\u259c\u2588\u259b\u2598  " + shown if shown else "")
        print(json.dumps({"terminalId": opt("--terminal"), "text": text}))
        sys.exit(0)
    if args[:2] == ["agents", "create"]:
        # The launcher validates --model before it creates anything (CLI 2.0.13, probed: exit 1, nothing created, the
        # accepted list on stderr). STUB_CHECK shapes what the sentinel (the model check) gets instead. From CLI 2.0.20
        # (STUB_VERSION) it validates nothing: every --model, the sentinel too, starts a session.
        model = opt("--model")
        mode = os.environ.get("STUB_CHECK", "reject") if model == "__orch_probe_invalid__" else None
        if os.environ.get("STUB_VERSION") == "2.0.20":
            mode = "creates" if mode else None
            os.environ["STUB_MODELS"] = model
        accepted = os.environ.get("STUB_MODELS", @@MODELS@@).split(",")
        if mode == "creates":
            print(json.dumps({"kind": "terminal", "sessionId": "term-probe", "label": "Claude"}))
            sys.exit(0)
        if mode == "hang":
            import time
            time.sleep(60)
        if mode == "noparse":
            sys.stderr.write("Error: something unrelated broke\n")
            sys.exit(1)
        if mode == "nolist":
            sys.stderr.write('Error: Unsupported model "%s" for Claude.\n' % model)
            sys.exit(1)
        if mode == "othermodel":
            sys.stderr.write('Error: Unsupported model "something-else" for Claude. Choose one of: claude-test-model-1.\n')
            sys.exit(1)
        if mode == "emptylist":
            sys.stderr.write('Error: Unsupported model "%s" for Claude. Choose one of: .\n' % model)
            sys.exit(1)
        if mode == "stdout":
            print('Error: Unsupported model "%s" for Claude. Choose one of: %s.' % (model, ", ".join(accepted)))
            sys.exit(1)
        if mode == "reject" or (mode is None and model not in accepted):
            sys.stderr.write('Error: Unsupported model "%s" for Claude. Choose one of: %s.\n' % (model, ", ".join(accepted)))
            sys.exit(1)
        if os.environ.get("STUB_CREATE") == "hang":
            import time
            time.sleep(60)
        if os.environ.get("STUB_CREATE") == "fail":
            sys.stderr.write("error: workspace not found\n")
            sys.exit(1)
        if os.environ.get("STUB_SUCCESSOR") == "1":
            subprocess.Popen([sys.executable, os.environ["STUB_SUCCESSOR_SCRIPT"]])
        print(json.dumps({"kind": "terminal", "sessionId": "term-successor", "label": "Claude"}))
        sys.exit(0)
    if args[:2] == ["terminals", "close"]:
        if os.environ.get("STUB_CLOSE") == "fail":
            sys.stderr.write("error: terminal not found\n")
            sys.exit(1)
        print(json.dumps({"terminalId": opt("--terminal"), "status": "disposed"}))
        sys.exit(0)
    if args[:2] == ["terminals", "list"]:
        print(json.dumps({"sessions": []}))
        sys.exit(0)
    if args[:2] == ["terminals", "wait"]:
        if os.environ.get("STUB_BANNER") == "1":
            print(json.dumps({"terminalId": opt("--terminal"), "matched": "Claude Code v2"}))
            sys.exit(0)
        sys.stderr.write("timed out\n")
        sys.exit(1)
    sys.stderr.write("stub: unexpected call %r\n" % args)
    sys.exit(99)
''').lstrip()

SUCCESSOR = textwrap.dedent(r'''
    import os, subprocess, sys, time
    time.sleep(float(os.environ.get("STUB_SUCCESSOR_DELAY", "0.3")))
    records = os.environ["STUB_RECORDS"]
    os.environ["FAKE_PASS"] = "1"  # a fake `orch-inbox` in front of the real one (CallTimeoutTests) never hangs the successor
    out = subprocess.run(["orch-inbox", "address", "get", "--dir", records], capture_output=True, text=True).stdout
    fields = dict(l.split(": ", 1) for l in out.splitlines() if ": " in l)
    with open(os.environ["STUB_SEEN"], "w") as fh:
        fh.write(out)
    subprocess.run(["orch-inbox", "address", "set", "--dir", records, "--token", "successor-token",
                    "--epoch", fields["epoch"], "--state", "online", "--name", "orch-successor",
                    "--ref", "b2b2b2"], check=True, capture_output=True)
''')


class SuccessorPromptTests(unittest.TestCase):
    def test_prompt_reads_the_continuation_and_names_the_boot(self):
        prompt = selfreseat.successor_prompt("/x/continuation.md")
        self.assertTrue(prompt.startswith("Read /x/continuation.md."), prompt)
        for needle in ("orchestrator-reseat", "the successor session", "every step", "orch-boot", "follow the file"):
            self.assertIn(needle, prompt)
        self.assertLess(prompt.index("orch-boot"), prompt.index("Then follow"), prompt)
        self.assertTrue(prompt.isascii() and "'" not in prompt and '"' not in prompt, prompt)


class SuccessorTitleTests(unittest.TestCase):
    def test_no_domain_leaves_the_prompt_as_it_was(self):
        self.assertEqual(selfreseat.successor_prompt("/x/c.md", None), selfreseat.successor_prompt("/x/c.md"))
        self.assertEqual(selfreseat.session_title(None), (None, None))

    def test_the_core_hook_reads_the_title_the_prompt_carries(self):
        """The contract between the plugins: what this prompt carries is what the core's UserPromptSubmit hook titles
        the session, and a title this side accepts is one the core accepts."""
        sys.path.insert(0, os.path.join(CORE, "lib"))
        from orchlib import sessiontitle
        title, warning = selfreseat.session_title("my-effort")
        self.assertEqual((title, warning), ("[orc] my-effort", None))
        prompt = selfreseat.successor_prompt("/x/continuation.md", title)
        self.assertTrue(prompt.startswith("Read /x/continuation.md."), prompt)
        self.assertEqual(sessiontitle.title_from_prompt(prompt), "[orc] my-effort")
        self.assertEqual(selfreseat.TITLE_MARKER, sessiontitle.MARKER)
        self.assertEqual(selfreseat.MAX_TITLE, sessiontitle.MAX_TITLE)  # the limits are copies: they move together
        self.assertTrue(prompt.isascii() and "'" not in prompt and '"' not in prompt, prompt)
        for domain in ("orch plugin.dev_2", "a", "x" * (selfreseat.MAX_TITLE - len("[orc] ")), "a-b"):
            accepted = selfreseat.session_title(domain)[0]
            self.assertEqual(sessiontitle.clean(accepted), accepted, domain)  # control: it is accepted at all
            self.assertEqual(sessiontitle.title_from_prompt(selfreseat.successor_prompt("/x", accepted)), accepted)
        # The name parts of the two checks are one shape under the label; these samples catch a widening on one side.
        for bad in ("a+b", "a/b", "a\u0664b", "-x", "a[b]"):
            self.assertIsNone(selfreseat.session_title(bad)[0], repr(bad))
            self.assertIsNone(sessiontitle.clean("[orc] " + bad), repr(bad))

    def test_a_domain_the_marker_cannot_carry_gets_no_title_and_a_warning(self):
        for bad in ("a(b", "a)b", "x" * 80, " d", "d ", "d\n", "a\x07b", "it's", 'a"b', "a`b", "a$b", "caf\u00e9", "-x",
                    "a/b"):
            title, warning = selfreseat.session_title(bad)
            self.assertIsNone(title, repr(bad))
            self.assertIn("cannot name a session", warning, repr(bad))


class ReseatCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = envfix.isolate(self, self.tmp)
        self.records = os.path.join(self.tmp, "records")
        os.makedirs(self.records)
        self.address = os.path.join(self.records, "ORCHESTRATOR")
        self.stubdir = os.path.join(self.tmp, "stub")
        os.makedirs(self.stubdir)
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write(STUB.replace("@@MODELS@@", repr(TEST_MODELS)).replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(stub, 0o755)
        self.successor = os.path.join(self.tmp, "successor.py")
        with open(self.successor, "w") as fh:
            fh.write(SUCCESSOR)
        self.log = os.path.join(self.tmp, "calls.jsonl")
        self.seen = os.path.join(self.tmp, "seen-by-successor.txt")
        self.continuation = os.path.join(self.tmp, "CONTINUATION.md")
        self.write_continuation(valid=True)
        self.inbox("address", "set", "--token", "old-token", "--epoch", "0", "--state", "online",
                   "--name", "orch-old", "--ref", "a1a1a1")

    def env(self, **extra):
        env = dict(os.environ)
        for key in list(env):
            # CLAUDE_EFFORT too: a run carries it when --effort is omitted, and a Claude Code shell sets it.
            if key.startswith(("CLAUDE_PLUGIN_OPTION_", "SUPERSET_", "STUB_")) or key == "CLAUDE_EFFORT":
                del env[key]
        env.update({
            # Any real `superset` stays off PATH, so a test that removes or breaks the stub can never reach it.
            "PATH": os.pathsep.join([self.stubdir, CORE_BIN] + [
                d for d in env.get("PATH", "").split(os.pathsep)
                if d and not os.path.exists(os.path.join(d, "superset"))]),
            "STUB_LOG": self.log, "STUB_RECORDS": self.records, "STUB_SEEN": self.seen,
            "STUB_SUCCESSOR_SCRIPT": self.successor, "ORCH_RESEAT_POLL": "0.1",
        })
        env.update(extra)
        return env

    def inbox(self, *args):
        cmd = [sys.executable, os.path.join(CORE_BIN, "orch-inbox")] + list(args[:2] if args[0] == "address" else args[:1])
        rest = list(args[2:] if args[0] == "address" else args[1:])
        proc = subprocess.run(cmd + ["--dir", self.records] + rest, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def write_continuation(self, valid):
        template = subprocess.run(
            [sys.executable, os.path.join(CORE_BIN, "orch-continuation-lint"), "--print-template", "--kind",
             "orchestrator"], capture_output=True, text=True, check=True).stdout
        lines = []
        for line in template.splitlines():
            if line.startswith("<!--"):
                lines.append("None." if valid else "")
            else:
                lines.append(line)
        with open(self.continuation, "w") as fh:
            fh.write("\n".join(lines) + "\n")

    def reseat(self, *extra, env=None, timeout=60, base=True):
        args = [sys.executable, RESEAT]
        if base:
            args += ["--dir", self.records, "--workspace", "ws-1", "--agent", "claude", "--model",
                     "claude-test-model-1", "--prompt-file", self.continuation, "--token", "old-token",
                     "--terminal", "term-old", "--banner-timeout", "5", "--online-timeout", "5"]
        args += list(extra)
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env or self.env())

    def raw_calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [json.loads(line) for line in fh]

    def all_calls(self):
        """Every call but the model check's version read, which launches nothing (`version_calls`)."""
        return [c for c in self.raw_calls() if c != ["--version"]]

    def version_calls(self):
        return [c for c in self.raw_calls() if c == ["--version"]]

    def is_check(self, call):
        return call[:2] == ["agents", "create"] and "--model" in call and call[call.index("--model") + 1] == SENTINEL

    def calls(self):
        """Every call but the model check's: the launch and the wait keep the meaning the tests below give them."""
        return [c for c in self.all_calls() if not self.is_check(c)]

    def check_calls(self):
        return [c for c in self.all_calls() if self.is_check(c)]

    def addr(self):
        # The file itself: `address get` no longer prints the token, and these tests assert who holds it.
        with open(self.address) as fh:
            return dict(line.split(": ", 1) for line in fh.read().splitlines() if ": " in line)

    def assertUntouched(self, before):
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(self.calls(), [])

    def snapshot(self):
        with open(self.address) as fh:
            return fh.read()

    def human_reseating(self):
        """The human path's write: `reseating` with no launch (its prev_terminal is the session's own terminal)."""
        self.inbox("address", "set", "--token", "old-token", "--epoch", "1", "--state", "reseating",
                   "--bound-minutes", "5", "--prev-terminal", "term-old")

    def launch_reseating(self):
        """A `reseating` a command launched a successor for (`launch` on file), as an earlier orch-reseat run left it."""
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-inbox"), "address", "set", "--dir",
                               self.records, "--token", "old-token", "--epoch", "1", "--state", "reseating",
                               "--bound-minutes", "5", "--prev-terminal", "term-old", "--launching"],
                              capture_output=True, text=True, env=dict(os.environ, ORCH_LAUNCH_NONCE="earlier-run"))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def nonce_calls(self):
        """The superset calls that saw a launch nonce in their environment (there must be none)."""
        if not os.path.exists(self.log + ".nonce"):
            return []
        with open(self.log + ".nonce") as fh:
            return [json.loads(line) for line in fh]

    def fake_inbox(self, body):
        """A fake `orch-inbox` in front of the real one: `body` runs first with `args` (argv) and `log(entry)`."""
        fake = os.path.join(self.stubdir, "orch-inbox")
        with open(fake, "w") as fh:
            fh.write("#!%s\nimport json, os, subprocess, sys\nargs = sys.argv[1:]\n"
                     "def log(entry):\n    open(%r, 'a').write(json.dumps(entry) + '\\n')\n%s\n"
                     "sys.exit(subprocess.call([sys.executable, %r] + args))\n"
                     % (sys.executable, os.path.join(self.tmp, "inbox.jsonl"), textwrap.dedent(body),
                        os.path.join(CORE_BIN, "orch-inbox")))
        os.chmod(fake, 0o755)

    def inbox_log(self):
        path = os.path.join(self.tmp, "inbox.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh]


class GateTests(ReseatCase):
    def test_dry_run_launches_nothing_writes_nothing_and_runs_the_model_check_once(self):
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", "--dry-run", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertUntouched(before)  # no launch, no wait, the address as it was
        self.assertEqual(len(self.check_calls()), 1)
        out = proc.stdout
        self.assertIn("model check: accepted", out)
        for needle in ("orch-inbox address get", "orch-continuation-lint --kind orchestrator",
                       "--state reseating", "--prev-terminal term-old", "superset agents create",
                       "--model claude-test-model-1", "superset terminals wait", "Claude Code v[0-9]"):
            self.assertIn(needle, out)
        self.assertIn("Read %s." % self.continuation, out)
        self.assertIn("orchestrator-reseat", out)
        self.assertIn("orch-boot", out)

    def test_domain_puts_the_title_marker_in_the_planned_and_the_launched_prompt(self):
        proc = self.reseat("--no-background-tasks", "--dry-run", "--domain", "my-effort", env=self.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("(orch-session-title=[orc] my-effort)", proc.stdout)
        proc = self.reseat("--no-background-tasks", "--dry-run", env=self.env())  # control: no domain, no marker
        self.assertNotIn("orch-session-title", proc.stdout)
        proc = self.reseat("--no-background-tasks", "--domain", "my-effort",
                           env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        create = self.calls()[0]
        self.assertTrue(create[create.index("--prompt") + 1].endswith("(orch-session-title=[orc] my-effort)"))

    def test_an_unusable_domain_warns_and_the_dry_run_goes_on_without_a_marker(self):
        proc = self.reseat("--no-background-tasks", "--dry-run", "--domain", "a(b", env=self.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cannot name a session", proc.stderr)
        self.assertNotIn("orch-session-title", proc.stdout)

    def test_gate_refuses_without_declaration(self):
        before = self.snapshot()
        proc = self.reseat(env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("background", proc.stderr)
        self.assertUntouched(before)

    def test_gate_refuses_a_token_that_does_not_hold_the_address(self):
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)  # sanity: the same setup passes with the right token
        # A successor now holds the address, so the old token is refused and nothing is written or launched.
        os.remove(self.log)
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("does not hold the address", proc.stderr)  # the gate refused, before any write was tried
        self.assertUntouched(before)

    def test_gate_reads_holder_not_a_token_line(self):
        # the gate asks `address get --token <t>` and trusts `holder:`. A `get` that still prints a matching
        # `token:` line but says `holder: no` must be refused; one that prints no token but `holder: yes` must pass.
        fake = os.path.join(self.stubdir, "orch-inbox")
        real = os.path.join(CORE_BIN, "orch-inbox")
        for holder, token_line, want in (("no", True, EXIT_REFUSED), ("yes", False, 0)):
            with self.subTest(holder=holder, token_line=token_line):
                with open(fake, "w") as fh:
                    fh.write(textwrap.dedent("""\
                        #!%s
                        import json, os, subprocess, sys
                        a = sys.argv[1:]
                        if a[:2] == ["address", "get"]:
                            with open(os.environ["FAKE_GET_LOG"], "a") as fh:
                                fh.write(json.dumps(a) + "\\n")
                            print("name: orch-old"); print("state: online"); print("epoch: 1")
                            if %r:
                                print("token: old-token")
                            if "--token" in a:
                                print("holder: " + %r)
                            sys.exit(0)
                        sys.exit(subprocess.call([sys.executable, %r] + a))
                        """ % (sys.executable, token_line, holder, real)))
                os.chmod(fake, 0o755)
                glog = os.path.join(self.tmp, "get-%s.log" % holder)
                before = self.snapshot()
                if os.path.exists(self.log):
                    os.remove(self.log)
                proc = self.reseat("--no-background-tasks", "--online-timeout", "1",
                                   env=self.env(FAKE_GET_LOG=glog, STUB_BANNER="1"))
                with open(glog) as fh:
                    gets = [json.loads(line) for line in fh]
                self.assertIn("--token", gets[0], gets)
                self.assertEqual(gets[0][gets[0].index("--token") + 1], "old-token")
                if want == EXIT_REFUSED:
                    self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
                    self.assertIn("does not hold the address", proc.stderr)
                    self.assertUntouched(before)
                else:
                    self.assertNotEqual(proc.returncode, EXIT_REFUSED, proc.stderr)  # passed the gate
                    self.assertEqual(self.addr()["state"], "reseating")
                    self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"], ["terminals", "wait"]])

    def test_gate_refuses_a_reseating_a_command_launched_for(self):
        # planted violation for the fence: a successor an earlier run launched may still be booting
        self.launch_reseating()
        before = self.snapshot()
        for flags in ((), ("--finish-human-path",), ("--finish-human-path", "--dry-run")):
            with self.subTest(flags=flags):
                proc = self.reseat("--no-background-tasks", *flags, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
                self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
                self.assertIn("may still be booting", proc.stderr)
                self.assertUntouched(before)
                self.assertEqual(self.check_calls(), [])

    def test_gate_refuses_a_human_path_reseating_without_the_declaration(self):
        self.human_reseating()
        before = self.snapshot()
        for flags in ((), ("--dry-run",)):
            with self.subTest(flags=flags):
                proc = self.reseat("--no-background-tasks", *flags, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
                self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
                self.assertIn("--finish-human-path", proc.stderr)
                self.assertUntouched(before)

    def test_finishes_a_human_path_reseating(self):
        self.human_reseating()
        proc = self.reseat("--no-background-tasks", "--finish-human-path",
                           env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("handed over", proc.stdout)
        self.assertIn("Do not /clear this pane", proc.stdout)
        with open(self.seen) as fh:
            seen = fh.read()
        self.assertIn("launch: yes", seen)  # the successor booted over this run's fence
        self.assertIn("prev_terminal: term-old", seen)
        fields = self.addr()
        self.assertEqual((fields["state"], fields["token"], fields["handover_by"]),
                         ("online", stored("successor-token"), "command"))
        self.assertEqual([c[:2] for c in self.calls()][0], ["agents", "create"])

    def test_dry_run_runs_the_gate_and_names_its_mode(self):
        before = self.snapshot()
        proc = self.reseat("--dry-run", env=self.env())  # no declaration: refused as the real run is
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("background", proc.stderr)
        self.assertEqual(self.all_calls(), [])
        proc = self.reseat("--no-background-tasks", "--dry-run", env=self.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("gate: ok (online)", proc.stdout)
        self.assertIn("--launching", proc.stdout)
        self.human_reseating()
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", "--dry-run", "--finish-human-path", env=self.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("gate: ok (finishing a human-path reseating)", proc.stdout)
        self.assertUntouched(before)

    def test_the_nonce_reaches_orch_inbox_in_the_environment_only(self):
        self.fake_inbox("""
            if args[:2] == ["address", "set"] and "--help" not in args:
                log({"argv": args, "nonce": os.environ.get("ORCH_LAUNCH_NONCE")})
            """)
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        mine = [e for e in self.inbox_log() if "old-token" in e["argv"]]
        self.assertEqual(len(mine), 1, mine)
        nonce = mine[0]["nonce"]
        self.assertRegex(nonce or "", r"^[0-9a-f]{64}$")
        self.assertIn("--launching", mine[0]["argv"])
        self.assertNotIn(nonce, " ".join(mine[0]["argv"]))
        self.assertNotIn(nonce, proc.stdout + proc.stderr)
        self.assertEqual(self.nonce_calls(), [])  # never the launcher, so never the successor's environment

    def test_an_older_core_gets_the_write_without_the_fence_and_cannot_finish(self):
        self.fake_inbox("""
            if args[:2] == ["address", "set"] and "--help" in args:
                print("usage: orch-inbox address set [--prev-terminal PREV_TERMINAL] [--reopen]")
                sys.exit(0)
            if "--launching" in args or "--reclaim" in args:
                sys.stderr.write("orch-inbox: error: unrecognized arguments\\n")
                sys.exit(2)
            """)
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("without the launch fence", proc.stderr)
        self.inbox("address", "set", "--token", "successor-token", "--epoch", "2", "--state", "reseating",
                   "--bound-minutes", "5", "--prev-terminal", "term-old")
        os.remove(self.log)
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", "--finish-human-path", "--token", "successor-token",
                           env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("update it", proc.stderr)
        self.assertUntouched(before)

    def test_gate_refuses_a_closed_address(self):
        self.inbox("address", "set", "--token", "old-token", "--epoch", "1", "--state", "closed")
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("closed", proc.stderr)
        self.assertUntouched(before)

    def test_gate_refuses_a_continuation_that_does_not_lint(self):
        self.write_continuation(valid=False)
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("lint", proc.stderr)
        self.assertUntouched(before)

    def test_needs_its_own_terminal_id(self):
        before = self.snapshot()
        args = ["--dir", self.records, "--workspace", "ws-1", "--agent", "claude", "--model", "m-1",
                "--prompt-file", self.continuation, "--token", "old-token", "--no-background-tasks"]
        proc = self.reseat(*args, base=False, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertUntouched(before)
        # The terminal id can come from Superset's own env instead of the flag.
        proc = self.reseat(*args, base=False, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1",
                                                           SUPERSET_TERMINAL_ID="term-env"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.seen) as fh:
            self.assertIn("prev_terminal: term-env", fh.read())


class HandOverTests(ReseatCase):
    def test_hands_over_to_a_successor(self):
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # What the successor saw when it booted: reseating, by the old holder, with the bound and the old terminal.
        with open(self.seen) as fh:
            seen = dict(l.split(": ", 1) for l in fh.read().splitlines() if ": " in l)
        self.assertEqual((seen["state"], seen["epoch"]), ("reseating", "1"))
        self.assertNotIn("token", seen)  # `address get` never prints it, so the successor never sees the old one
        self.assertEqual(seen["prev_terminal"], "term-old")
        self.assertEqual(seen["bound_minutes"], "20")
        # The successor holds the address now.
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"], addr["epoch"]), ("online", stored("successor-token"), "2"))
        calls = self.calls()
        self.assertEqual([c[:2] for c in calls], [["agents", "create"], ["terminals", "wait"]])
        create = calls[0]
        for flag, value in (("--workspace", "ws-1"), ("--agent", "claude"), ("--model", "claude-test-model-1")):
            self.assertEqual(create[create.index(flag) + 1], value)
        launched = create[create.index("--prompt") + 1]
        for needle in ("Read %s." % self.continuation, "the successor session", "orchestrator-reseat", "every step", "orch-boot", "follow the file"):
            self.assertIn(needle, launched)
        self.assertIn("--local", create)
        wait = calls[1]
        self.assertEqual(wait[wait.index("--terminal") + 1], "term-successor")
        self.assertEqual(wait[wait.index("--match") + 1], "Claude Code v[0-9]")
        self.assertIn("term-successor", proc.stdout)

    def test_an_oversized_state_only_warns_and_the_hand_over_goes_through(self):
        with open(self.continuation, encoding="utf-8") as fh:
            text = fh.read()
        text = text.replace("## State\n\nNone.", "## State\n\n" + "x" * 40000, 1)
        with open(self.continuation, "w", encoding="utf-8") as fh:
            fh.write(text)
        # The real lint, on the same file the gate reads, warns and exits 0 (so this test is not true with the
        # size feature deleted).
        lint = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-continuation-lint"), "--kind",
                               "orchestrator", self.continuation], capture_output=True, text=True)
        self.assertEqual(lint.returncode, 0, lint.stdout)
        self.assertIn("WARN section State is", lint.stdout)
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.addr()["state"], "online")
        # A passing gate shows the predecessor the sizes; the successor reads them by running the lint after boot.
        self.assertIn("orch-reseat: WARN section State is", proc.stderr)
        self.assertIn("orch-reseat: WARN the file is", proc.stderr)

    def test_failed_banner_leaves_reseating_and_never_reclaims_online(self):
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="0", STUB_BANNER="0"))
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"], addr["epoch"]), ("reseating", stored("old-token"), "1"))
        self.assertIn("no Claude Code banner", proc.stderr)  # the banner check failed, not only the epoch wait
        self.assertIn("term-successor", proc.stderr)  # the partner needs the terminal to look at
        self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"], ["terminals", "wait"]])

    def test_banner_without_a_new_epoch_is_a_failed_read_back(self):
        proc = self.reseat("--no-background-tasks", "--online-timeout", "1",
                           env=self.env(STUB_SUCCESSOR="0", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", stored("old-token")))

    def test_launch_failure_leaves_reseating(self):
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_CREATE="fail", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", stored("old-token")))
        self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"]])

    def test_a_missing_command_is_caught_before_anything_is_written(self):
        # No `superset` on PATH: the gate refuses as bad input with the address untouched, never after `reseating`.
        os.remove(os.path.join(self.stubdir, "superset"))
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertIn("superset", proc.stderr)
        self.assertUntouched(before)

    def test_a_command_that_cannot_start_after_reseating_is_a_failed_launch(self):
        # `superset` is on PATH but can't be executed (its interpreter is gone): the failure comes after the
        # write, so it must read as a failed launch with `reseating` standing, not as bad input.
        # The model check (before the write) runs through the stub first, which answers its version read and its
        # probe, then breaks itself, so the LAUNCH is the call that cannot start.
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write("#!%s\nimport sys\n"
                     "if sys.argv[1:] == ['--version']:\n    print('2.0.13')\n    sys.exit(0)\n"
                     "print('Error: Unsupported model \"__orch_probe_invalid__\" for Claude. Choose one of: "
                     "claude-test-model-1.', file=sys.stderr)\n"
                     "open(%r, 'w').write('#!/nonexistent/interpreter\\n')\nsys.exit(1)\n" % (sys.executable, stub))
        os.chmod(stub, 0o755)
        proc = self.reseat("--no-background-tasks", env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", stored("old-token")))

    def test_a_bad_poll_interval_is_refused_before_reseating_is_written(self):
        # ORCH_RESEAT_POLL was parsed after the write, so a typo left `reseating` standing behind a traceback.
        for value in ("abc", "", "0", "-1", "nan", "inf", "1e9"):
            with self.subTest(value=value):
                before = self.snapshot()
                if os.path.exists(self.log):
                    os.remove(self.log)
                proc = self.reseat("--no-background-tasks",
                                   env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", ORCH_RESEAT_POLL=value))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertIn("ORCH_RESEAT_POLL", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertUntouched(before)

    def test_a_launch_that_hangs_is_a_failed_launch(self):
        # `superset agents create` had no timeout, so a hung launch held the old session forever.
        started = time.time()
        proc = self.reseat("--no-background-tasks", "--launch-timeout", "1", env=self.env(STUB_CREATE="hang"),
                           timeout=30)
        self.assertLess(time.time() - started, 20)
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        self.assertIn("timed out", proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        addr = self.addr()
        self.assertEqual((addr["state"], addr["token"]), ("reseating", stored("old-token")))
        self.assertEqual([c[:2] for c in self.calls()], [["agents", "create"]])

    def test_a_timeout_that_is_not_positive_or_is_too_large_is_bad_input(self):
        # Too large: subprocess raises OverflowError after `reseating` is written, so it is refused up front.
        for flag in ("--launch-timeout", "--banner-timeout", "--online-timeout"):
            for value in ("0", "-5", "99999999999"):
                with self.subTest(flag=flag, value=value):
                    before = self.snapshot()
                    proc = self.reseat("--no-background-tasks", flag, value, env=self.env(STUB_BANNER="1"))
                    self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertUntouched(before)

    def test_a_long_poll_interval_does_not_outlive_the_online_timeout(self):
        # A day-long poll must not sleep past the deadline: the failed read-back reports at the timeout.
        started = time.time()
        proc = self.reseat("--no-background-tasks", "--online-timeout", "2",
                           env=self.env(STUB_BANNER="1", ORCH_RESEAT_POLL="86400"), timeout=30)
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertLess(time.time() - started, 20)

    def test_bound_comes_from_the_flag_then_the_option_then_the_manifest(self):
        with open(MANIFEST) as fh:
            default = json.load(fh)["userConfig"]["reseat_bound_minutes"]["default"]
        self.assertEqual(default, 20)
        cases = ((["--bound-minutes", "7"], {}, "7"),
                 ([], {"CLAUDE_PLUGIN_OPTION_RESEAT_BOUND_MINUTES": "9"}, "9"),
                 ([], {"CLAUDE_PLUGIN_OPTION_RESEAT_BOUND_MINUTES": "junk"}, "20"),
                 ([], {}, "20"))
        for flags, extra, want in cases:
            with self.subTest(flags=flags, extra=extra):
                self.inbox("address", "set", "--token", "old-token-%s" % want, "--epoch",
                           self.addr()["epoch"], "--state", "online", "--name", "orch-old")
                env = self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", **extra)
                proc = self.reseat("--no-background-tasks", "--token", "old-token-%s" % want, *flags, env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(self.seen) as fh:
                    self.assertIn("bound_minutes: %s" % want, fh.read())


class BudgetTests(ReseatCase):
    """The default timeouts fit a 600 s shell call: launch + banner + 30 + online may not exceed 570."""

    def bare(self, *extra, env=None):
        """A run with the shipped timeouts (no overrides)."""
        return self.reseat("--dir", self.records, "--workspace", "ws-1", "--agent", "claude", "--model",
                           "claude-test-model-1", "--prompt-file", self.continuation, "--token", "old-token",
                           "--terminal", "term-old", *extra, base=False, env=env)

    def test_the_defaults_sit_exactly_at_the_cap_and_pass(self):
        before = self.snapshot()
        proc = self.bare("--no-background-tasks", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertUntouched(before)

    def test_the_default_online_timeout_is_300(self):
        proc = subprocess.run([sys.executable, RESEAT, "--help"], capture_output=True, text=True)
        self.assertIn("(default 300)", proc.stdout.replace("\n", " ").replace("  ", " "))
        self.assertNotIn("default 480", proc.stdout.replace("\n", " "))

    def test_one_second_over_the_cap_is_refused_with_nothing_written_dry_run_included(self):
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                before = self.snapshot()
                proc = self.bare("--no-background-tasks", "--online-timeout", "301", *extra,
                                 env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertIn("571", proc.stderr)
                self.assertIn("570", proc.stderr)
                self.assertIn("launch 120 + banner 120 + 30 + online 301", proc.stderr)
                self.assertUntouched(before)

    def test_each_timeout_counts_toward_the_cap(self):
        for flags in (("--launch-timeout", "121"), ("--banner-timeout", "121")):
            with self.subTest(flags=flags):
                before = self.snapshot()
                proc = self.bare("--no-background-tasks", *flags, env=self.env(STUB_BANNER="1"))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertUntouched(before)
        proc = self.bare("--no-background-tasks", "--launch-timeout", "100", "--banner-timeout", "100",
                         "--online-timeout", "340", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)  # 100 + 100 + 30 + 340 = 570

    def test_a_bad_call_timeout_is_bad_input(self):
        for value in ("0", "-1", "soon", "999999"):
            with self.subTest(value=value):
                before = self.snapshot()
                proc = self.reseat("--no-background-tasks", env=self.env(ORCH_RESEAT_CALL_TIMEOUT=value))
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertUntouched(before)


class CallTimeoutTests(ReseatCase):
    """The gate's and the poll's own calls are bounded. A fake `orch-inbox` stands in front of the real one and hangs
    on chosen calls (`HANG` names them), optionally after doing the work (`HANG_AFTER_WORK`)."""

    FAKE = textwrap.dedent(r'''
        #!/usr/bin/env python3
        import os, subprocess, sys, time
        args = sys.argv[1:]
        real = [sys.executable, os.environ["REAL_INBOX"]] + args
        kind = None
        if args[:2] == ["address", "set"] and "--help" not in args:  # the core probe is no write
            kind = "set"
        elif args[:2] == ["address", "get"]:
            kind = "get-token" if "--token" in args else "poll"
        hang = [] if os.environ.get("FAKE_PASS") else os.environ.get("HANG", "").split(",")
        if kind in hang:
            counter = os.path.join(os.environ["STUB_DIR"], "hang-" + kind)
            n = int(open(counter).read()) if os.path.exists(counter) else 0
            open(counter, "w").write(str(n + 1))
            if kind == "set" and os.environ.get("HANG_STEAL") == "1":  # another session takes the address first
                subprocess.run([sys.executable, os.environ["REAL_INBOX"], "address", "set", "--dir", args[args.index("--dir") + 1],
                                "--token", "newer-token", "--epoch", args[args.index("--epoch") + 1], "--state", "online",
                                "--name", "orch-newer"], env=dict(os.environ, FAKE_PASS="1"))
            skip = kind == "get-token" and os.environ.get("HANG_ONLY_AFTER_SET") == "1" and not os.path.exists(
                os.path.join(os.environ["STUB_DIR"], "hang-set"))
            if n < int(os.environ.get("HANG_TIMES", "99")) and not skip:
                if kind == "set" and os.environ.get("HANG_AFTER_WORK") == "1":
                    subprocess.run(real)
                time.sleep(60)
        sys.exit(subprocess.run(real).returncode)
    ''').lstrip()

    def setUp(self):
        ReseatCase.setUp(self)
        fake = os.path.join(self.stubdir, "orch-inbox")
        with open(fake, "w") as fh:
            fh.write(self.FAKE.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(fake, 0o755)

    def run_hung(self, hang, flags=(), **extra):
        env = self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", HANG=hang, REAL_INBOX=os.path.join(CORE_BIN, "orch-inbox"),
                       STUB_DIR=self.stubdir, ORCH_RESEAT_CALL_TIMEOUT="6", **extra)
        started = time.time()
        proc = self.reseat("--no-background-tasks", *flags, env=env, timeout=60)
        self.assertLess(time.time() - started, 55)
        return proc

    def test_a_hung_gate_read_refuses_with_nothing_written(self):
        before = self.snapshot()
        proc = self.run_hung("get-token")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("timed out", proc.stderr)
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_hung_lint_refuses_with_nothing_written(self):
        fake = os.path.join(self.stubdir, "orch-continuation-lint")
        with open(fake, "w") as fh:
            fh.write("#!%s\nimport time\ntime.sleep(60)\n" % sys.executable)
        os.chmod(fake, 0o755)
        before = self.snapshot()
        proc = self.run_hung("none")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("timed out", proc.stderr)
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_timed_out_reseating_write_that_landed_continues(self):
        """The child took the lock and wrote before it was killed: the read-back says `reseating` held by this token,
        so the run carries on to the launch and the hand-over."""
        proc = self.run_hung("set", HANG_AFTER_WORK="1", HANG_TIMES="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("handed over", proc.stdout)
        self.assertEqual([c[:2] for c in self.calls()][0], ["agents", "create"])

    def test_a_timed_out_reseating_write_that_did_not_land_is_refused(self):
        """Nothing was written: the read-back says `online`, so it is exit 3 and nothing was launched."""
        proc = self.run_hung("set", HANG_TIMES="1")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("still says online with your token", proc.stderr)
        self.assertEqual(self.addr()["state"], "online")
        self.assertEqual(self.calls(), [])

    def test_a_timed_out_write_after_another_session_took_the_address_is_not_nothing_written(self):
        """The read-back says `online` but NOT with this token: a newer holder owns the address, so this session must
        not be told it is still online (exit 4, nothing launched), unlike the `online` with this token case (exit 3)."""
        proc = self.run_hung("set", HANG_STEAL="1", HANG_TIMES="1")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("another session now holds the address", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_timed_out_write_whose_read_back_also_fails_is_not_claimed_either_way(self):
        """The gate's read passes, the write hangs, and the read-back hangs too: whether `reseating` landed is unknown,
        so the exit is 4 (do not act as online), not 3 (`nothing was written`)."""
        proc = self.run_hung("set,get-token", HANG_ONLY_AFTER_SET="1")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("whether it landed is unknown", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_finish_mode_a_timed_out_write_that_did_not_land_is_refused(self):
        """In finish mode the address said `reseating` with this token before the write: only the launch fence tells a
        landed write from one that did not land."""
        self.human_reseating()
        proc = self.run_hung("set", flags=("--finish-human-path",), HANG_TIMES="1")
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("still the human path's reseating", proc.stderr)
        self.assertNotIn("launch", self.addr())
        self.assertEqual(self.calls(), [])

    def test_finish_mode_a_timed_out_write_that_landed_continues(self):
        self.human_reseating()
        proc = self.run_hung("set", flags=("--finish-human-path",), HANG_AFTER_WORK="1", HANG_TIMES="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("handed over", proc.stdout)

    COMPETING = """
        import time
        mark = os.path.join(os.environ["STUB_DIR"], "competed")
        if (args[:2] == ["address", "set"] and "--state" in args and args[args.index("--state") + 1] == "reseating"
                and not os.path.exists(mark)):
            open(mark, "w").close()
            def real(*more, nonce="another-run"):
                subprocess.run([sys.executable, os.environ["REAL_INBOX"], "address", "set", "--dir",
                                os.environ["STUB_RECORDS"], "--token", "old-token"] + list(more),
                               env=dict(os.environ, ORCH_LAUNCH_NONCE=nonce), check=True, capture_output=True)
            for step in json.loads(os.environ["COMPETE"]):
                real(*step)
            time.sleep(60)  # hangs like a write blocked on the lock: the run's call timeout ends it, not an event
        """

    def run_competed(self, *steps):
        """The run's `reseating` write hangs after `steps` (address sets with this token, another run's launch nonce)
        landed in its place."""
        self.fake_inbox(self.COMPETING)
        return self.run_hung("none", COMPETE=json.dumps([list(s) for s in steps]))

    def test_a_timed_out_write_read_back_with_another_prev_terminal_is_not_taken_for_this_run(self):
        """`reseating`, this token, this epoch and a launch on file, but for another terminal: not this run's write,
        so whether it landed is unknown and nothing is launched."""
        proc = self.run_competed(("--epoch", "1", "--state", "reseating", "--bound-minutes", "5", "--prev-terminal",
                                  "term-other", "--launching"))
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("whether it landed is unknown", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_timed_out_write_read_back_at_another_epoch_is_not_taken_for_this_run(self):
        """The same terminal, token and a launch on file, but at a later epoch than the run read: not this run's
        write."""
        proc = self.run_competed(
            ("--epoch", "1", "--state", "reseating", "--bound-minutes", "5", "--prev-terminal", "term-old",
             "--launching"),
            ("--epoch", "1", "--state", "online", "--reclaim"),
            ("--epoch", "2", "--state", "reseating", "--bound-minutes", "5", "--prev-terminal", "term-old",
             "--launching"))
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("whether it landed is unknown", proc.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.addr()["epoch"], "2")  # the competing writes landed, the run's did not

    def test_a_timed_out_poll_read_is_one_failed_poll_not_a_stop(self):
        proc = self.run_hung("poll", flags=("--online-timeout", "30"), HANG_TIMES="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("handed over", proc.stdout)


class ModelCheckTests(ReseatCase):
    """The model check: the launcher's own rejection of an unknown model (probed on CLI 2.0.13: exit 1, nothing
    created, the accepted list on stderr) read BEFORE `reseating` is written. Every refusal here asserts the address
    file is byte-identical and nothing was launched. Ids use an invented prefix and vendor."""

    PREFIXED = "zz.vendor.claude-test-model-1"

    def go(self, *extra, **env):
        return self.reseat("--no-background-tasks", *extra, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1", **env))

    def model_args(self, model, *more, agent="claude"):
        return ["--dir", self.records, "--workspace", "ws-1", "--agent", agent, "--model", model,
                "--prompt-file", self.continuation, "--token", "old-token", "--terminal", "term-old",
                "--banner-timeout", "5", "--online-timeout", "5", "--no-background-tasks"] + list(more)

    def refused(self, proc, snapshot, checks=None):
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        with open(self.address) as fh:
            self.assertEqual(fh.read(), snapshot)  # byte-identical: nothing was written
        self.assertEqual([c for c in self.calls() if c[:2] != ["terminals", "close"] and c[:2] != ["terminals", "list"]],
                         [])  # no launch, no wait (a check's own session is closed and re-listed)
        if checks is not None:
            self.assertEqual(len(self.check_calls()), checks)

    def test_a_rejected_model_exits_2_before_anything_is_written_and_prints_the_accepted_names(self):
        before = self.snapshot()
        proc = self.reseat(*self.model_args("claude-nope-9"), base=False, env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.refused(proc, before, checks=1)
        self.assertIn("claude-nope-9", proc.stderr)
        for name in ("fable", "claude-sonnet-5-5", "claude-haiku-4-5", "claude-test-model-1"):
            self.assertIn(name, proc.stderr)
        self.assertNotIn("--no-model-check", proc.stderr)  # a rejection never offers the override

    def test_an_accepted_model_is_checked_once_before_the_launch_and_the_run_hands_over(self):
        proc = self.go()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.check_calls()), 1)
        order = [("check" if self.is_check(c) else c[0] + " " + c[1]) for c in self.all_calls()]
        self.assertEqual(order, ["check", "agents create", "terminals wait"])

    def test_the_check_argv_is_the_launch_argv_with_only_model_and_prompt_replaced(self):
        proc = self.go()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        check, launch = self.check_calls()[0], self.calls()[0]

        def without(call):
            out = list(call)
            for flag in ("--model", "--prompt"):
                i = out.index(flag)
                out[i + 1] = "<%s>" % flag
            return out
        self.assertEqual(without(check), without(launch))
        self.assertEqual(check[check.index("--model") + 1], SENTINEL)
        for flag in ("--local", "--json"):
            self.assertIn(flag, check)
        self.assertNotEqual(check[check.index("--prompt") + 1], launch[launch.index("--prompt") + 1])
        self.assertEqual(launch[launch.index("--model") + 1], "claude-test-model-1")  # verbatim, never rewritten

    def test_the_check_runs_for_agent_claude_only_any_other_agent_cannot_be_checked(self):
        before = self.snapshot()
        proc = self.reseat(*self.model_args("claude-test-model-1", agent="codex"), base=False, env=self.env())
        self.refused(proc, before, checks=0)
        self.assertIn("cannot check", proc.stderr)
        self.assertIn("--no-model-check", proc.stderr)

    def test_a_check_that_started_a_session_is_closed_in_code_and_defers_to_the_banner(self):
        # A launcher below 2.0.20 that took the sentinel validates nothing: its probe session is closed and the banner
        # read-back checks the model, as on 2.0.20, rather than an exit that sends the agent to --no-model-check.
        proc = self.go(STUB_CHECK="creates", STUB_SCREEN="Test Model 1 \u00b7 Claude Max")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.check_calls()), 1)
        self.assertIn(["terminals", "close", "--workspace", "ws-1", "--local", "--terminal", "term-probe", "--json"],
                      self.calls())
        self.assertNotIn("superset terminals close", proc.stderr)  # never a raw command for the agent to paste
        self.assertIn("model check: not run (the launcher took the invalid sentinel model, so it does not validate "
                      "models (CLI 2.0.13); the probe's session term-probe was closed); the banner read-back checks it",
                      proc.stderr)
        self.assertIn('model read-back: ok (the banner shows "Test Model 1")', proc.stderr)
        self.assertIn("handed over", proc.stdout)

    def test_a_check_session_that_cannot_be_closed_is_reported_to_the_partner(self):
        before = self.snapshot()
        proc = self.go(STUB_CHECK="creates", STUB_CLOSE="fail")
        self.refused(proc, before, checks=1)
        self.assertIn("could not close it", proc.stderr)
        self.assertIn("report it to your partner", proc.stderr)
        self.assertNotIn("superset terminals close", proc.stderr)

    def test_an_unreadable_list_fails_closed_and_names_the_reason_and_the_override(self):
        for mode in ("noparse", "nolist", "emptylist", "othermodel"):
            with self.subTest(mode):
                if os.path.exists(self.log):
                    os.remove(self.log)
                before = self.snapshot()
                proc = self.go(STUB_CHECK=mode)
                self.refused(proc, before, checks=1)
                self.assertIn("cannot check the model", proc.stderr)
                self.assertIn("--no-model-check", proc.stderr)

    def test_a_check_that_times_out_is_cannot_check(self):
        before = self.snapshot()
        proc = self.go(STUB_CHECK="hang", ORCH_RESEAT_CALL_TIMEOUT="1")
        self.refused(proc, before, checks=1)
        self.assertIn("cannot check the model", proc.stderr)
        self.assertIn("timed out", proc.stderr)
        self.assertIn("superset terminals list --workspace ws-1 --local", proc.stderr)  # a session may have started

    def test_a_superset_that_cannot_start_is_a_cannot_check_before_anything_is_written(self):
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write("#!/nonexistent/interpreter\n")
        os.chmod(stub, 0o755)
        before = self.snapshot()
        proc = self.go()
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertIn("cannot check the model", proc.stderr)
        with open(self.address) as fh:
            self.assertEqual(fh.read(), before)

    def test_the_list_is_read_from_stdout_too(self):
        proc = self.go(STUB_CHECK="stdout")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_the_override_skips_the_check_when_the_list_is_unreadable(self):
        proc = self.go("--no-model-check", STUB_CHECK="noparse")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.check_calls(), [])
        self.assertIn("model check skipped (--no-model-check)", proc.stderr)
        self.assertEqual(self.addr()["state"], "online")

    def test_a_prefixed_id_is_refused_locally_with_no_launcher_call_and_the_override_does_not_skip_it(self):
        for extra in ((), ("--no-model-check",)):
            with self.subTest(extra=extra):
                if os.path.exists(self.log):
                    os.remove(self.log)
                before = self.snapshot()
                proc = self.reseat(*self.model_args(self.PREFIXED, *extra), base=False,
                                   env=self.env(STUB_SUCCESSOR="1", STUB_BANNER="1"))
                self.refused(proc, before)
                self.assertEqual(self.all_calls(), [])  # no launcher call at all
                self.assertIn("claude-test-model-1", proc.stderr)  # the plain name, named
                self.assertIn("did you mean", proc.stderr)
                self.assertNotIn("--no-model-check", proc.stderr)

    def test_the_plain_name_hint_for_a_prefixed_id(self):
        for tail in ("", "-20251001-v1:0", "[1m]", ":0", "-v2"):
            with self.subTest(tail=tail):
                before = self.snapshot()
                proc = self.reseat(*self.model_args("zz.vendor.claude-test-model-1" + tail), base=False, env=self.env())
                self.refused(proc, before)
                self.assertIn("did you mean `claude-test-model-1`", proc.stderr)

    def test_a_list_rejection_hints_the_longest_listed_name_the_id_starts_with_never_an_alias(self):
        for model, want in (("claude-test-model-1-20251001-v1:0", "claude-test-model-1"),
                            ("claude-test-model-1[1m]", "claude-test-model-1"),
                            ("claude-haiku-4-5-20251001", "claude-haiku-4-5"),
                            ("claude-opus-5-5-v2", "claude-opus-5-5")):
            with self.subTest(model):
                if os.path.exists(self.log):
                    os.remove(self.log)
                before = self.snapshot()
                proc = self.reseat(*self.model_args(model), base=False, env=self.env())
                self.refused(proc, before, checks=1)
                self.assertIn("did you mean `%s`" % want, proc.stderr)
        for model in ("haiku-extra", "claude-nothing-1", "opus5", "claude-test-model-10"):  # an alias is hinted only when the id IS the alias
            with self.subTest(model):
                if os.path.exists(self.log):
                    os.remove(self.log)
                before = self.snapshot()
                proc = self.reseat(*self.model_args(model), base=False, env=self.env())
                self.refused(proc, before, checks=1)
                self.assertNotIn("did you mean", proc.stderr)

    def test_the_verbatim_capture_parses_including_its_last_name_and_its_sentence_period(self):
        proc = self.reseat(*self.model_args("claude-haiku-4-5"), base=False,
                           env=self.env(STUB_MODELS=CAPTURED_MODELS, STUB_SUCCESSOR="1", STUB_BANNER="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)  # `claude-haiku-4-5.` was not read as one rejected name

    def test_dry_run_reports_each_outcome(self):
        proc = self.go("--dry-run")
        self.assertEqual((proc.returncode, "model check: accepted" in proc.stdout), (0, True), proc.stderr)
        before = self.snapshot()
        proc = self.reseat(*self.model_args("claude-nope-9", "--dry-run"), base=False, env=self.env())
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)  # a definite rejection is exit 2, dry run or not
        self.assertIn("model check: rejected", proc.stdout + proc.stderr)
        proc = self.go("--dry-run", STUB_CHECK="noparse")  # an unreadable list is reported, not fatal
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("model check: not run (", proc.stdout)
        proc = self.go("--dry-run", "--no-model-check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("model check: not run (--no-model-check)", proc.stdout)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.calls(), [])

    def test_dry_run_without_superset_on_the_path_is_refused_as_the_real_run_is(self):
        env = self.env()
        env["PATH"] = CORE_BIN  # a controlled PATH: no `superset` (reseat() starts Python by its absolute path)
        before = self.snapshot()
        proc = self.reseat("--no-background-tasks", "--dry-run", env=env)
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertIn("command not found on PATH: superset", proc.stderr)
        self.assertUntouched(before)

    def test_the_check_comes_after_the_local_validation_and_the_gate(self):
        """A bad poll, a refused gate: no launcher call at all (a session that does not hold the address should not
        poke the launcher)."""
        proc = self.go(ORCH_RESEAT_POLL="soon")
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertEqual(self.all_calls(), [])
        proc = self.reseat(env=self.env())  # no --no-background-tasks
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertEqual(self.all_calls(), [])
        self.write_continuation(valid=False)
        proc = self.go()
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertEqual(self.all_calls(), [])



class NonValidatingLauncherTests(ReseatCase):
    """CLI 2.0.20 takes any --model and starts a session with it (read in its help and launched, 2026-12-18; the stub
    plays it with STUB_VERSION=2.0.20). The check reads the version, never probes, and judges the model in the
    successor's banner inside the online poll (STUB_SCREEN: the row under the banner)."""

    UNRECOGNISED = "claude-test-model-1 \u00b7 Claude Max"

    def go(self, *extra, **env):
        env.setdefault("STUB_VERSION", "2.0.20")
        env.setdefault("STUB_SUCCESSOR", "1")
        return self.reseat("--no-background-tasks", *extra, env=self.env(STUB_BANNER="1", **env))

    def closes(self):
        return [c for c in self.calls() if c[:2] == ["terminals", "close"]]

    def test_no_probe_one_launch_and_the_banner_read_back_hands_over(self):
        proc = self.go(STUB_SCREEN="Test Model 1 with high effort \u00b7 Claude Max", STUB_SUCCESSOR_DELAY="1.5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.check_calls(), [])  # the sentinel would have started a session
        self.assertEqual(len(self.version_calls()), 1)
        self.assertEqual([c[:2] for c in self.calls()][:3], [["agents", "create"], ["terminals", "wait"],
                                                              ["terminals", "read"]])
        self.assertIn("model check: not run (launcher does not validate models: CLI 2.0.20); the banner read-back "
                      "checks it", proc.stderr)
        self.assertIn('model read-back: ok (the banner shows "Test Model 1")', proc.stderr)
        self.assertIn("handed over", proc.stdout)

    def test_the_dry_run_starts_nothing(self):
        before = self.snapshot()
        proc = self.go("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertUntouched(before)
        self.assertEqual(self.check_calls(), [])
        self.assertIn("model check: not run (launcher does not validate models: CLI 2.0.20)", proc.stdout)

    def test_a_model_claude_code_does_not_recognise_closes_the_launch_and_goes_back_online(self):
        proc = self.go(STUB_SCREEN=self.UNRECOGNISED, STUB_SUCCESSOR="0")
        self.assertEqual(proc.returncode, EXIT_RECLAIMED, proc.stderr)
        for word in ("read-back failed: Claude Code does not recognise --model 'claude-test-model-1'",
                     "Closed the launch term-successor", "You hold the address again: online at epoch 2",
                     "run `orch-inbox list --dir %s`" % self.records, "re-arm any recorded watch"):
            self.assertIn(word, proc.stderr)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["terminals", "read"]]), 2)  # two reads in a row
        self.assertEqual(len(self.closes()), 1)
        fields = self.addr()
        self.assertEqual((fields["state"], fields["epoch"], fields["token"]), ("online", "2", stored("old-token")))
        self.assertNotIn("launch", fields)
        self.assertNotIn("Traceback", proc.stderr)

    def test_finish_mode_never_goes_back_online(self):
        # the human path's reseating was not this run's to undo: the close leaves `reseating` standing
        self.human_reseating()
        proc = self.go("--finish-human-path", STUB_SCREEN=self.UNRECOGNISED, STUB_SUCCESSOR="0")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        self.assertIn("Do not /clear this pane", proc.stderr)
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(self.addr()["state"], "reseating")

    def test_a_refused_reclaim_leaves_reseating_and_says_why(self):
        # planted violation for the reclaim: the fence on file is not this run's (another nonce), so the core refuses
        self.fake_inbox("""
            if "--reclaim" in args:
                os.environ["ORCH_LAUNCH_NONCE"] = "not-this-run"
            """)
        proc = self.go(STUB_SCREEN=self.UNRECOGNISED, STUB_SUCCESSOR="0")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("Going back online was refused", proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        self.assertEqual(self.addr()["state"], "reseating")

    def test_a_close_that_fails_is_named(self):
        proc = self.go(STUB_SCREEN=self.UNRECOGNISED, STUB_SUCCESSOR="0", STUB_CLOSE="fail")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("The launch term-successor could not be closed", proc.stderr)
        self.assertIn("`reseating` stands", proc.stderr)
        self.assertEqual(self.addr()["state"], "reseating")  # no reclaim while the successor may still run

    def test_no_reclaim_once_the_address_moved_after_the_close(self):
        """The address read after the close no longer says `reseating` at the run's epoch with a launch on file: the
        command does not try `--reclaim` (the core would refuse it too, but the attempt itself is the defect)."""
        moved = {"epoch moved": (r"epoch: 1\n", "epoch: 9\n"), "launch gone": (r"launch: \S+\n", ""),
                 "no longer reseating": (r"state: reseating\n", "state: closed\n")}
        self.fake_inbox("""
            import re
            mark = os.environ["STUB_LOG"] + ".moved"
            closed = os.path.exists(os.environ["STUB_LOG"]) and '"close"' in open(os.environ["STUB_LOG"]).read()
            if closed and args[:2] == ["address", "get"] and not os.path.exists(mark):
                open(mark, "w").close()
                path = os.path.join(os.environ["STUB_RECORDS"], "ORCHESTRATOR")
                text = open(path).read()
                open(path, "w").write(re.sub(os.environ["MOVE_OLD"], os.environ["MOVE_NEW"], text, count=1))
            log(args)
            """)
        for label, (old, new) in moved.items():
            with self.subTest(label):
                for path in (self.log, self.log + ".moved", os.path.join(self.tmp, "inbox.jsonl")):
                    if os.path.exists(path):
                        os.remove(path)
                os.remove(self.address)
                self.inbox("address", "set", "--token", "old-token", "--epoch", "0", "--state", "online",
                           "--name", "orch-old", "--ref", "a1a1a1")
                proc = self.go(STUB_SCREEN=self.UNRECOGNISED, STUB_SUCCESSOR="0", MOVE_OLD=old, MOVE_NEW=new)
                self.assertTrue(os.path.exists(self.log + ".moved"), proc.stderr)
                self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
                self.assertIn("Closed the launch term-successor", proc.stderr)
                self.assertNotIn("Going back online was refused", proc.stderr)
                self.assertEqual([a for a in self.inbox_log() if "--reclaim" in a], [])

    def test_a_reclaim_that_timed_out_after_it_landed_is_read_back_as_online(self):
        self.fake_inbox("""
            import time
            if "--reclaim" in args:
                subprocess.run([sys.executable, %r] + args)
                time.sleep(60)  # the reclaim landed but never returns: the run's call timeout ends it, not an event
            """ % os.path.join(CORE_BIN, "orch-inbox"))
        proc = self.go(STUB_SCREEN=self.UNRECOGNISED, STUB_SUCCESSOR="0", ORCH_RESEAT_CALL_TIMEOUT="6")
        self.assertEqual(proc.returncode, EXIT_RECLAIMED, proc.stderr)
        self.assertIn("You hold the address again: online at epoch 2", proc.stderr)
        fields = self.addr()
        self.assertEqual((fields["state"], fields["epoch"]), ("online", "2"))

    def test_a_display_name_sharing_no_word_is_reported_and_the_hand_over_goes_on(self):
        # `--model default` shows as `Opus 5.5` (probed through CLI 2.0.20): another family's name is no refusal.
        proc = self.go(STUB_SCREEN="Opus 5.5 \u00b7 Claude Max", STUB_SUCCESSOR_DELAY="1.5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('model read-back: recognised; the banner shows "Opus 5.5", which shares no word with --model '
                      'claude-test-model-1', proc.stderr)
        self.assertEqual(self.closes(), [])

    def test_an_unread_banner_or_a_failed_read_never_closes_a_successor_that_goes_online(self):
        for env in ({}, {"STUB_READ": "fail"}):
            with self.subTest(env):
                open(self.log, "w").close()
                self.inbox("address", "set", "--token", "old-token", "--epoch", self.addr()["epoch"], "--state",
                           "online", "--name", "orch-old", "--ref", "a1a1a1")
                proc = self.go(STUB_SUCCESSOR_DELAY="1", **env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("handed over", proc.stdout)
                self.assertEqual(self.closes(), [])

    def test_no_model_check_skips_the_version_read_and_the_read_back(self):
        proc = self.go("--no-model-check", STUB_SCREEN=self.UNRECOGNISED)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.version_calls(), [])
        self.assertNotIn(["terminals", "read"], [c[:2] for c in self.calls()])

    def test_an_unreadable_version_is_a_cannot_check_before_anything_is_written(self):
        before = self.snapshot()
        proc = self.go(STUB_VERSION="garbage")
        self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
        self.assertIn("cannot check the model: the launcher's version could not be read", proc.stderr)
        self.assertUntouched(before)
        self.assertEqual(self.check_calls(), [])

    def test_an_accepted_model_on_a_validating_launcher_runs_no_read_back(self):
        proc = self.go(STUB_VERSION="2.0.13", STUB_SCREEN=self.UNRECOGNISED)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.check_calls()), 1)
        self.assertNotIn(["terminals", "read"], [c[:2] for c in self.calls()])


class EffortTests(ReseatCase):
    """--effort on the self re-seat: one of Claude Code's levels for --agent claude, passed before --prompt; omitted, the
    predecessor's own $CLAUDE_EFFORT is carried when it is such a level. The banner's tail is read back where the model
    read-back reads the banner (CLI 2.0.20 and later), printed and never a close."""

    def go(self, *extra, **env):
        env.setdefault("STUB_VERSION", "2.0.20")
        env.setdefault("STUB_SUCCESSOR", "1")
        return self.reseat("--no-background-tasks", *extra, env=self.env(STUB_BANNER="1", **env))

    def launch(self):
        launches = [c for c in self.calls() if c[:2] == ["agents", "create"]]
        self.assertEqual(len(launches), 1, launches)
        return launches[0]

    def effort_of(self, call):
        return call[call.index("--effort") + 1] if "--effort" in call else None

    def test_plan_puts_the_level_before_the_prompt_and_none_without_it(self):
        class Args(object):
            dir, token, prompt_file, workspace, agent, model, banner_timeout = (
                "/r", "t", "/c.md", "ws-1", "claude", "opus", 5)
            effort = "low"
        launch = selfreseat.plan(Args(), 30, "term-old", "go")[3]
        self.assertEqual(launch[launch.index("--model"):launch.index("--prompt")], ["--model", "opus", "--effort", "low"])
        Args.effort = None
        self.assertNotIn("--effort", selfreseat.plan(Args(), 30, "term-old", "go")[3])

    def test_a_level_claude_code_does_not_take_is_bad_input_with_nothing_written(self):
        for level, says in (("bogus", "is not a level"), ("ultracode", "dynamic workflows")):
            with self.subTest(level):
                before = self.snapshot()
                proc = self.go("--effort", level)
                self.assertEqual(proc.returncode, EXIT_BAD, proc.stderr)
                self.assertIn("--effort", proc.stderr)
                self.assertIn(says, proc.stderr)
                self.assertUntouched(before)
                self.assertEqual(self.raw_calls(), [])

    def test_the_level_is_passed_and_read_back(self):
        proc = self.go("--effort", "high", STUB_SCREEN="Test Model 1 with high effort \u00b7 Claude Max",
                       STUB_SUCCESSOR_DELAY="1.5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        launch = self.launch()
        self.assertEqual(self.effort_of(launch), "high")
        self.assertLess(launch.index("--effort"), launch.index("--prompt"))
        self.assertIn("effort read-back: ok (the banner shows high)", proc.stderr)

    def test_a_level_the_banner_does_not_show_is_printed_and_the_hand_over_goes_on(self):
        proc = self.go("--effort", "low", STUB_SCREEN="Test Model 1 \u00b7 Claude Max", STUB_SUCCESSOR_DELAY="1.5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("effort read-back: not shown", proc.stderr)
        self.assertIn("handed over", proc.stdout)

    def test_omitted_carries_the_sessions_own_level(self):
        proc = self.go("--dry-run", CLAUDE_EFFORT="xhigh")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("effort: xhigh (carried from $CLAUDE_EFFORT)", proc.stdout)
        self.assertTrue(any("agents create" in l and "--effort xhigh --prompt" in l for l in proc.stdout.splitlines()))
        proc = self.go(CLAUDE_EFFORT="medium", STUB_SCREEN="Test Model 1 with medium effort \u00b7 Claude Max",
                       STUB_SUCCESSOR_DELAY="1.5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.effort_of(self.launch()), "medium")

    def launch_line(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [l for l in proc.stdout.splitlines() if "superset agents create" in l]
        self.assertEqual(len(lines), 1, proc.stdout)
        return lines[0]

    def test_omitted_with_no_level_or_one_it_cannot_pass_passes_none(self):
        proc = self.go("--dry-run")
        self.assertNotIn("--effort", self.launch_line(proc))
        self.assertNotIn("effort:", proc.stdout)
        proc = self.go("--dry-run", CLAUDE_EFFORT="ultracode")
        self.assertNotIn("--effort", self.launch_line(proc))
        self.assertIn("effort: none passed ($CLAUDE_EFFORT is 'ultracode', not a level --effort takes here)",
                      proc.stdout)
        proc = self.go("--dry-run", "--agent", "codex", "--no-model-check", CLAUDE_EFFORT="high")
        self.assertNotIn("--effort", self.launch_line(proc))  # Claude Code's level is never carried to another agent


class ModelReadbackTests(unittest.TestCase):
    """`selfreseat.ModelReadback` against a scripted screen and address: the races a stub run cannot pin."""

    UNRECOGNISED = [" \u2590\u259b\u2588\u259c\u258c   Claude Code v2.1.352",
                    "\u259d\u259c\u2588\u259b\u2598  m-1 \u00b7 Claude Max"]

    def setUp(self):
        self.closed = []
        self.screens = []
        saved = (selfreseat.paradevws.read_text, selfreseat.closeguard.close_terminal)
        self.addCleanup(lambda: (setattr(selfreseat.paradevws, "read_text", saved[0]),
                                 setattr(selfreseat.closeguard, "close_terminal", saved[1])))
        selfreseat.paradevws.read_text = lambda ws, tid, timeout=60: "\n".join(self.screens.pop(0))
        selfreseat.closeguard.close_terminal = lambda call, ws, tid, pane: self.closed.append(tid)

    def readback(self):
        class Args(object):
            workspace, model = "ws-1", "m-1"
        return selfreseat.ModelReadback(Args(), "term-successor", 5)

    def test_a_successor_online_before_the_second_strike_is_handed_over_not_closed(self):
        self.screens = [self.UNRECOGNISED, self.UNRECOGNISED]
        model = self.readback()
        online = lambda: {"state": "online", "epoch": "3", "name": "orch-successor"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertIsNone(model.step(online, "1"))  # one read is never enough
            self.assertEqual(model.step(online, "1"), EXIT_UNCONFIRMED)  # handed over, never closed, never exit 0
        self.assertEqual(self.closed, [])
        self.assertIn("handed over: orch-successor is online at epoch 3", out.getvalue())

    def test_two_strikes_close_and_exit_4(self):
        self.screens = [self.UNRECOGNISED, self.UNRECOGNISED]
        model = self.readback()
        reseating = lambda: {"state": "reseating", "epoch": "1"}
        self.assertIsNone(model.step(reseating, "1"))
        with self.assertRaises(selfreseat.Stop) as caught:
            model.step(reseating, "1")
        self.assertEqual(caught.exception.code, EXIT_READBACK)
        self.assertEqual(self.closed, ["term-successor"])

    def test_a_first_strike_gets_its_second_read_past_the_window(self):
        # A slow poll ($ORCH_RESEAT_POLL) can put the second read after MODEL_READ_SECONDS: the strike still decides.
        self.screens = [self.UNRECOGNISED, self.UNRECOGNISED]
        model = self.readback()
        reseating = lambda: {"state": "reseating", "epoch": "1"}
        self.assertIsNone(model.step(reseating, "1"))
        model.until = time.time() - 1
        with self.assertRaises(selfreseat.Stop) as caught:
            model.step(reseating, "1")
        self.assertEqual(caught.exception.code, EXIT_READBACK)
        self.assertEqual(self.closed, ["term-successor"])

    def test_a_successor_that_goes_online_during_the_close_is_named_not_left_as_reseating(self):
        self.screens = [self.UNRECOGNISED, self.UNRECOGNISED]
        model = self.readback()
        reads = [{"state": "reseating", "epoch": "1"}, {"state": "online", "epoch": "2", "name": "orch-successor"}]
        address = lambda: reads.pop(0)
        self.assertIsNone(model.step(address, "1"))
        with self.assertRaises(selfreseat.Stop) as caught:
            model.step(address, "1")
        self.assertEqual(caught.exception.code, EXIT_READBACK)
        self.assertEqual(self.closed, ["term-successor"])
        self.assertIn("the address went online at epoch 2", str(caught.exception))
        self.assertNotIn("`reseating` stands", str(caught.exception))

    def test_a_banner_still_unread_at_the_cap_closes_nothing(self):
        model = self.readback()
        model.until = time.time() - 1
        self.assertIsNone(model.step(lambda: {}, "1"))
        self.assertTrue(model.done)
        self.assertIsNone(model.step(lambda: {}, "1"))
        self.assertEqual(self.closed, [])


class LaunchAndReadBackTests(unittest.TestCase):
    """`selfreseat.launch_and_read_back` itself, its own online check included, with a scripted `run` (the launch, the
    banner wait, the address reads) and a scripted screen: what the loop returns when a model read and the successor's
    `online` race."""

    UNRECOGNISED = ModelReadbackTests.UNRECOGNISED
    RECOGNISED = [UNRECOGNISED[0], "\u259d\u259c\u2588\u259b\u2598  Opus 5.5 \u00b7 Claude Max"]
    UNREAD = [" \u2590\u259b\u2588\u259c\u258c   Claude Code v2.1.352"]
    ONLINE = "state: online\nepoch: 2\nname: orch-successor\n"
    RESEATING = "state: reseating\nepoch: 1\n"

    def setUp(self):
        self.closed, self.screens, self.addresses = [], [], []
        saved = (selfreseat.run, selfreseat.paradevws.read_text, selfreseat.closeguard.close_terminal,
                 selfreseat.time.sleep, selfreseat.time.time)
        self.addCleanup(lambda: (setattr(selfreseat, "run", saved[0]),
                                 setattr(selfreseat.paradevws, "read_text", saved[1]),
                                 setattr(selfreseat.closeguard, "close_terminal", saved[2]),
                                 setattr(selfreseat.time, "sleep", saved[3]), setattr(selfreseat.time, "time", saved[4])))
        selfreseat.run = self.run_step
        selfreseat.paradevws.read_text = self.read
        selfreseat.closeguard.close_terminal = lambda call, ws, tid, pane: self.closed.append(tid)
        selfreseat.time.sleep = lambda seconds: None

    def read(self, ws, tid, timeout=60):
        got = self.screens.pop(0)
        if got == "fail":
            raise selfreseat.Stop(EXIT_READBACK, "read failed")
        return "\n".join(got)

    def run_step(self, cmd, timeout=None, failed=None, stands=False, env=None):
        if cmd[0] == "launch":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"sessionId": "term-successor"}), "")
        if cmd[0] == "banner":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, self.addresses.pop(0), "")

    def go(self):
        class Args(object):
            workspace, model, effort, no_model_check = "ws-1", "m-1", None, False
            launch_timeout = banner_timeout = online_timeout = 60
        steps = {3: ["launch"], 4: ["banner", "<sessionId from agents create>"], 5: ["address"]}
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = selfreseat.launch_and_read_back(Args(), steps, 1, 1, 5, True, None)
        return code, out.getvalue(), err.getvalue()

    def test_one_unrecognised_read_then_online_is_exit_7_and_closes_nothing(self):
        self.screens = [self.UNRECOGNISED]
        self.addresses = [self.ONLINE]
        code, out, err = self.go()
        self.assertEqual(code, EXIT_UNCONFIRMED)
        self.assertEqual(self.closed, [])
        self.assertIn("handed over: orch-successor is online at epoch 2", out)
        self.assertIn("yet the successor went online before a second read", err)
        self.assertIn("does not recognise --model 'm-1'", err)

    def test_two_unrecognised_reads_with_the_successor_online_are_exit_7(self):
        self.screens = [self.UNRECOGNISED, self.UNRECOGNISED]
        self.addresses = [self.RESEATING, self.ONLINE]
        code, out, err = self.go()
        self.assertEqual(code, EXIT_UNCONFIRMED)
        self.assertEqual(self.closed, [])
        self.assertIn("handed over:", out)

    def test_an_unrecognised_read_then_a_failed_or_unread_one_then_online_is_still_exit_7(self):
        for later in ("fail", self.UNREAD):
            with self.subTest(later):
                self.closed = []
                self.screens = [self.UNRECOGNISED, later]
                self.addresses = [self.RESEATING, self.ONLINE]
                self.assertEqual(self.go()[0], EXIT_UNCONFIRMED)
                self.assertEqual(self.closed, [])

    def test_a_strike_then_a_recognised_read_is_exit_0_and_names_the_strike(self):
        self.screens = [self.UNRECOGNISED, self.RECOGNISED]
        self.addresses = [self.RESEATING, self.ONLINE]
        code, out, err = self.go()
        self.assertEqual(code, 0)
        self.assertIn("handed over:", out)
        self.assertIn("an earlier read said", err)

    def test_no_strike_then_online_is_exit_0(self):
        self.screens = [self.RECOGNISED]
        self.addresses = [self.ONLINE]
        code, out, err = self.go()
        self.assertEqual(code, 0)
        self.assertIn("handed over:", out)
        self.assertNotIn("an earlier read said", err)

    def test_a_strike_standing_at_the_deadline_names_the_banner(self):
        self.screens = [self.UNRECOGNISED]
        self.addresses = [self.RESEATING]
        clock = iter([0, 0, 0])  # the deadline, the model window, the first read inside it; then past both
        selfreseat.time.time = lambda: next(clock, 10 ** 6)
        with self.assertRaises(selfreseat.Stop) as caught:
            self.go()
        self.assertEqual(caught.exception.code, EXIT_READBACK)
        self.assertIn("The banner said: Claude Code does not recognise", str(caught.exception))
        self.assertIn("left open", str(caught.exception))
        self.assertEqual(self.closed, [])


if __name__ == "__main__":
    unittest.main()

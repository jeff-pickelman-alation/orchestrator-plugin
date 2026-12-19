"""Unit tests for the orchestrator-paradev `launcher` module: the launcher's model check and the launch budget that
`orch-reseat` and `orch-seat-reseat` share. The launch command is a stub script run by this Python, so no `superset`
is needed or reached."""
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCREENS = os.path.join(HERE, "fixtures", "screens")
LIB = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev", "lib")
sys.path.insert(0, LIB)

import launcher
from paradevws import Stop

STUB = textwrap.dedent(r'''
    import json, os, sys
    log = os.environ.get("LAUNCHER_STUB_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps(sys.argv[1:]) + "\n")
    if sys.argv[1:] == ["--version"]:
        version = os.environ.get("LAUNCHER_STUB_VERSION", "2.0.13")
        if version == "fail":
            sys.stderr.write("error: unknown option\n")
            sys.exit(1)
        print(version)
        sys.exit(0)
    mode = os.environ.get("LAUNCHER_STUB", "reject")
    model = sys.argv[sys.argv.index("--model") + 1]
    if mode == "creates":
        print(json.dumps({"kind": "terminal", "sessionId": "term-probe", "label": "Claude"}))
        sys.exit(0)
    if mode == "no-effort" and "--effort" in sys.argv:
        sys.stderr.write("error: unknown option '--effort'\n")
        sys.exit(1)
    sys.stderr.write('Error: Unsupported model "%s" for Claude. Choose one of: haiku, claude-opus-5-5, claude-test-1.\n'
                     % model)
    sys.exit(1)
''')


def banner(model_line, *after):
    """A fresh session's screen: the banner's version line, the model line under it, then `after`."""
    return [" ▐▛███▜▌   Claude Code v2.1.352", "▝▜█████▛▘  " + model_line, "  ▘▘ ▝▝    ~/work/demo", ""] + list(after)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stub = os.path.join(self.tmp, "stub.py")
        with open(self.stub, "w") as fh:
            fh.write(STUB)
        for var in ("LAUNCHER_STUB", "LAUNCHER_STUB_VERSION", "LAUNCHER_STUB_LOG"):
            self.addCleanup(os.environ.pop, var, None)
        self.log = os.path.join(self.tmp, "calls.jsonl")
        os.environ["LAUNCHER_STUB_LOG"] = self.log

    def creates(self):
        """The `agents create` calls the stub saw: a check that defers must make none."""
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [line for line in fh if line.startswith('["agents", "create"')]

    def launch(self, model):
        return [sys.executable, self.stub, "agents", "create", "--workspace", "ws-1", "--local", "--agent", "claude",
                "--model", model, "--prompt", "Read x and follow it.", "--json"]

    def test_prefixed_id_refused_with_plain_hint(self):
        with self.assertRaises(Stop) as caught:
            launcher.refuse_prefixed("us.anthropic.claude-opus-5-5-v1:0")
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("did you mean `claude-opus-5-5`?", str(caught.exception))
        launcher.refuse_prefixed("claude-opus-5-5")  # control: a plain name passes layer 1

    def test_rejection_list_parsed(self):
        self.assertEqual(launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10),
                         ("accepted", None))
        state, detail = launcher.model_check("claude", "claude-opus-5-5-x", self.launch("claude-opus-5-5-x"), "ws-1", 10)
        self.assertEqual(state, "rejected")
        self.assertIn("did you mean `claude-opus-5-5`?", detail)
        state, detail = launcher.model_check("codex", "m", self.launch("m"), "ws-1", 10)
        self.assertEqual(state, "cannot")

    def test_probe_that_starts_a_session_stops(self):
        os.environ["LAUNCHER_STUB"] = "creates"
        with self.assertRaises(Stop) as caught:
            launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("term-probe", str(caught.exception))
        self.assertIn("report it to your partner", str(caught.exception))
        self.assertNotIn("terminals close", str(caught.exception))  # no raw command is ever printed

    def test_probe_session_is_closed_through_the_callback(self):
        # A launcher below VALIDATES_BELOW that still took the sentinel validates nothing: once the probe's session is
        # closed the check defers to the banner read-back, as on 2.0.20, so --no-model-check is never the way on.
        os.environ["LAUNCHER_STUB"] = "creates"
        closed = []
        state, detail = launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10,
                                             close=lambda tid: closed.append(tid))
        self.assertEqual(closed, ["term-probe"])
        self.assertEqual(state, "deferred")
        self.assertIn("the probe's session term-probe was closed", detail)
        with self.assertRaises(Stop) as caught:
            launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10,
                                 close=lambda tid: "no such terminal")
        self.assertIn("could not close it (no such terminal)", str(caught.exception))

    def test_a_launcher_that_does_not_validate_is_never_probed(self):
        # CLI 2.0.20 takes any --model and starts a session; the stub's `creates` mode plays that, so a probe here would
        # raise Stop 2. The version read alone decides, and no `agents create` call is made.
        os.environ["LAUNCHER_STUB"] = "creates"
        for version in ("2.0.20", "2.0.21", "paradev 2.1.0", "3.0.0", "2.0.20-rc.1"):
            with self.subTest(version):
                os.environ["LAUNCHER_STUB_VERSION"] = version
                state, detail = launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10)
                self.assertEqual(state, "deferred")
                self.assertIn("launcher does not validate models: CLI %s" % version.split()[-1].split("-")[0], detail)
        self.assertEqual(self.creates(), [])

    def test_an_unreadable_version_is_cannot_and_never_probes(self):
        os.environ["LAUNCHER_STUB"] = "creates"
        for version in ("fail", "no version here", ""):
            with self.subTest(version):
                os.environ["LAUNCHER_STUB_VERSION"] = version
                state, detail = launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10)
                self.assertEqual(state, "cannot")
                self.assertIn("version could not be read", detail)
        self.assertEqual(self.creates(), [])

    def test_an_unreadable_answer_to_a_check_with_effort_names_the_flag(self):
        # CANNOT tells the partner to pass --no-model-check when no list could be read. On a launcher that refuses
        # --effort, that would carry the same refused flag into the real launch, so the reason names --effort first.
        os.environ["LAUNCHER_STUB"] = "no-effort"
        launch = self.launch("claude-test-1")
        launch[launch.index("--prompt"):launch.index("--prompt")] = launcher.effort_args("low")
        state, detail = launcher.model_check("claude", "claude-test-1", launch, "ws-1", 10)
        self.assertEqual(state, "cannot")
        self.assertIn("carried no accepted-model list I can read", detail)
        self.assertIn("the check passed --effort low, which this launcher may not take: run again without --effort "
                      "before --no-model-check", detail)
        # Control: the same launcher without --effort answers with its list.
        self.assertEqual(launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10),
                         ("accepted", None))

    def test_another_agent_reads_no_version(self):
        self.assertEqual(launcher.model_check("codex", "m", self.launch("m"), "ws-1", 10)[0], "cannot")
        self.assertFalse(os.path.exists(self.log))

    def test_a_validating_launcher_is_probed_as_before(self):
        for version in ("2.0.13", "2.0.19"):
            with self.subTest(version):
                os.environ["LAUNCHER_STUB_VERSION"] = version
                self.assertEqual(launcher.model_check("claude", "claude-test-1", self.launch("claude-test-1"), "ws-1", 10),
                                 ("accepted", None))
        self.assertEqual(len(self.creates()), 2)

    def test_check_line_says_what_ran(self):
        self.assertEqual(launcher.check_line("accepted", None), "model check: accepted")
        self.assertEqual(launcher.check_line("deferred", "launcher does not validate models: CLI 2.0.20"),
                         "model check: not run (launcher does not validate models: CLI 2.0.20); the banner read-back "
                         "checks it")

    def test_readback_model_judges_each_banner_claude_code_draws(self):
        # The model lines Claude Code 2.1.352 drew under its banner for each --model (probed, docs/platform-notes.md).
        for model, shown in (("opus", "Opus 5.5 with high effort · Claude Max"),
                             ("claude-opus-5-5", "Opus 5.5 with high effort · Claude Max"),
                             ("sonnet[1m]", "Sonnet 5.5 · Claude Max"), ("haiku", "Haiku 5.5 · Claude Max")):
            with self.subTest(model):
                self.assertEqual(launcher.readback_model(model, banner(shown)), ("ok", shown.split(" with ")[0].split(" · ")[0]))
        for model in ("__orch_probe_invalid__", "claude-opus-9-9"):
            with self.subTest(model):
                lines = banner("%s · Claude Max" % model, 'Model "%s" isn\'t recognized · context assumed' % model)
                state, why = launcher.readback_model(model, lines)
                self.assertEqual(state, "unrecognised")
                self.assertIn("isn't recognized", why)
                state, why = launcher.readback_model(model, banner("%s · Claude Max" % model))  # the notice folded
                self.assertEqual((state, "shows the name as given" in why), ("unrecognised", True))
                state, why = launcher.readback_model(model, banner("Opus 5.5 · Claude Max",  # the notice alone
                                                                   'Model "%s" isn\'t recognized' % model))
                self.assertEqual(state, "unrecognised")
        # Another family's name is reported, never refused: `default` shows as `Opus 5.5` (probed).
        self.assertEqual(launcher.readback_model("sonnet", banner("Opus 5.5 · Claude Max")), ("unnamed", "Opus 5.5"))
        self.assertIn("shares no word with --model sonnet", launcher.readback_line("unnamed", "Opus 5.5", "sonnet"))

    def test_readback_model_never_calls_a_variant_of_the_name_given_ok(self):
        # Claude Code may draw an unknown name with another case or without a `[1m]` tail, and its notice then quotes
        # that form: either is still the name shown as given.
        for model, shown in (("claude-opus-9-9[1m]", "claude-opus-9-9"), ("Claude-Opus-9-9", "claude-opus-9-9"),
                             ("claude-opus-9-9", "Claude-Opus-9-9[1m]")):
            with self.subTest(model=model, shown=shown):
                self.assertEqual(launcher.readback_model(model, banner("%s \u00b7 Claude Max" % shown))[0], "unrecognised")
                lines = banner("Opus 5.5 \u00b7 Claude Max", 'Model "%s" isn\'t recognized' % shown)  # the notice alone
                self.assertEqual(launcher.readback_model(model, lines)[0], "unrecognised")

    def test_readback_model_on_screens_read_through_the_launcher(self):
        # `terminals read` of sessions CLI 2.0.20 launched with each --model (2026-12-18; path and plan scrubbed).
        for name, model, want in (("successor-model-opus-real.txt", "opus", ("ok", "Opus 5.5")),
                                  ("successor-model-default-real.txt", "default", ("unnamed", "Opus 5.5")),
                                  ("successor-model-unrecognised-real.txt", "__orch_probe_invalid__", "unrecognised"),
                                  ("successor-model-unrecognised-turn-real.txt", "claude-opus-9-9", "unrecognised")):
            with self.subTest(name):
                with open(os.path.join(SCREENS, name), encoding="utf-8") as fh:
                    lines = fh.read().splitlines()
                state = launcher.readback_model(model, lines)
                self.assertEqual(state if isinstance(want, tuple) else state[0], want)
                if want == "unrecognised":  # the name shown as given decides without the notice too
                    bare = [l for l in lines if "isn't recognized" not in l]
                    self.assertEqual(launcher.readback_model(model, bare)[0], "unrecognised")

    def test_readback_model_reads_only_a_model_rows_shape(self):
        for row in ("Tips for getting started", "", "\u259d\u259c\u2588\u259b\u2598"):
            with self.subTest(row):
                self.assertEqual(launcher.readback_model("opus", banner(row)[:2] if row else banner("")[:1]),
                                 (None, None))
        # The notice below the prompt row (a turn quoting it) is not the banner's.
        lines = banner("Opus 5.5 \u00b7 Claude Max", "\u276f Read x", 'Model "opus" isn\'t recognized')
        self.assertEqual(launcher.readback_model("opus", lines), ("ok", "Opus 5.5"))

    def test_readback_model_waits_for_the_model_line(self):
        self.assertEqual(launcher.readback_model("opus", []), (None, None))
        self.assertEqual(launcher.readback_model("opus", [" ▐▛███▜▌   Claude Code v2.1.352"]), (None, None))
        self.assertEqual(launcher.readback_model("opus", [" ▐▛███▜▌   Claude Code v2.1.352", "▝▜█████▛▘"]), (None, None))

    def test_check_command_replaces_only_model_and_prompt(self):
        cmd = launcher.check_command(self.launch("claude-test-1"))
        self.assertEqual(cmd[cmd.index("--model") + 1], launcher.SENTINEL_MODEL)
        self.assertEqual(cmd[cmd.index("--prompt") + 1], launcher.PROBE_PROMPT)
        self.assertEqual(len(cmd), len(self.launch("claude-test-1")))

    def test_check_command_keeps_effort(self):
        launch = self.launch("claude-test-1")
        launch[launch.index("--prompt"):launch.index("--prompt")] = ["--effort", "low"]
        cmd = launcher.check_command(launch)
        self.assertEqual(cmd[cmd.index("--effort") + 1], "low")
        self.assertEqual(cmd[cmd.index("--model") + 1], launcher.SENTINEL_MODEL)

    def test_check_effort_takes_the_claude_levels_only(self):
        for level in ("low", "medium", "high", "xhigh", "max"):
            launcher.check_effort("claude", level)
        launcher.check_effort("claude", None)  # omitted: no flag passed
        launcher.check_effort("codex", "turbo")  # another agent's level passes through
        for level, says in (("bogus", "is not a level"), ("HIGH", "is not a level"), ("ultracode", "dynamic workflows"),
                            ("", "must be non-empty"), (" ", "must be non-empty")):
            with self.subTest(level=level):
                with self.assertRaises(Stop) as caught:
                    launcher.check_effort("claude", level)
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("--effort", str(caught.exception))
                self.assertIn(says, str(caught.exception))
        with self.assertRaises(Stop):
            launcher.check_effort("codex", "")

    def test_banner_effort_reads_the_tail(self):
        self.assertEqual(launcher.banner_effort(banner("Opus 5.5 with high effort · Claude Max")), "high")
        self.assertEqual(launcher.banner_effort(banner("Haiku 5.5 with low effort · Claude Max")), "low")
        self.assertIsNone(launcher.banner_effort(banner("Sonnet 5.5 · Claude Max")))
        self.assertIsNone(launcher.banner_effort(banner("Opus 5.5 with high effort")))  # no ` · `: not a model row
        # A tail only at the end of the name: a name holding "with" mid-way is not misread.
        self.assertIsNone(launcher.banner_effort(banner("Model with high effort tuning · Claude Max")))
        self.assertEqual(launcher.banner_model(banner("Opus 5.5 with high effort · Claude Max")), "Opus 5.5")

    def test_effort_readback_line(self):
        self.assertIsNone(launcher.effort_readback("high", banner("")[:1]))  # the model row not drawn yet
        self.assertEqual(launcher.effort_readback("high", banner("Opus 5.5 with high effort · Claude Max")),
                         "effort read-back: ok (the banner shows high)")
        line = launcher.effort_readback("low", banner("Opus 5.5 with high effort · Claude Max"))
        self.assertTrue(line.startswith("effort read-back: the banner shows high, not --effort low"), line)
        line = launcher.effort_readback("low", banner("Sonnet 5.5 · Claude Max"))
        self.assertTrue(line.startswith("effort read-back: not shown"), line)

    def test_budget_names_each_part_and_the_cap(self):
        launcher.budget([("launch", 100), (None, 30), ("online", 440)])  # exactly the cap passes
        with self.assertRaises(Stop) as caught:
            launcher.budget([("launch", 100), (None, 30), ("online", 441)])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("571 s (launch 100 + 30 + online 441), over the 570 s cap", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

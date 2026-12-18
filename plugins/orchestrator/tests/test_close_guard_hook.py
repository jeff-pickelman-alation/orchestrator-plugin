"""Tests for the close guard hook (`orchestrator-paradev/hooks/close_guard.py`) as a subprocess.

The records are written by the real `orch-inbox` (a fixture that cannot disagree with the writer). The hook runs
against the real paradev plugin and its sibling core plugin, or against a temporary copy of the paradev plugin whose
sibling core is a stub `orch-inbox` (the finder's failure shapes) or whose `closeverbs.py` raises.

The hook ships log-only (`close_guard_mode` = `log`): on a destructive call in a guarded session it exits 0 and appends one
would-refuse line. The refusing path is the same code behind the switch, tested here with the switch set.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
PLUGINS = os.path.dirname(CORE)
PARADEV = os.path.join(PLUGINS, "orchestrator-paradev")
INBOX = os.path.join(CORE, "bin", "orch-inbox")
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
from test_close_verbs import NEGATIVE, POSITIVE

MODE = "CLAUDE_PLUGIN_OPTION_CLOSE_GUARD_MODE"
RAW = "superset panes close --workspace w1 --pane p1"
FINDER_STUB = """#!/usr/bin/env python3
import sys, time
mode = {mode!r}
if mode == "crash":
    print("Traceback: boom"); sys.exit(1)
if mode == "old":
    print("usage: orch-inbox: error: invalid choice: 'find'", file=sys.stderr); sys.exit(2)
if mode == "slow":
    time.sleep(30)
if mode == "other":
    print("weird", file=sys.stderr); sys.exit(7)
if mode == "match":
    print("match /x/e1 state=online key=session"); sys.exit(0)
"""


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "orch-records")  # the default records root under HOME
        os.makedirs(self.root)
        self.data = os.path.join(self.tmp, "data")
        self.plugin = PARADEV
        self.env = {}

    # --- records -----------------------------------------------------------------------------------------------
    def base_env(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_") and k != "CLAUDE_CODE_SESSION_ID"}
        env.update({"HOME": self.tmp, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"), "CLAUDE_PLUGIN_DATA": self.data,
                    "CLAUDE_PLUGIN_ROOT": self.plugin})
        env.update(self.env)
        return env

    def inbox(self, *args):
        out = subprocess.run([sys.executable, INBOX] + list(args), capture_output=True, text=True, env=self.base_env())
        self.assertEqual(out.returncode, 0, out.stderr)

    def folder(self, name):
        path = os.path.join(self.root, name)
        os.makedirs(path, exist_ok=True)
        return path

    def online(self, records, token, epoch, session, reopen=False):
        args = ["address", "set", "--dir", records, "--token", token, "--epoch", str(epoch), "--state", "online",
                "--name", "orch", "--session", session]
        self.inbox(*(args + ["--reopen"] if reopen else args))

    def closed(self, records, token, epoch):
        self.inbox("address", "set", "--dir", records, "--token", token, "--epoch", str(epoch), "--state", "closed")

    # --- the hook ------------------------------------------------------------------------------------------------
    def run_hook(self, command=RAW, session="S1", tool="Bash", raw=None, script=None, timeout=60, **extra):
        payload = {"session_id": session, "hook_event_name": "PreToolUse", "tool_name": tool,
                   "tool_input": {"command": command}}
        if session is None:
            del payload["session_id"]
        payload.update(extra)
        res = subprocess.run([sys.executable, "-B", script or os.path.join(self.plugin, "hooks", "close_guard.py")],
                             input=json.dumps(payload) if raw is None else raw, capture_output=True, text=True,
                             env=self.base_env(), timeout=timeout)
        return res

    def log_lines(self):
        path = os.path.join(self.data, "close-guard", "would-refuse.log")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return fh.read().splitlines()

    def message(self, res):
        return json.loads(res.stdout)["systemMessage"] if res.stdout.strip() else None

    def guarded_effort(self, session="S1"):
        records = self.folder("e1")
        self.online(records, "t1", 0, session)
        return records

    def refuse(self):
        self.env[MODE] = "refuse"

    # --- stubbed plugin trees ---------------------------------------------------------------------------------
    def stub_tree(self, finder_mode=None, closeverbs_source=None):
        """A copy of the paradev plugin beside a core plugin holding only a stub `orch-inbox`."""
        top = os.path.join(self.tmp, "plugins")
        plugin = os.path.join(top, "orchestrator-paradev")
        shutil.copytree(PARADEV, plugin, ignore=shutil.ignore_patterns("skills", "bin"))
        if finder_mode is not None:
            bindir = os.path.join(top, "orchestrator", "bin")
            os.makedirs(bindir)
            with open(os.path.join(bindir, "orch-inbox"), "w") as fh:
                fh.write(FINDER_STUB.format(mode=finder_mode))
            os.chmod(os.path.join(bindir, "orch-inbox"), 0o755)
        if closeverbs_source is not None:
            with open(os.path.join(plugin, "lib", "closeverbs.py"), "w") as fh:
                fh.write(closeverbs_source)
        self.plugin = plugin
        return plugin


class LogOnlyTests(Hook):
    """The shipped default: a guarded session's raw close is logged and runs."""

    def test_an_online_holder_is_logged_and_the_call_runs(self):
        self.guarded_effort()
        res = self.run_hook()
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        lines = self.log_lines()
        self.assertEqual(len(lines), 1)
        fields = lines[0].split("\t")
        self.assertRegex(fields[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(fields[1:], ["session=S1", "pair=panes close",
                                      "form=orch-close --dir <records> --token <yours> --workspace w1 --pane p1", "raw=-"])

    def test_the_log_line_holds_the_pair_and_form_and_no_other_command_text(self):
        self.guarded_effort()
        self.run_hook("echo SECRET-WORD-ONE && %s --api-key SECRET-KEY-TWO && echo SECRET-WORD-THREE" % RAW)
        text = "\n".join(self.log_lines())
        self.assertIn("pair=panes close", text)
        for secret in ("SECRET-WORD-ONE", "SECRET-KEY-TWO", "SECRET-WORD-THREE", "echo"):
            self.assertNotIn(secret, text)

    def test_a_raw_read_logs_its_reason_and_no_command_text(self):
        self.guarded_effort()
        self.run_hook("echo 'superset ws archive SECRET-ID' | bash")
        text = "\n".join(self.log_lines())
        self.assertIn("pair=workspaces archive", text)
        self.assertIn("raw=a shell the splitter cannot unwrap: bash", text)
        self.assertNotIn("SECRET-ID", text)
        self.assertNotIn("echo", text)

    def test_the_log_is_private(self):
        self.guarded_effort()
        self.run_hook()
        base = os.path.join(self.data, "close-guard")
        self.assertEqual(stat.S_IMODE(os.stat(base).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(base, "would-refuse.log")).st_mode), 0o600)

    def test_a_symlinked_temp_fallback_is_not_written_through(self):
        self.guarded_effort()
        shared = os.path.join(self.tmp, "shared-tmp")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(shared)
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(shared, "orchestrator-paradev-close-guard-%d" % os.getuid()))
        self.env = {"CLAUDE_PLUGIN_DATA": "", "TMPDIR": shared}  # no data dir: the per-user temp folder is used
        res = self.run_hook()
        self.assertEqual(res.returncode, 0)
        self.assertIn("could not write the would-refuse log", self.message(res))
        self.assertEqual(os.listdir(elsewhere), [])

    def test_every_destructive_call_adds_a_line(self):
        self.guarded_effort()
        for _ in range(3):
            self.run_hook()
        self.assertEqual(len(self.log_lines()), 3)

    def test_a_session_id_is_copied_only_when_it_is_made_of_id_characters(self):
        sys.path.insert(0, os.path.join(PARADEV, "lib"))
        import closehook
        self.assertEqual(closehook.clean("59be1495-ebe1-414c"), "59be1495-ebe1-414c")
        for odd in ("a\nb", "a\tb", "a b", "", None, "x" * 81, "a;rm"):
            self.assertEqual(closehook.clean(odd), "?")

    def test_a_closed_effort_holder_is_logged(self):
        records = self.guarded_effort("S1")
        self.closed(records, "t1", 1)
        self.run_hook(session="S1")
        self.assertEqual(len(self.log_lines()), 1)

    def test_an_unreadable_folder_beside_one_naming_the_session_does_not_stop_the_match(self):
        os.makedirs(os.path.join(self.folder("a-dir"), "ORCHESTRATOR"))
        with open(os.path.join(self.folder("b-bad"), "ORCHESTRATOR"), "w") as fh:
            fh.write("not an address\n")
        self.guarded_effort()
        self.run_hook()
        self.assertEqual(len(self.log_lines()), 1)

    def test_a_predecessor_that_ran_no_destructive_call_is_logged_after_its_successor_wrote(self):
        records = self.folder("e1")
        self.online(records, "t1", 0, "S1")
        self.online(records, "t2", 1, "S2")  # S1 is now `prev_session`
        self.run_hook(session="S1")
        self.assertEqual(len(self.log_lines()), 1)
        self.run_hook(session="S2")
        self.assertEqual(len(self.log_lines()), 2)
        self.run_hook(session="S0")  # a session no folder names
        self.assertEqual(len(self.log_lines()), 2)

    def test_a_subagent_call_is_logged_too(self):
        self.guarded_effort()
        res = self.run_hook(agent_id="a1", agent_type="general-purpose")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(len(self.log_lines()), 1)

    def test_a_session_no_folder_names_is_silent_and_logs_nothing(self):
        self.guarded_effort("S1")
        res = self.run_hook(session="S9")
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertEqual(self.log_lines(), [])

    def test_an_unguarded_session_hears_about_a_folder_the_scan_skipped(self):
        os.makedirs(os.path.join(self.folder("a-dir"), "ORCHESTRATOR"))
        res = self.run_hook(session="S9")
        self.assertEqual(res.returncode, 0)
        self.assertIn("skipped", self.message(res))
        self.assertIn("a-dir", self.message(res))
        self.assertEqual(self.log_lines(), [])

    def test_no_records_root_and_no_session_id_are_silent(self):
        shutil.rmtree(self.root)
        res = self.run_hook()
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.guarded_effort()
        res = self.run_hook(session=None)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertEqual(self.log_lines(), [])

    def test_a_call_that_is_not_destructive_logs_nothing(self):
        self.guarded_effort()
        for command in ("ls", "superset panes list --workspace w", "superset panes close -h"):
            res = self.run_hook(command)
            self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertEqual(self.log_lines(), [])

    def test_another_tool_is_ignored(self):
        self.guarded_effort()
        res = self.run_hook(tool="Read")
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        self.assertEqual(self.log_lines(), [])

    def test_the_log_never_makes_the_call_fail(self):
        self.guarded_effort()
        with open(self.data, "w") as fh:  # the data dir's place is a file: the log cannot be written
            fh.write("x")
        res = self.run_hook()
        self.assertEqual(res.returncode, 0)
        self.assertIn("would-refuse", self.message(res))


class SwitchTests(Hook):
    """`close_guard_mode`: log (default), refuse. The refusing path is built and tested behind the switch."""

    def test_the_manifest_default_is_log(self):
        with open(os.path.join(PARADEV, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            option = json.load(fh)["userConfig"]["close_guard_mode"]
        self.assertEqual(option["default"], "log")

    def test_unset_logs_and_does_not_refuse(self):
        self.guarded_effort()
        self.assertEqual(self.run_hook().returncode, 0)
        self.assertEqual(len(self.log_lines()), 1)

    def test_refuse_exits_2_with_the_paragraph_and_logs_nothing(self):
        self.guarded_effort()
        self.refuse()
        res = self.run_hook()
        self.assertEqual(res.returncode, 2)
        self.assertIn("orch-close --dir <records> --token <yours> --workspace w1 --pane p1", res.stderr)
        self.assertIn("partner: ! %s" % RAW, res.stderr)
        self.assertIn("Write tool", res.stderr)
        self.assertIn("--resume", res.stderr)
        self.assertEqual(self.log_lines(), [])

    def test_an_unreadable_mode_is_log(self):
        self.guarded_effort()
        for value in ("bogus", "", "off", "true"):
            with self.subTest(value=value):
                self.env[MODE] = value
                self.assertEqual(self.run_hook().returncode, 0)

    def test_refuse_is_read_loosely_for_case_and_blanks(self):
        self.guarded_effort()
        self.env[MODE] = " Refuse "
        self.assertEqual(self.run_hook().returncode, 2)

    def test_a_refusal_for_a_verb_the_partner_runs_names_no_form(self):
        self.guarded_effort()
        self.refuse()
        res = self.run_hook("superset stop --terminals")
        self.assertEqual(res.returncode, 2)
        self.assertIn("partner: ! superset stop --terminals", res.stderr)
        self.assertNotIn("orch-close --dir", res.stderr)

    def test_a_workspace_delete_is_refused_as_its_own_verb_with_what_it_does(self):
        """A delete named and formed as the archive points the session at an action that keeps the folder the delete
        removes."""
        self.guarded_effort()
        self.refuse()
        res = self.run_hook("superset workspaces delete w1 --local --json")
        self.assertEqual(res.returncode, 2)
        self.assertIn("(`workspaces delete`)", res.stderr)
        self.assertIn("removes the worktree folder with any uncommitted changes", res.stderr)
        self.assertIn("cannot be restored", res.stderr)
        self.assertIn("the partner's decision", res.stderr)
        self.assertIn("`orch-close --archive <id>` is the checked way to put a workspace away", res.stderr)
        self.assertIn("different action", res.stderr)
        self.assertNotIn("--archive w1", res.stderr)
        self.assertNotIn("workspaces archive", res.stderr)

    def test_a_mixed_call_names_the_pair_with_no_form(self):
        self.guarded_effort()
        self.refuse()
        res = self.run_hook("superset ws archive w1; superset ws delete w2")
        self.assertEqual(res.returncode, 2)
        self.assertIn("--archive w1", res.stderr)
        self.assertIn("`workspaces delete` removes the worktree folder", res.stderr)

    def test_a_raw_read_of_a_pair_orch_close_does_says_so(self):
        self.guarded_effort()
        self.refuse()
        res = self.run_hook("echo 'superset ws archive w1' | bash")
        self.assertEqual(res.returncode, 2)
        self.assertIn("`orch-close` does `workspaces archive`, but the call's text was read raw", res.stderr)
        self.assertNotIn("Nothing in `orch-close`", res.stderr)

    def test_a_workspace_delete_is_logged_as_its_own_pair_with_no_form(self):
        self.guarded_effort()
        self.run_hook("superset ws delete w1")
        fields = self.log_lines()[0].split("\t")
        self.assertEqual(fields[2:4], ["pair=workspaces delete", "form=-"])

    def test_refuse_leaves_an_unguarded_session_alone(self):
        self.guarded_effort("S1")
        self.refuse()
        self.assertEqual(self.run_hook(session="S9").returncode, 0)

    def test_the_refusal_is_the_planted_violation_of_the_hook(self):
        """The raw close in a guarded payload exits 2 in refuse mode; a hook that allows fails this check."""
        self.guarded_effort()
        self.refuse()
        self.assertTrue(self.refuses())
        allow_all = os.path.join(self.tmp, "allow_all.py")
        with open(allow_all, "w") as fh:
            fh.write("import sys\nsys.stdin.read()\nsys.exit(0)\n")
        self.assertFalse(self.refuses(script=allow_all))

    def refuses(self, script=None):
        return self.run_hook(script=script).returncode == 2


class TablesThroughTheHook(Hook):
    """N4: the detector's positive table runs through the hook subprocess as well as `destructive()`."""

    def test_every_positive_row_is_refused_in_refuse_mode(self):
        self.guarded_effort()
        self.refuse()
        missed = [c for c, _names in POSITIVE if self.run_hook(c).returncode != 2]
        self.assertEqual(missed, [])

    def test_every_positive_row_is_logged_in_the_default_mode(self):
        self.guarded_effort()
        for command, _names in POSITIVE:
            self.assertEqual(self.run_hook(command).returncode, 0, command)
        self.assertEqual(len(self.log_lines()), len(POSITIVE))

    def test_no_negative_row_is_refused_or_logged(self):
        self.guarded_effort()
        self.refuse()
        refused = [c for c in NEGATIVE if self.run_hook(c).returncode != 0]
        self.assertEqual(refused, [])
        self.assertEqual(self.log_lines(), [])


class FailureTests(Hook):
    """The hook's own failure never blocks or breaks the session: exit 0 with a `systemMessage` (CLAUDE.md § Hooks)."""

    def assert_noted(self, res, *words):
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        for word in words:
            self.assertIn(word, self.message(res))
        self.assertEqual(self.log_lines(), [])

    def test_an_older_core_without_find_says_to_update(self):
        self.stub_tree("old")
        self.refuse()
        self.assert_noted(self.run_hook(), "update the orchestrator plugin")

    def test_a_finder_that_crashes_is_a_note_not_a_silent_allow(self):
        self.stub_tree("crash")
        self.refuse()
        self.assert_noted(self.run_hook(), "close guard", "exit 1")

    def test_a_finder_that_times_out_is_a_note(self):
        self.stub_tree("slow")
        self.refuse()
        self.assert_noted(self.run_hook(), "timed out")

    def test_a_finder_with_another_exit_is_a_note(self):
        self.stub_tree("other")
        self.refuse()
        self.assert_noted(self.run_hook(), "exit 7")

    def test_no_core_plugin_is_a_note(self):
        self.stub_tree(None)
        self.refuse()
        self.assert_noted(self.run_hook(), "orchestrator plugin")

    def test_a_malformed_payload_is_a_note(self):
        self.refuse()
        self.assert_noted(self.run_hook(raw="{not json"), "hook input")

    def test_a_payload_that_is_not_an_object_is_a_note(self):
        self.assert_noted(self.run_hook(raw="[1]"), "hook input")

    def test_a_detector_that_raises_is_a_note(self):
        self.stub_tree("match", closeverbs_source="def destructive(command):\n    raise RuntimeError('boom')\n")
        self.refuse()
        self.assert_noted(self.run_hook(), "RuntimeError")

    def test_a_missing_lib_is_a_note(self):
        plugin = self.stub_tree("match")
        shutil.rmtree(os.path.join(plugin, "lib"))
        self.refuse()
        res = self.run_hook()
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        self.assertIn("close guard", self.message(res))

    def test_the_stub_finder_that_matches_does_refuse(self):
        """Control for the failure rows: the same stub tree, a finder that answers `match`, refuses."""
        self.stub_tree("match")
        self.refuse()
        self.assertEqual(self.run_hook().returncode, 2)


if __name__ == "__main__":
    unittest.main()

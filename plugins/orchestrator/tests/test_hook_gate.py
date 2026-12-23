"""Tests for the hooks' `gate.sh` files: which sessions start a hook's python. Each runs under `sh` and, when it is
installed, `dash` (the Linux container's `/bin/sh`)."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
CORE_GATE = os.path.join(PLUGINS, "orchestrator", "hooks", "gate.sh")
PARADEV_GATE = os.path.join(PLUGINS, "orchestrator-paradev", "hooks", "gate.sh")
SHELLS = [s for s in ("sh", "dash") if shutil.which(s)]
SID = "11111111-2222-3333-4444-555555555555"
PLANTED = "import os, sys\nopen(os.environ['SENTINEL'], 'w').write(sys.stdin.read())\nprint('ran')\n"

import sys
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
from orchlib import config

OPTION_CASES = ["true", "True", "TRUE", " true ", "\ttrue\n", "false", "False", "", "yes", "1", "untrue"]


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        self.script = os.path.join(self.tmp, "planted.py")
        self.sentinel = os.path.join(self.tmp, "sentinel")
        with open(self.script, "w") as fh:
            fh.write(PLANTED)

    def run_gate(self, shell, gate, *args, env=None, stdin="payload"):
        full = {"PATH": os.environ["PATH"], "SENTINEL": self.sentinel}
        full.update(env or {})
        return subprocess.run([shell, gate] + list(args), input=stdin, capture_output=True, text=True, env=full,
                              timeout=30)

    def mark(self, sid=SID):
        os.makedirs(os.path.join(self.data, "active"), exist_ok=True)
        open(os.path.join(self.data, "active", sid), "w").close()

    def ran(self):
        return os.path.exists(self.sentinel)

    def env(self, **extra):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CODE_SESSION_ID": SID}
        env.update(extra)
        return env

    def each(self, fn):
        for shell in SHELLS:
            if os.path.exists(self.sentinel):
                os.remove(self.sentinel)
            with self.subTest(shell=shell):
                fn(shell)


class CoreGateTests(GateCase):
    def test_marked_runs_script(self):
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "ran"))
            self.assertTrue(self.ran())
        self.each(go)

    def test_unmarked_exits_0_without_python(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertFalse(self.ran())
        self.each(go)

    def test_stdin_reaches_script(self):
        self.mark()

        def go(shell):
            self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env(), stdin="hello-json")
            with open(self.sentinel) as fh:
                self.assertEqual(fh.read(), "hello-json")
        self.each(go)

    def test_state_runs_when_watched(self):
        os.makedirs(os.path.join(self.data, "watch", SID))

        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertTrue(self.ran())
        self.each(go)

    def test_state_runs_when_marked(self):
        self.mark()

        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertTrue(self.ran())
        self.each(go)

    def test_state_unwatched_unmarked_exits_0(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(self.ran())
        self.each(go)

    def test_a_watch_of_another_session_does_not_run_state(self):
        os.makedirs(os.path.join(self.data, "watch", "other-session"))

        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env=self.env())
            self.assertFalse(self.ran())
        self.each(go)

    def test_missing_session_env_fails_open(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "marked", self.script, env={"CLAUDE_PLUGIN_DATA": self.data})
            self.assertTrue(self.ran())
        self.each(go)

    def test_missing_data_env_fails_open(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "state", self.script, env={"CLAUDE_CODE_SESSION_ID": SID})
            self.assertTrue(self.ran())
        self.each(go)

    def test_malformed_session_id_fails_open(self):
        for bad in ("a/b", "a b", "a" * 65):
            def go(shell, bad=bad):
                self.run_gate(shell, CORE_GATE, "marked", self.script,
                              env=self.env(CLAUDE_CODE_SESSION_ID=bad))
                self.assertTrue(self.ran(), bad)
            self.each(go)

    def test_a_64_character_session_id_is_gated(self):
        sid = "a" * 64

        def go(shell):
            self.run_gate(shell, CORE_GATE, "marked", self.script, env=self.env(CLAUDE_CODE_SESSION_ID=sid))
            self.assertFalse(self.ran())
        self.each(go)

    def test_unknown_mode_exits_0(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "nonsense", self.script, env=self.env())
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(self.ran())
        self.each(go)

    def test_seam_runs_for_marked_or_option(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "seam", self.script, env=self.env())
            self.assertFalse(self.ran())
            self.run_gate(shell, CORE_GATE, "seam", self.script,
                          env=self.env(CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS="true"))
            self.assertTrue(self.ran())
        self.each(go)

    def test_option_matrix_agrees_with_config_bool(self):
        for value in OPTION_CASES:
            want = config._bool(value) is True
            for shell in SHELLS:
                if os.path.exists(self.sentinel):
                    os.remove(self.sentinel)
                self.run_gate(shell, CORE_GATE, "seam", self.script,
                              env=self.env(CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS=value))
                self.assertEqual(self.ran(), want, "%r under %s" % (value, shell))


class BannerModeTests(GateCase):
    """`banner` starts its script only while `orch-boot` has armed this session's flag: it runs after every Bash call
    of every session, so a marked session without the flag must not start python either."""

    def arm(self, sid=SID):
        os.makedirs(os.path.join(self.data, "banner"), exist_ok=True)
        open(os.path.join(self.data, "banner", sid), "w").close()

    def test_runs_with_the_flag_and_not_without(self):
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "banner", self.script, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertFalse(self.ran())  # marked, no flag
            self.arm()
            proc = self.run_gate(shell, CORE_GATE, "banner", self.script, env=self.env())
            self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "ran"))
            self.assertTrue(self.ran())
            os.remove(os.path.join(self.data, "banner", SID))
        self.each(go)

    def test_another_sessions_flag_does_not_run(self):
        self.arm("aaaaaaaa-2222-3333-4444-555555555555")

        def go(shell):
            self.run_gate(shell, CORE_GATE, "banner", self.script, env=self.env())
            self.assertFalse(self.ran())
        self.each(go)

    def test_without_ids_it_exits_0_without_python(self):
        # Unlike marked/seam/state, banner does not fail open: with no data dir or a bad id no flag can exist.
        self.arm()
        cases = [{"CLAUDE_CODE_SESSION_ID": SID}, {"CLAUDE_PLUGIN_DATA": self.data},
                 self.env(CLAUDE_CODE_SESSION_ID="../" + SID), self.env(CLAUDE_CODE_SESSION_ID="a" * 65)]

        def go(shell):
            for env in cases:
                proc = self.run_gate(shell, CORE_GATE, "banner", self.script, env=env)
                self.assertEqual((proc.returncode, proc.stdout), (0, ""), env)
                self.assertFalse(self.ran(), env)
        self.each(go)


class TitleModeTests(GateCase):
    """`gate.sh title` starts its script, in any session, only for a prompt carrying the session-title marker, and hands
    the whole prompt to the script on stdin."""

    def test_runs_for_the_marker_in_an_unmarked_session_and_not_without_it(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "title", self.script, env=self.env(),
                                 stdin='{"prompt": "go (orch-session-title=t)"}')
            self.assertEqual((proc.returncode, proc.stdout), (0, "ran\n"))
            self.assertTrue(self.ran())
            os.remove(self.sentinel)
            proc = self.run_gate(shell, CORE_GATE, "title", self.script, env=self.env(), stdin='{"prompt": "go"}')
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertFalse(self.ran())
        self.each(go)

    def test_a_large_escaped_prompt_reaches_the_script_whole(self):
        body = json.dumps({"prompt": "line\nwith \"quotes\" and \\ " * 4000 + " (orch-session-title=t)"})

        def go(shell):
            self.run_gate(shell, CORE_GATE, "title", self.script, env=self.env(), stdin=body)
            with open(self.sentinel) as fh:
                self.assertEqual(fh.read(), body + "\n")  # the here-document adds the one newline
        self.each(go)

    def test_no_ids_still_runs_for_the_marker(self):
        def go(shell):
            self.run_gate(shell, CORE_GATE, "title", self.script, env={}, stdin="x orch-session-title=t")
            self.assertTrue(self.ran())
        self.each(go)


class BlockModeTests(GateCase):
    """`gate.sh block`: the PreCompact hold. Exit 2 with one stderr line only in a marked session whose soft seam
    notice has fired, with the option not false, and not for a subagent's compaction."""

    MAIN = '{"hook_event_name":"PreCompact","trigger":"auto","session_id":"%s"}' % SID

    def arm(self, soft=True, mark=True):
        if mark:
            self.mark()
        if soft:
            os.makedirs(os.path.join(self.data, "seam"), exist_ok=True)
            open(os.path.join(self.data, "seam", SID + ".soft"), "w").close()

    def block(self, shell, stdin=None, env=None):
        return self.run_gate(shell, CORE_GATE, "block", env=env if env is not None else self.env(),
                             stdin=self.MAIN if stdin is None else stdin)

    def test_block_marked_after_soft_exits_2_with_stderr_line(self):
        self.arm()

        def go(shell):
            proc = self.block(shell)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
            self.assertIn("auto-compaction", proc.stderr)
        self.each(go)

    def test_block_marked_before_soft_exits_0(self):
        self.arm(soft=False)

        def go(shell):
            proc = self.block(shell)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.each(go)

    def test_block_unmarked_exits_0(self):
        self.arm(mark=False)

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(go)

    def test_block_option_off_exits_0(self):
        self.arm()
        for value in OPTION_CASES:
            want_hold = config._bool(value) is not False
            for shell in SHELLS:
                proc = self.block(shell, env=self.env(CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD=value))
                self.assertEqual(proc.returncode, 2 if want_hold else 0, "%r under %s" % (value, shell))

    def test_block_unset_option_holds(self):
        self.arm()

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 2)
        self.each(go)

    def test_block_without_env_never_holds(self):
        self.arm()
        cases = [{}, {"CLAUDE_PLUGIN_DATA": self.data}, {"CLAUDE_CODE_SESSION_ID": SID},
                 {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CODE_SESSION_ID": "a/b"},
                 {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CODE_SESSION_ID": "a" * 65}]
        for env in cases:
            for shell in SHELLS:
                self.assertEqual(self.block(shell, env=env).returncode, 0, "%r under %s" % (env, shell))

    def test_block_subagent_string_agent_id_exits_0(self):
        self.arm()
        for payload in ('{"session_id":"%s","agent_id":"ab12"}' % SID, '{"session_id":"%s", "agent_id": "ab12"}' % SID,
                        '{"agent_id" :\t"ab12","session_id":"%s"}' % SID):
            for shell in SHELLS:
                self.assertEqual(self.block(shell, stdin=payload).returncode, 0, "%r under %s" % (payload, shell))

    def test_block_null_agent_id_holds(self):
        self.arm()

        def go(shell):
            self.assertEqual(self.block(shell, stdin='{"session_id":"x","agent_id": null}').returncode, 2)
        self.each(go)

    def test_block_never_starts_python(self):
        self.arm()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "block", self.script, env=self.env(), stdin=self.MAIN)
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(self.ran())
        self.each(go)


class HandOverHoldTests(GateCase):
    """A self re-seat's predecessor keeps its PreCompact hold after the successor's `orch-boot` unmarks it, for the
    gate's bounded time, and gains nothing else: the boot runs through `activation.boot_lines`, the decision through
    `gate.sh`."""

    SUCCESSOR = "99999999-8888-7777-6666-555555555555"
    MAIN = BlockModeTests.MAIN

    def soft(self, sid=SID):
        os.makedirs(os.path.join(self.data, "seam"), exist_ok=True)
        open(os.path.join(self.data, "seam", sid + ".soft"), "w").close()

    def successor_boots(self, state="reseating", predecessor=SID):
        from orchlib import activation
        before = {"state": state, "session": predecessor}
        env = {"HOME": self.tmp, "CLAUDE_PLUGIN_DATA": self.data}
        activation.boot_lines(self.tmp, self.data, self.SUCCESSOR, before, env, self.tmp, time.time(),
                              ps=lambda *a, **k: None)
        return activation

    def held_path(self, sid=SID):
        return os.path.join(self.data, "held", sid)

    def block(self, shell, env=None, stdin=None):
        return self.run_gate(shell, CORE_GATE, "block", env=env or self.env(), stdin=stdin or self.MAIN)

    def test_predecessor_past_soft_stays_held_after_successor_boot(self):
        self.mark()
        self.soft()
        activation = self.successor_boots()
        self.assertFalse(activation.is_marked(self.data, SID))  # no longer an orchestrator
        self.assertTrue(activation.is_marked(self.data, self.SUCCESSOR))

        def go(shell):
            proc = self.block(shell)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("auto-compaction", proc.stderr)
        self.each(go)

    def held_after_boot(self):
        """A held predecessor, its record on disk and its hold proved (the positive control every negative here needs)."""
        self.mark()
        self.soft()
        self.successor_boots()
        self.assertTrue(os.path.isfile(self.held_path()))
        for shell in SHELLS:
            self.assertEqual(self.block(shell).returncode, 2, shell)

    def age_record(self, minutes):
        old = time.time() - minutes * 60
        os.utime(self.held_path(), (old, old))

    def test_hold_stands_at_58_minutes_and_ends_at_61(self):
        self.held_after_boot()
        self.age_record(58)

        def inside(shell):
            self.assertEqual(self.block(shell).returncode, 2)
        self.each(inside)
        self.age_record(61)

        def outside(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(outside)

    @staticmethod
    def hold_seconds(gate_text):
        """The hold's bound in seconds, read from the one `find` line that ages the record; None unless exactly one."""
        bounds = re.findall(r'find "\$d/held/\$s" -prune -type f -mmin -(\d+) ', gate_text)
        return int(bounds[0]) * 60 if len(bounds) == 1 else None

    def test_the_bound_equals_the_hand_over_close_window(self):
        sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
        try:
            import screens
        finally:
            sys.path.pop(0)
        with open(CORE_GATE) as fh:
            text = fh.read()
        from orchlib import activation
        self.assertEqual(self.hold_seconds(text), screens.HANDOVER_MAX_AGE)
        self.assertEqual(activation.HOLD_MINUTES * 60, screens.HANDOVER_MAX_AGE)
        # planted: another bound, a reworded age test, and a second find line all fail the check
        self.assertNotEqual(self.hold_seconds(text.replace("-mmin -60 ", "-mmin -30 ")), screens.HANDOVER_MAX_AGE)
        self.assertIsNone(self.hold_seconds(text.replace("-type f -mmin -60 ", "-type f -newer x ")))
        line = 'find "$d/held/$s" -prune -type f -mmin -60 '
        self.assertIsNone(self.hold_seconds(text + "\n" + line))

    def test_a_predecessor_not_marked_at_the_boot_gets_no_hold(self):
        self.soft()
        self.successor_boots()
        self.assertFalse(os.path.exists(self.held_path()))

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(go)

    def test_no_hold_record_without_a_reseating_address(self):
        self.mark()
        self.soft()
        for state in ("online", "closed", None):
            self.successor_boots(state=state)
            self.assertFalse(os.path.exists(self.held_path()), state)

    def test_held_predecessor_before_its_soft_notice_is_not_held(self):
        self.held_after_boot()
        os.remove(os.path.join(self.data, "seam", SID + ".soft"))

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(go)

    def test_held_predecessor_respects_option_off_and_subagent(self):
        self.held_after_boot()
        for shell in SHELLS:
            off = self.block(shell, env=self.env(CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD="false"))
            self.assertEqual(off.returncode, 0, shell)
            sub = self.block(shell, stdin='{"session_id":"%s","agent_id":"ab12"}' % SID)
            self.assertEqual(sub.returncode, 0, shell)

    def test_another_sessions_hold_record_does_not_hold(self):
        self.soft()
        os.makedirs(os.path.join(self.data, "held"))
        open(self.held_path(self.SUCCESSOR), "w").close()

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(go)

    def test_only_a_fresh_regular_file_holds(self):
        self.soft()
        held = os.path.join(self.data, "held")
        os.makedirs(os.path.join(held, SID))  # a directory with a fresh child
        open(os.path.join(held, SID, "child"), "w").close()
        old = time.time() - 3 * 3600
        os.utime(os.path.join(held, SID), (old, old))

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(go)
        shutil.rmtree(os.path.join(held, SID))
        target = os.path.join(self.tmp, "target")
        open(target, "w").close()
        os.symlink(target, os.path.join(held, SID))  # a fresh symlink to a fresh file
        self.each(go)

    def test_without_find_the_hold_fails_open_and_quiet(self):
        self.held_after_boot()
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(tools)
        for name in ("cat", "grep"):
            os.symlink(shutil.which(name), os.path.join(tools, name))

        def go(shell):
            proc = subprocess.run([shutil.which(shell), CORE_GATE, "block"], input=self.MAIN, capture_output=True,
                                  text=True, env=dict(self.env(), PATH=tools), timeout=30)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.each(go)

    def test_held_predecessor_starts_no_other_hook(self):
        self.held_after_boot()
        for mode in ("marked", "seam", "state"):
            def go(shell, mode=mode):
                proc = self.run_gate(shell, CORE_GATE, mode, self.script, env=self.env())
                self.assertEqual(proc.returncode, 0)
                self.assertFalse(self.ran(), mode)
            self.each(go)
        paradev = os.path.join(self.tmp, "plugins", "data", "orchestrator-paradev-m")
        os.makedirs(paradev)
        os.symlink(self.data, os.path.join(self.tmp, "plugins", "data", "orchestrator-m"))

        def go_paradev(shell):
            proc = self.run_gate(shell, PARADEV_GATE, "marked", self.script,
                                 env={"CLAUDE_PLUGIN_DATA": paradev, "CLAUDE_CODE_SESSION_ID": SID})
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(self.ran())
        self.each(go_paradev)

    def test_unmark_ends_the_hold(self):
        self.held_after_boot()
        from orchlib import activation
        self.assertTrue(activation.unmark(self.data, SID))
        self.assertFalse(os.path.exists(self.held_path()))

        def go(shell):
            self.assertEqual(self.block(shell).returncode, 0)
        self.each(go)


class KillModeTests(GateCase):
    """`gate.sh kill`: the kill guard's gate. It starts python only in a marked session, and only for a call whose text holds
    `kill` or `pgrep`; it never runs on a guess, and the script's exit status is its own."""
    HIT = '{"tool_input":{"command":"pkill -f x"}}'
    MISS = '{"tool_input":{"command":"ls -la"}}'

    def test_marked_with_the_word_runs_script_and_gets_stdin(self):
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin=self.HIT)
            self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "ran"))
            with open(self.sentinel) as fh:
                self.assertEqual(fh.read(), self.HIT)
        self.each(go)

    def test_a_call_without_the_words_starts_no_python(self):
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin=self.MISS)
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertFalse(self.ran())
        self.each(go)

    def test_pgrep_alone_runs_script(self):
        self.mark()

        def go(shell):
            self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin='{"c":"kill $(pgrep x)"}')
            self.assertTrue(self.ran())
        self.each(go)

    def test_unmarked_session_is_untouched(self):
        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin=self.HIT)
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertFalse(self.ran())
        self.each(go)

    def test_another_sessions_marker_does_not_run(self):
        self.mark("99999999-2222-3333-4444-555555555555")

        def go(shell):
            self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin=self.HIT)
            self.assertFalse(self.ran())
        self.each(go)

    def test_no_guess_without_ids(self):
        # Unlike `marked`, a session the gate cannot name is not guarded: a plain session must stay untouched.
        self.mark()
        for env in ({}, {"CLAUDE_PLUGIN_DATA": self.data}, {"CLAUDE_CODE_SESSION_ID": SID},
                    self.env(CLAUDE_CODE_SESSION_ID="bad/id"), self.env(CLAUDE_CODE_SESSION_ID="a" * 65)):
            def go(shell, env=env):
                proc = self.run_gate(shell, CORE_GATE, "kill", self.script, env=env, stdin=self.HIT)
                self.assertEqual((proc.returncode, proc.stdout), (0, ""))
                self.assertFalse(self.ran())
            self.each(go)

    def test_the_scripts_refusal_status_passes_through(self):
        self.mark()
        refuse = os.path.join(self.tmp, "refuse.py")
        with open(refuse, "w") as fh:
            fh.write("import sys\nsys.stderr.write('no\\n')\nsys.exit(2)\n")

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", refuse, env=self.env(), stdin=self.HIT)
            self.assertEqual((proc.returncode, proc.stderr), (2, "no\n"))
        self.each(go)

    def test_the_text_reaches_the_script_byte_for_byte(self):
        # a backslash escape, a printf conversion and a trailing blank survive: `echo` would turn `\\n` into a newline under dash
        self.mark()
        text = '{"tool_input":{"command":"cd /x\\npkill %s \\\\ \\t -f x "}}'

        def go(shell):
            self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin=text)
            with open(self.sentinel) as fh:
                self.assertEqual(fh.read(), text)
        self.each(go)

    def test_a_large_payload_reaches_the_script(self):
        self.mark()
        text = '{"tool_input":{"command":"pkill x"},"pad":"' + "a" * (200 * 1024) + '"}'

        def go(shell):
            self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin=text)
            with open(self.sentinel) as fh:
                self.assertEqual(len(fh.read()), len(text))
        self.each(go)

    def test_a_missing_script_never_blocks(self):
        # python's own status for a script it cannot open is 2, the refusal's
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", os.path.join(self.tmp, "gone.py"), env=self.env(), stdin=self.HIT)
            self.assertEqual(proc.returncode, 0)
        self.each(go)

    def test_an_unreadable_script_never_blocks(self):
        # python's status for a script it cannot read is 2 too
        self.mark()
        locked = os.path.join(self.tmp, "locked.py")
        with open(locked, "w") as fh:
            fh.write(PLANTED)
        os.chmod(locked, 0)
        if os.access(locked, os.R_OK):
            return  # root reads a mode 0 file: nothing to test here (a skip would move CI's expected skip count)

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", locked, env=self.env(), stdin=self.HIT)
            self.assertEqual(proc.returncode, 0)
        self.each(go)

    def test_a_script_that_fails_with_another_status_never_blocks(self):
        self.mark()
        for code in (1, 3, 126):
            crash = os.path.join(self.tmp, "crash%d.py" % code)
            with open(crash, "w") as fh:
                fh.write("import sys\nsys.exit(%d)\n" % code)

            def go(shell, crash=crash):
                proc = self.run_gate(shell, CORE_GATE, "kill", crash, env=self.env(), stdin=self.HIT)
                self.assertEqual(proc.returncode, 0)
            self.each(go)

    def test_empty_stdin_starts_no_python(self):
        self.mark()

        def go(shell):
            proc = self.run_gate(shell, CORE_GATE, "kill", self.script, env=self.env(), stdin="")
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(self.ran())
        self.each(go)


class ParadevGateTests(GateCase):
    def layout(self, core_name, paradev_name, mark=True, core_exists=True):
        base = os.path.join(self.tmp, "plugins", "data")
        core = os.path.join(base, core_name)
        paradev = os.path.join(base, paradev_name)
        os.makedirs(paradev)
        if core_exists:
            os.makedirs(os.path.join(core, "active"))
            if mark:
                open(os.path.join(core, "active", SID), "w").close()
        return paradev

    def go(self, paradev, expect_run):
        def go(shell):
            self.run_gate(shell, PARADEV_GATE, "marked", self.script,
                          env={"CLAUDE_PLUGIN_DATA": paradev, "CLAUDE_CODE_SESSION_ID": SID})
            self.assertEqual(self.ran(), expect_run)
        self.each(go)

    def test_paradev_gate_reads_core_marker(self):
        self.go(self.layout("orchestrator-mkt", "orchestrator-paradev-mkt"), True)

    def test_paradev_gate_unmarked_session_does_not_run(self):
        self.go(self.layout("orchestrator-mkt", "orchestrator-paradev-mkt", mark=False), False)

    def test_paradev_gate_inline_layout(self):
        self.go(self.layout("orchestrator-inline", "orchestrator-paradev-inline", mark=False), False)

    def test_paradev_inline_beside_installed_core_fails_open(self):
        base = os.path.join(self.tmp, "plugins", "data")
        os.makedirs(os.path.join(base, "orchestrator-mkt", "active"))
        paradev = os.path.join(base, "orchestrator-paradev-inline")
        os.makedirs(paradev)
        self.go(paradev, True)

    def test_paradev_gate_no_core_active_dir_fails_open(self):
        self.go(self.layout("orchestrator-mkt", "orchestrator-paradev-mkt", core_exists=False), True)

    def test_paradev_gate_unknown_layout_fails_open(self):
        paradev = os.path.join(self.tmp, "somewhere", "elsewhere")
        os.makedirs(paradev)
        self.go(paradev, True)


if __name__ == "__main__":
    unittest.main()

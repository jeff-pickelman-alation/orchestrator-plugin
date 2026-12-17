"""Tests for the context-seam hook and the orchlib helpers it uses."""
import json
import os
import time
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
HOOK = os.path.join(PLUGIN, "hooks", "context_seam.py")
FIXTURES = os.path.join(HERE, "fixtures", "transcripts")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import config, contextseam, handhook

with open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json"), encoding="utf-8") as _fh:
    _CFG = json.load(_fh)["userConfig"]
MANIFEST_SOFT = _CFG["seam_soft"]["default"]
MANIFEST_HARD = _CFG["seam_hard"]["default"]

SOFT_PREFIX = "[context-seam]"
HARD_PREFIX = "[context-seam:hard]"
CONFIG_PREFIX = "[context-seam:config]"
SEAM_HOOK_CMD = "python3 /somewhere/context-seam-warn.py"


def assistant(tokens, split=(0.1, 0.2, 0.7)):
    a = int(tokens * split[0])
    b = int(tokens * split[1])
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "usage": {
                "input_tokens": a,
                "cache_creation_input_tokens": b,
                "cache_read_input_tokens": tokens - a - b,
            },
        },
    }


class HookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg_dir = os.path.join(self.tmp, "cfg")
        self.data = os.path.join(self.tmp, "data")
        self.proj = os.path.join(self.tmp, "proj")
        self.tmpdir = os.path.join(self.tmp, "tmpdir")
        for d in (self.cfg_dir, self.proj, self.tmpdir):
            os.makedirs(d)
        self.session = "sess-1"
        self.env_extra = {}

    # -- helpers --------------------------------------------------------------
    def transcript(self, tokens, name="t.jsonl", extra_lines=()):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            for line in extra_lines:
                fh.write(json.dumps(line) + "\n")
            fh.write(json.dumps(assistant(tokens)) + "\n")
        return path

    def env(self, **overrides):
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": self.tmp,
            "TMPDIR": self.tmpdir,
            "CLAUDE_CONFIG_DIR": self.cfg_dir,
            "CLAUDE_PLUGIN_ROOT": PLUGIN,
            "CLAUDE_PLUGIN_DATA": self.data,
            "CLAUDE_PROJECT_DIR": self.proj,
        }
        env.update(self.env_extra)
        env.update(overrides)
        return {k: v for k, v in env.items() if v is not None}

    def configure(self, soft=None, hard=None, enabled=None):
        if soft is not None:
            self.env_extra[config.SOFT_VAR] = str(soft)
        if hard is not None:
            self.env_extra[config.HARD_VAR] = str(hard)
        if enabled is not None:
            self.env_extra[config.ENABLED_VAR] = "true" if enabled else "false"

    def run_hook(self, payload=None, raw=None, **env_overrides):
        stdin = raw if raw is not None else json.dumps(payload)
        proc = subprocess.run(
            [sys.executable, HOOK], input=stdin, capture_output=True, text=True, env=self.env(**env_overrides), timeout=30
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def payload(self, path, **extra):
        data = {
            "session_id": self.session,
            "transcript_path": path,
            "hook_event_name": "PostToolUse",
            "cwd": self.proj,
        }
        data.update(extra)
        return data

    def fire(self, tokens, **extra):
        return self.run_hook(self.payload(self.transcript(tokens), **extra))

    def context(self, out):
        return json.loads(out)["hookSpecificOutput"]["additionalContext"]

    def write_json(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def hook_settings(self, command=SEAM_HOOK_CMD):
        return {"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": command}]}]}}


class ReseatHintTests(HookCase):
    """The soft notice carries a one-line hint to set `reseat-self: yes` when a session-launching backend preset is
    installed and the policy never answered the question."""
    HINT = "reseat-self: yes"

    def install_backend(self, skill="orchestrator-reseat", plugin="orchestrator-paradev"):
        root = os.path.join(self.tmp, "install", plugin)
        os.makedirs(os.path.join(root, "skills", skill))
        with open(os.path.join(root, "skills", skill, "SKILL.md"), "w") as fh:
            fh.write("---\nname: %s\n---\n" % skill)
        self.write_json(os.path.join(self.cfg_dir, "plugins", "installed_plugins.json"),
                        {"plugins": {plugin + "@m": [{"scope": "user", "installPath": root}]}})

    def policy(self, text):
        with open(os.path.join(self.cfg_dir, "orchestrator-policy.md"), "w") as fh:
            fh.write(text)

    def soft(self):
        self.configure(soft=100000, hard=300000)
        self.session += "x"  # a fresh session: the tier marker is per session
        return self.context(self.fire(100000))

    def test_hint_when_backend_installed_and_policy_has_no_reseat_self_line(self):
        self.install_backend()
        self.policy("- merge: you\n")
        text = self.soft()
        self.assertEqual(text.count(self.HINT), 1, text)
        self.assertIn("/clear", text.split(self.HINT)[1].splitlines()[0])

    def test_hint_without_a_policy_file(self):
        self.install_backend()
        self.assertIn(self.HINT, self.soft())

    def test_no_hint_when_the_policy_answered_either_way(self):
        self.install_backend()
        for answer in ("yes", "no"):
            with self.subTest(answer):
                self.policy("- reseat-self: %s\n" % answer)
                self.assertNotIn(self.HINT, self.soft())

    def test_no_hint_without_a_session_launching_backend(self):
        self.policy("- merge: you\n")
        self.assertNotIn(self.HINT, self.soft())  # nothing installed
        self.install_backend(skill="paradev-adapter")
        self.assertNotIn(self.HINT, self.soft())  # a plugin without the reseat skill

    def test_hard_notice_carries_no_hint(self):
        self.install_backend()
        self.configure(soft=100000, hard=120000)
        self.assertNotIn(self.HINT, self.context(self.fire(130000)))


class SoftHardTests(HookCase):
    def test_soft_fires_once_per_tier(self):
        self.configure(soft=100000, hard=300000)
        first = self.fire(100000)
        self.assertTrue(self.context(first).startswith(SOFT_PREFIX))
        self.assertEqual(self.fire(100500), "")  # same 20k tier: quiet
        again = self.fire(120000)  # next tier: reminded
        self.assertTrue(self.context(again).startswith(SOFT_PREFIX))
        self.assertEqual(self.fire(99999), "")  # below soft: quiet

    def test_trailing_zero_usage_synthetic_and_sidechain_entries_are_skipped(self):
        self.configure(soft=100000, hard=300000)
        zero = assistant(0)
        synth = assistant(5)
        synth["message"]["model"] = "<synthetic>"
        side = dict(assistant(10), isSidechain=True)
        path = os.path.join(self.tmp, "mixed.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for e in (assistant(150000), zero, synth, side):
                fh.write(json.dumps(e) + "\n")
        out = self.run_hook(self.payload(path))
        self.assertTrue(self.context(out).startswith(SOFT_PREFIX))
        # control: the same trailing entries with no 150k entry before them stay silent
        path2 = os.path.join(self.tmp, "only-noise.jsonl")
        with open(path2, "w", encoding="utf-8") as fh:
            for e in (zero, synth, side):
                fh.write(json.dumps(e) + "\n")
        self.assertEqual(self.run_hook(self.payload(path2, session_id="other")), "")

    def test_session_id_cannot_escape_the_state_dir(self):
        self.configure(soft=100000, hard=300000)
        out = self.run_hook(self.payload(self.transcript(100000), session_id="../../escaped"))
        self.assertTrue(self.context(out).startswith(SOFT_PREFIX))  # control: the hook still fires and claims a marker
        state = os.path.join(self.data, "seam")
        self.assertEqual(len(os.listdir(state)), 1)
        self.assertIn("escaped", os.listdir(state)[0])
        outside = [
            os.path.join(d, n) for d, _, names in os.walk(self.tmp) for n in names
            if "escaped" in n and not d.startswith(state)
        ]
        self.assertEqual(outside, [])  # nothing named after the id exists outside the state dir

    def test_hard_below_soft_still_fires(self):
        self.configure(soft=260000, hard=150000)
        out = self.fire(180000)
        self.assertTrue(self.context(out).startswith(HARD_PREFIX))

    def test_hard_fires_with_path_last_instruction(self):
        self.configure(soft=100000, hard=300000)
        out = json.loads(self.fire(300000))
        msg = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(msg.startswith(HARD_PREFIX), msg)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("systemMessage", out)
        tail = msg.rstrip()[-160:]
        self.assertIn("last line", tail)
        self.assertIn("ABSOLUTE PATH", tail)

    def test_soft_tells_orchestrators_to_follow_reseat_before_asking_for_clear(self):
        self.configure(soft=100000, hard=300000)
        out = json.loads(self.fire(100000))
        msg = out["hookSpecificOutput"]["additionalContext"]
        sentence = ("Orchestrators only (a seat never does this): if your policy grants self re-seat and a backend "
                    "preset that launches sessions is installed, follow orchestrator-reseat instead of asking for /clear, "
                    "and decide that before you write anything to your address file. Otherwise, and for every seat:")
        self.assertIn(sentence, msg)
        self.assertLess(msg.index("(1) write or refresh"), msg.index(sentence))
        self.assertLess(msg.index(sentence), msg.index("(2) tell your human"))
        self.assertIn("unless this is an orchestrator that re-seats itself; then let it.", out["systemMessage"])

    def test_hard_names_the_reseat_row_before_the_path_last_sentence(self):
        self.configure(soft=100000, hard=300000)
        out = json.loads(self.fire(300000))
        msg = out["hookSpecificOutput"]["additionalContext"]
        clause = "an orchestrator authorised to re-seat itself follows orchestrator-reseat's hard-stop row"
        self.assertIn(clause, msg)
        self.assertLess(msg.index(clause), msg.index("print its ABSOLUTE PATH"))
        self.assertIn("unless this is an orchestrator that re-seats itself; then let it.", out["systemMessage"])
        # control: the soft message carries no hard-stop clause
        soft = json.loads(self.fire(100000, session_id="other"))["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("hard-stop row", soft)

    def test_hard_default_continuation_is_outside_the_worktree(self):
        self.configure(soft=100000, hard=300000)
        msg = self.context(self.fire(300000))
        self.assertIn(os.path.join(self.data, "continuations") + os.sep, msg)
        self.assertNotIn("artifacts", msg)
        self.assertIn("never commit", msg)

    def test_default_location_tells_a_slash_branch_how_to_become_a_filename(self):
        self.configure(soft=100000, hard=300000)
        msg = self.context(self.fire(300000))
        self.assertIn("feat/foo", msg)
        self.assertIn("repo-feat-foo.md", msg)
        self.assertIn("mkdir -p -m 700", msg)
        self.assertIn("chmod 700", msg)

    def test_hard_default_without_data_dir_names_no_path(self):
        self.configure(soft=100000, hard=300000)
        msg = self.context(self.run_hook(self.payload(self.transcript(300000)), CLAUDE_PLUGIN_DATA=None))
        self.assertIn("outside the worktree", msg)
        self.assertNotIn("artifacts", msg)

    def test_both_tiers_name_the_skill(self):
        self.configure(soft=100000, hard=300000)
        self.assertIn("context-continuation skill", self.context(self.fire(150000)))
        self.assertIn("context-continuation skill", self.context(self.fire(300000)))

    def test_soft_waits_for_the_next_boundary(self):
        self.configure(soft=100000, hard=300000)
        msg = self.context(self.fire(150000))
        self.assertIn("next natural boundary", msg)
        self.assertNotIn("Do this now", msg)
        self.assertIn("orchestrator", msg)

    def test_soft_says_to_end_on_the_path(self):
        self.configure(soft=100000, hard=300000)
        msg = self.context(self.fire(150000))
        self.assertIn("alone on the last line", msg)
        self.assertIn("Clear and resume step 4", msg)

    def test_hard_marker_independent_of_soft_in_same_tier(self):
        self.configure(soft=100000, hard=110000)  # hard not a multiple of the tier size
        self.assertTrue(self.context(self.fire(100000)).startswith(SOFT_PREFIX))
        self.assertTrue(self.context(self.fire(110000)).startswith(HARD_PREFIX))

    def test_disabled_switch_prints_nothing(self):
        self.configure(soft=1000, hard=2000, enabled=False)
        self.assertEqual(self.fire(5000), "")
        self.assertFalse(os.path.exists(os.path.join(self.data, "seam")))

    def test_unset_options_fall_back_to_manifest_defaults(self):
        for key in (config.SOFT_VAR, config.HARD_VAR, config.ENABLED_VAR):
            self.assertNotIn(key, self.env())
        self.assertEqual(self.fire(MANIFEST_SOFT - 1), "")
        soft_out = self.fire(MANIFEST_SOFT)
        self.assertTrue(self.context(soft_out).startswith(SOFT_PREFIX))
        self.assertIn("{:,}".format(MANIFEST_SOFT), self.context(soft_out))
        hard_out = self.fire(MANIFEST_HARD)
        self.assertTrue(self.context(hard_out).startswith(HARD_PREFIX))

    def test_configured_values_override_manifest(self):
        self.configure(soft=50000, hard=90000)
        self.assertTrue(self.context(self.fire(50000)).startswith(SOFT_PREFIX))
        # control: a session below the configured soft tier is quiet
        self.assertEqual(self.fire(49999, session_id="other"), "")

    def test_garbage_option_values_fall_back(self):
        self.env_extra[config.SOFT_VAR] = "lots"
        self.env_extra[config.HARD_VAR] = ""
        self.env_extra[config.ENABLED_VAR] = "maybe"
        self.assertEqual(self.fire(MANIFEST_SOFT - 1), "")
        self.assertTrue(self.context(self.fire(MANIFEST_SOFT)).startswith(SOFT_PREFIX))

    def test_unreadable_manifest_prints_config_line_once(self):
        empty_root = os.path.join(self.tmp, "emptyroot")
        os.makedirs(empty_root)
        out = self.run_hook(self.payload(self.transcript(MANIFEST_SOFT)), CLAUDE_PLUGIN_ROOT=empty_root)
        self.assertTrue(self.context(out).startswith(CONFIG_PREFIX), out)
        again = self.run_hook(self.payload(self.transcript(MANIFEST_SOFT)), CLAUDE_PLUGIN_ROOT=empty_root)
        self.assertEqual(again, "")
        # control: options supplied by env make the manifest unnecessary, so no config line appears
        self.configure(soft=1000, hard=2000)
        other = self.run_hook(
            self.payload(self.transcript(1000), session_id="s2"), CLAUDE_PLUGIN_ROOT=empty_root
        )
        self.assertTrue(self.context(other).startswith(SOFT_PREFIX))

    def test_subagent_payload_suppressed_and_tier_left_intact(self):
        self.configure(soft=100000, hard=300000)
        path = self.transcript(100000)
        self.assertEqual(self.run_hook(self.payload(path, agent_id="agent-7", agent_type="Explore")), "")
        # the tier was not consumed, so the parent's own next call still gets it
        self.assertTrue(self.context(self.run_hook(self.payload(path))).startswith(SOFT_PREFIX))

    def test_agent_type_alone_does_not_suppress(self):
        self.configure(soft=100000, hard=300000)
        out = self.run_hook(self.payload(self.transcript(100000), agent_type="my-seat"))
        self.assertTrue(self.context(out).startswith(SOFT_PREFIX))

    def test_state_in_plugin_data(self):
        self.configure(soft=100000, hard=300000)
        self.fire(100000)
        markers = os.listdir(os.path.join(self.data, "seam"))
        self.assertEqual(len(markers), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "claude-context-seam")))


class HoldTests(HookCase):
    """The auto-compact hold's announcement and its soft record: `seam/<session>.soft` is claimed by the first soft or
    hard notice in a marked session, and that notice says the hold is on."""
    HELD = "held off in this session"

    def mark(self, session=None):
        directory = os.path.join(self.data, "active")
        os.makedirs(directory, exist_ok=True)
        open(os.path.join(directory, session or self.session), "w").close()

    def soft_record(self):
        return os.path.exists(os.path.join(self.data, "seam", self.session + ".soft"))

    def both(self, out):
        data = json.loads(out)
        return data["hookSpecificOutput"]["additionalContext"], data.get("systemMessage", "")

    def test_marked_with_hold_says_held(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        text, system = self.both(self.fire(100000))
        self.assertIn("Auto-compact is now held off in this session", text)
        self.assertIn("\"Prompt is too long\"", text)
        self.assertNotIn("expected to", text)
        self.assertTrue(system.endswith("; auto-compaction is now held off in this session (it will end at the "
                                        "window instead of summarising)"), system)

    def test_marked_with_hold_and_unset_key_says_held(self):
        self.mark()  # no settings file anywhere: the key is unset, which is not off
        self.configure(soft=100000, hard=300000)
        self.assertIsNone(config.autocompact_enabled(self.env(), cwd=self.proj, managed_path=os.devnull))
        self.assertIn(self.HELD, self.context(self.fire(100000)))

    def test_marked_hold_off_says_on(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.env_extra["CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD"] = "false"
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), {"autoCompactEnabled": True})
        text, system = self.both(self.fire(100000))
        self.assertIn("Auto-compact is on", text)
        self.assertNotIn(self.HELD, text + system)
        self.assertFalse(self.soft_record())

    def test_setting_off_says_off(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), {"autoCompactEnabled": False})
        text, system = self.both(self.fire(100000))
        self.assertIn("Auto-compact is off", text)
        self.assertNotIn(self.HELD, text + system)

    def test_unmarked_seam_all_sessions_never_says_held(self):
        self.configure(soft=100000, hard=300000)
        self.env_extra["CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS"] = "true"
        text, system = self.both(self.fire(100000))
        self.assertNotIn(self.HELD, text + system)
        self.assertFalse(self.soft_record())
        self.assertTrue(text.startswith(SOFT_PREFIX))

    def held_predecessor(self, minutes=1):
        directory = os.path.join(self.data, "held")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, self.session)
        open(path, "w").close()
        old = time.time() - minutes * 60
        os.utime(path, (old, old))
        os.makedirs(os.path.join(self.data, "seam"), exist_ok=True)
        open(os.path.join(self.data, "seam", self.session + ".soft"), "w").close()

    def test_held_predecessor_with_seam_all_sessions_says_held(self):
        self.held_predecessor()
        self.configure(soft=100000, hard=300000)
        self.env_extra["CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS"] = "true"
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), {"autoCompactEnabled": True})
        text, system = self.both(self.fire(100000))
        self.assertIn(self.HELD, text)
        self.assertNotIn("is now held off", system)  # its hold was announced while it was marked

    def test_live_record_without_a_soft_record_says_on(self):
        self.held_predecessor()
        os.remove(os.path.join(self.data, "seam", self.session + ".soft"))  # never told while it was marked
        self.configure(soft=100000, hard=300000)
        self.env_extra["CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS"] = "true"
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), {"autoCompactEnabled": True})
        text, system = self.both(self.fire(100000))
        self.assertIn("Auto-compact is on", text)
        self.assertNotIn(self.HELD, text + system)
        self.assertFalse(self.soft_record())  # an unmarked session is never claimed into a hold

    def test_predecessor_past_the_hold_says_on(self):
        self.held_predecessor(minutes=61)
        self.configure(soft=100000, hard=300000)
        self.env_extra["CLAUDE_PLUGIN_OPTION_SEAM_ALL_SESSIONS"] = "true"
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), {"autoCompactEnabled": True})
        text, system = self.both(self.fire(100000))
        self.assertIn("Auto-compact is on", text)
        self.assertNotIn(self.HELD, text + system)

    def test_soft_emission_claims_soft_record(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.assertFalse(self.soft_record())
        self.fire(100000)
        self.assertTrue(self.soft_record())

    def test_no_notice_no_soft_record(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.fire(50000)
        self.assertFalse(self.soft_record())

    def test_hard_first_emission_claims_soft_record(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.fire(320000)
        self.assertTrue(self.soft_record())

    def test_hard_first_message_names_hold(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        text, _system = self.both(self.fire(320000))
        self.assertTrue(text.startswith(HARD_PREFIX))
        self.assertIn("Auto-compact is now held off in this session", text)

    def test_hard_system_message_names_hold(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        _text, system = self.both(self.fire(320000))
        self.assertIn("auto-compaction is now held off in this session", system)

    def test_later_notices_do_not_repeat_hold_suffix(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.fire(100000)
        text, system = self.both(self.fire(120000))  # the next tier's soft notice: the record already exists
        self.assertNotIn("is now held off", system)
        self.assertIn("held off", text)  # the model text stays truthful about compaction
        text, system = self.both(self.fire(320000))
        self.assertTrue(text.startswith(HARD_PREFIX))
        self.assertNotIn("held off", text + system)

    def test_subagent_tool_call_claims_nothing(self):
        self.mark()
        self.configure(soft=100000, hard=300000)
        self.assertEqual(self.run_hook(self.payload(self.transcript(100000), agent_id="agent-7")), "")
        self.assertFalse(self.soft_record())

    def test_hold_option_matrix_matches_sh(self):
        import test_hook_gate as gate_tests
        manifest = os.path.join(PLUGIN, ".claude-plugin", "plugin.json")
        for value in gate_tests.OPTION_CASES:
            env = {config.HOLD_VAR: value}
            want_hold = config.autocompact_hold(env, manifest)
            gate = gate_tests.BlockModeTests("test_block_unset_option_holds")
            gate.setUp()
            self.addCleanup(gate.doCleanups)
            gate.arm()
            for shell in gate_tests.SHELLS:
                code = gate.block(shell, env=gate.env(CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD=value)).returncode
                self.assertEqual(code == 2, want_hold, "%r under %s" % (value, shell))

    def test_unset_and_unreadable_manifest_hold(self):
        self.assertTrue(config.autocompact_hold({}, os.path.join(self.tmp, "no-such.json")))


class HandHookTests(HookCase):
    def seed(self, where):
        paths = {
            "user": os.path.join(self.cfg_dir, "settings.json"),
            "project": os.path.join(self.proj, ".claude", "settings.json"),
            "local": os.path.join(self.proj, ".claude", "settings.local.json"),
        }
        self.write_json(paths[where], self.hook_settings())

    def test_defers_to_hand_installed_hook(self):
        self.configure(soft=100000, hard=300000)
        for where in ("user", "project", "local"):
            with self.subTest(where=where):
                self.setUp()
                self.configure(soft=100000, hard=300000)
                self.seed(where)
                first = self.fire(150000)
                self.assertTrue(self.context(first).startswith(CONFIG_PREFIX), first)
                self.assertNotIn(SOFT_PREFIX, first)
                self.assertEqual(first.count(CONFIG_PREFIX), 1)
                self.assertEqual(self.fire(180000), "")  # once per session, and no seam warning
        # control: nothing seeded -> the normal warning
        self.setUp()
        self.configure(soft=100000, hard=300000)
        self.assertTrue(self.context(self.fire(150000)).startswith(SOFT_PREFIX))

    def test_defers_to_renamed_script_found_by_content(self):
        script = os.path.join(self.tmp, "mytool.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("print('[context-seam] hi')\n")
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), self.hook_settings("python3 " + script))
        self.configure(soft=100000, hard=300000)
        self.assertTrue(self.context(self.fire(150000)).startswith(CONFIG_PREFIX))

    def test_unrelated_hook_does_not_defer(self):
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), self.hook_settings("echo hello"))
        self.configure(soft=100000, hard=300000)
        self.assertTrue(self.context(self.fire(150000)).startswith(SOFT_PREFIX))


class AutoCompactTests(HookCase):
    def soft_text(self):
        self.configure(soft=100000, hard=300000)
        return self.context(self.fire(100000))

    def write_user(self, value):
        self.write_json(os.path.join(self.cfg_dir, "settings.json"), {"autoCompactEnabled": value})

    def test_autocompact_resolution(self):
        env = {"CLAUDE_CONFIG_DIR": self.cfg_dir}
        managed = os.path.join(self.tmp, "managed.json")
        legacy = os.path.join(self.tmp, "legacy.json")
        call = lambda e=env: config.autocompact_enabled(e, cwd=self.proj, managed_path=managed, legacy_path=legacy)
        self.assertIsNone(call())  # nothing says anything
        self.write_json(legacy, {"autoCompactEnabled": False})
        self.assertFalse(call())  # legacy key last
        self.write_user(True)
        self.assertTrue(call())  # user settings beat legacy
        self.write_json(os.path.join(self.proj, ".claude", "settings.json"), {"autoCompactEnabled": False})
        self.assertFalse(call())  # project beats user
        self.write_json(os.path.join(self.proj, ".claude", "settings.local.json"), {"autoCompactEnabled": True})
        self.assertTrue(call())  # project-local beats project
        self.write_json(managed, {"autoCompactEnabled": False})
        self.assertFalse(call())  # managed beats project-local
        self.write_json(managed, {"autoCompactEnabled": True})
        self.assertTrue(call())
        self.assertFalse(call(dict(env, DISABLE_AUTO_COMPACT="1")))  # env first
        self.assertFalse(call(dict(env, DISABLE_COMPACT="1")))
        self.assertTrue(call(dict(env, DISABLE_AUTO_COMPACT="0")))

    def test_explicit_config_dir_never_reads_the_home_file(self):
        self.write_json(os.path.join(self.tmp, ".claude.json"), {"autoCompactEnabled": False})
        env = {"CLAUDE_CONFIG_DIR": self.cfg_dir, "HOME": self.tmp}
        self.assertIsNone(config.autocompact_enabled(env, cwd=self.proj, managed_path=os.devnull))
        # control: with no CLAUDE_CONFIG_DIR the home file is the legacy source
        saved = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp
        try:
            self.assertFalse(config.autocompact_enabled({}, cwd=self.proj, managed_path=os.devnull))
        finally:
            if saved is None:
                del os.environ["HOME"]
            else:
                os.environ["HOME"] = saved

    def test_global_config_path_is_the_config_dir_file_when_set_else_the_home_file(self):
        home = os.path.join(self.tmp, "home")
        self.assertEqual(config.global_config_path({"CLAUDE_CONFIG_DIR": self.cfg_dir}),
                         os.path.join(self.cfg_dir, ".claude.json"))
        with mock.patch.dict(os.environ, {"HOME": home}):
            self.assertEqual(config.global_config_path({}), os.path.join(home, ".claude.json"))
            # a stray ~/.claude/.claude.json beside the settings never takes the home file's place
            self.write_json(os.path.join(home, ".claude", ".claude.json"), {"autoCompactEnabled": True})
            self.write_json(os.path.join(home, ".claude.json"), {"autoCompactEnabled": False})
            self.assertFalse(config.autocompact_enabled({}, cwd=self.proj, managed_path=os.devnull))
            # control: the same stray file is the one read when the config dir is set to that folder
            self.assertTrue(config.autocompact_enabled({"CLAUDE_CONFIG_DIR": os.path.join(home, ".claude")},
                                                       cwd=self.proj, managed_path=os.devnull))

    def test_text_claims_off_only_when_resolved_off(self):
        self.write_json(os.path.join(self.cfg_dir, ".claude.json"), {"autoCompactEnabled": False})
        self.assertIn("Auto-compact is off", self.soft_text())

    def test_text_when_on(self):
        self.setUp()
        self.write_user(True)
        text = self.soft_text()
        self.assertNotIn("Auto-compact is off", text)
        self.assertIn("Auto-compact is on", text)

    def test_text_when_unknown_makes_no_claim(self):
        text = self.soft_text()
        self.assertNotIn("Auto-compact is off", text)
        self.assertNotIn("Auto-compact is on", text)

    def test_env_disable_wins_in_the_hook(self):
        self.write_user(True)
        self.env_extra["DISABLE_AUTO_COMPACT"] = "1"
        self.assertIn("Auto-compact is off", self.soft_text())


class MalformedInputTests(HookCase):
    def test_hook_malformed_inputs(self):
        self.configure(soft=10, hard=20)  # tiny thresholds: any real usage would warn
        fx = lambda n: os.path.join(FIXTURES, n)
        cases = {
            "empty stdin": dict(raw=""),
            "not json": dict(raw="{nope"),
            "json list": dict(raw="[1,2]"),
            "no transcript_path": dict(payload={"session_id": "s"}),
            "missing file": dict(payload=self.payload(os.path.join(self.tmp, "absent.jsonl"))),
            "directory as transcript": dict(payload=self.payload(self.tmp)),
            "truncated last line only": dict(payload=self.payload(fx("truncated_only.jsonl"))),
            "no assistant entry": dict(payload=self.payload(fx("no_assistant.jsonl"))),
            "missing usage keys": dict(payload=self.payload(fx("missing_usage.jsonl"))),
            "empty file": dict(payload=self.payload(self._empty())),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                self.assertEqual(self.run_hook(**kwargs), "")

    def _empty(self):
        path = os.path.join(self.tmp, "empty.jsonl")
        open(path, "w").close()
        return path

    def test_control_valid_fixture_does_warn(self):
        self.configure(soft=10, hard=20000)
        out = self.run_hook(self.payload(os.path.join(FIXTURES, "small.jsonl")))
        self.assertTrue(self.context(out).startswith(SOFT_PREFIX))  # 35 tokens >= 10: the quiet cases above are real

    def test_truncated_tail_falls_back_to_last_complete_entry(self):
        self.configure(soft=10, hard=20000)
        out = self.run_hook(self.payload(os.path.join(FIXTURES, "small_then_truncated.jsonl")))
        self.assertIn("~35 input tokens", self.context(out))


class FallbackFolderTests(HookCase):
    """With no plugin data dir the marker goes to `$TMPDIR/orchestrator-seam`, a fixed path in a shared folder: a link
    or another user's folder there is never written through, and the hook still exits 0 without a word on stderr."""

    def fire_at_fallback(self):
        self.configure(soft=100000, hard=300000)
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps(self.payload(self.transcript(100000))),
                              capture_output=True, text=True, env=self.env(CLAUDE_PLUGIN_DATA=None), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        return proc.stdout

    def fallback(self):
        return os.path.join(self.tmpdir, "orchestrator-seam")

    def test_a_symlinked_fallback_gets_no_marker_and_no_warning(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, self.fallback())
        self.assertEqual(self.fire_at_fallback(), "")
        self.assertEqual(os.listdir(elsewhere), [])

    def test_a_folder_another_user_owns_gets_no_marker(self):
        os.makedirs(self.fallback())
        real = os.getuid()
        # the hook is a child process: make the folder look foreign by running it as a different uid is not possible
        # here, so the check runs in this process against the same helper the hook calls
        sys.path.insert(0, os.path.join(PLUGIN, "lib"))
        from orchlib import private
        with mock.patch("os.getuid", return_value=real + 1):
            self.assertFalse(private.safe_dir(self.fallback()))
        self.assertEqual(os.listdir(self.fallback()), [])

    def test_a_group_writable_folder_we_own_is_tightened_and_used(self):
        os.makedirs(self.fallback())
        os.chmod(self.fallback(), 0o775)
        out = self.fire_at_fallback()
        self.assertIn(SOFT_PREFIX, out)
        self.assertEqual(stat.S_IMODE(os.stat(self.fallback()).st_mode), 0o700)
        marker = os.path.join(self.fallback(), os.listdir(self.fallback())[0])
        self.assertEqual(stat.S_IMODE(os.stat(marker).st_mode), 0o600)

    def test_a_missing_fallback_is_made_0700(self):
        self.assertIn(SOFT_PREFIX, self.fire_at_fallback())
        self.assertEqual(stat.S_IMODE(os.stat(self.fallback()).st_mode), 0o700)


class HandHookFindTests(unittest.TestCase):
    def test_find_variants(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script = os.path.join(tmp, "renamed.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("# SEAM_HARD_THRESHOLD\n")
        plain = os.path.join(tmp, "plain.py")
        with open(plain, "w", encoding="utf-8") as fh:
            fh.write("print('hi')\n")
        shapes = {
            "tilde": "python3 ~/.claude/hooks/context-seam-warn.py",
            "absolute": "/usr/bin/python3 /opt/hooks/context_seam.py",
            "env prefix": "SEAM_THRESHOLD=1 python3 /opt/hooks/x-seam-warn.py",
            "renamed by content": "python3 " + script,
        }
        for name, command in shapes.items():
            path = os.path.join(tmp, name.replace(" ", "_") + ".json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": command}]}]}}, fh)
            with self.subTest(name):
                self.assertEqual(len(handhook.find([path])), 1)
        other = os.path.join(tmp, "other.json")
        with open(other, "w", encoding="utf-8") as fh:
            json.dump({"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "python3 " + plain}]}]}}, fh)
        self.assertEqual(handhook.find([other]), [])
        broken = os.path.join(tmp, "broken.json")
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(handhook.find([broken, os.path.join(tmp, "missing.json")]), [])


class ContextSeamLibTests(unittest.TestCase):
    """`orchlib.contextseam` called in process: the cheapest layer for the token count, the marker claim, the hold's
    early exits and `run`'s gates before any marker is written."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifest = os.path.join(PLUGIN, ".claude-plugin", "plugin.json")
        self.emitted = []

    def emit(self, *args):
        self.emitted.append(args)

    def transcript(self, entries, pad=0):
        path = os.path.join(self.tmp, "t.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for entry in entries:
                fh.write(json.dumps(entry) + "\n")
            fh.write(("x" * 80 + "\n") * pad)
        return path

    def test_context_tokens_reads_the_newest_main_assistant_entry(self):
        side = dict(assistant(900000), isSidechain=True)
        synthetic = assistant(800000)
        synthetic["message"]["model"] = "<synthetic>"
        empty = assistant(0)
        path = self.transcript([assistant(1000), assistant(123456), side, synthetic, empty])
        self.assertEqual(contextseam.context_tokens(path), 123456)
        self.assertIsNone(contextseam.context_tokens(os.path.join(self.tmp, "missing.jsonl")))
        self.assertIsNone(contextseam.context_tokens(self.transcript([{"type": "user"}])))

    def test_context_tokens_falls_back_to_the_whole_file_past_the_tail(self):
        path = self.transcript([assistant(150000)], pad=contextseam.TAIL_BYTES // 81 + 10)
        self.assertGreater(os.path.getsize(path), contextseam.TAIL_BYTES)
        self.assertEqual(contextseam.context_tokens(path), 150000)

    def test_claim_marker_claims_once_and_never_without_a_folder(self):
        state = os.path.join(self.tmp, "seam")
        self.assertTrue(contextseam.claim_marker(state, "s.5"))
        self.assertFalse(contextseam.claim_marker(state, "s.5"))
        self.assertFalse(contextseam.claim_marker(None, "s.6"))

    def test_hold_applies_needs_a_data_dir_the_option_and_a_setting_not_off(self):
        env = {"CLAUDE_PLUGIN_OPTION_AUTOCOMPACT_HOLD": "false"}
        self.assertFalse(contextseam.hold_applies(env, self.tmp, "s", self.manifest, True))
        self.assertFalse(contextseam.hold_applies({}, None, "s", self.manifest, True))
        self.assertFalse(contextseam.hold_applies({}, self.tmp, "s", self.manifest, False))
        self.assertFalse(contextseam.hold_applies({}, self.tmp, "s", self.manifest, True))  # not marked, not held

    def test_compaction_sentence_names_each_state(self):
        self.assertIn("held off", contextseam.compaction_sentence("held"))
        self.assertIn("Auto-compact is off", contextseam.compaction_sentence(False))
        self.assertIn("Auto-compact is on", contextseam.compaction_sentence(True))
        self.assertIn("could not be determined", contextseam.compaction_sentence(None))

    def test_hook_beside_a_broken_or_older_lib_exits_0_silently(self):
        for name, module in (("older", None), ("exiting", "raise SystemExit(3)\n")):
            root = os.path.join(self.tmp, name)
            os.makedirs(os.path.join(root, "hooks"))
            os.makedirs(os.path.join(root, "lib", "orchlib"))
            open(os.path.join(root, "lib", "orchlib", "__init__.py"), "w").close()  # older: no contextseam at all
            if module is not None:
                with open(os.path.join(root, "lib", "orchlib", "contextseam.py"), "w") as fh:
                    fh.write(module)
            shutil.copy(HOOK, os.path.join(root, "hooks", "context_seam.py"))
            env = dict(os.environ, CLAUDE_PLUGIN_ROOT=root, CLAUDE_PLUGIN_DATA=os.path.join(self.tmp, "data"))
            proc = subprocess.run([sys.executable, os.path.join(root, "hooks", "context_seam.py")],
                                  input='{"session_id": "s"}', stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  universal_newlines=True, env=env, timeout=30)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""), name)

    def test_run_writes_nothing_for_a_subagent_or_with_the_warning_off(self):
        data = os.path.join(self.tmp, "data")
        path = self.transcript([assistant(10 ** 6)])
        payload = {"session_id": "s", "transcript_path": path, "cwd": self.tmp, "agent_id": "a1"}
        env = {"CLAUDE_PLUGIN_DATA": data, "HOME": self.tmp}
        self.assertEqual(contextseam.run(payload, env, self.manifest, self.emit), 0)
        del payload["agent_id"]
        env["CLAUDE_PLUGIN_OPTION_SEAM_WARN_ENABLED"] = "false"
        self.assertEqual(contextseam.run(payload, env, self.manifest, self.emit), 0)
        self.assertEqual(self.emitted, [])
        self.assertFalse(os.path.exists(data))


if __name__ == "__main__":
    unittest.main()

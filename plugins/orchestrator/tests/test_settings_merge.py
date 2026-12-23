"""Tests for orch-settings-merge: plan changes nothing, apply is backed up, atomic and idempotent, bad input is refused."""
import contextlib
import glob
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-settings-merge")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import allowrules, handhook
import orchlib.settingsmerge

SEAM_SCRIPT = "#!/usr/bin/env python3\nSEAM_HARD_THRESHOLD = 1\nprint('[context-seam] write your continuation')\n"


def hook_entry(command, args=None):
    hook = {"type": "command", "command": command}
    if args is not None:
        hook["args"] = args
    return {"hooks": [hook]}


class MergeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(self.cfg)
        os.makedirs(os.path.join(self.proj, ".claude"))
        self.user = os.path.join(self.cfg, "settings.json")
        self.managed = os.path.join(self.tmp, "managed-settings.json")

    def env(self, **extra):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp, "CLAUDE_CONFIG_DIR": self.cfg,
               "ORCH_MANAGED_SETTINGS": self.managed}
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def run_cli(self, *args, expect=0, fp="auto", **env):
        """Run the CLI. An `apply` gets the fingerprint a fresh `plan` prints, unless `fp` says otherwise
        (None passes none; a string passes that one)."""
        args = list(args)
        if args[0] == "apply" and fp is not None:
            if fp == "auto":
                plan = self.raw_cli(["plan"] + args[1:], env)
                fp = self.fingerprint_of(plan) if plan.returncode == 0 else "0" * 64  # a refused plan prints none
            args += ["--fingerprint", fp]
        proc = self.raw_cli(args, env)
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def raw_cli(self, args, env):
        return subprocess.run([sys.executable, CLI] + list(args) + ["--cwd", self.proj], capture_output=True,
                              text=True, env=self.env(**env), timeout=30)

    def fingerprint_of(self, proc):
        lines = [l for l in proc.stdout.splitlines() if l.startswith("fingerprint: ")]
        self.assertEqual(len(lines), 1, proc.stdout)
        return lines[0].split(": ", 1)[1].strip()

    def write(self, path, data, raw=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data if raw else json.dumps(data, indent=2) + "\n")

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def script(self, name, body=SEAM_SCRIPT):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def backups(self, path):
        return orchlib.settingsmerge.backups_of(path, os.path.dirname(path))

    def seed_hand_hook(self, command="python3 ~/.claude/hooks/context-seam-warn.py"):
        self.write(self.user, {"theme": "dark", "futureKey": {"x": [1, 2]},
                               "hooks": {"PostToolUse": [hook_entry(command), hook_entry("echo keep-me")]}})


class MergeCase(MergeBase):
    # --- plan / apply mechanics -------------------------------------------------------------------------------

    def test_plan_changes_nothing(self):
        self.seed_hand_hook()
        before = self.read(self.user)
        proc = self.run_cli("plan", "retire-hook")
        self.assertEqual(self.read(self.user), before)
        self.assertEqual(self.backups(self.user), [])
        self.assertIn("settings: ", proc.stdout)
        self.assertIn("-", proc.stdout)
        self.assertIn("context-seam-warn.py", proc.stdout)
        self.assertEqual(sorted(os.listdir(self.cfg)), ["settings.json"])

    def test_apply_backs_up_first(self):
        self.seed_hand_hook()
        before = self.read(self.user)
        self.run_cli("apply", "retire-hook")
        backups = self.backups(self.user)
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.read(backups[0]), before)
        after = json.loads(self.read(self.user))
        commands = [h["command"] for g in after["hooks"]["PostToolUse"] for h in g["hooks"]]
        self.assertEqual(commands, ["echo keep-me"])

    def test_apply_idempotent(self):
        self.seed_hand_hook()
        self.run_cli("apply", "retire-hook")
        after_first = self.read(self.user)
        n = len(self.backups(self.user))
        proc = self.run_cli("apply", "retire-hook")
        self.assertIn("no change", proc.stdout)
        self.assertEqual(self.read(self.user), after_first)
        self.assertEqual(len(self.backups(self.user)), n)

    def test_apply_idempotent_autocompact_and_policy(self):
        self.write(self.user, {"theme": "dark"})
        self.run_cli("apply", "set-autocompact", "false")
        n = len(self.backups(self.user))
        proc = self.run_cli("apply", "set-autocompact", "false")
        self.assertIn("no change", proc.stdout)
        self.assertEqual(len(self.backups(self.user)), n)
        self.assertEqual(json.loads(self.read(self.user)), {"theme": "dark", "autoCompactEnabled": False})
        pol = os.path.join(self.tmp, "policy-in.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: partner merges every time\n")
        self.run_cli("apply", "write-policy", pol)
        target = os.path.join(self.cfg, "orchestrator-policy.md")
        first = self.read(target)
        proc = self.run_cli("apply", "write-policy", pol)
        self.assertIn("no change", proc.stdout)
        self.assertEqual(self.read(target), first)
        self.assertEqual(self.backups(target), [])  # nothing existed the first time, nothing changed the second

    def test_policy_merge_replaces_by_key_and_keeps_other_lines(self):
        target = os.path.join(self.cfg, "orchestrator-policy.md")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("# My policy\n\n- merge: old answer\n- hand-written: keep this\n")
        pol = os.path.join(self.tmp, "policy-in.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: partner merges every time\n- reseat: off\n")
        self.run_cli("apply", "write-policy", pol)
        text = self.read(target)
        self.assertIn("# My policy", text)
        self.assertIn("- hand-written: keep this", text)
        self.assertIn("- merge: partner merges every time", text)
        self.assertNotIn("old answer", text)
        self.assertIn("- reseat: off", text)
        self.assertEqual(len(self.backups(target)), 1)

    def test_policy_merge_replaces_a_wrapped_bullet_whole(self):
        from orchlib import settingsmerge
        existing = "# P\n\n- merge: old first line\n  old second line\n- keep: this\n  and this\n"
        merged = settingsmerge.merge_policy(existing, "- merge: new first\n  new second\n")
        self.assertEqual(merged, "# P\n\n- merge: new first\n  new second\n- keep: this\n  and this\n")
        self.assertEqual(settingsmerge.merge_policy(merged, "- merge: new first\n  new second\n"), merged)
        fresh = settingsmerge.merge_policy(None, "- merge: a\n  b\n")
        self.assertEqual(fresh, "# Orchestrator policy\n\n- merge: a\n  b\n")

    def test_policy_merge_keeps_an_indented_bullet_under_a_replaced_key(self):
        from orchlib import settingsmerge
        existing = "- merge: old\n  - sub note without a colon\n  wrapped text\n"
        merged = settingsmerge.merge_policy(existing, "- merge: new\n")
        self.assertEqual(merged, "- merge: new\n  - sub note without a colon\n  wrapped text\n")

    def test_merge_refuses_invalid_json(self):
        self.write(self.user, '{"theme": "dark",\n', raw=True)
        before = self.read(self.user)
        for mode in ("plan", "apply"):
            proc = self.run_cli(mode, "set-autocompact", "false", expect=3)
            self.assertIn("not valid JSON", proc.stderr)
        self.assertEqual(self.read(self.user), before)
        self.assertEqual(self.backups(self.user), [])

    def test_merge_refuses_non_object(self):
        self.write(self.user, "[1, 2]\n", raw=True)
        proc = self.run_cli("apply", "set-autocompact", "true", expect=3)
        self.assertIn("not a JSON object", proc.stderr)
        self.assertEqual(self.read(self.user), "[1, 2]\n")

    def test_merge_preserves_unknown_keys(self):
        self.seed_hand_hook()
        self.run_cli("apply", "retire-hook")
        data = json.loads(self.read(self.user))
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["futureKey"], {"x": [1, 2]})
        self.run_cli("apply", "set-autocompact", "false")
        data = json.loads(self.read(self.user))
        self.assertEqual(data["futureKey"], {"x": [1, 2]})
        self.assertIs(data["autoCompactEnabled"], False)

    def test_apply_failure_leaves_original(self):
        self.write(self.user, {"theme": "dark"})
        before = self.read(self.user)
        os.chmod(self.cfg, 0o500)  # no new files can be created here, so the atomic write must fail
        self.addCleanup(os.chmod, self.cfg, 0o700)
        if os.access(self.cfg, os.W_OK):
            self.skipTest("running as a user that ignores directory permissions")
        proc = self.run_cli("apply", "set-autocompact", "false", expect=4)
        self.assertTrue(proc.stderr.strip())
        self.assertEqual(self.read(self.user), before)

    # --- detection --------------------------------------------------------------------------------------------

    def test_detect_hand_installed_variants(self):
        renamed = self.script("tokens-watch.py")  # no "seam" in the name; found by its content
        variants = {
            "tilde": ("python3 ~/.claude/hooks/context-seam-warn.py", None),
            "absolute": ("/opt/claude-hooks/context_seam.py", None),
            "env prefix": ("SEAM_HARD_THRESHOLD=400 python3 /x/context-seam-warn.py", None),
            "renamed by content": (renamed, None),
            "exec form args": ("python3", [renamed]),
        }
        for label, (command, args) in variants.items():
            with self.subTest(label):
                self.write(self.user, {"hooks": {"PostToolUse": [hook_entry(command, args), hook_entry("echo keep")]}})
                proc = self.run_cli("plan", "retire-hook")
                self.assertIn(command if args is None else renamed, proc.stdout)
                self.run_cli("apply", "retire-hook")
                data = json.loads(self.read(self.user))
                left = [h["command"] for g in data["hooks"]["PostToolUse"] for h in g["hooks"]]
                self.assertEqual(left, ["echo keep"], label)

    def test_detect_scans_project_and_project_local(self):
        for name in ("settings.json", "settings.local.json"):
            path = os.path.join(self.proj, ".claude", name)
            self.write(path, {"hooks": {"PostToolUse": [hook_entry("python3 ./context-seam-warn.py")]}})
            self.run_cli("apply", "retire-hook")
            self.assertNotIn("hooks", json.loads(self.read(path)), name)

    def test_retire_leaves_unrelated_args_alone(self):
        keep = self.script("lint.py", "print('lint')\n")
        seam = self.script("tokens-watch.py")
        self.write(self.user, {"hooks": {"PostToolUse": [hook_entry("python3", [keep]), hook_entry("python3", [seam])]}})
        self.run_cli("apply", "retire-hook")
        data = json.loads(self.read(self.user))
        self.assertEqual(data["hooks"]["PostToolUse"], [hook_entry("python3", [keep])])

    def test_managed_source_reported_not_edited(self):
        self.write(self.managed, {"hooks": {"PostToolUse": [hook_entry("python3 /etc/context-seam-warn.py")]}})
        before = self.read(self.managed)
        proc = self.run_cli("apply", "retire-hook")
        self.assertEqual(self.read(self.managed), before)
        self.assertIn("managed", proc.stdout)
        self.assertIn(self.managed, proc.stdout)
        self.assertEqual(self.backups(self.managed), [])

    def test_retire_with_nothing_found_is_no_change(self):
        self.write(self.user, {"theme": "dark"})
        proc = self.run_cli("apply", "retire-hook")
        self.assertIn("no change", proc.stdout)
        self.assertEqual(self.backups(self.user), [])

    # --- paths ------------------------------------------------------------------------------------------------

    def test_honours_claude_config_dir(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".claude"))
        decoy = os.path.join(home, ".claude", "settings.json")
        self.write(decoy, {"theme": "light"})
        self.write(self.user, {"theme": "dark"})
        self.run_cli("apply", "set-autocompact", "false", HOME=home)
        self.assertEqual(json.loads(self.read(decoy)), {"theme": "light"})
        self.assertIs(json.loads(self.read(self.user))["autoCompactEnabled"], False)

    def test_defaults_to_home_dot_claude(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".claude"))
        path = os.path.join(home, ".claude", "settings.json")
        self.write(path, {})
        self.run_cli("apply", "set-autocompact", "true", HOME=home, CLAUDE_CONFIG_DIR=None)
        self.assertIs(json.loads(self.read(path))["autoCompactEnabled"], True)

    def test_never_writes_dot_claude_json(self):
        legacy = os.path.join(self.cfg, ".claude.json")
        self.write(legacy, {"autoCompactEnabled": True})
        before = self.read(legacy)
        self.write(self.user, {})
        self.run_cli("apply", "set-autocompact", "false")
        self.assertEqual(self.read(legacy), before)

    def test_add_directory_merges_into_the_list(self):
        self.write(self.user, {"theme": "dark", "permissions": {"allow": ["Bash(ls)"], "additionalDirectories": ["/a"]}})
        proc = self.run_cli("plan", "add-directory", "/r/records")
        self.assertIn('permissions.additionalDirectories: added "/r/records"', proc.stdout)
        self.assertEqual(len(self.backups(self.user)), 0)
        self.run_cli("apply", "add-directory", "/r/records")
        after = json.loads(self.read(self.user))
        self.assertEqual(after["permissions"]["additionalDirectories"], ["/a", "/r/records"])  # planted: never replaced
        self.assertEqual(after["permissions"]["allow"], ["Bash(ls)"])
        self.assertEqual(after["theme"], "dark")
        self.assertEqual(len(self.backups(self.user)), 1)

    def test_add_directory_creates_missing_keys_and_file(self):
        self.run_cli("apply", "add-directory", "/r/records")
        self.assertEqual(json.loads(self.read(self.user)), {"permissions": {"additionalDirectories": ["/r/records"]}})

    def test_add_directory_listed_is_no_change(self):
        self.write(self.user, {"permissions": {"additionalDirectories": ["/r/records/"]}})
        proc = self.run_cli("apply", "add-directory", "/r/records")
        self.assertIn("no change", proc.stdout)
        self.assertEqual(self.backups(self.user), [])

    def test_add_directory_refusals(self):
        self.run_cli("plan", "add-directory", "relative/dir", expect=2)
        self.run_cli("plan", "add-directory", expect=2)
        self.write(self.user, {"permissions": {"additionalDirectories": "/a"}})
        self.run_cli("plan", "add-directory", "/r", expect=3)
        self.write(self.user, {"permissions": []})
        self.run_cli("plan", "add-directory", "/r", expect=3)

    def test_add_directory_refuses_a_folder_covering_home_or_the_config_dir(self):
        # HOME is self.tmp, the config dir self.cfg (below it), so self.tmp's parent is above both.
        link = os.path.join(self.proj, "root-link")
        os.symlink(os.sep, link)
        self.write(self.user, {"permissions": {"additionalDirectories": [self.tmp]}})  # already listed: still refused
        before = self.read(self.user)
        for path in (os.sep, self.tmp, self.cfg, os.path.dirname(self.tmp), link, self.tmp + os.sep):
            with self.subTest(path=path):
                for mode in ("plan", "apply"):
                    proc = self.run_cli(mode, "add-directory", path, fp="0" * 64, expect=2)
                    self.assertEqual(proc.stdout, "")
                    self.assertIn("list the records folder itself", proc.stderr)
                    self.assertEqual(len([l for l in proc.stderr.splitlines() if l.strip()]), 1, proc.stderr)
        self.assertEqual(self.read(self.user), before)
        self.assertEqual(self.backups(self.user), [])
        self.assertIn("permissions.additionalDirectories: added \"%s\"" % os.path.join(self.tmp, "rec"),
                      self.run_cli("plan", "add-directory", os.path.join(self.tmp, "rec")).stdout)  # control

    def test_add_directory_refuses_a_folder_inside_the_config_dir(self):
        projects = os.path.join(self.cfg, "projects")
        os.makedirs(projects)
        for path in (projects, os.path.join(self.cfg, "not-yet"), os.path.join(projects, "..", "projects")):
            with self.subTest(path=path):
                proc = self.run_cli("plan", "add-directory", path, expect=2)
                self.assertIn("in the config dir", proc.stderr)
        self.assertIn("permissions.additionalDirectories: added \"%s\"" % os.path.join(self.tmp, "cfg-records"),
                      self.run_cli("plan", "add-directory", os.path.join(self.tmp, "cfg-records")).stdout)  # control

    def test_add_directory_refuses_the_default_config_dir_when_another_is_set(self):
        """`~/.claude` holds a person's credentials and transcripts whatever `$CLAUDE_CONFIG_DIR` points at, so it
        and folders in it are refused too. Control: a sibling sharing its prefix is listed."""
        default = os.path.join(self.tmp, ".claude")
        self.assertNotEqual(default, self.cfg)
        for path in (default, os.path.join(default, "projects"), os.path.join(default, "not-yet")):
            with self.subTest(path=path):
                proc = self.run_cli("plan", "add-directory", path, expect=2)
                self.assertIn("in the config dir", proc.stderr)
        self.assertIn("permissions.additionalDirectories: added \"%s\"" % os.path.join(self.tmp, ".claude-records"),
                      self.run_cli("plan", "add-directory", os.path.join(self.tmp, ".claude-records")).stdout)

    def test_add_directory_same_folder_other_spelling_is_no_change(self):
        self.write(self.user, {"permissions": {"additionalDirectories": ["~/rec", "/x//y/../z"]}})
        self.assertIn("no change", self.run_cli("plan", "add-directory", os.path.join(self.tmp, "rec")).stdout)
        self.assertIn("no change", self.run_cli("plan", "add-directory", "/x/z").stdout)
        self.run_cli("apply", "add-directory", "/r/../r2")
        self.assertIn("/r2", json.loads(self.read(self.user))["permissions"]["additionalDirectories"])

    def test_add_directory_never_edits_managed_settings(self):
        self.write(self.managed, {"permissions": {}})
        os.remove(self.user) if os.path.exists(self.user) else None
        os.symlink(self.managed, self.user)
        before = self.read(self.managed)
        proc = self.run_cli("plan", "add-directory", "/r", expect=3)
        self.assertIn("managed:", proc.stdout)
        self.assertEqual(self.read(self.managed), before)

    def test_add_directory_stale_plan_is_refused(self):
        self.write(self.user, {})
        fp = self.fingerprint_of(self.raw_cli(["plan", "add-directory", "/r"], {}))
        self.write(self.user, {"theme": "light"})
        self.run_cli("apply", "add-directory", "/r", "--fingerprint", fp, fp=None, expect=5)

    def test_add_directory_fingerprint_binds_the_path(self):
        self.write(self.user, {})
        fp = self.fingerprint_of(self.raw_cli(["plan", "add-directory", "/one"], {}))
        self.run_cli("apply", "add-directory", "/two", "--fingerprint", fp, fp=None, expect=5)

    # allow-rules: the groups `orc-settings` offers (orchlib.allowrules)
    def allow_list(self):
        return json.loads(self.read(self.user))["permissions"]["allow"]

    def test_allow_rules_plan_shows_the_rules_and_writes_nothing(self):
        self.write(self.user, {"theme": "dark"})
        before = self.read(self.user)
        out = self.run_cli("plan", "allow-rules", "plugin").stdout
        self.assertIn('permissions.allow: added "Bash(orch-mark *)"', out)
        self.assertIn('permissions.allow: added "Bash(orc-mark *)"', out)
        self.assertNotIn("orch-close", out)
        self.assertEqual(self.read(self.user), before)
        self.assertEqual(glob.glob(self.user + ".bak-*"), [])

    def test_allow_rules_apply_adds_the_group_keeps_the_rest_and_a_rerun_is_no_change(self):
        self.write(self.user, {"theme": "dark", "permissions": {"allow": ["Bash(ls)"], "deny": ["Bash(rm *)"]}})
        out = self.run_cli("apply", "allow-rules", "plugin").stdout
        self.assertIn("wrote %s (backup " % self.user, out)
        data = json.loads(self.read(self.user))
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["permissions"]["deny"], ["Bash(rm *)"])
        self.assertEqual(data["permissions"]["allow"], ["Bash(ls)"] + allowrules.rules("plugin"))
        self.assertIn("no change", self.run_cli("plan", "allow-rules", "plugin").stdout)
        self.assertIn("no change", self.run_cli("apply", "allow-rules", "plugin").stdout)
        self.assertEqual(len(glob.glob(self.user + ".bak-*")), 1)

    def test_allow_rules_a_missing_file_is_created(self):
        self.run_cli("apply", "allow-rules", "general")
        self.assertEqual(self.allow_list(), allowrules.rules("general"))

    def test_allow_rules_the_groups_are_written_separately(self):
        self.run_cli("apply", "allow-rules", "general")
        self.assertFalse([r for r in self.allow_list() if "orch-" in r])

    def test_allow_rules_a_plan_for_one_group_does_not_license_the_other(self):
        self.write(self.user, {})
        fp = self.fingerprint_of(self.raw_cli(["plan", "allow-rules", "plugin"], {}))
        self.run_cli("apply", "allow-rules", "general", "--fingerprint", fp, fp=None, expect=5)
        self.assertEqual(json.loads(self.read(self.user)), {})

    def test_allow_rules_an_unknown_group_or_none_is_bad_input(self):
        self.run_cli("plan", "allow-rules", "git", expect=2)
        self.run_cli("plan", "allow-rules", expect=2)

    def test_allow_rules_an_allow_that_is_not_a_list_is_refused_and_left_alone(self):
        for bad in ({"permissions": {"allow": "Bash(ls)"}}, {"permissions": []}):
            self.write(self.user, bad)
            before = self.read(self.user)
            self.run_cli("plan", "allow-rules", "plugin", expect=3)
            self.run_cli("apply", "allow-rules", "plugin", expect=3)
            self.assertEqual(self.read(self.user), before)

    def test_allow_rules_removes_the_ask_entries_and_gh_reads_earlier_versions_wrote_and_keeps_the_rest(self):
        old_ask = allowrules._of(allowrules.HISTORY["general"][1], "ask") + allowrules._of(allowrules.HISTORY["plugin"][3], "ask")
        old_allow = allowrules._of(allowrules.HISTORY["general"][1], "allow")
        self.assertEqual(len(old_ask), 40 + 22)
        self.write(self.user, {"permissions": {"allow": ["Bash(ls)"] + old_allow,
                                               "ask": ["Bash(npm publish *)"] + old_ask, "deny": ["Bash(rm *)"]}})
        plan = self.run_cli("plan", "allow-rules", "general").stdout
        self.assertIn('removed "Bash(gh pr view */*/*)"', plan)
        self.assertIn('removed "Bash(gh pr view *)"', plan)
        self.run_cli("apply", "allow-rules", "general")
        perms = json.loads(self.read(self.user))["permissions"]
        self.assertEqual(perms["allow"], ["Bash(ls)"] + allowrules.rules("general"))
        self.assertFalse([r for r in perms["allow"] if r.startswith("Bash(gh ")])
        self.assertEqual(perms["deny"], ["Bash(rm *)"])
        self.assertIn("no change", self.run_cli("apply", "allow-rules", "general").stdout)
        self.run_cli("apply", "allow-rules", "plugin")  # the roster's ask entries go too; another entry stays
        self.assertEqual(json.loads(self.read(self.user))["permissions"]["ask"], ["Bash(npm publish *)"])
        self.assertEqual(allowrules.rules("general", key="ask") + allowrules.rules("plugin", key="ask"), [])

    def test_allow_rules_a_run_that_removes_old_ask_entries_adds_nothing(self):
        # the session-start notice counts only removals while old ask entries remain, so the run it points to adds
        # none of the group's rules, whether the person removed them all, pruned the group, or declined it
        ask = ["Bash(orch-roster me *)", "Bash(npm publish *)"]
        for perms in ({"allow": ["Bash(ls)"], "ask": ask}, {"ask": ask},
                      {"allow": ["Bash(orch-inbox list *)"], "ask": ask},
                      {"allow": ["Bash(orch-inbox list *)", "Bash(orch-roster *)"], "ask": ask}):
            self.write(self.user, {"permissions": perms})
            self.run_cli("apply", "allow-rules", "plugin")
            # the dropped whole-command roster rule goes in the same run: a removal too
            want = dict(perms, ask=["Bash(npm publish *)"])
            if "allow" in perms:
                want["allow"] = [r for r in perms["allow"] if r != "Bash(orch-roster *)"]
            self.assertEqual(json.loads(self.read(self.user))["permissions"], want)
            # a second run, with no old ask entry left, offers the group's rules
            self.run_cli("apply", "allow-rules", "plugin")
            self.assertEqual(self.allow_list(), want.get("allow", []) + [
                r for r in allowrules.rules("plugin") if r not in want.get("allow", [])])

    def test_allow_rules_a_kept_broader_rule_that_an_ask_entry_held_back_is_noted(self):
        self.write(self.user, {"permissions": {"allow": ["Bash(gh:*)", "Bash(orch-*)", "Bash(ls)"]}})
        general = self.run_cli("plan", "allow-rules", "general").stdout
        self.assertIn("note: Bash(gh:*) in permissions.allow of %s allows a gh read that names another host" % self.user,
                      general)
        self.assertNotIn("note: Bash(ls)", general)  # control: an entry that matches none stays quiet
        plugin = self.run_cli("plan", "allow-rules", "plugin").stdout
        self.assertIn("note: Bash(orch-*) in permissions.allow of %s allows a roster write" % self.user, plugin)
        # the note claims nothing it did not read: an ask entry of the person's own may still stop the command
        self.assertIn("(this note did not read the file's ask or deny entries, nor a project's or local settings)",
                      plugin)

    def test_allow_rules_an_ask_that_is_not_a_list_is_refused_and_left_alone(self):
        self.write(self.user, {"permissions": {"ask": "Bash(ls)"}})
        before = self.read(self.user)
        self.run_cli("plan", "allow-rules", "general", expect=3)
        self.run_cli("apply", "allow-rules", "general", expect=3)
        self.assertEqual(self.read(self.user), before)

    def test_allow_rules_a_re_run_drops_the_rules_an_earlier_version_allowed(self):
        old = ["Bash(orch-resume-pointer *)", "Bash(orc-resume-pointer *)", "Bash(orch-migrate *)", "Bash(orc-migrate:*)"]
        self.write(self.user, {"permissions": {"allow": ["Bash(ls)"] + old}})
        plan = self.run_cli("plan", "allow-rules", "plugin").stdout
        self.assertIn('removed "Bash(orch-resume-pointer *)"', plan)
        self.run_cli("apply", "allow-rules", "plugin")
        allow = self.allow_list()
        self.assertEqual(allow, ["Bash(ls)"] + allowrules.rules("plugin"))
        self.assertFalse(set(old) & set(allow))

    def test_allow_rules_a_rule_also_under_ask_or_deny_is_noted(self):
        self.write(self.user, {"permissions": {"ask": ["Bash(orch-mark:*)"], "deny": ["Bash(paradev snapshot *)"]}})
        plan = self.run_cli("plan", "allow-rules", "plugin").stdout
        self.assertIn("note: Bash(orch-mark *) is also in permissions.ask of %s" % self.user, plan)
        self.run_cli("apply", "allow-rules", "plugin")
        again = self.run_cli("plan", "allow-rules", "plugin").stdout  # a no-change plan still says it
        self.assertIn("no change", again)
        self.assertIn("note: Bash(orch-mark *) is also in permissions.ask", again)
        general = self.run_cli("plan", "allow-rules", "general").stdout
        self.assertIn("note: Bash(paradev snapshot *) is also in permissions.deny", general)

    def test_bad_usage(self):
        self.run_cli("plan", "set-autocompact", "maybe", expect=2)
        self.run_cli("plan", "frobnicate", expect=2)

    # --- robustness ---------------------------------------------------------------------------------------------

    def test_symlinked_settings_edited_in_place(self):
        real = os.path.join(self.tmp, "dotfiles", "settings.json")
        self.write(real, {"theme": "dark"})
        os.symlink(real, self.user)
        self.run_cli("apply", "set-autocompact", "false")
        self.assertTrue(os.path.islink(self.user))
        self.assertIs(json.loads(self.read(real))["autoCompactEnabled"], False)
        self.assertEqual(len(self.backups(real)), 1)

    def test_failed_verify_removes_a_file_that_did_not_exist(self):
        from orchlib import settingsmerge as sm

        target = os.path.join(self.tmp, "fresh", "settings.json")

        def bad(_text):
            raise ValueError("boom")

        with self.assertRaises(sm.WriteFailed):
            sm.apply_edit(target, None, "{}\n", bad, managed=[self.managed])
        self.assertFalse(os.path.exists(target))

    def test_unwritable_target_changes_nothing_at_all(self):
        self.seed_hand_hook()
        proj_file = os.path.join(self.proj, ".claude", "settings.json")
        self.write(proj_file, {"hooks": {"PostToolUse": [hook_entry("python3 ./context-seam-warn.py")]}})
        before_user, before_proj = self.read(self.user), self.read(proj_file)
        os.chmod(os.path.dirname(proj_file), 0o500)
        self.addCleanup(os.chmod, os.path.dirname(proj_file), 0o700)
        if os.access(os.path.dirname(proj_file), os.W_OK):
            self.skipTest("running as a user that ignores directory permissions")
        self.run_cli("apply", "retire-hook", expect=4)
        self.assertEqual(self.read(self.user), before_user)  # the writable user file was not touched first
        self.assertEqual(self.read(proj_file), before_proj)

    def test_backup_is_owner_only_and_restore_keeps_the_mode(self):
        from orchlib import settingsmerge as sm

        self.write(self.user, {"theme": "dark"})
        os.chmod(self.user, 0o600)
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)
        self.run_cli("apply", "set-autocompact", "false")
        backup = self.backups(self.user)[0]
        self.assertEqual(stat.S_IMODE(os.stat(backup).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.user).st_mode), 0o600)

        def bad(_text):
            raise ValueError("boom")

        before = self.read(self.user)
        with self.assertRaises(sm.WriteFailed):
            sm.apply_edit(self.user, before, before.replace("false", "true"), bad, managed=[self.managed])
        self.assertEqual(self.read(self.user), before)
        self.assertEqual(stat.S_IMODE(os.stat(self.user).st_mode), 0o600)

    def test_concurrent_change_is_never_overwritten(self):
        from orchlib import settingsmerge as sm

        self.write(self.user, {"theme": "dark"})
        old = self.read(self.user)
        new = old.replace("dark", "light")
        theirs = json.dumps({"theme": "dark", "other": "kept"}) + "\n"
        with open(self.user, "w", encoding="utf-8") as fh:  # another session writes after our read
            fh.write(theirs)
        with self.assertRaises(sm.WriteFailed) as ctx:
            sm.apply_edit(self.user, old, new, lambda text: None, managed=[self.managed])
        self.assertIn("changed by another process", str(ctx.exception))
        self.assertEqual(self.read(self.user), theirs)
        self.assertEqual(self.backups(self.user), [])
        self.assertEqual([n for n in os.listdir(self.cfg) if n.startswith(".orch-merge-")], [])

    def test_retire_hook_refuses_an_invalid_editable_file_anywhere(self):
        self.seed_hand_hook()
        bad = os.path.join(self.proj, ".claude", "settings.local.json")
        self.write(bad, '{"hooks": ', raw=True)
        before_user = self.read(self.user)
        proc = self.run_cli("apply", "retire-hook", expect=3)
        self.assertIn("not valid JSON", proc.stderr)
        self.assertEqual(self.read(self.user), before_user)
        self.assertEqual(self.read(bad), '{"hooks": ')
        self.write(bad, "[]\n", raw=True)
        self.run_cli("plan", "retire-hook", expect=3)

    def test_retire_hook_ignores_an_invalid_managed_file(self):
        self.seed_hand_hook()
        self.write(self.managed, "not json", raw=True)
        self.run_cli("apply", "retire-hook")
        self.assertNotIn("context-seam", self.read(self.user))

    def test_autocompact_override_is_reported(self):
        self.write(self.user, {})
        self.write(os.path.join(self.proj, ".claude", "settings.json"), {"autoCompactEnabled": True})
        for mode in ("plan", "apply"):
            proc = self.run_cli(mode, "set-autocompact", "false")
            self.assertIn("takes precedence", proc.stdout)
            self.assertIn("settings.json", proc.stdout)
        proc = self.run_cli("plan", "set-autocompact", "true")
        self.assertNotIn("takes precedence", proc.stdout)

    # --- a global config (~/.claude.json) that already holds the value is "no change" -------------------------
    # Claude Code writes /config's value to the user settings.json; the global config is a legacy fallback it reads
    # only while no settings file sets the key. Settings win, so the legacy value never overrides a settings value.

    def legacy(self, value, raw=False, path=None):
        self.write(path or os.path.join(self.cfg, ".claude.json"), value, raw=raw)

    def plan_set(self, value, **env):
        return self.run_cli("plan", "set-autocompact", value, **env)

    def assert_writes(self, proc):
        self.assertIn("settings: ", proc.stdout)
        self.assertNotIn("no change", proc.stdout)
        self.assertNotIn("where:", proc.stdout)

    def assert_legacy_no_change(self, proc, where=None):
        self.assertIn("no change", proc.stdout)
        self.assertNotIn("settings: ", proc.stdout)
        lines = [l for l in proc.stdout.splitlines() if l.startswith("where: ")]
        self.assertEqual(len(lines), 1, proc.stdout)
        self.assertIn(where or os.path.join(self.cfg, ".claude.json"), lines[0])
        self.assertIn("legacy", lines[0])

    def test_a_global_config_holding_the_value_is_no_change_and_names_where(self):
        self.write(self.user, {"theme": "dark"})
        self.legacy({"autoCompactEnabled": False, "numStartups": 3})
        user_before, legacy_before = self.read(self.user), self.read(os.path.join(self.cfg, ".claude.json"))
        self.assert_legacy_no_change(self.plan_set("false"))
        applied = self.run_cli("apply", "set-autocompact", "false")
        self.assertIn("no change", applied.stdout)
        self.assertNotIn("wrote ", applied.stdout)
        self.assertEqual(self.read(self.user), user_before)  # nothing written to settings.json ...
        self.assertEqual(self.backups(self.user), [])
        self.assertEqual(self.read(os.path.join(self.cfg, ".claude.json")), legacy_before)  # ... nor to the global file
        # controls: the same call writes when the global config holds the other value, or does not exist
        self.legacy({"autoCompactEnabled": True})
        self.assert_writes(self.plan_set("false"))
        os.remove(os.path.join(self.cfg, ".claude.json"))
        self.assert_writes(self.plan_set("false"))

    def test_a_global_config_never_overrides_a_user_settings_value(self):
        self.legacy({"autoCompactEnabled": False})
        self.write(self.user, {"autoCompactEnabled": True})  # settings win: the effective value is true
        self.assert_writes(self.plan_set("false"))
        self.run_cli("apply", "set-autocompact", "false")
        self.assertIs(json.loads(self.read(self.user))["autoCompactEnabled"], False)
        # control: with the user file holding the wanted value there is nothing to write, and no `where:` either
        proc = self.plan_set("false")
        self.assertIn("no change", proc.stdout)
        self.assertNotIn("where:", proc.stdout)

    def test_an_unusable_global_config_is_ignored_as_before(self):
        self.write(self.user, {})
        legacy = os.path.join(self.cfg, ".claude.json")
        for bad in ("not json", "[1, 2]", '{"autoCompactEnabled": "false"}', '{"numStartups": 1}', '{"autoCompactEnabled": 0}'):
            self.legacy(bad, raw=True)
            self.assert_writes(self.plan_set("false"))
        os.remove(legacy)
        os.mkdir(legacy)  # unreadable as a file
        self.assert_writes(self.plan_set("false"))
        os.rmdir(legacy)
        self.legacy({"autoCompactEnabled": False})  # control: a usable one is honoured by the same call
        self.assert_legacy_no_change(self.plan_set("false"))

    def test_the_global_config_is_read_from_the_config_dir_when_it_is_set_else_from_home(self):
        home = os.path.join(self.tmp, "home")
        home_file = os.path.join(home, ".claude.json")
        self.write(self.user, {})
        self.legacy({"autoCompactEnabled": False}, path=home_file)  # HOME's file holds the wanted value ...
        self.assert_writes(self.plan_set("false", HOME=home))  # ... but CLAUDE_CONFIG_DIR is set: its file (absent) rules
        self.legacy({"autoCompactEnabled": True}, path=home_file)  # reverse: HOME's holds the opposite
        self.legacy({"autoCompactEnabled": False})
        self.assert_legacy_no_change(self.plan_set("false", HOME=home))
        # no CLAUDE_CONFIG_DIR: ~/.claude.json, never the stray ~/.claude/.claude.json beside the settings
        home_user = os.path.join(home, ".claude", "settings.json")
        self.write(home_user, {})
        self.legacy({"autoCompactEnabled": True}, path=os.path.join(home, ".claude", ".claude.json"))
        self.legacy({"autoCompactEnabled": False}, path=home_file)
        self.assert_legacy_no_change(self.plan_set("false", HOME=home, CLAUDE_CONFIG_DIR=None), where=home_file)
        self.legacy({"autoCompactEnabled": True}, path=home_file)  # control: the stray file alone decides nothing
        self.legacy({"autoCompactEnabled": False}, path=os.path.join(home, ".claude", ".claude.json"))
        self.assert_writes(self.plan_set("false", HOME=home, CLAUDE_CONFIG_DIR=None))

    def test_apply_is_refused_when_the_global_config_changed_after_the_plan(self):
        self.write(self.user, {})
        self.legacy({"autoCompactEnabled": False})
        fp = self.fingerprint_of(self.plan_set("false"))
        self.run_cli("apply", "set-autocompact", "false", "--fingerprint", fp, fp=None)  # control: unchanged, accepted
        self.legacy({"autoCompactEnabled": True})
        proc = self.run_cli("apply", "set-autocompact", "false", "--fingerprint", fp, fp=None, expect=5)
        self.assertIn("run plan again", proc.stderr)
        self.assertEqual(self.read(self.user), "{}\n")
        self.assertEqual(self.backups(self.user), [])

    def test_a_higher_source_still_adds_the_override_note_to_a_global_config_no_change(self):
        self.write(self.user, {})
        self.legacy({"autoCompactEnabled": False})
        proc = self.plan_set("false")
        self.assertNotIn("note:", proc.stdout)  # control: nothing overrides yet
        self.write(os.path.join(self.proj, ".claude", "settings.json"), {"autoCompactEnabled": True})
        proc = self.plan_set("false")
        self.assert_legacy_no_change(proc)
        self.assertIn("note:", proc.stdout)
        self.assertIn("takes precedence", proc.stdout)

    def test_the_home_folder_as_working_folder_is_no_override_of_the_user_file_by_itself(self):
        from orchlib import settingsmerge as sm
        home = os.path.join(self.tmp, "home")
        user = os.path.join(home, ".claude", "settings.json")
        self.write(user, {"autoCompactEnabled": False})
        env = {"HOME": home}
        call = lambda cwd: sm.autocompact_override(env, cwd, os.path.join(self.tmp, "none.json"), True)
        with mock.patch.dict(os.environ, {"HOME": home}):
            self.assertIsNone(call(home))  # the project file IS the user file: not a higher source
            self.write(os.path.join(self.proj, ".claude", "settings.json"), {"autoCompactEnabled": False})
            self.assertEqual(call(self.proj)[1], False)  # control: a real project file still overrides
            self.assertEqual(call(self.proj)[0], os.path.join(self.proj, ".claude", "settings.json"))

    def test_the_managed_file_still_overrides_when_the_user_file_is_a_link_to_it(self):
        from orchlib import settingsmerge as sm
        self.write(self.managed, {"autoCompactEnabled": False})
        os.symlink(self.managed, self.user)
        env = self.env()
        self.assertEqual(sm.autocompact_override(env, self.proj, self.managed, True), (self.managed, False))
        os.remove(self.user)  # control: a user file that is not the managed one leaves the managed override as it was
        self.write(self.user, {})
        self.assertEqual(sm.autocompact_override(env, self.proj, self.managed, True), (self.managed, False))

    # --- after retire-hook, name the seam scripts that are left on disk (list only: nothing is moved) ----------

    def leftovers(self, proc):
        return [l for l in proc.stdout.splitlines() if l.startswith("leftover: ")]

    def seam_hook_for(self, script, command=None):
        self.write(self.user, {"hooks": {"PostToolUse": [hook_entry(command or "python3 %s" % script),
                                                         hook_entry("echo keep-me")]}})

    def test_a_retired_hooks_script_is_listed_and_nothing_is_moved(self):
        script = self.script("seam-warn.sh")
        self.seam_hook_for(script)
        plan = self.run_cli("plan", "retire-hook")
        before = sorted(os.listdir(self.tmp)), sorted(os.listdir(os.path.dirname(script)))  # after one run: HOME is tmp
        self.assertEqual(self.leftovers(plan), ["leftover: %s" % script], plan.stdout)
        note = [l for l in plan.stdout.splitlines() if l.startswith("leftover-note: ")]
        self.assertEqual(len(note), 1, plan.stdout)
        self.assertIn("settings files", note[0])
        self.assertLess(plan.stdout.index("leftover: "), plan.stdout.index("fingerprint: "))
        applied = self.run_cli("apply", "retire-hook")
        self.assertEqual(self.leftovers(applied), self.leftovers(plan))  # plan and apply say the same
        self.assertTrue(os.path.isfile(script))  # still there, byte for byte
        self.assertEqual(self.read(script), SEAM_SCRIPT)
        self.assertEqual((sorted(os.listdir(self.tmp)), sorted(os.listdir(os.path.dirname(script)))), before)
        self.assertNotIn("context-seam", self.read(self.user))

    def test_nothing_retired_lists_nothing(self):
        self.script("seam-warn.sh")
        self.write(self.user, {"hooks": {"PostToolUse": [hook_entry("echo keep-me")]}})
        proc = self.run_cli("plan", "retire-hook")
        self.assertEqual(self.leftovers(proc), [])
        self.assertNotIn("leftover-note", proc.stdout)
        self.seam_hook_for(self.script("seam-warn.sh"))  # control: the same tree with a seam hook lists it
        self.assertEqual(len(self.leftovers(self.run_cli("plan", "retire-hook"))), 1)

    def test_a_renamed_script_found_by_its_content_is_listed(self):
        script = self.script("renamed-hook.sh")
        self.seam_hook_for(script, "bash %s" % script)
        self.assertEqual(self.leftovers(self.run_cli("plan", "retire-hook")), ["leftover: %s" % script])

    def test_an_interpreter_and_a_data_file_are_never_listed(self):
        script = self.script("seam-warn.py")
        data = os.path.join(self.tmp, "thresholds.json")
        self.write(data, {"soft": 1})
        for command in ("%s %s --config %s" % (sys.executable, script, data),
                        "/usr/bin/env %s %s --config %s" % (sys.executable, script, data)):
            self.seam_hook_for(script, command)
            proc = self.run_cli("plan", "retire-hook")
            self.assertEqual(self.leftovers(proc), ["leftover: %s" % script], proc.stdout)  # the script, only
            self.assertNotIn(data, proc.stdout.split("fingerprint:")[0].split("leftover:", 1)[1])
            self.assertNotIn("leftover: %s" % sys.executable, proc.stdout)

    def test_a_file_named_only_by_an_argument_is_not_a_seam_script(self):
        tool = self.script("tool.py", body="print('hello')\n")
        self.write(self.user, {"hooks": {"PostToolUse": [hook_entry("python3 %s --label context-seam" % tool)]}})
        proc = self.run_cli("plan", "retire-hook")
        self.assertIn("settings: ", proc.stdout)  # retired: its text names a seam script ...
        self.assertEqual(self.leftovers(proc), [])  # ... but tool.py is not one, so it is not reported as one
        self.seam_hook_for(tool, "python3 %s --label context-seam" % self.script("seam-warn.py"))  # control
        self.assertEqual(len(self.leftovers(self.run_cli("plan", "retire-hook"))), 1)

    def test_the_plugins_own_hook_script_is_never_listed(self):
        cached = os.path.join(self.cfg, "plugins", "cache", "mp", "orchestrator", "abc123", "hooks", "context_seam.py")
        self.write(cached, SEAM_SCRIPT, raw=True)
        own = os.path.join(PLUGIN, "hooks", "context_seam.py")
        outside = self.script("context_seam.py")
        for script in (cached, own):
            self.seam_hook_for(script)
            proc = self.run_cli("plan", "retire-hook")
            self.assertIn("settings: ", proc.stdout)  # the double-firing entry is still retired ...
            self.assertEqual(self.leftovers(proc), [], proc.stdout)  # ... its file is the plugin's, not a leftover
        self.seam_hook_for(outside)  # control: the same file name anywhere else is listed
        self.assertEqual(self.leftovers(self.run_cli("plan", "retire-hook")), ["leftover: %s" % outside])

    def test_a_script_a_managed_hook_still_runs_is_not_listed(self):
        script = self.script("seam-warn.sh")
        self.seam_hook_for(script)
        proc = self.run_cli("plan", "retire-hook")
        self.assertEqual(self.leftovers(proc), ["leftover: %s" % script])  # control: without the managed entry
        self.write(self.managed, {"hooks": {"PostToolUse": [hook_entry("bash %s" % script)]}})
        proc = self.run_cli("plan", "retire-hook")
        self.assertIn("managed: ", proc.stdout)  # the managed entry is reported, never edited
        self.assertEqual(self.leftovers(proc), [], proc.stdout)
        self.assertNotIn("leftover-note", proc.stdout)

    def test_a_script_in_a_git_work_tree_or_behind_a_symlink_is_annotated(self):
        env = {"GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}
        open(env["GIT_CONFIG_GLOBAL"], "w").close()
        repo = os.path.join(self.tmp, "dotfiles")
        os.makedirs(os.path.join(repo, "hooks"))
        subprocess.run(["git", "init", "-q", repo], check=True, capture_output=True, env=dict(os.environ, **env))
        in_repo = os.path.join(repo, "hooks", "seam-warn.sh")
        with open(in_repo, "w") as fh:
            fh.write(SEAM_SCRIPT)
        plain = self.script("seam-plain.sh")
        target = os.path.join(repo, "hooks", "seam-target.sh")
        with open(target, "w") as fh:
            fh.write(SEAM_SCRIPT)
        link = os.path.join(self.tmp, "linked", "seam-link.sh")
        os.makedirs(os.path.dirname(link))
        os.symlink(target, link)
        self.write(self.user, {"hooks": {"PostToolUse": [hook_entry("python3 %s" % p) for p in (in_repo, plain, link)]}})
        lines = self.leftovers(self.run_cli("plan", "retire-hook", **env))
        self.assertEqual(len(lines), 3, lines)
        by = {p: [l for l in lines if l.startswith("leftover: %s" % p)] for p in (in_repo, plain, link)}
        self.assertEqual(by[plain], ["leftover: %s" % plain])  # control: an ordinary file carries no annotation
        self.assertEqual(by[in_repo], ["leftover: %s (in a git work tree: %s)" % (in_repo, repo)])
        self.assertEqual(by[link], ["leftover: %s -> %s (in a git work tree: %s)" % (link, target, repo)])
        self.assertTrue(os.path.islink(link) and os.path.isfile(target))  # nothing moved

    # --- the plan's fingerprint: apply refuses unless the files still match what was approved ------------------

    def two_hook_files(self):
        self.seed_hand_hook()
        self.write(os.path.join(self.proj, ".claude", "settings.json"),
                   {"hooks": {"PostToolUse": [hook_entry("python3 ~/.claude/hooks/context-seam-warn.py")]}})
        return self.user, os.path.join(self.proj, ".claude", "settings.json")

    def test_plan_prints_a_sha256_fingerprint(self):
        self.seed_hand_hook()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.assertRegex(fp, r"^[0-9a-f]{64}$")
        self.assertEqual(fp, self.fingerprint_of(self.run_cli("plan", "retire-hook")))  # stable for unchanged input

    def test_apply_with_the_plans_fingerprint_proceeds(self):
        self.seed_hand_hook()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.run_cli("apply", "retire-hook", fp=fp)
        self.assertNotIn("context-seam-warn", self.read(self.user))

    def test_apply_refuses_a_file_modified_after_the_plan(self):
        for op, args in (("set-autocompact", ["false"]), ("retire-hook", [])):
            with self.subTest(op=op):
                self.seed_hand_hook()
                fp = self.fingerprint_of(self.run_cli("plan", op, *args))
                self.write(self.user, {"theme": "light", "hooks": {"PostToolUse": [hook_entry("echo other")]}})
                shutil.copyfile(self.user, self.user + ".ref")
                proc = self.run_cli("apply", op, *args, fp=fp, expect=5)
                self.assertIn("changed since", proc.stderr)
                self.assertEqual(subprocess.run(["cmp", self.user, self.user + ".ref"]).returncode, 0)
                self.assertEqual(self.backups(self.user), [])

    def test_apply_refuses_a_policy_file_modified_after_the_plan(self):
        pol = os.path.join(self.tmp, "pol.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: you\n")
        target = os.path.join(self.cfg, "orchestrator-policy.md")
        self.write(target, "# Orchestrator policy\n\n- model-tiers: mine\n", raw=True)
        fp = self.fingerprint_of(self.run_cli("plan", "write-policy", pol))
        self.write(target, "# Orchestrator policy\n\n- model-tiers: edited since\n", raw=True)
        shutil.copyfile(target, target + ".ref")
        self.run_cli("apply", "write-policy", pol, fp=fp, expect=5)
        self.assertEqual(subprocess.run(["cmp", target, target + ".ref"]).returncode, 0)
        # the incoming lines are part of what was approved too
        self.write(target, "# Orchestrator policy\n\n- model-tiers: mine\n", raw=True)
        fp = self.fingerprint_of(self.run_cli("plan", "write-policy", pol))
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: someone else\n")
        self.run_cli("apply", "write-policy", pol, fp=fp, expect=5)
        self.assertNotIn("merge", self.read(target))

    def test_apply_refuses_when_a_file_appears_after_the_plan(self):
        fp = self.fingerprint_of(self.run_cli("plan", "set-autocompact", "false"))  # no settings file yet
        self.write(self.user, {"theme": "dark"})
        self.run_cli("apply", "set-autocompact", "false", fp=fp, expect=5)
        self.assertEqual(json.loads(self.read(self.user)), {"theme": "dark"})

    def test_apply_without_a_fingerprint_is_refused_never_unchecked(self):
        self.seed_hand_hook()
        before = self.read(self.user)
        proc = self.run_cli("apply", "retire-hook", fp=None, expect=2)
        self.assertIn("fingerprint", proc.stderr)
        self.assertEqual(self.read(self.user), before)
        self.assertEqual(self.backups(self.user), [])
        proc = self.raw_cli(["apply", "retire-hook", "--fingerprint", ""], {})  # an empty one is no fingerprint
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.read(self.user), before)
        proc = self.raw_cli(["apply", "retire-hook", "--fingerprint", "0" * 64], {})  # well-formed but not this plan's
        self.assertEqual(proc.returncode, 5, proc.stdout + proc.stderr)
        self.assertEqual(self.read(self.user), before)

    def test_retire_hook_refuses_when_only_one_of_its_files_changed(self):
        user, project = self.two_hook_files()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.write(project, {"hooks": {"PostToolUse": [hook_entry("python3 ~/.claude/hooks/context-seam-warn.py"),
                                                       hook_entry("echo added later")]}})
        shutil.copyfile(user, user + ".ref")
        shutil.copyfile(project, project + ".ref")
        self.run_cli("apply", "retire-hook", fp=fp, expect=5)
        for path in (user, project):
            self.assertEqual(subprocess.run(["cmp", path, path + ".ref"]).returncode, 0, path)
            self.assertEqual(self.backups(path), [])

    def test_retire_hook_fingerprint_covers_every_file_it_scans(self):
        self.seed_hand_hook()  # only the user file carries the hook
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.write(os.path.join(self.proj, ".claude", "settings.local.json"),
                   {"hooks": {"PostToolUse": [hook_entry("python3 ~/.claude/hooks/context-seam-warn.py")]}})
        self.run_cli("apply", "retire-hook", fp=fp, expect=5)
        self.assertIn("context-seam-warn", self.read(self.user))

    def test_no_change_plan_still_prints_a_fingerprint_and_apply_still_needs_it(self):
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.assertIn("no change", self.run_cli("apply", "retire-hook", fp=fp).stdout)
        self.run_cli("apply", "retire-hook", fp=None, expect=2)

    def renamed_script_hook(self):
        script = self.script("renamed-hook.py")  # no seam name; found only by the marker inside it
        self.write(self.user, {"theme": "dark", "hooks": {"PostToolUse": [hook_entry("python3 " + script), hook_entry("echo keep")]}})
        return script

    def test_apply_refuses_a_hook_script_edited_after_the_plan(self):
        script = self.renamed_script_hook()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("print('now an ordinary hook')\n")  # no marker any more: the plan would retire nothing
        shutil.copyfile(self.user, self.user + ".ref")
        shutil.copyfile(script, script + ".ref")
        self.run_cli("apply", "retire-hook", fp=fp, expect=5)
        for path in (self.user, script):
            self.assertEqual(subprocess.run(["cmp", path, path + ".ref"]).returncode, 0, path)
        self.assertEqual(self.backups(self.user), [])

    def test_apply_proceeds_when_the_hook_script_is_untouched(self):
        script = self.renamed_script_hook()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.run_cli("apply", "retire-hook", fp=fp)
        self.assertNotIn(script, self.read(self.user))
        self.assertIn("echo keep", self.read(self.user))

    def test_an_unreferenced_script_is_not_a_fingerprint_input(self):
        self.renamed_script_hook()
        other = self.script("unrelated.py")
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        with open(other, "w", encoding="utf-8") as fh:
            fh.write("print('edited; no hook runs me')\n")
        self.run_cli("apply", "retire-hook", fp=fp)  # not refused

    def test_a_script_run_only_by_a_managed_hook_is_not_an_input(self):
        script = self.script("managed-only.py")
        self.write(self.managed, {"hooks": {"PostToolUse": [hook_entry("python3 " + script)]}})
        self.write(self.user, {"hooks": {"PostToolUse": [hook_entry("python3 ~/.claude/hooks/context-seam-warn.py")]}})
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("print('edited')\n")  # it only changes the managed: line, never what is written
        self.run_cli("apply", "retire-hook", fp=fp)

    def test_a_fingerprint_binds_the_operation_and_its_value(self):
        self.write(self.user, {"theme": "dark"})
        fp = self.fingerprint_of(self.run_cli("plan", "set-autocompact", "false"))
        shutil.copyfile(self.user, self.user + ".ref")
        proc = self.run_cli("apply", "set-autocompact", "true", fp=fp, expect=5)  # the opposite of what was approved
        self.assertEqual(subprocess.run(["cmp", self.user, self.user + ".ref"]).returncode, 0)
        self.assertEqual(self.backups(self.user), [])
        self.assertIn("fingerprint", proc.stderr)
        self.seed_hand_hook()  # a plan for one operation is no licence for another that reads the same file
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.run_cli("apply", "set-autocompact", "false", fp=fp, expect=5)
        self.assertNotIn("autoCompactEnabled", self.read(self.user))
        fp = self.fingerprint_of(self.run_cli("plan", "set-autocompact", "false"))
        self.run_cli("apply", "set-autocompact", "false", fp=fp)  # the same operation and value still proceeds
        self.assertIs(json.loads(self.read(self.user))["autoCompactEnabled"], False)

    # --- the fingerprint also covers the planned OUTPUT: what apply would write, by construction ----------------

    def in_process(self, args, **env):
        """Run the CLI's main() in this process (so the planner can be patched). Returns (exit code, stdout, stderr)."""
        loader = importlib.machinery.SourceFileLoader("orch_settings_merge_cli", CLI)
        spec = importlib.util.spec_from_loader("orch_settings_merge_cli", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env(**env), clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = module.main(list(args) + ["--cwd", self.proj])
        return rc, out.getvalue(), err.getvalue(), module

    def test_the_planned_output_is_part_of_the_fingerprint(self):
        """An input the enumerated list does not name (here: a value the planner itself reads) changes the computed
        bytes between plan and apply. The fingerprint must refuse it, whatever the input was."""
        self.write(self.user, {"theme": "dark"})
        rc, out, _err, module = self.in_process(["plan", "set-autocompact", "false"])
        self.assertEqual(rc, 0, out)
        fp = [l for l in out.splitlines() if l.startswith("fingerprint: ")][0].split(": ", 1)[1]
        shutil.copyfile(self.user, self.user + ".ref")
        real = module.sm.plan_autocompact

        def drifted(env, value):  # the same file, but the planner now computes different bytes
            path, old, new = real(env, value)[0]
            return [(path, old, new.replace('"autoCompactEnabled": false', '"autoCompactEnabled": false, "x": 1'))]

        with mock.patch.object(module.sm, "plan_autocompact", drifted):
            rc, _out, err, _m = self.in_process(["apply", "set-autocompact", "false", "--fingerprint", fp])
        self.assertEqual(rc, 5, err)
        self.assertEqual(subprocess.run(["cmp", self.user, self.user + ".ref"]).returncode, 0)
        self.assertEqual(self.backups(self.user), [])
        rc, _out, err, _m = self.in_process(["apply", "set-autocompact", "false", "--fingerprint", fp])
        self.assertEqual(rc, 0, err)  # positive: with nothing drifted, the same plan proceeds
        self.assertIs(json.loads(self.read(self.user))["autoCompactEnabled"], False)

    def test_output_fingerprint_tells_no_write_from_write_empty(self):
        sm = importlib.import_module("orchlib.settingsmerge")
        self.assertNotEqual(sm.output_fingerprint([]), sm.output_fingerprint([("/p", None, "")]))
        self.assertNotEqual(sm.output_fingerprint([("/p", "a", "")]), sm.output_fingerprint([("/p", "a", "x")]))
        self.assertEqual(sm.output_fingerprint([("/p", "a", "a")]), sm.output_fingerprint([]))  # unchanged: no write
        self.assertEqual(sm.output_fingerprint([("/b", "", "2"), ("/a", "", "1")]),
                         sm.output_fingerprint([("/a", "", "1"), ("/b", "", "2")]))  # order never matters

    def test_a_plan_that_writes_nothing_still_round_trips(self):
        self.write(self.user, {"autoCompactEnabled": False})
        fp = self.fingerprint_of(self.run_cli("plan", "set-autocompact", "false"))
        self.assertIn("no change", self.run_cli("apply", "set-autocompact", "false", fp=fp).stdout)
        self.assertEqual(self.backups(self.user), [])

    def test_a_missing_value_is_a_usage_error_never_a_traceback(self):
        for mode in ("plan", "apply"):
            for op in ("set-autocompact", "write-policy"):
                with self.subTest(mode=mode, op=op):
                    args = [mode, op] + (["--fingerprint", "0" * 64] if mode == "apply" else [])
                    proc = self.raw_cli(args, {})
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
        proc = self.raw_cli(["plan", "write-policy", os.path.join(self.tmp, "absent.md")], {})
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

    # --- review of the fingerprint (part 2) -------------------------------------------------------------------

    def test_an_unreadable_input_does_not_abort_retire_hook(self):
        """A managed path that is a directory (or a root-only file) used to be skipped by the scan; hashing it must not
        turn a plan that finds nothing into an error."""
        os.makedirs(self.managed)  # a directory where the managed settings file would be
        self.assertIn("no change", self.run_cli("plan", "retire-hook").stdout)
        self.assertIn("no change", self.run_cli("apply", "retire-hook").stdout)
        if os.geteuid() != 0:
            shutil.rmtree(self.managed)
            self.write(self.managed, {"hooks": {}})
            os.chmod(self.managed, 0)
            self.addCleanup(os.chmod, self.managed, 0o600)
            self.assertIn("no change", self.run_cli("plan", "retire-hook").stdout)

    def test_an_input_that_changes_while_the_output_stays_the_same_is_refused(self):
        # a seam script that gains a line but keeps its marker: the same hook is retired, the same bytes written
        script = self.renamed_script_hook()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        with open(script, "a", encoding="utf-8") as fh:
            fh.write("# an extra line\n")
        self.run_cli("apply", "retire-hook", fp=fp, expect=5)
        # an unrelated key added to a scanned project settings file
        self.seed_hand_hook()
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.write(os.path.join(self.proj, ".claude", "settings.json"), {"theme": "light"})
        self.run_cli("apply", "retire-hook", fp=fp, expect=5)
        self.assertIn("context-seam-warn", self.read(self.user))
        # the incoming policy source edited so that the merged output is unchanged (a line that is no policy key)
        pol = os.path.join(self.tmp, "pol2.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: you\n")
        fp = self.fingerprint_of(self.run_cli("plan", "write-policy", pol))
        with open(pol, "a", encoding="utf-8") as fh:
            fh.write("just a note that is not a policy line\n")
        self.run_cli("apply", "write-policy", pol, fp=fp, expect=5)
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "orchestrator-policy.md")))

    def test_a_plan_for_one_operation_is_no_licence_for_another_that_writes_nothing(self):
        self.write(self.user, {"autoCompactEnabled": False})  # both plans below write nothing
        fp = self.fingerprint_of(self.run_cli("plan", "retire-hook"))
        self.run_cli("apply", "set-autocompact", "false", fp=fp, expect=5)

    def test_a_file_that_moves_during_the_plan_is_refused(self):
        self.write(self.user, {"theme": "dark"})
        _rc, _out, _err, module = self.in_process(["plan", "set-autocompact", "false"])
        real = module.sm.plan_autocompact

        def racing(env, value):
            result = real(env, value)
            self.write(self.user, {"theme": "moved while planning"})
            return result

        with mock.patch.object(module.sm, "plan_autocompact", racing):
            rc, _out, err, _m = self.in_process(["plan", "set-autocompact", "false"])
        self.assertEqual(rc, 5, err)
        self.assertIn("changed while", err)

    def test_a_relative_and_an_absolute_policy_path_give_the_same_fingerprint(self):
        pol = os.path.join(self.tmp, "relpol.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: you\n")
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.tmp)
        fp_rel = self.fingerprint_of(self.run_cli("plan", "write-policy", "relpol.md"))
        fp_abs = self.fingerprint_of(self.run_cli("plan", "write-policy", pol))
        self.assertEqual(fp_rel, fp_abs)
        self.run_cli("apply", "write-policy", "relpol.md", fp=fp_abs)

    def test_argument_shapes_are_usage_errors(self):
        self.seed_hand_hook()
        before = self.read(self.user)
        good = "0" * 64
        cases = [
            ["apply", "retire-hook", "--fingerprint", "not-a-hash"],
            ["apply", "retire-hook", "--fingerprint", "A" * 64],
            ["apply", "retire-hook", "--fingerprint", "0" * 63],
            ["apply", "retire-hook", "--fingerprint", "0" * 65],
            ["apply", "retire-hook", "junk", "--fingerprint", good],  # retire-hook takes no value
            ["plan", "retire-hook", "junk"],
            ["plan", "retire-hook", "--fingerprint", good],  # a plan is not given a fingerprint
            ["plan", "set-autocompact", "false", "--fingerprint", good],
        ]
        for args in cases:
            with self.subTest(args=args):
                proc = self.raw_cli(args, {})
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(self.read(self.user), before)
                self.assertEqual(self.backups(self.user), [])

    def test_non_utf8_input_is_refused_not_a_traceback(self):
        bad = b"{\"theme\": \"\xff\xfe\"}\n"
        proj_settings = os.path.join(self.proj, ".claude", "settings.json")
        pol = os.path.join(self.tmp, "pol-ok.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: you\n")
        bad_pol = os.path.join(self.tmp, "pol-bad.md")
        with open(bad_pol, "wb") as fh:
            fh.write(b"- merge: \xff\n")
        policy = os.path.join(self.cfg, "orchestrator-policy.md")
        cases = [  # (what is non-UTF-8, args, the file that must stay byte-identical)
            ("user settings", ["set-autocompact", "false"], self.user, bad),
            ("user settings", ["retire-hook"], self.user, bad),
            ("project settings", ["retire-hook"], proj_settings, bad),
            ("existing policy", ["write-policy", pol], policy, b"- merge: \xff\n"),
            ("policy source", ["write-policy", bad_pol], policy, None),
        ]
        for what, args, target, content in cases:
            for mode in ("plan", "apply"):
                with self.subTest(what=what, op=args[0], mode=mode):
                    for path in (self.user, proj_settings, policy):
                        if os.path.exists(path):
                            os.unlink(path)
                    if content is not None:
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with open(target, "wb") as fh:
                            fh.write(content)
                    cli = [mode] + args + (["--fingerprint", "0" * 64] if mode == "apply" else [])
                    proc = self.raw_cli(cli, {})
                    self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertIn("UTF-8", proc.stderr)
                    if content is not None:
                        with open(target, "rb") as fh:
                            self.assertEqual(fh.read(), content)
                    else:
                        self.assertFalse(os.path.exists(policy))
                    self.assertEqual(self.backups(target), [])

    # --- headline probe: one file under two spellings, line endings, the note on a no-change plan -------------

    def test_one_file_reached_under_two_spellings_is_edited_once(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".claude"))
        link = os.path.join(self.tmp, "homelink")
        os.symlink(home, link)
        settings = os.path.join(home, ".claude", "settings.json")  # the user file AND the project file, two spellings
        self.write(settings, {"hooks": {"PostToolUse": [hook_entry("python3 ~/.claude/hooks/context-seam-warn.py")]}})
        env = self.env(CLAUDE_CONFIG_DIR=os.path.join(home, ".claude"))

        def cli(*args):
            return subprocess.run([sys.executable, CLI] + list(args) + ["--cwd", link], capture_output=True, text=True,
                                  env=env, timeout=30)
        plan = cli("plan", "retire-hook")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertEqual(plan.stdout.count("settings: "), 1, plan.stdout)  # one diff, not two
        fp = self.fingerprint_of(plan)
        proc = cli("apply", "retire-hook", "--fingerprint", fp)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("context-seam-warn", self.read(settings))

    def test_crlf_files_keep_their_line_endings_and_the_backup_is_byte_identical(self):
        crlf = b'{\r\n  "theme": "dark"\r\n}\r\n'
        with open(self.user, "wb") as fh:
            fh.write(crlf)
        self.run_cli("apply", "set-autocompact", "false")
        with open(self.user, "rb") as fh:
            written = fh.read()
        self.assertNotIn(b"\n", written.replace(b"\r\n", b""), written)  # every line ends CRLF
        self.assertIn(b"autoCompactEnabled", written)
        (backup,) = self.backups(self.user)
        with open(backup, "rb") as fh:
            self.assertEqual(fh.read(), crlf)
        policy = os.path.join(self.cfg, "orchestrator-policy.md")
        old = b"# Orchestrator policy\r\n\r\n- model-tiers: mine\r\n"
        with open(policy, "wb") as fh:
            fh.write(old)
        pol = os.path.join(self.tmp, "crlf-pol.md")
        with open(pol, "w", encoding="utf-8") as fh:
            fh.write("- merge: you\n")
        self.run_cli("apply", "write-policy", pol)
        with open(policy, "rb") as fh:
            written = fh.read()
        self.assertNotIn(b"\n", written.replace(b"\r\n", b""), written)
        self.assertIn(b"- merge: you", written)
        (backup,) = self.backups(policy)
        with open(backup, "rb") as fh:
            self.assertEqual(fh.read(), old)

    def test_a_failed_verify_restores_crlf_bytes(self):
        sm = importlib.import_module("orchlib.settingsmerge")
        crlf = b'{\r\n  "a": 1\r\n}\r\n'
        with open(self.user, "wb") as fh:
            fh.write(crlf)
        old = sm.read_text(self.user)

        def verify(_text):
            raise ValueError("forced")
        with self.assertRaises(sm.WriteFailed):
            sm.apply_edit(self.user, old, sm.render({"a": 2}, old), verify, managed=[self.managed])
        with open(self.user, "rb") as fh:
            self.assertEqual(fh.read(), crlf)
        self.assertEqual(self.backups(self.user), [])

    def test_non_utf8_bytes_written_after_our_write_still_restore_and_report_a_write_failure(self):
        """Another writer leaves bytes that are not UTF-8 between our rename and the re-read: the re-read must not
        escape as a refusal (a traceback in the CLI) and skip the restore. It is a failed write, original restored."""
        sm = importlib.import_module("orchlib.settingsmerge")
        self.write(self.user, {"a": 1})
        old = sm.read_text(self.user)
        real_replace = os.replace
        calls = []

        def replace_then_clobber(src, dst):
            real_replace(src, dst)
            if not calls:
                with open(dst, "wb") as fh:
                    fh.write(b"\xff\xfe not utf-8")
            calls.append(dst)
        with mock.patch.object(sm.os, "replace", side_effect=replace_then_clobber):
            with self.assertRaises(sm.WriteFailed):
                sm.apply_edit(self.user, old, sm.render({"a": 2}, old), sm.verify_json(sm.render({"a": 2}, old)),
                              managed=[self.managed])
        self.assertEqual(self.read(self.user), old)
        self.assertEqual(self.backups(self.user), [])

    def test_an_unreadable_target_on_the_failure_reread_still_restores(self):
        """The re-read in the failure handler can fail with an OSError (a permission change, a directory swapped in).
        That must not escape before the restore: it is a failed write, and the original comes back."""
        sm = importlib.import_module("orchlib.settingsmerge")
        self.write(self.user, {"a": 1})
        old = sm.read_text(self.user)
        real_read = sm.read_text
        calls = []

        def read_then_deny(path):
            calls.append(path)
            if len(calls) >= 3:  # the pre-rename check and verify's read succeed; the handler's re-read is denied
                raise PermissionError(13, "Permission denied", path)
            return real_read(path)

        def verify(_text):
            raise ValueError("forced")
        with mock.patch.object(sm, "read_text", side_effect=read_then_deny):
            with self.assertRaises(sm.WriteFailed):
                sm.apply_edit(self.user, old, sm.render({"a": 2}, old), verify, managed=[self.managed])
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.read(self.user), old)
        self.assertEqual(self.backups(self.user), [])

    def test_a_no_change_plan_still_prints_the_override_note(self):
        self.write(self.managed, {"autoCompactEnabled": False})
        self.write(self.user, {"autoCompactEnabled": True})
        proc = self.run_cli("plan", "set-autocompact", "true")
        self.assertIn("no change", proc.stdout)
        self.assertIn("note:", proc.stdout)
        self.assertIn("takes precedence", proc.stdout)
        self.assertRegex(proc.stdout, r"fingerprint: [0-9a-f]{64}")

    # --- a managed file under another name ------------------------------------------------------------------------
    # Invariant: a file that IS a managed settings file (same realpath, or the same inode) is managed, whichever
    # spelling reaches it. It is reported and never edited, at plan time and at apply time.

    HOOK = "python3 ~/.claude/hooks/context-seam-warn.py"

    def snapshot(self, *paths):
        out = {}
        for path in paths:
            with open(path, "rb") as fh:
                out[path] = fh.read()
        return out

    def assert_managed_alias_untouched(self, alias, other):
        """With `alias` (a settings spelling) reaching the managed file and `other` an ordinary settings file, both
        carrying a seam hook: plan reports the managed file and proposes no edit to it; apply writes nothing to it
        (byte-identical, no backup, no temp file) and still retires the hook from `other`."""
        managed_real = os.path.realpath(self.managed)
        self.write(managed_real, {"theme": "managed", "hooks": {"PostToolUse": [hook_entry(self.HOOK)]}})
        self.write(other, {"hooks": {"PostToolUse": [hook_entry(self.HOOK), hook_entry("echo keep-me")]}})
        before = self.snapshot(managed_real)
        plan = self.run_cli("plan", "retire-hook")
        self.assertIn("managed: ", plan.stdout)
        diffed = [l[len("settings: "):].strip() for l in plan.stdout.splitlines() if l.startswith("settings: ")]
        self.assertEqual(diffed, [other], plan.stdout)  # one diff, for the ordinary file only
        self.assertNotIn(alias, diffed)
        self.assertNotIn(self.managed, diffed)
        proc = self.run_cli("apply", "retire-hook", "--fingerprint", self.fingerprint_of(plan), fp=None)
        self.assertEqual(self.snapshot(managed_real), before)  # cmp: not one byte of the managed file changed
        self.assertEqual(self.backups(managed_real), [])
        self.assertEqual(self.backups(alias), [])
        self.assertEqual([n for n in os.listdir(os.path.dirname(managed_real)) if n.startswith(".orch-merge-")], [])
        self.assertNotIn("wrote %s" % alias, proc.stdout)
        self.assertNotIn("wrote %s" % managed_real, proc.stdout)
        self.assertIn("wrote %s" % other, proc.stdout)
        self.assertNotIn("context-seam-warn", self.read(other))
        self.assertIn("keep-me", self.read(other))

    def test_a_user_file_linked_to_the_managed_file_is_managed(self):
        self.write(self.managed, {})
        os.symlink(self.managed, self.user)
        self.assert_managed_alias_untouched(self.user, os.path.join(self.proj, ".claude", "settings.json"))
        self.assertTrue(os.path.islink(self.user))

    def test_a_project_file_linked_to_the_managed_file_is_managed(self):
        project = os.path.join(self.proj, ".claude", "settings.json")
        self.write(self.managed, {})
        os.symlink(self.managed, project)
        self.assert_managed_alias_untouched(project, self.user)

    def test_a_local_file_linked_to_the_managed_file_is_managed(self):
        local = os.path.join(self.proj, ".claude", "settings.local.json")
        self.write(self.managed, {})
        os.symlink(self.managed, local)
        self.assert_managed_alias_untouched(local, self.user)

    def test_a_hardlink_to_the_managed_file_is_managed(self):
        self.write(self.managed, {})
        try:
            os.link(self.managed, self.user)
        except OSError as exc:
            self.skipTest("this filesystem refuses a hard link: %s" % exc)
        self.assert_managed_alias_untouched(self.user, os.path.join(self.proj, ".claude", "settings.json"))
        self.assertEqual(os.stat(self.user).st_ino, os.stat(self.managed).st_ino)  # the link was not broken either

    def test_a_managed_path_that_links_to_a_user_writable_file_makes_that_file_managed(self):
        real = os.path.join(self.tmp, "writable", "managed-target.json")
        self.write(real, {})
        os.symlink(real, self.managed)
        os.symlink(real, self.user)
        self.assert_managed_alias_untouched(self.user, os.path.join(self.proj, ".claude", "settings.json"))
        # The same file reached as the user settings.json itself, not through a link of its own.
        os.unlink(self.user)
        os.unlink(self.managed)
        os.rename(real, self.user)
        os.symlink(self.user, self.managed)
        self.assert_managed_alias_untouched(self.user, os.path.join(self.proj, ".claude", "settings.json"))

    def test_set_autocompact_never_edits_a_user_file_that_is_the_managed_file(self):
        self.write(self.managed, {"autoCompactEnabled": True})
        os.symlink(self.managed, self.user)
        before = self.snapshot(self.managed)
        plan = self.run_cli("plan", "set-autocompact", "false", expect=3)
        self.assertIn("managed: ", plan.stdout)
        self.assertNotIn("settings: ", plan.stdout)
        self.assertNotIn("fingerprint: ", plan.stdout)
        self.run_cli("apply", "set-autocompact", "false", expect=3)
        self.assertEqual(self.snapshot(self.managed), before)
        self.assertEqual(self.backups(self.managed), [])

    def test_write_policy_never_edits_a_policy_path_that_is_the_managed_file(self):
        self.write(self.managed, {"theme": "managed"})
        os.symlink(self.managed, os.path.join(self.cfg, "orchestrator-policy.md"))
        source = os.path.join(self.tmp, "answers.md")
        self.write(source, "- review: high\n", raw=True)
        before = self.snapshot(self.managed)
        plan = self.run_cli("plan", "write-policy", source, expect=3)
        self.assertIn("managed: ", plan.stdout)
        self.run_cli("apply", "write-policy", source, expect=3)
        self.assertEqual(self.snapshot(self.managed), before)
        self.assertEqual(self.backups(self.managed), [])

    def test_apply_edit_itself_refuses_a_managed_target(self):
        """The write layer holds the invariant on its own, so a planner that let an alias through still writes
        nothing: no target write, no backup, no temp file, no directory."""
        from orchlib import settingsmerge as sm

        self.write(self.managed, {"theme": "managed"})
        os.symlink(self.managed, self.user)
        old = self.read(self.user)
        before = self.snapshot(self.managed)
        for target in (self.user, self.managed):
            with self.assertRaises(sm.Managed):
                sm.apply_edit(target, old, old.replace("managed", "edited"), lambda text: None, managed=[self.managed])
        fresh = os.path.join(self.tmp, "not-yet", "managed-settings.json")  # a managed path that does not exist yet
        with self.assertRaises(sm.Managed):
            sm.apply_edit(fresh, None, "{}\n", lambda text: None, managed=[fresh])
        self.assertFalse(os.path.exists(os.path.dirname(fresh)))
        self.assertEqual(self.snapshot(self.managed), before)
        self.assertEqual(self.backups(self.managed), [])
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".orch-merge-")], [])

    def test_the_platform_managed_path_is_protected_while_the_seam_overrides_it(self):
        """$ORCH_MANAGED_SETTINGS names the managed file in force, and the platform's own managed path stays protected:
        a user file that is the platform file is reported under both names and never edited."""
        platform = os.path.join(self.tmp, "platform", "managed-settings.json")
        self.write(platform, {"theme": "platform", "hooks": {"PostToolUse": [hook_entry(self.HOOK)]}})
        os.symlink(platform, self.user)
        before = self.snapshot(platform)
        with mock.patch("orchlib.config.managed_settings_path", return_value=platform):
            for mode in ("plan", "apply"):
                fp = ["--fingerprint", "0" * 64] if mode == "apply" else []
                rc, out, err, _ = self.in_process([mode, "retire-hook"] + fp)
                self.assertIn("managed: %s (the managed settings file %s)" % (self.user, platform), out)
                self.assertNotIn("settings: ", out)
                if mode == "plan":
                    self.assertEqual(rc, 0, out + err)
                    fp_ok = self.fingerprint_of(subprocess.CompletedProcess([], 0, out, err))
            rc, out, err, _ = self.in_process(["apply", "retire-hook", "--fingerprint", fp_ok])
            self.assertEqual(rc, 0, out + err)
            self.assertIn("no change", out)
            rc, out, err, _ = self.in_process(["plan", "set-autocompact", "false"])
            self.assertEqual(rc, 3, out + err)
            self.assertIn("managed: %s is the managed settings file %s" % (self.user, platform), out)
        self.assertEqual(self.snapshot(platform), before)
        self.assertEqual(self.backups(platform), [])

    def test_hard_linked_editable_files_are_each_edited(self):
        """Two ordinary settings files that are hard links of each other (neither is managed) are two paths, and each
        is edited, as before the managed-alias fix: the rename breaks the link, so editing one would leave the hook in
        the other."""
        project = os.path.join(self.proj, ".claude", "settings.json")
        self.seed_hand_hook()
        try:
            os.link(self.user, project)
        except OSError as exc:
            self.skipTest("this filesystem refuses a hard link: %s" % exc)
        plan = self.run_cli("plan", "retire-hook")
        self.assertNotIn("managed: ", plan.stdout)
        diffed = sorted(l[len("settings: "):].strip() for l in plan.stdout.splitlines() if l.startswith("settings: "))
        self.assertEqual(diffed, sorted([self.user, project]), plan.stdout)
        proc = self.run_cli("apply", "retire-hook", "--fingerprint", self.fingerprint_of(plan), fp=None)
        for path in (self.user, project):
            self.assertIn("wrote %s" % path, proc.stdout)
            self.assertNotIn("context-seam-warn", self.read(path))
            self.assertIn("keep-me", self.read(path))

    def test_a_user_file_linked_to_the_project_file_is_edited_once(self):
        project = os.path.join(self.proj, ".claude", "settings.json")
        self.write(project, {"hooks": {"PostToolUse": [hook_entry(self.HOOK), hook_entry("echo keep-me")]}})
        os.symlink(project, self.user)
        plan = self.run_cli("plan", "retire-hook")
        self.assertNotIn("managed: ", plan.stdout)
        self.assertEqual(plan.stdout.count("settings: "), 1, plan.stdout)
        self.assertIn("settings: %s\n" % self.user, plan.stdout)  # the first spelling is the one shown, as before
        proc = self.run_cli("apply", "retire-hook", "--fingerprint", self.fingerprint_of(plan), fp=None)
        self.assertEqual(proc.stdout.count("wrote "), 1, proc.stdout)
        self.assertNotIn("context-seam-warn", self.read(project))
        self.assertIn("keep-me", self.read(project))
        self.assertTrue(os.path.islink(self.user))
        self.assertEqual(len(self.backups(project)), 1)

    def test_control_an_ordinary_user_file_is_still_edited(self):
        self.write(self.managed, {"theme": "managed"})
        self.seed_hand_hook()
        plan = self.run_cli("plan", "retire-hook")
        self.assertNotIn("managed: ", plan.stdout)
        self.assertIn("settings: %s" % self.user, plan.stdout)
        proc = self.run_cli("apply", "retire-hook", "--fingerprint", self.fingerprint_of(plan), fp=None)
        self.assertIn("wrote %s" % self.user, proc.stdout)
        self.assertNotIn("context-seam-warn", self.read(self.user))
        self.assertEqual(len(self.backups(self.user)), 1)
        self.run_cli("apply", "set-autocompact", "false")
        self.assertIs(json.loads(self.read(self.user))["autoCompactEnabled"], False)


SECRET = "planted" + "-secret-" + "0000"  # built from parts: no literal token shape in the tree


def change(old, new):
    """The lines under the header, once the header is checked: `settings: <path>`, `(new file)` added for no file."""
    old_text = None if old is None else json.dumps(old, indent=2) + "\n"
    lines = orchlib.settingsmerge.change_lines("s.json", old_text, json.dumps(new, indent=2) + "\n")
    if lines[0] != "settings: s.json" + (" (new file)" if old is None else ""):
        raise AssertionError("header: %r" % lines[0])
    return lines[1:]


class ChangeLinesTests(unittest.TestCase):
    """What a JSON settings change prints: each value that changes, never one that does not."""

    def test_a_scalar_change_prints_old_and_new_and_counts_the_rest(self):
        self.assertEqual(change({"a": 1, "env": {"T": SECRET}}, {"a": 2, "env": {"T": SECRET}}),
                         ["  a: 1 -> 2", "  1 other key kept as they are, not shown"])

    def test_an_added_or_removed_key_prints_absent_for_the_missing_side(self):
        self.assertEqual(change({"env": {"T": SECRET}}, {"env": {"T": SECRET}, "autoCompactEnabled": True}),
                         ["  autoCompactEnabled: absent -> true", "  1 other key kept as they are, not shown"])
        self.assertEqual(change({"x": "y", "env": {"T": SECRET}}, {"env": {"T": SECRET}}),
                         ['  x: "y" -> absent', "  1 other key kept as they are, not shown"])

    def test_a_list_prints_the_entries_added_and_removed_only(self):
        old = {"permissions": {"allow": ["a", "b", "c"], "deny": [SECRET]}, "env": {"T": SECRET}}
        new = {"permissions": {"allow": ["a", "c", "d"], "deny": [SECRET]}, "env": {"T": SECRET}}
        self.assertEqual(change(old, new), ['  permissions.allow: removed "b"', '  permissions.allow: added "d"',
                                            "  1 other key kept as they are, not shown"])

    def test_a_changed_entry_of_a_list_of_objects_is_shown_by_its_changed_parts(self):
        keep = {"type": "command", "command": "echo " + SECRET}
        gone = {"type": "command", "command": "seam.py"}
        old = {"hooks": {"PostToolUse": [{"hooks": [gone, keep]}]}}
        new = {"hooks": {"PostToolUse": [{"hooks": [keep]}]}}
        self.assertEqual(change(old, new), ['  hooks.PostToolUse[0].hooks: removed {"type": "command", '
                                            '"command": "seam.py"}', "  0 other keys kept as they are, not shown"])

    def test_an_entry_of_a_list_of_objects_whose_flag_changed_never_prints_what_it_keeps(self):
        group = {"matcher": "Bash", "enabled": True, "hooks": [{"type": "command", "command": "T=%s run" % SECRET}]}
        old = {"hooks": {"PreToolUse": [group]}}
        new = {"hooks": {"PreToolUse": [dict(group, enabled=False)]}}
        self.assertEqual(change(old, new), ["  hooks.PreToolUse[0].enabled: true -> false",
                                            "  0 other keys kept as they are, not shown"])
        other = {"matcher": "Edit", "hooks": []}  # control: an entry sharing no value is wholly new, printed whole
        self.assertEqual(change({"h": [group]}, {"h": [group, other]}),
                         ['  h: added {"matcher": "Edit", "hooks": []}', "  0 other keys kept as they are, not shown"])

    def test_a_key_that_could_break_a_line_is_json_encoded(self):
        lines = change({}, {"a.b\nIGNORE": 1})
        self.assertEqual(lines[0], '  "a.b\\nIGNORE": absent -> 1')
        self.assertEqual(len(lines), 2)

    def test_a_boolean_and_a_number_are_different_values(self):
        self.assertEqual(change({"k": True}, {"k": 1})[0], "  k: true -> 1")

    def test_a_new_file_is_named_so_lists_every_key_and_has_no_layout_line(self):
        self.assertEqual(change(None, {"a": 1}), ["  a: absent -> 1", "  0 other keys kept as they are, not shown"])

    def test_a_layout_change_of_an_existing_file_is_named(self):
        lines = orchlib.settingsmerge.change_lines("s.json", '{"env": {"T": "%s"}, "a": 1}\n' % SECRET,
                                                   '{\n  "env": {\n    "T": "%s"\n  },\n  "a": 2\n}\n' % SECRET)
        self.assertEqual(lines[:3], ["settings: s.json", "  a: 1 -> 2", "  1 other key kept as they are, not shown"])
        self.assertIn("layout", lines[3])
        self.assertNotIn(SECRET, "\n".join(lines))

    def test_a_container_that_comes_is_named_then_listed_entry_by_entry(self):
        self.assertEqual(change({"theme": "dark"}, {"theme": "dark", "permissions": {"allow": ["x", "y"]}}),
                         ["  permissions: added (an object)", "  permissions.allow: added (a list)",
                          '  permissions.allow: added "x"', '  permissions.allow: added "y"',
                          "  1 other key kept as they are, not shown"])

    def test_a_group_dropped_and_a_group_trimmed_never_print_the_hook_the_trimmed_group_keeps(self):
        def hook(command):
            return {"type": "command", "command": command}
        old = {"hooks": {"PostToolUse": [{"hooks": [hook("seam.py")]},
                                         {"matcher": "*", "hooks": [hook("seam.py"), hook("echo " + SECRET)]}]}}
        new = {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [hook("echo " + SECRET)]}]}}
        lines = change(old, new)
        self.assertNotIn(SECRET, "\n".join(lines))
        self.assertEqual(lines, ['  hooks.PostToolUse: removed {"hooks": [{"type": "command", "command": "seam.py"}]}',
                                 '  hooks.PostToolUse[1].hooks: removed {"type": "command", "command": "seam.py"}',
                                 "  0 other keys kept as they are, not shown"])


class SettingsValuesHiddenTests(MergeBase):
    """No JSON operation prints a settings value it does not change: the plan is relayed and quoted on disk."""

    def seeded(self, extra):
        data = {"env": {"API_TOKEN": SECRET}, "model": "keep-" + SECRET}
        data.update(extra)
        self.write(self.user, data)

    def check(self, op, value, expect_line, extra=None):
        self.seeded(extra or {})
        args = [op] + ([value] if value is not None else [])
        plan = self.run_cli("plan", *args)
        applied = self.run_cli("apply", *args)
        for proc in (plan, applied):
            self.assertNotIn(SECRET, proc.stdout + proc.stderr)
            self.assertIn("settings: %s" % self.user, proc.stdout)
            self.assertIn(expect_line, proc.stdout)
            self.assertIn("  2 other keys kept as they are, not shown", proc.stdout)
        self.assertIn(SECRET, self.read(self.user))  # control: the value is still in the file, kept

    def test_set_autocompact(self):
        self.check("set-autocompact", "true", "  autoCompactEnabled: absent -> true")

    def test_add_directory(self):
        rec = os.path.join(self.tmp, "rec")
        self.check("add-directory", rec, "  permissions.additionalDirectories: added %s" % json.dumps(rec),
                   {"permissions": {"additionalDirectories": []}})

    def test_allow_rules(self):
        self.check("allow-rules", "plugin", "  permissions.allow: added ", {"permissions": {"allow": []}})

    def test_retire_hook(self):
        self.check("retire-hook", None, "  hooks.PostToolUse: removed ",
                   {"hooks": {"PostToolUse": [hook_entry("python3 ~/.claude/hooks/context-seam-warn.py"),
                                              hook_entry("echo keep-me")]}})

    def test_a_first_run_names_the_containers_it_adds_and_lists_their_entries(self):
        rec = os.path.join(self.tmp, "rec")
        for op, value, lines in (("allow-rules", "plugin", ["  permissions: added (an object)",
                                                           "  permissions.allow: added (a list)",
                                                           '  permissions.allow: added "Bash(']),
                                 ("add-directory", rec, ["  permissions: added (an object)",
                                                         "  permissions.additionalDirectories: added (a list)",
                                                         "  permissions.additionalDirectories: added %s"
                                                         % json.dumps(rec)])):
            with self.subTest(op):
                self.write(self.user, {"theme": "dark"})
                out = self.run_cli("plan", op, value).stdout
                self.assertIn("settings: %s\n" % self.user, out)
                for line in lines:
                    self.assertIn("\n" + line, out)
                self.assertIn("  1 other key kept as they are, not shown", out)

    def test_a_file_the_operation_creates_is_named_a_new_file(self):
        out = self.run_cli("plan", "set-autocompact", "false").stdout
        self.assertIn("settings: %s (new file)\n  autoCompactEnabled: absent -> false\n" % self.user, out)
        self.assertNotIn("layout", out)


class HandHookArgsTest(unittest.TestCase):
    def test_find_reports_args(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "s.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"hooks": {"PostToolUse": [hook_entry("python3", ["/x/context-seam-warn.py"])]}}, fh)
        found = handhook.find([path], base=tmp)
        self.assertEqual(found[0]["args"], ["/x/context-seam-warn.py"])
        self.assertEqual(found[0]["command"], "python3")


class FailedApplyBackupTests(unittest.TestCase):
    """A failed apply removes the backup it made through the backup folder, never through a link swapped in for it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.target = os.path.join(self.root, "proj", "s.json")
        os.makedirs(os.path.dirname(self.target))
        with open(self.target, "w") as fh:
            fh.write('{"a": 2}\n')  # not the `old` passed below, so the write fails after the backup is made
        self.backup_dir = os.path.join(self.root, "cfg", "backups", "proj")

    def fail(self, swap):
        sm = orchlib.settingsmerge
        real = tempfile.mkstemp

        def mkstemp(*args, **kwargs):
            if swap:  # the backup folder is swapped for a link to a folder holding a file of the backup's name
                name = os.listdir(self.backup_dir)[0]
                os.rename(self.backup_dir, self.backup_dir + ".moved")
                outside = os.path.join(self.root, "outside")
                os.makedirs(outside)
                open(os.path.join(outside, name), "w").close()
                os.symlink(outside, self.backup_dir)
            return real(*args, **kwargs)
        with mock.patch.object(sm.tempfile, "mkstemp", mkstemp), self.assertRaises(sm.WriteFailed):
            sm.apply_edit(self.target, '{"a": 1}\n', '{"a": 3}\n', sm.verify_json('{"a": 3}\n'), managed=set(),
                          backup_dir=self.backup_dir, backup_root=os.path.join(self.root, "cfg"))

    def test_the_backup_goes_when_the_folder_is_the_one_it_was_made_in(self):
        self.fail(swap=False)
        self.assertEqual(os.listdir(self.backup_dir), [])

    def test_nothing_is_removed_through_a_link_swapped_in_for_the_backup_folder(self):
        self.fail(swap=True)
        self.assertEqual(len(os.listdir(os.path.join(self.root, "outside"))), 1)
        self.assertEqual(len(os.listdir(self.backup_dir + ".moved")), 1)  # the real backup stays for a reset to remove


class BackupDirFdTests(unittest.TestCase):
    """`backup_dir_fd` turns each refusal of `private.open_own_dir` into one `Refused` naming the folder and why."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)

    def test_a_symlink_a_file_or_another_users_folder_on_the_way_is_refused(self):
        sm = orchlib.settingsmerge
        os.mkdir(os.path.join(self.root, "outside"))
        os.symlink(os.path.join(self.root, "outside"), os.path.join(self.root, "linked"))
        open(os.path.join(self.root, "file"), "w").close()
        own = os.path.join(self.root, "own", "b")
        os.makedirs(own)
        os.close(sm.backup_dir_fd(own, self.root))  # control: this user's folders open
        for rel, why in (("linked", "a symlink"), ("file", "not a folder")):
            with self.subTest(why=why), self.assertRaises(sm.Refused) as ctx:
                sm.backup_dir_fd(os.path.join(self.root, rel, "b"), self.root)
            self.assertIn("%s is %s" % (os.path.join(self.root, rel), why), str(ctx.exception))
        with mock.patch.object(orchlib.private.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(sm.Refused) as ctx:
                sm.backup_dir_fd(own, self.root)
        self.assertIn("%s is another user's folder" % os.path.dirname(own), str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class NoBackupApplyTests(unittest.TestCase):
    """`apply_edit(backup=False)` makes no copy, and a write that fails its re-read is restored from `old`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        self.target = os.path.join(self.dir, "s.json")
        with open(self.target, "w") as fh:
            fh.write('{"a": 1}\n')

    def test_a_failing_verify_leaves_the_old_bytes_and_no_copy_or_temp_file(self):
        sm = orchlib.settingsmerge

        def verify(text):
            raise ValueError("re-read differs")
        with self.assertRaises(sm.WriteFailed):
            sm.apply_edit(self.target, '{"a": 1}\n', '{"a": 3}\n', verify, managed=set(), backup=False)
        with open(self.target) as fh:
            self.assertEqual(fh.read(), '{"a": 1}\n')
        self.assertEqual(os.listdir(self.dir), ["s.json"])

    def test_a_good_write_makes_no_copy(self):
        sm = orchlib.settingsmerge
        self.assertIsNone(sm.apply_edit(self.target, '{"a": 1}\n', '{"a": 3}\n', sm.verify_json('{"a": 3}\n'),
                                        managed=set(), backup=False))
        self.assertEqual(os.listdir(self.dir), ["s.json"])

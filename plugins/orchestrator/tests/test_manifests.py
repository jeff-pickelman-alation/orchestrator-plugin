"""Manifest and marketplace shape checks, plus the single-place rule for seam thresholds."""
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PLUGINS = ["orchestrator", "orchestrator-nx", "orchestrator-paradev", "orchestrator-superpowers"]
PRESETS = PLUGINS[1:]

# Built at runtime so this file itself never holds a threshold literal.
SOFT = "25" + "0000"
HARD = "40" + "0000"
LITERAL = re.compile(
    r"(?<![0-9])(%s|%s)(?![0-9])|(?<![0-9])(250|400)[,_]000(?![0-9])|(?<![0-9])(250|400)\s?k\b"
    % (SOFT, HARD),
    re.I,
)
SKIP_DIRS = {".git", "docs", "__pycache__"}
# CHANGELOG.md quotes released commit descriptions, which may mention any number; the leak check still scans it.
SKIP_FILES = {"CHANGELOG.md"}
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")

GATE = "${CLAUDE_PLUGIN_ROOT}/hooks/gate.sh"
SEAM_SCRIPT = "${CLAUDE_PLUGIN_ROOT}/hooks/context_seam.py"


def _gated(mode, script, timeout=None):
    hook = {"type": "command", "command": "sh", "args": [GATE, mode, "${CLAUDE_PLUGIN_ROOT}/hooks/" + script]}
    if timeout:
        hook["timeout"] = timeout
    return hook


# (plugin, event, matcher) -> the whole hook objects, in order. Compared exact, so a timeout change or an added key
# (`async` would let the first prompt's hook run before the SessionStart dispatcher has written its watch) fails.
EXPECTED_ENTRIES = {
    ("orchestrator", "PostToolUse", None): [_gated("seam", "context_seam.py")],
    ("orchestrator", "PostToolUse", "AskUserQuestion"): [_gated("marked", "question_form.py", 15)],
    ("orchestrator", "PostToolUse", "Bash"): [_gated("banner", "banner.py", 5)],
    ("orchestrator", "PostToolUseFailure", "Bash"): [_gated("banner", "banner.py", 5)],
    ("orchestrator", "PreToolUse", "AskUserQuestion"): [_gated("marked", "question_form.py", 15)],
    ("orchestrator", "PreToolUse", "Bash"): [_gated("kill", "kill_guard.py", 10)],
    ("orchestrator", "PreCompact", "auto"): [{"type": "command", "command": "sh", "args": [GATE, "block"],
                                              "timeout": 5}],
    ("orchestrator", "SessionStart", None): [{"type": "command", "command": "python3",
                                              "args": ["${CLAUDE_PLUGIN_ROOT}/hooks/session_start.py"],
                                              "timeout": 15}],
    ("orchestrator", "UserPromptSubmit", None): [_gated("title", "session_title.py", 5),
                                                 _gated("state", "session_state.py", 15)],
    ("orchestrator", "Stop", None): [_gated("state", "session_state.py", 15), _gated("marked", "prose_ask.py", 20)],
    ("orchestrator", "StopFailure", None): [_gated("state", "session_state.py", 15)],
    ("orchestrator", "SessionEnd", None): [_gated("state", "session_state.py", 15)],
    ("orchestrator-paradev", "PreToolUse", "AskUserQuestion"): [_gated("marked", "question_mark.py", 30)],
    ("orchestrator-paradev", "PreToolUse", "Bash"): [_gated("marked", "close_guard.py", 10)],
    ("orchestrator-paradev", "PostToolUse", "AskUserQuestion"): [_gated("marked", "question_mark.py", 30)],
    ("orchestrator-paradev", "PostToolUse", "Bash"): [_gated("marked", "question_mark.py", 30)],
    ("orchestrator-paradev", "Stop", None): [_gated("marked", "question_mark.py", 30)],
    ("orchestrator-paradev", "StopFailure", None): [_gated("marked", "question_mark.py", 30)],
    ("orchestrator-paradev", "UserPromptSubmit", None): [_gated("marked", "question_mark.py", 30)],
    ("orchestrator-nx", "PreToolUse", "Bash"): [{"type": "command", "command": "sh",
                                                 "args": [GATE, "${CLAUDE_PLUGIN_ROOT}/hooks/nx_wait.py"],
                                                 "timeout": 90}],
}


def iter_entries(root):
    """Every hook entry of every `plugins/*/hooks/hooks.json`, so a new plugin's manifest is seen without an edit."""
    for path in sorted(glob.glob(os.path.join(root, "plugins", "*", "hooks", "hooks.json"))):
        name = os.path.basename(os.path.dirname(os.path.dirname(path)))
        for event, groups in load(path)["hooks"].items():
            for group in groups:
                for hook in group["hooks"]:
                    yield name, event, group.get("matcher"), hook


def table_problems(root, table):
    """Both ways: every manifest entry is in the table and every table row is in its manifest."""
    found = {}
    for name, event, matcher, hook in iter_entries(root):
        found.setdefault((name, event, matcher), []).append(hook)
    problems = ["manifest only: %s" % (k,) for k in found if k not in table]
    problems += ["table only: %s" % (k,) for k in table if k not in found]
    problems += ["differs: %s" % (k,) for k in table if k in found and found[k] != table[k]]
    return problems


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def plugin_json(name, root=ROOT):
    return os.path.join(root, "plugins", name, ".claude-plugin", "plugin.json")


def literal_hits(root):
    """Relative paths of files (outside .git and docs/) that hold a threshold literal."""
    hits = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name in SKIP_FILES:
                continue
            path = os.path.join(base, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except (UnicodeDecodeError, OSError):
                continue
            if LITERAL.search(text):
                hits.append(os.path.relpath(path, root))
    return sorted(hits)


class ManifestTests(unittest.TestCase):
    def test_every_manifest_parses(self):
        load(os.path.join(ROOT, ".claude-plugin", "marketplace.json"))
        for name in PLUGINS:
            load(plugin_json(name))

    def test_marketplace_shape(self):
        mp = load(os.path.join(ROOT, ".claude-plugin", "marketplace.json"))
        self.assertTrue(mp.get("name"))
        self.assertTrue(mp.get("owner", {}).get("name"))
        entries = {p["name"]: p for p in mp["plugins"]}
        self.assertEqual(sorted(entries), sorted(PLUGINS))
        for name, entry in entries.items():
            src = entry["source"]
            self.assertTrue(src.startswith("./"), name)
            self.assertTrue(os.path.isdir(os.path.join(ROOT, src)), "%s source missing" % name)
            self.assertNotIn("version", entry, "%s entry must not pin a version" % name)

    def test_core_user_config(self):
        cfg = load(plugin_json("orchestrator"))["userConfig"]
        self.assertEqual(sorted(cfg), ["autocompact_hold", "prose_ask_check", "seam_all_sessions", "seam_hard", "seam_soft",
                                    "seam_warn_enabled"])
        self.assertEqual((cfg["prose_ask_check"]["type"], cfg["prose_ask_check"]["default"]), ("boolean", True))
        self.assertEqual((cfg["seam_soft"]["type"], cfg["seam_soft"]["default"]), ("number", int(SOFT)))
        self.assertEqual((cfg["seam_hard"]["type"], cfg["seam_hard"]["default"]), ("number", int(HARD)))
        self.assertEqual(
            (cfg["seam_warn_enabled"]["type"], cfg["seam_warn_enabled"]["default"]), ("boolean", True)
        )
        for key, opt in cfg.items():
            self.assertTrue(opt.get("title"), key)
            self.assertTrue(opt.get("description"), key)

    def test_presets_depend_on_core(self):
        for name in PRESETS:
            deps = load(plugin_json(name)).get("dependencies", [])
            names = [d if isinstance(d, str) else d.get("name") for d in deps]
            self.assertIn("orchestrator", names, name)
            cfg = load(plugin_json(name)).get("userConfig", {})
            self.assertFalse({"seam_soft", "seam_hard", "seam_warn_enabled", "prose_ask_check"} & set(cfg), name)

    def test_every_plugin_carries_the_same_semver_version(self):
        versions = {name: load(plugin_json(name)).get("version") for name in PLUGINS}
        for name, version in versions.items():
            self.assertRegex(version or "", SEMVER, "%s needs a x.y.z version" % name)
        self.assertEqual(len(set(versions.values())), 1, "the four plugins share one version: %r" % versions)

    def test_changelog_heading_matches_the_manifest_after_a_release(self):
        """Once a release commit exists in history, the newest CHANGELOG heading is the manifests' version. Before the
        first one it checks nothing: the bootstrap tags v1.0.0 without writing a heading. It returns rather than skips, so
        the suite's skip count (pinned in ci.yml) does not change when the first release commit lands."""
        log = subprocess.run(["git", "-C", ROOT, "log", "--format=%s"], capture_output=True, text=True)
        if log.returncode != 0:
            return  # no git history here
        if not any(line.startswith("chore(release): v") for line in log.stdout.splitlines()):
            return  # no release commit in history yet
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as fh:
            m = re.search(r"^## v?(\d+\.\d+\.\d+)\b", fh.read(), re.M)
        self.assertIsNotNone(m, "CHANGELOG.md has no version heading")
        self.assertEqual(m.group(1), load(plugin_json("orchestrator"))["version"])

    def test_names_and_descriptions(self):
        for name in PLUGINS:
            manifest = load(plugin_json(name))
            self.assertEqual(manifest["name"], name)
            self.assertTrue(manifest.get("description"), name)

    def test_seam_all_sessions_option_defaults_off(self):
        cfg = load(plugin_json("orchestrator"))["userConfig"]["seam_all_sessions"]
        self.assertEqual((cfg["type"], cfg["default"]), ("boolean", False))

    @staticmethod
    def hold_default_problems(root):
        cfg = load(plugin_json("orchestrator", root))["userConfig"].get("autocompact_hold", {})
        return [] if (cfg.get("type"), cfg.get("default")) == ("boolean", True) else ["autocompact_hold default"]

    def test_manifest_hold_default_is_true(self):
        self.assertEqual(self.hold_default_problems(ROOT), [])

    def test_hold_default_guard_catches_false_default(self):
        tmp = tempfile.mkdtemp()
        try:
            path = plugin_json("orchestrator", tmp)
            os.makedirs(os.path.dirname(path))
            data = load(plugin_json("orchestrator"))
            data["userConfig"]["autocompact_hold"]["default"] = False
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            self.assertTrue(self.hold_default_problems(tmp))
        finally:
            shutil.rmtree(tmp)

    def test_precompact_registered_auto_only(self):
        groups = load(os.path.join(ROOT, "plugins", "orchestrator", "hooks", "hooks.json"))["hooks"]["PreCompact"]
        self.assertEqual([g.get("matcher") for g in groups], ["auto"])

    def test_manifest_entries_match_table(self):
        problems = table_problems(ROOT, EXPECTED_ENTRIES)
        self.assertEqual(problems, [])

    def test_table_check_catches_wrong_mode(self):
        self.assertTrue(self.mutated(lambda h: h.__setitem__("args", [GATE, "marked", SEAM_SCRIPT]),
                                     "orchestrator", "PostToolUse", SEAM_SCRIPT))

    def test_table_check_catches_ungated(self):
        def ungate(h):
            h["command"] = "python3"
            h["args"] = [SEAM_SCRIPT]
        self.assertTrue(self.mutated(ungate, "orchestrator", "PostToolUse", SEAM_SCRIPT))

    def test_table_check_catches_timeout_change(self):
        self.assertTrue(self.mutated(lambda h: h.__setitem__("timeout", 99), "orchestrator", "SessionStart",
                                     "${CLAUDE_PLUGIN_ROOT}/hooks/session_start.py"))

    def test_table_check_catches_async_dispatcher(self):
        self.assertTrue(self.mutated(lambda h: h.__setitem__("async", True), "orchestrator", "SessionStart",
                                     "${CLAUDE_PLUGIN_ROOT}/hooks/session_start.py"))

    def test_table_check_catches_an_unlisted_entry(self):
        def extra(hooks):
            hooks["Stop"][0]["hooks"].append({"type": "command", "command": "python3", "args": ["x.py"]})
        self.assertTrue(self.mutated_hooks(extra, "orchestrator"))

    def test_every_registered_script_exists(self):
        for name, event, _matcher, hook in iter_entries(ROOT):
            if hook["args"][-1] == "block":  # the PreCompact hold runs no script
                continue
            script = hook["args"][-1].replace("${CLAUDE_PLUGIN_ROOT}", os.path.join(ROOT, "plugins", name))
            self.assertTrue(os.path.isfile(script), "%s %s: %s" % (name, event, script))
            if hook["command"] == "sh":
                self.assertTrue(os.path.isfile(hook["args"][0].replace(
                    "${CLAUDE_PLUGIN_ROOT}", os.path.join(ROOT, "plugins", name))))

    def mutated_hooks(self, change, plugin):
        """Table problems after `change(hooks)` ran over a copy of one plugin's manifest."""
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(ROOT, "plugins"), os.path.join(tmp, "plugins"),
                            ignore=shutil.ignore_patterns("tests", "skills", "docs", "bin", "lib"))
            path = os.path.join(tmp, "plugins", plugin, "hooks", "hooks.json")
            data = load(path)
            change(data["hooks"])
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            return table_problems(tmp, EXPECTED_ENTRIES)
        finally:
            shutil.rmtree(tmp)

    def mutated(self, change, plugin, event, script):
        def apply(hooks):
            for group in hooks[event]:
                for hook in group["hooks"]:
                    if hook["args"][-1] == script:
                        change(hook)
        return self.mutated_hooks(apply, plugin)

    def test_thresholds_single_place(self):
        hits = literal_hits(ROOT)
        core = os.path.join("plugins", "orchestrator", ".claude-plugin", "plugin.json")
        self.assertIn(core, hits, "positive control: the core manifest must hold the defaults")
        self.assertEqual([h for h in hits if h != core], [], "threshold literal outside userConfig")

    def test_changelog_is_skipped_by_the_threshold_scan(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "CHANGELOG.md"), "w", encoding="utf-8") as fh:
                fh.write("- raise the warning to %s tokens\n" % SOFT)
            with open(os.path.join(tmp, "NOTES.md"), "w", encoding="utf-8") as fh:
                fh.write("- raise the warning to %s tokens\n" % SOFT)
            self.assertEqual(literal_hits(tmp), ["NOTES.md"], "control: another file is still caught")
        finally:
            shutil.rmtree(tmp)

    def test_thresholds_check_fails_on_planted_literal(self):
        tmp = tempfile.mkdtemp()
        try:
            copy = os.path.join(tmp, "repo")
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git"))
            skill = os.path.join(copy, "plugins", "orchestrator", "skills", "planted")
            os.makedirs(skill)
            with open(os.path.join(skill, "SKILL.md"), "w", encoding="utf-8") as fh:
                fh.write("warn at %s tokens\n" % SOFT)
            self.assertIn(os.path.join("plugins", "orchestrator", "skills", "planted", "SKILL.md"), literal_hits(copy))
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()

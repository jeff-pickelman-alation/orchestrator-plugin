"""Tests for orchlib.pluginupdate and the `->` line orch-boot, orch-inbox list and orch-check-in print on a mismatch.

The bin tests copy bin/ and lib/ into a temp tree shaped like the plugin cache
(`<config>/plugins/cache/<marketplace>/orchestrator/<version>`), so the script's own location names the running
version. `CLAUDE_CONFIG_DIR` and `HOME` point into the temp dir: nothing here reads the real config.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CORE, "lib"))
from orchlib import pluginupdate

MARKET = "mkt"
KEY = "orchestrator@" + MARKET


def entry(version, scope="user"):
    return {"scope": scope, "version": version, "installPath": "/x/%s" % version}


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(os.path.join(self.cfg, "plugins"))
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=self.cfg)
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)

    def root(self, version="1.0.0", plugin="orchestrator"):
        path = os.path.join(self.cfg, "plugins", "cache", MARKET, plugin, version)
        os.makedirs(path, exist_ok=True)
        return path

    def install(self, plugins):
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": plugins}, fh)


class HelperTest(Tree):
    def line(self, root):
        return pluginupdate.notice(root, self.env)

    def test_mismatch_names_both_versions_and_the_reference(self):
        self.install({KEY: [entry("1.1.0")]})
        got = self.line(self.root("1.0.0"))
        self.assertTrue(got.startswith("-> "), got)
        self.assertIn("1.0.0", got)
        self.assertIn("1.1.0", got)
        self.assertIn("references/plugin-update.md", got)

    def test_match_is_silent(self):
        self.install({KEY: [entry("1.0.0")]})
        self.assertIsNone(self.line(self.root("1.0.0")))

    def test_not_a_cache_path_is_silent(self):
        self.install({KEY: [entry("1.1.0")]})
        self.assertIsNone(self.line(CORE))  # a dev checkout: .../plugins/orchestrator
        other = os.path.join(self.tmp, "elsewhere", MARKET, "orchestrator", "1.0.0")
        os.makedirs(other)
        self.assertIsNone(self.line(other))  # right shape, no `cache` folder above it

    def test_missing_file_is_silent(self):
        self.assertIsNone(self.line(self.root()))

    def test_malformed_json_is_silent(self):
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
            fh.write("{not json")
        self.assertIsNone(self.line(self.root()))

    def test_odd_shapes_are_silent(self):
        for data in ([], {"plugins": []}, {"plugins": {KEY: {}}}, {"plugins": {KEY: ["x"]}},
                     {"plugins": {KEY: [{"scope": "user", "version": 7}]}}, {"plugins": {KEY: [{"scope": "user"}]}}):
            with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w") as fh:
                json.dump(data, fh)
            self.assertIsNone(self.line(self.root()), data)

    def test_no_entry_for_the_plugin_is_silent(self):
        self.install({"other@" + MARKET: [entry("9.9.9")]})
        self.assertIsNone(self.line(self.root()))

    def test_entry_from_another_marketplace_is_silent(self):
        self.install({"orchestrator@elsewhere": [entry("9.9.9")]})
        self.assertIsNone(self.line(self.root()))

    def test_project_scope_only_is_silent(self):
        self.install({KEY: [entry("1.1.0", scope="project")]})
        self.assertIsNone(self.line(self.root()))

    def test_user_scope_wins_over_project_scope(self):
        self.install({KEY: [entry("2.0.0", scope="project"), entry("1.1.0")]})
        self.assertIn("1.1.0", self.line(self.root()))

    def test_never_raises(self):
        self.assertIsNone(pluginupdate.notice(None, self.env))
        self.assertIsNone(pluginupdate.notice(self.root(), {}))


class BinTest(Tree):
    """One subprocess test per printer: the line appears on a mismatch and not on a match."""

    def setUp(self):
        super().setUp()
        self.dir = os.path.join(self.tmp, "orch-records", "records")
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "roster"), "w") as fh:
            fh.write("")
        # The bins run from a cache layout, so their own data dir is the layout's: `orch-check-in` refuses a
        # `--data-dir` naming any other folder (pointer.own_data_dir).
        self.env.pop("CLAUDE_PLUGIN_DATA", None)
        self.data = os.path.join(self.cfg, "plugins", "data", "orchestrator-" + MARKET)
        os.makedirs(self.data)

    def cached(self, version):
        root = self.root(version)
        for sub in ("bin", "lib"):
            if os.path.isdir(os.path.join(root, sub)):
                continue
            shutil.copytree(os.path.join(CORE, sub), os.path.join(root, sub),
                            ignore=shutil.ignore_patterns("__pycache__"))
        return root

    def run_bin(self, version, script, *args):
        root = self.cached(version)
        return subprocess.run([sys.executable, os.path.join(root, "bin", script)] + list(args) + ["--dir", self.dir],
                              capture_output=True, text=True, env=self.env)

    def notice_lines(self, proc):
        return [l for l in proc.stdout.splitlines() if "is installed" in l]

    def check(self, script, *args):
        self.install({KEY: [entry("1.1.0")]})
        late = self.run_bin("1.0.0", script, *args)
        self.install({KEY: [entry("1.0.0")]})
        same = self.run_bin("1.0.0", script, *args)
        return late, same

    def assert_mismatch_only(self, late, same):
        lines = self.notice_lines(late)
        self.assertEqual(len(lines), 1, late.stdout + late.stderr)
        self.assertTrue(lines[0].startswith("-> plugin orchestrator 1.0.0 is running, 1.1.0 is installed"), lines)
        self.assertEqual(self.notice_lines(same), [], same.stdout)
        self.assertEqual(late.returncode, same.returncode)  # advisory: the exit code does not move

    def test_boot(self):
        late, same = self.check("orch-boot", "--name", "alpha-1a", "--live-seats", "0")
        self.assertEqual(late.returncode, 0, late.stderr)
        self.assert_mismatch_only(late, same)

    def test_inbox_list(self):
        late, same = self.check("orch-inbox", "list")
        self.assertEqual(late.returncode, 0, late.stderr)
        self.assert_mismatch_only(late, same)

    def test_check_in(self):
        late, same = self.check("orch-check-in", "--data-dir", self.data)
        self.assertIn(late.returncode, (0, 1), late.stdout)
        self.assert_mismatch_only(late, same)
        self.assertTrue(late.stdout.startswith("CHECK-IN"), late.stdout)
        self.assertTrue(late.stdout.rstrip().splitlines()[-1].startswith("-> plugin"), late.stdout)  # after the rows


if __name__ == "__main__":
    unittest.main()

"""Tests for `orchlib.migrations` (the global auto-compact setting the plugin used to write) and the `orch-migrate`
command."""
import builtins
import contextlib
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
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-migrate")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import migrations

IDENT = "autocompact-global"


class MigrationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg")
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.cfg)
        self.managed = os.path.join(self.tmp, "managed.json")
        self.env = {"CLAUDE_CONFIG_DIR": self.cfg, "HOME": self.tmp}

    def write(self, name, data):
        with open(os.path.join(self.cfg, name), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def settings(self):
        return os.path.join(self.cfg, "settings.json")

    def legacy(self):
        return os.path.join(self.cfg, ".claude.json")

    def pending(self, env=None):
        return migrations.pending(env or self.env, self.data, managed_path=self.managed)


class DetectionTests(MigrationCase):
    def test_user_settings_false_is_pending(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        self.assertEqual(migrations.autocompact_global(self.env), (self.settings(), False))
        self.assertEqual(self.pending(), [IDENT])

    def test_settings_key_decides_alone(self):
        self.write("settings.json", {"autoCompactEnabled": True})
        self.write(".claude.json", {"autoCompactEnabled": False})
        opened = []
        real = builtins.open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(builtins, "open", spy):
            self.assertEqual(migrations.autocompact_global(self.env), (self.settings(), True))
            self.assertEqual(self.pending(), [])
        self.assertIn(self.settings(), opened)
        self.assertNotIn(self.legacy(), opened)

    def test_legacy_false_pending_when_settings_silent(self):
        self.write("settings.json", {"theme": "auto"})
        self.write(".claude.json", {"autoCompactEnabled": False})
        self.assertEqual(migrations.autocompact_global(self.env), (self.legacy(), False))
        self.assertEqual(self.pending(), [IDENT])

    def test_nothing_set_is_not_pending(self):
        self.assertIsNone(migrations.autocompact_global(self.env))
        self.assertEqual(self.pending(), [])

    def test_legacy_true_is_not_pending(self):
        self.write(".claude.json", {"autoCompactEnabled": True})
        self.assertEqual(self.pending(), [])

    def test_a_non_boolean_value_is_not_a_value(self):
        self.write("settings.json", {"autoCompactEnabled": "false"})
        self.assertIsNone(migrations.autocompact_global(self.env))

    def test_managed_or_env_override_not_pending(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        self.assertEqual(self.pending(), [IDENT])  # control: the same files are pending without an override
        with open(self.managed, "w") as fh:
            json.dump({"autoCompactEnabled": True}, fh)
        self.assertEqual(self.pending(), [])
        os.remove(self.managed)
        self.assertEqual(self.pending(dict(self.env, DISABLE_AUTO_COMPACT="1")), [])
        self.assertEqual(self.pending(dict(self.env, DISABLE_COMPACT="true")), [])


class WordingTests(MigrationCase):
    def test_wording_names_the_path_found(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        line = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("autoCompactEnabled is set to false in %s" % self.settings(), line)
        self.assertIn("/orchestrator:orchestrator-setup", line)
        self.assertIn("only in orchestrator and seat sessions", line)
        self.assertNotIn("setup wrote", line)
        os.remove(self.settings())
        self.write(".claude.json", {"autoCompactEnabled": False})
        self.assertIn("in %s" % self.legacy(), migrations.notice(self.env, self.data, managed_path=self.managed))

    def test_no_notice_when_nothing_is_pending(self):
        self.assertIsNone(migrations.notice(self.env, self.data, managed_path=self.managed))


class OneReadTests(MigrationCase):
    """The global config is rewritten by Claude Code while a session starts: a second read can find it unreadable."""

    def test_notice_reads_the_global_config_once(self):
        with mock.patch.object(migrations, "autocompact_global", side_effect=[(self.settings(), False), None]) as spy:
            line = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertEqual(spy.call_count, 1)
        self.assertIn("in %s" % self.settings(), line)

    def test_orch_migrate_keep_reads_the_global_config_once(self):
        loader = importlib.machinery.SourceFileLoader("orch_migrate_cli", CLI)
        spec = importlib.util.spec_from_loader("orch_migrate_cli", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        out = io.StringIO()
        with mock.patch.object(migrations, "autocompact_global", side_effect=[(self.settings(), False), None]) as spy, \
                mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            rc = module.main(["keep", IDENT, "--data-dir", self.data])
        self.assertEqual((rc, out.getvalue().strip()), (0, "kept: %s" % IDENT))
        self.assertEqual(spy.call_count, 1)
        self.assertTrue(migrations.kept(self.data, IDENT))


class KeepTests(MigrationCase):
    def test_keep_silences(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        path = migrations.keep(self.data, IDENT, self.settings(), 1700000000)
        self.assertEqual(path, os.path.join(self.data, "migrations", IDENT + ".keep"))
        with open(path) as fh:
            record = json.load(fh)
        self.assertEqual(record["path"], self.settings())
        self.assertIn("at", record)
        self.assertEqual(self.pending(), [])
        self.assertIsNone(migrations.notice(self.env, self.data, managed_path=self.managed))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_unkeep_restores(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        migrations.keep(self.data, IDENT, self.settings(), 1700000000)
        self.assertTrue(migrations.unkeep(self.data, IDENT))
        self.assertEqual(self.pending(), [IDENT])
        self.assertFalse(migrations.unkeep(self.data, IDENT))  # nothing left to remove

    def test_keep_never_writes_through_a_link_at_a_temp_name(self):
        """The record is staged under an unpredictable name and never opened through a link: a link planted at the
        predictable name (`<record>.tmp.<pid>`) is left alone, and so is the file it points at."""
        path = migrations.keep_path(self.data, IDENT)
        os.makedirs(os.path.dirname(path), mode=0o700)
        target = os.path.join(self.tmp, "elsewhere")
        with open(target, "w") as fh:
            fh.write("untouched")
        planted = "%s.tmp.%d" % (path, os.getpid())
        os.symlink(target, planted)
        self.assertEqual(migrations.keep(self.data, IDENT, self.settings(), 1700000000), path)
        with open(target) as fh:
            self.assertEqual(fh.read(), "untouched")
        self.assertTrue(os.path.islink(planted))
        self.assertFalse(os.path.islink(path))
        with open(path) as fh:
            self.assertEqual(json.load(fh)["path"], self.settings())  # control: the record itself was written

    def test_unknown_ident_is_refused(self):
        with self.assertRaises(ValueError):
            migrations.keep(self.data, "nonsense", "x", 0)
        with self.assertRaises(ValueError):
            migrations.unkeep(self.data, "../escape")


class CliTests(MigrationCase):
    def run_cli(self, *args, env=None):
        full = {"PATH": os.environ["PATH"], "HOME": self.tmp, "CLAUDE_CONFIG_DIR": self.cfg}
        full.update(env or {})
        return subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, env=full, timeout=30)

    def test_list_keep_unkeep_roundtrip(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        proc = self.run_cli("list", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout), (0, "%s: pending\n" % IDENT))
        proc = self.run_cli("keep", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "kept: %s" % IDENT))
        self.assertEqual(self.run_cli("list", IDENT, "--data-dir", self.data).stdout, "%s: kept\n" % IDENT)
        proc = self.run_cli("unkeep", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "unkept: %s" % IDENT))
        self.assertEqual(self.run_cli("list", IDENT, "--data-dir", self.data).stdout, "%s: pending\n" % IDENT)

    def test_list_when_resolved(self):
        proc = self.run_cli("list", "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout), (0, "".join("%s: clear\n" % i for i in migrations.IDENTS)))

    def test_keep_when_not_pending_writes_nothing(self):
        proc = self.run_cli("keep", IDENT, "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "not pending: %s" % IDENT))
        self.assertFalse(os.path.exists(os.path.join(self.data, "migrations")))

    def test_bad_input_is_one_line_exit_2(self):
        for args in (["keep", "nonsense", "--data-dir", self.data], ["keep"], ["bogus"], [], ["list", "--nope"]):
            proc = self.run_cli(*args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, (args, proc.stderr))
            self.assertNotIn("Traceback", proc.stderr)

    def test_keep_with_a_file_where_the_folder_belongs_is_one_line_exit_2(self):
        os.makedirs(self.data)
        open(os.path.join(self.data, "migrations"), "w").close()
        self.write("settings.json", {"autoCompactEnabled": False})
        proc = self.run_cli("keep", IDENT, "--data-dir", self.data)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        # control: the same data dir with the file gone keeps fine
        os.remove(os.path.join(self.data, "migrations"))
        self.assertEqual(self.run_cli("keep", IDENT, "--data-dir", self.data).returncode, 0)

    def test_unkeep_that_cannot_remove_the_record_is_one_line_exit_2(self):
        self.write("settings.json", {"autoCompactEnabled": False})
        migrations.keep(self.data, IDENT, self.settings(), 0)
        folder = os.path.join(self.data, "migrations")
        os.chmod(folder, 0o500)
        self.addCleanup(os.chmod, folder, 0o700)
        if os.access(folder, os.W_OK):
            self.skipTest("this user can write a read-only folder (root)")
        proc = self.run_cli("unkeep", IDENT, "--data-dir", self.data)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_a_failed_keep_leaves_no_temp_file(self):
        os.makedirs(os.path.join(self.data, "migrations"))
        with mock.patch("orchlib.migrations.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                migrations.keep(self.data, IDENT, "x", 0)
        self.assertEqual(os.listdir(os.path.join(self.data, "migrations")), [])

    def test_keep_of_an_allow_group_writes_a_record_even_when_nothing_is_pending(self):
        proc = self.run_cli("keep", "allow-rules-general", "--data-dir", self.data)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "kept: allow-rules-general"))
        self.assertEqual(self.run_cli("list", "allow-rules-general", "--data-dir", self.data).stdout,
                         "allow-rules-general: kept\n")

    def test_no_data_dir_is_exit_2(self):
        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()


PLUGIN_V1 = ["Bash(orch-boot *)", "Bash(orc-boot *)", "Bash(orch-mark *)", "Bash(orc-mark *)"]
V2_RULE = "Bash(orch-roster *)"


class AllowNoticeCase(MigrationCase):
    """The allow-rules groups. A fixed history is patched into the one HISTORY dict that every allowrules default
    already points at, so these tests do not move with each shipped list; each "no notice" test has its positive control under the same patch."""

    def setUp(self):
        super().setUp()
        from orchlib import allowrules
        self.allowrules = allowrules
        history = {"plugin": [(1, list(PLUGIN_V1)), (2, PLUGIN_V1 + [V2_RULE])],
                   "general": [(1, ["Bash(gh pr view *)"])]}
        patcher = mock.patch.dict(allowrules.HISTORY, history, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def allow(self, rules, **extra):
        data = {"permissions": {"allow": rules}}
        data.update(extra)
        self.write("settings.json", data)

    def groups(self, env=None):
        return migrations.allow_groups(env or self.env, self.data)[1]

    def other_env(self):
        cfg = os.path.join(self.tmp, "cfg2")
        os.makedirs(cfg, exist_ok=True)
        return {"CLAUDE_CONFIG_DIR": cfg, "HOME": self.tmp}


class ShippedPluginListTests(MigrationCase):
    """Against the shipped history, unpatched: a person who accepted the v2 plugin list holds `Bash(orch-boot *)` and
    the two hook-sync rules, which v3 drops because they would take the address or forge a hook payload with no
    prompt. The session-start notice must tell them to re-run, and a re-run must remove those rules."""

    def setUp(self):
        super().setUp()
        from orchlib import allowrules
        self.allowrules = allowrules
        self.v2 = allowrules._plugin_rules(allowrules._PLUGIN_V2_SAFE)
        self.dropped = ["Bash(orch-boot *)", "Bash(orc-boot *)", "Bash(orch-inbox waiting *)",
                        "Bash(orc-inbox waiting *)", "Bash(orch-questions hook-sync *)", "Bash(orc-questions hook-sync *)",
                        "Bash(orch-roster *)", "Bash(orc-roster *)"]
        self.added = (["Bash(%s-inbox waiting %s *)" % (p, w) for w in ("on", "off", "list") for p in ("orch", "orc")]
                      + ["Bash(%s-roster %s *)" % (p, w) for w in ("show", "check", "find") for p in ("orch", "orc")])

    def test_v2_holds_the_rules_v3_drops(self):
        for rule in self.dropped:
            self.assertIn(rule, self.v2)
            self.assertNotIn(rule, self.allowrules.rules("plugin"))

    def test_an_acceptor_of_v2_is_told_to_rerun_and_a_rerun_removes_the_dropped_rules(self):
        self.write("settings.json", {"permissions": {"allow": list(self.v2)}})
        st = self.allowrules.status(self.v2, "plugin")
        self.assertEqual(sorted(st["missing"]), sorted(self.added))
        self.assertEqual(sorted(st["stale"]), sorted(self.dropped))
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (12, 8)})
        text = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("the plugin's commands (12 to add, 8 to remove)", text)
        self.assertIn("/orc-settings", text)
        merged, _added, removed = self.allowrules.merge(list(self.v2), "plugin")
        for rule in self.dropped:
            self.assertIn(rule, removed)
            self.assertNotIn(rule, merged)
        # control: the re-run's result silences the notice, and an ask entry v4 wrote brings it back until removed
        self.write("settings.json", {"permissions": {"allow": merged}})
        self.assertNotIn("allow-rules-plugin", migrations.allow_groups(self.env, self.data)[1])
        self.write("settings.json", {"permissions": {"allow": merged, "ask": ["Bash(orch-roster me *)"]}})
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (0, 1)})

    def test_the_general_label_names_the_gh_reads_while_it_removes_them(self):
        self.write("settings.json", {"permissions": {"allow": ["Bash(gh pr view:*)"]}})
        text = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("the read-only Paradev list and its dropped gh reads (10 to add, 1 to remove)", text)
        # control: with no gh rule left the label is the list's own
        self.write("settings.json", {"permissions": {"allow": ["Bash(paradev snapshot *)"]}})
        text = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("the read-only Paradev list (9 to add)", text)

    def test_ask_entries_left_with_no_allow_rule_of_their_group_are_told(self):
        # the person removed the group's allow rules by hand; the ask entries still prompt a bypassed session
        self.write("settings.json", {"permissions": {"allow": ["Bash(ls)"], "ask": ["Bash(orch-roster me *)",
                                                                                   "Bash(gh pr view */*/*)"]}})
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1],
                         {"allow-rules-plugin": (0, 1), "allow-rules-general": (0, 1)})
        # control: with no ask entry, a group none of whose allow rules is held stays quiet
        self.write("settings.json", {"permissions": {"allow": ["Bash(ls)"], "ask": ["Bash(npm publish *)"]}})
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {})
        # the person deleted the whole allow list: the ask entries are told all the same
        self.write("settings.json", {"permissions": {"ask": ["Bash(orch-roster me *)"]}})
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (0, 1)})
        # a pruned group holding old ask entries counts only the removals, which is all its re-run makes
        v4_ask = self.allowrules._of(self.allowrules.HISTORY["plugin"][3], "ask")
        self.write("settings.json", {"permissions": {"allow": ["Bash(orch-inbox list *)"], "ask": v4_ask}})
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (0, 22)})
        migrations.keep(self.data, "allow-rules-plugin", self.settings(), 0, latest=4)  # declined at v4
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (0, 22)})
        # control: an allow that is not a list leaves the file unread
        self.write("settings.json", {"permissions": {"allow": "Bash(ls)", "ask": ["Bash(orch-roster me *)"]}})
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {})

    def test_a_decline_recorded_at_v3_still_shows_the_whole_roster_rule_v4_dropped(self):
        v3 = self.allowrules._plugin_rules(self.allowrules._PLUGIN_V3_SAFE)
        self.write("settings.json", {"permissions": {"allow": v3}})
        migrations.keep(self.data, "allow-rules-plugin", self.settings(), 0, latest=3)
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (0, 2)})
        migrations.keep(self.data, "allow-rules-plugin", self.settings(), 0, latest=4)  # control: a decline at v4
        self.assertNotIn("allow-rules-plugin", migrations.allow_groups(self.env, self.data)[1])

    def test_a_decline_recorded_at_v2_still_shows_the_rules_v3_dropped(self):
        """A person who answered no at v2 keeps the v2 rules; v3 dropping `boot` and the hook-syncs is a newer drop,
        so the notice comes back with only the removals."""
        self.write("settings.json", {"permissions": {"allow": list(self.v2)}})
        migrations.keep(self.data, "allow-rules-plugin", self.settings(), 0, latest=2)
        self.assertEqual(migrations.allow_groups(self.env, self.data)[1], {"allow-rules-plugin": (0, 8)})
        # control: a decline that already covers v4 stays silent
        migrations.keep(self.data, "allow-rules-plugin", self.settings(), 0, latest=4)
        self.assertNotIn("allow-rules-plugin", migrations.allow_groups(self.env, self.data)[1])


class AllowGroupTests(AllowNoticeCase):
    def test_accepted_group_missing_a_rule_is_pending(self):
        self.allow(PLUGIN_V1)
        self.assertEqual(self.groups(), {"allow-rules-plugin": (1, 0)})
        self.assertIn("allow-rules-plugin", migrations.pending(self.env, self.data, managed_path=self.managed))

    def test_a_group_that_is_complete_is_not_pending(self):
        self.allow(PLUGIN_V1 + [V2_RULE])
        self.assertEqual(self.groups(), {})

    def test_a_group_never_accepted_is_not_pending(self):
        self.allow(["Bash(ls *)"])
        self.assertEqual(self.groups(), {})
        self.allow(PLUGIN_V1)  # control: the same patch with an accepted group does fire
        self.assertEqual(len(self.groups()), 1)

    def test_a_stale_rule_alone_is_pending(self):
        self.allowrules.HISTORY["plugin"] = [(1, PLUGIN_V1 + ["Bash(orch-old *)"]), (2, PLUGIN_V1)]
        self.allow(PLUGIN_V1 + ["Bash(orch-old *)"])
        self.assertEqual(self.groups(), {"allow-rules-plugin": (0, 1)})

    def ask_history(self):
        """A general group whose v2 adds an ask rule, and whose v3 drops it again (3-tuples carry the ask list)."""
        self.allowrules.HISTORY["general"] = [(1, ["Bash(gh pr view *)"]),
                                              (2, ["Bash(gh pr view *)"], ["Bash(gh pr view */*/*)"]),
                                              (3, ["Bash(gh pr view *)"], [])]

    def test_a_missing_ask_rule_counts_as_missing_and_a_rerun_silences_it(self):
        self.ask_history()
        del self.allowrules.HISTORY["general"][2]
        self.allow(["Bash(gh pr view *)"])
        self.assertEqual(self.groups(), {"allow-rules-general": (1, 0)})
        self.write("settings.json", {"permissions": {"allow": ["Bash(gh pr view *)"], "ask": ["Bash(gh pr view */*/*)"]}})
        self.assertEqual(self.groups(), {})

    def test_an_ask_entry_a_newer_list_dropped_counts_as_stale(self):
        self.ask_history()
        self.write("settings.json", {"permissions": {"allow": ["Bash(gh pr view *)"], "ask": ["Bash(gh pr view */*/*)"]}})
        self.assertEqual(self.groups(), {"allow-rules-general": (0, 1)})

    def test_a_decline_stays_silent_for_a_missing_ask_rule_but_not_for_a_dropped_one(self):
        self.ask_history()
        self.allowrules.HISTORY["general"] = self.allowrules.HISTORY["general"][:2]
        self.allow(["Bash(gh pr view *)"])
        migrations.keep_ident(self.env, self.data, "allow-rules-general", 0, managed_path=self.managed)  # declined at v2
        self.assertEqual(self.groups(), {})
        self.ask_history()  # v3 drops the ask rule the person holds
        self.write("settings.json", {"permissions": {"allow": ["Bash(gh pr view *)"], "ask": ["Bash(gh pr view */*/*)"]}})
        self.assertEqual(self.groups(), {"allow-rules-general": (0, 1)})

    def test_a_decline_after_a_drop_is_not_undone_by_a_release_that_only_adds(self):
        self.allowrules.HISTORY["plugin"] = [(1, PLUGIN_V1 + ["Bash(orch-old *)"]), (2, PLUGIN_V1)]
        self.allow(PLUGIN_V1 + ["Bash(orch-old *)"])
        migrations.keep_ident(self.env, self.data, "allow-rules-plugin", 0, managed_path=self.managed)  # declined at v2
        self.allowrules.HISTORY["plugin"].append((3, PLUGIN_V1 + [V2_RULE]))  # v3 only adds
        self.assertEqual(self.groups(), {})
        self.allowrules.HISTORY["plugin"].append((4, PLUGIN_V1))  # v4 drops V2_RULE
        self.allow(PLUGIN_V1 + ["Bash(orch-old *)", V2_RULE])
        self.assertEqual(self.groups(), {"allow-rules-plugin": (0, 1)})

    def test_an_ask_list_of_the_wrong_shape_holds_no_protection(self):
        self.ask_history()
        del self.allowrules.HISTORY["general"][2]
        self.write("settings.json", {"permissions": {"allow": ["Bash(gh pr view *)"], "ask": "x"}})
        self.assertEqual(self.groups(), {"allow-rules-general": (1, 0)})

    def test_odd_settings_shapes_are_no_groups(self):
        self.allow(PLUGIN_V1)
        self.assertEqual(len(self.groups()), 1)  # control
        for data in ({"permissions": []}, {"permissions": {"allow": "x"}}, {"permissions": {}}, []):
            self.write("settings.json", data)
            self.assertEqual(self.groups(), {}, data)
        self.allow([7, None, {}, ["Bash(orch-boot *)"]])
        self.assertEqual(self.groups(), {})
        with open(self.settings(), "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.groups(), {})
        os.remove(self.settings())
        self.assertEqual(self.groups(), {})

    def test_a_decline_silences_and_unkeep_restores(self):
        self.allow(PLUGIN_V1)
        migrations.keep_ident(self.env, self.data, "allow-rules-plugin", 1700000000)
        self.assertEqual(self.groups(), {})
        self.assertEqual(migrations.ident_state(self.env, self.data, "allow-rules-plugin"), "kept")
        self.assertTrue(migrations.unkeep(self.data, "allow-rules-plugin", self.settings()))
        self.assertEqual(len(self.groups()), 1)

    def test_a_decline_is_written_even_when_nothing_is_pending(self):
        """One hand-written rule reads as accepted once a later list extends it: the decline must already be on disk."""
        self.allowrules.HISTORY["general"] = [(1, ["Bash(gh pr view *)"])]
        self.allow([])
        self.assertEqual(migrations.keep_ident(self.env, self.data, "allow-rules-general", 0), "kept: allow-rules-general")
        self.allowrules.HISTORY["general"] = [(1, ["Bash(gh pr view *)"]), (2, ["Bash(gh pr view *)", "Bash(gh pr list *)"])]
        self.allow(["Bash(gh pr view:*)"])  # a stray hand-written rule
        self.assertEqual(self.groups(), {})
        os.remove(migrations.keep_path(self.data, "allow-rules-general", self.settings()))  # control
        self.assertEqual(self.groups(), {"allow-rules-general": (1, 0)})

    def test_a_decline_covers_later_additions_but_not_a_later_removal(self):
        self.allowrules.HISTORY["plugin"] = [(1, PLUGIN_V1 + ["Bash(orch-old *)"])]
        self.allow(PLUGIN_V1 + ["Bash(orch-old *)"][:0])
        migrations.keep_ident(self.env, self.data, "allow-rules-plugin", 0)
        with open(migrations.keep_path(self.data, "allow-rules-plugin", self.settings())) as fh:
            self.assertEqual(json.load(fh)["latest"], 1)
        self.allowrules.HISTORY["plugin"].append((2, PLUGIN_V1 + [V2_RULE]))  # adds only
        self.assertEqual(self.groups(), {})
        self.allowrules.HISTORY["plugin"].append((3, PLUGIN_V1))  # drops orch-old, which the person holds
        self.allow(PLUGIN_V1 + ["Bash(orch-old *)"])
        self.assertEqual(self.groups(), {"allow-rules-plugin": (0, 1)})
        migrations.keep_ident(self.env, self.data, "allow-rules-plugin", 0)  # declined again at v3
        self.assertEqual(self.groups(), {})

    def test_a_decline_whose_record_is_unreadable_stays_silent(self):
        self.allow(PLUGIN_V1)
        path = migrations.keep(self.data, "allow-rules-plugin", self.settings(), 0)
        with open(path, "w") as fh:
            fh.write("not json")
        self.assertEqual(self.groups(), {})

    def test_a_decline_is_per_settings_file_in_a_shared_data_dir(self):
        other = self.other_env()
        self.allow(PLUGIN_V1)
        with open(os.path.join(other["CLAUDE_CONFIG_DIR"], "settings.json"), "w") as fh:
            json.dump({"permissions": {"allow": PLUGIN_V1}}, fh)
        migrations.keep_ident(self.env, self.data, "allow-rules-plugin", 0)
        self.assertEqual(self.groups(), {})
        self.assertEqual(len(self.groups(other)), 1)
        migrations.keep_ident(other, self.data, "allow-rules-plugin", 0)
        self.assertTrue(migrations.unkeep(self.data, "allow-rules-plugin", self.settings()))
        self.assertEqual(len(self.groups()), 1)  # un-declining one leaves the other declined
        self.assertEqual(self.groups(other), {})

    def test_autocompact_keep_still_writes_nothing_when_not_pending(self):
        self.assertEqual(migrations.keep_ident(self.env, self.data, IDENT, 0, managed_path=self.managed),
                         "not pending: %s" % IDENT)
        self.assertFalse(os.path.exists(os.path.join(self.data, "migrations")))

    def test_an_allow_record_needs_its_settings_file(self):
        with self.assertRaises(ValueError):
            migrations.keep_path(self.data, "allow-rules-plugin")


class AllowNoticeTests(AllowNoticeCase):
    def test_notice_names_the_command_the_group_and_counts_but_no_rule(self):
        self.allow(PLUGIN_V1)
        line = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("/orc-settings", line)
        self.assertIn("the plugin's commands (1 to add)", line)
        self.assertIn(self.settings(), line)
        self.assertNotIn("Bash(", line)
        self.assertNotIn("\n", line)

    def test_no_notice_when_complete_or_declined(self):
        self.allow(PLUGIN_V1)
        self.assertIsNotNone(migrations.notice(self.env, self.data, managed_path=self.managed))  # control
        migrations.keep_ident(self.env, self.data, "allow-rules-plugin", 0)
        self.assertIsNone(migrations.notice(self.env, self.data, managed_path=self.managed))

    def test_both_notices_are_two_lines_and_each_survives_the_other_failing(self):
        self.allow(PLUGIN_V1, autoCompactEnabled=False)
        both = migrations.notice(self.env, self.data, managed_path=self.managed, lead="-> ")
        lines = both.split("\n")
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(l.startswith("-> ") for l in lines))
        with mock.patch.object(migrations, "allow_groups", side_effect=RuntimeError("boom")):
            only = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("auto-compact", only)
        with mock.patch.object(migrations, "pending_found", side_effect=RuntimeError("boom")):
            only = migrations.notice(self.env, self.data, managed_path=self.managed)
        self.assertIn("/orc-settings", only)

    def test_cli_list_keep_unkeep_for_an_allow_group(self):
        self.allow(PLUGIN_V1)
        args = ("--data-dir", self.data)
        ident = "allow-rules-plugin"
        loader = importlib.machinery.SourceFileLoader("orch_migrate_cli2", CLI)
        spec = importlib.util.spec_from_loader("orch_migrate_cli2", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)

        def run(*argv):
            out = io.StringIO()
            with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
                rc = module.main(list(argv))
            return rc, out.getvalue().strip()

        self.assertEqual(run("list", ident, *args), (0, "%s: pending" % ident))
        self.assertEqual(run("keep", ident, *args), (0, "kept: %s" % ident))
        self.assertEqual(run("list", ident, *args), (0, "%s: kept" % ident))
        self.assertEqual(run("unkeep", ident, *args), (0, "unkept: %s" % ident))
        self.assertEqual(run("list", ident, *args), (0, "%s: pending" % ident))

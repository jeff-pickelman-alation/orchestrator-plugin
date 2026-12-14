"""Tests for `orch-cache-ttl` (orchlib.cachettl, settingsmerge.plan_cache_ttl, settingsmerge.plan_local_settings_ignore and add_exclude_line).

Every test works in temp folders with an isolated git config and a temp Claude config dir.
"""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-cache-ttl")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

import gitfix
from orchlib import address, cachettl, roster, settingsmerge as sm

REL = sm.LOCAL_SETTINGS_REL


def read_json(folder):
    with open(os.path.join(folder, REL), encoding="utf-8") as fh:
        return json.load(fh)


def write_json(folder, data):
    os.makedirs(os.path.join(folder, ".claude"), exist_ok=True)
    with open(os.path.join(folder, REL), "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def entry(message_id, request_id, w5, w1, read=0, stamp="2026-12-14T10:00:00.000Z", kind="assistant"):
    return json.dumps({"type": kind, "requestId": request_id, "timestamp": stamp, "message": {
        "id": message_id, "usage": {"cache_read_input_tokens": read, "cache_creation": {
            "ephemeral_5m_input_tokens": w5, "ephemeral_1h_input_tokens": w1}}}})


class PlanTests(unittest.TestCase):
    def plan(self, old, main, sub):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            if old is not None:
                write_json(folder, old)
            (_p, before, after), = sm.plan_cache_ttl(folder, main, sub)
            return before, after

    def test_1h_sets_the_three_keys_and_keeps_unknown_ones(self):
        _, after = self.plan({"theme": "dark", "idleCompaction": True}, "1h", "1h")
        self.assertEqual(json.loads(after), {"theme": "dark", "idleCompaction": False, "promptCacheTtl": "1h",
                                             "subagentPromptCacheTtl": "1h"})

    def test_5m_removes_only_the_keys_it_owns(self):
        _, after = self.plan({"theme": "dark", "promptCacheTtl": "1h", "subagentPromptCacheTtl": "1h",
                              "idleCompaction": False}, "5m", "5m")
        self.assertEqual(json.loads(after), {"theme": "dark"})

    def test_the_buckets_are_independent(self):
        _, after = self.plan(None, "1h", "5m")
        self.assertEqual(json.loads(after), {"promptCacheTtl": "1h", "idleCompaction": False})
        _, after = self.plan(None, "5m", "1h")
        self.assertEqual(json.loads(after), {"subagentPromptCacheTtl": "1h"})

    def test_5m_on_a_missing_file_changes_nothing(self):
        before, after = self.plan(None, "5m", "5m")
        self.assertEqual((before, after), (None, None))

    def test_a_second_1h_changes_nothing(self):
        old = {"promptCacheTtl": "1h", "subagentPromptCacheTtl": "1h", "idleCompaction": False}
        before, after = self.plan(old, "1h", "1h")
        self.assertEqual(before, after)

    def test_a_file_that_is_not_json_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, ".claude"))
            with open(os.path.join(folder, REL), "w") as fh:
                fh.write("{nope")
            with self.assertRaises(sm.Refused):
                sm.plan_cache_ttl(folder, "1h", "1h")


class SetTests(gitfix.GitCase):
    def worktree(self, ignore=None):
        path = self.repo()
        if ignore:
            with open(os.path.join(path, ".gitignore"), "w") as fh:
                fh.write(ignore)
            gitfix.git(path, "add", ".gitignore")
            gitfix.git(path, "commit", "-m", "ignore")
        return path

    def status(self, path):
        return gitfix.git(path, "status", "--porcelain").stdout

    def test_set_1h_in_a_repo_that_ignores_the_file_leaves_status_clean(self):
        path = self.worktree(".claude/\n")
        cachettl.set_ttl(os.environ, path, "1h")
        self.assertEqual(read_json(path)["promptCacheTtl"], "1h")
        self.assertEqual(self.status(path), "")
        self.assertIsNone(sm.plan_local_settings_ignore(path))

    def test_set_1h_in_a_repo_that_does_not_ignore_it_adds_one_exclude_line_and_leaves_status_clean(self):
        path = self.worktree()
        cachettl.set_ttl(os.environ, path, "1h")
        self.assertEqual(self.status(path), "")
        exclude = os.path.join(path, ".git", "info", "exclude")
        with open(exclude) as fh:
            self.assertEqual(fh.read().count("/.claude/settings.local.json"), 1)
        cachettl.set_ttl(os.environ, path, "5m")
        cachettl.set_ttl(os.environ, path, "1h")
        with open(exclude) as fh:
            self.assertEqual(fh.read().count("/.claude/settings.local.json"), 1)
        self.assertEqual(self.status(path), "")
        self.assertEqual(sorted(os.listdir(os.path.join(path, ".claude"))), ["settings.local.json"])  # no backup beside it

    def test_control_without_the_exclude_line_status_is_dirty(self):
        path = self.worktree()
        write_json(path, {"promptCacheTtl": "1h"})
        self.assertIn(".claude/", self.status(path))

    def test_a_subfolder_with_glob_characters_is_still_ignored(self):
        path = self.worktree()
        sub = os.path.join(path, "pkg[1]")
        os.makedirs(sub)
        cachettl.set_ttl(os.environ, sub, "1h")
        self.assertEqual(self.status(path), "")

    def test_a_rerun_repairs_the_exclude_line_a_failed_run_did_not_write(self):
        path = self.worktree()
        with mock.patch.object(sm, "add_exclude_line", side_effect=sm.WriteFailed("boom")):
            with self.assertRaises(sm.WriteFailed):
                cachettl.set_ttl(os.environ, path, "1h")
        self.assertIn(".claude/", self.status(path))  # the file is written and not ignored
        lines = cachettl.set_ttl(os.environ, path, "1h")
        self.assertTrue(lines[0].startswith("unchanged"))
        self.assertEqual(self.status(path), "")

    def test_a_5m_request_names_a_wider_file_that_still_sets_1h(self):
        path = self.worktree()
        os.makedirs(os.environ["CLAUDE_CONFIG_DIR"])
        with open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "settings.json"), "w") as fh:
            json.dump({"promptCacheTtl": "1h"}, fh)
        lines = cachettl.set_ttl(os.environ, path, "5m")
        self.assertEqual([ln for ln in lines if ln.startswith("note:")],
                         ["note: your user settings.json sets promptCacheTtl=1h, so the main bucket stays on 1h here"])
        self.assertFalse([ln for ln in cachettl.set_ttl(os.environ, path, "1h") if ln.startswith("note:")])

    def test_a_path_that_covers_every_project_is_refused(self):
        for broad in (os.environ["HOME"], os.path.dirname(os.environ["HOME"]), os.environ["CLAUDE_CONFIG_DIR"]):
            os.makedirs(broad, exist_ok=True)
            with self.assertRaises(address.BadInput):
                cachettl.set_ttl(os.environ, broad, "1h")
        self.assertFalse(os.path.exists(os.path.join(os.environ["HOME"], REL)))

    def test_a_non_utf8_exclude_file_is_a_write_failure_not_a_traceback(self):
        path = self.worktree()
        with open(os.path.join(path, ".git", "info", "exclude"), "wb") as fh:
            fh.write(b"\xe9\n")
        with self.assertRaises(sm.WriteFailed):
            cachettl.set_ttl(os.environ, path, "1h")

    def test_a_failed_write_leaves_the_exclude_file_alone(self):
        path = self.worktree()
        write_json(path, {"a": 1})
        exclude = os.path.join(path, ".git", "info", "exclude")
        with open(exclude) as fh:
            before = fh.read()
        with mock.patch.object(sm, "apply_edit", side_effect=sm.WriteFailed("boom")):
            with self.assertRaises(sm.WriteFailed):
                cachettl.set_ttl(os.environ, path, "1h")
        with open(exclude) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_linked_worktree_is_clean_too(self):
        path = self.worktree()
        other = os.path.join(self.tmp, "linked")
        gitfix.git(path, "worktree", "add", "-b", "side", other)
        cachettl.set_ttl(os.environ, other, "1h")
        self.assertEqual(self.status(other), "")

    def test_a_tracked_settings_file_is_refused_and_untouched(self):
        path = self.worktree()
        write_json(path, {"theme": "dark"})
        gitfix.git(path, "add", "-f", REL)
        gitfix.git(path, "commit", "-m", "track")
        with self.assertRaises(sm.Refused):
            cachettl.set_ttl(os.environ, path, "1h")
        self.assertEqual(read_json(path), {"theme": "dark"})

    def test_a_folder_that_is_not_a_repo_just_gets_the_file(self):
        folder = os.path.join(self.tmp, "plain")
        os.makedirs(folder)
        cachettl.set_ttl(os.environ, folder, "1h", "5m")
        self.assertEqual(read_json(folder), {"promptCacheTtl": "1h", "idleCompaction": False})

    def test_bad_values_and_folders_are_bad_input(self):
        path = self.worktree()
        for args in (("2h",), ("1h", "9m")):
            with self.assertRaises(address.BadInput):
                cachettl.set_ttl(os.environ, path, *args)
        with self.assertRaises(address.BadInput):
            cachettl.set_ttl(os.environ, os.path.join(self.tmp, "absent"), "1h")
        with self.assertRaises(address.BadInput):
            cachettl.set_ttl(os.environ, path, "1h", None, self.tmp, None)  # --dir without --seat

    def test_the_roster_row_records_the_value_and_a_missing_seat_writes_nothing(self):
        path = self.worktree()
        records = os.path.join(self.tmp, "records")
        os.makedirs(records)
        with open(os.path.join(records, "roster"), "w") as fh:
            fh.write("seat name=a from=a\n")
        with self.assertRaises(roster.EditRefused):
            cachettl.set_ttl(os.environ, path, "1h", None, records, "ghost")
        self.assertFalse(os.path.exists(os.path.join(path, REL)))
        cachettl.set_ttl(os.environ, path, "1h", "5m", records, "a")
        self.assertEqual(roster.read(records).seat("a")["cache-ttl"], "1h,subagents=5m")
        cachettl.set_ttl(os.environ, path, "5m", None, records, "a")
        self.assertEqual(roster.read(records).seat("a")["cache-ttl"], "5m")


class CheckTests(gitfix.GitCase):
    def transcript(self, folder, lines, subagent_lines=None, session="s1"):
        base = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", cachettl.project_dir_name(folder))
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, session + ".jsonl"), "w") as fh:
            fh.write("\n".join(lines) + "\n")
        if subagent_lines is not None:
            os.makedirs(os.path.join(base, session, "subagents"))
            with open(os.path.join(base, session, "subagents", "agent-a.jsonl"), "w") as fh:
                fh.write("\n".join(subagent_lines) + "\n")

    def folder(self):
        path = os.path.join(self.tmp, "seat")
        os.makedirs(path)
        return path

    def test_the_buckets_are_tallied_apart_and_a_streamed_message_counts_once(self):
        folder = self.folder()
        self.transcript(folder, [entry("m1", "r1", 0, 100), entry("m1", "r1", 0, 100, read=5), entry("m2", "r2", 0, 50),
                                 "not json", entry("m3", "r3", 7, 0, kind="user")],
                        [entry("s1", "q1", 40, 0)])
        lines, found = cachettl.check(os.environ, folder)
        self.assertTrue(found)
        text = "\n".join(lines)
        self.assertIn("main: requests=2 write_5m=0 write_1h=150 read=0 (1h only)", text)
        self.assertIn("subagents (1 files): requests=1 write_5m=40 write_1h=0 read=0 (5m only)", text)

    def test_a_mixed_bucket_and_an_override_show_as_5m_writes(self):
        folder = self.folder()
        self.transcript(folder, [entry("m1", "r1", 25, 75)])
        text = "\n".join(cachettl.check(os.environ, folder)[0])
        self.assertIn("mixed: 75% of write tokens are 1h", text)

    def test_lines_with_neither_id_are_each_counted(self):
        folder = self.folder()
        self.transcript(folder, [entry(None, None, 5, 0), entry(None, None, 7, 0)])
        self.assertIn("main: requests=2 write_5m=12", "\n".join(cachettl.check(os.environ, folder)[0]))

    def test_a_bucket_with_split_and_unsplit_writes_says_so(self):
        folder = self.folder()
        line = json.dumps({"type": "assistant", "requestId": "r", "timestamp": "2026-12-14T10:00:00Z", "message": {
            "id": "m", "usage": {"cache_creation_input_tokens": 500}}})
        self.transcript(folder, [line, entry("m2", "r2", 0, 30)])
        self.assertIn("(1h only, plus 500 tokens of unknown TTL)", "\n".join(cachettl.check(os.environ, folder)[0]))

    def test_a_flat_total_without_the_split_is_shown_as_unsplit(self):
        folder = self.folder()
        line = json.dumps({"type": "assistant", "requestId": "r", "timestamp": "2026-12-14T10:00:00Z", "message": {
            "id": "m", "usage": {"cache_creation_input_tokens": 500}}})
        self.transcript(folder, [line])
        text = "\n".join(cachettl.check(os.environ, folder)[0])
        main = [ln for ln in text.splitlines() if ln.startswith("main:")][0]
        self.assertIn("unsplit=500", main)
        self.assertNotIn("(no cache writes)", main)

    def test_a_folder_whose_name_maps_to_the_same_dashes_is_not_tallied(self):
        folder = os.path.join(self.tmp, "a-b")
        other = os.path.join(self.tmp, "a", "b")
        os.makedirs(folder)
        os.makedirs(other)
        self.assertEqual(cachettl.project_dir_name(folder), cachettl.project_dir_name(other))
        self.transcript(folder, [json.dumps({"cwd": other}), entry("m", "r", 40, 0)])
        self.assertFalse(cachettl.check(os.environ, folder)[1])
        self.transcript(folder, [json.dumps({"cwd": folder}), entry("m", "r", 0, 9)], session="s2")
        self.assertIn("write_1h=9", "\n".join(cachettl.check(os.environ, folder)[0]))

    def test_a_long_folder_name_is_matched_by_its_first_200_characters(self):
        folder = os.path.join(self.tmp, "d" * 220)
        os.makedirs(folder)
        name = cachettl.project_dir_name(folder)
        base = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", name[:cachettl.MAX_NAME] + "-abc123")
        os.makedirs(base)
        with open(os.path.join(base, "s1.jsonl"), "w") as fh:
            fh.write(json.dumps({"cwd": folder}) + "\n" + entry("m", "r", 0, 9) + "\n")
        sibling = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", name[:cachettl.MAX_NAME] + "-zzz999")
        os.makedirs(sibling)
        with open(os.path.join(sibling, "s2.jsonl"), "w") as fh:  # newer, and another folder's
            fh.write(json.dumps({"cwd": folder + "x"}) + "\n" + entry("m2", "r2", 77, 0) + "\n")
        self.assertIn("write_1h=9", "\n".join(cachettl.check(os.environ, folder)[0]))

    def test_since_drops_earlier_requests(self):
        folder = self.folder()
        self.transcript(folder, [entry("m1", "r1", 90, 0, stamp="2026-12-14T09:00:00.000Z"),
                                 entry("m2", "r2", 0, 10, stamp="2026-12-14T11:00:00.000Z")])
        text = "\n".join(cachettl.check(os.environ, folder, "2026-12-14T10:00:00Z")[0])
        self.assertIn("main: requests=1 write_5m=0 write_1h=10", text)
        for bad in ("yesterday", "2026-12-14T10:00:00"):  # a time with no Z could be read as local
            with self.assertRaises(address.BadInput):
                cachettl.check(os.environ, folder, bad)

    def test_no_transcript_is_reported_not_found(self):
        lines, found = cachettl.check(os.environ, self.folder())
        self.assertFalse(found)
        self.assertEqual(len(lines), 1)

    def test_settings_line_shows_what_the_file_says(self):
        folder = self.folder()
        write_json(folder, {"promptCacheTtl": "1h"})
        self.transcript(folder, [entry("m1", "r1", 0, 1)])
        self.assertIn("settings: promptCacheTtl=1h subagentPromptCacheTtl=unset", "\n".join(cachettl.check(os.environ, folder)[0]))


class CliTests(gitfix.GitCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, env=dict(os.environ),
                              stdin=subprocess.DEVNULL, timeout=60)

    def test_bad_input_is_one_line_and_exit_2(self):
        path = self.repo()
        for args in (["set", "--path", path, "--ttl", "2h"], ["set", "--path", path, "--ttl", "1h", "--subagents", "x"],
                     ["set", "--path", os.path.join(self.tmp, "absent"), "--ttl", "1h"],
                     ["set", "--path", path, "--ttl", "1h", "--seat", "a"], ["check", "--path", path, "--since", "x"], ["check", "--path", path, "--since", "2026-12-14T10:00:00"],
                     ["set", "--path", path], ["bogus"]):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)

    def test_set_then_check_end_to_end(self):
        path = self.repo()
        proc = self.run_cli("set", "--path", path, "--ttl", "1h")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(read_json(path)["subagentPromptCacheTtl"], "1h")
        proc = self.run_cli("check", "--path", path)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no session transcript", proc.stdout)

    def test_an_unknown_seat_is_exit_3(self):
        path = self.repo()
        records = os.path.join(self.tmp, "records")
        os.makedirs(records)
        proc = self.run_cli("set", "--path", path, "--ttl", "1h", "--dir", records, "--seat", "ghost")
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(path, REL)))


if __name__ == "__main__":
    unittest.main()

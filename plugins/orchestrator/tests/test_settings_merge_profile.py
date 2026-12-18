"""Tests for the three profile ops of orch-settings-merge: write-profile, write-profile-local and remove-policy."""
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-settings-merge")
PREREQS = os.path.join(PLUGIN, "bin", "orch-prereqs")
DETECT = os.path.join(PLUGIN, "bin", "orch-profile-detect")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from gitfix import GitCase, git
from orchlib import settingsmerge as sm

PROFILE = ".claude/skills/orchestrator-profile/SKILL.md"
DRAFT = "## Readiness bar\n\n- Default: ui-evidence: screenshots of the changed screens\n"
LOCAL_DRAFT = "## Readiness bar\n\n- ui-evidence: screenshots of the changed screens\n"
REMOTE = "https://github.com/example-org/example-repo.git"


class ProfileOpsCase(GitCase):
    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(self.cfg, exist_ok=True)
        self.path = self.repo("work", remotes={"origin": REMOTE})
        self.draft = self.write(self.tmp, "draft.md", DRAFT)
        self.local_draft = self.write(self.tmp, "local.md", LOCAL_DRAFT)  # personal items carry no Rule/Default marker

    def cli(self, mode, op, value=None, *, expect=0, fp="auto", cwd=None, env=None):
        args = [mode, op] + ([value] if value is not None else [])
        if mode == "apply" and fp is not None:
            if fp == "auto":
                plan = self.cli("plan", op, value, expect=None, cwd=cwd, env=env)
                fp = self.fingerprint_of(plan) or "0" * 64
            args += ["--fingerprint", fp]
        proc = subprocess.run([sys.executable, CLI] + args + ["--cwd", cwd or self.path], capture_output=True, text=True,
                              env=dict(os.environ, **(env or {})), timeout=60)
        if expect is not None:
            self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    @staticmethod
    def fingerprint_of(proc):
        for line in proc.stdout.splitlines():
            if line.startswith("fingerprint: "):
                return line.split(": ", 1)[1].strip()
        return None

    def read(self, rel_or_path):
        path = rel_or_path if os.path.isabs(rel_or_path) else os.path.join(self.path, rel_or_path)
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()

    def personal(self):
        out = subprocess.run([sys.executable, DETECT, "--personal-path", "--cwd", self.path], capture_output=True,
                             text=True)
        return out.stdout.splitlines()[0]

    def policy(self):
        return os.path.join(self.cfg, "orchestrator-policy.md")

    def scenario(self, op):
        """(op, draft file, target) for the three ops, in a fresh state."""
        if op == "write-profile":
            return self.draft, os.path.join(self.path, PROFILE)
        if op == "write-profile-local":
            return self.local_draft, self.personal()
        self.write(self.cfg, "orchestrator-policy.md", "- merge: me\n- billing: x\n")
        return self.write(self.tmp, "remove.txt", "- billing: x\n"), self.policy()


class CommonTests(ProfileOpsCase):
    OPS = ("write-profile", "write-profile-local", "remove-policy")

    def test_plan_changes_nothing(self):
        for op in self.OPS:
            with self.subTest(op=op):
                value, target = self.scenario(op)
                before = self.read(target) if os.path.exists(target) else None
                proc = self.cli("plan", op, value)
                after = self.read(target) if os.path.exists(target) else None
                self.assertEqual(before, after)
                self.assertIn("--- ", proc.stdout)
                self.assertIsNotNone(self.fingerprint_of(proc))

    def test_apply_needs_fingerprint(self):
        for op in self.OPS:
            with self.subTest(op=op):
                value, target = self.scenario(op)
                proc = self.cli("apply", op, value, expect=2, fp=None)
                self.assertIn("fingerprint", proc.stderr)

    def test_apply_backs_up_and_is_idempotent(self):
        for op in self.OPS:
            with self.subTest(op=op):
                value, _target = self.scenario(op)
                self.cli("apply", op, value)
                again = self.cli("plan", op, value)
                self.assertIn("no change", again.stdout)

    def test_stale_refused_exit5(self):
        for op in self.OPS:
            with self.subTest(op=op):
                value, target = self.scenario(op)
                plan = self.cli("plan", op, value)
                if op == "remove-policy":
                    self.write(self.cfg, "orchestrator-policy.md", "- merge: me\n- billing: x\n- model-tiers: y\n")
                else:
                    self.write(self.tmp, os.path.basename(value), open(value).read() + "- ui-look: a browser\n"
                               if op == "write-profile-local" else DRAFT + "- Default: ui-look: a browser\n")
                self.cli("apply", op, value, expect=5, fp=self.fingerprint_of(plan))


class WriteProfileTests(ProfileOpsCase):
    def test_new_profile_is_a_skill_and_prereqs_reads_it(self):
        self.cli("apply", "write-profile", self.draft)
        text = self.read(PROFILE)
        self.assertTrue(text.startswith("---\nname: orchestrator-profile\n"))
        out = subprocess.run([PREREQS, "--profile", os.path.join(self.path, PROFILE)], capture_output=True, text=True,
                             env=dict(os.environ))
        self.assertIn("n/a mcp the profile lists no required MCP servers", out.stdout)
        self.assertNotIn("missing profile", out.stdout)

    def test_plan_prints_resolved_target(self):
        proc = self.cli("plan", "write-profile", self.draft)
        self.assertIn("target: " + os.path.join(self.path, PROFILE), proc.stdout)

    def test_ignored_target_refused_with_negation_lines(self):
        self.write(self.path, ".gitignore", ".claude/\n")
        proc = self.cli("plan", "write-profile", self.draft, expect=3)
        self.assertIn(".gitignore", proc.stderr)
        self.assertIn(".claude/", proc.stderr)
        for line in sm.NEGATION_LINES:
            self.assertIn(line, proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.path, PROFILE)))

    def test_printed_negation_lines_unignore_only_profile(self):
        self.write(self.path, ".gitignore", "\n".join(sm.NEGATION_LINES) + "\n")
        for rel, code in ((PROFILE, 1), (".claude/skills/my-private/SKILL.md", 0), (".claude/settings.local.json", 0)):
            with self.subTest(rel=rel):
                self.assertEqual(git(self.path, "check-ignore", "-q", "--", rel, check=False).returncode, code)

    def test_rule_in_global_excludes_named_without_path(self):
        excludes = os.path.join(self.tmp, "my-global-excludes")
        with open(excludes, "w") as fh:
            fh.write(".claude/\n")
        git(self.path, "config", "--file", self.gitconfig, "core.excludesFile", excludes)
        proc = self.cli("plan", "write-profile", self.draft, expect=3)
        self.assertIn("your global excludes file", proc.stderr)
        self.assertNotIn(excludes, proc.stderr)

    def test_global_rule_advice_does_not_point_at_the_repo_gitignore(self):
        excludes = os.path.join(self.tmp, "my-global-excludes")
        with open(excludes, "w") as fh:
            fh.write(".claude/\n")
        git(self.path, "config", "--file", self.gitconfig, "core.excludesFile", excludes)
        proc = self.cli("plan", "write-profile", self.draft, expect=3)
        self.assertIn("cannot undo a rule", proc.stderr)
        self.assertNotIn("in the repo's .gitignore (they", proc.stderr)
        for line in sm.NEGATION_LINES:
            self.assertIn(line, proc.stderr)

    def test_draft_quoting_the_unresolved_repo_spelling_refused(self):
        link = os.path.join(self.tmp, "linkdir")
        os.symlink(os.path.dirname(os.path.realpath(self.path)), link)
        spelled = os.path.join(link, os.path.basename(self.path))
        self.assertNotEqual(os.path.realpath(spelled), spelled)
        draft = self.write(self.tmp, "abs.md", "## Readiness bar\n\n- Default: x: run %s/scripts/lane.sh\n" % spelled)
        proc = self.cli("plan", "write-profile", draft, expect=3, cwd=spelled)
        self.assertIn("absolute path", proc.stderr)

    def test_check_ignore_error_refused(self):
        outside = os.path.join(self.tmp, "elsewhere")
        os.makedirs(outside)
        os.makedirs(os.path.join(self.path, ".claude", "skills"))
        os.symlink(outside, os.path.join(self.path, ".claude", "skills", "orchestrator-profile"))
        proc = self.cli("plan", "write-profile", self.draft, expect=3)
        self.assertIn("symbolic link", proc.stderr)
        self.assertEqual(os.listdir(outside), [])

    def test_realpath_outside_toplevel_refused(self):
        outside = os.path.join(self.tmp, "elsewhere2")
        os.makedirs(outside)
        os.makedirs(os.path.join(self.path, ".claude", "skills"))
        os.symlink(outside, os.path.join(self.path, ".claude", "skills", "orchestrator-profile"))
        real = subprocess.CompletedProcess([], 1, "", "")
        with mock.patch.object(sm, "_git", side_effect=lambda cwd, a: real if a[0] == "check-ignore" else
                               subprocess.run(["git", "-C", cwd] + a, capture_output=True, text=True)):
            with self.assertRaises(sm.Refused) as ctx:
                sm.plan_profile(dict(os.environ), self.path, self.draft)
        self.assertIn("outside the repo", str(ctx.exception))
        self.assertEqual(os.listdir(outside), [])

    def test_git_missing_refused(self):
        proc = self.cli("plan", "write-profile", self.draft, expect=3, env={"PATH": os.path.dirname(sys.executable)
                                                                          if not os.path.exists(os.path.join(
                                                                              os.path.dirname(sys.executable), "git"))
                                                                          else self.tmp})
        self.assertIn("git", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cwd_not_a_repo_refused(self):
        bare = os.path.join(self.tmp, "norepo")
        os.makedirs(bare)
        proc = self.cli("plan", "write-profile", self.draft, expect=3, cwd=bare)
        self.assertIn("not inside a git repository", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def _guard(self, text, **env):
        draft = self.write(self.tmp, "guard.md", "## Role map\n\n- Default: pr-skill: " + text + "\n")
        proc = self.cli("plan", "write-profile", draft, expect=3, env=env)
        self.assertFalse(os.path.exists(os.path.join(self.path, PROFILE)))
        return proc

    def test_guard_refuses_absolute_path(self):
        self._guard("see " + self.path + "/docs")

    def test_guard_refuses_home_and_config_dir(self):
        self._guard("in " + os.environ["HOME"] + "/notes")
        self._guard("in " + self.cfg + "/x")

    def test_guard_refuses_userinfo_url(self):
        self._guard("https://user:pw" + "@" + "example.org/x")

    def test_guard_matches_paths_at_a_boundary(self):
        draft = self.write(self.tmp, "ok.md", "## Role map\n\n- Default: pr-skill: apps/root/vite.config.ts\n")
        self.cli("plan", "write-profile", draft, env={"HOME": "/root"})
        self.cli("plan", "write-profile", draft, env={"HOME": "/"})

    def test_guard_allows_plugin_at_marketplace(self):
        draft = self.write(self.tmp, "ok2.md", "## Role map\n\n- Default: pr-skill: `shepherd:carry" + "@market`\n")
        self.cli("plan", "write-profile", draft)

    def test_personal_only_key_refused(self):
        draft = self.write(self.tmp, "po.md", "## Readiness bar\n\n- Default: merge: the owner\n")
        proc = self.cli("plan", "write-profile", draft, expect=3)
        self.assertIn("personal-only", proc.stderr)

    def test_new_profile_name_is_checkout_folder(self):
        bare = self.repo("no-remote-repo", commit=True)
        self.cli("apply", "write-profile", self.draft, cwd=bare)
        head = self.read(os.path.join(bare, PROFILE)).split("\n")[2]
        self.assertIn("no-remote-repo", head)
        self.assertNotIn(self.tmp, head)

    def test_new_profile_name_in_a_linked_worktree_is_the_main_checkout_folder(self):
        main = self.repo("main-checkout-folder")
        linked = os.path.join(self.tmp, "some-linked-worktree")
        git(main, "worktree", "add", "-q", linked, "-b", "side")
        self.cli("apply", "write-profile", self.draft, cwd=linked)
        head = self.read(os.path.join(linked, PROFILE)).split("\n")[2]
        self.assertIn("main-checkout-folder", head)
        self.assertNotIn("some-linked-worktree", head)

    def test_failed_apply_restores_across_filesystems(self):
        self.cli("apply", "write-profile", self.draft)
        original = self.read(PROFILE)
        target = os.path.join(self.path, PROFILE)
        new = original + "extra\n"

        def fail(src, dst):
            raise OSError(18, "Invalid cross-device link")
        backup_dir = os.path.join(self.tmp, "bk")
        real_replace = os.replace
        calls = []

        def replace(src, dst):
            calls.append((src, dst))
            if os.path.dirname(src) == os.path.dirname(dst):
                real_replace(src, dst)  # a temp beside the target lands (the write, then the restore)
            else:
                fail(src, dst)  # the backup is on another device

        def bad_verify(text):
            raise ValueError("verify fails")
        with mock.patch("os.replace", side_effect=replace):
            with self.assertRaises(sm.WriteFailed):
                sm.apply_edit(target, original, new, bad_verify, managed=[], backup_dir=backup_dir)
        self.assertEqual(self.read(PROFILE), original)
        self.assertEqual(len(calls), 2)  # the write, then the restore: both a temp beside the target replaced over it
        for src, dst in calls:
            self.assertEqual((os.path.dirname(src), dst), (os.path.dirname(target), target))

    def test_restore_killed_midway_leaves_the_old_content(self):
        self.cli("apply", "write-profile", self.draft)
        original = self.read(PROFILE)
        target = os.path.join(self.path, PROFILE)
        real_replace = os.replace
        calls = []

        def replace(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise KeyboardInterrupt()  # the restore is killed before it lands
            real_replace(src, dst)

        def bad_verify(text):
            raise ValueError("verify fails")
        with mock.patch("os.replace", side_effect=replace):
            with self.assertRaises(KeyboardInterrupt):
                sm.apply_edit(target, original, original + "extra\n", bad_verify, managed=[],
                              backup_dir=os.path.join(self.tmp, "bk"))
        self.assertEqual(self.read(PROFILE), original + "extra\n")  # never truncated: the unverified file, whole
        self.assertEqual([n for n in os.listdir(os.path.dirname(target)) if n.startswith(".orch-merge-")], [])

    def test_backup_outside_repo(self):
        self.cli("apply", "write-profile", self.draft)
        git(self.path, "add", PROFILE)
        git(self.path, "commit", "-q", "-m", "profile")
        more = self.write(self.tmp, "more.md", DRAFT.replace("screenshots", "a screen recording"))
        proc = self.cli("apply", "write-profile", more)
        status = git(self.path, "status", "--porcelain", "--untracked-files=all").stdout
        self.assertEqual(status.rstrip("\n"), " M " + PROFILE)
        backup = [l for l in proc.stdout.splitlines() if "backup " in l][0].split("(backup ", 1)[1].rstrip(")")
        self.assertTrue(backup.startswith(os.path.join(self.cfg, "orchestrator-backups")))

    def test_a_symlinked_backup_folder_is_refused_by_plan_and_apply_and_never_written_through(self):
        self.cli("apply", "write-profile", self.draft)  # the profile exists now, so the next apply would back it up
        before = self.read(PROFILE)
        more = self.write(self.tmp, "more.md", DRAFT.replace("screenshots", "a screen recording"))
        backup_dir = sm.profile_backup_dir(os.environ, self.path)
        top = os.path.join(self.cfg, "orchestrator-backups")
        for name, link in (("a folder above it", top), ("the backup folder", backup_dir)):  # top first: none exists
            with self.subTest(name):
                outside = os.path.join(self.tmp, "outside-" + name.replace(" ", "-"))
                os.makedirs(outside)
                os.makedirs(os.path.dirname(link), exist_ok=True)
                os.symlink(outside, link)
                try:
                    for mode in ("plan", "apply"):
                        proc = self.cli(mode, "write-profile", more, expect=3)
                        self.assertIn("is a symlink", proc.stderr)
                        self.assertNotIn("fingerprint:", proc.stdout)
                    self.assertEqual([os.path.join(d, f) for d, _, fs in os.walk(outside) for f in fs], [])
                    self.assertEqual(self.read(PROFILE), before)
                finally:
                    os.unlink(link)
        self.cli("apply", "write-profile", more)  # control: with the links gone the same apply goes through
        self.assertNotEqual(self.read(PROFILE), before)

    def test_apply_edit_never_writes_a_backup_through_a_symlinked_backup_folder(self):
        target = self.write(self.tmp, "target.md", "old\n")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        root = os.path.join(self.tmp, "root")
        os.makedirs(root)
        os.symlink(outside, os.path.join(root, "bk"))
        with self.assertRaises(sm.WriteFailed) as caught:
            sm.apply_edit(target, "old\n", "new\n", sm.verify_text("new\n"), managed=[],
                          backup_dir=os.path.join(root, "bk", "repo"), backup_root=root)
        self.assertIn("is a symlink", str(caught.exception))
        self.assertEqual((os.listdir(outside), self.read(target)), ([], "old\n"))

    def test_rerun_later_date_no_change(self):
        first = self.write(self.tmp, "d1.md", "## Readiness bar\n\n- Default: ui-evidence: a x <!-- source: asked 2026-01-01 -->\n")
        second = self.write(self.tmp, "d2.md", "## Readiness bar\n\n- Default: ui-evidence: a x <!-- source: asked 2026-02-02 -->\n")
        self.cli("apply", "write-profile", first)
        self.assertIn("no change", self.cli("plan", "write-profile", second).stdout)


class WriteProfileLocalTests(ProfileOpsCase):
    def test_target_inside_work_tree_refused(self):
        tree = self.repo("cfgrepo")
        cfg = os.path.join(tree, "cfg")
        proc = self.cli("plan", "write-profile-local", self.local_draft, expect=3, env={"CLAUDE_CONFIG_DIR": cfg})
        self.assertIn("orchestrator-profiles/", proc.stderr)
        self.assertFalse(os.path.exists(cfg))

    def test_dotfiles_config_dir_ignoring_profiles_allowed(self):
        tree = self.repo("dotfiles")
        self.write(tree, ".gitignore", "orchestrator-profiles/\n")
        cfg = os.path.join(tree, "cfg")
        os.makedirs(cfg)
        self.write(tree, "cfg/.gitignore", "orchestrator-profiles/\n")
        self.cli("apply", "write-profile-local", self.local_draft, env={"CLAUDE_CONFIG_DIR": cfg})

    def test_ambiguous_remote_refused(self):
        two = self.repo("two", remotes={"origin": REMOTE, "upstream": "https://github.com/other-org/other-repo.git"})
        proc = self.cli("plan", "write-profile-local", self.local_draft, expect=3, cwd=two)
        self.assertIn("gh repo set-default", proc.stderr)
        self.assertIn("gh-resolved base", proc.stderr)

    def test_plan_profile_local_reads_the_repo_key_once(self):
        from orchlib import repoid
        usable = repoid.repo_key(self.path)
        env = {"CLAUDE_CONFIG_DIR": self.cfg, "HOME": self.tmp}
        with mock.patch.object(repoid, "repo_key", side_effect=[usable, {"ambiguous": ["a", "b"]}]) as spy:
            plan = sm.plan_profile_local(env, self.path, self.local_draft)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(plan[0][0], repoid.profile_path_of_key(env, usable))

    def test_personal_path_matches_write_profile_local(self):
        self.cli("apply", "write-profile-local", self.local_draft)
        expected = self.personal()
        sub = os.path.join(self.path, "sub")
        os.makedirs(sub)
        linked = os.path.join(self.tmp, "linked")
        git(self.path, "worktree", "add", "-q", linked, "-b", "other")
        for where in (sub, linked):
            with self.subTest(where=where):
                out = subprocess.run([sys.executable, DETECT, "--personal-path", "--cwd", where], capture_output=True,
                                     text=True).stdout.splitlines()[0]
                self.assertEqual(out, expected)
        self.assertTrue(os.path.isfile(expected))


class RemovePolicyTests(ProfileOpsCase):
    def setUp(self):
        super().setUp()
        self.write(self.cfg, "orchestrator-policy.md", "- merge: me\n- billing: x\n- billing: x\n- model-tiers: y\n")

    def lines(self, text):
        return self.write(self.tmp, "rm.txt", text)

    def test_all_present_removed(self):
        self.cli("apply", "remove-policy", self.lines("- billing: x\n- model-tiers: y\n"))
        self.assertEqual(self.read(self.policy()), "- merge: me\n- billing: x\n")

    def test_all_absent_no_change(self):
        self.assertIn("no change", self.cli("plan", "remove-policy", self.lines("- nothing: here\n")).stdout)

    def test_partial_refused(self):
        proc = self.cli("plan", "remove-policy", self.lines("- billing: x\n- nothing: here\n"), expect=3)
        self.assertIn("not in the policy", proc.stderr)

    def test_check_ignore_error_on_personal_file_refused(self):
        from unittest import mock
        real = sm._git

        def failing(cwd, args):
            if args[:1] == ["check-ignore"]:
                return subprocess.CompletedProcess(args, 128, "", "fatal: boom")
            return real(cwd, args)
        with mock.patch.object(sm, "_git", failing):
            with self.assertRaises(sm.Refused) as ctx:
                sm.plan_profile_local({"CLAUDE_CONFIG_DIR": os.path.join(self.path, "cfg-inside"), "HOME": self.tmp},
                                     self.path, self.local_draft)
        self.assertIn("could not decide", str(ctx.exception))

    def test_first_occurrence_only(self):
        self.cli("apply", "remove-policy", self.lines("- billing: x\n"))
        self.assertEqual(self.read(self.policy()).count("- billing: x"), 1)

    def test_wrapped_bullet_removed_with_its_continuation_lines(self):
        self.write(self.cfg, "orchestrator-policy.md", "- billing: x\n- note: a\n  wrapped\n  more\n- merge: m\n")
        self.cli("apply", "remove-policy", self.lines("- note: a\n"))
        self.assertEqual(self.read(self.policy()), "- billing: x\n- merge: m\n")

    def test_continuation_lines_may_be_listed_too(self):
        self.write(self.cfg, "orchestrator-policy.md", "- billing: x\n- note: a\n  wrapped\n- merge: m\n")
        self.cli("apply", "remove-policy", self.lines("- note: a\n  wrapped\n"))
        self.assertEqual(self.read(self.policy()), "- billing: x\n- merge: m\n")

    def test_crlf_policy_matches_lf_list(self):
        self.write(self.cfg, "orchestrator-policy.md", "- merge: me\r\n- billing: x\r\n")
        self.cli("apply", "remove-policy", self.lines("- billing: x\n"))
        self.assertEqual(self.read(self.policy()), "- merge: me\r\n")

    def test_no_other_line_changes(self):
        self.write(self.cfg, "orchestrator-policy.md", "# Notes\n\n- merge: me\n  continued\n- billing: x\n\ntrailing")
        self.cli("apply", "remove-policy", self.lines("- billing: x\n"))
        self.assertEqual(self.read(self.policy()), "# Notes\n\n- merge: me\n  continued\n\ntrailing")


if __name__ == "__main__":
    unittest.main()

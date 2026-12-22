"""Tests for `branchdelete` (the orchestrator-paradev plugin's "is this branch safe to delete" helper), against real
temp git repos with a bare repo as the remote. Nothing here touches a real repository: every path is under a temp dir
and `HOME` points there too.

The remote is a local bare repo; its `refs/pull/<n>/head` ref is made by hand, the way the forge keeps a pull request's
head after a squash merge deletes the branch.
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV_LIB = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev", "lib")
sys.path.insert(0, PARADEV_LIB)
import branchdelete  # the lib path is inserted just above
import closeguard  # the lib path is inserted just above
import closerun  # the lib path is inserted just above

sys.path.insert(0, HERE)
import gitfix  # the path insert just above


def git(cwd, *args, check=True):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@localhost", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@localhost", GIT_CONFIG_GLOBAL=gitfix.no_maintenance_config(), GIT_CONFIG_SYSTEM=os.devnull)
    proc = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, env=env)
    if check and proc.returncode != 0:
        raise AssertionError("git %s: %s" % (args, proc.stderr))
    return proc.stdout.strip()


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": gitfix.no_maintenance_config()})  # plain subprocess.run gits inherit it
        patcher.start()
        self.addCleanup(patcher.stop)
        self.remote = os.path.join(self.tmp, "remote.git")
        self.work = os.path.join(self.tmp, "work")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.work], check=True)
        git(self.work, "remote", "add", "origin", self.remote)
        self.commit(self.work, "base")
        git(self.work, "push", "-q", "origin", "main")
        git(self.work, "fetch", "-q", "origin")

    def commit(self, tree, name):
        with open(os.path.join(tree, name), "w") as fh:
            fh.write(name)
        git(tree, "add", name)
        git(tree, "commit", "-q", "-m", name)

    def branch_with_commit(self, name="feat", push=False):
        git(self.work, "switch", "-q", "-c", name)
        self.commit(self.work, name + "-file")
        if push:
            git(self.work, "push", "-q", "origin", name)
        git(self.work, "switch", "-q", "main")

    def exists(self, name):
        return git(self.work, "rev-parse", "--verify", "--quiet", "refs/heads/" + name, check=False) != ""

    def squash_merge_and_delete_remote_branch(self, name="feat", pr=7):
        """The forge's state after `gh pr merge --squash --delete-branch`: main has a new commit, the branch is gone,
        and the PR's head ref still names the branch's last commit."""
        tip = git(self.work, "rev-parse", "refs/heads/" + name)
        git(self.remote, "update-ref", "refs/pull/%d/head" % pr, tip)
        git(self.work, "switch", "-q", "main")
        self.commit(self.work, "squashed")
        git(self.work, "push", "-q", "origin", "main")
        git(self.remote, "update-ref", "-d", "refs/heads/" + name, check=False)


class AssessTests(RepoCase):
    def test_a_branch_whose_commits_are_all_on_a_remote_is_deleted(self):
        self.branch_with_commit(push=True)
        verdict = branchdelete.assess(self.work, "feat")
        self.assertTrue(verdict.delete, verdict.reason)

    def test_a_branch_with_a_unique_commit_is_kept_and_the_reason_counts_it(self):
        self.branch_with_commit(push=False)
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("1 commit", verdict.reason)
        self.assertIn("on no remote", verdict.reason)

    def test_two_unique_commits_are_counted(self):
        self.branch_with_commit(push=True)
        git(self.work, "switch", "-q", "feat")
        self.commit(self.work, "more-1")
        self.commit(self.work, "more-2")
        git(self.work, "switch", "-q", "main")
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("2 commits", verdict.reason)

    def test_a_squash_merged_branch_with_its_remote_branch_deleted_is_kept_without_the_pr_number(self):
        self.branch_with_commit(push=True)
        self.squash_merge_and_delete_remote_branch()
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("1 commit", verdict.reason)

    def test_a_squash_merged_branch_is_deleted_once_the_pr_head_is_fetched(self):
        self.branch_with_commit(push=True)
        self.squash_merge_and_delete_remote_branch(pr=7)
        verdict = branchdelete.assess(self.work, "feat", pr_numbers=lambda: [7])
        self.assertTrue(verdict.delete, verdict.reason)
        # the fetched PR head is a remote-tracking ref only while the check runs
        self.assertEqual(git(self.work, "for-each-ref", "refs/remotes/orch-pr"), "")

    def test_a_pr_head_that_lacks_a_local_commit_does_not_make_the_branch_safe(self):
        self.branch_with_commit(push=True)
        self.squash_merge_and_delete_remote_branch(pr=7)
        git(self.work, "switch", "-q", "feat")
        self.commit(self.work, "after-the-pr")
        git(self.work, "switch", "-q", "main")
        verdict = branchdelete.assess(self.work, "feat", pr_numbers=lambda: [7])
        self.assertFalse(verdict.delete)
        self.assertIn("1 commit", verdict.reason)

    def test_the_pr_lookup_runs_only_when_the_plain_check_finds_a_unique_commit(self):
        self.branch_with_commit(push=True)
        calls = []
        verdict = branchdelete.assess(self.work, "feat", pr_numbers=lambda: calls.append(1) or [])
        self.assertTrue(verdict.delete)
        self.assertEqual(calls, [])

    def test_a_remote_branch_deleted_without_a_merge_does_not_leave_the_branch_safe(self):
        self.branch_with_commit(push=True)
        git(self.remote, "update-ref", "-d", "refs/heads/feat")  # the local remote-tracking ref is now stale
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("1 commit", verdict.reason)

    def test_a_branch_checked_out_in_a_live_worktree_is_kept(self):
        self.branch_with_commit(push=True)
        other = os.path.join(self.tmp, "other")
        git(self.work, "worktree", "add", "-q", other, "feat")
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("checked out", verdict.reason)
        self.assertIn(other, verdict.reason)

    def test_the_callers_own_worktree_is_the_one_checkout_that_does_not_block(self):
        self.branch_with_commit(push=True)
        own = os.path.join(self.tmp, "own")
        git(self.work, "worktree", "add", "-q", own, "feat")
        self.assertTrue(branchdelete.assess(self.work, "feat", own_worktree=own).delete)
        second = os.path.join(self.tmp, "second")
        git(self.work, "worktree", "add", "-q", "--detach", second)
        git(second, "switch", "-q", "--ignore-other-worktrees", "feat")
        verdict = branchdelete.assess(self.work, "feat", own_worktree=own)
        self.assertFalse(verdict.delete)
        self.assertIn(second, verdict.reason)

    def test_a_worktree_entry_whose_folder_is_gone_is_kept_with_the_prune_hint(self):
        self.branch_with_commit(push=True)
        gone = os.path.join(self.tmp, "gone")
        git(self.work, "worktree", "add", "-q", gone, "feat")
        shutil.rmtree(gone)
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("git worktree prune", verdict.reason)

    def test_a_missing_branch_is_kept_with_that_reason(self):
        verdict = branchdelete.assess(self.work, "no-such-branch")
        self.assertFalse(verdict.delete)
        self.assertIn("no such branch", verdict.reason)

    def test_a_remote_that_cannot_be_fetched_keeps_the_branch(self):
        self.branch_with_commit(push=True)
        git(self.work, "remote", "set-url", "origin", os.path.join(self.tmp, "nowhere.git"))
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("could not fetch origin", verdict.reason)

    def test_the_branchs_own_upstream_remote_is_the_one_fetched(self):
        self.branch_with_commit(push=True)
        git(self.work, "config", "branch.feat.remote", "elsewhere")
        git(self.work, "remote", "add", "elsewhere", self.remote)
        self.assertEqual(branchdelete.remote_of(self.work, "feat"), "elsewhere")
        self.assertEqual(branchdelete.remote_of(self.work, "main"), "origin")

    def test_a_repo_with_no_remote_keeps_every_branch_with_commits(self):
        solo = os.path.join(self.tmp, "solo")
        subprocess.run(["git", "init", "-q", "-b", "main", solo], check=True)
        self.commit(solo, "one")
        git(solo, "switch", "-q", "-c", "feat")
        self.commit(solo, "two")
        git(solo, "switch", "-q", "main")
        verdict = branchdelete.assess(solo, "feat")
        self.assertFalse(verdict.delete)
        self.assertEqual(verdict.reason, "no remote named origin to fetch")

    def test_a_stale_ref_of_a_remote_that_was_not_fetched_does_not_vouch_for_the_branch(self):
        other = os.path.join(self.tmp, "other.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", other], check=True)
        git(self.work, "remote", "add", "fork", other)
        self.branch_with_commit(push=False)
        git(self.work, "push", "-q", "fork", "feat")
        git(self.work, "fetch", "-q", "fork")
        git(other, "update-ref", "-d", "refs/heads/feat")  # fork/feat is now stale, and `origin` is the one fetched
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("1 commit", verdict.reason)

    def test_a_pr_ref_a_killed_run_left_behind_does_not_vouch_for_the_branch(self):
        self.branch_with_commit(push=False)
        git(self.work, "update-ref", branchdelete.PR_NAMESPACE + "/9", git(self.work, "rev-parse", "feat"))
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertEqual(git(self.work, "for-each-ref", branchdelete.PR_NAMESPACE), "")

    def test_a_leftover_pr_ref_does_not_vouch_when_the_recount_runs_after_a_failed_pr_fetch(self):
        self.branch_with_commit(push=False)
        git(self.work, "update-ref", branchdelete.PR_NAMESPACE + "/9", git(self.work, "rev-parse", "feat"))
        verdict = branchdelete.assess(self.work, "feat", pr_numbers=lambda: [8])  # the remote has no such pull head
        self.assertFalse(verdict.delete)
        self.assertIn("1 commit", verdict.reason)

    def test_the_default_branch_is_kept_even_when_it_is_on_a_remote_and_checked_out_nowhere(self):
        git(self.work, "remote", "set-head", "origin", "main")
        git(self.work, "switch", "-q", "--detach")
        verdict = branchdelete.assess(self.work, "main")
        self.assertFalse(verdict.delete)
        self.assertIn("default branch", verdict.reason)
        git(self.work, "branch", "trunk", "main")
        git(self.work, "push", "-q", "origin", "trunk")
        git(self.work, "remote", "set-head", "origin", "main")
        self.assertEqual(branchdelete.default_branch(self.work, "origin"), "main")


class OnlyCopiesTests(RepoCase):
    """`only_copies` is the count `assess` rests on, shared with the archive guard's launch route: it fetches the
    remote first and counts the branch's commits that no remote ref holds."""

    def test_a_pushed_branch_has_no_only_copy(self):
        self.branch_with_commit(push=True)
        self.assertEqual(branchdelete.only_copies(self.work, "feat", "origin"), (0, None))

    def test_a_local_commit_is_counted(self):
        self.branch_with_commit(push=False)
        self.assertEqual(branchdelete.only_copies(self.work, "feat", "origin"), (1, None))

    def test_the_remote_is_fetched_with_prune_first(self):
        self.branch_with_commit(push=True)
        git(self.remote, "update-ref", "-d", "refs/heads/feat")  # the local tracking ref is stale until a fetch
        self.assertEqual(branchdelete.only_copies(self.work, "feat", "origin"), (1, None))

    def test_a_squash_merged_branch_counts_its_pr_head(self):
        self.branch_with_commit(push=True)
        self.squash_merge_and_delete_remote_branch(pr=7)
        self.assertEqual(branchdelete.only_copies(self.work, "feat", "origin", pr_numbers=lambda: [7]), (0, None))
        self.assertEqual(git(self.work, "for-each-ref", "refs/remotes/orch-pr"), "")

    def test_a_remote_that_is_not_configured_is_a_reason_not_a_count(self):
        self.branch_with_commit(push=True)
        count, why = branchdelete.only_copies(self.work, "feat", "upstream")
        self.assertIsNone(count)
        self.assertIn("no remote named upstream", why)

    def test_a_fetch_that_fails_is_a_reason_not_a_count(self):
        self.branch_with_commit(push=True)
        shutil.rmtree(self.remote)
        count, why = branchdelete.only_copies(self.work, "feat", "origin")
        self.assertIsNone(count)
        self.assertIn("could not fetch origin", why)

    def test_a_missing_branch_is_a_reason_not_a_count(self):
        count, why = branchdelete.only_copies(self.work, "nope", "origin")
        self.assertIsNone(count)
        self.assertIn("could not count", why)

    def test_option_shaped_names_are_refused_before_git_runs(self):
        for branch, remote in (("-feat", "origin"), ("feat", "-origin")):
            with mock.patch.object(branchdelete, "git") as run:
                self.assertEqual(branchdelete.only_copies(self.work, branch, remote),
                                 (None, branchdelete.OPTION_SHAPED))
                run.assert_not_called()


class LaunchBranchTests(RepoCase):
    """`closerun.launch_branch`: whether the branch a probe workspace's worktree has checked out may be counted, the
    last facts the archive guard's launch route reads before the count. Each refusal below is a planted violation."""

    def setUp(self):
        super().setUp()
        self.tree = os.path.join(self.tmp, "probe-tree")
        git(self.work, "worktree", "add", "-q", "-b", "probe", self.tree)
        self.owned = closeguard.Owned(set(), set(), {}, None, "online")

    def why(self, path=None, owned=None):
        return closerun.launch_branch(path or self.tree, owned or self.owned)

    def test_a_linked_worktree_on_its_own_branch_is_counted(self):
        why, where = self.why()
        self.assertEqual(why, "")
        self.assertEqual(where, (os.path.join(self.work, ".git"), "probe", "origin"))

    def test_the_main_checkout_is_not_a_probe(self):
        git(self.work, "switch", "-q", "-c", "side")
        why, where = self.why(self.work)
        self.assertIn("main checkout", why)
        self.assertIsNone(where)

    def test_a_detached_head_is_not_counted(self):
        git(self.tree, "switch", "-q", "--detach")
        self.assertIn("no branch checked out", self.why()[0])

    def test_a_folder_that_is_not_a_checkout_is_refused(self):
        self.assertIn("not a readable git checkout", self.why(os.path.join(self.tmp, "nope"))[0])

    def test_the_remotes_default_branch_is_refused(self):
        git(self.work, "push", "-q", "origin", "probe")
        git(self.work, "remote", "set-head", "origin", "probe")
        self.assertIn("default branch", self.why()[0])

    def test_a_seat_rows_branch_is_refused(self):
        owned = closeguard.Owned(set(), set(), {}, None, "online", seat_branches=["probe"])
        self.assertIn("named by a seat row", self.why(owned=owned)[0])

    def test_a_branch_checked_out_elsewhere_too_is_refused(self):
        other = os.path.join(self.tmp, "other-tree")
        git(self.work, "worktree", "add", "-q", "-f", other, "probe")
        self.assertIn("also checked out at %s" % other, self.why()[0])

    def test_its_own_worktree_spelled_another_way_is_not_elsewhere(self):
        # git's path and the host's can name one folder in two spellings (letter case on a case-insensitive volume,
        # which realpath keeps); a link is the portable stand-in for that second spelling
        alias = os.path.join(self.tmp, "alias-tree")
        os.symlink(self.tree, alias)
        with mock.patch.object(closerun.branchdelete, "checkouts", return_value=[(alias, False)]):
            self.assertEqual(self.why()[0], "")


class OthersNamingTests(unittest.TestCase):
    """`closerun.others_naming`: the strict search for another records folder naming a probe workspace or its
    terminals. Only a clean `none` (exit 1, `none` first, no `skipped` line) on every search lets the archive go; each
    test below plants one answer that must refuse."""

    def answers(self, **by_value):
        """A fake `call` answering each `orch-roster find` by the id it asks for; ids not given answer a clean none."""
        asked = []

        def call(cmd, timeout=None):
            asked.append(cmd)
            value = cmd[cmd.index("find") + 2]
            code, out = by_value.get(value, (1, "none\n"))
            return subprocess.CompletedProcess(cmd, code, out, "")
        return call, asked

    def why(self, **by_value):
        call, asked = self.answers(**by_value)
        return closerun.others_naming(call, "/r/effort", "W1", ["T1"]), asked

    def test_a_clean_none_everywhere_is_no_reason_and_asks_both_ids_under_both_roots(self):
        why, asked = self.why()
        self.assertEqual(why, "")
        self.assertEqual([(c[2], c[3], "--root" in c) for c in asked],
                         [("--workspace", "W1", False), ("--terminal", "T1", False),
                          ("--workspace", "W1", True), ("--terminal", "T1", True)])

    def test_a_match_on_the_workspace_refuses(self):
        self.assertIn("may name W1: match /r/other", self.why(W1=(0, "match /r/other\n"))[0])

    def test_a_match_on_a_launch_terminal_refuses(self):
        self.assertIn("may name T1: match /r/other", self.why(T1=(0, "match /r/other\n"))[0])

    def test_a_skipped_folder_beside_none_refuses(self):
        why = self.why(W1=(1, "none\nskipped /r/broken: roster does not parse (x)\n"))[0]
        self.assertIn("may name W1: skipped /r/broken", why)

    def test_an_exit_1_without_none_first_is_a_crash_and_refuses(self):
        # an uncaught exception also exits 1, with nothing on stdout: that is no answer, never a none
        self.assertIn("could not be searched for W1", self.why(W1=(1, ""))[0])

    def test_a_core_without_find_workspace_refuses(self):
        self.assertIn("has no --workspace", self.why(W1=(2, ""))[0])

    def test_any_other_exit_refuses(self):
        self.assertIn("exited 3", self.why(T1=(3, ""))[0])

    def test_a_search_that_cannot_run_refuses(self):
        def call(cmd, timeout=None):
            raise closerun.Stop(1, "orch-roster not found")
        self.assertIn("could not be searched for W1", closerun.others_naming(call, "/r/effort", "W1", ["T1"]))


class SetupOthersTests(unittest.TestCase):
    """`closerun.setup_others`: the strict search for the records folders naming a setup terminal. It passes only when
    this folder's own match comes back and no other folder's does; each test below plants one answer that must refuse."""

    OWN = (0, "match /r/effort\n")

    def why(self, policy_root=OWN, own_root=OWN):
        """The reason, with one planted (exit, stdout) for the search under each root, and the commands asked."""
        asked = []

        def call(cmd, timeout=None):
            asked.append(cmd)
            code, out = own_root if "--root" in cmd else policy_root
            return subprocess.CompletedProcess(cmd, code, out, "")
        return closerun.setup_others(call, "/r/effort", "T1"), asked

    def test_only_its_own_match_is_no_reason_and_both_roots_are_asked_without_except(self):
        why, asked = self.why()
        self.assertEqual(why, "")
        self.assertEqual(asked, [["orch-roster", "find", "--terminal", "T1"],
                                 ["orch-roster", "find", "--terminal", "T1", "--root", "/r"]])

    def test_a_folder_outside_the_policy_root_is_found_under_its_own(self):
        self.assertEqual(self.why(policy_root=(1, "none\n"))[0], "")

    def test_a_core_that_does_not_read_the_field_refuses(self):
        # it answers a clean none everywhere, which must not read as "no other folder names it"
        why = self.why(policy_root=(1, "none\n"), own_root=(1, "none\n"))[0]
        self.assertIn("does not read setup_terminal=", why)

    def test_another_folders_match_refuses_beside_its_own(self):
        why = self.why(own_root=(0, "match /r/effort\nmatch /r/other\n"))[0]
        self.assertIn("another records folder names T1: match /r/other", why)

    def test_a_skipped_folder_refuses_beside_its_own_match(self):
        why = self.why(policy_root=(0, "match /r/effort\nskipped /r/broken: roster does not parse (x)\n"))[0]
        self.assertIn("could not be read in the search for T1: skipped /r/broken", why)

    def test_an_exit_1_without_none_first_refuses(self):
        self.assertIn("without a none line", self.why(own_root=(1, ""))[0])

    def test_any_other_exit_refuses(self):
        self.assertIn("exited 3", self.why(policy_root=(3, ""))[0])

    def test_a_search_that_cannot_run_refuses(self):
        def call(cmd, timeout=None):
            raise closerun.Stop(1, "orch-roster not found")
        self.assertIn("could not be searched for T1", closerun.setup_others(call, "/r/effort", "T1"))


class UrlUpstreamTests(RepoCase):
    """`git push -u <url> <branch>` records the URL, not a remote name, as `branch.<b>.remote`."""

    def squash_merged_behind_a_moving_main(self, upstream):
        for n in range(5):
            self.commit(self.work, "main-%d" % n)
        git(self.work, "push", "-q", "origin", "main")
        git(self.work, "switch", "-q", "-c", "feat")
        self.commit(self.work, "a")
        self.commit(self.work, "b")
        git(self.work, "push", "-q", "-u", upstream, "feat")
        git(self.work, "switch", "-q", "main")
        for n in range(3):
            self.commit(self.work, "later-%d" % n)
        git(self.work, "push", "-q", "origin", "main")
        self.squash_merge_and_delete_remote_branch(pr=7)

    def test_a_squash_merged_branch_pushed_to_a_url_is_deleted_once_the_pr_head_is_fetched(self):
        self.squash_merged_behind_a_moving_main(self.remote)
        self.assertEqual(git(self.work, "config", "branch.feat.remote"), self.remote)
        verdict = branchdelete.assess(self.work, "feat", pr_numbers=lambda: [7])
        self.assertTrue(verdict.delete, verdict.reason)

    def test_a_url_upstream_branch_with_a_commit_on_no_remote_ref_is_kept_and_counts_only_that_commit(self):
        self.squash_merged_behind_a_moving_main(self.remote)
        git(self.work, "switch", "-q", "feat")
        self.commit(self.work, "only-here")
        git(self.work, "switch", "-q", "main")
        verdict = branchdelete.assess(self.work, "feat", pr_numbers=lambda: [7])
        self.assertFalse(verdict.delete)
        self.assertEqual(verdict.reason, "1 commit on no remote ref")

    def test_remote_of_maps_a_url_to_the_remote_with_the_same_repository(self):
        git(self.work, "remote", "set-url", "origin", "https://forge/Owner/repo.git")
        git(self.work, "remote", "add", "fork", "https://forge/someone/repo.git")
        for url in ("git@forge:Owner/repo.git", "ssh://git@forge:22/Owner/repo", "https://forge/Owner/repo/",
                    "https://FORGE/Owner/repo.git"):
            git(self.work, "config", "branch.feat.remote", url)
            self.assertEqual(branchdelete.remote_of(self.work, "feat"), "origin", url)
        git(self.work, "config", "branch.feat.remote", "git@forge:someone/repo.git")
        self.assertEqual(branchdelete.remote_of(self.work, "feat"), "fork")

    def test_remote_of_matches_a_push_url_and_a_file_url_and_falls_back_to_origin(self):
        git(self.work, "remote", "add", "up", "https://forge/a/up.git")
        git(self.work, "remote", "set-url", "--push", "up", "git@forge:a/up-push.git")
        git(self.work, "config", "branch.feat.remote", "https://forge/a/up-push")
        self.assertEqual(branchdelete.remote_of(self.work, "feat"), "up")
        git(self.work, "config", "branch.feat.remote", "file://" + self.remote)
        self.assertEqual(branchdelete.remote_of(self.work, "feat"), "origin")
        git(self.work, "config", "branch.feat.remote", "https://forge/nobody/else.git")
        self.assertEqual(branchdelete.remote_of(self.work, "feat"), "origin")

    def test_remote_of_maps_an_insteadof_rewritten_url(self):
        git(self.work, "config", "url.%s.insteadOf" % self.remote, "alias:")
        git(self.work, "remote", "set-url", "origin", "alias:")
        git(self.work, "config", "branch.feat.remote", self.remote)
        self.assertEqual(branchdelete.remote_of(self.work, "feat"), "origin")

    def test_stale_refs_of_a_remote_git_does_not_know_never_vouch_for_the_branch(self):
        git(self.work, "remote", "remove", "origin")
        self.branch_with_commit(push=False)
        git(self.work, "update-ref", "refs/remotes/origin/old", "feat")  # stale: no remote of that name to fetch
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertEqual(verdict.reason, "no remote named origin to fetch")

    def test_an_unmatched_url_upstream_with_no_origin_keeps_the_branch(self):
        git(self.work, "remote", "rename", "origin", "upstream")
        self.branch_with_commit(push=False)
        git(self.work, "update-ref", "refs/remotes/origin/feat", "feat")
        git(self.work, "config", "branch.feat.remote", "https://forge/nobody/else.git")
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertEqual(verdict.reason, "no remote named origin to fetch")


class DeleteTests(RepoCase):
    def test_delete_removes_the_branch_even_when_it_was_squash_merged(self):
        self.branch_with_commit(push=True)
        self.squash_merge_and_delete_remote_branch()
        git(self.work, "fetch", "-q", "origin", "+refs/pull/%d/head:refs/remotes/pr%d" % (7, 7))
        self.assertIsNone(branchdelete.delete(self.work, "feat"))
        self.assertFalse(self.exists("feat"))

    def test_delete_returns_git_s_refusal_in_one_line_and_leaves_the_branch(self):
        self.branch_with_commit(push=True)
        other = os.path.join(self.tmp, "other")
        git(self.work, "worktree", "add", "-q", other, "feat")
        why = branchdelete.delete(self.work, "feat")
        self.assertTrue(why)
        self.assertEqual(len(why.splitlines()), 1)
        self.assertTrue(self.exists("feat"))

    def test_delete_with_detach_in_leaves_the_worktree_on_the_same_commit_and_deletes_the_branch(self):
        self.branch_with_commit(push=True)
        own = os.path.join(self.tmp, "own")
        git(self.work, "worktree", "add", "-q", own, "feat")
        tip = git(own, "rev-parse", "HEAD")
        self.assertIsNone(branchdelete.delete(self.work, "feat", detach_in=own))
        self.assertFalse(self.exists("feat"))
        self.assertEqual(git(own, "rev-parse", "HEAD"), tip)
        self.assertEqual(git(own, "branch", "--show-current"), "")

    def test_a_refused_delete_after_the_detach_puts_the_worktree_back_on_its_branch(self):
        self.branch_with_commit(push=True)
        own = os.path.join(self.tmp, "own")
        git(self.work, "worktree", "add", "-q", own, "feat")
        second = os.path.join(self.tmp, "second")
        git(self.work, "worktree", "add", "-q", "--detach", second)
        git(second, "switch", "-q", "--ignore-other-worktrees", "feat")  # a checkout assess never saw: git refuses
        why = branchdelete.delete(self.work, "feat", detach_in=own)
        self.assertTrue(why)
        self.assertEqual(git(own, "branch", "--show-current"), "feat")
        self.assertTrue(self.exists("feat"))


class OptionShapedNameTests(RepoCase):
    """A branch named `-x` is a legal ref (`git update-ref refs/heads/-x`), and git reads `-x` as an option."""

    def plant(self, name="-x"):
        git(self.work, "update-ref", "refs/heads/" + name, git(self.work, "rev-parse", "main"))
        self.assertTrue(self.exists(name))  # control: the branch is really there

    def test_assess_refuses_an_option_shaped_branch_before_any_git_call(self):
        self.plant()
        verdict = branchdelete.assess(self.work, "-x")
        self.assertFalse(verdict.delete)
        self.assertIn("option-shaped", verdict.reason)

    def test_an_option_shaped_remote_name_is_never_passed_to_git_when_the_upstream_is_a_url(self):
        git(self.work, "config", "remote.--push.url", "https://forge/a/evil.git")
        self.assertIn("--push", branchdelete.remote_names(self.work))  # control: git lists the planted remote
        git(self.work, "config", "branch.feat.remote", "https://forge/a/evil.git")
        calls = []
        real = branchdelete.git
        branchdelete.git = lambda *a, **k: calls.append(a) or real(*a, **k)
        try:
            remote = branchdelete.remote_of(self.work, "feat")
        finally:
            branchdelete.git = real
        self.assertNotEqual(remote, "--push")
        self.assertEqual([a for a in calls if a[1:3] == ("remote", "get-url") and a[-1].startswith("-")], [])
        self.assertEqual([a for a in calls if any(".--push." in str(x) for x in a)], [])

    def test_delete_refuses_an_option_shaped_branch_without_running_git(self):
        self.plant()
        calls = []
        real = branchdelete.git
        branchdelete.git = lambda *a, **k: calls.append(a) or real(*a, **k)
        try:
            why = branchdelete.delete(self.work, "-x")
        finally:
            branchdelete.git = real
        self.assertIn("option-shaped", why)
        self.assertEqual(calls, [])
        self.assertTrue(self.exists("-x"))

    def test_assess_refuses_an_option_shaped_remote(self):
        self.branch_with_commit()
        git(self.work, "config", "branch.feat.remote", "-x")
        verdict = branchdelete.assess(self.work, "feat")
        self.assertFalse(verdict.delete)
        self.assertIn("option-shaped", verdict.reason)

    def test_delete_passes_double_dash_before_the_branch(self):
        """Defence in depth under the refusal: a branch that merely contains a dash still deletes by the `--` form."""
        self.branch_with_commit(name="a-b", push=True)
        seen = []
        real = branchdelete.git
        branchdelete.git = lambda repo, *a, **k: seen.append(a) or real(repo, *a, **k)
        try:
            self.assertIsNone(branchdelete.delete(self.work, "a-b"))
        finally:
            branchdelete.git = real
        self.assertIn(("branch", "-D", "--", "a-b"), seen)


class FactTests(RepoCase):
    def test_repo_of_a_linked_worktree_is_the_main_repos_git_dir_and_current_branch_is_its_branch(self):
        self.branch_with_commit(push=True)
        own = os.path.join(self.tmp, "own")
        git(self.work, "worktree", "add", "-q", own, "feat")
        self.assertEqual(branchdelete.repo_of(own), os.path.join(self.work, ".git"))
        self.assertEqual(branchdelete.current_branch(own), "feat")
        self.assertEqual(branchdelete.repo_of(os.path.join(self.tmp, "no-such-folder")), None)
        git(own, "switch", "-q", "--detach")
        self.assertIsNone(branchdelete.current_branch(own))

    def test_assess_and_delete_work_from_the_git_dir_after_the_worktree_folder_is_gone(self):
        self.branch_with_commit(push=True)
        own = os.path.join(self.tmp, "own")
        git(self.work, "worktree", "add", "-q", own, "feat")
        repo = branchdelete.repo_of(own)
        git(self.work, "worktree", "remove", "--force", own)
        self.assertTrue(branchdelete.assess(repo, "feat").delete)
        self.assertIsNone(branchdelete.delete(repo, "feat"))
        self.assertFalse(self.exists("feat"))


class RunnerTests(RepoCase):
    """`branchdelete.git` reads the folder it is given, whatever the caller's environment points git at."""

    def setUp(self):
        RepoCase.setUp(self)
        self.other = os.path.join(self.tmp, "other")
        subprocess.run(["git", "init", "-q", "-b", "main", self.other], check=True)
        self.saved = dict(os.environ)
        self.addCleanup(self.restore)

    def restore(self):
        os.environ.clear()
        os.environ.update(self.saved)

    def test_a_redirecting_variable_in_the_callers_environment_does_not_move_the_read(self):
        os.environ.update(GIT_DIR=os.path.join(self.other, ".git"), GIT_WORK_TREE=self.other,
                          GIT_INDEX_FILE=os.path.join(self.other, ".git", "index"),
                          GIT_COMMON_DIR=os.path.join(self.other, ".git"))
        proc = branchdelete.git(self.work, "rev-parse", "--show-toplevel")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(os.path.realpath(proc.stdout.strip()), self.work)
        self.assertEqual(branchdelete.current_branch(self.work), "main")

    def test_config_given_through_the_environment_still_reaches_git(self):
        """A container's safe.directory or credentials come this way; a core.worktree given this way is the
        worktree check's to catch (its toplevel comparison)."""
        os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="orch.probe", GIT_CONFIG_VALUE_0="seen")
        self.assertEqual(branchdelete.git(self.work, "config", "orch.probe").stdout.strip(), "seen")

    def test_the_callers_own_override_and_stdin_reach_git(self):
        index = os.path.join(self.tmp, "index.copy")
        shutil.copyfile(os.path.join(self.work, ".git", "index"), index)
        proc = branchdelete.git(self.work, "update-index", "--force-remove", "-z", "--stdin", stdin="base\0",
                                env={"GIT_INDEX_FILE": index})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(branchdelete.git(self.work, "ls-files", env={"GIT_INDEX_FILE": index}).stdout, "")
        self.assertEqual(branchdelete.git(self.work, "ls-files").stdout, "base\n")  # the real index is untouched

    def test_output_that_is_not_utf8_is_read_without_an_error_and_round_trips(self):
        """A Latin-1 path or file reaches the reader as bytes; a crash there would be a traceback from orch-close."""
        raw = os.path.join(self.tmp, "raw")
        with open(raw, "wb") as fh:
            fh.write(b"caf\xe9\r\n")
        blob = git(self.work, "hash-object", "-w", raw)
        proc = branchdelete.git(self.work, "cat-file", "blob", blob)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.encode("utf-8", "surrogateescape"), b"caf\xe9\r\n")


class SubmoduleTests(RepoCase):
    """A checked-out submodule has a git config of its own, whose hooks no `-c` of the outer call turns off: no call may
    reach into one. Each test shows first that git itself does, in the same shape."""

    def setUp(self):
        RepoCase.setUp(self)
        patcher = mock.patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_GLOBAL": os.devnull,
                                               "GIT_CONFIG_SYSTEM": os.devnull})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.source = os.path.join(self.tmp, "sub-source")
        subprocess.run(["git", "init", "-q", "-b", "main", self.source], check=True)
        self.commit(self.source, "f")
        git(self.work, "submodule", "add", "-q", self.source, "s")
        git(self.work, "commit", "-q", "-m", "a submodule")
        git(self.work, "push", "-q", "origin", "main")
        self.sub = os.path.join(self.work, "s")

    def sub_ref(self):
        return git(self.sub, "rev-parse", "refs/remotes/origin/main")

    def test_no_fetch_enters_a_submodule(self):
        """From a worktree's folder, where git recurses; from the git dir, which the archive passes, it never does."""
        git(self.work, "config", "fetch.recurseSubmodules", "true")
        self.commit(self.source, "g")
        git(self.remote, "update-ref", "refs/pull/%d/head" % 7, "refs/heads/main")
        old = self.sub_ref()
        self.assertEqual(branchdelete.only_copies(self.work, "main", "origin")[1], None)
        self.assertEqual(self.sub_ref(), old)
        branchdelete.fetch_pr_heads(self.work, "origin", [7])
        self.assertNotEqual(git(self.work, "for-each-ref", branchdelete.PR_NAMESPACE), "")
        self.assertEqual(self.sub_ref(), old)
        git(self.work, "fetch", "-q", "origin")  # the control: the same fetch without the flag
        self.assertNotEqual(self.sub_ref(), old)

    def test_every_git_call_gets_optional_locks_off(self):
        """On any git: the real hook test below skips where git runs no config-named hook, so this one holds the pin."""
        seen = []
        real = subprocess.run

        def spy(cmd, **kwargs):
            if cmd[:3] == ["git", "-C", self.work]:  # not `local_env_vars`'s own call, made once with the caller's environment
                seen.append(kwargs.get("env") or {})
            return real(cmd, **kwargs)
        with mock.patch.object(branchdelete.subprocess, "run", spy), \
                mock.patch.dict(os.environ, {"GIT_OPTIONAL_LOCKS": "1"}):
            branchdelete.git(self.work, "status", "--porcelain")
        self.assertGreaterEqual(len(seen), 2)  # the config read and the call
        self.assertEqual([env.get("GIT_OPTIONAL_LOCKS") for env in seen], ["0"] * len(seen))

    def test_the_switch_back_after_a_refused_delete_runs_no_hook_of_a_submodule(self):
        ran = os.path.join(self.tmp, "hook-ran")
        git(self.sub, "config", "hook.planted.event", "post-index-change")
        git(self.sub, "config", "hook.planted.command", "touch '%s'" % ran)
        git(self.work, "switch", "-q", "-c", "feat")
        git(self.work, "worktree", "add", "-q", "-f", os.path.join(self.tmp, "second"), "feat")  # so `branch -D` refuses

        def fires(call, stamp):
            """True when `call` ran the hook over a submodule file whose time, and not its content, changed."""
            if os.path.exists(ran):
                os.remove(ran)
            os.utime(os.path.join(self.sub, "f"), (stamp, stamp))
            call()
            return os.path.exists(ran)

        def switch():
            git(self.work, "switch", "--ignore-other-worktrees", "feat")  # with -q it lists no change and reads none

        if not any(fires(switch, 1000 + n) for n in range(5)):
            self.skipTest("this git runs no hook a config names")
        for n in range(5):
            self.assertFalse(fires(lambda: self.assertIn("feat", branchdelete.delete(self.work, "feat", self.work)),
                                   2000 + n))
            self.assertEqual(branchdelete.current_branch(self.work), "feat")


class PrLookupTests(unittest.TestCase):
    def fake(self, stdout="", code=0, raises=None):
        calls = []

        def run(cmd, cwd=None):
            calls.append((cmd, cwd))
            if raises:
                raise raises
            return subprocess.CompletedProcess(cmd, code, stdout, "boom" if code else "")
        return run, calls

    def test_merged_pr_numbers_reads_the_forge_by_branch_name(self):
        run, calls = self.fake('[{"number": 78}, {"number": 12}]')
        self.assertEqual(branchdelete.merged_pr_numbers("/repo", "feat/x", run), [78, 12])
        cmd, cwd = calls[0]
        self.assertEqual(cmd[:3], ["gh", "pr", "list"])
        self.assertIn("merged", cmd)
        self.assertEqual(cmd[cmd.index("--head") + 1], "feat/x")
        self.assertEqual(cwd, "/repo")

    def test_a_failed_lookup_is_no_numbers(self):
        for kwargs in ({"code": 1}, {"stdout": "not json{"}, {"stdout": '{"number": 1}'}, {"raises": OSError("no gh")},
                       {"stdout": '[{"number": "x"}, {"nope": 1}]'}):
            run, _ = self.fake(**kwargs)
            self.assertEqual(branchdelete.merged_pr_numbers("/repo", "feat", run), [], kwargs)



class PrintedGitTextTests(unittest.TestCase):
    def test_a_byte_that_is_not_utf8_prints_escaped_on_a_strict_stdout(self):
        """git's text is decoded with surrogateescape, so a Latin-1 branch reaches a verdict line as a lone surrogate:
        printed raw, a strict stdout raises mid-close, after the archive has run."""
        name = branchdelete.decoded(b"caf\xe9")
        raw = io.BytesIO()
        strict = io.TextIOWrapper(raw, encoding="utf-8", errors="strict")
        with mock.patch.object(sys, "stdout", strict):
            closerun.say("branch: kept %s: commits on no remote ref" % name)
        strict.flush()
        self.assertEqual(raw.getvalue(), b"branch: kept caf\\udce9: commits on no remote ref\n")


if __name__ == "__main__":
    unittest.main()

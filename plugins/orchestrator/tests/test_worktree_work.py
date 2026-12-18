"""Tests for `orchestrator-paradev/lib/worktreework.py`: whether a worktree holds work an archive could lose, read so that
no git setting the worktree carries hides it.

Each hidden case is a temp repo with one setting that makes a plain `git status --porcelain` read clean while the
worktree holds work. `PlantedViolations` runs the same cases through that plain check (the planted violation) and
expects it to miss them, and runs each against `held_work` with one of its reads stubbed out, so a check that loses any
one read fails here.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import worktreework  # the lib path is inserted just above

GIT_ENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@localhost", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@localhost")
for _key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
    GIT_ENV.pop(_key, None)


def git(cwd, *args):
    proc = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, env=GIT_ENV)
    if proc.returncode != 0:
        raise AssertionError("git %s: %s" % (args, proc.stderr))
    return proc.stdout.strip()


def plain_status_dirty(path):
    """The plain check, the planted violation: `git status --porcelain` non-empty."""
    proc = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True, text=True, env=GIT_ENV)
    return bool(proc.stdout.strip())


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # the reads run with the developer's environment: keep a global config out of what they see
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = os.path.join(self.tmp, "repo")
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True, capture_output=True, env=GIT_ENV)
        self.write("a/b/tracked.txt", "one\n")
        self.write("other.txt", "two\n")
        self.write('"quoted".txt', "three\n")
        os.symlink("other.txt", os.path.join(self.repo, "link"))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")

    def write(self, rel, text, root=None):
        path = os.path.join(root or self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def held(self):
        return worktreework.held_work(self.repo)

    # --- the cases a plain status misses: each builds the state in self.repo

    def hidden_untracked(self):
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        self.write("a/b/new.txt", "work\n")

    def skip_worktree_changed(self):
        git(self.repo, "update-index", "--skip-worktree", "other.txt")
        self.write("other.txt", "changed\n")

    def assume_unchanged_changed(self):
        git(self.repo, "update-index", "--assume-unchanged", "a/b/tracked.txt")
        self.write("a/b/tracked.txt", "changed\n")

    def assume_unchanged_quoted_name_changed(self):
        """git unquotes a path that starts with `"` on a line read from stdin: the read must not take it as quoted."""
        git(self.repo, "update-index", "--assume-unchanged", '"quoted".txt')
        self.write('"quoted".txt', "changed\n")

    def assume_unchanged_symlink_retargeted(self):
        git(self.repo, "update-index", "--assume-unchanged", "link")
        os.remove(os.path.join(self.repo, "link"))
        os.symlink("a/b/tracked.txt", os.path.join(self.repo, "link"))

    def ignored_submodule_changed(self):
        sub = os.path.join(self.tmp, "subsrc")
        subprocess.run(["git", "init", "-q", "-b", "main", sub], check=True, capture_output=True, env=GIT_ENV)
        self.write("s.txt", "s\n", root=sub)
        git(sub, "add", ".")
        git(sub, "commit", "-q", "-m", "s")
        git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", sub, "sub")
        git(self.repo, "commit", "-q", "-m", "sub")
        git(self.repo, "config", "submodule.sub.ignore", "all")
        self.write("s.txt", "changed\n", root=os.path.join(self.repo, "sub"))

    def detached_commit_on_no_ref(self):
        git(self.repo, "switch", "-q", "--detach")
        self.write("c.txt", "c\n")
        git(self.repo, "add", "c.txt")
        git(self.repo, "commit", "-q", "-m", "detached")

    HIDDEN = {"hidden_untracked": "status", "skip_worktree_changed": "flagged", "assume_unchanged_changed": "flagged",
              "assume_unchanged_quoted_name_changed": "flagged", "assume_unchanged_symlink_retargeted": "flagged",
              "ignored_submodule_changed": "status", "detached_commit_on_no_ref": "detached"}

    def build(self, name):
        """A fresh repo holding the hidden case `name`."""
        self.setUp()
        getattr(self, name)()


class HeldWorkTests(Repo):
    def test_a_clean_worktree_holds_nothing(self):
        self.assertEqual(self.held(), "")

    def test_each_hidden_case_is_held(self):
        for name in sorted(self.HIDDEN):
            with self.subTest(case=name):
                self.build(name)
                self.assertTrue(self.held(), "%s read clean" % name)

    def test_an_untracked_file_hidden_by_config_is_named_as_a_status_change(self):
        self.hidden_untracked()
        self.assertIn("git status", self.held())

    def test_a_changed_skip_worktree_file_is_named_with_the_count(self):
        self.skip_worktree_changed()
        self.assertIn("1 file marked skip-worktree or assume-unchanged differs", self.held())

    def test_a_detached_commit_is_named_with_the_count_and_the_way_out(self):
        self.detached_commit_on_no_ref()
        held = self.held()
        self.assertIn("detached HEAD holds 1 commit no branch or other ref holds", held)
        self.assertIn("git -C %s branch <name>" % self.repo, held)
        self.assertIn("then run again", held)

    def test_an_ordinary_change_and_untracked_file_are_held(self):
        self.write("other.txt", "changed\n")
        self.assertIn("git status", self.held())
        git(self.repo, "checkout", "--", "other.txt")
        self.write("untracked.txt", "x\n")
        self.assertIn("git status", self.held())

    def test_a_skip_worktree_file_absent_from_disk_is_not_work(self):
        """A sparse checkout marks the files outside its cone skip-worktree and removes them: nothing is lost."""
        git(self.repo, "update-index", "--skip-worktree", "other.txt")
        os.remove(os.path.join(self.repo, "other.txt"))
        self.assertEqual(self.held(), "")

    def test_an_unchanged_skip_worktree_or_assume_unchanged_file_is_not_work(self):
        git(self.repo, "update-index", "--skip-worktree", "other.txt")
        git(self.repo, "update-index", "--assume-unchanged", "a/b/tracked.txt", "link", '"quoted".txt')
        self.assertEqual(self.held(), "")

    def test_the_flag_clearing_leaves_the_worktrees_own_index_flagged(self):
        git(self.repo, "update-index", "--skip-worktree", "other.txt")
        self.held()
        self.assertIn("S other.txt", git(self.repo, "ls-files", "-v").splitlines())

    def test_a_crlf_blob_under_autocrlf_marked_skip_worktree_is_not_work(self):
        """git compares a blob that already holds CR without converting it; a hash of the disk file would not match."""
        with open(os.path.join(self.repo, "crlf.txt"), "wb") as fh:
            fh.write(b"a\r\nb\r\n")
        git(self.repo, "add", "crlf.txt")
        git(self.repo, "commit", "-q", "-m", "crlf")
        git(self.repo, "config", "core.autocrlf", "true")
        git(self.repo, "update-index", "--skip-worktree", "crlf.txt")
        self.assertEqual(self.held(), "")

    def test_a_detached_head_on_a_commit_a_ref_holds_is_not_work(self):
        git(self.repo, "switch", "-q", "--detach")
        self.assertEqual(self.held(), "")
        self.detached_commit_on_no_ref()
        git(self.repo, "update-ref", "refs/paradev/archived/x", "HEAD")  # a ref under a nested namespace holds it
        self.assertEqual(self.held(), "")

    def test_a_commit_only_a_per_worktree_ref_holds_is_still_work(self):
        """`refs/worktree/*`, `refs/bisect/*` and `refs/rewritten/*` live in the worktree's own git dir and go with it."""
        for ref in ("refs/worktree/keep", "refs/bisect/bad", "refs/rewritten/x"):
            with self.subTest(ref=ref):
                self.setUp()
                self.detached_commit_on_no_ref()
                git(self.repo, "update-ref", ref, "HEAD")
                self.assertIn("detached HEAD", self.held())

    def test_a_detached_commit_pushed_to_a_url_with_no_tracking_ref_is_refused_with_the_way_out(self):
        """Pushed, but no local ref says so: the read cannot tell it from unpushed work, so it refuses and names the way
        out (a branch on it)."""
        remote = os.path.join(self.tmp, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", remote], check=True, capture_output=True, env=GIT_ENV)
        self.detached_commit_on_no_ref()
        git(self.repo, "push", "-q", remote, "HEAD:refs/heads/feature")
        held = self.held()
        self.assertIn("detached HEAD holds 1 commit", held)
        self.assertIn("branch <name>", held)
        git(self.repo, "branch", "kept")
        self.assertEqual(self.held(), "")

    def test_a_branch_with_unpushed_commits_is_not_this_checks_business(self):
        """Commits on a branch stay with the branch (the archive keeps it; `branchdelete` judges its delete)."""
        self.write("d.txt", "d\n")
        git(self.repo, "add", "d.txt")
        git(self.repo, "commit", "-q", "-m", "on main")
        self.assertEqual(self.held(), "")

    def test_an_unborn_head_with_no_commit_is_clean(self):
        empty = os.path.join(self.tmp, "empty")
        subprocess.run(["git", "init", "-q", empty], check=True, capture_output=True, env=GIT_ENV)
        self.assertEqual(worktreework.held_work(empty), "")

    def test_a_path_that_is_not_a_checkout_is_unreadable(self):
        self.assertIsNone(worktreework.held_work(os.path.join(self.tmp, "missing")))
        self.assertIsNone(worktreework.held_work(None))
        plain = os.path.join(self.tmp, "plain")
        os.mkdir(plain)
        # so git does not find a repo above the temp folder; the runner keeps this variable (it is not git's local list)
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": self.tmp}):
            self.assertIsNone(worktreework.held_work(plain))

    def test_a_folder_git_reads_as_part_of_another_repo_is_unreadable(self):
        """A worktree folder whose `.git` file is gone, inside a repo that ignores it: git reads the outer repo."""
        self.write(".gitignore", "trees/\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "ignore trees")
        inner = os.path.join(self.repo, "trees", "x")
        self.write("unsaved.txt", "work\n", root=inner)
        self.assertEqual(plain_status_dirty(inner), False)  # the premise: git reads the outer, clean repo
        self.assertIsNone(worktreework.held_work(inner))

    def test_a_worktree_whose_config_moves_the_work_tree_elsewhere_is_unreadable(self):
        linked = os.path.join(self.tmp, "linked")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere)
        git(self.repo, "worktree", "add", "-q", "--detach", linked)
        git(self.repo, "config", "extensions.worktreeConfig", "true")
        git(linked, "config", "--worktree", "core.worktree", elsewhere)
        self.write("unsaved.txt", "work\n", root=linked)
        self.assertIsNone(worktreework.held_work(linked))

    def test_a_git_dir_in_the_callers_environment_does_not_redirect_the_read(self):
        """A `GIT_DIR` or `GIT_WORK_TREE` the caller exported names another repo: the read must still be of `path`."""
        clean = os.path.join(self.tmp, "clean")
        subprocess.run(["git", "init", "-q", clean], check=True, capture_output=True, env=GIT_ENV)
        self.write("untracked.txt", "x\n")
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(clean, ".git"), "GIT_WORK_TREE": clean,
                                          "GIT_INDEX_FILE": os.path.join(clean, ".git", "index")}):
            self.assertIn("git status", self.held())


class ExcludedUntrackedTests(Repo):
    def test_an_untracked_file_an_exclude_outside_the_tree_hides_is_counted(self):
        self.write(".git/info/exclude", "*.py\n")
        self.write("newwork.py", "x\n")
        self.write("a/more.py", "y\n")
        self.assertEqual(self.held(), "")  # a note, not a refusal: a global rule like .DS_Store would refuse every Mac
        self.assertEqual(worktreework.excluded_untracked(self.repo), 2)

    def test_a_tracked_gitignore_rule_is_reviewed_and_not_counted(self):
        self.write(".gitignore", "*.log\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "ignore logs")
        self.write("build.log", "x\n")
        self.assertEqual(worktreework.excluded_untracked(self.repo), 0)

    def test_an_empty_folder_or_one_holding_only_gitignored_files_is_not_counted(self):
        self.write(".gitignore", "*.pyc\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "ignore pyc")
        os.makedirs(os.path.join(self.repo, "logs"))
        self.write("scripts/__pycache__/a.pyc", "x\n")
        self.assertEqual(self.held(), "")
        self.assertEqual(worktreework.excluded_untracked(self.repo), 0)

    def test_an_unreadable_folder_is_none(self):
        self.assertIsNone(worktreework.excluded_untracked(os.path.join(self.tmp, "missing")))


class ReadFailureTests(Repo):
    def test_no_usable_temp_folder_is_unreadable_not_a_traceback(self):
        self.write("other.txt", "changed\n")
        git(self.repo, "update-index", "--skip-worktree", "other.txt")
        with mock.patch.object(worktreework.tempfile, "mkdtemp", side_effect=FileNotFoundError("no temp folder")):
            self.assertIsNone(self.held())

    def test_the_folder_spelled_in_another_case_is_still_its_own_checkout(self):
        # Not a skip: both CI runners pin their skip counts. git prints the on-disk case, the host its recorded one.
        other_case = self.repo.swapcase()
        if os.path.isdir(other_case):  # a case-insensitive volume (the macOS default): the same folder
            self.assertTrue(worktreework.reads_own_folder(other_case))
            self.assertEqual(worktreework.held_work(other_case), "")
        else:  # a case-sensitive volume: another spelling is another folder, and there is none
            self.assertIsNone(worktreework.held_work(other_case))


class PlantedViolations(Repo):
    """A plain `git status --porcelain` reads every hidden case clean, and `held_work` with any
    one of its reads stubbed out misses the cases that read alone catches."""

    def test_the_plain_status_misses_every_hidden_case(self):
        for name in sorted(self.HIDDEN):
            with self.subTest(case=name):
                self.build(name)
                self.assertFalse(plain_status_dirty(self.repo), "%s: plain status saw it" % name)

    STUBS = {"status": ("status_lists", False), "flagged": ("flagged_changed", 0), "detached": ("detached_commits", 0)}

    def test_each_read_stubbed_out_misses_its_cases(self):
        checked = 0
        for name, read in sorted(self.HIDDEN.items()):
            attr, nothing = self.STUBS[read]
            with self.subTest(case=name, stubbed=attr):
                self.build(name)
                with mock.patch.object(worktreework, attr, lambda *_a, _none=nothing, **_k: _none):
                    self.assertEqual(self.held(), "", "%s still held with %s stubbed" % (name, attr))
                checked += 1
        self.assertEqual(checked, len(self.HIDDEN))

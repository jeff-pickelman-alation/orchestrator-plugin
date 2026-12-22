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
import branchdelete  # the lib path is inserted just above
import worktreework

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


class PinnedSettingsTests(Repo):
    """Every git call goes through `branchdelete.git`, which pins `core.fsmonitor=false` and `core.hooksPath=/dev/null`
    (`branchdelete.PINNED`), so a command a seat names in its worktree's config or hooks folder never runs as the caller.
    Each read is run twice against a planted marker command: with the pin taken out (the positive control: it runs the
    command, so the call is one that would) and as shipped (it does not)."""

    def setUp(self):
        super().setUp()
        self.marker = os.path.join(self.tmp, "marker")  # outside the worktree: the tree stays clean
        self.script = os.path.join(self.tmp, "planted.sh")
        with open(self.script, "w") as fh:
            fh.write("#!/bin/sh\ntouch '%s'\n" % self.marker)
        os.chmod(self.script, 0o755)

    def plant_fsmonitor(self):
        git(self.repo, "update-index", "--skip-worktree", "other.txt")  # a flagged entry, so the flag reads run
        git(self.repo, "config", "core.fsmonitor", self.script)

    def fired(self, call, pinned=True):
        """True when `call` ran the planted command. Before it an unpinned status runs it (the hook is live) and writes
        the fsmonitor extension into the index, which a pinned call before it may have dropped."""
        if os.path.exists(self.marker):
            os.remove(self.marker)
        if "core.fsmonitor" in git(self.repo, "config", "--list"):
            git(self.repo, "status", "--porcelain")
            self.assertTrue(os.path.exists(self.marker), "the planted fsmonitor command did not run unpinned")
            os.remove(self.marker)
        if pinned:
            call()
        else:
            with mock.patch.object(branchdelete, "PINNED", ()):
                call()
        return os.path.exists(self.marker)

    READS = {
        "others": lambda path: worktreework.others(path),
        "flagged_paths": lambda path: worktreework.flagged_paths(path),
        "flagged_changed": lambda path: worktreework.flagged_changed(path, ["other.txt"]),
        "status_lists": lambda path: worktreework.status_lists(path),
        "excluded_untracked": lambda path: worktreework.excluded_untracked(path),
        "held_work": lambda path: worktreework.held_work(path),
        "fetch": lambda path: branchdelete.git(path, "fetch", "--quiet", ".", "HEAD"),
        "diff": lambda path: branchdelete.git(path, "diff", "--quiet"),
    }

    def test_no_index_read_runs_the_fsmonitor_command_a_seat_names(self):
        self.plant_fsmonitor()
        self.assertEqual(worktreework.held_work(self.repo), "")  # clean, so held_work reaches every one of its reads
        for name, read in sorted(self.READS.items()):
            with self.subTest(name):
                self.assertTrue(self.fired(lambda read=read: read(self.repo), pinned=False), "%s: control did not fire" % name)
                self.assertFalse(self.fired(lambda read=read: read(self.repo)), "%s ran the planted fsmonitor command" % name)

    def test_the_branch_switch_runs_no_hook_a_seat_plants(self):
        """`branchdelete` switches the seat's worktree off the branch it deletes and back: `switch` runs a
        post-checkout hook from the shared hooks folder unless `core.hooksPath` is pinned."""
        hooks = os.path.join(self.repo, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        shutil.copy(self.script, os.path.join(hooks, "post-checkout"))
        seat = os.path.join(self.tmp, "seat")
        git(self.repo, "worktree", "add", "-q", "-b", "seat", seat)
        switches = (lambda: branchdelete.git(seat, "switch", "--detach"),
                    lambda: branchdelete.git(seat, "switch", "--ignore-other-worktrees", "seat"))
        for control in (True, False):  # each round starts on the branch, so both switches move HEAD
            git(seat, "switch", "-q", "seat")
            for switch in switches:
                if control:
                    with mock.patch.object(branchdelete, "PINNED", ("-c", "core.fsmonitor=false")):
                        self.assertTrue(self.fired(switch), "the control: an fsmonitor pin alone runs the hook")
                else:
                    self.assertFalse(self.fired(switch), "the pinned switch ran the planted post-checkout hook")
        self.assertEqual(git(seat, "branch", "--show-current"), "seat")  # the pinned switches did switch

    def test_no_call_runs_a_hook_the_config_names(self):
        """Git 2.54 also runs hooks a config names (`hook.<name>.command` on `hook.<name>.event`), which
        `core.hooksPath` does not reach. A name may hold a dot or a `=`. An older git runs none, so there the controls
        expect none, and what git itself reads as each hook's `enabled` is the check that holds on every version."""
        seat = os.path.join(self.tmp, "seat")
        git(self.repo, "worktree", "add", "-q", "-b", "seat", seat)
        names = ("x", "a.b", "c=d")
        for name in names:  # the command first: git aborts on an event with none
            git(self.repo, "config", "hook.%s.command" % name, self.script)
            for event in ("post-checkout", "reference-transaction"):
                git(self.repo, "config", "--add", "hook.%s.event" % name, event)
        git(self.repo, "update-ref", "refs/probe/0", "HEAD")
        runs = os.path.exists(self.marker)  # whether this git runs a hook a config names
        for name in names:
            read = ("config", "--get", "hook.%s.enabled" % name)
            self.assertEqual(branchdelete.git(self.repo, *read).stdout.strip(), "false", name)
            with mock.patch.object(branchdelete, "config_hooks_off", lambda *_a: {}):
                self.assertEqual(branchdelete.git(self.repo, *read).stdout, "", "control: %s" % name)
        calls = (("update-ref", "refs/probe/1", "HEAD"), ("update-ref", "-d", "refs/probe/1"),
                 ("fetch", "--quiet", ".", "HEAD:refs/probe/2"), ("switch", "--detach"),
                 ("switch", "--ignore-other-worktrees", "seat"))
        for control in (True, False):
            git(self.repo, "update-ref", "-d", "refs/probe/2")
            for args in calls:
                with self.subTest(args=args, control=control):
                    if control:
                        with mock.patch.object(branchdelete, "config_hooks_off", lambda *_a: {}):
                            self.assertEqual(self.fired(lambda args=args: branchdelete.git(seat, *args)), runs, "control")
                    else:
                        self.assertFalse(self.fired(lambda args=args: branchdelete.git(seat, *args)), "a config hook ran")
        self.assertEqual(git(seat, "branch", "--show-current"), "seat")

    def test_config_hooks_off_names_every_hook_after_the_callers_own_settings(self):
        """Read on every git version: the variables, appended to the ones a caller already carries."""
        keys = "hook.x.event\0hook.x.command\0hook.a.b.command\0hook.c=d.event\0hook.jobs\0"
        self.assertEqual(branchdelete.config_hooks_off(keys, {"GIT_CONFIG_COUNT": "1"}), {
            "GIT_CONFIG_COUNT": "4",
            "GIT_CONFIG_KEY_1": "hook.a.b.enabled", "GIT_CONFIG_VALUE_1": "false",
            "GIT_CONFIG_KEY_2": "hook.c=d.enabled", "GIT_CONFIG_VALUE_2": "false",
            "GIT_CONFIG_KEY_3": "hook.x.enabled", "GIT_CONFIG_VALUE_3": "false"})
        self.assertEqual(branchdelete.config_hooks_off("", {}), {})

    def test_a_hook_read_that_fails_stops_the_call(self):
        """With the config's hooks unknown (here the read timed out) the call itself never starts."""
        ran = []

        def timed_out(repo, args, stdin, child):
            ran.append(args[0])
            return subprocess.CompletedProcess(args, 124, "", "timed out")
        with mock.patch.object(branchdelete, "_run", timed_out):
            self.assertEqual(branchdelete.git(self.repo, "switch", "--detach").returncode, 124)
        self.assertEqual(ran, ["config"])


class SessionFolderTests(unittest.TestCase):
    """`session_held`: a session workspace's folder is its own repository (`.git` inside it, one empty-tree commit the
    host makes, branch `main`, no remote), so every commit, worktree and ignored file in it goes with the folder. Each
    case is built on a repo shaped like the host's; `held_work` alone, the project read, misses each commit case (the
    planted violation: a commit on a branch is kept by the project repo, never by a session folder)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = os.path.join(self.tmp, "session")
        subprocess.run(["git", "init", "-q", "-b", "main", self.folder], check=True, capture_output=True, env=GIT_ENV)
        git(self.folder, "commit", "-q", "--allow-empty", "-m", "Initial commit")

    def write(self, rel, text="work\n"):
        path = os.path.join(self.folder, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    # --- the commit cases: each leaves the status clean
    def file_commit_on_main(self):
        self.write("notes.md")
        git(self.folder, "add", "notes.md")
        git(self.folder, "commit", "-q", "-m", "notes")

    def amended_first_commit_with_a_file(self):
        self.write("notes.md")
        git(self.folder, "add", "notes.md")
        git(self.folder, "commit", "-q", "--amend", "-m", "Initial commit")

    def commit_on_a_second_branch(self):
        git(self.folder, "checkout", "-q", "-b", "side")
        git(self.folder, "commit", "-q", "--allow-empty", "-m", "side")
        git(self.folder, "checkout", "-q", "main")

    def stash_of_an_untracked_file(self):
        self.write("draft.md")
        git(self.folder, "stash", "-q", "-u")

    def tag_on_a_commit_no_branch_holds(self):
        empty = git(self.folder, "rev-parse", "HEAD^{tree}")
        loose = git(self.folder, "commit-tree", empty, "-p", "HEAD", "-m", "tagged")
        git(self.folder, "tag", "kept", loose)

    def detached_commit(self):
        git(self.folder, "checkout", "-q", "--detach")
        git(self.folder, "commit", "-q", "--allow-empty", "-m", "detached")

    def second_empty_commit(self):
        git(self.folder, "commit", "-q", "--allow-empty", "-m", "a message is where this one keeps its work")

    COMMITS = ("file_commit_on_main", "amended_first_commit_with_a_file", "commit_on_a_second_branch",
               "stash_of_an_untracked_file", "tag_on_a_commit_no_branch_holds", "detached_commit",
               "second_empty_commit")

    def test_the_folder_as_the_host_makes_it_holds_nothing(self):
        self.assertEqual(worktreework.session_held(self.folder), "")

    def test_an_unborn_folder_holds_nothing(self):
        bare = os.path.join(self.tmp, "unborn")
        subprocess.run(["git", "init", "-q", "-b", "main", bare], check=True, capture_output=True, env=GIT_ENV)
        self.assertEqual(worktreework.session_held(bare), "")

    def test_each_commit_case_is_held_and_the_project_read_misses_it(self):
        for name in self.COMMITS:
            with self.subTest(name):
                self.setUp()
                getattr(self, name)()
                if name != "detached_commit":  # the project read sees a detached commit, and offers a branch
                    self.assertEqual(worktreework.held_work(self.folder), "", name)
                held = worktreework.session_held(self.folder)
                self.assertTrue(held, name)
                self.assertIn("session folder", held)
                self.assertNotIn("create a branch", held)  # a branch in the folder goes with it: no way out there

    def test_the_project_read_misses_a_commit_on_the_branch(self):
        self.file_commit_on_main()
        self.assertEqual(worktreework.held_work(self.folder), "")

    def test_more_than_one_commit_is_counted(self):
        self.file_commit_on_main()
        self.assertIn("holds 2 commits", worktreework.session_held(self.folder))

    def test_one_commit_with_files_has_its_own_text(self):
        self.amended_first_commit_with_a_file()
        self.assertIn("its one commit holds files", worktreework.session_held(self.folder))

    def test_an_untracked_file_is_held_by_the_status_read(self):
        self.write("notes.md")
        self.assertIn("git status lists", worktreework.session_held(self.folder))

    def test_files_a_gitignore_inside_the_folder_ignores_are_held(self):
        self.write("out/result.json")
        self.write("out/.gitignore", "*\n")
        self.assertEqual(worktreework.held_work(self.folder), "")  # the project read: a .gitignore of the tree
        self.assertIn("1 path a .gitignore inside the session folder ignores",
                      worktreework.session_held(self.folder))

    def test_a_file_an_exclude_rule_outside_the_folder_hides_is_not_held(self):
        excludes = os.path.join(self.tmp, "excludes")
        with open(excludes, "w") as fh:
            fh.write(".DS_Store\n")
        git(self.folder, "config", "core.excludesFile", excludes)
        self.write(".DS_Store")
        self.assertEqual(worktreework.session_held(self.folder), "")
        self.assertEqual(worktreework.excluded_untracked(self.folder), 1)  # the caller's note counts it

    def exclude_in_folder(self, *lines):
        with open(os.path.join(self.folder, ".git", "info", "exclude"), "a") as fh:
            fh.write("".join(line + "\n" for line in lines))

    def test_files_the_folders_own_info_exclude_hides_are_held(self):
        self.exclude_in_folder("scratch/")
        self.write("scratch/a.md")
        self.write("scratch/b.md")
        self.assertEqual(worktreework.held_work(self.folder), "")  # the project read: a rule outside the tree's files
        self.assertIn("2 files the session folder's own .git/info/exclude hides",
                      worktreework.session_held(self.folder))

    def test_the_cache_ttl_settings_file_alone_is_not_held(self):
        self.exclude_in_folder("/" + worktreework.CACHE_TTL_FILE)  # the line `orch-cache-ttl apply` adds
        self.write(worktreework.CACHE_TTL_FILE, "{}\n")
        self.assertEqual(worktreework.session_held(self.folder), "")
        self.write(".claude/notes.md")  # the folder it is in is no exception: another file there is work
        self.exclude_in_folder("/.claude/notes.md")
        self.assertIn("1 file the session folder's own .git/info/exclude hides", worktreework.session_held(self.folder))

    def test_a_linked_worktree_of_the_folders_repository_is_held(self):
        git(self.folder, "worktree", "add", "-q", os.path.join(self.tmp, "linked"), "-b", "side")
        self.assertIn("1 other worktree", worktreework.session_held(self.folder))

    def test_a_folder_that_is_no_checkout_is_unreadable(self):
        plain = os.path.join(self.tmp, "plain")
        os.mkdir(plain)
        self.assertIsNone(worktreework.session_held(plain))
        self.assertIsNone(worktreework.session_held(None))

    def test_each_session_read_stubbed_out_misses_its_cases(self):
        """Every read the session check adds is load-bearing: with it answering "nothing", its cases read clean."""
        commits = tuple(n for n in self.COMMITS if n != "detached_commit")  # the project read holds that one too
        cases = {"session_commits": commits, "other_worktrees": ("linked",), "ignored_in_tree": ("ignored",),
                 "excluded_in_folder": ("excluded",)}
        builders = {"linked": lambda: git(self.folder, "worktree", "add", "-q", os.path.join(self.tmp, "linked"),
                                          "-b", "side"),
                    "ignored": lambda: (self.write("out/r.json"), self.write("out/.gitignore", "*\n")),
                    "excluded": lambda: (self.exclude_in_folder("scratch/"), self.write("scratch/r.md"))}
        for attr, names in cases.items():
            for name in names:
                with self.subTest(attr=attr, case=name):
                    self.setUp()
                    (builders.get(name) or getattr(self, name))()
                    with mock.patch.object(worktreework, attr, lambda *_a, **_k: ""):
                        self.assertEqual(worktreework.session_held(self.folder), "", "%s still held" % name)

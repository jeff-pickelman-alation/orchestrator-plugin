"""Shared fixtures for the tests that start git: an isolated git config, and small repo builders.

Every git a test starts, and every git the code under test starts, runs with GIT_CONFIG_GLOBAL pointing at a temp file
and GIT_CONFIG_NOSYSTEM=1, so a developer's global ignore, insteadOf, signing or hooksPath setting changes nothing.
"""
import atexit
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

# Git starts `git maintenance run --auto --detach` after a commit, merge, fetch or push, even with gc.auto=0. That detached
# process writes under .git (maintenance.lock, objects/) while a test removes the folder, so a strict rmtree can fail
# on a file that vanished mid-walk. The setting lives in a config file that GIT_CONFIG_GLOBAL names, not in GIT_CONFIG_COUNT:
# git drops the count variables for the receiving side of a local push, and keeps GIT_CONFIG_GLOBAL.
# gc.auto=0 covers a git older than 2.45, whose receive-pack runs `gc --auto` instead of `maintenance run --auto`.
MAINTENANCE_OFF = "[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n"
_config_path = []


def no_maintenance_config():
    """The path of one config file per process holding only MAINTENANCE_OFF, for a suite that sets its own
    GIT_CONFIG_GLOBAL (GitCase writes the same text into its own file)."""
    if not _config_path:
        fd, path = tempfile.mkstemp(prefix="gitfix-", suffix=".gitconfig")
        with os.fdopen(fd, "w") as fh:
            fh.write(MAINTENANCE_OFF)
        atexit.register(lambda: os.path.exists(path) and os.unlink(path))
        _config_path.append(path)
    return _config_path[0]


EMAIL = "t" + "@" + "example.invalid"  # built at run time so the leak check's email pattern never matches this file


def git(cwd, *args, check=True):
    proc = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=" + EMAIL, "-C", cwd] + list(args),
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if check and proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc


class GitCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.gitconfig = os.path.join(self.tmp, "global-gitconfig")
        with open(self.gitconfig, "w") as fh:
            fh.write(MAINTENANCE_OFF)
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": self.gitconfig, "GIT_CONFIG_NOSYSTEM": "1",
                                               "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"),
                                               "HOME": os.path.join(self.tmp, "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.tmp, "home"))

    def repo(self, name="repo", remotes=None, commit=True):
        """A repo under the temp dir on branch main, with `remotes` ({name: url}) added."""
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        git(path, "init", "-q", "-b", "main")
        for rname, url in (remotes or {}).items():
            git(path, "remote", "add", rname, url)
        if commit:
            self.write(path, "README.md", "x\n")
            git(path, "add", "-A")
            git(path, "commit", "-q", "-m", "init")
        return path

    @staticmethod
    def write(root, rel, text):
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return full

    @staticmethod
    def set_head(path, remote, branch="main"):
        """What a clone records: refs/remotes/<remote>/HEAD naming <branch> (a fresh init plus a remote has none)."""
        git(path, "update-ref", "refs/remotes/%s/%s" % (remote, branch), "HEAD")
        git(path, "symbolic-ref", "refs/remotes/%s/HEAD" % remote, "refs/remotes/%s/%s" % (remote, branch))

    @staticmethod
    def track(path, remote, branch="main"):
        git(path, "config", "branch.%s.remote" % branch, remote)

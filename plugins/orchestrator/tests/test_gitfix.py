"""The git fixture keeps git's background maintenance from starting, so a teardown cannot race it.

A commit, a fetch or a push starts `git maintenance run --auto --detach` unless maintenance.auto is false (gc.auto=0 does not
stop it). The trace file records every command git starts, the receiving side of a local push included, so the checks do not
wait on a process to appear or not. A git without the `maintenance` command starts no such process: the checks then hold
without seeing one. The two suites that set their own GIT_CONFIG_GLOBAL take `gitfix.no_maintenance_config()`; the second
case below runs a push through that same file.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gitfix  # the path insert above comes first


def git_has_maintenance():
    """True when `git maintenance` exists (git 2.29 or later); the probe reads git's own words in the C locale."""
    proc = subprocess.run(["git", "maintenance", "run", "--help"], capture_output=True, stdin=subprocess.DEVNULL,
                          env=dict(os.environ, LC_ALL="C"))
    return b"not a git command" not in proc.stderr


def git_reads_global_config_file():
    """False on git 2.29 to 2.31, which have `maintenance` but do not read GIT_CONFIG_GLOBAL (added in 2.32): the fixture
    cannot work there. The probe uses a key of its own, so a fixture that stops writing its setting still fails."""
    fd, path = tempfile.mkstemp(suffix=".gitconfig")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write("[gitfix]\n\tprobe = yes\n")
        proc = subprocess.run(["git", "config", "--get", "gitfix.probe"], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, env=dict(os.environ, GIT_CONFIG_GLOBAL=path))
        return proc.stdout.strip() == "yes"
    finally:
        os.unlink(path)


class MaintenanceTests(gitfix.GitCase):
    def setUp(self):
        super().setUp()
        self.fixture_works = git_reads_global_config_file()

    def traced(self, work):
        trace = os.path.join(self.tmp, "trace.log")
        with mock.patch.dict(os.environ, {"GIT_TRACE": trace}):
            work()
        with open(trace, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def commit_and_push(self):
        remote = os.path.join(self.tmp, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
        path = self.repo(remotes={"origin": remote})
        gitfix.git(path, "push", "-q", "origin", "main")

    def test_a_commit_through_the_fixture_starts_no_maintenance(self):
        if not self.fixture_works:
            return  # a git that does not read GIT_CONFIG_GLOBAL: the fixture's isolation needs 2.32 or later
        trace = self.traced(self.repo)
        self.assertIn("commit", trace)  # control: the trace saw the commit's own git
        self.assertNotIn("maintenance", trace)

    def test_a_push_through_the_fixture_starts_no_maintenance_in_the_remote_either(self):
        if not self.fixture_works:
            return  # a git that does not read GIT_CONFIG_GLOBAL: the fixture's isolation needs 2.32 or later
        trace = self.traced(self.commit_and_push)
        self.assertIn("built-in: git receive-pack", trace)  # control: the remote's own git ran under this trace
        self.assertNotIn("maintenance", trace)

    def test_the_shared_config_file_for_suites_with_their_own_global_config_stops_it_too(self):
        if not self.fixture_works:
            return  # a git that does not read GIT_CONFIG_GLOBAL: the fixture's isolation needs 2.32 or later
        env = {"GIT_CONFIG_GLOBAL": gitfix.no_maintenance_config()}
        with mock.patch.dict(os.environ, env):
            trace = self.traced(self.commit_and_push)
        self.assertIn("built-in: git receive-pack", trace)
        self.assertNotIn("maintenance", trace)

    def test_the_trace_sees_maintenance_when_the_setting_is_off(self):
        """Control for the checks above: with maintenance.auto unset, a git that has `maintenance` starts it. The
        control's own maintenance does not detach, so nothing outlives the test."""
        if not git_has_maintenance():
            return  # nothing to see, nothing to assert
        config = os.path.join(self.tmp, "control.gitconfig")
        with open(config, "w") as fh:
            fh.write("[maintenance]\n\tautoDetach = false\n")
        env = {"GIT_CONFIG_GLOBAL": config}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("GIT_CONFIG_PARAMETERS", None)  # a caller's `git -c` would set the value too
            self.assertIn("maintenance", self.traced(self.commit_and_push))

    def test_a_push_to_a_bare_remote_starts_maintenance_there_when_only_the_environment_carries_the_setting(self):
        """Control for the push check: GIT_CONFIG_COUNT reaches the pushing side and not the receiving side, so this is
        the shape of fix that leaves the remote's maintenance running."""
        remote = os.path.join(self.tmp, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
        path = self.repo(remotes={"origin": remote})
        config = os.path.join(self.tmp, "control.gitconfig")
        with open(config, "w") as fh:
            fh.write("[maintenance]\n\tautoDetach = false\n")
        env = {"GIT_CONFIG_GLOBAL": config, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "maintenance.auto",
               "GIT_CONFIG_VALUE_0": "false"}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("GIT_CONFIG_PARAMETERS", None)
            trace = self.traced(lambda: gitfix.git(path, "push", "-q", "origin", "main"))
        self.assertIn("built-in: git receive-pack", trace)
        if git_has_maintenance():  # a git before about 2.45 starts `gc --auto` on the receiving side instead
            self.assertTrue("maintenance" in trace or "gc --auto" in trace, trace)


if __name__ == "__main__":
    unittest.main()

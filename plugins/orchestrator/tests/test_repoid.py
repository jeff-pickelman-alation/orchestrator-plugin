"""Tests for orchlib.repoid: remote normalisation, the remote choice, and the personal profile path."""
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from orchlib import repoid
from gitfix import GitCase, git

AT = "@"
TOKEN = "tok3n" + "secret"


def ssh_url(host, path):
    return "git" + AT + host + ":" + path


class NormaliseTests(unittest.TestCase):
    def test_remote_forms_normalise(self):
        want = ("github.com", "example-org", "example-repo")
        forms = {
            "https": "https://github.com/Example-Org/Example-Repo.git",
            "https trailing slash": "https://github.com/example-org/example-repo/",
            "scp ssh": ssh_url("github.com", "Example-Org/Example-Repo.git"),
            "ssh url port 22": "ssh://git" + AT + "github.com:22/example-org/example-repo.git",
            "ssh url no port": "ssh://git" + AT + "github.com/example-org/example-repo.git",
        }
        for name, url in forms.items():
            with self.subTest(name):
                self.assertEqual(repoid.normalise_remote(url), want)
        self.assertEqual(repoid.normalise_remote("https://gitlab.com/group/sub/repo.git"),
                         ("gitlab.com", "group/sub", "repo"))
        azure_ssh = repoid.normalise_remote(ssh_url("ssh.dev.azure.com", "v3/Org/Project/Repo"))
        azure_https = repoid.normalise_remote("https://dev.azure.com/Org/Project/_git/Repo")
        self.assertEqual(azure_ssh, azure_https)
        self.assertEqual(azure_ssh, ("dev.azure.com", "org/project", "repo"))
        for host, owner, repo in (azure_ssh, azure_https):
            self.assertEqual((host + owner + repo), (host + owner + repo).lower())

    def test_repo_name_lowercased(self):
        a = repoid.normalise_remote("https://github.com/Example-Org/Example-Repo")
        b = repoid.normalise_remote("https://github.com/example-org/example-repo")
        self.assertEqual(a, b)

    def test_local_and_file_remotes_fall_back(self):
        for url in ("/srv/git/repo.git", "../sibling", "file:///srv/git/repo.git", "", "C:\\x\\y", "not a url"):
            with self.subTest(url):
                self.assertIsNone(repoid.normalise_remote(url))

    def test_unsafe_parts_fall_back(self):
        for url in ("https://github.com/../repo", "https://github.com/owner/..", "https://github.com/./repo",
                    "https://github.com/owner/."):
            with self.subTest(url):
                self.assertIsNone(repoid.normalise_remote(url))

    def test_a_leading_dot_name_is_an_ordinary_part(self):
        self.assertEqual(repoid.normalise_remote("https://github.com/Example-Org/.github.git"),
                         ("github.com", "example-org", ".github"))
        self.assertEqual(repoid.normalise_remote("https://github.com/.hidden/repo"), ("github.com", ".hidden", "repo"))
        self.assertEqual(repoid.normalise_remote(ssh_url("github.com", "owner/.hidden.git")),
                         ("github.com", "owner", ".hidden"))

    def test_userinfo_stripped(self):
        url = "https://user:%s%sgithub.com/o/r.git" % (TOKEN, AT)
        self.assertNotIn(TOKEN, repoid.strip_userinfo(url))
        self.assertEqual(repoid.strip_userinfo(url), "https://github.com/o/r.git")
        self.assertEqual(repoid.strip_userinfo("https://github.com/o/r.git"), "https://github.com/o/r.git")
        self.assertEqual(repoid.normalise_remote(url), ("github.com", "o", "r"))

    def test_ssh_alias_resolves_hostname(self):
        got = repoid.normalise_remote(ssh_url("work-alias", "o/r.git"), ssh_hostname=lambda alias: "github.com")
        self.assertEqual(got, ("github.com", "o", "r"))

    def test_known_forge_host_not_resolved(self):
        def boom(alias):
            raise AssertionError("ssh_hostname called for a known forge host")
        self.assertEqual(repoid.normalise_remote(ssh_url("github.com", "o/r.git"), ssh_hostname=boom),
                         ("github.com", "o", "r"))

    def test_ssh_443_hostname_maps_back(self):
        fake = subprocess.CompletedProcess([], 0, stdout="user git\nhostname ssh.github.com\nport 443\n", stderr="")
        got = repoid.ssh_hostname("gh-alias", run=lambda *a, **k: fake)
        self.assertEqual(got, "github.com")
        key = repoid.normalise_remote(ssh_url("gh-alias", "o/r.git"), ssh_hostname=lambda a: got)
        self.assertEqual(key, repoid.normalise_remote("https://github.com/o/r"))
        self.assertEqual(repoid.normalise_remote("ssh://git" + AT + "altssh.gitlab.com:443/o/r.git"),
                         ("gitlab.com", "o", "r"))

    def test_ssh_missing_falls_back_to_alias(self):
        with mock.patch.dict(os.environ, {"PATH": os.devnull}):
            self.assertEqual(repoid.ssh_hostname("some-alias"), "some-alias")

    def test_ssh_timeout_falls_back(self):
        def run(*a, **k):
            raise subprocess.TimeoutExpired("ssh", 5)
        self.assertEqual(repoid.ssh_hostname("some-alias", run=run), "some-alias")

    def test_alias_starting_with_dash_not_passed_as_option(self):
        def boom(*a, **k):
            raise AssertionError("ssh run for an option-shaped alias")
        self.assertEqual(repoid.ssh_hostname("-oProxyCommand=x", run=boom), "-oProxyCommand=x")
        seen = []

        def run(argv, **k):
            seen.append((argv, k))
            return subprocess.CompletedProcess(argv, 0, stdout="hostname real.example\n", stderr="")
        self.assertEqual(repoid.ssh_hostname("ordinary", run=run), "real.example")
        argv, kwargs = seen[0]
        self.assertEqual(argv[:3], ["ssh", "-G", "--"])
        self.assertEqual(argv[3], "ordinary")
        self.assertEqual(kwargs["timeout"], 5)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)


class OwnerRepoTests(unittest.TestCase):
    """`valid_owner_repo` keeps a host, an option or a path out of a repo that reaches gh from a file."""

    def test_host_option_and_path_forms_refused(self):
        for value in (ssh_url("h", "x/r"), "https://evil.example/x/r", "h:x/r", "-x/r", "x/-r", "a" + AT + "b/r",
                      "x/r?y", "x/r%2f", "x/r/", "h/x/r", "_x/r", "x/.", "x/..", "x", "", None):
            self.assertFalse(repoid.valid_owner_repo(value), value)

    def test_underscore_owner_accepted(self):
        """A GitHub Enterprise Managed User login is `<handle>_<shortcode>` and can own repositories: `_` gives gh
        no host, option or path meaning, so refusing it only makes such a roster unreadable."""
        for value in ("mona_corp/tool", "x_y/r", "my-org/my_repo.v2-x", "o/.github"):
            self.assertTrue(repoid.valid_owner_repo(value), value)


class ChooseRemoteTests(GitCase):
    def test_gh_resolved_remote_wins(self):
        path = self.repo(remotes={"origin": "https://github.com/me/r.git", "upstream": "https://github.com/team/r.git"})
        git(path, "config", "remote.upstream.gh-resolved", "base")
        self.assertEqual(repoid.choose_remote(path), {"remote": "upstream"})

    def test_template_upstream_not_chosen(self):
        path = self.repo(remotes={"origin": "https://github.com/me/r.git", "upstream": "https://github.com/tpl/r.git"})
        self.set_head(path, "origin")
        self.track(path, "origin")
        self.assertEqual(repoid.choose_remote(path), {"remote": "origin"})

    def test_default_branch_found_through_head_symref(self):
        path = self.repo(remotes={"origin": "https://github.com/me/r.git", "upstream": "https://github.com/team/r.git"})
        self.set_head(path, "upstream")
        self.track(path, "upstream")
        self.assertEqual(repoid.choose_remote(path), {"remote": "upstream"})
        other = self.repo("other", remotes={"origin": "https://github.com/me/r.git",
                                            "upstream": "https://github.com/team/r.git"})
        self.assertEqual(repoid.choose_remote(other), {"ambiguous": ["upstream", "origin"]})

    def test_both_remotes_no_signal_is_ambiguous(self):
        path = self.repo(remotes={"origin": "https://github.com/me/r.git", "upstream": "https://github.com/team/r.git"})
        self.assertEqual(repoid.choose_remote(path), {"ambiguous": ["upstream", "origin"]})
        self.assertIsNone(repoid.personal_profile_path(os.environ, path))
        self.assertEqual(repoid.repo_key(path), {"ambiguous": ["upstream", "origin"]})

    def test_single_remote_used(self):
        path = self.repo(remotes={"fork": "https://github.com/me/r.git"})
        self.assertEqual(repoid.choose_remote(path), {"remote": "fork"})

    def test_origin_alone_with_others_is_origin(self):
        path = self.repo(remotes={"origin": "https://github.com/me/r.git", "backup": "https://github.com/me/b.git"})
        self.assertEqual(repoid.choose_remote(path), {"remote": "origin"})

    def test_no_remote(self):
        self.assertEqual(repoid.choose_remote(self.repo()), {"remote": None})

    def test_git_missing_gives_no_remote(self):
        path = self.repo(remotes={"origin": "https://github.com/me/r.git"})
        with mock.patch.dict(os.environ, {"PATH": os.devnull}):
            self.assertEqual(repoid.choose_remote(path), {"remote": None})


class RepoKeyTests(GitCase):
    def test_the_ssh_alias_lookup_goes_through_the_injected_run(self):
        path = self.repo(remotes={"origin": "git" + AT + "myalias:o/r.git"})
        asked = []

        def run(argv, *args, **kwargs):
            if argv[0] == "ssh":
                asked.append(argv)
                return subprocess.CompletedProcess(argv, 0, stdout="hostname example.org\n", stderr="")
            return subprocess.run(argv, *args, **kwargs)
        key = repoid.repo_key(path, run=run)
        self.assertEqual(len(asked), 1)
        self.assertEqual(key["host"], "example.org")

    def test_profile_path_of_key_refuses_an_ambiguous_key(self):
        with self.assertRaises(ValueError):
            repoid.profile_path_of_key(os.environ, {"ambiguous": ["origin", "upstream"]})
        path = self.repo(remotes={"origin": "https://github.com/o/r.git"})
        key = repoid.repo_key(path)
        self.assertEqual(repoid.profile_path_of_key(os.environ, key), repoid.personal_profile_path(os.environ, path))

    def test_personal_profile_path_reads_the_repo_key_once(self):
        path = self.repo(remotes={"origin": "https://github.com/o/r.git"})
        with mock.patch.object(repoid, "repo_key", wraps=repoid.repo_key) as spy:
            repoid.personal_profile_path(os.environ, path)
        self.assertEqual(spy.call_count, 1)

    def test_userinfo_never_returned(self):
        url = "https://user:%s%sgithub.com/o/r.git" % (TOKEN, AT)
        path = self.repo(remotes={"origin": url})
        key = repoid.repo_key(path)
        self.assertNotIn(TOKEN, repr(key))
        self.assertNotIn(TOKEN, repoid.personal_profile_path(os.environ, path))
        self.assertEqual((key["host"], key["owner"], key["repo"], key["remote"]), ("github.com", "o", "r", "origin"))

    def test_insteadof_rewrite_read_through_get_url(self):
        path = self.repo(remotes={"origin": "gh:o/r"})
        git(path, "config", "url.https://github.com/.insteadOf", "gh:")
        key = repoid.repo_key(path)
        self.assertEqual((key["host"], key["owner"], key["repo"]), ("github.com", "o", "r"))

    def test_local_remote_falls_back_to_path_key(self):
        path = self.repo(remotes={"origin": "../sibling"})
        key = repoid.repo_key(path)
        self.assertIsNone(key["host"])
        self.assertTrue(key["path_key"])
        self.assertRegex(key["path_key"], r"^[a-z0-9.-]+$")
        self.assertEqual(os.path.basename(repoid.personal_profile_path(os.environ, path)), key["path_key"] + ".md")

    def test_unsafe_parts_fall_back_to_path_key(self):
        path = self.repo(remotes={"origin": "https://github.com/owner/..git"})
        self.assertNotIn("host", {k for k, v in repoid.repo_key(path).items() if v})

    def test_dot_github_repo_has_a_personal_file(self):
        path = self.repo(remotes={"origin": "https://github.com/example-org/.github.git"})
        self.assertEqual(repoid.repo_key(path)["repo"], ".github")
        self.assertTrue(repoid.personal_profile_path(os.environ, path).endswith(
            os.path.join("github.com", "example-org", ".github.md")))

    def test_no_remote_falls_back_to_path_key(self):
        path = self.repo()
        key = repoid.repo_key(path)
        self.assertIsNone(key["host"])
        self.assertIn("/_local/", repoid.personal_profile_path(os.environ, path))
        self.assertNotIn("origin", key.get("remote") or "")

    def test_linked_worktree_same_key(self):
        path = self.repo(remotes={"origin": "https://github.com/o/r.git"})
        wt = os.path.join(self.tmp, "wt")
        git(path, "worktree", "add", "-q", "-b", "side", wt)
        self.assertEqual(repoid.repo_key(wt), repoid.repo_key(path))
        plain = self.repo("plain")
        wt2 = os.path.join(self.tmp, "wt2")
        git(plain, "worktree", "add", "-q", "-b", "side", wt2)
        self.assertEqual(repoid.repo_key(wt2), repoid.repo_key(plain))

    def test_subdirectory_same_key(self):
        path = self.repo(remotes={"origin": "https://github.com/o/r.git"})
        sub = os.path.join(path, "a", "b")
        os.makedirs(sub)
        self.assertEqual(repoid.repo_key(sub), repoid.repo_key(path))
        plain = self.repo("plain2")
        sub2 = os.path.join(plain, "a", "b")
        os.makedirs(sub2)
        self.assertEqual(repoid.repo_key(sub2), repoid.repo_key(plain))

    def test_personal_path_honours_config_dir(self):
        path = self.repo(remotes={"origin": "https://github.com/Example-Org/Example-Repo.git"})
        cfg = os.path.join(self.tmp, "elsewhere")
        got = repoid.personal_profile_path({"CLAUDE_CONFIG_DIR": cfg}, path)
        self.assertEqual(got, os.path.join(cfg, "orchestrator-profiles", "github.com", "example-org", "example-repo.md"))
        home = os.path.join(self.tmp, "fakehome")
        with mock.patch.dict(os.environ, {"HOME": home}):
            default = repoid.personal_profile_path({}, path)
        self.assertEqual(default, os.path.join(home, ".claude", "orchestrator-profiles", "github.com",
                                               "example-org", "example-repo.md"))

    def test_subgroup_owner_is_nested_in_path(self):
        path = self.repo(remotes={"origin": "https://gitlab.com/group/sub/repo.git"})
        got = repoid.personal_profile_path({"CLAUDE_CONFIG_DIR": "/c"}, path)
        self.assertEqual(got, "/c/orchestrator-profiles/gitlab.com/group/sub/repo.md")


if __name__ == "__main__":
    unittest.main()

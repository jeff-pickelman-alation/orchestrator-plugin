"""A repo's identity and the path of its per-repo personal profile.

The identity is the host, owner and repo of the remote the team's pull requests go to, normalised so every worktree,
subdirectory and seat of a repo gets the same key. Nothing returned holds a remote's URL: userinfo (`user:token@`) is
stripped before anything is parsed, and the key is the parsed parts, never the URL.
"""
from __future__ import annotations

import os
import re
import subprocess
from urllib.parse import urlsplit

from . import config

KNOWN_FORGE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "dev.azure.com", "ssh.dev.azure.com")
SSH_443_HOSTS = {"ssh.github.com": "github.com", "altssh.gitlab.com": "gitlab.com"}
AZURE_SSH_HOST = "ssh.dev.azure.com"
GIT_TIMEOUT = 10
SSH_TIMEOUT = 5
_PROFILES_DIR = "orchestrator-profiles"


def run_git(cwd, args, run=subprocess.run):
    """The completed `git -C <cwd> <args>` (text, no stdin, a timeout). A git that is missing or cannot start gives a
    result with returncode 127, and one that outlives the timeout gives 124 (the shell's conventions), so the caller
    reads one thing, `returncode`, and a failure is never mistaken for a value."""
    argv = ["git", "-C", cwd] + list(args)
    try:
        return run(argv, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                   timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, stdout="", stderr="")
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(argv, 127, stdout="", stderr="")


def git_out(cwd, args, run=subprocess.run):
    """Stripped stdout of a git call that exited 0, else None."""
    proc = run_git(cwd, args, run)
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip()


def strip_userinfo(url):
    """`url` without any `user[:password]@` after a scheme `://`. An scp-style `git@host:path` has no scheme and keeps
    its user, which is not a credential and never leaves this module."""
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]*@", r"\1", url)


def ssh_hostname(alias, run=subprocess.run):
    """The real host behind an ssh alias, from `ssh -G`. The alias comes back unchanged on any failure, and an alias
    that starts with `-` is never passed to ssh (it would read as an option). `ssh -G` evaluates the user's own ssh
    config (`Match exec` included) and only for a host that is not already a known forge host: the same config every
    `git fetch` over that remote already evaluates, so detection runs nothing the person's own git would not."""
    if alias.startswith("-"):
        return alias
    try:
        proc = run(["ssh", "-G", "--", alias], capture_output=True, text=True, errors="replace",
                   stdin=subprocess.DEVNULL, timeout=SSH_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return alias
    if proc.returncode != 0:
        return alias
    for line in (proc.stdout or "").splitlines():
        if line.startswith("hostname "):
            host = line.split(None, 1)[1].strip().lower()
            return SSH_443_HOSTS.get(host, host) or alias
    return alias


_SCP = re.compile(r"^(?:[^@/:\s]+@)?([^@/:\s]+):(?!//)(.+)$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_SSH_SCHEMES = ("ssh", "git+ssh", "ssh+git")
# A GitHub `<owner>/<repo>` and nothing more: gh reads `--repo h/o/r`, `git@h:o/r` or a URL as another host, so a value
# that reaches gh from a file (a roster row) holds no host, no `@`, no `:` and no leading `-`. The owner takes `_`
# (a GitHub Enterprise Managed User login is `<handle>_<shortcode>`), which means nothing to gh's host parsing.
_OWNER_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9._][A-Za-z0-9._-]*", re.ASCII)


def valid_owner_repo(value):
    """Whether `value` is a plain `<owner>/<repo>` (never `.` or `..` as the repo, which would leave a state folder)."""
    return (isinstance(value, str) and _OWNER_REPO.fullmatch(value) is not None
            and value.split("/")[1] not in (".", ".."))


def _split_remote(url):
    """(host, path, is_ssh) for a remote URL, or None when it is a local path, a `file://` URL or unparseable."""
    url = url.strip()
    if not url or url.startswith(("/", ".", "~")) or "\\" in url:
        return None
    if "://" in url:
        try:
            parts = urlsplit(strip_userinfo(url))
            host = (parts.hostname or "").lower()
        except ValueError:
            return None
        if parts.scheme.lower() not in ("http", "https", "git") + _SSH_SCHEMES or not host:
            return None
        return host, parts.path, parts.scheme.lower() in _SSH_SCHEMES
    match = _SCP.match(url)
    if not match:
        return None
    return match.group(1).lower(), "/" + match.group(2), True


def normalise_remote(url, ssh_hostname=ssh_hostname):
    """(host, owner, repo), all lowercase with `.git` and a trailing `/` dropped, or None for a local path, a `file://`
    URL, an unparseable URL or a path part that is `..` or starts with `.`. The owner is every path part but the last
    (GitLab subgroups; Azure's `org/project`). `ssh_hostname(alias)` resolves an ssh alias, and is called only when the
    literal host is not a known forge host."""
    split = _split_remote(url or "")
    if split is None:
        return None
    host, path, is_ssh = split
    if is_ssh and host in SSH_443_HOSTS:
        host = SSH_443_HOSTS[host]
    elif is_ssh and host not in KNOWN_FORGE_HOSTS:
        host = (ssh_hostname(host) or host).lower()
    if not _HOST.match(host):
        return None
    parts = [p for p in path.lower().split("/") if p]
    if host in ("dev.azure.com", AZURE_SSH_HOST):
        host = "dev.azure.com"
        if parts[:1] == ["v3"]:
            parts = parts[1:]
        parts = [p for p in parts if p != "_git"]
    if parts and parts[-1].endswith(".git"):
        parts[-1] = parts[-1][:-4]
    if len(parts) < 2 or any(p in (".", "..") for p in parts):
        return None
    return host, "/".join(parts[:-1]), parts[-1]


def _remotes(cwd, run):
    out = git_out(cwd, ["remote"], run)
    return [name for name in (out or "").splitlines() if name]


def _gh_resolved(cwd, remotes, run):
    """Remotes `gh` marked as the base (`remote.<name>.gh-resolved` = `base`, set by `gh repo set-default`)."""
    out = git_out(cwd, ["config", "--get-regexp", r"^remote\..*\.gh-resolved$"], run) or ""
    found = []
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        match = re.match(r"^remote\.(.+)\.gh-resolved$", key)
        if match and value.strip() == "base" and match.group(1) in remotes:
            found.append(match.group(1))
    return found


def head_branch(cwd, remote, run=subprocess.run):
    """The branch a remote's `refs/remotes/<remote>/HEAD` symref names, or None (a fresh init plus a remote has none)."""
    out = git_out(cwd, ["symbolic-ref", "-q", "refs/remotes/%s/HEAD" % remote], run)
    prefix = "refs/remotes/%s/" % remote
    if out and out.startswith(prefix) and len(out) > len(prefix):
        return out[len(prefix):]
    return None


def _tracking(cwd, remotes, run):
    """Remotes whose default branch (its HEAD symref) is a local branch that tracks that remote."""
    found = []
    for remote in remotes:
        branch = head_branch(cwd, remote, run)
        if branch and git_out(cwd, ["config", "--get", "branch.%s.remote" % branch], run) == remote:
            found.append(remote)
    return found


def choose_remote(cwd, run=subprocess.run):
    """`{"remote": <name>}`, `{"remote": None}` (no remote) or `{"ambiguous": [<name>, ...]}`.

    In order: the remote `gh` marked as the base; the remote the local default branch tracks; `origin`, or the only
    remote. `upstream` is never guessed: a fork or template repo often keeps one the team never opens PRs against.
    With `upstream` and `origin` both present and neither signal settling it, the answer is ambiguous."""
    remotes = _remotes(cwd, run)
    if not remotes:
        return {"remote": None}
    if len(remotes) == 1:
        return {"remote": remotes[0]}
    for signal in (_gh_resolved(cwd, remotes, run), _tracking(cwd, remotes, run)):
        if len(signal) == 1:
            return {"remote": signal[0]}
    if "upstream" in remotes and "origin" in remotes:
        return {"ambiguous": ["upstream", "origin"]}
    if "origin" in remotes:
        return {"remote": "origin"}
    return {"ambiguous": sorted(remotes)}


def _slug(text):
    return re.sub(r"[^a-z0-9.-]", "-", text.lower())


def _path_key(cwd, run):
    """A key from the main checkout's path, for a repo with no usable remote: the slug of the realpath of the common
    git dir's parent (`git rev-parse --git-common-dir` is resolved against the directory it ran in)."""
    common = git_out(cwd, ["rev-parse", "--git-common-dir"], run)
    if common:
        base = os.path.realpath(os.path.join(cwd, common))
        top = os.path.dirname(base) if os.path.basename(base) == ".git" else base
    else:
        top = os.path.realpath(cwd)
    return _slug(top)


def main_checkout_name(cwd, run=subprocess.run):
    """The folder name of the main checkout (never a path), for naming a repo that has no remote."""
    common = git_out(cwd, ["rev-parse", "--git-common-dir"], run)
    base = os.path.realpath(os.path.join(cwd, common)) if common else os.path.realpath(cwd)
    if os.path.basename(base) == ".git":
        base = os.path.dirname(base)
    return os.path.basename(base)


def repo_key(cwd, remote=None, run=subprocess.run):
    """`{"host", "owner", "repo", "remote", "source"}`; or `{"host": None, "path_key", "remote", "source"}` for no
    remote or an unusable URL; or `{"ambiguous": [...]}`. `remote` is the name, and nothing returned holds a URL."""
    if remote is None:
        chosen = choose_remote(cwd, run)
        if "ambiguous" in chosen:
            return {"ambiguous": chosen["ambiguous"]}
        remote = chosen["remote"]
    if remote is not None:
        url = git_out(cwd, ["remote", "get-url", remote], run)  # get-url applies insteadOf rewrites
        parsed = normalise_remote(strip_userinfo(url), lambda alias: ssh_hostname(alias, run)) if url else None
        if parsed:
            return {"host": parsed[0], "owner": parsed[1], "repo": parsed[2], "remote": remote,
                    "source": "git remote get-url %s" % remote}
    return {"host": None, "path_key": _path_key(cwd, run), "remote": remote,
            "source": "git rev-parse --git-common-dir"}


def personal_profile_path(env, cwd, remote=None, run=subprocess.run):
    """`<config dir>/orchestrator-profiles/<host>/<owner>/<repo>.md`, or `.../_local/<path_key>.md` when the repo has
    no usable remote; None when the remote is ambiguous. Every worktree and seat of a repo gets the same path."""
    key = repo_key(cwd, remote, run)
    if "ambiguous" in key:
        return None
    return profile_path_of_key(env, key)


def profile_path_of_key(env, key):
    """The personal profile path for a key `repo_key` already returned. A caller that checked the key passes it here, so
    the repo is read once: a second read can disagree with the first. Raises ValueError for an ambiguous key."""
    if "ambiguous" in key:
        raise ValueError("an ambiguous key has no personal profile path")
    base = os.path.join(config.config_dir(env), _PROFILES_DIR)
    if key["host"] is None:
        return os.path.join(base, "_local", key["path_key"] + ".md")
    return os.path.join(base, key["host"], *key["owner"].split("/"), key["repo"] + ".md")

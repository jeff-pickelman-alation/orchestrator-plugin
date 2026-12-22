"""Whether a workspace's branch is safe to delete once its workspace is archived, and the delete itself.

A branch is safe when every commit on it is reachable from a remote ref: `git rev-list <branch> --not --remotes` prints
nothing, after the remote is fetched. The fetch prunes, so a remote branch deleted without a merge does not leave a
stale remote-tracking ref that vouches for commits the remote no longer holds. A squash merge that deleted the remote
branch leaves the branch's commits on the forge only under the pull request's head ref, so `assess` takes the pull
request numbers, fetches each head into a remote-tracking ref of its own for the length of the check, and counts it.
With no number the plain check applies: a squash-merged branch is kept with the reason, never guessed safe. Only the
fetched remote's tracking refs count: another remote's ref may be stale, since nothing refreshed it, and a remote git
does not know keeps the branch before any count. The remote's default branch is never deleted, whatever is on a remote.

The remote is the branch's upstream. `git push -u <url> <branch>` records a URL there, not a remote name, so a URL is
mapped to the configured remote that names the same repository (`remote_of`). A URL no remote matches falls back to
`origin`, which is safe: the mapping only picks which remote is fetched, and deletion still needs every commit on a ref
that fetch just wrote. Forms not mapped (they fall back the same way): a relative path, a URL that is itself an
`insteadOf` alias.

`gh` is started here on purpose: the core plugin's one-runner rule (`test_gh_runner`) covers the core plugin only, and
this plugin installs separately.

No argument parsing and no exits here: `assess` returns a `Verdict`, `delete` returns None or one line saying why git
refused, and the caller prints.
"""
import json
import os
import re
import subprocess

GIT_TIMEOUT = 120
OPTION_SHAPED = "an option-shaped branch or remote name is never passed to git"
PR_NAMESPACE = "refs/remotes/orch-pr"  # outside refs/remotes/<remote>/, so the pruning fetch never deletes it


class Verdict(object):
    """`delete`: True when the branch may be deleted; `reason`: why not, or why so (one line)."""

    def __init__(self, delete, reason):
        self.delete = delete
        self.reason = reason


# The variables git reads as "use this repo, index, object store or history, not the folder's own" (`git rev-parse
# --local-env-vars` on git 2.54, which `local_env_vars` also asks the running git for), plus GIT_NAMESPACE. A caller that
# exported one (a hook run inside another repo, a shell with GIT_DIR set) would make every read here describe that repo.
REDIRECTING = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_DIR", "GIT_GRAFT_FILE",
               "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NAMESPACE", "GIT_NO_REPLACE_OBJECTS",
               "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE", "GIT_WORK_TREE")
# Kept: config given on the command line of an outer git reaches the child this way (a container's safe.directory, a
# credential helper the branch step's fetch needs); a core.worktree given this way is `worktreework`'s toplevel check's to
# catch. GIT_CEILING_DIRECTORIES and GIT_CONFIG_GLOBAL are not on git's list and pass through.
CONFIG_CARRIERS = ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")
_LOCAL_ENV = []


def local_env_vars():
    """The variables `git` drops from a child's environment: REDIRECTING and whatever the installed git adds to it."""
    if not _LOCAL_ENV:
        names = set(REDIRECTING)
        env = dict((k, v) for k, v in os.environ.items() if k not in names)
        try:
            proc = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, timeout=GIT_TIMEOUT,
                                  stdin=subprocess.DEVNULL, env=env)
            if proc.returncode == 0:
                names.update(proc.stdout.decode("ascii", "replace").split())
        except (OSError, subprocess.TimeoutExpired):
            pass
        _LOCAL_ENV.append(frozenset(names - set(CONFIG_CARRIERS)))
    return _LOCAL_ENV[0]


def decoded(data):
    """git's output as text that never fails to decode: a byte that is not UTF-8 (a Latin-1 path) becomes a lone
    surrogate, which `subprocess` and `encode(..., "surrogateescape")` turn back into the same byte."""
    return (data or b"").decode("utf-8", "surrogateescape")


# Settings every call takes, ahead of its subcommand. The repos this runner reads are a seat's worktree and the repo it
# shares a `.git/config` and `hooks/` with, both writable by the seat, and a command named there runs as the caller:
# `core.fsmonitor` names one that every call which reads or refreshes the index runs (ls-files, status, update-index,
# switch, diff, fetch), whether or not the index carries the fsmonitor extension; `hooks/` holds scripts git runs on its
# own, `switch` its post-checkout one among them. No call here needs either. A `-c` on the command line outranks the
# config files and the GIT_CONFIG_* variables. The hooks a config names have no such single switch: `config_hooks_off`.
# A checked-out submodule has a config of its own, whose hooks `config_hooks_off` does not read. Two rules keep git from
# running them: `GIT_OPTIONAL_LOCKS=0` (`git`), so no call refreshes a submodule's index (its `post-index-change` hook ran
# on a branch switch), and `--no-recurse-submodules` on each fetch, which outranks every config key that says to recurse.
# Not covered: a content filter an attributes file names, which status runs on purpose to compare a file with the index
# (`worktreework`), and the commands a fetch reads from config (`core.sshCommand`, `remote.<name>.uploadpack`,
# `core.alternateRefsCommand`, a credential helper).
PINNED = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")


def config_hooks_off(keys, env):
    """The variables that turn off every hook in `keys`, the NUL-separated `hook.*` names a config holds. Git 2.54 also
    runs `hook.<name>.command` on each `hook.<name>.event`, which `core.hooksPath` does not reach (observed on `switch`,
    `update-ref` and `fetch`). Variables and not `-c`, whose key ends at the first `=`, which a hook's name may hold.
    They follow the ones `env` already carries, and outrank the config files."""
    names = sorted(set(key[len("hook."):key.rindex(".")] for key in keys.split("\0") if key.count(".") >= 2))
    if not names:
        return {}
    start = int(env.get("GIT_CONFIG_COUNT") or 0)
    off = {"GIT_CONFIG_COUNT": str(start + len(names))}
    for i, name in enumerate(names, start):
        off["GIT_CONFIG_KEY_%d" % i] = "hook.%s.enabled" % name
        off["GIT_CONFIG_VALUE_%d" % i] = "false"
    return off


def git(repo, *args, stdin=None, env=None):
    """`git -C <repo> <PINNED> <args>` as a CompletedProcess with text output (`decoded`, line ends as git wrote them); a
    git that cannot start or times out is exit 127 / 124. `stdin`: text fed to git, else none. `env`: variables set for
    this call on top of the caller's environment, from which `local_env_vars` are dropped first. A `git config` read
    comes before each call, for the hooks `config_hooks_off` turns off; when it fails (a config git cannot parse), its
    result is returned and the call does not run."""
    child = dict((k, v) for k, v in os.environ.items() if k not in local_env_vars())
    child["GIT_TERMINAL_PROMPT"] = "0"  # no tty prompt: a remote that asks for credentials is "could not fetch"
    child["GIT_OPTIONAL_LOCKS"] = "0"  # no index refresh, a submodule's included (above PINNED)
    child.update(env or {})
    hooks = _run(repo, ("config", "-z", "--name-only", "--get-regexp", r"^hook\."), None, child)
    if hooks.returncode not in (0, 1):  # 1: the config names none
        return hooks
    child.update(config_hooks_off(hooks.stdout, child))
    return _run(repo, args, stdin, child)


def _run(repo, args, stdin, child):
    feed = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin.encode("utf-8", "surrogateescape")}
    try:
        proc = subprocess.run(["git", "-C", repo] + list(PINNED) + list(args), capture_output=True, timeout=GIT_TIMEOUT,
                              env=child, **feed)
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", "could not run git: %s" % exc)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "timed out after %ss" % GIT_TIMEOUT)
    return subprocess.CompletedProcess(proc.args, proc.returncode, decoded(proc.stdout), decoded(proc.stderr))


def one_line(text, fallback):
    lines = (text or "").strip().splitlines()
    return lines[-1].strip() if lines else fallback


def repo_of(worktree):
    """The absolute git dir shared by `worktree` and the repo it was added from (it outlives the worktree folder), or
    None when `worktree` is not a readable checkout."""
    if not worktree or not os.path.isdir(worktree):
        return None
    proc = git(worktree, "rev-parse", "--git-common-dir")
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return os.path.realpath(os.path.join(worktree, proc.stdout.strip()))


def current_branch(worktree):
    """The branch `worktree` has checked out, None when detached or unreadable."""
    if not worktree or not os.path.isdir(worktree):
        return None
    proc = git(worktree, "branch", "--show-current")
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name or None


def url_key(url):
    """What names a repository in `url`, for comparing two spellings of it: (host lower-cased, path) with the scheme,
    the user, an ssh port, a trailing `/` and `.git` dropped; a local path or `file://` URL is its real path."""
    url = url.strip()
    if url.startswith("file://"):
        url = url[len("file://"):]
    if url.startswith("/"):
        return ("", os.path.realpath(url).rstrip("/"))
    match = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)(?::\d+)?(/.*)?$", url, re.I)
    if not match:
        match = re.match(r"^(?:[^@/:]*@)?([^/:]+):(.*)$", url)  # scp form: [user@]host:path
    if not match:
        return None
    path = (match.group(2) or "").strip("/")
    if path.endswith(".git"):
        path = path[:-len(".git")]
    return (match.group(1).lower(), path.rstrip("/"))


def remote_names(repo):
    proc = git(repo, "remote")
    return proc.stdout.split() if proc.returncode == 0 else []


def remote_urls(repo, name):
    """Every fetch and push URL of remote `name`: as configured and as git rewrites them (`insteadOf`)."""
    urls = []
    for args in (("config", "--get-all", "remote.%s.url" % name), ("config", "--get-all", "remote.%s.pushurl" % name),
                 ("remote", "get-url", "--all", name), ("remote", "get-url", "--push", "--all", name)):
        proc = git(repo, *args)
        if proc.returncode == 0:
            urls.extend(line.strip() for line in proc.stdout.splitlines() if line.strip())
    return urls


def remote_of(repo, branch):
    """The remote the branch tracks: its upstream when that is a remote name, the remote whose URL names the same
    repository when the upstream is a URL (`origin` first), else `origin`."""
    proc = git(repo, "config", "--get", "branch.%s.remote" % branch)
    upstream = proc.stdout.strip() if proc.returncode == 0 else ""
    if not upstream or upstream == ".":
        return "origin"
    names = remote_names(repo)
    if upstream in names or upstream.startswith("-"):
        return upstream  # an option-shaped value is returned as it is, so `assess` refuses it by name
    key = url_key(upstream)
    if key is not None:
        # an option-shaped remote name is never passed to git (`git remote get-url --all <name>` reads it as an option)
        for name in sorted((n for n in names if not n.startswith("-")), key=lambda n: n != "origin"):
            if any(url_key(url) == key for url in remote_urls(repo, name)):
                return name
    return "origin"


def worktrees(repo):
    """[(path, branch ref or None, prunable)] for every worktree of `repo`'s repository, as `git worktree list
    --porcelain` names them; None when git cannot list them."""
    proc = git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        return None
    found = []
    for block in (proc.stdout or "").split("\n\n"):
        path, on, prunable = None, None, False
        for line in block.splitlines():
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("branch "):
                on = line[len("branch "):]
            elif line.startswith("prunable"):
                prunable = True
        if path:
            found.append((path, on, prunable))
    return found


def checkouts(repo, branch):
    """[(path, prunable)] for every worktree that has `branch` checked out."""
    return [(os.path.realpath(path), prunable) for path, on, prunable in worktrees(repo) or []
            if on == "refs/heads/" + branch]


def unique_commits(repo, branch, remote, with_prs=False):
    """The count of commits on `branch` that no tracking ref of `remote` (and, with `with_prs`, no fetched pull request
    head) holds, None when git cannot say."""
    held = ["--remotes=" + remote] + (["--remotes=" + PR_NAMESPACE.rsplit("/", 1)[1]] if with_prs else [])
    proc = git(repo, "rev-list", "--count", "refs/heads/" + branch, "--not", *held)
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return None


def commits_phrase(count):
    return "%d commit%s on no remote ref" % (count, "" if count == 1 else "s")


def fetch_pr_heads(repo, remote, numbers):
    """Fetch each pull request head into `PR_NAMESPACE`; a head that cannot be fetched is skipped (the plain check
    then decides)."""
    for number in numbers:
        git(repo, "fetch", "--no-recurse-submodules", "--quiet", remote, "+refs/pull/%d/head:%s/%d" % (number, PR_NAMESPACE, number))


def drop_pr_heads(repo):
    proc = git(repo, "for-each-ref", "--format=%(refname)", PR_NAMESPACE)
    for ref in proc.stdout.split():
        git(repo, "update-ref", "-d", ref)


def default_branch(repo, remote):
    """The branch `remote`'s HEAD names (`origin/HEAD`), else None."""
    proc = git(repo, "symbolic-ref", "--short", "refs/remotes/%s/HEAD" % remote)
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name[len(remote) + 1:] if name.startswith(remote + "/") else None


def assess(repo, branch, pr_numbers=None, own_worktree=None):
    """Say whether `branch` of `repo` may be deleted.

    `pr_numbers`: a callable returning the pull request numbers of the branch, called only when the plain check finds a
    commit on no remote ref. `own_worktree`: the one worktree allowed to hold the branch (the caller's own, which it
    detaches before the delete); any other checkout keeps the branch."""
    if branch.startswith("-"):
        return Verdict(False, OPTION_SHAPED)
    if git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch).returncode != 0:
        return Verdict(False, "no such branch in the repository")
    own = os.path.realpath(own_worktree) if own_worktree else None
    for path, prunable in checkouts(repo, branch):
        if path == own:
            continue
        if prunable:
            return Verdict(False, "a worktree entry for %s remains though its folder is gone: run `git worktree prune`,"
                                  " then delete the branch" % path)
        return Verdict(False, "checked out in the worktree at %s" % path)
    remote = remote_of(repo, branch)
    if remote.startswith("-"):
        return Verdict(False, OPTION_SHAPED)
    if branch in (default_branch(repo, remote), "main", "master"):
        return Verdict(False, "the default branch is never deleted")
    count, why = only_copies(repo, branch, remote, pr_numbers)
    if why:
        return Verdict(False, why)
    if count:
        return Verdict(False, commits_phrase(count))
    return Verdict(True, "every commit is on a remote ref")


def only_copies(repo, branch, remote, pr_numbers=None):
    """(count, None): how many commits of `branch` no ref of `remote` holds, after a pruning fetch of it; or (None, why)
    when that cannot be said. `pr_numbers`: as in `assess`. The one count both a branch delete and the archive guard's
    launch route rest on."""
    if branch.startswith("-") or remote.startswith("-"):
        return None, OPTION_SHAPED
    drop_pr_heads(repo)  # a ref a killed run left would vouch for commits no remote holds
    if git(repo, "remote", "get-url", remote).returncode != 0:
        return None, "no remote named %s to fetch" % remote  # its leftover tracking refs would vouch unfetched
    fetched = git(repo, "fetch", "--no-recurse-submodules", "--quiet", "--prune", remote,
                  "+refs/heads/*:refs/remotes/%s/*" % remote)
    if fetched.returncode != 0:
        return None, "could not fetch %s: %s" % (remote, one_line(fetched.stderr, fetched.returncode))
    try:
        count = unique_commits(repo, branch, remote)
        if count and pr_numbers is not None:
            numbers = pr_numbers()
            if numbers:
                fetch_pr_heads(repo, remote, numbers)
                count = unique_commits(repo, branch, remote, with_prs=True)
    finally:
        drop_pr_heads(repo)
    if count is None:
        return None, "could not count the commits on no remote ref"
    return count, None


def delete(repo, branch, detach_in=None):
    """Delete `branch`; None when done, else one line saying why git refused. `detach_in`: a worktree that has the
    branch checked out, detached first (the caller's own, since git will not delete a checked-out branch)."""
    if branch.startswith("-"):
        return OPTION_SHAPED
    if detach_in:
        proc = git(detach_in, "switch", "--detach")
        if proc.returncode != 0:
            return "could not detach %s: %s" % (detach_in, one_line(proc.stderr, proc.returncode))
    proc = git(repo, "branch", "-D", "--", branch)
    if proc.returncode != 0:
        if detach_in:
            git(detach_in, "switch", "--ignore-other-worktrees", branch)  # leave the worktree where it was
        return one_line(proc.stderr, "git branch -D exited %s" % proc.returncode)
    return None


def merged_pr_numbers(repo, branch, run=None):
    """The numbers of the merged pull requests whose head branch is `branch`, read from the forge. Any failure (no
    `gh`, a failed call, output that is not a list of numbers) is []: the plain check applies."""
    cmd = ["gh", "pr", "list", "--state", "merged", "--head", branch, "--json", "number", "--limit", "20"]
    if os.path.basename(repo.rstrip("/")) == ".git":
        repo = os.path.dirname(repo.rstrip("/"))  # `gh` reads the forge from a checkout, not from inside the git dir
    try:
        if run is None:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT, cwd=repo)
        else:
            proc = run(cmd, cwd=repo)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    return [row["number"] for row in rows if isinstance(row, dict) and isinstance(row.get("number"), int)]

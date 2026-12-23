"""Whether a worktree holds work that archiving its workspace could lose, read so that no git setting the worktree
carries hides it. `orch-close` refuses an archive on it (`closeguard._archive`).

A plain `git status --porcelain` reads clean in cases that still hold work, and each has its own read here:
- the folder may not be the repo git reads: its `.git` file gone inside an outer repo that ignores it, or a
  `core.worktree` in its config naming another folder. `git rev-parse --show-toplevel` must name the folder itself;
- `status.showUntrackedFiles=no` and a submodule's `ignore` setting hide changes: the status runs with
  `--untracked-files=normal --ignore-submodules=none`, which outrank any config, with the untracked cache off (it does
  not answer for the disk) and with `--no-optional-locks` (it never takes the index lock from a live session in that
  worktree);
- status never compares a file marked skip-worktree or assume-unchanged with the disk: a copy of the index with both
  flags cleared is read by the same status, so git's own comparison (its filters, its CRLF rule) decides. A flagged
  file absent from disk is not work: a sparse checkout removes the files outside its cone, and their content is in the
  index;
- commits on a detached HEAD that no ref holds go with the folder: `rev-list HEAD --not` every ref under `refs/` but
  the worktree's own (`refs/worktree/`, `refs/bisect/`, `refs/rewritten/`, kept in the worktree's git dir) counts them.
  A commit pushed by URL with no remote-tracking ref counts too: nothing local says it is pushed, and a branch on it
  is the way out. Commits on a branch stay with the branch, which the archive keeps (`branchdelete` judges its delete;
  the launch route of `closeguard` refuses a branch holding one).
The git runner is `branchdelete.git`, which drops the variables that would point git at another repo and turns off, on
every call, the fsmonitor command (also not an answer for the disk) and the hooks the seat's config or hooks folder names
(`branchdelete.PINNED`, `branchdelete.config_hooks_off`). A content filter still runs, because the status needs it to
compare a file with the index.

Not read: ignored files (the archive keeps the folder for the host's 15 days, and copying out ignored only-copies is a
close-out condition the orchestrator checks, `paradev-adapter` `references/archive.md`), except that
`excluded_untracked` counts the untracked files an exclude rule outside the tree's `.gitignore` files hides, for a note;
a mode change under `core.fileMode=false`; commits reachable only from the worktree's HEAD reflog; and work inside a
submodule that its gitlink records.

`held_work(path)` returns None when the worktree cannot be read, "" when it holds nothing, else one line saying what it
holds. No argument parsing and no exits.

A session workspace (`paradevws.is_session`) is read by `session_held` instead. Its folder is a repository of its own:
the `.git` folder is inside it, the host makes one commit with an empty tree on `main`, and there is no remote. So the
project reasoning above does not hold there: a commit on a branch, a stash, a tag, another worktree's branch and index,
all live in the folder's own `.git` and go with the folder. Nothing in a session folder is kept by a reviewed tree
either, so a file a `.gitignore` inside it ignores counts as work too, and so does one the folder's own `info/exclude`
hides, since that file is inside the folder as well; only the file `orch-cache-ttl` and `orch-seat-mcp` write and exclude there is
left out (`CACHE_TTL_FILE`). What stays unread there: commits reachable only
from a reflog (an amend or a reset leaves one; reading it would refuse after every amend) and a commit message (an
amended empty first commit with another message reads as the host's).
"""
import os
import shutil
import tempfile

import branchdelete
import paradevws

STATUS = ("--no-optional-locks", "-c", "core.untrackedCache=false", "status", "--porcelain", "--ignore-submodules=none")
PER_WORKTREE_REFS = ("refs/worktree/*", "refs/bisect/*", "refs/rewritten/*")
FLAGS = ("--no-skip-worktree", "--no-assume-unchanged")  # one call each: update-index applies only one mark per call
# The settings file `orch-cache-ttl apply` and `orch-seat-mcp set` write into a seat's folder and add to its
# `info/exclude`. The core plugin names it too (`settingsmerge.LOCAL_SETTINGS_REL`); a preset cannot import the core.
# Their resets run after the archive (`references/archive.md`), so counting it as work would refuse every archive of a
# seat that took the 1h TTL or had a server switched off.
CACHE_TTL_FILE = ".claude/settings.local.json"


def _plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def readable(path):
    """True when `path` is a folder git reads as its own work tree (`reads_own_folder`)."""
    return bool(path) and os.path.isdir(path) and reads_own_folder(path)


def others(path, *flags):
    """The untracked paths `git ls-files --others` lists in `path` with `flags`, None when git cannot list them."""
    proc = branchdelete.git(path, "--no-optional-locks", "ls-files", "--others", "-z", *flags)
    if proc.returncode != 0:
        return None
    return [name for name in proc.stdout.split("\0") if name]


def reads_own_folder(path):
    """True when git, run in `path`, reads `path` as its work tree: the same folder on disk, not the same spelling (a
    case-insensitive volume prints the on-disk case, which a host-recorded path need not share)."""
    proc = branchdelete.git(path, "rev-parse", "--show-toplevel")
    top = proc.stdout.strip()
    return proc.returncode == 0 and bool(top) and paradevws.same_dir(top, path)


def status_lists(path):
    """True when the hardened status lists a change or an untracked file, None when it cannot run."""
    proc = branchdelete.git(path, *(STATUS + ("--untracked-files=normal",)))
    if proc.returncode != 0:
        return None
    return bool(proc.stdout.strip())


def flagged_paths(path):
    """The path of every index entry marked skip-worktree (`S`) or assume-unchanged (a lower-case tag), None when the
    index cannot be read."""
    proc = branchdelete.git(path, "ls-files", "-v", "-z")
    if proc.returncode != 0:
        return None
    found = []
    for record in proc.stdout.split("\0"):
        tag, sep, name = record.partition(" ")
        if sep and name and (tag == "S" or tag.islower()):
            found.append(name)
    return found


def changed_in(status_z, names):
    """How many of `names` a `status --porcelain -z` output shows changed on disk; a deletion is not counted."""
    count, records, wanted = 0, iter(status_z.split("\0")), set(names)
    for record in records:
        if len(record) < 4:
            continue
        if record[0] in "RC":
            next(records, None)  # a rename or copy carries its source path as the next record
        if record[3:] in wanted and record[1] not in " D":
            count += 1
    return count


def flagged_changed(path, names):
    """How many of the flagged `names` differ from the index on disk, by git's own comparison on a copy of the index
    with the flags cleared (the worktree's index is never written); None when git cannot say."""
    if not names:
        return 0
    proc = branchdelete.git(path, "rev-parse", "--git-path", "index")
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        scratch = tempfile.mkdtemp(prefix="orch-close-index-")
    except OSError:  # no usable temp folder: git cannot be asked, which is unreadable, never a traceback
        return None
    try:
        copy = os.path.join(scratch, "index")
        try:
            shutil.copyfile(os.path.join(path, proc.stdout.strip()), copy)
        except OSError:
            return None
        env = {"GIT_INDEX_FILE": copy}
        listed = "".join(name + "\0" for name in names)
        for flag in FLAGS:
            if branchdelete.git(path, "update-index", flag, "-z", "--stdin", stdin=listed, env=env).returncode != 0:
                return None
        proc = branchdelete.git(path, *(STATUS + ("-z", "--untracked-files=no")), env=env)
        return changed_in(proc.stdout, names) if proc.returncode == 0 else None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def detached_commits(path):
    """The count of commits on a detached HEAD that no ref under `refs/` holds (0 when HEAD is on a branch), None when
    git cannot say."""
    proc = branchdelete.git(path, "symbolic-ref", "-q", "HEAD")
    if proc.returncode == 0:
        return 0
    if proc.returncode != 1:
        return None
    excludes = ["--exclude=" + pattern for pattern in PER_WORKTREE_REFS]
    proc = branchdelete.git(path, "rev-list", "--count", "HEAD", "--not", *(excludes + ["--glob=refs/*"]))
    try:
        return int(proc.stdout.strip()) if proc.returncode == 0 else None
    except ValueError:
        return None


def held_work(path):
    """None when `path` cannot be read as a worktree, "" when it holds no work, else one line naming what it holds."""
    if not readable(path):
        return None
    listed = status_lists(path)
    if listed is None:
        return None
    if listed:
        return "git status lists uncommitted changes or untracked files"
    names = flagged_paths(path)
    changed = flagged_changed(path, names) if names is not None else None
    if changed is None:
        return None
    if changed:
        return "%s marked skip-worktree or assume-unchanged differ%s from the index, which git status does not show" % (
            _plural(changed, "file"), "s" if changed == 1 else "")
    commits = detached_commits(path)
    if commits is None:
        return None
    if commits:
        return ("a detached HEAD holds %s no branch or other ref holds: create a branch on it (git -C %s branch <name>)"
                ", then run again; switching away first leaves them on no ref, lost with the folder" % (
                    _plural(commits, "commit"), path))
    return ""


def excluded_untracked(path):
    """How many untracked paths (a folder counted once) an exclude rule outside the tree's `.gitignore` files hides
    (`info/exclude`, `core.excludesFile`), None when git cannot say. The tracked `.gitignore` files are reviewed with the
    tree; the other rules are settings nobody reviewed. Read on a worktree `held_work` found clean, so every path it
    counts is one such a rule hides."""
    if not readable(path):
        return None
    # `--no-empty-directory`: with `--directory` alone git lists an empty folder, or one whose files a `.gitignore`
    # ignores, without looking inside, though status hides both and no rule outside the tree is involved.
    found = others(path, "--directory", "--no-empty-directory", "--exclude-per-directory=.gitignore")
    return None if found is None else len(found)


def session_commits(path):
    """"" when the folder's repository holds at most one commit, with an empty tree (the one the host makes), else one
    line; None when git cannot say. `rev-list --all` counts what every ref and HEAD reach: each branch, tag, stash and
    note, and a detached HEAD. An unborn repository holds none."""
    proc = branchdelete.git(path, "rev-list", "--all")
    if proc.returncode != 0:
        return None
    commits = proc.stdout.split()
    if len(commits) > 1:
        return ("the session folder's own repository holds %d commits (every ref and HEAD counted, the host's first one "
                "included), and that repository is deleted with the folder: copy out what they hold first (git log "
                "--all --stat in the folder)" % len(commits))
    if not commits:
        return ""
    tree = branchdelete.git(path, "ls-tree", commits[0])
    if tree.returncode != 0:
        return None
    if tree.stdout.strip():
        return ("the session folder's repository has one commit and its one commit holds files, and that repository is "
                "deleted with the folder: copy them out first (if the host made that commit, this check is older than "
                "the CLI)")
    return ""


def other_worktrees(path):
    """"" when the folder's repository has no worktree but the folder, else one line; None when git cannot say. A
    worktree added elsewhere keeps its files, but its branch and index live in the folder's `.git`."""
    listed = branchdelete.worktrees(path)
    if listed is None:
        return None
    extra = len(listed) - 1
    if extra > 0:
        return ("the session folder's repository has %s (git worktree list in the folder): its branch and index live in "
                "the folder's repository, deleted with it" % _plural(extra, "other worktree"))
    return ""


def ignored_in_tree(path):
    """"" when no `.gitignore` inside the folder ignores a path that is there, else one line; None when git cannot say.
    Only the folder's own `.gitignore` files are applied (`--exclude-per-directory`, no `--exclude-standard`): the
    folder's `info/exclude` is `excluded_in_folder`'s, and a rule outside the folder (`core.excludesFile`) stays
    `excluded_untracked`'s note, or every archive on a machine with a global `.DS_Store` rule would be refused."""
    found = others(path, "--ignored", "--directory", "--no-empty-directory", "--exclude-per-directory=.gitignore")
    if found is None:
        return None
    count = len(found)
    if count:
        return ("%s a .gitignore inside the session folder ignores: no reviewed tree keeps a session folder's "
                ".gitignore, so %s work" % (_plural(count, "path"), "it is" if count == 1 else "they are"))
    return ""


def excluded_in_folder(path):
    """"" when the folder's own `info/exclude` hides no file there but `CACHE_TTL_FILE`, else one line; None when git
    cannot say. That exclude file is inside a session folder's `.git`, so it and what it hides go with the folder. Files
    are listed one by one (no `--directory`): a folder holding only `CACHE_TTL_FILE` would otherwise be listed whole."""
    where = branchdelete.git(path, "rev-parse", "--git-path", "info/exclude")
    if where.returncode != 0:
        return None
    exclude = os.path.join(path, where.stdout.strip())
    if not os.path.isfile(exclude):
        return ""
    found = others(path, "--ignored", "--exclude-from=" + exclude)
    if found is None:
        return None
    count = len([name for name in found if name != CACHE_TTL_FILE])
    if count:
        return ("%s the session folder's own .git/info/exclude hides: that file is inside the folder, so %s work" % (
            _plural(count, "file"), "it is" if count == 1 else "they are"))
    return ""


def session_held(path):
    """`held_work` for a session workspace's folder: None when it cannot be read, "" when it holds nothing beyond the
    host's empty first commit, else one line. The commit read runs first: a detached commit there is the session line,
    since the branch `held_work` would offer goes with the folder too."""
    if not readable(path):
        return None
    for read in (session_commits, other_worktrees):
        found = read(path)
        if found is None or found:
            return found
    held = held_work(path)
    if held is None or held:
        return held
    found = ignored_in_tree(path)
    if found is None or found:
        return found
    return excluded_in_folder(path)

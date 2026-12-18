"""Whether a worktree holds work that archiving its workspace could lose, read so that no git setting the worktree
carries hides it. `orch-close` refuses an archive on it (`closeguard._archive`).

A plain `git status --porcelain` reads clean in cases that still hold work, and each has its own read here:
- the folder may not be the repo git reads: its `.git` file gone inside an outer repo that ignores it, or a
  `core.worktree` in its config naming another folder. `git rev-parse --show-toplevel` must name the folder itself;
- `status.showUntrackedFiles=no` and a submodule's `ignore` setting hide changes: the status runs with
  `--untracked-files=normal --ignore-submodules=none`, which outrank any config, with the fsmonitor and the untracked
  cache off (neither answers for the disk) and with `--no-optional-locks` (it never takes the index lock from a live
  session in that worktree);
- status never compares a file marked skip-worktree or assume-unchanged with the disk: a copy of the index with both
  flags cleared is read by the same status, so git's own comparison (its filters, its CRLF rule) decides. A flagged
  file absent from disk is not work: a sparse checkout removes the files outside its cone, and their content is in the
  index;
- commits on a detached HEAD that no ref holds go with the folder: `rev-list HEAD --not` every ref under `refs/` but
  the worktree's own (`refs/worktree/`, `refs/bisect/`, `refs/rewritten/`, kept in the worktree's git dir) counts them.
  A commit pushed by URL with no remote-tracking ref counts too: nothing local says it is pushed, and a branch on it
  is the way out. Commits on a branch stay with the branch, which the archive keeps (`branchdelete` judges its delete).
The git runner is `branchdelete.git`, which drops the variables that would point git at another repo.

Not read: ignored files (the archive keeps the folder for the host's 15 days, and copying out ignored only-copies is a
close-out condition the orchestrator checks, `paradev-adapter` `references/archive.md`), except that
`excluded_untracked` counts the untracked files an exclude rule outside the tree's `.gitignore` files hides, for a note;
a mode change under `core.fileMode=false`; commits reachable only from the worktree's HEAD reflog; and work inside a
submodule that its gitlink records.

`held_work(path)` returns None when the worktree cannot be read, "" when it holds nothing, else one line saying what it
holds. No argument parsing and no exits.
"""
import os
import shutil
import tempfile

import branchdelete
import paradevws

STATUS = ("--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "status",
          "--porcelain", "--ignore-submodules=none")
PER_WORKTREE_REFS = ("refs/worktree/*", "refs/bisect/*", "refs/rewritten/*")
FLAGS = ("--no-skip-worktree", "--no-assume-unchanged")  # one call each: update-index applies only one mark per call


def _plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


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
    if not path or not os.path.isdir(path) or not reads_own_folder(path):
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
    if not path or not os.path.isdir(path) or not reads_own_folder(path):
        return None
    # `--no-empty-directory`: with `--directory` alone git lists an empty folder, or one whose files a `.gitignore`
    # ignores, without looking inside, though status hides both and no rule outside the tree is involved.
    proc = branchdelete.git(path, "--no-optional-locks", "ls-files", "--others", "--directory", "--no-empty-directory",
                            "-z", "--exclude-per-directory=.gitignore")
    if proc.returncode != 0:
        return None
    return len([name for name in proc.stdout.split("\0") if name])

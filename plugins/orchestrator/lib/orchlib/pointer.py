"""The resume pointer: a one-shot note, keyed by project directory, saying which continuation to read next.

`orch-resume-pointer set` writes it before a human /clear; the SessionStart hook (`hooks/session_start.py`, on
`clear`) reads it, injects "Read <path> and continue from it", and deletes it. A pointer set by a marked session
carries `"marked": true`, which marks the cleared session. Pointers live under <plugin data dir>/pointers and expire
after 24 hours.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from orchlib import config, private

MAX_AGE_SECONDS = 24 * 3600


def key(cwd):
    """sha256 of the project's real path, so a symlinked or relative cwd maps to the same pointer."""
    return hashlib.sha256(os.path.realpath(cwd).encode("utf-8")).hexdigest()


def pointer_dir(data_dir):
    return os.path.join(data_dir, "pointers")


def pointer_path(data_dir, cwd):
    return os.path.join(pointer_dir(data_dir), key(cwd) + ".json")


def find(data_dir, cwd, home=None):
    """Path of the pointer for cwd, or for the root of the repo cwd is in, else None.

    A seat sets the pointer from its project root, but the session may start in a subdirectory. Above the cwd, only a
    folder holding `.git` (a repo's or a worktree's root) is read, and the walk ends at the first one: a pointer on any
    other folder above the cwd (a parent such as `~/code`) is not this project's, and would otherwise reach every
    non-repo folder below it. `/`, `home` and every folder above `home` are skipped, the cwd included
    (`config.too_broad`): `orch-resume-pointer set` refuses them, and a pointer keyed on one, left by an earlier
    version or written by hand, would reach a session in every project below it. A pointer set on a folder above a
    nested repo or a submodule is not found from inside it.
    """
    here = os.path.realpath(cwd)
    first = True
    while True:
        root = os.path.exists(os.path.join(here, ".git"))
        path = pointer_path(data_dir, here)
        if os.path.exists(path) and (first or root) and not config.too_broad(here, [home]):
            return path
        parent = os.path.dirname(here)
        if parent == here or root:
            return None
        here, first = parent, False


def derive_data_dir(script_path, env):
    """The plugin data dir implied by a cached install layout, or None.

    A copied plugin lives at <config>/plugins/cache/<marketplace>/<plugin>/<version>/..., and its data dir is
    <config>/plugins/data/<plugin>-<marketplace> (non-alphanumerics other than _ and - become -). An in-place plugin
    gives no such layout.
    """
    parts = os.path.realpath(script_path).split(os.sep)
    for i in range(len(parts) - 4):
        if parts[i] == "plugins" and parts[i + 1] == "cache" and i + 4 < len(parts):
            marketplace, plugin = parts[i + 2], parts[i + 3]
            ident = re.sub(r"[^A-Za-z0-9_-]", "-", "%s@%s" % (plugin, marketplace))
            return os.sep.join(parts[:i] + ["plugins", "data", ident])
    return None


def data_dir_for(explicit, env, script):
    """The plugin data dir: `explicit` (a --data-dir flag), else $CLAUDE_PLUGIN_DATA, else the one implied by a cached
    install layout, else None. The one order, shared by every command that keeps state there."""
    return explicit or env.get("CLAUDE_PLUGIN_DATA") or derive_data_dir(script, env) or None


def own_data_dir(explicit, env, script):
    """`(data dir, own)` for a pre-allowed command that takes `--data-dir` and removes state there. When the plugin's
    own data dir can be found (`data_dir_for` without the flag), a flag must name that folder, compared by real path,
    and the found path is returned, never the caller's spelling: ValueError when it names another folder, so a call
    the allow list runs unasked cannot steer a removal elsewhere. When none can be found (a plugin loaded in place) the
    flag is taken as given and `own` is False: the caller then removes nothing there and moves no waiting entry on the
    states it reads (writes there, such as a mark, still happen).
    `(None, False)` when there is neither."""
    found = data_dir_for(None, env, script)
    if found:
        if explicit and os.path.realpath(explicit) != os.path.realpath(found):
            raise ValueError("--data-dir %s is not the hooks' own data dir (%s)" % (explicit, found))
        return found, True
    return explicit or None, False


def write(data_dir, cwd, target, now=None, marked=False):
    private.make_dirs(pointer_dir(data_dir))
    path = pointer_path(data_dir, cwd)
    record = {"path": target, "cwd": os.path.realpath(cwd), "created": time.time() if now is None else now}
    if marked:
        record["marked"] = True
    private.write_replace(path, json.dumps(record).encode("utf-8"))
    return path


def read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("path"), str):
        return None
    return record


def remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def sweep_stale(data_dir, now=None):
    """Drop every pointer older than the limit (or unreadable); return how many were removed."""
    now = time.time() if now is None else now
    directory = pointer_dir(data_dir)
    removed = 0
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    for name in names:
        path = os.path.join(directory, name)
        if ".json.tmp." in name:  # left by a write killed before its rename
            try:
                if now - os.path.getmtime(path) > MAX_AGE_SECONDS:
                    remove(path)
                    removed += 1
            except OSError:
                pass
            continue
        if not name.endswith(".json"):
            continue
        record = read(path)
        created = record.get("created") if record else None
        if not isinstance(created, (int, float)) or now - created > MAX_AGE_SECONDS:
            remove(path)
            removed += 1
    return removed

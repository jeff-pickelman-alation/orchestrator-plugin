"""The resume pointer: a one-shot note, keyed by project directory, saying which continuation to read next.

`orch-resume-pointer set` writes it before a human /clear; the SessionStart hook (`hooks/session_start.py`, on
`clear`) reads it, tells the session to read that file and continue from it (`activation.pointer_text`), and deletes
it. A pointer set by a marked session carries `"marked": true`, which marks the cleared session. Pointers live under
<plugin data dir>/pointers and expire after 24 hours.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from orchlib import config, private

MAX_AGE_SECONDS = 24 * 3600
# What a path put into a session as text may not hold, since its reader would not see it: C0 and C1 controls, line and
# paragraph separators, bidi controls, every code point Unicode calls default-ignorable (a closed set: no glyph, and the
# variation selectors and tags in it can spell a whole sentence), annotation marks, and a byte that is not UTF-8
# (a surrogate). `sessionstate.sanitise` strips the same set from text it shows; `sessionstate._CONTROL` is narrower on
# purpose, for a folder or an id that is compared later (`sessionstate.stored`, `procs._clean`).
HIDDEN = re.compile(
    "[\\x00-\\x1f\\x7f-\\x9f\\u00ad\\u034f\\u061c\\u115f\\u1160\\u17b4\\u17b5\\u180b-\\u180f\\u200b-\\u200f\\u2028-\\u202e"
    "\\u2060-\\u206f\\u3164\\ud800-\\udfff\\ufe00-\\ufe0f\\ufeff\\uffa0\\ufff0-\\ufffb"
    "\\U0001bca0-\\U0001bca3\\U0001d173-\\U0001d17a\\U000e0000-\\U000e0fff]")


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


def check_cwd(cwd):
    """ValueError unless `--cwd` is a directory (both `set` and `clear`)."""
    if not os.path.isdir(cwd):
        raise ValueError("--cwd is not a directory: %s" % cwd)


def target_roots(env, data_dir):
    """The resolved folders a continuation a pointer names may lie under: the records root and the plugin data dir,
    neither of them too broad (`config.allow_roots`). `data_dir` is taken as the caller gives it, so
    `orch-resume-pointer set --data-dir <folder>` makes that folder a root for `set`; the hook tests the path again
    against its own data dir and never reads a pointer written elsewhere."""
    from orchlib import questioncount
    return config.allow_roots((questioncount.records_root(env), data_dir), env)


def _control_path(target):
    """`target` as given or resolved, whichever first holds a control, line-separator or hidden character
    (`HIDDEN`), else None. The resolved path is what a session is shown, and a link with a clean name can resolve to a
    name that holds a line of its own."""
    if HIDDEN.search(target):
        return target
    real = os.path.realpath(target)
    return real if HIDDEN.search(real) else None


def allowed_target(target, env, data_dir):
    """The resolved path a pointer naming `target` may send a session to, else None: `target` is absolute, neither it nor
    its resolved path holds a control, line-separator or hidden character (`HIDDEN`; the resolved path goes into a
    session's context as text), and it resolves below one of `target_roots`. A caller names the path returned, never
    one it resolves again. It keeps a pointer from naming a file outside the folders the plugin and its records use, such as
    another project's file or a secret; it says nothing of what a file inside them holds."""
    if not isinstance(target, str) or not os.path.isabs(target) or HIDDEN.search(target):
        return None
    real = os.path.realpath(target)
    if HIDDEN.search(real):
        return None
    return real if any(real != root and config.resolved_inside(real, root)
                       for root in target_roots(env, data_dir)) else None


def check_set(cwd, target, env, data_dir, here):
    """The resolved continuation path `orch-resume-pointer set --cwd <cwd> <target>` records; ValueError (one line)
    when the pointer would reach a session it should not or name a file it should not:

    - `cwd` covers every project below it (`config.too_broad`: `/`, `$HOME` or above);
    - `cwd` is neither `here` (the folder the command runs in) nor the repo root above it, compared resolved: the
      pointer reaches only the project the command runs in, the same two folders the hook reads (`find`). A `cd` in
      the same command moves `here`; `set` is not pre-allowed, so that form asks outside bypass;
    - `target` is not an absolute path, is not an existing regular file, or is not `allowed_target`."""
    check_cwd(cwd)
    if config.too_broad(cwd, [config.home_dir(env)]):
        raise ValueError("--cwd covers every project below it (/, $HOME or a folder above $HOME): pass the project "
                         "root: %s" % cwd)
    real_cwd = os.path.realpath(cwd)
    if real_cwd not in (os.path.realpath(here), config.checkout_root(here)):
        raise ValueError("--cwd %s is not the folder this command runs in (%s) or its repo root: run it from the "
                         "project folder (cd <project root> first)" % (real_cwd, os.path.realpath(here)))
    if not isinstance(target, str) or not os.path.isabs(target):
        raise ValueError("the continuation path must be absolute: %s" % target)
    held = _control_path(target)
    if held is not None:
        raise ValueError("the continuation path holds a control, line-separator or hidden character: %s"
                         % ascii(held))
    if not os.path.isfile(target):
        raise ValueError("no such file: %s" % target)
    real = allowed_target(target, env, data_dir)
    if real is None:
        raise ValueError("the continuation must lie under the records root or the plugin data dir (%s): %s; record "
                         "no pointer and give your human the path" % (", ".join(target_roots(env, data_dir)) or "none",
                                                                       target))
    return real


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

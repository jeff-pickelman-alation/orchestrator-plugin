"""Consent-gated, reversible edits to Claude Code settings and the policy file.

Every operation is computed first as (path, old text, new text) with nothing written. `plan` shows the change
(`change_lines` for a JSON settings file, never a value it keeps; a unified diff for a text file). `apply`
backs the file up, writes atomically, re-parses the result, and restores the backup if the re-parse disagrees. A file
that is not valid JSON, or not a JSON object, is refused and left byte-identical. Keys this module does not know are
kept as they are. A managed settings file is reported and never edited, under any spelling: a settings file that is
the managed file through a symlink or a hard link, or that a managed path links to, is managed too. Planning and the
write itself both check this. `~/.claude.json` is read (a legacy autoCompactEnabled value counts as the user's
choice when no settings file sets the key), never written. After a retire, the seam scripts left on disk are listed,
never moved or deleted.
"""
from __future__ import annotations

import difflib
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

from . import allowrules, config, handhook, private, profilelines, repoid

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


class Refused(Exception):
    """The input cannot be edited safely (invalid JSON, not an object)."""


class Managed(Refused):
    """The target is a managed settings file under some spelling; it is reported and never edited."""


class Stale(Exception):
    """The files no longer match what `plan` showed (the fingerprint differs)."""


class Changed(Exception):
    """The target changed between the read and the write."""


class WriteFailed(Exception):
    """A write or its verification failed; the original is intact."""


def read_text(path):
    try:
        with open(path, encoding="utf-8", newline="") as fh:  # newline="": a CRLF file stays CRLF, byte for byte
            return fh.read()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        raise Refused("%s is not valid UTF-8; not touching it" % path)


def fingerprint(paths, what=()):
    """SHA-256 over `what` (the operation and its value) and the sorted (path, bytes) pairs of every file a plan reads.
    An absent file hashes differently from an empty one, so a file that appears or disappears after `plan` changes the
    result too."""
    digest = hashlib.sha256()
    for part in what:
        raw = part.encode("utf-8", "surrogateescape")
        digest.update(b"what")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    for path in sorted(set(paths)):
        try:
            with open(path, "rb") as fh:
                data = b"present:" + fh.read()
        except FileNotFoundError:
            data = b"absent"
        except OSError as exc:  # unreadable or a directory: the scan skips these, so hash a marker instead of failing
            data = b"unreadable:%d" % (exc.errno or 0)
        name = path.encode("utf-8", "surrogateescape")
        for part in (name, data):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def output_fingerprint(edits):
    """SHA-256 over the sorted (path, new bytes) pairs of every file `apply` would write, from the planned
    (path, old, new) edits. A file that would not be written is absent from the hash, so "no write" differs from
    "write an empty file". This holds "what is written is what was approved" whatever input the planner read."""
    digest = hashlib.sha256()
    for path, new in sorted((p, n) for p, o, n in edits if o != n):
        for part in (path.encode("utf-8", "surrogateescape"), new.encode("utf-8", "surrogateescape")):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def combine(inputs_fingerprint, outputs_fingerprint):
    """The one value `plan` prints: the inputs' hash and the planned output's hash, joined."""
    return hashlib.sha256(("in:%s\nout:%s" % (inputs_fingerprint, outputs_fingerprint)).encode("ascii")).hexdigest()


def parse_settings(path, text):
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise Refused("%s is not valid JSON (%s); not touching it" % (path, exc))
    if not isinstance(data, dict):
        raise Refused("%s is not a JSON object; not touching it" % path)
    return data


def _indent(text):
    match = re.search(r"^( +|\t)\S", text or "", re.M)
    if not match:
        return 2
    return "\t" if match.group(1) == "\t" else len(match.group(1))


def _eol(text, old_text):
    """`text` (written with \\n) in the line ending `old_text` uses, so an edit never rewrites every line."""
    return text.replace("\n", "\r\n") if old_text and "\r\n" in old_text else text


def render(data, old_text):
    return _eol(json.dumps(data, indent=_indent(old_text), ensure_ascii=False) + "\n", old_text)


def user_settings_path(env):
    return config.user_settings_path(env)


def policy_path(env):
    return config.policy_path(env)


def _same_hook(hook, found):
    return (hook.get("command"), hook.get("args")) == (found["command"], found["args"])


def retire_hooks(data, found):
    """Remove the hook entries in `found` from the parsed settings `data`; drop groups and keys that end up empty."""
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return data
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept = []
        for group in groups:
            inner = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(inner, list):
                kept.append(group)
                continue
            left = [h for h in inner if not (isinstance(h, dict) and any(f["event"] == event and _same_hook(h, f) for f in found))]
            if len(left) == len(inner):
                kept.append(group)
            elif left:
                kept.append(dict(group, hooks=left))
        if kept:
            hooks[event] = kept
        elif groups:
            del hooks[event]
    if not hooks:
        del data["hooks"]
    return data


def managed_paths(managed_path):
    """Every managed settings path to protect: the one in force (which $ORCH_MANAGED_SETTINGS may override) and the
    platform's own."""
    out = [managed_path] if managed_path else []
    default = config.managed_settings_path()
    if default not in out:
        out.append(default)
    return out


def managed_alias(path, managed):
    """The path in `managed` that `path` is the same file as (same realpath, or same inode), else None."""
    for candidate in managed:
        if os.path.realpath(path) == os.path.realpath(candidate) or \
                config.file_identity(path) == config.file_identity(candidate):
            return candidate
    return None


def managed_message(path, owner):
    what = "%s is managed settings" % path if path == owner else "%s is the managed settings file %s" % (path, owner)
    return "%s; managed settings are never edited here, ask an administrator" % what


def refuse_managed(edits, managed):
    """Raise Managed when any planned edit targets a managed settings file, under whatever spelling."""
    for path, _old, _new in edits:
        owner = managed_alias(path, managed)
        if owner is not None:
            raise Managed(managed_message(path, owner))


def plan_retire_hook(env, cwd, managed_path):
    """([(path, old, new)], [managed findings], [leftover scripts]) for every settings file that carries a
    hand-installed seam hook.

    A file that is a managed settings file under another spelling is a managed finding, never an edit. Each managed
    finding carries `managed`, the managed path its file is. A leftover is a seam script a retired entry ran that no
    entry in the planned post-retire settings (the managed file included) still runs; see `leftover_scripts`."""
    edits, managed, retired = [], [], []
    protected = managed_paths(managed_path)
    paths = handhook.settings_paths(env, cwd, managed_path=managed_path)
    for path in paths:
        owner = managed_alias(path, protected)
        if owner is None:
            parse_settings(path, read_text(path))  # an editable file that is not valid JSON refuses the whole op
        found = handhook.find([path], base=cwd)
        if not found:
            continue
        if owner is not None:
            managed.extend(dict(f, managed=owner) for f in found)
            continue
        old = read_text(path)
        data = parse_settings(path, old)
        new = render(retire_hooks(data, found), old)
        edits.append((path, old, new))
        for f in found:
            retired.extend(handhook.seam_scripts(f["command"], f["args"], cwd))
    return edits, managed, leftover_scripts(env, cwd, paths, edits, retired)


def _git_toplevel(path):
    """The work tree root holding `path`, or None (not in one, or git is unavailable)."""
    try:
        proc = _git(os.path.dirname(path) or ".", ["rev-parse", "--show-toplevel"])
    except Refused:
        return None
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def _under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def leftover_scripts(env, cwd, paths, edits, retired):
    """The lines `leftover: ...` for the seam scripts in `retired` that stay on disk after the planned edits.

    Left out: a script that an entry still in the planned post-retire settings runs (the new text of an edited file, the
    file on disk otherwise, the managed file included), and the plugin's own scripts (under <config dir>/plugins or this
    tool's plugin root), which the plugin runs from its own hooks.json and no hand-installed entry owns.
    A symlink is shown with its target, and a script inside a git work tree with that tree: both are the person's to
    move, and this tool moves nothing."""
    planned = {p: n for p, _o, n in edits}
    running = set()
    for path in paths:
        try:
            data = json.loads(planned[path] if path in planned else read_text(path) or "{}")
        except (ValueError, Refused, OSError):  # unreadable or not JSON: it runs nothing we can see
            continue
        if isinstance(data, dict):
            running |= handhook.hook_files(data, cwd)
    plugin_dirs = [os.path.realpath(os.path.join(config.config_dir(env), "plugins")), PLUGIN_ROOT]
    seen, lines = set(), []
    for script in sorted(set(retired)):
        real = os.path.realpath(script)
        if real in seen or real in running or any(_under(real, d) or _under(script, d) for d in plugin_dirs):
            continue
        seen.add(real)
        line = "leftover: %s" % script
        if real != script:
            line += " -> %s" % real
        top = _git_toplevel(real) or (_git_toplevel(script) if real != script else None)
        if top:
            line += " (in a git work tree: %s)" % top
        lines.append(line)
    return lines


LEFTOVER_NOTE = ("leftover-note: this tool moves and deletes nothing; the files above are yours to keep, move or "
                 "delete. Only the settings files it scans (the user file, this folder's project and project-local "
                 "files, and the managed file) were checked, so ask whether anything else, such as another repo's "
                 "settings or a shell script, still runs them")


def plan_add_directory(env, directory):
    """Add `directory` to permissions.additionalDirectories in the user settings.json, keeping every other entry and
    key. A path already listed (trailing slash aside) is a no-change plan. The bin refuses a folder that covers $HOME
    or the config dir before this runs (`config.too_broad`)."""
    home = config.home_dir(env)
    path, old, data, perms = _user_permissions(env)
    listed = perms.get("additionalDirectories", [])
    if not isinstance(listed, list):
        raise Refused("%s: permissions.additionalDirectories is not a list; not touching it" % path)
    directory = os.path.normpath(directory)

    def same(entry):
        if not isinstance(entry, str):
            return False
        if entry == "~" or entry.startswith("~/"):
            entry = home + entry[1:]
        return os.path.normpath(entry) == directory

    if any(same(d) for d in listed):
        return [(path, old, old)]
    data["permissions"] = dict(perms, additionalDirectories=listed + [directory])
    return [(path, old, render(data, old))]


def _user_permissions(env):
    """(path, old text, parsed data, permissions object) of the user settings.json; refuses a `permissions` that is not
    an object."""
    path = user_settings_path(env)
    old = read_text(path)
    data = parse_settings(path, old)
    perms = data.get("permissions", {})
    if not isinstance(perms, dict):
        raise Refused("%s: permissions is not an object; not touching it" % path)
    return path, old, data, perms


def plan_allow_rules(env, group):
    """Merge the group's rules into permissions.allow and permissions.ask of the user settings.json, in one edit
    (allowrules.merge for each key: missing rules appended, this group's stale ones removed, every other entry and key
    kept). No group lists an ask rule now, so under `ask` this only removes the entries earlier versions wrote; a list
    it empties stays as `[]`. While the file holds the group's old ask entries the run only removes (allowrules.status
    `removes_only`): a person who pruned, removed or declined the group is not given its rules back by the run the
    session-start notice points to, which counts only removals then, and a second run offers them. A key the file
    lacks is created only when it gets a rule. Nothing to do is a no-change plan."""
    path, old, data, perms = _user_permissions(env)
    lists = {}
    for key in allowrules.KEYS:
        lists[key] = perms.get(key, [])
        if not isinstance(lists[key], list):
            raise Refused("%s: permissions.%s is not a list; not touching it" % (path, key))
    st = allowrules.status(lists["allow"], group, ask=lists["ask"])
    changed = {}
    for key in allowrules.KEYS:
        merged, added, removed = allowrules.merge(lists[key], group, key=key)
        if st["removes_only"]:
            merged, added = merged[:len(merged) - len(added)], []  # merge appends what it adds
        if added or removed:
            changed[key] = merged
    if not changed:
        return [(path, old, old)]
    data["permissions"] = dict(perms, **changed)
    return [(path, old, render(data, old))]


def _read_permissions(env):
    """The user settings.json's `permissions` object, read only; {} when the file cannot be parsed or it is no object."""
    data = config.load_json_object(user_settings_path(env)) or {}
    perms = data.get("permissions")
    return perms if isinstance(perms, dict) else {}


def allow_conflicts(env, group):
    """[(rule, key)] for each of the group's rules that the user settings.json also lists under permissions.ask or
    permissions.deny (in either spelling), which outrank allow. Reads only; a file it cannot parse gives none."""
    perms = _read_permissions(env)
    out = []
    for key in ("ask", "deny"):
        listed = perms.get(key)
        if isinstance(listed, list):
            out.extend((rule, key) for rule in allowrules.rules(group) if allowrules.listed(rule, listed))
    return out


def unguarded_allows(env, group):
    """The user settings.json's permissions.allow entries that a merge of `group` keeps and that allow what the group's
    earlier ask entries stopped (allowrules.unguarded). Reads only; a file it cannot parse gives none."""
    allow = _read_permissions(env).get("allow")
    return allowrules.unguarded(allow, group) if isinstance(allow, list) else []


def plan_autocompact(env, value):
    path = user_settings_path(env)
    old = read_text(path)
    data = parse_settings(path, old)
    if autocompact_where(env, value) is not None:
        return [(path, old, old)]  # the legacy global config already holds `value` and no settings file overrides it
    data["autoCompactEnabled"] = value
    return [(path, old, render(data, old))]


def autocompact_where(env, value):
    """The global config's path when it holds autoCompactEnabled=`value` and the user settings.json sets no boolean
    key: Claude Code reads that legacy file only while no settings file sets the key (read from 2.1.330, see
    docs/platform-notes.md), so there is nothing to write. None otherwise."""
    path = user_settings_path(env)
    user = config.load_json_object(path)
    if user is not None and isinstance(user.get("autoCompactEnabled"), bool):
        return None
    legacy_path, legacy = config.global_autocompact(env)
    return legacy_path if legacy is value else None


_policy_key = config.policy_key
policy_groups = config.policy_groups


def merge_policy(existing, incoming):
    """Replace policy bullets (with their wrapped continuation lines) by key, keep every other line, append new keys.
    Idempotent."""
    new_lines = {}
    order = []
    for key, group in policy_groups(incoming.splitlines()):
        if key is not None:
            if key not in new_lines:
                order.append(key)
            new_lines[key] = [ln.rstrip() for ln in group]
    if existing is None:
        head = ["# Orchestrator policy", ""]
        return "\n".join(head + [ln for k in order for ln in new_lines[k]]) + "\n"
    out, used = [], set()
    for key, group in policy_groups(existing.splitlines()):
        if key in new_lines:
            if key not in used:
                out.extend(new_lines[key])
                used.add(key)
            continue
        out.extend(group)
    while out and out[-1] == "":
        out.pop()
    out.extend(ln for k in order if k not in used for ln in new_lines[k])
    return _eol("\n".join(out) + "\n", existing)


def plan_policy(env, source):
    try:
        with open(source, encoding="utf-8") as fh:
            incoming = fh.read()
    except UnicodeDecodeError:
        raise Refused("%s is not valid UTF-8; not touching it" % source)
    path = policy_path(env)
    old = read_text(path)
    return [(path, old, merge_policy(old, incoming))]


def diff(path, old, new):
    """A unified diff of a text file (the policy, a profile, a git exclude file). A JSON settings file is shown by
    `change_lines` instead: a diff's context lines are the file's neighbouring values."""
    return "".join(difflib.unified_diff(
        (old or "").splitlines(True), new.splitlines(True),
        fromfile=path if old is not None else "/dev/null", tofile=path))


_ABSENT = object()
_PLAIN_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")


def _canon(value):
    """One string per JSON value, so `true` and `1` differ (they compare equal in Python) and key order does not."""
    return json.dumps(value, sort_keys=True)


def _shown(value):
    return "absent" if value is _ABSENT else json.dumps(value)


def _key_path(parent, key):
    part = key if _PLAIN_KEY.match(key) else json.dumps(key)  # a dot, a space or a newline cannot pass for structure
    return part if not parent else "%s.%s" % (parent, part)


def _within(small, big):
    """Whether `small` is `big` with parts taken out: each key of an object, and each entry of a list, is found in
    `big`, recursively, and every other value is equal."""
    if isinstance(small, dict) and isinstance(big, dict):
        return all(k in big and _within(v, big[k]) for k, v in small.items())
    if isinstance(small, list) and isinstance(big, list):
        pool = list(big)
        for item in small:
            match = next((i for i, b in enumerate(pool) if _within(item, b)), None)
            if match is None:
                return False
            del pool[match]
        return True
    return _canon(small) == _canon(big)


def _unmatched(items, other):
    """The (index, entry) pairs of `items` with no equal entry left in `other`: a multiset compare, so a reorder alone
    is no change."""
    left = {}
    for item in other:
        left[_canon(item)] = left.get(_canon(item), 0) + 1
    out = []
    for i, item in enumerate(items):
        if left.get(_canon(item)):
            left[_canon(item)] -= 1
        else:
            out.append((i, item))
    return out


def _shares_a_value(a, b):
    """Whether objects `a` and `b` hold a key with the same value, which either one printed whole would show."""
    return any(k in b and _canon(a[k]) == _canon(b[k]) for k in a)


def _list_changes(path, old, new, out):
    """The entries removed and added. An object removed and an object added where one is the other with parts taken
    out (a hook group that lost a hook), or failing that, that share a key holding the same value (a group whose flag
    changed), are one entry changed, shown by its changed parts, so the parts it keeps (the group's other hooks, its
    command) are never printed; any other entry is wholly gone or wholly new and is printed whole."""
    removed, added = _unmatched(old, new), [item for _, item in _unmatched(new, old)]
    paired = []
    for same in (lambda a, b: _within(a, b) or _within(b, a), _shares_a_value):
        for after in [a for a in added if isinstance(a, dict)]:
            for n, (i, before) in enumerate(removed):
                if isinstance(before, dict) and same(after, before):
                    paired.append((i, before, after))
                    del removed[n]
                    added.remove(after)
                    break
    out.extend("%s: removed %s" % (path, json.dumps(item)) for _, item in removed)
    out.extend("%s: added %s" % (path, json.dumps(item)) for item in added)
    for i, before, after in sorted(paired, key=lambda x: x[0]):
        _value_changes("%s[%d]" % (path, i), before, after, out)


def _value_changes(path, old, new, out):
    for side, other in ((new, old), (old, new)):
        if other is _ABSENT and isinstance(side, (dict, list)):
            # a key that comes or goes with an object or a list in it: its entries one per line, never one long line
            out.append("%s: %s (%s)" % (path, "added" if old is _ABSENT else "removed",
                                        "an object" if isinstance(side, dict) else "a list"))
            empty = {} if isinstance(side, dict) else []
            _value_changes(path, empty if old is _ABSENT else old, empty if new is _ABSENT else new, out)
            return
    if isinstance(old, dict) and isinstance(new, dict):
        for key in list(old) + [k for k in new if k not in old]:
            before, after = old.get(key, _ABSENT), new.get(key, _ABSENT)
            if before is not _ABSENT and after is not _ABSENT and _canon(before) == _canon(after):
                continue
            _value_changes(_key_path(path, key), before, after, out)
    elif isinstance(old, list) and isinstance(new, list):
        _list_changes(path, old, new, out)
    else:
        out.append("%s: %s -> %s" % (path, _shown(old), _shown(new)))


def change_lines(path, old, new):
    """What an edit changes in the JSON settings file `path`, as the lines a person approves: a `settings: <path>`
    line (`(new file)` when `old` is None), then each value that changes, at its key path, old and new JSON-encoded on
    one line (`absent` for a missing side; `json.dumps` escapes every control character, so a value cannot start a
    line), a list as the entries added and removed, then a count of the top-level keys kept. A value that does not
    change is never printed: a settings file can hold an `env` token, and this output is relayed to the person and
    into a question on disk. When the rewrite also changes the layout of what it keeps, a last line says so, since
    `render` re-indents the whole file; the fingerprint binds the exact bytes either way."""
    before, after = parse_settings(path, old), parse_settings(path, new)
    out = []
    _value_changes("", before, after, out)
    kept = len([k for k in after if k in before and _canon(before[k]) == _canon(after[k])])
    out = ["settings: %s%s" % (path, " (new file)" if old is None else "")] + ["  " + line for line in out]
    out.append("  %d other key%s kept as they are, not shown" % (kept, "" if kept == 1 else "s"))
    if old is not None and render(before, old) != old:
        out.append("  layout: the file is rewritten as JSON indented with %s, so lines whose values do not change may "
                   "change too" % ("a tab" if _indent(old) == "\t" else "%d spaces" % _indent(old)))
    return out


def _stamp():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def is_backup_of(path, name):
    """Whether the folder entry `name` is one of the copies `_write_backup` makes of `path` (`<basename>.bak-<UTC ts>`,
    `-<n>` added on a clash); the name pattern lives here, `_stamp` and `_write_backup` only. The whole name must have
    that shape: a reset prints and removes what matches, so another name (one holding a newline included) is neither
    listed nor removed."""
    return re.fullmatch(re.escape(os.path.basename(path)) + r"\.bak-[0-9]{8}T[0-9]{6}Z(?:-[0-9]+)?", name) is not None


def backups_of(path, backup_dir):
    """The copies `_write_backup` made of `path` in `backup_dir`, sorted (none when the folder is missing)."""
    try:
        names = os.listdir(backup_dir)
    except OSError:
        return []
    return sorted(os.path.join(backup_dir, n) for n in names if is_backup_of(path, n))


def backup_dir_fd(backup_dir, root, create=False):
    """An fd on the backup folder `backup_dir` below `root` (the config dir), from `private.open_own_dir`: when it, or
    any folder between it and `root`, is a symlink, another user's or not a folder, `Refused`, so nothing is written to,
    listed in or removed from a folder the plugin did not make. A missing folder is `FileNotFoundError` (made, with
    `create`)."""
    what = {errno.ELOOP: "a symlink", errno.EPERM: "another user's folder", errno.ENOTDIR: "not a folder"}
    try:
        return private.open_own_dir(backup_dir, root, create)
    except OSError as exc:
        if exc.errno in what:
            raise Refused("the backup folder %s is refused: %s is %s; nothing was changed" % (
                backup_dir, exc.filename, what[exc.errno]))
        raise


def check_backup_dir(backup_dir, root):
    """Refuse at plan time what `_write_backup` refuses at apply: a backup folder that is, or sits below, a symlink
    under `root`, or is another user's. A folder not made yet passes (the apply makes it, checked as it goes)."""
    try:
        os.close(backup_dir_fd(backup_dir, root))
    except FileNotFoundError:
        pass


def _write_backup(path, old, backup_dir=None, backup_root=None):
    """Create `<path>.bak-<UTC ts>` exclusively with owner-only permissions (settings can hold secrets) and return it.
    With `backup_dir` it goes there instead, under the file's own name, created through an fd on that folder
    (`backup_dir_fd`, walked from `backup_root`), so a symlinked or foreign backup folder is refused and never written
    through."""
    dir_fd, stem = None, path
    if backup_dir:
        dir_fd = backup_dir_fd(backup_dir, backup_root or os.path.dirname(backup_dir), create=True)
        stem = os.path.basename(path)
    try:
        n = 0
        while True:
            name = "%s.bak-%s%s" % (stem, _stamp(), "-%d" % n if n else "")
            try:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | private.NOFOLLOW, 0o600, dir_fd=dir_fd)
            except FileExistsError:
                n += 1
                continue
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(old)
            return os.path.join(backup_dir, name) if backup_dir else name
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _restore_beside(path, old, mode):
    """Put `old` back by a temp file in the target's own directory and `os.replace`, the write's own atomic path, so a
    kill mid-restore leaves either the unverified file or the old one, never a truncated one."""
    fd, tmp = tempfile.mkstemp(prefix=".orch-merge-", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(old)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _drop_backup(backup, backup_dir, backup_root):
    """Remove a backup this apply made and no longer needs. With `backup_dir`, by name through a fresh fd on that
    folder, walked from `backup_root` as `_write_backup` walked it, so a folder swapped for a link since is refused and
    nothing is removed through it; the backup then stays, and a reset or `forget` removes it."""
    if not backup_dir:
        if os.path.exists(backup):
            os.unlink(backup)
        return
    try:
        fd = backup_dir_fd(backup_dir, backup_root or os.path.dirname(backup_dir))
    except (Refused, OSError):
        return
    try:
        os.unlink(os.path.basename(backup), dir_fd=fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def apply_edit(path, old, new, verify, *, managed, backup_dir=None, backup_root=None, expect_real=None, backup=True):
    """Write `new` to `path` (backing up `old` first). Returns the backup path or None. Raises WriteFailed, or Managed
    before creating anything when `path` is one of the `managed` settings files under any spelling. With `expect_real`
    (the resolved path the caller checked), a `path` that now resolves anywhere else raises Changed before anything is
    created, so a link planted after the caller's check is never followed.

    Every file this writes beside the target (the target, `<target>.bak-*`, a temp file, a missing directory, a
    restore) sits under the target's realpath, so the one check below covers them all; a backup in `backup_dir` is the
    one write elsewhere. The write is a rename onto that resolved path, which
    replaces a directory entry and never writes through a link swapped in after the check.

    With `backup_dir` the backup sits there, possibly on another filesystem than the target, where `os.replace` of the
    backup raises EXDEV, so a failed apply restores from `old` through a temp file beside the target (`_restore_beside`),
    replaced over it atomically.

    With `backup=False` no copy is made (a file that can hold a token gets none for a change the caller records itself),
    and a write that fails its re-read is restored from `old` through a temp file beside the target, whatever
    `backup_dir` is."""
    if old == new:
        return None
    owner = managed_alias(path, managed)
    if owner is not None:
        raise Managed(managed_message(path, owner))
    path = os.path.realpath(path)  # a symlinked settings file (dotfiles) is edited in place, never replaced by a file
    if expect_real is not None and path != expect_real:
        raise Changed("the settings file now resolves to %s, not the %s that was checked; nothing was written, run "
                      "plan again" % (path, expect_real))
    made = None
    replaced = False
    directory = os.path.dirname(path) or "."
    orig_mode = os.stat(path).st_mode & 0o7777 if os.path.exists(path) else None
    try:
        os.makedirs(directory, exist_ok=True)
        if old is not None and backup:
            made = _write_backup(path, old, backup_dir, backup_root)
        fd, tmp = tempfile.mkstemp(prefix=".orch-merge-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(new)
            if os.path.exists(path):
                os.chmod(tmp, os.stat(path).st_mode & 0o7777)
            if read_text(path) != old:  # another writer changed the target since it was read: never overwrite that
                raise Changed("changed by another process since it was read; nothing was written, run plan again")
            os.replace(tmp, path)
            replaced = True
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        verify(read_text(path))
    except Exception as exc:
        if not replaced:
            if made:
                _drop_backup(made, backup_dir, backup_root)  # nothing was written, so the backup records nothing
        elif old is None:
            if os.path.exists(path):
                os.unlink(path)  # nothing existed before, so nothing unverified may stay
        else:
            try:
                current = read_text(path)
            except (Refused, OSError):
                current = None  # unreadable or not UTF-8 is not `old` (never None here): restore, don't escape
            # with `backup_dir` the restore is from `old`, never the backup, so one removed meanwhile (a reset, or
            # `forget`, beside this apply) cannot leave the unverified file in place
            beside = backup_dir or not backup
            if current != old and (beside or (made and os.path.exists(made))):
                if beside:
                    _restore_beside(path, old, orig_mode)
                else:
                    os.replace(made, path)
                if orig_mode is not None:
                    os.chmod(path, orig_mode)  # the backup is owner-only; the restored file gets its own mode back
            elif made and current == old:
                _drop_backup(made, backup_dir, backup_root)
        raise WriteFailed("%s: %s" % (path, exc))
    return made


def verify_json(expected_new):
    want = json.loads(expected_new)

    def check(text):
        if json.loads(text) != want:
            raise ValueError("re-read content differs from what was written")
    return check


def verify_text(expected_new):
    def check(text):
        if text != expected_new:
            raise ValueError("re-read content differs from what was written")
    return check


def writable(path):
    """True when `apply_edit` could write `path`: an existing file is writable, or its directory takes a new file."""
    real = os.path.realpath(path)
    if os.path.exists(real):
        return os.access(real, os.W_OK) and os.access(os.path.dirname(real) or ".", os.W_OK)
    probe = os.path.dirname(real) or "."
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe)
    return os.access(probe or ".", os.W_OK)


def autocompact_override(env, cwd, managed_path, value):
    """(path or label, its value) of a higher-precedence source that keeps autoCompactEnabled from being `value`, else None."""
    for var in ("DISABLE_AUTO_COMPACT", "DISABLE_COMPACT"):
        if config._truthy(env.get(var)) and value is True:
            return "$" + var, False
    project = env.get("CLAUDE_PROJECT_DIR") or cwd
    sources = [managed_path]
    if project:
        sources += [os.path.join(project, ".claude", "settings.local.json"), os.path.join(project, ".claude", "settings.json")]
    user = config.file_identity(user_settings_path(env))
    for path in sources:
        if path != managed_path and config.file_identity(path) == user:
            continue  # the home folder as the working folder: the project file is the user file, not a higher source
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("autoCompactEnabled"), bool):
            return (path, data["autoCompactEnabled"]) if data["autoCompactEnabled"] != value else None
    return None


# ------------------------------------------------------------------------------------------------- cache TTL writes

LOCAL_SETTINGS_REL = os.path.join(".claude", "settings.local.json")
CACHE_TTLS = ("1h", "5m", "unset")
TTL_KEYS = ("promptCacheTtl", "subagentPromptCacheTtl")
IDLE_KEY = "idleCompaction"
MANAGED_KEYS = TTL_KEYS + (IDLE_KEY,)


def plan_cache_ttl(folder, main, sub, idle_off=False, prior=None, idle_written=False):
    """[(path, old, new)] for `orch-cache-ttl apply`: the folder's `.claude/settings.local.json` with the prompt-cache
    keys this tool owns written as asked, every other key kept in place. `main` is the main conversation's TTL and
    `sub` the subagents'; each is `1h`, `5m` (written out, so the local file outranks a wider file that says 1h) or
    `unset`. `idle_off` writes `idleCompaction: false`; without it `idleCompaction` is never touched, except by a reset
    whose record says an apply wrote it (`idle_written`).

    `prior` is the record of the keys' state before this tool first wrote the folder ({key: value} for the keys that
    were there; a key it lacks was absent), or None when there is none. With a record, `unset` puts a bucket's key back
    as recorded; and a reset of both buckets also puts `idleCompaction` back, but only when `idle_written` (the record
    says an apply wrote the `false`) and the file still holds that `false`, so a value the person set since, or a
    `false` the person set without such an apply, stays. With no record `unset` removes the key, which leaves whatever a
    wider source says, and `idleCompaction` is never touched.
    A file with nothing to change comes back as old == new, and a missing one is not created for an `unset` request."""
    path = os.path.join(folder, LOCAL_SETTINGS_REL)
    old = read_text(path)
    data = parse_settings(path, old)
    new = dict(data)
    for key, ttl in zip(TTL_KEYS, (main, sub)):
        if ttl != "unset":
            new[key] = ttl
        elif prior is not None and key in prior:
            new[key] = prior[key]
        else:
            new.pop(key, None)
    if idle_off:
        new[IDLE_KEY] = False
    elif prior is not None and idle_written and main == "unset" and sub == "unset" and new.get(IDLE_KEY) is False:
        if IDLE_KEY in prior:
            new[IDLE_KEY] = prior[IDLE_KEY]
        else:
            del new[IDLE_KEY]
    if new == data:
        return [(path, old, old)]
    return [(path, old, render(new, old))]


DENIED_KEY = "deniedMcpServers"


def denied_names(data, path):
    """The server names a settings object's `deniedMcpServers` denies by name (an entry `{"serverName": name}`). A key
    that is not a list is `Refused`: nothing is guessed about a shape this module did not write."""
    entries = data.get(DENIED_KEY, [])
    if not isinstance(entries, list):
        raise Refused("%s: %s is not a list; not touching it" % (path, DENIED_KEY))
    return [e["serverName"] for e in entries if isinstance(e, dict) and isinstance(e.get("serverName"), str)]


def plan_denied_servers(folder, add, remove):
    """[(path, old, new)] for `orch-seat-mcp`: the folder's `.claude/settings.local.json` with `{"serverName": name}`
    entries added for the names in `add` (one already denied by name is not added twice) and those for the names in
    `remove` taken out, every other key and every other entry kept in place and in order. A list this empties drops the
    key. A `deniedMcpServers` that is not a list is `Refused`. old == new when nothing changes, and a missing file is
    not created to remove something."""
    path = os.path.join(folder, LOCAL_SETTINGS_REL)
    old = read_text(path)
    data = parse_settings(path, old)
    present = denied_names(data, path)
    entries = list(data.get(DENIED_KEY, []))
    kept = [e for e in entries if not (isinstance(e, dict) and e.get("serverName") in remove)]
    for name in add:
        if name not in present:
            kept.append({"serverName": name})
    if kept == entries:
        return [(path, old, old)]
    new = {}
    for key, value in data.items():
        if key != DENIED_KEY:
            new[key] = value
        elif kept:
            new[key] = kept
    if kept and DENIED_KEY not in data:
        new[DENIED_KEY] = kept
    return [(path, old, render(new, old))]


def plan_local_settings_ignore(folder):
    """What it takes for git to ignore `<folder>/.claude/settings.local.json`, so writing it leaves `git status
    --porcelain` empty: None when nothing is needed (not a git work tree, or an ignore rule already covers the file),
    else (exclude file, line). The line is anchored and goes into the clone's `info/exclude`: that file is local to the
    clone (shared by its worktrees, never committed, never pushed), so no tracked file changes and no `.gitignore` edit
    lands in a pull request. Reads only. Raises Refused when the file is tracked (an ignore rule cannot hide a change
    to a tracked file), when a `!` pattern un-ignores it (the exclude file ranks below `.gitignore`), or when git
    cannot decide."""
    inside = _git(folder, ["rev-parse", "--show-toplevel"])
    top = inside.stdout.strip()
    if inside.returncode != 0 or not top:
        return None
    top = os.path.realpath(top)
    target = os.path.join(os.path.realpath(folder), LOCAL_SETTINGS_REL)
    ignored = _git(folder, ["check-ignore", "-q", "--", target])
    if ignored.returncode == 0:
        return None
    if ignored.returncode != 1:
        raise Refused("git check-ignore could not decide about %s: %s; nothing was changed"
                      % (LOCAL_SETTINGS_REL, ignored.stderr.strip() or "exit %d" % ignored.returncode))
    if _git(folder, ["ls-files", "--error-unmatch", "--", target]).returncode == 0:
        raise Refused("%s is tracked by git here, so a change to it would show in `git status`; nothing was changed"
                      % LOCAL_SETTINGS_REL)
    why = re.match(r"(.*:\d+):(!.*)$", _git(folder, ["check-ignore", "-v", "--", target]).stdout.split("\t")[0])
    if why:
        raise Refused("a `!` pattern (%s) un-ignores %s, and the clone's exclude file ranks below it, so no exclude line "
                      "would hide the file; nothing was changed" % (why.group(0), LOCAL_SETTINGS_REL))
    where = _git(folder, ["rev-parse", "--git-path", "info/exclude"]).stdout.strip()
    if not where:
        raise Refused("git does not name this work tree's exclude file; nothing was changed")
    exclude = where if os.path.isabs(where) else os.path.join(folder, where)
    # the glob characters of a git pattern are escaped, so a folder named `pkg[1]` is not read as a character class
    line = "/" + re.sub(r"([\\\[\]*?])", r"\\\1", os.path.relpath(target, top).replace(os.sep, "/"))
    return exclude, line


def local_settings_target(folder):
    """(target, expect_real): `<folder>/.claude/settings.local.json` and the real path it must resolve to. `Refused` when
    the file resolves anywhere else (a link out of the folder), so nothing is written through it."""
    target = os.path.join(folder, LOCAL_SETTINGS_REL)
    expect_real = os.path.join(os.path.realpath(folder), LOCAL_SETTINGS_REL)
    if os.path.realpath(target) != expect_real:
        raise Refused("%s resolves to %s, outside this folder's own %s; nothing was changed" % (
            target, os.path.realpath(target), LOCAL_SETTINGS_REL))
    return target, expect_real


def plan_exclude_line(folder):
    """(exclude file, line, text before) the caller must add so git ignores the folder's settings file, or None when git
    already does. Everything known to fail is refused here, before any write: a tracked or un-ignored file, an exclude
    file that cannot be written, a line already there that git still does not honour."""
    planned = plan_local_settings_ignore(folder)
    if planned is None:
        return None
    exclude, line = planned
    check_exclude_writable(exclude)
    before = read_text(exclude)
    if line in (before or "").splitlines():
        raise Refused("%s already holds %s and git still does not ignore %s; nothing was changed" % (
            exclude, line, LOCAL_SETTINGS_REL))
    return exclude, line, before


def check_exclude_writable(exclude):
    """Raise Refused when `add_exclude_line` would fail on `exclude` for a reason known before any write: a symlink
    (`private.open_append` refuses it), a file that is not UTF-8, a path that is a directory, or a file or folder
    (`.git/info`) that cannot be written."""
    if os.path.islink(exclude):
        raise Refused("%s: a symlink is refused" % exclude)
    if os.path.isdir(exclude):
        raise Refused("%s is a directory" % exclude)
    read_text(exclude)
    if not (writable(exclude) and writable(os.path.dirname(exclude) or ".")):
        raise Refused("%s is not writable; nothing was changed" % exclude)


def is_ignored(folder):
    """True when git ignores `<folder>/.claude/settings.local.json` now."""
    target = os.path.join(os.path.realpath(folder), LOCAL_SETTINGS_REL)
    return _git(folder, ["check-ignore", "-q", "--", target]).returncode == 0


def add_exclude_line(exclude, line):
    """Append `line` to the exclude file unless it already holds that line; True when it was appended. Raises
    WriteFailed."""
    try:
        private.make_dirs(os.path.dirname(exclude))
        text = read_text(exclude) or ""
        if line in text.splitlines():
            return False
        fd = private.open_append(exclude)
        with os.fdopen(fd, "a", encoding="utf-8", newline="") as fh:
            fh.write(("" if not text or text.endswith("\n") else "\n") + line + "\n")
        return True
    except (OSError, Refused) as exc:
        raise WriteFailed("%s: %s" % (exclude, exc))


# ------------------------------------------------------------------------------------------------- profile writes

PROFILE_REL = os.path.join(".claude", "skills", "orchestrator-profile", "SKILL.md")
NEGATION_LINES = (".claude/*", "!.claude/skills/", ".claude/skills/*", "!.claude/skills/orchestrator-profile/")
_USERINFO_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s@]+@")


def _git(cwd, args):
    """The CompletedProcess of `git -C <cwd> <args>`; a missing git or a hung one is a refusal, never a traceback."""
    if shutil.which("git") is None:
        raise Refused("git is not installed (or not on PATH); nothing was changed")
    try:
        return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("git could not be run (%s)" % type(exc).__name__)


def _read_draft(source):
    try:
        with open(source, encoding="utf-8", newline="") as fh:
            return fh.read()
    except UnicodeDecodeError:
        raise Refused("%s is not valid UTF-8; not touching it" % source)


def repo_top(cwd):
    """The realpath of the repo's top level, or a refusal when `cwd` is not in a repo."""
    proc = _git(cwd, ["rev-parse", "--show-toplevel"])
    top = proc.stdout.strip()
    if proc.returncode != 0 or not top:
        raise Refused("%s is not inside a git repository; nothing was changed" % cwd)
    return os.path.realpath(top)


def _inside(top, path):
    real = os.path.realpath(path)
    return real == top or real.startswith(top.rstrip(os.sep) + os.sep)


def _ignore_message(top, target, verbose_line):
    """Where the matching ignore rule lives, without a path outside the repo."""
    source, _, rest = verbose_line.partition("\t")[0].partition(":")
    pattern = rest.partition(":")[2]
    if os.path.isabs(source):
        real = os.path.realpath(source)
        where = "your local exclude file" if real.endswith(os.path.join("info", "exclude")) else "your global excludes file"
    elif source.endswith("info/exclude"):
        where = "your local exclude file"
    else:
        where = "the repo's %s" % source
    return where, pattern


def _guard_draft(draft, env, top, config_dir, cwd=None):
    literals = [("the home directory", env.get("HOME")), ("the config folder", config_dir),
                ("this repo's absolute top level", top)]
    if cwd:  # the spelling the person's shell shows (`/tmp/x`), when it differs from the resolved one (`/private/tmp/x`)
        cdup = _git(cwd, ["rev-parse", "--show-cdup"])
        if cdup.returncode == 0:
            spelled = os.path.normpath(os.path.join(os.path.abspath(cwd), cdup.stdout.strip() or "."))
            if spelled != top:
                literals.append(("this repo's absolute top level", spelled))
    for label, literal in literals:
        literal = (literal or "").rstrip("/")
        if not literal:
            continue  # a home of `/` is skipped: `apps/root/...` is not a hit
        if re.search(r"(?<![A-Za-z0-9_.-])%s(?![A-Za-z0-9_-])" % re.escape(literal), draft):
            raise Refused("the draft contains %s; a shared profile never holds an absolute path" % label)
    if _USERINFO_URL.search(draft):
        raise Refused("the draft contains a URL with user information (user@host or user:token@host); remove it")


def _checked_draft(source, personal):
    draft = _read_draft(source)
    try:
        wanted = profilelines._parse_draft(draft, personal)
    except profilelines.ProfileError as exc:
        raise Refused(str(exc))
    if not personal:
        for _heading, items in wanted:
            for item in items:
                if item.key in profilelines.PERSONAL_ONLY_KEYS:
                    raise Refused("`%s` is a personal-only key: it belongs in the personal file "
                                  "(write-profile-local), not the shared profile" % item.key)
    return draft


def profile_target(cwd):
    return os.path.join(repo_top(cwd), PROFILE_REL)


def plan_profile(env, cwd, source):
    """[(path, old, new)] for `write-profile`: the repo's shared profile with the draft's keyed items merged in."""
    top = repo_top(cwd)
    target = os.path.join(top, PROFILE_REL)
    draft = _checked_draft(source, False)
    _guard_draft(draft, env, top, config.config_dir(env), cwd)
    ignored = _git(top, ["check-ignore", "-v", "--", target])
    if ignored.returncode == 0:
        where, pattern = _ignore_message(top, target, ignored.stdout.strip())
        if where.startswith("the repo's"):
            raise Refused("the profile is ignored by git: %s has the line `%s`. Un-ignore only the profile folder: "
                          "replace a `.claude/` line with these lines in the repo's .gitignore (they expose only the "
                          "profile folder; every other .claude file stays ignored):\n  %s"
                          % (where, pattern, "\n  ".join(NEGATION_LINES)))
        raise Refused("the profile is ignored by git: %s has the line `%s`. Lines in the repo's .gitignore cannot "
                      "undo a rule on the whole `.claude/` folder in another file, so replace that line there with "
                      "these lines (they expose only the profile folder; every other .claude file stays "
                      "ignored):\n  %s" % (where, pattern, "\n  ".join(NEGATION_LINES)))
    if ignored.returncode != 1:
        raise Refused("git check-ignore could not decide about the profile path: %s"
                      % (ignored.stderr.strip() or "exit %d" % ignored.returncode))
    if not _inside(top, target):
        raise Refused("the profile path resolves outside the repo (%s); nothing was written" % os.path.realpath(target))
    old = read_text(target)
    try:
        new = profilelines.merge_profile(old, draft, repoid.main_checkout_name(top))
    except profilelines.ProfileError as exc:
        raise Refused(str(exc))
    return [(target, old, new)]


def profile_backup_dir(env, cwd):
    """`<config dir>/orchestrator-backups/<host>/<owner>/<repo>/`, or `_local/<path_key>/` for a repo with no usable
    remote (or an ambiguous one): never inside the repo."""
    key = repoid.repo_key(repo_top(cwd))
    base = os.path.join(config.config_dir(env), "orchestrator-backups")
    if "ambiguous" in key or key.get("host") is None:
        return os.path.join(base, "_local", repoid._path_key(repo_top(cwd), subprocess.run))
    return os.path.join(base, key["host"], *key["owner"].split("/"), key["repo"])


def plan_profile_local(env, cwd, source):
    """[(path, old, new)] for `write-profile-local`: the personal file with the draft merged in."""
    draft = _checked_draft(source, True)
    key = repoid.repo_key(cwd)
    if "ambiguous" in key:
        raise Refused("the remote is ambiguous (%s), so there is no one personal file. Settle it with `gh repo "
                      "set-default <owner>/<repo>` or `git config remote.<name>.gh-resolved base`, then run this again"
                      % ", ".join(key["ambiguous"]))
    target = repoid.profile_path_of_key(env, key)
    probe = os.path.dirname(os.path.realpath(target))
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe)
    inside = _git(probe, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode == 0 and inside.stdout.strip() == "true":
        ignored = _git(probe, ["check-ignore", "-q", "--", os.path.realpath(target)])
        if ignored.returncode not in (0, 1):
            raise Refused("git check-ignore could not decide whether the personal file is ignored: %s"
                          % (ignored.stderr.strip() or "exit %d" % ignored.returncode))
        if ignored.returncode == 1:
            top = _git(probe, ["rev-parse", "--show-toplevel"]).stdout.strip()
            raise Refused("the personal file would sit inside a git work tree that does not ignore it. Add the line "
                          "`orchestrator-profiles/` to that work tree's .gitignore (%s), then run this again"
                          % os.path.join(os.path.basename(top) or "the work tree", ".gitignore"))
    old = read_text(target)
    try:
        new = profilelines.merge_personal(old, draft)
    except profilelines.ProfileError as exc:
        raise Refused(str(exc))
    return [(target, old, new)]


def plan_remove_policy(env, source):
    """[(path, old, new)] for `remove-policy`: each listed line's first occurrence removed, with the indented
    continuation lines of a wrapped bullet; no other line changes. A continuation line may also be listed on its own."""
    wanted = [ln for ln in _read_draft(source).splitlines() if ln.strip()]
    path = policy_path(env)
    old = read_text(path)
    lines = (old or "").splitlines(True)
    stripped = [ln.rstrip("\r\n") for ln in lines]
    followers = {}  # a bullet's line index -> the indexes of its continuation lines
    idx = 0
    for _key, group in policy_groups(stripped):
        followers[idx] = list(range(idx + 1, idx + len(group)))
        idx += len(group)
    listed, taken, absent = set(), set(), []
    for want in wanted:
        for idx, line in enumerate(stripped):
            if idx not in listed and line == want.rstrip("\r\n"):
                listed.add(idx)
                taken.add(idx)
                taken.update(followers.get(idx, ()))
                break
        else:
            absent.append(want)
    if absent and taken:
        raise Refused("%d of the %d listed policy lines are not in the policy; nothing was changed. Run the drafting "
                      "again so the list matches the file" % (len(absent), len(wanted)))
    if not taken:
        return [(path, old, old)]
    return [(path, old, "".join(line for idx, line in enumerate(lines) if idx not in taken))]

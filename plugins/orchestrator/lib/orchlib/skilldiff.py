"""Compare the skills of two plugin version folders section by section.

A skill file is split on `## ` headings outside a fence. Text before the first heading is the section `(preamble)`.
Sections are matched by heading text. A removed and an added section in one file whose bodies are close
(`difflib.SequenceMatcher` ratio of at least RENAME_RATIO) are one `renamed` section. Sections that only changed
position, with equal bodies, are not reported. Every `*.md` under `skills/` is compared, keyed by its path under
`skills/` (`<skill>/SKILL.md`, `<skill>/references/x.md`).

`orch-skill-diff` runs with no prompt and prints what it reads, so nothing is read through a symlink or a hard link: a
`skills` folder that is a link, any link below it and a `*.md` that is not a regular file with one link are each one
`skipped` result, so a skill that is a link never reads as removed or unchanged. Another user's file, and a file or
folder that cannot be read, raise `OSError` instead: skipped or left out, a whole cache of another user's would read as
one with nothing to show. The `bin`, `lib` and `hooks` counts compare a link, to a file or a
folder, by its target text, never by what it points at.
"""
from __future__ import annotations

import difflib
import errno
import os

from . import config, private

# `private.read_regular`: a symlink, a hard link, or not a regular file. Not EPERM, another user's file.
SKIPPED = (errno.ELOOP, errno.EMLINK, errno.EINVAL)
RENAME_RATIO = 0.6
PREAMBLE = "(preamble)"
OUTSIDE = ("bin", "lib", "hooks")


class ResolveError(Exception):
    """The new version folder cannot be named."""


class Section(object):
    def __init__(self, kind, heading, new_heading=None, plus=0, minus=0, size=0, diff=()):
        self.kind = kind  # changed, added, removed, renamed
        self.heading = heading
        self.new_heading = new_heading
        self.plus = plus
        self.minus = minus
        self.size = size
        self.diff = list(diff)


class FileResult(object):
    def __init__(self, path, status, size=0, sections=(), unchanged=0, text=""):
        self.path = path  # relative to the version folder, e.g. skills/orchestrator/SKILL.md
        self.status = status  # unchanged, changed, added, removed, skipped (not read, on either side)
        self.size = size
        self.sections = list(sections)
        self.unchanged = unchanged
        self.text = text  # an added file's whole text

    @property
    def key(self):
        """The skill name for a SKILL.md, else the path under the skill's folder's parent (`<skill>/references/x.md`)."""
        rel = self.path[len("skills/"):]
        return rel[:-len("/SKILL.md")] if rel.endswith("/SKILL.md") else rel


def shown(path):
    """`path` for one printed line: as it is, or escaped (`ascii`) when it holds a character that does not print. A file
    name may hold a newline, which would read as a line of its own, or a byte that is not UTF-8, which `print` cannot
    encode."""
    return path if path.isprintable() else ascii(path)


def split_sections(text):
    """[(heading, body)] in order: `(preamble)` first, then each `## ` heading outside a fence. A repeated heading gets
    ` (2)`, ` (3)`, so every key is unique."""
    out = []
    heading, lines, fenced, seen = PREAMBLE, [], False, {}
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif line.startswith("## ") and not fenced:
            out.append((heading, "\n".join(lines)))
            heading, lines = line[3:].strip(), []
            seen[heading] = seen.get(heading, 0) + 1
            if seen[heading] > 1:
                heading = "%s (%d)" % (heading, seen[heading])
            continue
        lines.append(line)
    out.append((heading, "\n".join(lines)))
    return out


def _udiff(old, new):
    lines = list(difflib.unified_diff(old.split("\n"), new.split("\n"), "", "", n=1, lineterm=""))[2:]
    plus = sum(1 for l in lines if l.startswith("+"))
    minus = sum(1 for l in lines if l.startswith("-"))
    return plus, minus, lines


def compare_text(old, new):
    """(sections, unchanged_count) for two texts of one file."""
    a, b = dict(split_sections(old)), dict(split_sections(new))
    results, unchanged = [], 0
    for heading, body in split_sections(new):
        if heading in a:
            if a[heading] == body:
                unchanged += 1
            else:
                plus, minus, diff = _udiff(a[heading], body)
                results.append(Section("changed", heading, plus=plus, minus=minus, diff=diff))
        else:
            results.append(Section("added", heading, size=len(body.encode("utf-8")),
                                   diff=["+" + l for l in body.split("\n")], plus=len(body.split("\n"))))
    removed = [(h, a[h]) for h, _ in split_sections(old) if h not in b]
    pairs = []
    for ri, (_rh, rb) in enumerate(removed):
        for si, sec in enumerate(results):
            if sec.kind != "added":
                continue
            new_body = b[sec.heading]
            matcher = difflib.SequenceMatcher(None, rb, new_body)
            if matcher.real_quick_ratio() >= RENAME_RATIO and matcher.quick_ratio() >= RENAME_RATIO:
                ratio = matcher.ratio()
                if ratio >= RENAME_RATIO:
                    pairs.append((ratio, ri, si))
    used_r, used_s = set(), set()
    for _ratio, ri, si in sorted(pairs, reverse=True):
        if ri in used_r or si in used_s:
            continue
        used_r.add(ri)
        used_s.add(si)
        rh, rb = removed[ri]
        sec = results[si]
        plus, minus, diff = _udiff(rb, b[sec.heading])
        results[si] = Section("renamed", rh, new_heading=sec.heading, plus=plus, minus=minus, diff=diff)
    for ri, (rh, rb) in enumerate(removed):
        if ri not in used_r:
            lines = rb.split("\n")
            results.append(Section("removed", rh, minus=len(lines), diff=["-" + l for l in lines]))
    return results, unchanged


def _raise(exc):
    """`os.walk`'s `onerror`: by default it leaves out a folder it cannot list, whose files then read as removed."""
    raise exc


def _walk(top):
    """`os.walk` that raises on a folder it cannot list; a `top` that does not exist holds nothing."""
    return os.walk(top, onerror=_raise) if os.path.lexists(top) else ()


def _md_files(root):
    """{path under `root`: text} for every `*.md` under `skills/`; None in place of the text for one that is not a regular
    file with one link, and for `skills` itself or anything below it that is a link, whatever its name: a link that leads to no
    folder is listed among the files, and may stand where the other side has a skill."""
    base = os.path.join(root, "skills")
    found = {}
    if os.path.islink(base):
        return {"skills": None}
    for dirpath, dirnames, filenames in _walk(base):  # never follows a linked folder
        dirnames.sort()
        for name in dirnames:
            if os.path.islink(os.path.join(dirpath, name)):
                found[os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")] = None
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if name.endswith(".md") or os.path.islink(full):
                key = "skills/" + os.path.relpath(full, base).replace(os.sep, "/")
                try:
                    found[key] = private.read_regular(full, own_only=True).decode("utf-8", "replace")
                except OSError as exc:
                    if exc.errno not in SKIPPED:
                        raise
                    found[key] = None
    return found


def _bytes_of(full):
    """A file's bytes for the outside counts: a link's target text, never what it points at; None for anything that
    is not a regular file with one link."""
    if os.path.islink(full):
        return b"link:" + os.fsencode(os.readlink(full))
    try:
        return private.read_regular(full, own_only=True)
    except OSError as exc:
        if exc.errno in SKIPPED:
            return None
        raise


def compare(old_root, new_root):
    """A FileResult per `*.md` under `skills/` on either side, and per link there, sorted by path. A folder that is a link
    on one side is one `skipped` result: what the other side holds below it was compared with nothing, so it is left
    out rather than called removed or added."""
    old, new = _md_files(old_root), _md_files(new_root)
    skipped = {path for side in (old, new) for path, text in side.items() if text is None}
    results = []
    for path in sorted(set(old) | set(new)):
        if path in skipped:
            results.append(FileResult(path, "skipped"))
        elif any(path.startswith(folder + "/") for folder in skipped):
            continue
        elif path not in old:
            results.append(FileResult(path, "added", size=len(new[path].encode("utf-8")), text=new[path]))
        elif path not in new:
            results.append(FileResult(path, "removed"))
        elif old[path] == new[path]:
            results.append(FileResult(path, "unchanged"))
        else:
            sections, unchanged = compare_text(old[path], new[path])
            results.append(FileResult(path, "changed", sections=sections, unchanged=unchanged))
    return results


def skill_hit(result, name):
    """Whether `--skill <name>` picks `result`: the skill's SKILL.md or another `*.md` in its folder."""
    return result.key == name or result.key.startswith(name + "/")


def section_hit(result, section, selector):
    """Whether `--section "<skill>:<heading>"` picks `section` of `result`."""
    key, _, heading = selector.partition(":")
    names = {section.heading.lower(), (section.new_heading or "").lower()}
    return result.key == key and heading.strip().lower() in names


def names_skipped(path, name, whole_skill):
    """Whether the skipped `path` hides what a selector names: the file of `name` (a skill, or `<skill>/<path>.md`), or
    with `whole_skill` anything in that skill's folder. A folder hides every file below it."""
    folder = "skills/" + name
    wanted = folder if whole_skill or name.endswith(".md") else folder + "/SKILL.md"
    return (wanted == path or wanted.startswith(path + "/") or
            (whole_skill and path.startswith(folder + "/")))


def outside_counts(old_root, new_root):
    """({folder: number of files that differ, were added or were removed} for bin, lib and hooks, the number of files not
    compared). A file `_bytes_of` does not read on either side is not compared, and counted once: two hard links would
    otherwise read as the same file."""
    counts, unread = {}, 0
    for name in OUTSIDE:
        def tree(root):
            files = {}
            top = os.path.join(root, name)  # noqa: B023  tree() runs in the iteration that defines it
            if os.path.islink(top):  # `os.walk` follows a link it is given
                return {name: _bytes_of(top)}  # noqa: B023  tree() runs in the iteration that defines it
            for dirpath, dirnames, filenames in _walk(top):
                dirnames[:] = [d for d in dirnames if d != "__pycache__"]
                linked = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
                for f in filenames + linked:
                    if not f.endswith(".pyc"):
                        full = os.path.join(dirpath, f)
                        files[os.path.relpath(full, root)] = _bytes_of(full)
            return files
        a, b = tree(old_root), tree(new_root)
        skipped = {k for side in (a, b) for k, data in side.items() if data is None}
        unread += len(skipped)
        counts[name] = sum(1 for k in (set(a) | set(b)) - skipped if a.get(k) != b.get(k))
    return counts, unread


def resolve_new(old, config_dir):
    """The version folder that replaced `old`: the `installPath` in installed_plugins.json that sits in the same plugin
    folder, else the one sibling folder without `.orphaned_at`. Never guessed from modification times (the cache
    writes into superseded folders). Raises ResolveError with the reason."""
    old = os.path.realpath(old)
    plugin_dir = os.path.dirname(old)
    found = set()
    try:
        for entries in config.installed_plugins(config_dir).values():
            for entry in entries if isinstance(entries, list) else [entries]:
                path = entry.get("installPath") if isinstance(entry, dict) else None
                if path and os.path.realpath(os.path.dirname(path)) == plugin_dir and os.path.isdir(path):
                    found.add(os.path.realpath(path))
    except (OSError, ValueError, AttributeError):
        found = set()
    if len(found - {old}) >= 1:
        found.discard(old)  # an entry still on the old folder (another scope) is not the new version
    if len(found) > 1:
        raise ResolveError("installed_plugins.json names %d install paths beside %s: %s; pass both folders"
                           % (len(found), old, ", ".join(sorted(os.path.basename(f) for f in found))))
    if not found:
        siblings = [os.path.realpath(os.path.join(plugin_dir, d)) for d in sorted(os.listdir(plugin_dir))
                    if os.path.isdir(os.path.join(plugin_dir, d))
                    and not os.path.exists(os.path.join(plugin_dir, d, ".orphaned_at"))]
        if len(siblings) != 1:
            raise ResolveError("no install record names the new version beside %s and %d sibling folders lack "
                               ".orphaned_at; pass both folders" % (old, len(siblings)))
        found = set(siblings)
    new = found.pop()
    if new == old:
        raise ResolveError("%s is already the installed version; nothing newer to compare with" % old)
    return new

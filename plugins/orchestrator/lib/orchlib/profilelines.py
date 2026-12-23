"""The keyed items of a repo profile: parsing, the merge that adds or replaces them, the personal file, and the effective
view that applies the precedence rules.

A **keyed item** is a bullet `- Rule: <key>: <text>` or `- Default: <key>: <text>` plus its continuation lines (indented
lines up to the next bullet, blank line, heading or fence), so a wrapped bullet is one item. The source note is the last
thing in the item: `<!-- source: ... -->`. A personal item is `- <key>: <text>` (an override, no marker). Lines inside a
fenced block are never items and never headings.

A merge replaces or adds whole items and never removes one. Everything the draft does not touch stays byte for byte,
line endings follow the existing file, and a merge is idempotent. The design is in
docs/superpowers/specs/2026-11-20-profile-drafting-design.md.
"""
from __future__ import annotations

import re
import textwrap

from . import config

HEADINGS = ("Role map", "Readiness bar", "Review channel", "Plan contracts", "Shared-resource lanes",
            "PR and tracker rules", "Required MCP servers")
POLICY_KEY_ORDER = ("merge", "reseat-roster", "reseat-self", "standing-authorisations", "records-root", "ask-mode",
                    "model-tiers", "effort-tiers", "billing", "cache-ttl", "seat-mcp-off", "attribution")
POLICY_KEYS = frozenset(POLICY_KEY_ORDER)
PERSONAL_ONLY_KEYS = POLICY_KEYS - {"attribution"}
# Policy keys the footer and `orch-questions` read from the global policy only, so a personal-file line for one is
# never applied: (key, what to do instead).
FOOTER_READ_KEYS = (("ask-mode", "switch per effort with /orch-ask-mode"), ("records-root", "set it in the policy"))

FOOTER_ONLY = frozenset(key for key, _ in FOOTER_READ_KEYS)

_KEY = r"[a-z0-9][a-z0-9._-]*"
ITEM_START = re.compile(r"^- (Rule|Default): (%s):(?: (.*))?$" % _KEY)
PERSONAL_START = re.compile(r"^- (%s):(?: (.*))?$" % _KEY)
_KEY_ONLY = re.compile(r"^%s$" % _KEY)
_NOTE = re.compile(r"\s*<!-- source: (.+?) -->\s*$")
_FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_FENCE_CLOSE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*$")
_HEADING = re.compile(r"^(#{1,2})[ \t]+(.+?)[ \t]*$")
_BULLETISH = re.compile(r"^\s*([-*+]|\d+[.)])(\s|$)")
_LINES = re.compile(r"[^\n]*\n|[^\n]+")


class ProfileError(Exception):
    """A profile or a draft cannot be merged safely (a duplicate heading or key, a draft that is not keyed items under
    the seven headings, an item whose text would break the item model)."""


class Item:
    def __init__(self, kind, key, text, source, start, end):
        self.kind, self.key, self.text, self.source, self.start, self.end = kind, key, text, source, start, end


class Section:
    def __init__(self, name, start):
        self.name, self.start, self.end, self.items = name, start, start, []  # name None: before the first heading


class Profile:
    def __init__(self, lines, sections):
        self.lines, self.sections = lines, sections


def _lines(text):
    return _LINES.findall(text)


def _content(line):
    return line.rstrip("\r\n")


def collapse(text):
    return " ".join(text.split())


def parse(text, personal=False, strict=True):
    """The profile's sections and keyed items, in file order. `personal` reads `- <key>: <text>` items instead of
    `- Rule|Default: <key>: <text>`. `strict` refuses a repeated heading among the seven or a repeated key under one of
    them (a lenient parse keeps the first and lets the caller say so)."""
    lines = _lines(text)
    sections = [Section(None, 0)]
    fence = None
    i, n = 0, len(lines)
    while i < n:
        content = _content(lines[i])
        if fence:
            close = _FENCE_CLOSE.match(content)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= fence[1]:
                fence = None
            i += 1
            continue
        opened = _FENCE_OPEN.match(content)
        if opened:
            fence = (opened.group(1)[0], len(opened.group(1)))
            i += 1
            continue
        heading = _HEADING.match(content)
        if heading:
            sections[-1].end = i
            sections.append(Section(heading.group(2) if heading.group(1) == "##" else None, i))
            i += 1
            continue
        start = (PERSONAL_START if personal else ITEM_START).match(content)
        if start:
            kind, key, rest = (None, start.group(1), start.group(2)) if personal else start.groups()
            j = i + 1
            body = [rest or ""]
            while j < n:
                nxt = _content(lines[j])
                if not nxt.strip() or nxt[:1] not in (" ", "\t") or _BULLETISH.match(nxt) or _FENCE_OPEN.match(nxt):
                    break
                body.append(nxt.strip())
                j += 1
            joined = collapse(" ".join(body))
            note = _NOTE.search(joined)
            sections[-1].items.append(Item(kind, key, collapse(joined[:note.start()]) if note else joined,
                                           note.group(1) if note else None, i, j))
            i = j
            continue
        i += 1
    sections[-1].end = n
    if strict:
        seen = set()
        for section in sections:
            if section.name in HEADINGS:
                if section.name in seen:
                    raise ProfileError("the heading `## %s` appears twice" % section.name)
                seen.add(section.name)
            keys = set()
            if section.name in HEADINGS or (personal and section.name is None):
                for it in section.items:
                    if it.key in keys:
                        raise ProfileError("the key `%s` appears twice under %s" % (
                            it.key, "`## %s`" % section.name if section.name else "the lines before the first heading"))
                    keys.add(it.key)
    return Profile(lines, sections)


def format_item(kind, key, text, source, width=120):
    """The item as text ending in a newline: wrapped at `width` with two-space continuation lines, the source note last.
    `kind` None gives a personal item (no marker)."""
    if kind not in ("Rule", "Default", None):
        raise ProfileError("an item's kind is Rule or Default, not %r" % (kind,))
    if not _KEY_ONLY.match(key or ""):
        raise ProfileError("%r is not a valid item key (lowercase letters, digits, `.`, `_`, `-`)" % (key,))
    text = collapse(text or "")
    for part in (text, source or ""):
        if "<!--" in part or "-->" in part:
            raise ProfileError("an item's text and source cannot hold a comment marker")
    if source is not None and "\n" in source:
        raise ProfileError("a source note is one line")
    prefix = "- %s: %s:" % (kind, key) if kind else "- %s:" % key
    if text:
        wrapper = textwrap.TextWrapper(width=width, initial_indent=prefix + " ", subsequent_indent="  ",
                                       break_long_words=False, break_on_hyphens=False)
        lines = wrapper.wrap(text)
    else:
        lines = [prefix]
    i = 1
    while i < len(lines):  # a continuation line that opens like a bullet or a fence would end the item: join it up
        stripped = lines[i].strip()
        if _BULLETISH.match(stripped) or stripped.startswith(("```", "~~~")):
            lines[i - 1] += " " + stripped
            del lines[i]
        else:
            i += 1
    if source:
        note = "<!-- source: %s -->" % source
        if len(lines[-1]) + 1 + len(note) <= width:
            lines[-1] += " " + note
        else:
            lines.append("  " + note)
    return "\n".join(lines) + "\n"


def skeleton(repo_name):
    """A new profile that is a skill from its first write: frontmatter, a title, the seven headings and an empty `text`
    block under `## Required MCP servers`, which `orch-prereqs --profile` reads."""
    name = re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9._ -]", "-", repo_name or "").strip()) or "this"
    out = ["---", "name: orchestrator-profile",
           "description: Use when orchestrating or working as a seat in the %s repo - for which skill reviews, opens PRs, "
           "debugs or verifies here, what \"ready to merge\" means, who reviews, what every plan must carry, which "
           "machine-wide resources are lanes, and the PR and tracker rules." % name,
           "---", "", "# %s orchestrator profile" % name, ""]
    for heading in HEADINGS:
        out += ["## " + heading, ""]
    out += ["```text", "```"]
    return "\n".join(out) + "\n"


def _parse_draft(draft, personal):
    """[(heading or None, [Item])] from a draft that holds only keyed items under headings (and, for a personal draft,
    key lines before the first heading). Anything else is refused."""
    profile = parse(draft, personal=personal)
    in_item = set()
    for section in profile.sections:
        for it in section.items:
            if it.end - it.start != 1:
                raise ProfileError("a draft item is one line; `%s` is wrapped" % it.key)
            in_item.add(it.start)
    for idx, line in enumerate(profile.lines):
        content = _content(line)
        if not content.strip() or idx in in_item:
            continue
        heading = _HEADING.match(content)
        if heading and heading.group(1) == "##" and heading.group(2) in HEADINGS:
            continue
        if heading and heading.group(1) == "##":
            raise ProfileError("the draft heading `## %s` is not one of the seven profile headings" % heading.group(2))
        raise ProfileError("a draft holds only keyed items under the seven headings; refused line %d" % (idx + 1))
    out = []
    for section in profile.sections:
        if section.name is None and section.items and not personal:
            raise ProfileError("a draft item sits before any heading")
        if section.name is None and not section.items:
            continue
        out.append((section.name, section.items))
    return out


def _last_nonblank(lines, start, end):
    for idx in range(end - 1, start - 1, -1):
        if _content(lines[idx]).strip():
            return idx
    return None


def _merge(existing, draft, personal, repo_name):
    if existing is None:
        existing = "" if personal else skeleton(repo_name)
    eol = "\r\n" if "\r\n" in existing else "\n"
    base = parse(existing, personal=personal)
    lines = list(base.lines)
    n = len(lines)
    wanted = _parse_draft(draft, personal)
    seen_headings = set()
    for heading, _items in wanted:
        if heading in seen_headings:
            raise ProfileError("the draft names %s twice" % ("`## %s`" % heading if heading else "the key lines"))
        seen_headings.add(heading)
    replace, insert_before = {}, {}
    appended = {}
    by_name = {}
    for s in base.sections:  # the first section without a heading is the key lines; a later `# H1` must not replace it
        if s.name in HEADINGS or (personal and s.name is None):
            by_name.setdefault(s.name, s)

    def block(kind, it):
        return [ln for ln in format_item(kind, it.key, it.text, it.source).split("\n")[:-1]]

    for heading, items in wanted:
        section = by_name.get(heading)
        if section is None:
            appended[heading] = [ln for it in items for ln in block(it.kind, it)]
            continue
        existing_items = {e.key: e for e in section.items}
        new_lines = []
        for it in items:
            old = existing_items.get(it.key)
            if old is None:
                new_lines += block(it.kind, it)
            elif not (old.kind == it.kind and old.text == it.text):
                tail = lines[old.end - 1][len(_content(lines[old.end - 1])):]
                repl = [ln + eol for ln in block(it.kind, it)]
                repl[-1] = repl[-1][:-len(eol)] + tail
                replace[old.start] = (old.end, repl)
        if not new_lines:
            continue
        if section.items:
            pos = max(e.end for e in section.items)
        else:
            last = _last_nonblank(lines, section.start, section.end)
            pos = 0 if last is None and section.name is None else (last + 1 if last is not None else section.start + 1)
        insert_before.setdefault(pos, []).extend(new_lines)
        if personal and section.name is None and pos == 0 and n:
            insert_before[pos].append("")  # key lines placed above a file that starts with a heading: keep a blank line
    out = []
    for idx in range(n):
        if idx in insert_before:
            if idx > 0 and not lines[idx - 1].endswith("\n"):
                out[-1] += eol
            out.extend(ln + eol for ln in insert_before.pop(idx))
        if idx in replace:
            continue_to, repl = replace[idx]
            out.extend(repl)
            continue
        if any(start < idx < end for start, (end, _r) in replace.items()):
            continue
        out.append(lines[idx])
    if n in insert_before:
        if out and not out[-1].endswith("\n"):
            out[-1] += eol
        out.extend(ln + eol for ln in insert_before.pop(n))
    order = [h for h in HEADINGS if h in appended]
    if personal and None in appended:  # a new personal file's key lines come first
        head = [ln + eol for ln in appended[None]]
        if out:
            head.append(eol)
        out = head + out
    for heading in order:
        if out and not out[-1].endswith("\n"):
            out[-1] += eol
        if out and _content(out[-1]).strip():
            out.append(eol)
        out.append("## %s%s" % (heading, eol))
        out.extend(ln + eol for ln in appended[heading])
    return "".join(out)


def merge_profile(existing, draft, repo_name):
    """The shared profile with the draft's keyed items added or replaced. `existing` None starts from `skeleton`."""
    return _merge(existing, draft, False, repo_name)


def merge_personal(existing, draft):
    """The personal file with the draft merged the same way: `- <key>: <text>` items under the shared headings, plus
    `- <key>: <value>` lines before the first heading."""
    return _merge(existing, draft, True, None)


def classify_policy(text):
    """(owned, unowned) lines of the global policy: a bullet is owned when the policy writer's own key rule finds a
    known policy key in it, and its indented continuation lines are owned with it. Headings and blank lines are in
    neither list."""
    from . import settingsmerge  # imported here, not at the top: settingsmerge and this module must stay importable from each other
    owned, unowned = [], []
    for key, group in settingsmerge.policy_groups(text.splitlines()):
        for line in group:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            (owned if key in POLICY_KEYS else unowned).append(line)
    return owned, unowned


def _policy_values(text):
    return config.policy_values(text, POLICY_KEYS)


def _personal_keys(sections):
    """{key: text} of the personal file's lines before its first heading (the policy keys it may set)."""
    out = {}
    for section in sections:
        if section.name is None:
            for it in section.items:
                out[it.key] = it.text
    return out


def policy_choice(policy, personal):
    """{key: (source, value)} for the policy keys that have a value, in `POLICY_KEY_ORDER`: the one home of which
    line wins. The global policy sets a key; a per-repo personal line overrides it, except for the keys the footer and
    `orch-questions` read from the policy alone (`FOOTER_ONLY`), where the personal line is never applied."""
    values = _policy_values(policy)
    personal_keys = _personal_keys(parse(personal, personal=True, strict=False).sections) if personal else {}
    out = {}
    for key in POLICY_KEY_ORDER:
        if key in FOOTER_ONLY and key in personal_keys:
            if key in values:
                out[key] = ("policy", values[key])
        elif key in personal_keys and key in values:
            out[key] = ("policy, personal override", personal_keys[key])
        elif key in personal_keys:
            out[key] = ("personal", personal_keys[key])
        elif key in values:
            out[key] = ("policy", values[key])
    return out


def effective(shared, policy, personal):
    """(view lines, warnings) for the shared profile with the global policy and the per-repo personal file applied.
    Precedence: shared, then policy, then the personal file; the last wins, except that a personal line never overrides
    a team rule. The view lists keyed items and policy keys (unkeyed prose is the shared profile's own, read as a rule).

    - A personal item applies only over a shared `Default:` item with the same heading and key.
    - No shared line sets a personal-only key; `attribution` is the one a shared `Rule:` may set. A shared `Default:
      attribution` is reported, not applied.
    - With no shared profile, only the personal file's lines before its first heading are read."""
    view, warnings = [], []
    shared_items, applied = {}, {}
    if shared is not None:
        for section in parse(shared, strict=False).sections:
            if section.name not in HEADINGS:
                continue
            for it in section.items:
                if (section.name, it.key) in shared_items:
                    warnings.append("warning: duplicate shared %s / %s: the first is used" % (section.name, it.key))
                    continue
                shared_items[(section.name, it.key)] = it
    shared_attribution = None
    kept = []
    for (heading, key), it in shared_items.items():
        if key in PERSONAL_ONLY_KEYS:
            warnings.append("warning: reported shared %s / %s: a personal-only key; the policy decides" % (heading, key))
        elif key == "attribution" and it.kind == "Default":
            warnings.append("warning: reported shared %s / %s: a default is not a rule; the policy decides" % (heading, key))
        else:
            kept.append((heading, key, it))
            if key == "attribution":
                shared_attribution = it
    personal_sections = parse(personal, personal=True, strict=False).sections if personal else []
    if shared is not None:
        for section in personal_sections:
            if section.name is None:
                continue
            for it in section.items:
                match = shared_items.get((section.name, it.key)) if section.name in HEADINGS else None
                label = "%s / %s" % (section.name, it.key)
                if match is None:
                    warnings.append("warning: ignored personal %s: no team default with that key under that heading" % label)
                elif match.kind == "Rule":
                    warnings.append("warning: ignored personal %s: the shared profile marks it a rule" % label)
                else:
                    applied[(section.name, it.key)] = it.text
    for heading in HEADINGS:
        for h, key, it in kept:
            if h != heading:
                continue
            if (h, key) in applied:
                view.append("%s / %s (default, personal override): %s" % (h, key, applied[(h, key)]))
            else:
                view.append("%s / %s (%s): %s" % (h, key, it.kind.lower(), it.text))
    personal_keys = _personal_keys(personal_sections)
    choice = policy_choice(policy, personal)
    for key in POLICY_KEY_ORDER:
        if key == "attribution" and shared_attribution is not None:
            if key in personal_keys:
                warnings.append("warning: ignored personal attribution: the shared profile has a rule for it")
            continue
        if key in choice:
            view.append("policy %s (%s): %s" % ((key,) + choice[key]))
    for key, how in FOOTER_READ_KEYS:
        if key in personal_keys:
            warnings.append("warning: ignored personal %s: the footer and orch-questions read the global policy "
                            "only; %s" % (key, how))
    for key, value in personal_keys.items():
        if key not in POLICY_KEYS:
            view.append("personal %s (personal): %s" % (key, value))
    return view, warnings

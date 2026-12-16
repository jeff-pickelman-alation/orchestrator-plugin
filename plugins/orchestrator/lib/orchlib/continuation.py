"""The continuation template and its lint.

The required headings are defined here once. `orch-continuation-lint --print-template` prints them, the skills tell a
session to start from that output, and the lint checks a written continuation against the same list.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re

from orchlib import private

# Bytes. These two sections rot into a diary fastest, so each has its own limit; the whole file has one too.
SECTION_LIMITS = {"State": 8192, "Next step": 3072}
FILE_LIMIT = 32768

# (heading, what goes under it). Order is the template's order.
SEAT_SECTIONS = [
    ("State", "What is true now, each identifier re-derivable and stamped (branch, head SHA, PR, paths, and any access or permission claim: principal, resource, read-only command, when, plus a positive control for a no-access claim; an unstamped one is written as unverified) with when it was last read. Say what moves on its own. Past stretches are in this file's name plus `-history.md` beside it: read on demand, not at boot."),
    ("Next step", "The stop point, the next step, and the model TIER the next stretch needs, with the reason (about the work). Not an ID. A seat's successor runs orch-mark first."),
    ("Done and proven", "What is finished, with the evidence for each item: what the next stretch must not redo. A merged slice's entries go to the history file (`--archive --section`) before you prune them."),
    ("Blocked", "What is blocked, on what, and who owns the unblock. Write None if nothing is."),
    ("Rulings settled", "Each ruling that still steers open work, with its reason. Do not reopen. The rest go to the history file (`--archive --section`) before you prune them."),
    ("Dead ends", "Dead ends and disproved premises a successor could still walk into, your own and anyone else's, attributed."),
    ("Traps", "Each trap keyed to the trigger that should make someone read it; mechanisms a successor would rediscover. A trap that asserts a fact that can change (access, a quota, a version) is stamped like State (the command that read it and when, plus the access stamp for an access claim)."),
    ("Canonical sources", "Absolute paths to the sources to read, noting which are stale or read on demand only. A log read at boot is named with the range to read (the entries since a named marker), never a line count. A plan or spec is named by path and section, against the step that needs it."),
    ("Only copies", "What in the workspace was the only copy, where it was copied, and how the copy was verified."),
    ("In flight", "Anything running or pending that a successor would have to re-derive: what is moving now, and a superseded line goes to the history file. Write None if nothing is."),
    ("Carried to the partner", "What waits on your partner, and what is deliberately left unfiled. (Orchestrator only: name the questions on disk with the command `orch-questions list --dir <records>`, not copies, and every answer you gave your partner in chat this stretch that carries evidence and that they have not acknowledged, with its file path, dropped once acknowledged; a seat has no questions folder.)"),
]
ORCHESTRATOR_NEXT_STEP = " An orchestrator's successor boots first (`orch-boot`, `orchestrator` \u00a7 The inbox and the address file; under a workspace backend, that backend's own boot step too) before this step."
ORCHESTRATOR_SECTIONS = [(h, d + ORCHESTRATOR_NEXT_STEP if h == "Next step" else d) for h, d in SEAT_SECTIONS] + [
    ("Roster", "`- Roster file: <records>/roster` (the only home of the roster; edit it with `orch-roster`), then the domain. No chain of past orchestrator terminals: the roster file keeps `retired-terminal` rows. Retired seats' history stays in the history file."),
    ("Standing authorisations", "Each standing authorisation in force, with its scope and where it was given."),
]
KINDS = ("seat", "orchestrator")

_SPLIT = re.compile(r"[\s`()\[\]\"',\u2014]+")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_TRAIL = ".,;:!?"
_LINE_SUFFIX = re.compile(r"(?::\d+)+(?:-\d+)?$")
_PLACEHOLDER = set("<>$*{}")


def sections(kind):
    if kind == "seat":
        return SEAT_SECTIONS
    if kind == "orchestrator":
        return ORCHESTRATOR_SECTIONS
    raise ValueError("unknown kind: %s" % kind)


def required_headings(kind):
    return [h for h, _ in sections(kind)]


def template(kind):
    out = ["# Continuation: <what this is>", "", "<one line: who wrote this, when, and at which boundary>", "",
           "<!-- An output that does not exist yet (a report, a file a later step writes): cite it as `<dir>/name`, "
           "not an absolute path. The lint checks every absolute path and skips placeholders. Never create a placeholder file or directory to satisfy the lint: it makes a pending output look written. -->", ""]
    for heading, hint in sections(kind):
        out += ["## %s" % heading, "", "<!-- %s -->" % hint, ""]
    return "\n".join(out)


def absolute_paths(text):
    """Absolute filesystem paths cited in the text, in order, deduplicated.

    A path has at least two components, so a slash command (`/clear`) is not one. Placeholders (`<worktree>/x`,
    `$VAR/x`, `${VAR}/x`), home-relative and relative paths and URLs are skipped. A trailing `:line`, `:line:col` or
    `:a-b` citation and trailing punctuation are trimmed. A path in backticks is taken whole, so it may contain spaces.
    """
    found = []
    tokens = []
    for span in _CODE_SPAN.findall(text):
        if span.startswith("/"):
            tokens.append(span.strip())
    tokens += _SPLIT.split(_CODE_SPAN.sub(" ", text))
    for token in tokens:
        if not token.startswith("/") or token.startswith("//") or _PLACEHOLDER & set(token):
            continue
        token = token.rstrip(_TRAIL)
        token = _LINE_SUFFIX.sub("", token).rstrip(_TRAIL)
        token = token.rstrip("/") if len(token) > 1 else token
        if token.count("/") < 2 or token in found:
            continue
        found.append(token)
    return found


def _strip_comments(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return re.sub(r"<!--.*\Z", "", text, flags=re.S)  # an unterminated hint is still a hint


def section_bodies(text):
    """Every `## ` heading outside a fence, in order, as (heading, body).

    The body is the lines up to the next such heading, joined by `\\n`. The text is split on `\\n` only, so a body is
    the bytes on disk (`splitlines()` would also split on form feed and U+2028).
    """
    lines = text.split("\n")
    heads = []
    fenced = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif line.startswith("## ") and not fenced:
            heads.append((i, line[3:].strip()))
    out = []
    for n, (start, heading) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        out.append((heading, "\n".join(lines[start + 1:end])))
    return out


def matching_sections(bodies, heading):
    """The (heading, body) pairs `heading` names: equal, or `heading + " "` as a prefix, case-insensitive."""
    want = heading.lower()
    return [(h, b) for h, b in bodies if h.lower() == want or h.lower().startswith(want + " ")]


def size_warnings(text, limits=SECTION_LIMITS, file_limit=FILE_LIMIT):
    """`WARN` lines: one per limited heading whose matching sections sum past its limit, then one when the whole file
    is past `file_limit`. Section sizes are UTF-8 bytes of the raw bodies, comments included (they cost tokens too);
    the file total is the whole file's bytes, headings and preamble too, because a boot reads all of it.

    The file line names the three largest sections, since those are the ones to snapshot and prune."""
    bodies = section_bodies(text)
    out = []
    for heading, limit in limits.items():
        size = sum(len(b.encode("utf-8")) for _, b in matching_sections(bodies, heading))
        if size > limit:
            out.append("WARN section %s is %d bytes, over its %d limit: snapshot it (--archive) and rewrite it as what "
                       "is true now, at your next boundary" % (heading, size, limit))
    total = len(text.encode("utf-8"))
    if total > file_limit:
        biggest = sorted(((len(b.encode("utf-8")), h) for h, b in bodies), key=lambda pair: -pair[0])[:3]
        out.append("WARN the file is %d bytes, over its %d budget: the largest sections are %s; snapshot them "
                   "(--archive --section \"<heading>\") and keep what the next stretch needs"
                   % (total, file_limit, ", ".join("%s (%d)" % (h, n) for n, h in biggest)))
    return out


def history_path(path):
    """`<filename without .md>-history.md` beside the continuation (a name without `.md` gets `-history.md` appended)."""
    base = path[:-3] if path.endswith(".md") else path
    return base + "-history.md"


class SnapshotError(Exception):
    """A snapshot that cannot be taken; nothing was written."""


class UnknownSection(SnapshotError):
    """A named section the file does not have: bad input, not a failed snapshot."""


_SNAPSHOT_KEYS = ("State", "Next step")
_DEFAULT_SET = ("state", "next step")
_SECTIONS_LINE = re.compile(r"^<!-- sections: (\[.*\]) -->$")


def _snapshot_set(block):
    """The lower-cased section names a snapshot block was taken for: its `<!-- sections: <json list> -->` line (the
    second-last line, directly above the trailer). A block without that line is a default-set block."""
    lines = block.rstrip().split("\n")
    found = _SECTIONS_LINE.match(lines[-2]) if len(lines) > 1 else None
    if found:
        try:
            return tuple(json.loads(found.group(1)))
        except ValueError:
            pass
    return _DEFAULT_SET


def archived_summary(sizes):
    """`State (12 bytes) and Next step (3 bytes)`: the sizes `snapshot` returns, as one phrase."""
    parts = ["%s (%d bytes)" % pair for pair in sizes]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def snapshot(path, by, now, sections=None):
    """Append the named sections (None: State and Next step) to the continuation's history file. Returns
    (history_file, status, sizes); status is "archived" or "unchanged" and sizes is a list of (heading, bytes) per name
    given. The continuation is only read.

    The block starts with a blank line and a `## Snapshot <UTC> by <by>` heading, then every matching section of each
    name as `### <its own heading text>` plus its body verbatim, and ends with its LAST line `<!-- sha256:<hex> -->`
    (the hash is over those headings and bodies, each pair joined by SOH and the pairs by NUL). A set other than the
    default also carries `<!-- sections: <json list of lower-cased names> -->` above the trailer. The block goes out in one write plus fsync, so
    a cut-short append has no trailer. "Unchanged" means the last snapshot of the same section set, outside a fence,
    runs to a trailer equal to the new one: alternating sets never hide each other. The history file is refused if its
    first line starts `# Continuation`.
    """
    named = sections is not None
    names = tuple(dict.fromkeys(n.strip() for n in sections)) if named else _SNAPSHOT_KEYS
    ident = tuple(dict.fromkeys(n.lower() for n in names))  # identity ignores case, as heading matching does
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8")
    except UnicodeDecodeError as err:
        raise SnapshotError("not valid UTF-8: %s" % err)
    except OSError as err:
        raise SnapshotError("cannot read: %s" % (err.strerror or err))
    bodies = section_bodies(text)
    chosen = []
    for key in names:
        hit = matching_sections(bodies, key)
        if not hit:
            raise (UnknownSection if named else SnapshotError)("missing heading: %s" % key)
        chosen.append(hit)
    flat = [pair for hit in chosen for pair in hit]
    digest = hashlib.sha256("\0".join("%s\1%s" % (h, b) for h, b in flat).encode("utf-8")).hexdigest()
    trailer = "<!-- sha256:%s -->" % digest
    sizes = [(key, sum(len(b.encode("utf-8")) for _, b in hit)) for key, hit in zip(names, chosen)]
    marker = "" if ident == _DEFAULT_SET else "<!-- sections: %s -->\n" % json.dumps(list(ident))
    hist = history_path(path)
    existing = None
    if os.path.exists(hist):
        try:
            with open(hist, "rb") as fh:
                # replace: a crash that tore the last append inside a multibyte character must not wedge every later run
                existing = fh.read().decode("utf-8", "replace")
        except OSError as err:
            raise SnapshotError("cannot read the history file %s: %s" % (hist, err))
        if existing.startswith("# Continuation"):
            raise SnapshotError("%s looks like a continuation, not a history file; not appending. Move it aside (rename it), "
                                "then run --archive again: it starts a new history file" % hist)
        same = [b for h, b in section_bodies(existing) if h.startswith("Snapshot ") and _snapshot_set(b) == ident]
        if same and same[-1].rstrip().split("\n")[-1] == trailer:
            return hist, "unchanged", sizes
    stamp = now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    block = "\n## Snapshot %s by %s\n\n" % (stamp, by or "unknown")
    for heading, body in flat:
        block += "### %s\n%s\n" % (heading, body)
    block += marker + trailer + "\n"
    if existing is None:
        block = "# History: %s\n%s" % (os.path.basename(path), block)
    elif not existing.endswith("\n"):
        block = "\n" + block
    try:
        with os.fdopen(private.open_append(hist), "ab") as fh:
            fh.write(block.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as err:
        raise SnapshotError("cannot write the history file %s: %s" % (hist, err.strerror or err))
    return hist, "archived", sizes


_ROSTER_FILE = re.compile(r"^- Roster file:\s*`?([^`\s]+)`?\s*$", re.M)


def _roster_file_problems(bodies):
    """Parse the file a `- Roster file: <absolute path>` line in the Roster section names; none when the line is absent
    (an older continuation) or the path is not absolute (the path check owns that)."""
    from orchlib import roster
    out = []
    for _, body in matching_sections(bodies, "Roster"):
        for match in _ROSTER_FILE.finditer(_strip_comments(body)):
            path = match.group(1)
            if not os.path.isabs(path):
                continue
            try:
                with open(path, encoding="utf-8") as fh:
                    roster.parse(fh.read())
            except roster.RosterError as exc:
                out.append("Roster file: %s" % exc)
            except (OSError, UnicodeDecodeError):
                pass  # a missing file is already a `missing path:` problem
    return out


def lint(text, kind="seat", exists=os.path.exists):
    """Problems with a continuation, as lines; an empty list means it passes."""
    if not text.strip():
        return ["empty file"]
    problems = []
    bodies = section_bodies(text)
    for heading in required_headings(kind):
        hit = matching_sections(bodies, heading)
        if not hit:
            problems.append("missing heading: %s" % heading)
            continue
        if any(not _strip_comments(b).strip() for _, b in hit):
            problems.append("empty section: %s" % heading)
    problems.extend(_roster_file_problems(bodies))
    for path in absolute_paths(_strip_comments(text)):
        if not exists(path):
            problems.append("missing path: %s" % path)
    return problems

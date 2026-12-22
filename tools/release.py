#!/usr/bin/env python3
"""Release logic for this repo: every decision about a release is code here, tested in
plugins/orchestrator/tests/test_release.py. Python 3.9, standard library only.

Commands:
  check-title --title T [--body-file F]   print major|minor|patch|nothing for a PR title and body; exit 1 when the
                                          title is not a conventional-commit subject with a known type, or holds a
                                          backtick, $, double quote, backslash or control character, or markup that
                                          renders in release notes (a link, an image, an HTML tag, a bare URL)
  plan --root D --range R --repo-url U --date YYYY-MM-DD
                                          print the release plan for the commits in R as JSON
  apply --root D --range R --repo-url U --date YYYY-MM-DD --version V
                                          write the version into every manifest and the section into CHANGELOG.md
  bump --remote R --sha S --repo-url U [--root D]
                                          decide the bump for a tested SHA, read-only: print major|minor|patch, `initial`
                                          (no v* tag yet) or nothing (no release, or main moved past S), and write it as
                                          the `bump` step output; exit 1 when remote `stable` is not an ancestor of S
  run --remote R --sha S --date D --repo-url U --notes-file F [--dry-run] ...
                                          plan, commit, tag and push one release: main, the tag and `stable` in one
                                          atomic push (see run_release)
  check-hand-release --base REF [--root D]
                                          exit 1 when the diff from REF to HEAD changes a plugin manifest's top-level
                                          version or a CHANGELOG.md version heading (the release job owns both)
  latest-tag --remote R                   print the newest v<x.y.z> tag on the remote (nothing when none)
  release-notes --root D --tag vX.Y.Z --out F
                                          write the GitHub Release notes for that tag (from the tag's own CHANGELOG.md
                                          when the tag is in the clone, else the working tree's)

The bump table, the line format and the exit codes are in CONTRIBUTING.md. Exit codes: 0 done or
nothing to do, 1 a rule failed (an unparsed subject, a release commit in the range, manifests that differ from the
last tag, a leak-check hit, a refused push), 2 the inputs are inconsistent (versions disagree or are missing).
"""
import argparse
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

TYPES = ("feat", "fix", "docs", "chore", "test", "ci", "refactor", "style", "build", "perf", "revert")
BUMP_ORDER = {"patch": 1, "minor": 2, "major": 3}
FIRST_VERSION = "1.0.0"
FIRST_NOTES = "First versioned release"
SEED = "Versions start at 1.0.0. Each release lists its user-facing changes; the tag is the source of truth."

Commit = collections.namedtuple("Commit", "type scope breaking description pr")

SUBJECT = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^()\s][^()]*)\))?(?P<bang>!)?:\s+(?P<desc>\S.*)$")
TRAILING_PR = re.compile(r"\s+\(#(\d+)\)$")
BREAKING = re.compile(r"^BREAKING[ -]CHANGE: \S")
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
TAG = re.compile(r"^v(\d+\.\d+\.\d+)$")


class ReleaseError(Exception):
    """A rule failed. `code` is the exit status: 1 a rule, 2 inconsistent inputs."""

    def __init__(self, message, code=1, plan=None):
        Exception.__init__(self, message)
        self.code = code
        self.plan = plan  # the plan the failure came with, when there is one (the `plan` command prints it)


def parse_subject(subject):
    """A Commit, or None when the subject is not `type(scope)!: description` with a known type."""
    m = SUBJECT.match(subject.strip())
    if not m or m.group("type").lower() not in TYPES:
        return None
    desc = m.group("desc").strip()
    pr = None
    p = TRAILING_PR.search(desc)
    if p:
        pr = int(p.group(1))
        desc = desc[:p.start()].rstrip()
    if not desc:
        return None
    return Commit(m.group("type").lower(), m.group("scope"), bool(m.group("bang")), desc, pr)


TRAILER = re.compile(r"^[A-Za-z][A-Za-z0-9-]*: \S")


def _last_paragraph(body):
    """The body's footer paragraph: the last one that is not only trailer lines (a squash merge appends
    `Co-authored-by:` paragraphs after it), with fenced code removed first (an unclosed fence runs to the end)."""
    kept, fenced = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            kept.append(line)
    paragraphs = re.split(r"\n\s*\n", "\n".join(kept).strip("\n"))
    while len(paragraphs) > 1 and all(TRAILER.match(ln) and not BREAKING.match(ln) for ln in paragraphs[-1].splitlines()):
        paragraphs.pop()
    return paragraphs[-1] if paragraphs else ""


def body_is_breaking(body):
    return any(BREAKING.match(line) for line in _last_paragraph(body).splitlines())


def bump_for(subject, body):
    """"major" | "minor" | "patch" | None (no release). An unparseable subject is None; callers decide if that is fatal."""
    c = parse_subject(subject)
    if c is None:
        return None
    if c.breaking or body_is_breaking(body or ""):
        return "major"
    return {"feat": "minor", "fix": "patch", "revert": "patch"}.get(c.type)


def highest(bumps):
    best = None
    for b in bumps:
        if b and (best is None or BUMP_ORDER[b] > BUMP_ORDER[best]):
            best = b
    return best


def next_version(current, bump):
    m = SEMVER.match(current)
    if not m:
        raise ValueError("not a x.y.z version: %r" % current)
    major, minor, patch = (int(x) for x in m.groups())
    if bump == "major":
        return "%d.0.0" % (major + 1)
    if bump == "minor":
        return "%d.%d.0" % (major, minor + 1)
    if bump == "patch":
        return "%d.%d.%d" % (major, minor, patch + 1)
    raise ValueError("no such bump: %r" % bump)


# One pass over the text, alternatives tried in order at each position: an inline code span (opening and closing
# backtick runs of equal length, as Markdown has it), a backslash escape of a backtick or a backslash (a literal
# character: it neither opens a span nor needs a mention wrapper next to it escaped again), a backtick run that closes
# nothing, a mention.
_TOKEN = re.compile(
    r"(?P<span>(?<!`)(?P<fence>`+)(?!`).+?(?<!`)(?P=fence)(?!`))"
    r"|(?P<esc>\\[`\\])"
    r"|(?P<stray>`+)"
    r"|(?P<mention>\\?(?<![A-Za-z0-9])@[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?(?:/[A-Za-z0-9_-]+)?)",
    re.S)


def defuse_mentions(text):
    """Wrap each GitHub mention (`@handle`, `@org/team`) outside inline code in inline code, so a release body renders
    it as text and notifies nobody. Text in an inline code span, and an email address (a handle right after a letter
    or digit), are left alone. A backtick that closes no span is escaped, so it cannot pair with a wrapper; a mention
    next to a span gets a space between them, so the wrapper cannot fuse with the span's backticks."""
    def sub(m):
        if m.group("span"):
            return m.group("span")
        if m.group("esc"):
            return m.group("esc")
        if m.group("stray"):
            return "\\`" * len(m.group("stray"))
        before = " " if m.start() and text[m.start() - 1] == "`" else ""
        after = " " if m.end() < len(text) and text[m.end()] == "`" else ""
        return "%s`%s`%s" % (before, m.group("mention"), after)
    return _TOKEN.sub(sub, text)


# Markup a release body would render from a commit subject: a link or image (`](`), an HTML tag or autolink (`<` before
# a letter, `/`, `!` or `?`), a bare http, https or ftp URL, a `www.` address. A `<` before a space or digit (`x < 3`)
# renders as text and stays allowed, and so does a scheme GitHub does not link (`ssh://`). Markup already inside a code
# span is not markup.
ACTIVE_MARKUP = re.compile(r"\]\(|<[A-Za-z/!?]|(?:https?|ftp)://|(?<![A-Za-z0-9])www\.", re.I)
MARKUP_NOTE = ("the title holds markup that a release note would render (a link, an image, an HTML tag or a bare "
               "URL): retitle it in plain words")


def as_inline_code(text):
    """`text` as one inline code span, which a release body shows as it is: the fence is one backtick longer than the
    longest run inside, and a space pads the text when it starts or ends with a backtick."""
    fence = "`" * (max([len(r) for r in re.findall(r"`+", text)] or [0]) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return "%s%s%s%s%s" % (fence, pad, text, pad, fence)


def note_text(description):
    """The description as a release body gets it: markup that would render is shown as code, mentions are defused."""
    if ACTIVE_MARKUP.search(re.sub(r"(`+).+?\1", "", description)):
        return as_inline_code(description)
    return defuse_mentions(description)


def render_notes(version, prev, commits, repo_url):
    """The notes for one release. `commits` is a list of (Commit, full sha); a Commit whose breaking flag is set (the
    `!`, or the body token the caller found) is listed under Breaking changes. One compare line per release, none
    when there is no previous version (the first release)."""
    groups = collections.OrderedDict((("### Breaking changes", []), ("### Features", []), ("### Fixes", [])))
    for c, sha in commits:
        if c.breaking:
            key = "### Breaking changes"
        elif c.type == "feat":
            key = "### Features"
        elif c.type in ("fix", "revert"):
            key = "### Fixes"
        else:
            continue
        groups[key].append("- %s ([%s](%s/commit/%s))" % (note_text(c.description), sha[:7], repo_url, sha))
    out = []
    for heading, lines in groups.items():
        if lines:
            out.append(heading + "\n\n" + "\n".join(lines))
    if prev:
        out.append("Full changelog: %s/compare/v%s...v%s" % (repo_url, prev, version))
    return "\n\n".join(out) + "\n"


def manifest_paths(root):
    return sorted(glob.glob(os.path.join(root, "plugins", "*", ".claude-plugin", "plugin.json")))


def read_versions(root):
    """{relative manifest path: version string, "" when it has none}."""
    out = {}
    for path in manifest_paths(root):
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh).get("version")
        out[os.path.relpath(path, root)] = v if isinstance(v, str) else ""
    return out


VERSION_LINE = re.compile(r'^(  "version"\s*:\s*)"[^"\n]*"(,?)$', re.M)


def write_version(root, version):
    """Set the top-level "version" of every plugin manifest. Only a line indented two spaces counts as top level, so
    a nested dependency's version is never touched; exactly one such line per file is required."""
    paths = manifest_paths(root)
    if not paths:
        raise ReleaseError("no plugin manifest under %s" % root, 2)
    edits = []
    for path in paths:
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
        found = VERSION_LINE.findall(text)
        if len(found) != 1:
            raise ReleaseError("%s: expected exactly one top-level \"version\" line, found %d"
                               % (os.path.relpath(path, root), len(found)), 2)
        new = VERSION_LINE.sub(lambda m: '%s"%s"%s' % (m.group(1), version, m.group(2)), text)
        if json.loads(new).get("version") != version:
            raise ReleaseError("%s: the edit did not set the version" % os.path.relpath(path, root), 2)
        edits.append((path, new))
    for path, new in edits:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)


def prepend_changelog(root, section):
    """Insert `section` (a `## <version> (<date>)` heading and its notes) after the `# Changelog` heading and its seed
    text, ahead of the previous newest section. Creates the file when it is absent."""
    path = os.path.join(root, "CHANGELOG.md")
    section = section.strip("\n") + "\n"
    if not os.path.exists(path):
        text = "# Changelog\n\n%s\n\n%s" % (SEED, section)
    else:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        m = re.search(r"^## ", text, re.M)
        if m:
            text = text[:m.start()] + section + "\n" + text[m.start():]
        else:
            text = text.rstrip("\n") + "\n\n" + section
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def newest_changelog_version(root):
    path = os.path.join(root, "CHANGELOG.md")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        m = re.search(r"^## v?(\d+\.\d+\.\d+)\b", fh.read(), re.M)
    return m.group(1) if m else None


def changelog_section(root, version):
    """The body of version's CHANGELOG section (without its heading), or None."""
    path = os.path.join(root, "CHANGELOG.md")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return changelog_text_section(fh.read(), version)


def changelog_text_section(text, version):
    m = re.search(r"^## v?%s\b.*\n" % re.escape(version), text, re.M)
    if not m:
        return None
    rest = text[m.end():]
    n = re.search(r"^## ", rest, re.M)
    return (rest[:n.start()] if n else rest).strip("\n") + "\n"


HEADING = re.compile(r"^## v?\d+\.\d+\.\d+\b")


MANIFEST_PATH = re.compile(r"^plugins/[^/]+/\.claude-plugin/plugin\.json$")  # the shape manifest_paths() globs


def _version_at(root, rev, path, strict=True):
    """The top-level version of the manifest `path` at `rev`: None when the file is absent there, "" when it has
    none; ReleaseError (exit 1) when the file is not valid JSON, or None when `strict` is false (the base of a diff
    may be broken: a change that repairs it is not blamed)."""
    proc = git(root, "show", "%s:%s" % (rev, path), check=False)
    if proc.returncode != 0:
        return None
    try:
        v = json.loads(proc.stdout).get("version")
    except ValueError:
        if not strict:
            return None
        raise ReleaseError("%s at %s is not valid JSON: the release job could not read its version" % (path, rev[:12]))
    except AttributeError:
        return ""
    return v if isinstance(v, str) else ""


def hand_release_edits(root, base, head="HEAD"):
    """Messages, one per hand edit of what the release job owns in the diff from `base` to `head`: a changed
    top-level `version` in a plugin manifest, a new manifest whose version differs from the others (every release run
    would then fail on disagreeing manifests), an added or removed CHANGELOG.md version heading. ReleaseError when a
    revision does not resolve (exit 2, so a check over nothing cannot pass) or a manifest does not parse (exit 1)."""
    for rev in (base, head):
        if git(root, "rev-parse", "--verify", "-q", rev + "^{commit}", check=False).returncode != 0:
            raise ReleaseError("cannot resolve %s: the check would read an empty diff" % rev, 2)
    guide = "CONTRIBUTING.md, Releases: the release job writes versions and CHANGELOG sections; revert this edit"
    out = []
    # the change is the branch's own: from where it left `base`, so a base that moved on (a release commit) is not blamed
    base = git(root, "merge-base", base, head).stdout.strip()
    changed = git(root, "diff", "--name-only", base, head, "--", "plugins").stdout.split()
    for path in (p for p in changed if MANIFEST_PATH.match(p)):
        before, after = _version_at(root, base, path, strict=False), _version_at(root, head, path)
        if after is None or before == after:
            continue
        if before is None:
            others = {v for v in (_version_at(root, base, m, strict=False) for m in git(root, "ls-tree", "-r", "--name-only", base,
                                                                           "--", "plugins").stdout.split()
                                  if MANIFEST_PATH.match(m)) if v}
            if not others or after in others:
                continue
            out.append("%s: a new manifest carries version %r, the others carry %s. %s"
                       % (path, after, ", ".join(sorted(others)), guide))
        else:
            out.append("%s: the version changed from %r to %r by hand. %s" % (path, before, after, guide))
    diff = git(root, "diff", "-U0", base, head, "--", "CHANGELOG.md").stdout
    for line in diff.splitlines():
        if line[:1] in ("+", "-") and not line.startswith(("+++", "---")) and HEADING.match(line[1:]):
            out.append("CHANGELOG.md: version heading %s by hand (%s). %s"
                       % ("added" if line[0] == "+" else "removed", line[1:].strip(), guide))
    return out


# What a shell evaluates inside the double quotes a retyped merge command puts a title in, plus every control character
# (a newline would end the title's line, a tab hides in it), the C1 controls and the Unicode line separators.
SHELL_CHARS = re.compile(r"[`$\"\\\x00-\x1f\x7f-\x9f\u2028\u2029]")
SHELL_NOTE = ("the title holds a backtick, $, double quote, backslash or control character, which a command that "
              "retypes it could evaluate: retitle it without them")


def check_title(title, body):
    """The word `release.py check-title` prints for a title and body; raises ReleaseError for an unusable title."""
    if parse_subject(title) is None:
        hint = ""
        if title.lstrip().lower().startswith("revert"):
            hint = " GitHub's default revert title is not accepted: retitle it `revert: <the reverted title>`."
        if SHELL_CHARS.search(title) and not hint:
            hint = " Also: " + SHELL_NOTE + "."
        raise ReleaseError("not a conventional-commit title with a known type (%s): %r.%s"
                           % (", ".join(TYPES), title, hint))
    if SHELL_CHARS.search(title):
        raise ReleaseError("%s: %r" % (SHELL_NOTE, title))
    if ACTIVE_MARKUP.search(title):
        raise ReleaseError("%s: %r" % (MARKUP_NOTE, title))
    c = parse_subject(title)
    if c.type == "chore" and (c.scope or "").lower() == "release":
        raise ReleaseError("`chore(release)` is reserved for the release workflow's own commits and blocks every later "
                           "release if it lands in a range: retitle it")
    return bump_for(title, body) or "nothing"


def git(root, *args, check=True, ident=None):
    """Run git in `root`; `ident` is (name, email) for commands that record an author or committer."""
    cmd = ["git"]
    if ident:
        cmd += ["-c", "user.name=" + ident[0], "-c", "user.email=" + ident[1]]
    proc = subprocess.run(cmd + ["-C", root] + list(args), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if check and proc.returncode != 0:
        raise ReleaseError("git %s failed: %s" % (" ".join(args), (proc.stderr or proc.stdout).strip()))
    return proc


def commits_in(root, rng):
    """[(sha, subject, body)] for the range, oldest first."""
    out = git(root, "log", "--reverse", "--format=%H%x1f%s%x1f%b%x1e", rng).stdout
    rows = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if rec:
            sha, subject, body = (rec.split("\x1f") + ["", ""])[:3]
            rows.append((sha, subject, body))
    return rows


def _prev_from_range(rng):
    m = re.match(r"^v(\d+\.\d+\.\d+)\.\.", rng)
    return m.group(1) if m else None


def agreed_version(root):
    """The one version every manifest carries; ReleaseError (exit 2) naming the files when they disagree or lack one."""
    versions = read_versions(root)
    if not versions:
        raise ReleaseError("no plugin manifest under %s" % root, 2)
    missing = sorted(f for f, v in versions.items() if not v)
    if missing:
        raise ReleaseError("no version in: %s" % ", ".join(missing), 2)
    if len(set(versions.values())) != 1:
        raise ReleaseError("the manifests disagree on the version: %s"
                           % ", ".join("%s=%s" % kv for kv in sorted(versions.items())), 2)
    return next(iter(versions.values()))


def plan_release(root, rng, repo_url, prev_version=None):
    """The one planning function `plan`, `apply` and `run` share. Returns {bump, current, version, notes, unparsed};
    raises ReleaseError (with .plan set) for the cases in the module docstring."""
    current = agreed_version(root)
    if prev_version is None:
        prev_version = _prev_from_range(rng)
    if prev_version is not None and prev_version != current:
        raise ReleaseError("the manifests say %s but the last release tag is v%s" % (current, prev_version))
    rows = commits_in(root, rng)
    unparsed, release_commits, bumps, listed = [], [], [], []
    for sha, subject, body in rows:
        c = parse_subject(subject)
        if c is None:
            unparsed.append("%s %s" % (sha[:7], subject))
            continue
        if c.type == "chore" and c.scope == "release":
            release_commits.append("%s %s" % (sha[:7], subject))
        bumps.append(bump_for(subject, body))
        listed.append((c._replace(breaking=c.breaking or body_is_breaking(body)), sha))
    bump = highest(bumps)
    version = next_version(current, bump) if bump else None
    notes = render_notes(version, prev_version, listed, repo_url) if bump else ""
    plan = {"bump": bump, "current": current, "version": version, "notes": notes, "unparsed": unparsed}
    if release_commits:
        raise ReleaseError("the range holds a chore(release) commit (%s): a release commit must be the tag's own, "
                           "never inside the range being released" % "; ".join(release_commits), 1, plan)
    if unparsed:
        raise ReleaseError("subjects that are not conventional commits with a known type: %s" % "; ".join(unparsed),
                           1, plan)
    return plan


def apply_release(root, version, notes, date):
    write_version(root, version)
    prepend_changelog(root, "## %s (%s)\n\n%s" % (version, date, notes))


def remote_tags(remote, root):
    """{tag name: commit sha} for the v* tags on the remote (the peeled commit for an annotated tag)."""
    out = git(root, "ls-remote", "--tags", remote).stdout
    plain, peeled = {}, {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if not ref.startswith("refs/tags/v"):
            continue
        if ref.endswith("^{}"):
            peeled[ref[len("refs/tags/"):-3]] = sha
        else:
            plain[ref[len("refs/tags/"):]] = sha
    return {name: peeled.get(name, sha) for name, sha in plain.items()}


def newest_tag(tags):
    """(tag name, commit) of the highest v<x.y.z> tag, or None when the remote has no v* tag at all."""
    if not tags:
        return None
    semver = [(tuple(int(x) for x in TAG.match(t).group(1).split(".")), t) for t in tags if TAG.match(t)]
    if not semver:
        raise ReleaseError("the remote has v* tags but none is v<x.y.z>: %s" % ", ".join(sorted(tags)), 2)
    name = max(semver)[1]
    return name, tags[name]


def remote_main(remote, root):
    out = git(root, "ls-remote", remote, "refs/heads/main").stdout.split()
    return out[0] if out else None


def leak_check(root, *args):
    script = os.path.join(root, "tools", "leak-check.sh")
    proc = subprocess.run(["sh", script] + list(args), capture_output=True, text=True, cwd=root, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ReleaseError("the leak check refused the release (exit %d): %s"
                           % (proc.returncode, (proc.stdout + proc.stderr).strip()))


def _restore(root, sha, tag=None):
    if tag:
        git(root, "tag", "-d", tag, check=False)
    git(root, "reset", "-q", "--hard", sha, check=False)
    if git(root, "ls-files", "--error-unmatch", "CHANGELOG.md", check=False).returncode != 0:
        path = os.path.join(root, "CHANGELOG.md")
        if os.path.exists(path):
            os.unlink(path)


def stable_problem(root, remote, sha):
    """A one-line reason the remote `stable` branch cannot fast-forward to `sha`, or None (absent, or an ancestor).
    A diverged `stable` makes every release's atomic push fail, so it is checked before anyone is asked to approve."""
    out = git(root, "ls-remote", remote, "refs/heads/stable").stdout.split()
    if not out:
        return None
    if git(root, "merge-base", "--is-ancestor", out[0], sha, check=False).returncode != 0:
        git(root, "fetch", "-q", remote, "refs/heads/stable", check=False)
        if git(root, "merge-base", "--is-ancestor", out[0], sha, check=False).returncode != 0:
            return "remote stable (%s) is not an ancestor of %s: a release cannot fast-forward it" % (out[0][:7], sha[:7])
    return None


def _push(root, remote, sha, refspecs, tag):
    proc = git(root, "push", "--atomic", remote, *refspecs, check=False)
    if proc.returncode == 0:
        return 0
    _restore(root, sha, tag)
    problem = stable_problem(root, remote, sha) if "HEAD:refs/heads/stable" in refspecs else None
    if problem:
        raise ReleaseError("the push was refused and %s" % problem)
    moved = remote_main(remote, root)
    if moved and moved != sha:
        print("run: the push was refused and main has moved to %s: the newer run releases this range too" % moved[:7])
        return 0
    raise ReleaseError("the push was refused: %s" % (proc.stderr or proc.stdout).strip())


def tested_state(root, remote, sha, repo_url):
    """What a release of the tested `sha` would be, shared by `bump` and `run`: ("stale", tip) when main has moved,
    ("bootstrap", None) when the remote has no v* tag, else ("plan", (tag, plan)). Raises ReleaseError when the checkout
    is not at `sha` or the plan fails a rule."""
    tip = remote_main(remote, root)
    if tip != sha:
        return "stale", tip
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    if head != sha:
        raise ReleaseError("the checkout is at %s, not --sha %s" % (head[:7], sha[:7]))
    newest = newest_tag(remote_tags(remote, root))
    if newest is None:
        return "bootstrap", None
    tag, tagsha = newest
    return "plan", (tag, plan_release(root, "%s..%s" % (tagsha, sha), repo_url, prev_version=tag[1:]))


def bump_release(args):
    root = os.path.abspath(args.root)
    state, payload = tested_state(root, args.remote, args.sha, args.repo_url)
    if state == "stale":
        print("bump: main is at %s, not the tested %s: nothing to release here" % ((payload or "nothing")[:7], args.sha[:7]))
        value = ""
    elif state == "bootstrap":
        value = "initial"
    else:
        value = payload[1]["bump"] or ""
    if value:
        problem = stable_problem(root, args.remote, args.sha)
        if problem:
            raise ReleaseError(problem)
    print(value)
    emit_output("bump", value)
    return 0


def run_release(args):
    root = os.path.abspath(args.root)
    dry = args.dry_run or os.environ.get("RELEASE_DRY_RUN") == "true"
    if not dry and not (args.bot_name and args.bot_email):
        raise ReleaseError("--bot-name and --bot-email are required for a real release", 2)
    ident = (args.bot_name, args.bot_email)
    sha = args.sha
    state, payload = tested_state(root, args.remote, sha, args.repo_url)
    if state == "stale":
        print("run: main is at %s, not the tested %s: nothing to release here, the newer run covers this range"
              % ((payload or "nothing")[:7], sha[:7]))
        return 0
    if state == "bootstrap":
        version = agreed_version(root)
        if version != FIRST_VERSION:
            raise ReleaseError("bootstrap needs every manifest at %s, found %s" % (FIRST_VERSION, version), 2)
        tag = "v" + FIRST_VERSION
        with open(args.notes_file, "w", encoding="utf-8") as fh:
            fh.write(FIRST_NOTES + "\n")
        if dry:
            print("run (dry run): bootstrap: would tag %s on %s and push nothing else" % (tag, sha[:7]))
            return 0
        git(root, "tag", "-a", tag, "-m", tag, sha, ident=ident)
        _push(root, args.remote, sha, ["refs/tags/%s:refs/tags/%s" % (tag, tag)], tag)
        print("run: tagged %s on %s" % (tag, sha[:7]))
        emit_output("version", FIRST_VERSION)
        return 0
    tag, plan = payload
    if not plan["bump"]:
        print("run: no release: nothing since %s needs a version" % tag)
        return 0
    version, notes = plan["version"], plan["notes"]
    with open(args.notes_file, "w", encoding="utf-8") as fh:
        fh.write(notes)
    tmp = tempfile.mkdtemp()
    try:
        message = os.path.join(tmp, "message.txt")
        with open(message, "w", encoding="utf-8") as fh:
            fh.write("chore(release): v%s\n\n%s" % (version, notes))
        if dry:
            leak_check(root, "--message", message)
            print("run (dry run): %s release: would commit chore(release): v%s, tag v%s and push main, the tag and "
                  "stable; pushed nothing\n%s" % (plan["bump"], version, version, notes))
            return 0
        apply_release(root, version, notes, args.date)
        try:
            leak_check(root)
            leak_check(root, "--message", message)
        except ReleaseError:
            _restore(root, sha)
            raise
        git(root, "add", "CHANGELOG.md", *sorted(read_versions(root)))
        git(root, "commit", "-q", "-F", message, ident=ident)
        git(root, "tag", "-a", "v" + version, "-m", "v" + version, ident=ident)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _push(root, args.remote, sha, ["HEAD:refs/heads/main", "HEAD:refs/heads/stable",
                       "refs/tags/v%s:refs/tags/v%s" % (version, version)], "v" + version)
    print("run: released v%s (%s) on %s" % (version, plan["bump"], git(root, "rev-parse", "--short", "HEAD").stdout.strip()))
    emit_output("version", version)
    return 0


def emit_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s=%s\n" % (key, value))


def tag_changelog_section(root, tag, version):
    """The version's CHANGELOG section as the tag holds it, or None when the tag is not in the clone."""
    proc = git(root, "show", "%s:CHANGELOG.md" % tag, check=False)
    if proc.returncode != 0:
        return None
    return changelog_text_section(proc.stdout, version)


def release_notes(root, tag):
    version = tag[1:] if tag.startswith("v") else tag
    section = tag_changelog_section(root, tag, version) or changelog_section(root, version)
    if section is not None:
        return section
    if version == FIRST_VERSION:
        return FIRST_NOTES + "\n"
    raise ReleaseError("CHANGELOG.md has no section for %s" % version)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="release.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ct = sub.add_parser("check-title")
    ct.add_argument("--title", required=True)
    ct.add_argument("--body-file")
    for name in ("plan", "apply"):
        sp = sub.add_parser(name)
        sp.add_argument("--root", default=".")
        sp.add_argument("--range", required=True)
        sp.add_argument("--repo-url", required=True)
        sp.add_argument("--date", required=True)
        if name == "apply":
            sp.add_argument("--version", required=True)
    rn = sub.add_parser("run")
    rn.add_argument("--root", default=".")
    rn.add_argument("--remote", required=True)
    rn.add_argument("--sha", required=True)
    rn.add_argument("--date", required=True)
    rn.add_argument("--repo-url", required=True)
    rn.add_argument("--notes-file", required=True)
    rn.add_argument("--dry-run", action="store_true")
    rn.add_argument("--bot-name")
    rn.add_argument("--bot-email")
    bp = sub.add_parser("bump")
    bp.add_argument("--root", default=".")
    bp.add_argument("--remote", required=True)
    bp.add_argument("--sha", required=True)
    bp.add_argument("--repo-url", required=True)
    hr = sub.add_parser("check-hand-release")
    hr.add_argument("--root", default=".")
    hr.add_argument("--base", required=True)
    lt = sub.add_parser("latest-tag")
    lt.add_argument("--root", default=".")
    lt.add_argument("--remote", required=True)
    rnotes = sub.add_parser("release-notes")
    rnotes.add_argument("--root", default=".")
    rnotes.add_argument("--tag", required=True)
    rnotes.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check-title":
            body = ""
            if args.body_file:
                with open(args.body_file, encoding="utf-8") as fh:
                    body = fh.read()
            print(check_title(args.title, body))
            return 0
        root = os.path.abspath(args.root)
        if args.cmd == "plan":
            try:
                plan = plan_release(root, args.range, args.repo_url)
            except ReleaseError as err:
                if err.plan is not None:
                    print(json.dumps(err.plan, indent=2))
                raise
            print(json.dumps(plan, indent=2))
            return 0
        if args.cmd == "apply":
            plan = plan_release(root, args.range, args.repo_url)
            if plan["version"] != args.version:
                raise ReleaseError("the plan says %s, not %s" % (plan["version"], args.version))
            apply_release(root, args.version, plan["notes"], args.date)
            return 0
        if args.cmd == "check-hand-release":
            problems = hand_release_edits(root, args.base)
            for problem in problems:
                print("release.py: %s" % problem, file=sys.stderr)
            return 1 if problems else 0
        if args.cmd == "run":
            return run_release(args)
        if args.cmd == "bump":
            return bump_release(args)
        if args.cmd == "latest-tag":
            newest = newest_tag(remote_tags(args.remote, root))
            print(newest[0] if newest else "")
            return 0
        if args.cmd == "release-notes":
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(release_notes(root, args.tag))
            return 0
    except ReleaseError as err:
        print("release.py: %s" % err, file=sys.stderr)
        return err.code
    return 2


if __name__ == "__main__":
    sys.exit(main())

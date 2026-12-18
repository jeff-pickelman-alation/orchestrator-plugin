#!/usr/bin/env python3
"""review-coverage.py <run>.jsonl <head ref> [--base <ref>]

Which paths of a branch a headless review run received at the head, read from the run's own tool calls and results,
never from its reply. Where and when it runs, and what a `not read` path asks of the runner: REVIEW.md § Running the
review. The paths are `git diff --name-only -z -M <base>...<head ref>` in the current directory (base `origin/main`):
a rename is its new name, a deletion its old one.

A path counts as read when the run received its head content:
  - a `diff --git` header in the result of `git diff <base>...<head>`, or
  - the result of `git show <head>:<path>`,
where each side is any spelling git resolves to the same commit (a ref, a full SHA, a prefix), and a diff header counts
only with at least one line of its own after it. Either command counts alone or piped into filters that pass content
through (sed, head, tail, grep, cut, cat, nl); a piped diff counts only the headers that reach the result. Any part of
a path's head content counts: the check is for another base or a skipped path, not for every line read. Any other shape (a chain, a redirect to a file, a pipe into anything else) counts nothing.
A result that failed, or that was cut to a preview because it was too large, counts nothing; a Read of the saved full
output counts as that command's result, a partial Read included (`git diff` headers are read from what it returned).

  - <path>: read | - <path>: not read      (one line per path of the diff, sorted)

Exit 0 every path was read, 1 one or more not read, 2 bad input (a run file that is not a finished stream-json run, a
ref git cannot resolve, a diff with no paths).
"""
import argparse
import json
import re
import shlex
import subprocess
import sys

PERSISTED = "<persisted-output>"
SAVED = re.compile(r"Full output saved to: (\S+)")
# A Read result numbers its lines (`<spaces><n><tab or arrow>`); a Bash result is the command's output as printed.
HEADER_BASH = re.compile(r"^diff --git (.*)$", re.M)
HEADER_READ = re.compile(r"^\s*\d+[\t\u2192]diff --git (.*)$", re.M)
FILTERS = ("sed", "head", "tail", "grep", "cut", "cat", "nl")  # each passes file content through
# Redirections that leave a counted result as the command's own output.
QUIET = (["2", ">", "/dev/null"], ["2", ">&", "1"])
ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


class BadInput(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("review-coverage.py: %s\n" % message)
        sys.exit(2)


def unquote(text):
    """A path as git prints it: C-quoted (`"..."` with backslash escapes and octal bytes) when it holds special or
    non-ASCII characters, else as is."""
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return text
    out, body, i = bytearray(), text[1:-1], 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 == len(body):
            out += ch.encode("utf-8")
            i += 1
        elif re.match(r"[0-7]{3}", body[i + 1:i + 4]):
            out.append(int(body[i + 1:i + 4], 8))
            i += 4
        else:
            out.append(ESCAPES.get(body[i + 1], ord(body[i + 1])))
            i += 2
    return out.decode("utf-8", "replace")


def header_path(rest):
    """The `b/` side of a `diff --git <a> <b>` header: the head's name of the path."""
    quoted = re.match(r'^(?:"(?:[^"\\]|\\.)*"|\S.*?) ("b/(?:[^"\\]|\\.)*")$', rest)
    if quoted:
        return unquote('"' + quoted.group(1)[3:])
    half = (len(rest) - 1) // 2
    if len(rest) % 2 and rest.startswith("a/") and rest[half + 1:].startswith("b/") and rest[2:half] == rest[half + 3:]:
        return rest[half + 3:]  # the same name on both sides, spaces and ` b/` inside it included
    plain = re.match(r"^(?:\"(?:[^\"\\]|\\.)*\"|a/.*?) b/(.*)$", rest)
    return plain.group(1) if plain else None


def shown(path):
    """`path` as the report prints it: C-quoted, as git does, when it holds a control character, a quote or a backslash,
    so a file name cannot forge or hide a line of the report."""
    if not re.search(r'[\x00-\x1f\x7f"\\]', path):
        return path
    out = []
    for ch in path:
        back = next((k for k, v in ESCAPES.items() if v == ord(ch)), None)
        out.append("\\" + back if back else "\\%03o" % ord(ch) if ord(ch) < 32 or ord(ch) == 127 else ch)
    return '"%s"' % "".join(out)


def diff_paths(text, header):
    """The `b/` paths of the `diff --git` headers in `text` that are followed by at least one line of their own: a
    header alone (a `grep '^diff --git'` result) shows none of the file."""
    found = list(header.finditer(text))
    paths = set()
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        path = header_path(m.group(1))
        if path and text[m.end():end].strip():
            paths.add(path)
    return paths


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _stages(command):
    """The command's pipeline stages as argv lists, or None for any other shell shape."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return None
    for quiet in QUIET:
        n = len(quiet)
        tokens = [t for i, t in enumerate(tokens)
                  if not any(tokens[j:j + n] == quiet for j in range(max(0, i - n + 1), i + 1))]
    stages, argv = [], []
    for token in tokens + ["|"]:
        if token == "|":
            if not argv:
                return None
            stages.append(argv)
            argv = []
        elif token and set(token) <= set("|&;<>()"):
            return None
        else:
            argv.append(token)
    return stages


def _source(tool, given, resolve, base, head):
    """What one tool call can count for: ("diff", None) for a head diff, ("show", paths) for a show of head paths,
    ("read", file) for a Read; else None."""
    if tool == "Read":
        return ("read", given.get("file_path")) if isinstance(given.get("file_path"), str) else None
    if tool != "Bash" or not isinstance(given.get("command"), str):
        return None
    stages = _stages(given["command"])
    if not stages or any(s[0] not in FILTERS for s in stages[1:]):
        return None
    argv = [a for a in stages[0] if a != "--no-pager"]
    if len(argv) < 3 or argv[0] != "git":
        return None
    if argv[1] == "diff":
        for arg in argv[2:]:
            left, sep, right = arg.partition("...")
            if sep and resolve(left) == base and resolve(right) == head:
                return ("diff", None)
        return None
    if argv[1] == "show":
        paths = []
        for arg in argv[2:]:
            rev, sep, path = arg.partition(":")
            if sep and path and resolve(rev) == head:
                paths.append(path)
        return ("show", tuple(paths)) if paths else None
    return None


def paths_read(rows, resolve, base, head):
    """The set of paths whose head content the run received. `resolve(rev)` is the full SHA git gives `rev`, or None;
    `base` and `head` are the two full SHAs."""
    calls, saved, read = {}, {}, set()
    for row in rows:
        content = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                calls[block.get("id")] = _source(block.get("name"), block["input"], resolve, base, head)
            elif block.get("type") == "tool_result":
                source = calls.get(block.get("tool_use_id"))
                text = _text(block.get("content"))
                if source is None or block.get("is_error"):
                    continue
                header = HEADER_BASH
                if source[0] == "read":
                    source, header = saved.get(source[1]), HEADER_READ
                    if source is None:
                        continue
                elif text.startswith(PERSISTED):
                    found = SAVED.search(text)
                    if found:
                        saved[found.group(1)] = source
                    continue
                read.update(diff_paths(text, header) if source[0] == "diff" else source[1])
    return read


def load(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
    except ValueError:  # a line that is not JSON, or bytes that are not UTF-8 (a run cut mid-write)
        raise BadInput("%s is not a stream-json run (a line is not JSON or not UTF-8)" % path)
    if not any(isinstance(r, dict) and r.get("type") == "result" for r in rows):
        raise BadInput("%s holds no result row: not a finished stream-json run" % path)
    return rows


def _git(*args):
    proc = subprocess.run(("git",) + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        first = (proc.stderr.decode("utf-8", "replace").strip().splitlines() or ["failed"])[0]
        raise BadInput("git %s: %s" % (" ".join(args), first))
    return proc.stdout.decode("utf-8", "replace")


def resolver():
    """rev -> full SHA, or None, through `git rev-parse` in the current directory; a rev that could be read as an
    option is never passed."""
    cache = {}

    def resolve(rev):
        if rev not in cache:
            cache[rev] = None
            if rev and not rev.startswith("-"):
                try:
                    cache[rev] = _git("rev-parse", "--verify", "--quiet", rev + "^{commit}").strip() or None
                except BadInput:
                    pass
        return cache[rev]
    return resolve


def main(argv):
    p = Parser(prog="review-coverage.py", description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("run")
    p.add_argument("head")
    p.add_argument("--base", default="origin/main")
    args = p.parse_args(argv)
    resolve = resolver()
    try:
        rows = load(args.run)
        base, head = resolve(args.base), resolve(args.head)
        for ref, sha in ((args.base, base), (args.head, head)):
            if sha is None:
                raise BadInput("git cannot resolve %s to a commit" % ref)
        expected = sorted(set(_git("diff", "--name-only", "-z", "-M", "%s...%s" % (base, head)).split("\0")) - {""})
        if not expected:
            raise BadInput("git diff %s...%s names no path" % (args.base, args.head))
    except (BadInput, OSError) as exc:
        sys.stderr.write("review-coverage.py: %s\n" % exc)
        return 2
    got = paths_read(rows, resolve, base, head)
    for path in expected:
        print("- %s: %s" % (shown(path), "read" if path in got else "not read"))
    return 0 if set(expected) <= got else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Forge text (a title, body, reply, comment) is never retyped into a command a skill or guide shows: it reaches the
command through a variable a `gh ... --jq` or `git` read filled. The scan reads fenced blocks and code spans of the
Markdown under `plugins/*/skills`, `plugins/*/examples`, `docs/` and the repository root, and flags a forge placeholder
that shares a span (a fenced line, an inline code span) with a command word. A temp tree with a planted retyped title
must fail the same scan."""
import glob
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)
import mdshell

FORGE = ("<title>", "<body>", "<summary>", "<reply>", "<comment>", "<review body>", "<message>", "<description>")
COMMAND = re.compile(r"\b(?:gh|git)\b")
MERGE_BLOCK = os.path.join("plugins", "orchestrator", "skills", "carrying-a-pr", "SKILL.md")
EXAMPLE_PROFILE = os.path.join("plugins", "orchestrator", "examples", "orchestrator-profile", "SKILL.md")
# (path, text the line must hold, reason): a row per hit the tree needs, never widened silently.
ALLOWED = (
    ("docs/platform-notes.md", "gh: <message> (HTTP <code>)", "a quoted `gh` error line, not a command to run"),
)


def markdown_paths(root):
    """Every Markdown file the scan reads, relative to `root`: skills, examples, docs and the root's own files."""
    found = set()
    for pattern in ("plugins/*/skills/**/*.md", "plugins/*/examples/**/*.md", "docs/**/*.md", "*.md"):
        found.update(glob.glob(os.path.join(root, pattern), recursive=True))
    return sorted(os.path.relpath(p, root) for p in found)


def forge_text_problems(text, path):
    """`path:line: <line>` for each fenced command or inline code span holding a forge placeholder and a command
    word."""
    problems = []
    for number, shown, spans in mdshell.shell_candidates(text):
        for span in spans:
            if COMMAND.search(span) and any(p in span for p in FORGE) \
                    and not any(path == a and marker in shown for a, marker, _why in ALLOWED):
                problems.append("%s:%d: %s" % (path, number, shown))
                break
    return problems


def tree_problems(root):
    out = []
    for rel in markdown_paths(root):
        with open(os.path.join(root, rel), encoding="utf-8") as fh:
            out.extend(forge_text_problems(fh.read(), rel))
    return out


def merge_block(text):
    """The fenced `gh pr merge` block of a skill's § GitHub commands, as one string (empty when absent)."""
    start = text.find("gh pr merge")
    return text[max(0, text.rfind("```", 0, start)):text.find("```", start)] if start >= 0 else ""


DIGEST_REFUSAL = "the PR title or body changed since the question"


def digest_check_problems(block):
    out = []
    if block.count("git hash-object --stdin") != 2:
        out.append("the title and the body are each digested with `git hash-object --stdin`")
    if DIGEST_REFUSAL not in block:
        out.append("the mismatch line is missing")
    if not re.search(r'if \[ "\$dt" = [^\]]+ \] && \[ "\$d" = [^\]]+ \]; then\s+gh pr merge', block):
        out.append("the digest comparison does not gate `gh pr merge`")
    return out


class ForgeTextCommandTests(unittest.TestCase):
    def test_no_retyped_forge_text_in_commands(self):
        self.assertEqual(tree_problems(REPO), [])

    def test_scan_saw_files(self):
        self.assertGreater(len(markdown_paths(REPO)), 20)

    def test_the_allowed_rows_are_few_and_live(self):
        self.assertLessEqual(len(ALLOWED), 5)
        for path, marker, _why in ALLOWED:
            with open(os.path.join(REPO, path), encoding="utf-8") as fh:
                self.assertTrue(any(marker in line for line in fh), "dead ALLOWED row: %s" % marker)

    def test_a_planted_retyped_title_fails(self):
        text = "intro\n\n```sh\ngh pr merge 3 --squash --subject \"<title> (#<N>)\"\n```\n"
        self.assertEqual(forge_text_problems(text, "skills/x/SKILL.md"),
                         ["skills/x/SKILL.md:4: gh pr merge 3 --squash --subject \"<title> (#<N>)\""])

    def test_a_continued_command_is_one_span(self):
        text = "```sh\ngh pr merge <N> --squash \\\n  --subject \"<title>\"\n```\n"
        self.assertEqual(len(forge_text_problems(text, "x.md")), 1)
        chained = "```sh\nt=$(gh pr view 1) &&\n  echo \"<title>\"\n```\n"
        self.assertEqual(len(forge_text_problems(chained, "x.md")), 1)

    def test_a_planted_file_in_a_tree_fails_the_scan(self):
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        skill = os.path.join(tmp, "plugins", "p", "skills", "s")
        os.makedirs(skill)
        with open(os.path.join(skill, "SKILL.md"), "w", encoding="utf-8") as fh:
            fh.write("```sh\ngh api x -f body='<reply>'\n```\n")
        self.assertEqual(len(tree_problems(tmp)), 1)

    def test_the_read_form_passes(self):
        text = ("```sh\n"
                "t=$(gh pr view 3 --repo o/r --json title --jq .title) &&\n"
                "  gh pr merge 3 --repo o/r --squash --subject \"$t (#<N>)\" --body \"$b\"\n"
                "```\n")
        self.assertEqual(forge_text_problems(text, "x.md"), [])

    def test_prose_mention_is_not_a_command(self):
        self.assertEqual(forge_text_problems("The PR's <title> goes in the question text.\n", "x.md"), [])
        self.assertEqual(forge_text_problems("Write `<title>` in the question.\n", "x.md"), [])

    def test_the_digest_check_is_pinned(self):
        with open(os.path.join(REPO, MERGE_BLOCK), encoding="utf-8") as fh:
            block = merge_block(fh.read())
        self.assertEqual(digest_check_problems(block), [])
        self.assertEqual(digest_check_problems(block.replace("git hash-object --stdin", "cat", 1)),
                         ["the title and the body are each digested with `git hash-object --stdin`"])
        self.assertEqual(digest_check_problems(block.replace(DIGEST_REFUSAL, "")),
                         ["the mismatch line is missing"])
        ungated = block.replace("then\n    gh pr merge", ";\n    gh pr merge")
        self.assertEqual(digest_check_problems(ungated), ["the digest comparison does not gate `gh pr merge`"])
        with open(os.path.join(REPO, EXAMPLE_PROFILE), encoding="utf-8") as fh:
            self.assertEqual(digest_check_problems(merge_block(fh.read())), [])


if __name__ == "__main__":
    unittest.main()

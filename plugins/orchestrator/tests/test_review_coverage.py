"""Tests for tools/review-coverage.py: which paths of a branch a headless review run received at the head, read from the
run's own tool calls and results (REVIEW.md § Running the review)."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
TOOL = os.path.join(REPO, "tools", "review-coverage.py")
sys.path.insert(0, HERE)
from gitfix import GitCase, git


def _load():
    loader = importlib.machinery.SourceFileLoader("review_coverage", TOOL)
    spec = importlib.util.spec_from_loader("review_coverage", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


rc = _load()

BASE = "b" * 40
HEAD = "c" * 40
REFS = {"origin/main": BASE, "origin/HEAD": BASE, "HEAD": BASE, "origin/fix/x": HEAD, HEAD: HEAD, BASE: BASE}


def resolve(rev):
    return REFS.get(rev) or next((sha for sha in (HEAD, BASE) if len(rev) >= 7 and sha.startswith(rev)), None)


class Run:
    """A stream-json run built one tool call at a time."""

    def __init__(self):
        self.rows = []
        self.n = 0

    def call(self, tool, given, result, is_error=False):
        self.n += 1
        tid = "t%d" % self.n
        self.rows.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tid, "name": tool, "input": given}]}})
        block = {"type": "tool_result", "tool_use_id": tid, "content": result}
        if is_error:
            block["is_error"] = True
        self.rows.append({"type": "user", "message": {"content": [block]}})
        return self

    def bash(self, command, result, is_error=False):
        return self.call("Bash", {"command": command}, result, is_error)

    def read(self, path, result, is_error=False):
        return self.call("Read", {"file_path": path}, result, is_error)

    def got(self):
        return rc.paths_read(self.rows, resolve, BASE, HEAD)


def diff_of(*paths):
    return "".join("diff --git a/%s b/%s\nindex 1..2 100644\n--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n-x\n+y\n"
                   % (p, p, p, p) for p in paths)


PERSISTED = ("<persisted-output>\nOutput too large (156.2KB). Full output saved to: /cfg/tool-results/out1.txt\n\n"
             "Preview (first 2KB):\n")


class ParseTests(unittest.TestCase):
    def test_a_head_diff_counts_its_headers(self):
        got = Run().bash("git diff origin/main...origin/fix/x", diff_of("a.py", "docs/b.md")).got()
        self.assertEqual(got, {"a.py", "docs/b.md"})

    def test_any_spelling_of_the_two_commits_counts(self):
        got = Run().bash("git diff HEAD...%s -- a.py" % HEAD[:9], diff_of("a.py")).got()
        self.assertEqual(got, {"a.py"})

    def test_a_diff_against_another_base_counts_nothing(self):
        self.assertEqual(Run().bash("git diff %s...origin/fix/x" % ("d" * 40), diff_of("a.py")).got(), set())

    def test_a_two_dot_or_one_commit_diff_counts_nothing(self):
        run = Run().bash("git diff origin/main origin/fix/x", diff_of("a.py"))
        run.bash("git diff origin/fix/x", diff_of("b.py"))
        self.assertEqual(run.got(), set())

    def test_a_show_at_the_head_counts_its_path(self):
        self.assertEqual(Run().bash("git show origin/fix/x:plugins/a.py", "x = 1\n").got(), {"plugins/a.py"})

    def test_a_show_at_the_base_counts_nothing(self):
        self.assertEqual(Run().bash("git show origin/main:plugins/a.py", "x = 1\n").got(), set())

    def test_a_failed_result_counts_nothing(self):
        run = Run().bash("git show origin/fix/x:a.py", "fatal: path 'a.py' does not exist", is_error=True)
        run.bash("git diff origin/main...origin/fix/x", diff_of("b.py"), is_error=True)
        self.assertEqual(run.got(), set())

    def test_a_pipe_into_a_read_only_filter_counts(self):
        run = Run().bash("git show origin/fix/x:a.py | sed -n '1,40p'", "x = 1\n")
        run.bash("git diff origin/main...origin/fix/x 2>&1 | head -200", diff_of("b.py"))
        run.bash("git --no-pager show %s:c.py 2>/dev/null | grep -n def | cut -c1-80" % HEAD, "1:def f():\n")
        self.assertEqual(run.got(), {"a.py", "b.py", "c.py"})

    def test_a_piped_diff_counts_only_the_headers_that_survive(self):
        cut = diff_of("a.py", "b.py").split("diff --git a/b.py")[0]
        self.assertEqual(Run().bash("git diff origin/main...origin/fix/x | head -8", cut).got(), {"a.py"})

    def test_a_pipe_into_anything_else_or_a_chain_counts_nothing(self):
        run = Run().bash("git show origin/fix/x:a.py | python3 -c 'import sys'", "x = 1\n")
        run.bash("git show origin/fix/x:b.py && echo ok", "x = 1\nok\n")
        run.bash("git show origin/fix/x:c.py > out.txt; cat out.txt", "x = 1\n")
        run.bash("cat x | git show origin/fix/x:d.py", "x = 1\n")
        self.assertEqual(run.got(), set())

    def test_a_read_of_a_persisted_counted_result_counts(self):
        run = Run().bash("git diff origin/main...origin/fix/x", PERSISTED + diff_of("a.py")[:40])
        self.assertEqual(run.got(), set(), "a preview alone counts nothing")
        run.read("/cfg/tool-results/out1.txt", "     1\tdiff --git a/a.py b/a.py\n     2\tindex 1..2\n"
                                                "    30\u2192diff --git a/b.py b/b.py\n    31\u2192@@ -1 +1 @@\n")
        self.assertEqual(run.got(), {"a.py", "b.py"})

    def test_a_refused_read_of_a_persisted_result_counts_nothing(self):
        run = Run().bash("git show origin/fix/x:big.py", PERSISTED + "x = 1\n")
        run.read("/cfg/tool-results/out1.txt", "Claude requested permissions to read from /cfg/tool-results/out1.txt, "
                                               "but you haven't granted it yet.", is_error=True)
        self.assertEqual(run.got(), set())

    def test_a_read_of_any_other_file_counts_nothing(self):
        self.assertEqual(Run().read("/repo/a.py", "     1\tdiff --git a/a.py b/a.py\n").got(), set())

    def test_a_line_number_prefix_counts_only_in_a_read(self):
        context = " 12\tdiff --git a/fake.py b/fake.py\n"
        self.assertEqual(Run().bash("git diff origin/main...origin/fix/x", context).got(), set())

    def test_a_quoted_header_is_unquoted(self):
        text = 'diff --git "a/docs/caf\\303\\251 x.md" "b/docs/caf\\303\\251 x.md"\nnew file mode 100644\n'
        self.assertEqual(Run().bash("git diff origin/main...origin/fix/x", text).got(), {"docs/caf\u00e9 x.md"})

    def test_a_rename_counts_the_new_name_and_a_name_with_spaces_holds(self):
        text = "diff --git a/old.py b/new.py\nsimilarity index 90%\ndiff --git a/a b/c.md b/a b/c.md\n@@ -1 +1 @@\n"
        self.assertEqual(Run().bash("git diff origin/main...origin/fix/x", text).got(), {"new.py", "a b/c.md"})

    def test_rows_of_other_shapes_are_skipped(self):
        rows = [{"type": "system"}, {"message": {"content": "text"}}, {"message": {"content": [1, {"type": "x"}]}},
                "row"]
        self.assertEqual(rc.paths_read(rows, resolve, BASE, HEAD), set())

    def test_unquote(self):
        self.assertEqual(rc.unquote('"a\\tb\\\\c\\"d\\303\\251"'), 'a\tb\\c"d\u00e9')
        self.assertEqual(rc.unquote("plain"), "plain")

    def test_a_pipe_into_wc_or_a_header_only_diff_counts_nothing(self):
        run = Run().bash("git show origin/fix/x:a.py | wc -l", "812\n")
        run.bash("git diff origin/main...origin/fix/x | grep '^diff --git'", "diff --git a/b.py b/b.py\n")
        self.assertEqual(run.got(), set())

    def test_every_head_path_of_one_show_counts(self):
        self.assertEqual(Run().bash("git show origin/fix/x:a.py %s:b.py origin/main:c.py" % HEAD, "x\n").got(),
                         {"a.py", "b.py"})

    def test_a_path_is_printed_quoted_when_it_could_forge_a_line(self):
        self.assertEqual(rc.shown("x\n- tools/leak-check.sh: read"), '"x\\n- tools/leak-check.sh: read"')
        self.assertEqual(rc.shown("t\x1b[1A"), '"t\\033[1A"')
        self.assertEqual(rc.shown("docs/caf\u00e9 x.md"), "docs/caf\u00e9 x.md")

    def test_a_rev_that_reads_as_an_option_never_reaches_git(self):
        with mock.patch.object(rc, "_git") as run_git:
            self.assertIsNone(rc.resolver()("--output=/tmp/x"))
        run_git.assert_not_called()


class CliTests(GitCase):
    """The tool run in a real repository: base and head commits, the run file, the exit code."""

    def setUp(self):
        super().setUp()
        self.repo_dir = self.repo(commit=False)
        self.write(self.repo_dir, "keep.py", "a = 1\n")
        self.write(self.repo_dir, "gone.py", "g = 1\n")
        self.write(self.repo_dir, "old.py", "".join("line %d\n" % i for i in range(30)))
        self.commit("base")
        git(self.repo_dir, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo_dir, "switch", "-q", "-c", "feature")
        self.write(self.repo_dir, "keep.py", "a = 2\n")
        os.remove(os.path.join(self.repo_dir, "gone.py"))
        git(self.repo_dir, "mv", "old.py", "new.py")
        self.write(self.repo_dir, "caf\u00e9.md", "x\n")
        self.commit("head")
        self.head = git(self.repo_dir, "rev-parse", "HEAD").stdout.strip()
        git(self.repo_dir, "switch", "-q", "--detach", "origin/main")

    def commit(self, msg):
        git(self.repo_dir, "add", "-A")
        git(self.repo_dir, "commit", "-q", "-m", msg)

    def tool(self, run_rows, *args, raw=None):
        path = os.path.join(self.tmp, "run.jsonl")
        with open(path, "wb") as fh:
            fh.write(raw if raw is not None else "".join(json.dumps(r) + "\n" for r in run_rows).encode("utf-8"))
        return self.tool_on(path, *args)

    def tool_on(self, path, *args):
        return subprocess.run([sys.executable, TOOL, path] + list(args), cwd=self.repo_dir, capture_output=True,
                              text=True)

    def test_every_path_read_exits_0(self):
        run = Run().bash("git diff origin/main...feature", git(self.repo_dir, "diff", "origin/main...feature").stdout)
        run.rows.append({"type": "result", "result": "no findings"})
        p = self.tool(run.rows, "feature")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.splitlines(), ["- caf\u00e9.md: read", "- gone.py: read", "- keep.py: read",
                                                 "- new.py: read"])

    def test_a_path_not_read_exits_1_and_is_named(self):
        run = Run().bash("git show %s:keep.py" % self.head[:10], "a = 2\n")
        run.rows.append({"type": "result", "result": "no findings"})
        p = self.tool(run.rows, "feature")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("- keep.py: read", p.stdout)
        self.assertIn("- new.py: not read", p.stdout)

    def test_the_base_flag_sets_the_base(self):
        run = Run().bash("git show feature:keep.py", "a = 2\n")
        run.rows.append({"type": "result", "result": ""})
        p = self.tool(run.rows, "feature", "--base", "feature")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("names no path", p.stderr)

    def test_a_path_that_could_forge_a_line_is_printed_quoted(self):
        git(self.repo_dir, "switch", "-q", "-c", "odd", "feature")
        self.write(self.repo_dir, "x\n- keep.py: read", "x\n")
        self.commit("odd")
        git(self.repo_dir, "switch", "-q", "--detach", "origin/main")
        p = self.tool([{"type": "result", "result": ""}], "odd", "--base", "feature")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(p.stdout.splitlines(), ['- "x\\n- keep.py: read": not read'])

    def test_bad_input_is_one_line_and_exit_2(self):
        done = [{"type": "result", "result": ""}]
        cases = [
            ([], None, ["feature"], "no result row"),
            (done, None, ["no-such-ref"], "no-such-ref"),
            (done, None, ["origin/main"], "names no path"),
            (done, None, ["feature", "--bogus"], "unrecognized arguments"),
            (None, b"not json\n", ["feature"], "not JSON"),
            (None, b'{"type": "result", "result": "\xe2\x82', ["feature"], "not UTF-8"),
        ]
        for rows, raw, args, want in cases:
            p = self.tool(rows, *args, raw=raw)
            self.assertEqual(p.returncode, 2, (args, p.stdout, p.stderr))
            self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)
            self.assertIn(want, p.stderr)
        p = self.tool_on(os.path.join(self.tmp, "missing.jsonl"), "feature")
        self.assertEqual((p.returncode, len(p.stderr.strip().splitlines())), (2, 1), p.stderr)


if __name__ == "__main__":
    unittest.main()

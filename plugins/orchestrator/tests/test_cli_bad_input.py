"""Bad command-line input is one line on stderr and exit 2 in every bin (`CLAUDE.md` § Code standards, CLI errors).

Two checks, both over `git ls-files plugins/*/bin/`, so a new bin is covered without editing this file:

  runs    each bin is started with an unknown flag, with no arguments, and, for a bin with subcommands, with an error the
          subcommand's own parser raises (a missing required option or a bad `type=` value: a subparser that is not the
          plugin's `Parser` prints argparse's block for those, and the root reports an unknown flag itself, so only such
          an error can tell). The run is isolated (empty cwd, minimal PATH, no `gh`, `HOME` and the config dir in a
          temp dir), so no bin reaches a real CLI. The PATH holds the running python's directory, where `env python3`
          resolves on every platform.
  static  an AST walk over the python bins that fails on an `ArgumentParser(` call, a `parser_class=` keyword, a class
          that subclasses `ArgumentParser` or `Parser`, a `from argparse import`, and any `print_usage`, `print_help`,
          `format_usage` or `format_help` call: every path to argparse's own block, whichever input reaches it.

An exception is a bin named in a dict with its reason; a name that matches no bin fails.

Not caught: a bad value a handler rejects after parsing, and "every other failure is one line" (review).
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_stdlib_only as stdlib_only  # module import, so unittest does not collect its classes twice

REPO = stdlib_only.REPO

# A bin whose bad input is not one stderr line, each with the contract that says so.
EXCEPTIONS = {
    "orch-session-alive": "one usage line on stdout, exit 2: the liveness contract every backend's command keeps "
                          "(test_session_alive.test_usage_exits_2_with_one_line)",
}
# A bin whose run with no arguments is a normal run, not a usage error; the no-arguments row never starts it, because it
# does real work (the prerequisites checker runs `auth whoami` and `gh auth status`).
NO_ARGS_IS_A_RUN = {
    "orch-prereqs": "checks the prerequisites, always exit 0",
    "orch-profile-detect": "detects the profile of the repo in the cwd",
}
# An error a subcommand's own parser raises, one row per bin with subcommands.
SUBCOMMAND_ROWS = {
    "orch-cache-ttl": (["plan"], ["apply"], ["check"], ["forget"]),
    "orch-inbox": (["address", "set"], ["address", "wait-online", "--interval", "x"], ["address"],
                   ["waiting", "on"]),
    "orch-notify": (["send"],),
    "orch-questions": (["mode"],),
    "orch-resume-pointer": (["set"],),
    "orch-roster": (["me"], ["pr"]),
    "orch-seat-mcp": (["set"], ["on"], ["clear"], ["show"], ["question"]),
}
# The bins whose `--...` options take `paradev_cliargs.nonneg_float`, with those options.
SECONDS_FLAGS = {
    "orch-own-workspace": ("--wait", "--wait-interval", "--read-gap"),
    "orch-close": ("--read-gap",),
}
ARGPARSE_USAGE_CALLS = ("print_usage", "print_help", "format_usage", "format_help")


def bin_files(repo=REPO):
    # a tracked symlink (an `orc-*` alias) is the program it points to, covered once under its `orch-*` name
    out = subprocess.run(["git", "ls-files", "-s", "plugins/*/bin/*"], cwd=repo, stdout=subprocess.PIPE,
                         universal_newlines=True, check=True).stdout
    return sorted(line.split("\t", 1)[1] for line in out.splitlines() if line and not line.startswith("120000"))


def _shebang_has(rel, word):
    with open(os.path.join(REPO, rel), "rb") as fh:
        return word in fh.readline()


def names_without_a_bin(table, bins):
    """The keys of an exceptions table that name no bin: such an entry would silently excuse nothing."""
    return sorted(set(table) - set(os.path.basename(rel) for rel in bins))


def subcommand_bins_without_a_row(texts, rows):
    """The bins (name -> source bytes) that build subcommands and have no entry in `rows`."""
    return sorted(name for name, text in texts.items() if b"add_subparsers" in text and name not in rows)


def argparse_problems(source, name):
    """The reasons a python bin builds a parser or prints a usage block another way than the plugin's `Parser`."""
    tree = ast.parse(source)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                label = base.attr if isinstance(base, ast.Attribute) else base.id if isinstance(base, ast.Name) else ""
                if label in ("ArgumentParser", "Parser"):
                    found.append("%s:%d: class %s subclasses %s" % (name, node.lineno, node.name, label))
        elif isinstance(node, ast.ImportFrom) and node.module == "argparse":
            found.append("%s:%d: from argparse import" % (name, node.lineno))
        elif isinstance(node, ast.Call):
            fn = node.func
            label = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if label == "ArgumentParser":
                found.append("%s:%d: ArgumentParser(" % (name, node.lineno))
            if label in ARGPARSE_USAGE_CALLS:
                found.append("%s:%d: %s" % (name, node.lineno, label))
            if any(k.arg == "parser_class" for k in node.keywords):
                found.append("%s:%d: parser_class=" % (name, node.lineno))
    return found


def shell_usage_problems(source, name):
    """A shell bin's `usage` function that prints more than one line (a header block on bad input)."""
    found = []
    m = re.search(r"^usage\s*\(\)\s*\{\n(.*?)^\}", source, re.S | re.M)
    if m:
        printers = re.findall(r"^\s*(?:sed|cat|echo|printf|awk|head|tail)\b", m.group(1), re.M)
        if len(printers) > 1 or "sed -n" in m.group(1) or "<<" in m.group(1):
            found.append("%s: usage() prints more than one line" % name)
    return found


def run_bin(rel, args):
    """(exit status, stdout, stderr) of one isolated run of a bin."""
    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.path.join(tmp, "cwd")
        os.mkdir(cwd)
        env = {"PATH": os.path.dirname(sys.executable) + ":/usr/bin:/bin", "HOME": tmp, "CLAUDE_CONFIG_DIR": os.path.join(tmp, "claude"),
               "ORCH_PREREQ_TIMEOUT": "1"}
        proc = subprocess.run([os.path.join(REPO, rel)] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, env=env, cwd=cwd, timeout=10)
    return proc.returncode, proc.stdout, proc.stderr


def choices_problems(name, help_out, err):
    """A missing subcommand's line must name every choice `--help` lists (empty when it does)."""
    m = re.search(r"\{([\w,-]+)\}", help_out)
    if m is None:
        return ["%s: --help lists no subcommands" % name]
    if "{%s}" % m.group(1) not in err:
        return ["%s: the line does not name the choices {%s}: %r" % (name, m.group(1), err[:200])]
    return []


def line_problems(name, args, status, out, err):
    """What is wrong with one run's bad-input output, as strings; empty when it is one `<name>[ sub]: ...` line, exit 2."""
    label = "%s %s" % (name, " ".join(args))
    found = []
    if status != 2:
        found.append("%s: exit %s, wanted 2" % (label, status))
    if out:
        found.append("%s: wrote to stdout: %r" % (label, out[:80]))
    if "Traceback" in err:
        found.append("%s: traceback" % label)
    lines = err.splitlines()
    if len(lines) != 1:
        found.append("%s: %d stderr lines, wanted 1: %r" % (label, len(lines), err[:200]))
    elif not re.match(r"^%s( [\w-]+)*: " % re.escape(name), lines[0]):
        found.append("%s: the line does not start with `%s: `: %r" % (label, name, lines[0]))
    return found


class RealBinsTests(unittest.TestCase):
    def setUp(self):
        self.bins = bin_files()

    def named(self):
        return {os.path.basename(rel): rel for rel in self.bins}

    def test_the_bin_set_is_not_empty(self):
        self.assertGreaterEqual(len(self.bins), 20)

    def test_every_exception_names_a_bin(self):
        for table in (EXCEPTIONS, NO_ARGS_IS_A_RUN, SUBCOMMAND_ROWS):
            self.assertEqual(names_without_a_bin(table, self.bins), [])

    def test_an_unknown_flag_is_one_line_exit_2(self):
        bad = []
        for name, rel in self.named().items():
            if name in EXCEPTIONS:
                continue
            bad += line_problems(name, ["--no-such-flag-xyz"], *run_bin(rel, ["--no-such-flag-xyz"]))
        self.assertEqual(bad, [])

    def test_no_arguments_is_one_line_exit_2(self):
        bad = []
        for name, rel in self.named().items():
            if name in EXCEPTIONS or name in NO_ARGS_IS_A_RUN:
                continue
            status, out, err = run_bin(rel, [])
            bad += line_problems(name, [], status, out, err)
            # a missing subcommand names every choice --help lists, so no second call is needed
            if name in SUBCOMMAND_ROWS:
                bad += choices_problems(name, run_bin(rel, ["--help"])[1], err)
        self.assertEqual(bad, [])

    def test_a_subcommands_own_error_is_one_line_exit_2(self):
        bad = []
        for name, rows in SUBCOMMAND_ROWS.items():
            rel = self.named()[name]
            for args in rows:
                bad += line_problems(name, args, *run_bin(rel, args))
        self.assertEqual(bad, [])

    def test_a_non_finite_or_oversized_seconds_value_is_one_line_exit_2(self):
        # `--wait inf` once passed parsing and then made time.sleep raise: a traceback on bad input
        bad = []
        for name, flags in SECONDS_FLAGS.items():
            rel = self.named()[name]
            for flag in flags:
                for value in ("inf", "nan", "1e300"):
                    args = ["--dir", "x", "--archive", "w"] + [flag, value] if name == "orch-close" else ["--dir", "x", flag, value]
                    status, out, err = run_bin(rel, args)
                    bad += line_problems(name, args, status, out, err)
                    # a bin that parses the value fails later, possibly also in one line: the parser must be what refused it
                    if "argument %s: " % flag not in err:
                        bad.append("%s %s: not refused at parse time: %r" % (name, " ".join(args), err[:120]))
        self.assertEqual(bad, [])

    def test_every_bin_with_subcommands_has_a_row(self):
        texts = {}
        for name, rel in self.named().items():
            with open(os.path.join(REPO, rel), "rb") as fh:
                texts[name] = fh.read()
        self.assertEqual(subcommand_bins_without_a_row(texts, SUBCOMMAND_ROWS), [])

    def test_the_static_check_finds_nothing_outside_the_exceptions(self):
        bad = []
        for name, rel in self.named().items():
            with open(os.path.join(REPO, rel), "rb") as fh:
                source = fh.read().decode("utf-8")
            if name in EXCEPTIONS:
                continue
            if _shebang_has(rel, b"python"):
                bad += argparse_problems(source, rel)
            else:
                bad += shell_usage_problems(source, rel)
        self.assertEqual(bad, [])

    def test_the_static_check_reaches_the_real_bins(self):
        # positive control: with the exceptions off, the one excepted bin is reported (its own `Parser` subclass).
        rel = self.named()["orch-session-alive"]
        with open(os.path.join(REPO, rel), "rb") as fh:
            self.assertTrue(argparse_problems(fh.read().decode("utf-8"), rel))


class BinFileSetTests(unittest.TestCase):
    def test_a_tracked_symlink_is_not_a_bin_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "plugins", "p", "bin"))
            subprocess.run(["git", "init", "-q", tmp], check=True)
            with open(os.path.join(tmp, "plugins", "p", "bin", "orch-x"), "w") as fh:
                fh.write("#!/usr/bin/env python3\n")
            os.symlink("orch-x", os.path.join(tmp, "plugins", "p", "bin", "orc-x"))
            subprocess.run(["git", "-C", tmp, "add", "-A"], check=True)
            self.assertEqual(bin_files(tmp), ["plugins/p/bin/orch-x"])


class PlantedViolationTests(unittest.TestCase):
    """Each checker must report its violation: a guard that cannot fail proves nothing."""

    def test_a_plain_argument_parser_call(self):
        src = "import argparse\np = argparse.ArgumentParser(prog='x')\n"
        self.assertEqual(len(argparse_problems(src, "x")), 1)
        self.assertIn("ArgumentParser(", argparse_problems(src, "x")[0])

    def test_a_parser_class_keyword(self):
        src = "sub = top.add_subparsers(parser_class=Other)\n"
        self.assertEqual(len(argparse_problems(src, "x")), 1)
        self.assertIn("parser_class=", argparse_problems(src, "x")[0])

    def test_an_own_subclass(self):
        src = "import argparse\nclass P(argparse.ArgumentParser):\n    pass\n"
        self.assertIn("subclasses ArgumentParser", argparse_problems(src, "x")[0])

    def test_a_subclass_of_the_bare_name(self):
        src = "class P(ArgumentParser):\n    pass\n"
        self.assertIn("subclasses ArgumentParser", argparse_problems(src, "x")[0])

    def test_a_usage_call_whatever_its_target(self):
        for call in ("parser.print_usage()", "parser.print_usage(sys.stderr)", "p.print_help()", "p.format_usage()",
                     "p.format_help()"):
            self.assertEqual(len(argparse_problems(call + "\n", "x")), 1, call)

    def test_an_aliased_from_import(self):
        src = "from argparse import ArgumentParser as AP\np = AP(prog='x')\n"
        self.assertIn("from argparse import", argparse_problems(src, "x")[0])

    def test_the_plugin_parser_and_error_calls_are_clean(self):
        src = "from orchlib import cliargs\np = cliargs.Parser(prog='x')\np.error('no')\nargs = p.parse_args([])\n"
        self.assertEqual(argparse_problems(src, "x"), [])

    def test_a_shell_usage_that_prints_the_header_block(self):
        src = "usage() {\n    sed -n '2,/^set -u/p' \"$0\" >&2\n    exit 2\n}\n"
        self.assertEqual(len(shell_usage_problems(src, "x")), 1)
        src = "usage() {\n    echo a >&2\n    echo b >&2\n    exit 2\n}\n"
        self.assertEqual(len(shell_usage_problems(src, "x")), 1)

    def test_a_shell_usage_that_prints_a_heredoc_or_is_spaced_oddly(self):
        self.assertEqual(len(shell_usage_problems("usage() {\n    cat <<EOF >&2\na\nb\nEOF\n    exit 2\n}\n", "x")), 1)
        self.assertEqual(len(shell_usage_problems("usage () {\n    echo a >&2\n    echo b >&2\n}\n", "x")), 1)

    def test_a_subclass_of_the_plugin_parser(self):
        src = "class P(cliargs.Parser):\n    pass\n"
        self.assertEqual(len(argparse_problems(src, "x")), 1)
        src = "class P(Parser):\n    pass\n"
        self.assertEqual(len(argparse_problems(src, "x")), 1)

    def test_a_bin_with_subcommands_and_no_row_is_reported(self):
        self.assertEqual(subcommand_bins_without_a_row({"orch-new": b"top.add_subparsers(dest='c')", "orch-old": b"x"},
                                                       {"orch-old": ()}), ["orch-new"])

    def test_a_one_line_shell_usage_is_clean(self):
        src = "usage() {\n    echo \"x: $1\" >&2\n    exit 2\n}\n"
        self.assertEqual(shell_usage_problems(src, "x"), [])

    def test_an_exception_naming_no_bin_is_reported(self):
        self.assertEqual(names_without_a_bin({"orch-gone": "x", "orch-here": "y"}, ["plugins/p/bin/orch-here"]),
                         ["orch-gone"])

    def test_the_line_check_reports_each_failure(self):
        self.assertEqual(line_problems("t", ["--z"], 2, "", "t: bad\n"), [])
        self.assertEqual(line_problems("t", ["a"], 2, "", "t a: bad\n"), [])
        self.assertEqual(line_problems("t", ["a"], 2, "", "t a-b c: bad\n"), [])
        self.assertTrue(line_problems("t", [], 1, "", "t: bad\n"))                     # the exit status
        self.assertTrue(line_problems("t", [], 2, "usage\n", "t: bad\n"))              # stdout
        self.assertTrue(line_problems("t", [], 2, "", "usage: t\nt: bad\n"))           # two lines
        self.assertTrue(line_problems("t", [], 2, "", "bad\n"))                        # no prog prefix
        self.assertTrue(line_problems("t", [], 2, "", ""))                             # nothing on stderr
        self.assertTrue(line_problems("t", [], 2, "", "Traceback (most recent call last):\n"))

    def test_the_choices_check_reports_a_line_that_omits_them(self):
        self.assertEqual(choices_problems("t", "usage: t {a,b}\n", "t: the following arguments are required: {a,b}\n"), [])
        self.assertTrue(choices_problems("t", "usage: t {a,b}\n", "t: the following arguments are required: cmd\n"))
        self.assertTrue(choices_problems("t", "usage: t\n", "t: x\n"))

    def test_a_planted_bin_with_a_plain_subparser_is_reported_on_a_subcommands_own_error(self):
        # the runtime row for a subcommand's own error is what tells a plain subparser from the plugin's `Parser`: the
        # root reports an unknown flag itself, but the subparser prints its own two-line block for a missing option.
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "orch-planted")
            with open(script, "w") as fh:
                fh.write("#!/usr/bin/env python3\nimport argparse\n"
                         "top = argparse.ArgumentParser(prog='orch-planted')\n"
                         "sub = top.add_subparsers(dest='cmd', required=True)\n"
                         "sub.add_parser('go').add_argument('--need', required=True)\n"
                         "top.parse_args()\n")
            os.chmod(script, 0o755)
            rel = os.path.relpath(script, REPO)
            status, out, err = run_bin(rel, ["go"])
            self.assertEqual(status, 2)
            self.assertTrue(line_problems("orch-planted", ["go"], status, out, err))

    def test_a_planted_bin_is_run_and_reported(self):
        # the run harness against a bin that prints argparse's two-line block: it must be reported.
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "orch-planted")
            with open(script, "w") as fh:
                fh.write("#!/usr/bin/env python3\nimport argparse\nargparse.ArgumentParser(prog='orch-planted')"
                         ".parse_args()\n")
            os.chmod(script, 0o755)
            status, out, err = run_bin(os.path.relpath(script, REPO), ["--no-such-flag-xyz"])
        self.assertTrue(line_problems("orch-planted", ["--no-such-flag-xyz"], status, out, err))


if __name__ == "__main__":
    unittest.main()

"""No skill or reference under plugins/ teaches a shell form that makes Claude Code ask under the plugin's own allow
rules: a `$?` anywhere (`cmd; echo EXIT=$?`), or a `$(...)` or `${...}` in a call that runs a command the `plugin`
group allows. Claude Code asks for any call holding one of those, whatever its allow rules short of a blanket `Bash`
rule (docs/platform-notes.md § Shell forms that ask), so a seat that copies such a form waits on a prompt at every call.
A backtick substitution and a process substitution `<(...)` count with `$(...)`.

The scan reads what a reader would paste into a shell (`mdshell`): each code span of a line, and each command inside a
fence, its lines joined across a trailing `\\` or `&&`.
A command the plugin group does not allow is exempt: it asks anyway. The allow-list holds the lines where the form is
the point (the deriving command of a stated fact). A copy of a skill file with one such line planted must fail."""
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PLUGINS = os.path.dirname(PLUGIN)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.dont_write_bytecode = True
import mdshell
import test_close_guard_text as closeguard  # module import, so unittest does not collect its classes twice
from orchlib import allowrules

SPAN = mdshell.SPAN
EXPANSIONS = ("$(", "${", "$?", "`", "<(")
PLUGIN_RULES = allowrules.rules("plugin")
# A span that is only an expansion (`$?`, `${PIPESTATUS[0]}`, `$(...)`) names it, as a warning does; it is no command.
BARE = re.compile(r"\$(\?|\{[^}]*\}|\([^)]*\))")
SEGMENT = re.compile(r"&&|\|\||[;|]")
# (path under plugins/, text the line must hold to be allowed)
ALLOWED = (
    # the probe that derives "SIGTERM gives 143"; read, not run per call
    ("orchestrator/skills/orchestrated-seat/references/shell-status.md", "sh -c 'sleep 30 & kill $!; wait $!; echo $?'"),
)


def _allowed_command(segment):
    """Whether one segment of a call is a command the `plugin` group's allow rules match (`allowrules.matches`)."""
    words = segment.strip()
    return any(allowrules.matches(rule, words) for rule in PLUGIN_RULES)


def asks(candidate):
    """Why a span or fenced line would ask under the plugin's rules, or None."""
    if BARE.fullmatch(candidate.strip()):
        return None
    if "$?" in candidate:
        return "$?"
    if any(e in candidate for e in EXPANSIONS) and any(_allowed_command(s) for s in SEGMENT.split(candidate)):
        return "expansion in an allowed command"
    return None


def prompting_lines(root):
    """(relative path, line number, line) of every line under `root` whose code span or fenced command would ask,
    minus the allow-list. A continued fenced command is reported at its first line, its lines joined by a space."""
    found = []
    for path in closeguard.markdown_files(root):
        rel = os.path.relpath(path, root)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        for number, line, candidates in mdshell.shell_candidates(text):
            if any(asks(c) for c in candidates) and not any(rel == a and marker in line for a, marker in ALLOWED):
                found.append((rel, number, line))
    return found


class PromptingShellTextTests(unittest.TestCase):
    def test_no_skill_text_teaches_a_form_that_asks(self):
        self.assertEqual(prompting_lines(PLUGINS), [])

    def test_the_scan_sees_the_allow_listed_lines(self):
        """Without the allow-list the scan finds exactly the allowed lines: it is reading the right tree."""
        seen = set()
        for path in closeguard.markdown_files(PLUGINS):
            rel = os.path.relpath(path, PLUGINS)
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if any(asks(c) for c in SPAN.findall(line)):
                        seen.add((rel, line.strip()))
        self.assertEqual({rel for rel, _l in seen}, {a for a, _m in ALLOWED})
        self.assertTrue(all(any(m in l for _a, m in ALLOWED) for _r, l in seen))

    def test_the_matcher(self):
        self.assertEqual(asks("orch-mark --dir x --from s; echo EXIT=$?"), "$?")
        self.assertEqual(asks("orch-pr-watch 1 --head \"$(git rev-parse HEAD)\""), "expansion in an allowed command")
        self.assertEqual(asks("git status && orc-check-in --dir ${R}"), "expansion in an allowed command")
        # a risky command asks anyway, a plain command is not the plugin's, and a quoted "$VAR" does not ask
        self.assertIsNone(asks("orch-resume-pointer set --data-dir \"${CLAUDE_PLUGIN_DATA}\" x"))
        self.assertIsNone(asks("t=$(gh pr view 1 --json title)"))
        self.assertIsNone(asks("orch-mark --dir \"$R\" --from s"))
        # a span that only names an expansion is a warning, not a command
        for name in ("$?", "${PIPESTATUS[0]}", "$(...)"):
            self.assertIsNone(asks(name), name)
        self.assertEqual(asks("echo $?"), "$?")
        # the rule's word boundary: `orch-markx` is no allowed command, `orch-roster set` is a write
        self.assertIsNone(asks("orch-markx $(x)"))
        self.assertIsNone(asks("orch-roster set --dir $(x) s k=v"))
        self.assertEqual(asks("orch-roster show --dir $(x)"), "expansion in an allowed command")
        # a backtick substitution and a process substitution ask like `$(...)`
        self.assertEqual(asks("orch-pr-watch 1 --head `git rev-parse HEAD`"), "expansion in an allowed command")
        self.assertEqual(asks("orch-inbox write --dir r --from s --file <(cat x)"), "expansion in an allowed command")
        # the plugin group's own rules decide what is allowed: the bare command too
        self.assertEqual(asks("orch-prereqs && echo ${X}"), "expansion in an allowed command")

    def test_planted_line_fails_the_scan(self):
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        rel = "orchestrator/skills/carrying-a-pr/SKILL.md"
        target = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(target))
        shutil.copy(os.path.join(PLUGINS, rel), target)
        self.assertEqual(prompting_lines(tmp), [])
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("\nMark it: `orch-mark --dir <records> --from <seat>; echo EXIT=$?`\n"
                     "\n```\norch-pr-watch <N> --head \"$(git rev-parse HEAD)\" --repo <owner>/<repo>\n```\n"
                     "\n```\norch-pr-watch <N> \\\n  --head \"$(git rev-parse HEAD)\" --repo <owner>/<repo>\n```\n"
                     "\n```\nh=$(git rev-parse HEAD) &&\n  orch-pr-watch <N> --head \"$h\"\n```\n")
        self.assertEqual([l for _r, _n, l in prompting_lines(tmp)],
                         ["Mark it: `orch-mark --dir <records> --from <seat>; echo EXIT=$?`",
                          "orch-pr-watch <N> --head \"$(git rev-parse HEAD)\" --repo <owner>/<repo>",
                          "orch-pr-watch <N> --head \"$(git rev-parse HEAD)\" --repo <owner>/<repo>",
                          "h=$(git rev-parse HEAD) && orch-pr-watch <N> --head \"$h\""])
        # an allow-listed file is allowed only on its marked line
        status = "orchestrator/skills/orchestrated-seat/references/shell-status.md"
        os.makedirs(os.path.dirname(os.path.join(tmp, status)))
        shutil.copy(os.path.join(PLUGINS, status), os.path.join(tmp, status))
        with open(os.path.join(tmp, status), "a", encoding="utf-8") as fh:
            fh.write("\nThen `echo $?`.\n")
        self.assertEqual([l for r, _n, l in prompting_lines(tmp) if r == status], ["Then `echo $?`."])


if __name__ == "__main__":
    unittest.main()

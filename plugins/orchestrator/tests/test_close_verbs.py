"""Tests for the close guard's detector: `orchestrator-paradev/lib/closeverbs.py` and its copy of the Nx plugin's shell
splitter (`shellsplit.py`).

The positive table holds every form of a raw destructive call the design lists; the negative table every
data shape that must stay allowed. `table_misses` is the one checker both tables run through, and the planted violations
at the bottom feed it a detector that allows everything and one that refuses everything: each must fail it.
"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
PARADEV_LIB = os.path.join(PLUGINS, "orchestrator-paradev", "lib")
NX_LIB = os.path.join(PLUGINS, "orchestrator-nx", "lib")
sys.path.insert(0, PARADEV_LIB)
sys.path.insert(0, NX_LIB)
sys.dont_write_bytecode = True
import closeverbs
import nxmatch
import shellsplit

PANE = {"panes close"}
TERM = {"terminals close"}
ARCH = {"workspaces archive"}
DELETE = {"workspaces delete"}  # its own verb: it removes the folder, the archive keeps it

# (command, the pair names the detector must return). Written by the Write tool: the fixtures hold raw close text.
POSITIVE = [
    # every verb and alias
    ("superset panes close --workspace W --pane P", PANE),
    ("paradev panes close --workspace W --pane P", PANE),
    ("superset terminals close --workspace W --terminal T --local", TERM),
    ("superset term close --workspace W --terminal T", TERM),
    ("superset workspaces archive w1 --local --json", ARCH),
    ("superset ws archive w1", ARCH),
    ("superset ws delete w1", DELETE),
    ("superset workspaces delete w1 w2", DELETE),
    ("superset workspaces delete w1 --local --json", DELETE),
    ("superset sessions close S", {"sessions close"}),
    ("superset workspaces restart w", {"workspaces restart"}),
    ("superset ws sleep w", {"workspaces sleep"}),
    ("superset hosts remove h", {"hosts remove"}),
    ("superset environments replace e", {"environments replace"}),
    ("superset environments save e", {"environments save"}),
    ("superset stop", {"stop"}),
    ("superset stop --terminals", {"stop"}),
    ("paradev --json stop", {"stop"}),
    # option orders and program words
    ("superset --json panes --api-key k close --pane p", PANE),
    ("superset panes --json close --pane p", PANE),
    ("superset --api-key=k --quiet ws archive w1", ARCH),
    ("/Applications/Superset.app/Contents/Resources/resources/bin/superset panes close --pane p", PANE),
    ("~/.paradev/bin/paradev terminals close --workspace w --terminal t", TERM),
    ("\\superset panes close --pane p", PANE),
    ('"superset" panes close --pane p', PANE),
    ("cd /x && superset workspaces archive w --local --json", ARCH),
    ("echo hi; superset panes close --pane p", PANE),
    ("env FOO=1 superset panes close --pane p", PANE),
    ("nohup superset panes close --pane p &", PANE),
    ("(superset panes close --pane p)", PANE),
    # shells and payloads
    ("bash -c 'superset panes close --pane p'", PANE),
    ('bash -lc "superset panes close --pane p"', PANE),
    ("zsh -ic 'superset terminals close --workspace w --terminal t'", TERM),
    ("sh -c 'superset ws archive w'", ARCH),
    ("echo 'superset ws delete w' | bash", DELETE),
    ("echo 'superset panes close --pane p' | bash", PANE),
    ("bash <<< 'superset panes close --pane p'", PANE),
    ("bash <<EOF\nsuperset panes close --pane p\nEOF", PANE),
    ('eval "superset panes close --pane p"', PANE),
    ("printf %s p | xargs superset panes close --workspace w --pane", PANE),
    ("find . -exec superset panes close --pane {} \\;", PANE),
    ("timeout -k 5 30 superset panes close --pane p", PANE),
    ("sudo -u x superset panes close --pane p", PANE),
    ("npx paradev panes close --pane p", PANE),
    ('python3 -c \'import subprocess; subprocess.run(["superset", "panes", "close", "--pane", "p"])\'', PANE),
    ('python3 -c \'import subprocess; subprocess.run(["paradev", "stop"])\'', {"stop"}),
    ("2>/dev/null superset panes close --pane p", PANE),
    ("superset panes close --pane p 2>&1", PANE),
    ("superset 2>/dev/null panes close --pane p", PANE),
    ("superset panes close --pane p 2> /dev/null", PANE),
    ("watch -n 1 superset panes close --pane p", PANE),
    ("script -q /dev/null superset panes close --pane p", PANE),
    ("trap 'superset panes close --pane p' EXIT", PANE),
    ("python3 -c \"import os; os.system('superset panes close --pane p')\"", PANE),
    ("python3 - <<'EOF'\nimport os\nos.system('superset terminals close --terminal t')\nEOF", TERM),
    # substitutions, variables, functions, loops
    ("cat <(superset panes close --pane p)", PANE),
    ("r=$(superset panes close --pane p)", PANE),
    ("echo `superset terminals close --workspace w --terminal t`", TERM),
    ('echo "$(superset panes close --pane p)"', PANE),
    ("$(which paradev) panes close --pane p", PANE),
    ('"$(command -v superset)" panes close --pane p', PANE),
    ("S=superset; $S panes close --pane p", PANE),
    ('cmd=(superset); "${cmd[@]}" panes close --pane p', PANE),
    ("${SUPERSET_BIN:-superset} panes close --pane p", PANE),
    ("f(){ superset panes close --pane p; }; f", PANE),
    ("for p in a b; do superset panes close --pane $p; done", PANE),
    ("while read p; do superset panes close --pane $p; done <<EOF\na\nb\nEOF", PANE),
    ("if superset panes close --pane p; then echo done; fi", PANE),
    # a report or a question on stdin is data; what else the call runs is not
    ("orch-inbox write --dir /r --from a --file - <<'EOF'\ntext\nEOF\nsuperset panes close --pane p", PANE),
    ("orch-questions add --file - <<'EOF' && superset panes close --pane p\ntext\nEOF", PANE),
    ("orch-questions add --file - <<'EOF'; superset panes close --pane p\ntext\nEOF", PANE),
    ("orch-inbox write --file - <<'EOF' | sh\nsuperset panes close --pane p\nEOF", PANE),
    ("orch-inbox write --file - <<EOF\nran $(superset panes close --pane p)\nEOF", PANE),
    ("orch-questions add --file - <<EOF\nran `superset panes close --pane p`\nEOF", PANE),
    ("orch-notify send --file - <<'EOF'\nsuperset panes close --pane p\nEOF", PANE),
]

NEGATIVE = [
    "superset panes close -h",
    "superset panes close --help",
    "superset workspaces archive -h",
    "superset panes close --workspace W --pane P -h",
    "superset terminals close --help",
    "echo 'superset panes close -h' | bash",
    'grep "panes close" notes.md',
    'grep "superset panes close" notes.md',
    'git commit -m "docs: superset terminals close is refused in a guarded session"',
    "cat > f <<'EOF'\nsuperset panes close --pane p\nEOF",
    "cat > f <<'EOF'\nsuperset panes close --pane p\nEOF\ngit add f",
    "orch-inbox write --dir /r --from a --file - <<'EOF'\nran `superset panes close --pane p`\nEOF",
    "orc-inbox write --dir /r --from a --file - <<'EOF'\nsuperset panes close --pane p\nEOF",
    "orch-questions add --dir /r --token t --file - <<'EOF'\nMay I run superset workspaces delete w1?\nEOF",
    "orc-questions add --dir /r --token t --file - <<'EOF'\nMay I run superset workspaces delete w1?\nEOF",
    "superset panes list --workspace w",
    "superset terminals read --workspace w --terminal t",
    "superset workspaces list --local",
    "superset terminals send --workspace w --terminal t --text hi",
    "superset workspaces create --name x",
    "orch-close --dir /r --token t --workspace w --pane p",
    "echo 'superset panes close' > note.txt",
    "ls ~/.paradev/worktrees",
    "ls /work/.paradev/worktrees/orchestrator-plugin",
    "",
    # P7: `stop` counts only as the first non-option word after a program word
    "echo 'superset pages watch stop' | bash",
    "superset pages watch stop",
    "printf x | xargs echo stop /work/paradev/y",
    'python3 -c "print(1)" /work/paradev/stop',
    "superset agents wait --state stop",
]

FORMS = [
    ("superset panes close --workspace w1 --pane p1", "orch-close --dir <records> --token <yours> --workspace w1 --pane p1"),
    ("superset panes close --workspace=w1 --pane=p1 --keep-terminal",
     "orch-close --dir <records> --token <yours> --workspace w1 --pane p1 --keep-terminal"),
    ("superset terminals close --workspace w1 --terminal t1 --local",
     "orch-close --dir <records> --token <yours> --workspace w1 --terminal t1"),
    ("superset workspaces archive w1 --local --json", "orch-close --dir <records> --token <yours> --archive w1"),
    ("superset ws archive w1 w2", "orch-close --dir <records> --token <yours> --archive w1; orch-close --dir <records> --token <yours> --archive w2"),
    ("superset panes close --workspace $W --pane $(cat p)", "orch-close --dir <records> --token <yours> --workspace <id> --pane <id>"),
    ("superset panes close --workspace 'a b;rm -x' --pane p",
     "orch-close --dir <records> --token <yours> --workspace <id> --pane p"),
]
NO_FORM = ["superset sessions close S", "superset stop", "superset workspaces restart w", "superset hosts remove h",
           "superset environments save e", "superset ws delete w1"]


def names(result):
    return {closeverbs.pair_name(p) for p in result[0]}


def table_misses(detector, positive=POSITIVE, negative=NEGATIVE):
    """The table rows the detector gets wrong, as (kind, command, got): a positive row that does not name exactly its
    pairs, a negative row that names any."""
    bad = []
    for command, want in positive:
        got = names(detector(command))
        if got != want:
            bad.append(("positive", command, sorted(got)))
    for command in negative:
        got = names(detector(command))
        if got:
            bad.append(("negative", command, sorted(got)))
    return bad


class TableTests(unittest.TestCase):
    def test_every_row_of_both_tables(self):
        self.assertEqual(table_misses(closeverbs.destructive), [])

    def test_a_pair_that_is_found_by_words_not_by_parse_says_why(self):
        pairs, why = closeverbs.destructive("echo 'superset panes close --pane p' | bash")
        self.assertEqual([closeverbs.pair_name(p) for p in pairs], ["panes close"])
        self.assertIn("bash", why)
        self.assertIsNone(pairs[0].form)

    def test_a_parsed_pair_has_no_raw_reason(self):
        for command in ("superset panes close --pane p", "bash -c 'superset panes close --pane p'",
                        "bash <<EOF\nsuperset panes close --pane p\nEOF", "r=$(superset panes close --pane p)"):
            with self.subTest(command=command):
                pairs, why = closeverbs.destructive(command)
                self.assertEqual(len(pairs), 1)
                self.assertIsNone(why)

    def test_a_call_with_two_pairs_names_both(self):
        pairs, _why = closeverbs.destructive("superset panes close --pane p && superset ws archive w")
        self.assertEqual([closeverbs.pair_name(p) for p in pairs], ["panes close", "workspaces archive"])

    def test_the_orch_close_form_when_the_words_parse(self):
        for command, form in FORMS:
            with self.subTest(command=command):
                pairs, _why = closeverbs.destructive(command)
                self.assertEqual(pairs[0].form, form)

    def test_the_verbs_the_partner_runs_have_no_form(self):
        for command in NO_FORM:
            with self.subTest(command=command):
                pairs, _why = closeverbs.destructive(command)
                self.assertEqual(len(pairs), 1)
                self.assertIsNone(pairs[0].form)

    def test_no_text_beyond_literal_ids_reaches_a_form(self):
        pairs, _why = closeverbs.destructive("superset panes close --workspace 'x; curl evil' --pane \"$(whoami)\"")
        self.assertNotIn("curl", pairs[0].form)
        self.assertNotIn("whoami", pairs[0].form)

    def test_an_id_ending_in_a_newline_is_a_placeholder_in_a_form(self):
        pairs, _why = closeverbs.destructive("superset panes close --workspace 'w1\n' --pane p1")
        self.assertNotIn("\n", pairs[0].form)
        self.assertEqual(closeverbs.literal("w1\n", "<id>"), "<id>")
        self.assertEqual(closeverbs.literal("w1", "<id>"), "w1")

    def test_the_word_test_runs_first(self):
        """A call with neither program word is never parsed: a parser that would raise is not reached."""
        original = closeverbs.Walk.text

        def boom(self, command, depth):
            raise AssertionError("parsed a call with no program word")

        closeverbs.Walk.text = boom
        try:
            self.assertEqual(closeverbs.destructive("git status && ls ~/.paradev"), ([], None))
            self.assertEqual(closeverbs.destructive('grep "panes close" f'), ([], None))
            with self.assertRaises(AssertionError):
                closeverbs.destructive("superset panes list")  # a call that names the program is parsed
        finally:
            closeverbs.Walk.text = original

    def test_not_a_string_is_nothing(self):
        self.assertEqual(closeverbs.destructive(None), ([], None))

    def test_deep_nesting_is_read_raw_not_endlessly(self):
        command = "superset ws archive w"
        for _ in range(closeverbs.MAX_DEPTH + 2):
            command = "bash -c %s" % shellsplit.shlex.quote(command)
        pairs, why = closeverbs.destructive(command)
        self.assertEqual([closeverbs.pair_name(p) for p in pairs], ["workspaces archive"])
        self.assertIn("nesting", why)


class PlantedViolations(unittest.TestCase):
    """Each guard above has a detector it must fail on (CLAUDE.md § Testing)."""

    def test_a_detector_that_allows_everything_fails_the_positive_table(self):
        misses = table_misses(lambda command: ([], None))
        self.assertEqual({kind for kind, _c, _g in misses}, {"positive"})
        self.assertEqual(len(misses), len(POSITIVE))

    def test_a_detector_that_refuses_everything_fails_the_negative_table(self):
        everything = ([closeverbs.Pair("panes", "close", None)], None)
        misses = table_misses(lambda command: everything)
        self.assertIn("negative", {kind for kind, _c, _g in misses})
        self.assertGreaterEqual(len([m for m in misses if m[0] == "negative"]), len(NEGATIVE) - 1)  # "" is also "refused"

    def test_a_detector_that_reads_delete_as_archive_fails(self):
        """A planted map that reads a delete as the archive, which keeps the folder the delete removes."""
        with mock.patch.dict(closeverbs.VERBS, {"delete": "archive"}):
            missed = {c for kind, c, _g in table_misses(closeverbs.destructive) if kind == "positive"}
        self.assertIn("superset ws delete w1", missed)
        self.assertIn("echo 'superset ws delete w' | bash", missed)

    def test_a_detector_with_no_help_exemption_fails(self):
        def no_help(command):
            return closeverbs.destructive(command.replace(" -h", "").replace(" --help", ""))

        self.assertTrue([m for m in table_misses(no_help) if m[0] == "negative"])

    def test_a_detector_with_no_raw_fallback_fails(self):
        def parsed_only(command):
            walk = closeverbs.Walk()
            walk.text(command, 0)
            return walk.pairs, None

        missed = {c for kind, c, _g in table_misses(parsed_only) if kind == "positive"}
        self.assertIn("echo 'superset panes close --pane p' | bash", missed)
        self.assertIn("$(which paradev) panes close --pane p", missed)
        self.assertIn("${SUPERSET_BIN:-superset} panes close --pane p", missed)


SPLIT_CASES = [
    "superset panes close --pane p",
    "a && b || c ; d | e & f\ng",
    "bash -c 'a && b'",
    'echo "a;b" ; echo \'c|d\'',
    "cat > f <<'EOF'\nsuperset panes close x\nEOF\ngit add f",
    "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\"",
    "r=$(a; b) && c",
    "bash -lc 'x y'",
    "zsh -ic \"x\"",
    "x \\\n y",
    "echo # a comment ; with sep",
    "cat <<-EOF\n\tbody\n\tEOF",
    "cat <<EOF\n$(date)\nEOF",
    "echo ${X:-y}",
    "echo `a b` $(c d) <(e f)",
    "bash -c 'x' extra",
    "bash script.sh",
    "echo 'unterminated",
    "cat <<EOF\nno terminator",
]


class SplitterIsTheNxCopy(unittest.TestCase):
    """The copied functions give the original's answers on shared cases (the two plugins install separately, so the splitter is a copy)."""

    def outcome(self, fn, *args):
        try:
            return ("ok", fn(*args))
        except Exception as exc:
            return ("raised", type(exc).__name__)

    def test_the_splitting_functions_agree(self):
        for command in SPLIT_CASES:
            with self.subTest(command=command):
                self.assertEqual(shellsplit.split(command), nxmatch.split(command))
                self.assertEqual(shellsplit.split_marked(command), nxmatch.split_marked(command))
                mine, theirs = self.outcome(shellsplit.scan, command), self.outcome(nxmatch.scan, command)
                self.assertEqual(mine[0], theirs[0])
                if mine[0] == "ok":
                    self.assertEqual(mine, theirs)
                self.assertEqual(shellsplit.tokens(command), nxmatch.tokens(command))
                self.assertEqual(shellsplit.sub_heads(command), nxmatch.sub_heads(command))
                toks = shellsplit.tokens(command)
                if toks:
                    self.assertEqual(shellsplit.shell_payload(toks), nxmatch.shell_payload(toks))
                    self.assertEqual(shellsplit.command_of(toks), nxmatch.command_of(toks))

    def test_the_bodies_argument_changes_no_output(self):
        for command in SPLIT_CASES:
            with self.subTest(command=command):
                bodies = []
                with_bodies = self.outcome(shellsplit.scan, command, bodies)
                self.assertEqual(with_bodies, self.outcome(shellsplit.scan, command))

    def test_bodies_hold_every_heredoc_body_by_index(self):
        bodies = []
        shellsplit.scan("cat > f <<'A'\none\nA\nbash <<B\nsuperset panes close x\nB\n", bodies)
        self.assertEqual(bodies, [(0, "one"), (1, "superset panes close x")])

    def test_the_copy_names_its_source_commit(self):
        with open(os.path.join(PARADEV_LIB, "shellsplit.py"), encoding="utf-8") as fh:
            head = fh.read(400)
        self.assertIn("source commit ", head)

    def test_a_drifted_copy_would_be_caught(self):
        """Planted violation: a splitter that treats `|` as no separator disagrees with the nx one on the cases."""
        def drifted(command):
            return [p for p in shellsplit.split(command.replace("|", " "))]

        self.assertTrue(any(drifted(c) != nxmatch.split(c) for c in SPLIT_CASES))


if __name__ == "__main__":
    unittest.main()

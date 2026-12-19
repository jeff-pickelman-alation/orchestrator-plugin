"""Skill text for launching a seat: the effort chosen at launch and the `worktree=` a created seat's row carries. Each
rule is a phrase a skill or reference must hold, matched with its whitespace collapsed; a copy with the phrase removed
must be reported, so each rule is checked against a planted violation too."""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))

import launcher

ORCH = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrator", "SKILL.md")
ADAPTER = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter", "references")
CREATE = os.path.join(ADAPTER, "create.md")
RESEAT = os.path.join(ADAPTER, "reseat.md")
SEAT_RESEAT = os.path.join(ADAPTER, "seat-reseat.md")
SELF_RESEAT = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "orchestrator-reseat", "SKILL.md")
SETUP = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrator-setup", "SKILL.md")
REFERENCE = os.path.join(os.path.dirname(PLUGINS), "docs", "reference.md")
BIN = os.path.join(PLUGINS, "orchestrator-paradev", "bin")

# Every text that lists the levels --effort takes with the `claude` agent, and how it writes them. The list is
# launcher.EFFORT_LEVELS; a copy that no longer matches it tells a reader to pick a level the code refuses, or not to
# pick one it takes. The facts note in docs/platform-notes.md quotes Claude Code's own list and is not a copy.
LEVEL_LISTS = (
    (SETUP, "md"), (CREATE, "md"), (REFERENCE, "md"),
    (os.path.join(BIN, "orch-reseat"), "plain"), (os.path.join(BIN, "orch-seat-reseat"), "plain"),
)

# (file, why, the phrase, whitespace collapsed). The `worktree=` rule is what lets `orch-cache-ttl --dir --seat` find a
# created seat's folder: without it on the row, the command exits 2 unless given --path.
RULES = (
    (CREATE, "the terminal write also records the worktree",
     "orch-roster set <name> terminal=<id> workspace=<id> worktree=<new worktree>"),
    (CREATE, "the worktree path comes from workspaces get",
     "`worktreePath` in `superset workspaces get <workspace.id> --local --json`"),
    (CREATE, "worktree= goes in the same write as terminal=", "It goes in the same write as `terminal=`, never before"),
    (CREATE, "the create passes the chosen effort", "--model <a model name the launcher accepts> [--effort <level>]"),
    (RESEAT, "the by-hand re-seat passes the effort", "[--effort <level>] --prompt"),
    (RESEAT, "no in-session effort switch", "Never send `/model` or `/effort` into a session:"),
    (SEAT_RESEAT, "orch-seat-reseat takes --effort", "[--effort <level>]"),
    (SEAT_RESEAT, "the effort read-back line is named", "`effort read-back:`"),
    (SELF_RESEAT, "orch-reseat takes --effort", "[--effort <level>] --prompt-file"),
    (ORCH, "the seat table has an Effort column", "| The next stretch | Tier | Effort |"),
    (ORCH, "the waiting row", "| Only waiting and relaying:"),
    (ORCH, "the seat's effort is chosen at launch", "A seat's effort is chosen at its launch, like its model."),
    (ORCH, "an effort change is a re-seat", "A change of effort is a re-seat,"),
    (ORCH, "never /effort into a seat", "Never send `/effort` to a seat:"),
    (ORCH, "the dispatch names the effort", "its effort when the policy has an `effort-tiers` line"),
)


def collapse(text):
    return re.sub(r"\s+", " ", text)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def missing(texts):
    """The `why` of every rule whose phrase is not in its file's text (`texts`: path -> text)."""
    return [why for path, why, phrase in RULES if collapse(phrase) not in collapse(texts[path])]


LIST = {"md": re.compile(r"`low`(?:, `[a-z]+`)*"), "plain": re.compile(r"one of (low(?:, [a-z]+)*)")}


def listed(text, form):
    """The levels the text's first list names, in order, or None when it has no list."""
    found = LIST[form].search(collapse(text))
    if not found:
        return None
    return tuple(part.strip("`") for part in found.group(found.lastindex or 0).split(", "))


def stale_level_lists(texts, levels):
    """Every file in LEVEL_LISTS whose list (`texts`: path -> text) is not exactly `levels`."""
    return [path for path, form in LEVEL_LISTS if listed(texts[path], form) != tuple(levels)]


class LevelListTests(unittest.TestCase):
    def setUp(self):
        self.texts = {path: read(path) for path, _ in LEVEL_LISTS}

    def test_every_copy_matches_the_code(self):
        self.assertEqual(stale_level_lists(self.texts, launcher.EFFORT_LEVELS), [])

    def test_a_level_added_or_dropped_in_the_code_is_reported_in_every_copy(self):
        every = [path for path, _ in LEVEL_LISTS]
        self.assertEqual(stale_level_lists(self.texts, launcher.EFFORT_LEVELS + ("ultra",)), every)
        self.assertEqual(stale_level_lists(self.texts, launcher.EFFORT_LEVELS[:-1]), every)

    def test_a_copy_that_drops_a_level_is_reported(self):
        for path, form in LEVEL_LISTS:
            with self.subTest(os.path.basename(path)):
                planted = dict(self.texts)
                last = launcher.EFFORT_LEVELS[-1]
                cut = (", `%s`" if form == "md" else ", %s") % last
                planted[path] = collapse(planted[path]).replace(cut, "", 1)
                self.assertEqual(stale_level_lists(planted, launcher.EFFORT_LEVELS), [path])


class SeatLaunchTextTests(unittest.TestCase):
    def setUp(self):
        self.texts = {path: read(path) for path in {rule[0] for rule in RULES}}

    def test_every_rule_is_in_its_file(self):
        self.assertEqual(missing(self.texts), [])

    def test_each_rule_removed_is_reported(self):
        for path, why, phrase in RULES:
            with self.subTest(why):
                planted = dict(self.texts)
                planted[path] = collapse(planted[path]).replace(collapse(phrase), "")
                self.assertIn(why, missing(planted))


if __name__ == "__main__":
    unittest.main()

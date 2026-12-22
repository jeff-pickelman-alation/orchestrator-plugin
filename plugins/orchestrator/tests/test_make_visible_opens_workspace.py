"""The adapter's § Make a session visible runs `workspaces open` only after `panes new-tab`, as the step for the
error a never-opened workspace gives, and never before the normal path: opening is a deep link that brings the app to
the front. The quick-reference row says the same. A section with an open step before `new-tab` must fail."""
import os
import sys
import unittest
import unittest.mock

import mdtext

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
import paradevws
ADAPTER = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter")
CREATE = os.path.join(ADAPTER, "references", "create.md")
SKILL = os.path.join(ADAPTER, "SKILL.md")
USAGE = os.path.join(PLUGINS, "orchestrator-paradev", "bin", "orch-seat-reseat")


def retry_phrase():
    """How the docs say the retry, from the constants now in force."""
    return "up to %d times, %d s apart" % (paradevws.OPEN_TRIES, paradevws.OPEN_WAIT)


ERROR = "no pane layout in the desktop app yet"
OPEN_FIRST = "0. `superset workspaces open <id> --local --json` first. "


def section(text):
    return mdtext.section(text, "Make a session visible")


def opens_only_on_error(body):
    """True when `workspaces open` first appears after the `superset panes new-tab` step, the error is named between
    the two, and the text after the open says it brings the app to the front."""
    new_tab = body.find("superset panes new-tab")
    opened = body.find("workspaces open")
    if new_tab == -1 or opened == -1 or opened < new_tab:
        return False
    return ERROR in body[new_tab:opened] and "front" in body[opened:]


def table_row_opens_last(text):
    """True when the quick-reference row `Show a terminal` names `panes new-tab` before `workspaces open`."""
    row = next((line for line in text.splitlines() if line.startswith("| Show a terminal")), "")
    return 0 <= row.find("panes new-tab") < row.find("workspaces open")


class MakeVisibleOpensOnlyOnError(unittest.TestCase):
    def setUp(self):
        self.body = section(mdtext.read(CREATE))

    def test_shipped_text_opens_only_on_error(self):
        self.assertTrue(opens_only_on_error(self.body))

    def test_planted_open_first_step_fails(self):
        self.assertFalse(opens_only_on_error(OPEN_FIRST + self.body))

    def test_planted_missing_error_fails(self):
        self.assertFalse(opens_only_on_error(self.body.replace(ERROR, "an error")))

    def test_table_row_opens_last(self):
        text = mdtext.read(SKILL)
        self.assertTrue(table_row_opens_last(text))
        row_first = text.replace("| Show a terminal | `superset panes new-tab",
                                 "| Show a terminal | `superset workspaces open <id> --local --json`, then `superset panes new-tab")
        self.assertFalse(table_row_opens_last(row_first))


class RetryRuleMatchesTheCode(unittest.TestCase):
    """The retry after the open is written in prose in the skill, the quick-reference row and the usage text; each
    says the numbers the code uses (`paradevws.OPEN_TRIES`, `OPEN_WAIT`), so a changed constant fails here until the
    prose follows."""

    def collapsed(self, path):
        return " ".join(mdtext.read(path).split())

    def says_retry(self, path):
        """The one check the guard and its plant share: the text says the retry as the constants now in force do."""
        return retry_phrase() in self.collapsed(path)

    def test_each_place_says_the_numbers_the_code_uses(self):
        for path in (CREATE, SKILL, USAGE):
            self.assertTrue(self.says_retry(path), path)

    def test_the_usage_text_states_the_budget_allowance(self):
        # the number after `landed +`, not the words around it, so rewording the usage text does not break this
        self.assertRegex(self.collapsed(USAGE), r"landed \+ %d\b" % paradevws.OPEN_ALLOWANCE)

    def test_a_changed_constant_fails_it(self):
        # the planted violation: with a constant changed, the phrase the check looks for is not in the text
        for path in (CREATE, SKILL, USAGE):
            self.assertTrue(self.says_retry(path), path)  # passes on the real constants
            with unittest.mock.patch.object(paradevws, "OPEN_TRIES", paradevws.OPEN_TRIES + 1):
                self.assertFalse(self.says_retry(path), path)  # the same check fails on the planted one


if __name__ == "__main__":
    unittest.main()

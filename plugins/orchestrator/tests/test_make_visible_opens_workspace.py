"""The adapter's § Make a session visible runs `workspaces open` only after `panes new-tab`, as the step for the
error a never-opened workspace gives, and never before the normal path: opening is a deep link that brings the app to
the front. The quick-reference row says the same. The unconditional open-first step this replaced must fail."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
ADAPTER = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter")
CREATE = os.path.join(ADAPTER, "references", "create.md")
SKILL = os.path.join(ADAPTER, "SKILL.md")
ERROR = "no pane layout in the desktop app yet"
OPEN_FIRST = ("0. `superset workspaces open <id> --local --json` first. A workspace created from the CLI that the "
              "desktop app has never opened has no pane layout.\n")


def section(text):
    match = re.search(r"^## Make a session visible\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return match.group(1) if match else ""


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
        with open(CREATE, encoding="utf-8") as handle:
            self.body = section(handle.read())

    def test_shipped_text_opens_only_on_error(self):
        self.assertTrue(opens_only_on_error(self.body))

    def test_planted_open_first_step_fails(self):
        self.assertFalse(opens_only_on_error(OPEN_FIRST + self.body))

    def test_planted_missing_error_fails(self):
        self.assertFalse(opens_only_on_error(self.body.replace(ERROR, "an error")))

    def test_table_row_opens_last(self):
        with open(SKILL, encoding="utf-8") as handle:
            text = handle.read()
        self.assertTrue(table_row_opens_last(text))
        row_first = text.replace("| Show a terminal | `superset panes new-tab",
                                 "| Show a terminal | `superset workspaces open <id> --local --json`, then `superset panes new-tab")
        self.assertFalse(table_row_opens_last(row_first))


if __name__ == "__main__":
    unittest.main()

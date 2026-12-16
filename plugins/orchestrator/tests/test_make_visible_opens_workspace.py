"""The adapter's § Make a session visible runs `workspaces open` before `panes list`, and names the error a
never-opened workspace gives, so a reader who hits it finds the fix. A copy with the open step removed must fail."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
CREATE = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter", "references", "create.md")
ERROR = "no pane layout in the desktop app yet"


def section(text):
    match = re.search(r"^## Make a session visible\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return match.group(1) if match else ""


def opens_first(body):
    """True when `workspaces open` and the error text come before the `superset panes list` step of the section."""
    first_list = body.find("superset panes list")
    opened = body.find("workspaces open")
    return opened != -1 and first_list != -1 and opened < first_list and ERROR in body[:first_list]


class MakeVisibleOpensWorkspace(unittest.TestCase):
    def test_shipped_text_opens_first(self):
        with open(CREATE, encoding="utf-8") as handle:
            self.assertTrue(opens_first(section(handle.read())))

    def test_planted_violation_fails(self):
        with open(CREATE, encoding="utf-8") as handle:
            body = section(handle.read())
        planted = body.replace("workspaces open", "workspaces list")
        self.assertFalse(opens_first(planted))


if __name__ == "__main__":
    unittest.main()

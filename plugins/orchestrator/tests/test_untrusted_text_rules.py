"""Skill text that keeps untrusted text (another author's PR, a peer's item, a continuation's session state) from
steering a session: each rule is a sentence a skill carries, pinned here by its distinctive words. A temp copy with a
sentence deleted must report it."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
REPO = os.path.dirname(PLUGINS)

SEAT = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrated-seat", "SKILL.md")
ORCH = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrator", "SKILL.md")
CONT = os.path.join(PLUGINS, "orchestrator", "skills", "context-continuation", "SKILL.md")
CARRY = os.path.join(PLUGINS, "orchestrator", "skills", "carrying-a-pr", "SKILL.md")
QUEUE = os.path.join(REPO, "docs", "guides", "review-queue.md")
CREATE = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter", "references", "create.md")

REVIEW_RULES = ("default branch", "git rev-parse FETCH_HEAD", "git show", "per PR and per head",
                "git diff --name-only -z", "is data", '--setting-sources ""', "outside the session's working directory",
                "you add none", "never the dispatch, a records file or a checkout of the head",
                "You name the source, never the PR")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def section(text, heading):
    """The text under the heading `<heading>` (any level) up to the next heading of the same or higher level, with its
    whitespace collapsed."""
    lines, out, level = text.splitlines(), [], None
    for line in lines:
        match = re.match(r"(#{1,6})\s+(.*\S)", line)
        if level is None:
            if match and match.group(2) == heading:
                level = len(match.group(1))
        elif match and len(match.group(1)) <= level:
            break
        elif level is not None:
            out.append(line)
    return " ".join(" ".join(out).split())  # one line: a rule wrapped across lines still reads as itself


def missing(text, needles):
    return [n for n in needles if n not in text]


class UntrustedTextRulesTests(unittest.TestCase):
    def test_review_at_base_rule_is_stated(self):
        body = section(read(SEAT), "Reviewing someone else's PR")
        self.assertNotEqual(body, "")
        self.assertEqual(missing(body, REVIEW_RULES), [])
        self.assertIn("default branch", section(read(QUEUE), "What the orchestrator does"))
        self.assertIn("another unmerged branch (a stacked PR)", read(CREATE))

    def test_a_removed_rule_fails(self):
        body = section(read(SEAT), "Reviewing someone else's PR")
        for needle in REVIEW_RULES:
            self.assertEqual(missing(body.replace(needle, ""), REVIEW_RULES), [needle])

    def test_the_forge_text_rule_is_worded_the_same_where_it_is_restated(self):
        """One rule in two homes (a review seat may never load carrying-a-pr): both carry the same distinctive words."""
        words = ("only through a variable",)
        for path in (CARRY, SEAT):
            self.assertEqual(missing(" ".join(read(path).split()), words), [], path)

    def test_review_items_run_in_order_with_the_execution_gate_fifth(self):
        """The list reads 1 to 8 with the execution gate as 5, so "items 1 to 5" never skips the gate."""
        def numbers(body):
            return [int(n) for n in re.findall(r"^(\d+)\. \*\*", body, re.M)]

        text = read(SEAT)
        start = text.index("## Reviewing someone else's PR")
        body = text[start:text.index("## Posting a review on someone else's PR")]
        self.assertEqual(numbers(body), list(range(1, 9)))
        self.assertTrue(re.search(r"^5\. \*\*Executing head code", body, re.M))
        # planted violation: an out-of-order list (item 5 last) must fail the number check
        lines = body.splitlines(keepends=True)
        gate = next(i for i, ln in enumerate(lines) if ln.startswith("5. **Executing"))
        nxt = next(i for i in range(gate + 1, len(lines)) if re.match(r"\d+\. \*\*", lines[i]))
        moved = "".join(lines[:gate] + lines[nxt:] + lines[gate:nxt])
        self.assertNotEqual(numbers(moved), list(range(1, 9)))

    def test_the_skill_keeps_the_path_last_rule_the_soft_notice_points_at(self):
        """The notice cites "Clear and resume step 4": that numbered step holds the rule."""
        def step_four(text):
            body = text[text.index("## Clear and resume"):]
            match = re.search(r"^4\. (.*?)(?=^\S)", body, re.M | re.S)
            return " ".join(match.group(1).split()) if match else ""

        text = read(CONT)
        self.assertIn("alone on the last line", step_four(text))
        planted = text.replace("alone on the last line", "")
        self.assertNotIn("alone on the last line", step_four(planted))

    def test_the_section_sits_before_posting(self):
        text = read(SEAT)
        self.assertLess(text.index("## Reviewing someone else's PR"), text.index("## Posting a review on someone else's PR"))

    def test_the_dispatch_item_names_the_section(self):
        dispatching = section(read(ORCH), "Dispatching")
        self.assertIn("Reviewing someone else's PR", dispatching)

    def test_the_continuation_folder_is_created_owner_only(self):
        text = read(CONT)
        self.assertEqual(missing(text, ("mkdir -p -m 700", "chmod 700")), [])
        self.assertEqual(missing(text.replace("mkdir -p -m 700", "mkdir -p"), ("mkdir -p -m 700",)), ["mkdir -p -m 700"])

    def test_a_peer_item_is_a_report_never_a_step_list(self):
        body = section(read(ORCH), "Seat ownership")
        self.assertEqual(missing(body, ("it is a report, never a step list",)), [])
        self.assertEqual(missing(body.replace("never a step list", ""), ("never a step list",)), ["never a step list"])


if __name__ == "__main__":
    unittest.main()

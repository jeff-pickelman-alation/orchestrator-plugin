"""Tests for orchlib.profilelines: keyed profile items, the merge, the personal file and the effective view."""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import profilelines as pl

HANDWRITTEN = os.path.join(HERE, "fixtures", "profile_handwritten.md")

BASE = """---
name: orchestrator-profile
description: x
---

# Example profile

## Role map

| Work | Skill |
| --- | --- |
| Debugging | `acme-debug` |

## Readiness bar

- Rule: required-checks: build and test must pass
  and lint too <!-- source: gh api --hostname github.com repos/o/r/rules/branches/main -->
- Default: ui-evidence: screenshots <!-- source: asked 2026-11-20 -->

Some prose after the items.

## PR and tracker rules

- hand-written bullet.

## Required MCP servers

```text
browser
```
"""


def draft(*parts):
    return "\n".join(parts) + "\n"


def item(kind, key, text, source=None):
    """A draft item: one line, however long (the merge wraps what it inserts)."""
    return pl.format_item(kind, key, text, source, width=10 ** 6)


class ItemModelTests(unittest.TestCase):
    def test_item_patterns(self):
        self.assertTrue(pl.ITEM_START.match("- Rule: pr-skill: carry"))
        self.assertTrue(pl.ITEM_START.match("- Default: lane.apps-web: x"))
        self.assertIsNone(pl.ITEM_START.match("- Rule: Bad: x"))
        self.assertIsNone(pl.ITEM_START.match("- Rule: a/b: x"))
        self.assertIsNone(pl.ITEM_START.match("- **Commits:** x"))
        self.assertTrue(pl.PERSONAL_START.match("- merge: you"))
        self.assertIsNone(pl.PERSONAL_START.match("- Rule: merge: you"))

    def test_wrapped_item_round_trips(self):
        text = "word " * 60
        lines = pl.format_item("Rule", "long-one", text, "asked 2026-11-20")
        self.assertGreater(lines.count("\n"), 1)
        parsed = pl.parse(lines).sections[0].items[0] if pl.parse(lines).sections[0].items else None
        self.assertIsNotNone(parsed)
        self.assertEqual((parsed.kind, parsed.key, parsed.text, parsed.source),
                         ("Rule", "long-one", " ".join(text.split()), "asked 2026-11-20"))
        for line in lines.splitlines()[1:]:
            self.assertTrue(line.startswith("  "))
        self.assertTrue(lines.rstrip().endswith("-->"))

    def test_format_keeps_bullet_looking_words_off_continuation_starts(self):
        text = ("aaaa " * 22) + "- still the same item " + ("bbbb " * 20) + "1. and " + "```x"
        parsed = pl.parse(pl.format_item("Default", "k", text, None)).sections[0].items
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].text, " ".join(text.split()))

    def test_format_refuses_comment_markers_and_bad_keys(self):
        for args in (("Rule", "k", "a --> b", None), ("Rule", "k", "a <!-- b", None), ("Rule", "Bad", "x", None),
                     ("Rule", "k", "x", "a --> b"), ("Other", "k", "x", None)):
            with self.subTest(args=args):
                with self.assertRaises(pl.ProfileError):
                    pl.format_item(*args)

    def test_personal_item_has_no_marker(self):
        self.assertTrue(pl.format_item(None, "ui-evidence", "nothing", None).startswith("- ui-evidence: nothing"))

    def test_keyed_lines_in_fence_ignored(self):
        text = "## Role map\n\n```text\n- Rule: x: y\n## Readiness bar\n```\n\n## Readiness bar\n\n"
        profile = pl.parse(text)
        self.assertEqual([s.name for s in profile.sections if s.name], ["Role map", "Readiness bar"])
        self.assertEqual([i for s in profile.sections for i in s.items], [])
        merged = pl.merge_profile(text, draft("## Role map", item("Rule", "x", "new", None)), "r")
        self.assertIn("```text\n- Rule: x: y\n## Readiness bar\n```\n", merged)
        self.assertEqual(merged.count("- Rule: x: new"), 1)


class MergeTests(unittest.TestCase):
    def merge(self, existing, *draft_parts):
        return pl.merge_profile(existing, draft(*draft_parts), "example-repo")

    def test_replace_same_key(self):
        out = self.merge(BASE, "## Readiness bar", item("Default", "ui-evidence", "running dev servers", "asked 2026-12-01"))
        self.assertIn("- Default: ui-evidence: running dev servers <!-- source: asked 2026-12-01 -->\n", out)
        self.assertNotIn("screenshots", out)
        self.assertEqual(out.count("ui-evidence:"), 1)

    def test_append_new_key_in_section(self):
        out = self.merge(BASE, "## Readiness bar", item("Rule", "required-approvals", "1", "x.md"))
        lines = out.splitlines()
        i = lines.index("- Default: ui-evidence: screenshots <!-- source: asked 2026-11-20 -->")
        self.assertTrue(lines[i + 1].startswith("- Rule: required-approvals: 1"))
        self.assertEqual(lines[i + 2], "")
        self.assertEqual(lines[i + 3], "Some prose after the items.")

    def test_append_in_section_without_items_goes_after_last_nonblank(self):
        out = self.merge(BASE, "## PR and tracker rules", item("Rule", "merge-methods", "squash", None))
        self.assertIn("- hand-written bullet.\n- Rule: merge-methods: squash\n\n## Required MCP servers", out)

    def test_wrapped_item_replaced_whole(self):
        out = self.merge(BASE, "## Readiness bar", item("Rule", "required-checks", "only build now", "asked 2026-12-01"))
        self.assertNotIn("and lint too", out)
        self.assertEqual(out.count("required-checks"), 1)
        self.assertEqual(out.count("<!-- source: asked 2026-12-01 -->"), 1)
        self.assertEqual(out.count("gh api --hostname"), 0)

    def test_idempotent_over_wrapped_file(self):
        d = draft("## Readiness bar", item("Rule", "required-checks", "x " * 80, "asked 2026-11-20"),
                  item("Rule", "new-one", "y", None), "## Role map", item("Default", "pr-skill", "carry", "asked 2026-11-20"))
        once = pl.merge_profile(BASE, d, "r")
        self.assertEqual(pl.merge_profile(once, d, "r"), once)
        self.assertNotEqual(once, BASE)

    def test_unkeyed_prose_and_tables_untouched(self):
        with open(HANDWRITTEN, encoding="utf-8", newline="") as fh:
            original = fh.read()
        new = item("Rule", "merge-handover", "a pasted command", "asked 2026-11-20")
        out = pl.merge_profile(original, draft("## PR and tracker rules", new), "r")
        i = original.index("\n\n## Required MCP servers") + 1
        self.assertEqual(out, original[:i] + new + original[i:])

    def test_rewrapped_item_same_text_is_unchanged(self):
        wide = pl.format_item("Rule", "k", "alpha beta gamma delta " * 8, "asked 2026-11-20", width=200)
        narrow = pl.format_item("Rule", "k", "alpha beta gamma delta " * 8, "asked 2026-11-20", width=40)
        self.assertNotEqual(wide, narrow)
        existing = "## Role map\n\n" + narrow + "\n## Readiness bar\n"
        out = pl.merge_profile(existing, "## Role map\n" + wide.replace("\n  ", " ") , "r")
        self.assertEqual(out, existing)

    def test_missing_heading_appended_in_order(self):
        existing = "# T\n\n## Role map\n\ntext\n"
        out = self.merge(existing, "## Required MCP servers", item("Rule", "a", "1", None),
                         "## Review channel", item("Rule", "b", "2", None))
        self.assertTrue(out.startswith(existing))
        tail = out[len(existing):]
        self.assertLess(tail.index("## Review channel"), tail.index("## Required MCP servers"))
        self.assertIn("\n## Review channel\n- Rule: b: 2\n", out)

    def test_headings_in_other_order_kept(self):
        existing = "## Readiness bar\n\n## Role map\n\n"
        out = self.merge(existing, "## Role map", item("Rule", "a", "1", None))
        self.assertEqual(out, "## Readiness bar\n\n## Role map\n- Rule: a: 1\n\n")

    def test_duplicate_heading_refused(self):
        with self.assertRaises(pl.ProfileError):
            self.merge("## Role map\n\n## Role map\n", "## Role map", item("Rule", "a", "1", None))

    def test_duplicate_key_in_existing_refused(self):
        existing = "## Role map\n\n- Rule: a: 1\n- Default: a: 2\n"
        with self.assertRaises(pl.ProfileError):
            self.merge(existing, "## Role map", item("Rule", "b", "1", None))

    def test_duplicate_key_in_draft_refused(self):
        with self.assertRaises(pl.ProfileError):
            self.merge(BASE, "## Role map", item("Rule", "a", "1", None), item("Rule", "a", "2", None))
        with self.assertRaises(pl.ProfileError):
            self.merge(BASE, "## Role map", item("Rule", "a", "1", None), "## Role map", item("Rule", "b", "1", None))

    def test_unknown_heading_kept_as_content(self):
        existing = "## Role map\n\n## My notes\n\n- Rule: n: keep me\n\n## Readiness bar\n"
        out = self.merge(existing, "## Readiness bar", item("Rule", "a", "1", None))
        self.assertIn("## My notes\n\n- Rule: n: keep me\n\n## Readiness bar\n- Rule: a: 1\n", out)
        with self.assertRaises(pl.ProfileError):  # the unknown heading's item is content, not an item to replace
            self.merge(existing, "## My notes", item("Rule", "n", "x", None))

    def test_draft_heading_outside_seven_refused(self):
        with self.assertRaises(pl.ProfileError):
            self.merge(BASE, "## Something else", item("Rule", "a", "1", None))

    def test_draft_unkeyed_content_refused(self):
        for bad in ("prose line", "| a | b |", "- plain bullet", "```text", "# title"):
            with self.subTest(bad=bad):
                with self.assertRaises(pl.ProfileError):
                    self.merge(BASE, "## Role map", bad)
        with self.assertRaises(pl.ProfileError):  # an item before any heading
            self.merge(BASE, item("Rule", "a", "1", None))
        with self.assertRaises(pl.ProfileError):  # a wrapped item: a draft item is one line
            self.merge(BASE, "## Role map", "- Rule: a: first", "  second line")

    def test_no_trailing_newline(self):
        existing = "## Role map\n\n- hand-written"
        new = item("Rule", "a", "1", None)
        out = self.merge(existing, "## Role map", new.rstrip("\n"))
        self.assertTrue(out.startswith(existing + "\n"))
        self.assertEqual(out, existing + "\n" + new)

    def test_crlf_preserved(self):
        existing = BASE.replace("\n", "\r\n")
        out = self.merge(existing, "## Readiness bar", item("Rule", "required-approvals", "1 " * 80, "asked 2026-11-20"),
                         item("Rule", "required-checks", "changed", None))
        self.assertNotIn("\n", out.replace("\r\n", ""))
        self.assertEqual(pl.merge_profile(out, draft("## Readiness bar", item("Rule", "required-approvals", "1 " * 80,
                                                                              "asked 2026-11-20")), "r"), out)

    def test_same_text_new_date_keeps_note(self):
        existing = "## Readiness bar\n\n" + item("Rule", "k", "same text", "asked 2026-11-20")
        out = self.merge(existing, "## Readiness bar", item("Rule", "k", "same text", "asked 2026-12-01"))
        self.assertEqual(out, existing)

    def test_text_change_replaces_note(self):
        existing = "## Readiness bar\n\n" + item("Rule", "k", "same text", "asked 2026-11-20")
        out = self.merge(existing, "## Readiness bar", item("Rule", "k", "other text", "asked 2026-12-01"))
        self.assertIn("other text <!-- source: asked 2026-12-01 -->", out)
        self.assertNotIn("2026-11-20", out)

    def test_kind_change_is_a_change(self):
        existing = "## Readiness bar\n\n" + item("Rule", "k", "same", None)
        out = self.merge(existing, "## Readiness bar", item("Default", "k", "same", None))
        self.assertIn("- Default: k: same", out)

    def test_new_file_is_a_skill(self):
        out = pl.merge_profile(None, draft("## Role map", item("Default", "pr-skill", "carry", "asked 2026-11-20")), "example-repo")
        self.assertTrue(out.startswith("---\nname: orchestrator-profile\n"))
        self.assertIn("example-repo", out.split("---")[1])
        for heading in pl.HEADINGS:
            self.assertEqual(out.count("\n## %s\n" % heading), 1, heading)
        self.assertIn("## Required MCP servers\n\n```text\n```\n", out)
        self.assertIn("- Default: pr-skill: carry <!-- source: asked 2026-11-20 -->", out)
        self.assertEqual(pl.merge_profile(out, draft("## Role map", item("Default", "pr-skill", "carry", "asked 2026-11-20")), "r"), out)

    def test_skeleton_name_is_made_safe(self):
        out = pl.skeleton("we: ird\nname")
        self.assertEqual(out.split("---")[1].count("\n"), 3)
        self.assertNotIn(": ird", out)

    def test_items_after_the_mcp_fence_land_after_it(self):
        out = self.merge(BASE, "## Required MCP servers", item("Rule", "x", "1", None))
        self.assertTrue(out.endswith("browser\n```\n- Rule: x: 1\n"))


class PersonalTests(unittest.TestCase):
    def test_personal_key_lines_before_first_heading(self):
        d = "- records-root: /somewhere/else\n- merge: me, every time\n\n## Readiness bar\n- ui-evidence: nothing until asked\n"
        out = pl.merge_personal(None, d)
        self.assertTrue(out.startswith("- records-root: /somewhere/else\n- merge: me, every time\n\n## Readiness bar\n"))
        again = pl.merge_personal(out, "- merge: me, with a head-pinned command\n")
        self.assertIn("- merge: me, with a head-pinned command\n", again)
        self.assertNotIn("me, every time", again)
        self.assertEqual(pl.merge_personal(again, "- merge: me, with a head-pinned command\n"), again)
        added = pl.merge_personal(again, "- billing: subscription\n")
        self.assertTrue(added.index("- billing:") < added.index("## Readiness bar"))

    def test_a_personal_h1_does_not_hide_the_key_lines_above_it(self):
        out = pl.merge_personal("- merge: a\n\n# My notes\nfree text\n\n# More\nmore\n", "- merge: b\n")
        self.assertEqual(out.count("- merge:"), 1)
        self.assertIn("- merge: b\n", out)

    def test_personal_merge_same_rules_as_shared(self):
        d = "## Readiness bar\n- ui-evidence: nothing\n"
        out = pl.merge_personal("## Readiness bar\n\n- ui-evidence: screenshots\n- behind-bar: 0\n", d)
        self.assertEqual(out, "## Readiness bar\n\n- ui-evidence: nothing\n- behind-bar: 0\n")
        with self.assertRaises(pl.ProfileError):
            pl.merge_personal(None, "## Role map\n- Rule: a: b\n")

    def test_personal_refuses_unkeyed_draft_content(self):
        with self.assertRaises(pl.ProfileError):
            pl.merge_personal(None, "free text\n")

    def test_personal_preamble_into_file_starting_with_heading(self):
        out = pl.merge_personal("## Role map\n\n", "- merge: x\n")
        self.assertEqual(out, "- merge: x\n\n## Role map\n\n")


class PolicyTests(unittest.TestCase):
    def test_policy_keys_match_setup_table(self):
        skill = os.path.join(PLUGIN, "skills", "orchestrator-setup", "SKILL.md")
        with open(skill, encoding="utf-8") as fh:
            text = fh.read()
        section = text.split("### 4. The policy questions", 1)[1].split("\n### ", 1)[0]
        keys = set(re.findall(r"^\| `([a-z-]+)` \|", section, re.M))
        self.assertEqual(keys, set(pl.POLICY_KEYS))
        self.assertEqual(len(keys), 12)
        self.assertEqual(pl.PERSONAL_ONLY_KEYS, pl.POLICY_KEYS - {"attribution"})

    def test_effort_tiers_is_a_personal_only_policy_key_after_model_tiers(self):
        self.assertIn("effort-tiers", pl.PERSONAL_ONLY_KEYS)
        self.assertEqual(pl.POLICY_KEY_ORDER.index("effort-tiers"), pl.POLICY_KEY_ORDER.index("model-tiers") + 1)

    def test_cache_ttl_is_a_personal_only_policy_key_after_billing(self):
        self.assertIn("cache-ttl", pl.PERSONAL_ONLY_KEYS)
        self.assertEqual(pl.POLICY_KEY_ORDER.index("cache-ttl"), pl.POLICY_KEY_ORDER.index("billing") + 1)

    def test_seat_mcp_off_is_a_personal_only_policy_key_right_after_cache_ttl(self):
        self.assertIn("seat-mcp-off", pl.PERSONAL_ONLY_KEYS)
        self.assertEqual(pl.POLICY_KEY_ORDER.index("seat-mcp-off"), pl.POLICY_KEY_ORDER.index("cache-ttl") + 1)

    def test_policy_choice_is_the_one_home_of_which_line_wins(self):
        policy, personal = "- seat-mcp-off: a, b\n- ask-mode: auto\n", "- seat-mcp-off: c\n- ask-mode: form\n- billing: x\n"
        got = pl.policy_choice(policy, personal)
        self.assertEqual(got["seat-mcp-off"], ("policy, personal override", "c"))
        self.assertEqual(got["ask-mode"], ("policy", "auto"))  # the footer reads the policy alone
        self.assertEqual(got["billing"], ("personal", "x"))
        self.assertEqual(pl.policy_choice(policy, None)["seat-mcp-off"], ("policy", "a, b"))
        self.assertEqual(pl.policy_choice(None, None), {})
        view, _ = pl.effective(None, policy, personal)
        self.assertIn("policy seat-mcp-off (policy, personal override): c", view)

    def test_ask_mode_is_a_personal_only_policy_key(self):
        self.assertIn("ask-mode", pl.POLICY_KEYS)
        self.assertIn("ask-mode", pl.PERSONAL_ONLY_KEYS)
        self.assertLess(pl.POLICY_KEY_ORDER.index("records-root"), pl.POLICY_KEY_ORDER.index("ask-mode"))

    def test_shared_ask_mode_is_ignored_with_the_existing_warning(self):
        shared = "## PR and tracker rules\n\n- Rule: ask-mode: form\n"
        view, warnings = pl.effective(shared, None, None)
        self.assertEqual(warnings, ["warning: reported shared PR and tracker rules / ask-mode: a personal-only key; "
                                    "the policy decides"])
        self.assertEqual(view, [])

    def test_personal_ask_mode_is_warned_as_ignored(self):
        view, warnings = pl.effective(None, "- ask-mode: auto\n", "- ask-mode: form\n")
        self.assertEqual(warnings, ["warning: ignored personal ask-mode: the footer and orch-questions read the "
                                    "global policy only; switch per effort with /orch-ask-mode"])

    def test_personal_ask_mode_view_shows_the_policy_value(self):
        view, warnings = pl.effective(None, "- ask-mode: auto\n", "- ask-mode: form\n")
        self.assertIn("policy ask-mode (policy): auto", view)
        self.assertEqual([v for v in view if "ask-mode" in v], ["policy ask-mode (policy): auto"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("ignored personal ask-mode", warnings[0])

    def test_personal_ask_mode_without_a_policy_value_shows_no_view_line(self):
        view, warnings = pl.effective(None, None, "- ask-mode: form\n")
        self.assertEqual([v for v in view if "ask-mode" in v], [])
        self.assertEqual(len(warnings), 1)

    def test_personal_records_root_view_shows_the_policy_value(self):
        view, _ = pl.effective(None, "- records-root: /a\n", "- records-root: /b\n")
        self.assertEqual([v for v in view if "records-root" in v], ["policy records-root (policy): /a"])

    def test_personal_merge_still_overrides_in_the_view(self):
        view, _ = pl.effective(None, "- merge: (a)\n", "- merge: (b)\n")
        self.assertIn("policy merge (policy, personal override): (b)", view)

    def test_personal_records_root_is_warned_as_ignored(self):
        view, warnings = pl.effective(None, "- records-root: /a\n", "- records-root: /b\n")
        self.assertEqual(warnings, ["warning: ignored personal records-root: the footer and orch-questions read the "
                                    "global policy only; set it in the policy"])

    def test_classify_policy_by_key_set(self):
        text = ("# Orchestrator policy\n\n- merge: (a)\n* Merge: (a)\n  - attribution: (c) mine\n"
                "- in repo x: never skip hooks\nfree prose line\n\n## Notes\n")
        owned, unowned = pl.classify_policy(text)
        self.assertEqual(owned, ["- merge: (a)", "* Merge: (a)", "  - attribution: (c) mine"])
        self.assertEqual(unowned, ["- in repo x: never skip hooks", "free prose line"])
        self.assertEqual(pl.classify_policy("# Orchestrator policy\n\n"), ([], []))
        self.assertEqual(pl.classify_policy("- merge: a\r\n- other: b\r\n"), (["- merge: a"], ["- other: b"]))


    def test_classify_policy_continuation_lines_follow_their_bullet(self):
        text = ("- standing-authorisations: push to feature branches,\n  open PRs and request reviews\n"
                "- in repo x: never skip hooks\n  second line of that rule\nfree prose\n  indented prose\n")
        owned, unowned = pl.classify_policy(text)
        self.assertEqual(owned, ["- standing-authorisations: push to feature branches,", "  open PRs and request reviews"])
        self.assertEqual(unowned, ["- in repo x: never skip hooks", "  second line of that rule", "free prose", "  indented prose"])

    def test_policy_value_joins_continuation_lines(self):
        view, _warnings = pl.effective(SHARED, "- merge: (a) you,\n  every time\n", None)
        self.assertIn("policy merge (policy): (a) you, every time", view)

SHARED = """## Role map

- Default: pr-skill: carry it with the core skill
- Rule: review: code-review at high

## Readiness bar

- Default: ui-evidence: screenshots
- Rule: required-checks: build

## PR and tracker rules

- Rule: attribution: none, per CLAUDE.md
"""


class EffectiveTests(unittest.TestCase):
    def view(self, shared=SHARED, policy=None, personal=None):
        return pl.effective(shared, policy, personal)

    def test_personal_overrides_default(self):
        view, warnings = self.view(personal="## Readiness bar\n- ui-evidence: nothing until asked\n")
        self.assertEqual(warnings, [])
        self.assertIn("Readiness bar / ui-evidence (default, personal override): nothing until asked", view)
        self.assertNotIn("Readiness bar / ui-evidence (default): screenshots", view)
        self.assertIn("Readiness bar / required-checks (rule): build", view)

    def test_personal_over_rule_ignored_with_warning(self):
        view, warnings = self.view(personal="## Readiness bar\n- required-checks: nothing\n")
        self.assertEqual(warnings, ["warning: ignored personal Readiness bar / required-checks: the shared profile marks it a rule"])
        self.assertIn("Readiness bar / required-checks (rule): build", view)

    def test_personal_without_match_ignored_with_warning(self):
        _view, warnings = self.view(personal="## Readiness bar\n- brand-new: x\n")
        self.assertEqual(len(warnings), 1)
        self.assertIn("ignored personal Readiness bar / brand-new", warnings[0])

    def test_personal_under_other_heading_ignored(self):
        _view, warnings = self.view(personal="## Role map\n- ui-evidence: nothing\n")
        self.assertEqual(len(warnings), 1)
        self.assertIn("ignored personal Role map / ui-evidence", warnings[0])
        _view, warnings = self.view(personal="## My notes\n- ui-evidence: nothing\n")
        self.assertIn("ignored personal My notes / ui-evidence", warnings[0])

    def test_personal_key_line_over_policy_key_last_wins(self):
        view, warnings = self.view(policy="# Orchestrator policy\n\n- merge: (a) you, every time\n",
                                   personal="- merge: (b) head-pinned on request\n")
        self.assertEqual(warnings, [])
        self.assertIn("policy merge (policy, personal override): (b) head-pinned on request", view)
        self.assertFalse([v for v in view if "(a) you" in v])

    def test_policy_key_is_read_case_insensitively(self):
        view, _warnings = self.view(policy="- Merge: (a) you, every time\n")
        self.assertIn("policy merge (policy): (a) you, every time", view)

    def test_shared_default_attribution_reported_not_applied(self):
        shared = "## PR and tracker rules\n\n- Default: attribution: none anywhere\n"
        view, warnings = self.view(shared=shared, policy="- attribution: (b) harness defaults\n")
        self.assertEqual(len(warnings), 1)
        self.assertIn("reported shared PR and tracker rules / attribution", warnings[0])
        self.assertIn("policy attribution (policy): (b) harness defaults", view)
        self.assertFalse([v for v in view if "none anywhere" in v])
        view, warnings = self.view(policy="- attribution: (b) harness defaults\n")
        self.assertEqual(warnings, [])
        self.assertIn("PR and tracker rules / attribution (rule): none, per CLAUDE.md", view)
        self.assertFalse([v for v in view if v.startswith("policy attribution")])

    def test_shared_personal_only_key_reported(self):
        shared = "## PR and tracker rules\n\n- Rule: merge: the partner merges\n"
        view, warnings = self.view(shared=shared, policy="- merge: (a) you, every time\n")
        self.assertEqual(warnings, ["warning: reported shared PR and tracker rules / merge: a personal-only key; the policy decides"])
        self.assertIn("policy merge (policy): (a) you, every time", view)
        self.assertFalse([v for v in view if "partner merges" in v])

    def test_attribution_rule_in_shared_wins(self):
        view, warnings = self.view(policy="- attribution: (c) my lines\n", personal="- attribution: (b)\n")
        self.assertEqual(warnings, ["warning: ignored personal attribution: the shared profile has a rule for it"])
        self.assertIn("PR and tracker rules / attribution (rule): none, per CLAUDE.md", view)

    def test_no_shared_reads_key_lines_only(self):
        view, warnings = self.view(shared=None, policy="- merge: (a)\n",
                                   personal="- merge: (b)\n- local-skills: some/path\n\n## Readiness bar\n- ui-evidence: x\n")
        self.assertEqual(warnings, [])
        self.assertIn("policy merge (policy, personal override): (b)", view)
        self.assertIn("personal local-skills (personal): some/path", view)
        self.assertFalse([v for v in view if "ui-evidence" in v])

    def test_nothing_given_gives_an_empty_view(self):
        self.assertEqual(pl.effective(None, None, None), ([], []))

    def test_duplicate_keys_do_not_crash_the_view(self):
        view, warnings = self.view(shared="## Role map\n\n- Rule: a: 1\n- Rule: a: 2\n")
        self.assertTrue([w for w in warnings if "duplicate" in w])



POLICY_SPELLINGS = [  # the 12 spellings of a `records-root` bullet: (label, text, the value both readers must give)
    ("plain", "- records-root: /r/x\n", "/r/x"),
    ("star bullet", "* records-root: /r/x\n", "/r/x"),
    ("two spaces", "-  records-root: /r/x\n", "/r/x"),
    ("indented", "  - records-root: /r/x\n", "/r/x"),
    ("trailing space", "- records-root: /r/x  \n", "/r/x"),
    ("CRLF", "- records-root: /r/x\r\n", "/r/x"),
    ("upper key", "- Records-Root: /r/x\n", "/r/x"),
    ("space before colon", "- records-root : /r/x\n", "/r/x"),
    ("wrapped", "- records-root:\n  /r/x\n", "/r/x"),
    ("twice, the last wins", "- records-root: /r/a\n- records-root: /r/b\n", "/r/b"),
    ("in a fence", "```\n- records-root: /r/fenced\n```\n", "/r/fenced"),
    ("backticked", "- records-root: `/r/x`\n", "`/r/x`"),
]


class PolicyRuleShared(unittest.TestCase):
    """`config.policy_values` is the one policy-bullet rule: the footer count, the policy writer and the profile
    view all read a spelling the same way."""

    def test_twelve_spellings_agree_with_profilelines(self):
        from orchlib import config
        for label, text, expected in POLICY_SPELLINGS:
            with self.subTest(label):
                self.assertEqual(config.policy_values(text).get("records-root"), expected)
                self.assertEqual(pl._policy_values(text).get("records-root"), expected)

    def test_rule_found_nothing_in_unrelated_text(self):
        from orchlib import config
        self.assertEqual(config.policy_values("# Policy\n\nsome prose: here\n"), {})
        self.assertEqual(config.policy_values(None), {})


if __name__ == "__main__":
    unittest.main()

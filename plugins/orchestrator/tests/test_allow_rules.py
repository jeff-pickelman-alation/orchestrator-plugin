"""The allow-rule lists `orc-settings` offers, their merge into a settings allow list, and the guard that classifies
every plugin command as safe or risky."""
import glob
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PLUGINS = os.path.dirname(PLUGIN)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import allowrules as ar

HISTORY = {"plugin": [(1, ["Bash(orch-a *)", "Bash(orc-a *)", "Bash(orch-old *)"]),
                      (2, ["Bash(orch-a *)", "Bash(orc-a *)", "Bash(orch-b *)"])],
           "general": [(1, ["Bash(gh pr view *)"])]}


def shipped_bins():
    """Every `orch-<x>` command any plugin in this repo ships, as `<x>`."""
    return sorted({os.path.basename(p)[len("orch-"):] for p in glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-*"))})


class RuleListTests(unittest.TestCase):
    def test_every_safe_entry_gives_one_rule_per_name(self):
        rules = ar.rules("plugin")
        self.assertEqual(len(rules), 2 * len(ar.PLUGIN_SAFE))
        for entry in ar.PLUGIN_SAFE:
            self.assertIn("Bash(orch-%s *)" % entry, rules)
            self.assertIn("Bash(orc-%s *)" % entry, rules)

    def test_resume_pointer_asks(self):
        # `set` points the next session of a project at a file and tells it to continue from it
        self.assertIn("resume-pointer", ar.PLUGIN_RISKY)
        self.assertFalse([r for r in ar.rules("plugin") + ar.rules("general") if "resume-pointer" in r])

    def test_boot_and_both_hook_syncs_ask(self):
        # boot mints a token and takes the address from any holder; each hook-sync files, answers or moves a waiting
        # entry on a payload's session id, which any session can read and forge
        for entry in ("boot", "questions hook-sync", "inbox waiting hook-sync"):
            self.assertIn(entry, ar.PLUGIN_RISKY)
        rules = ar.rules("plugin")
        for command in ("orch-boot --dir r --name x --live-seats 0", "orc-boot --dir r --reopen",
                        "orch-questions hook-sync", "orch-inbox waiting hook-sync", "orc-inbox waiting hook-sync"):
            self.assertEqual([r for r in rules if matches(r, command)], [], command)
        # control: a seat's own waiting verbs stay allowed
        for verb in ("on", "off", "list"):
            self.assertTrue([r for r in rules if matches(r, "orch-inbox waiting %s --dir r --from s" % verb)], verb)

    def test_no_risky_entry_and_no_wildcard_name_is_ever_a_rule(self):
        rules = ar.rules("plugin") + ar.rules("general")
        for entry in ar.PLUGIN_RISKY:
            for name in ("orch-", "orc-"):
                self.assertFalse([r for r in rules if r.startswith("Bash(%s%s" % (name, entry))
                                  and (r[len("Bash(%s%s" % (name, entry))] in " )")], entry)
        for rule in rules:
            self.assertTrue(rule.startswith("Bash(") and rule.endswith(" *)"), rule)
            self.assertNotIn("*", rule[:-3], rule)  # in an allow rule the trailing ` *` is the only wildcard; the
            # ask rules (AskRuleTests) carry wildcards inside the pattern by design

    def test_the_general_list_holds_no_git_rule(self):
        # a git prefix rule allows `--output=<any path>`, which the built-in read-only check refuses
        self.assertFalse([r for r in ar.rules("general") if r.startswith("Bash(git")])
        self.assertTrue(ar.rules("general"))

    def test_the_groups_share_no_rule(self):
        self.assertFalse(set(ar.rules("plugin")) & set(ar.rules("general")))

    def test_an_unknown_group_is_refused(self):
        with self.assertRaises(ValueError):
            ar.rules("other")


class MergeTests(unittest.TestCase):
    def test_missing_rules_are_appended_in_list_order_and_others_stay_in_place(self):
        allow, added, removed = ar.merge(["Bash(ls)", "Bash(orc-a *)", 7], "plugin", HISTORY)
        self.assertEqual(allow, ["Bash(ls)", "Bash(orc-a *)", 7, "Bash(orch-a *)", "Bash(orch-b *)"])
        self.assertEqual(added, ["Bash(orch-a *)", "Bash(orch-b *)"])
        self.assertEqual(removed, [])

    def test_a_second_merge_changes_nothing(self):
        once = ar.merge(["Bash(orch-old *)"], "plugin", HISTORY)[0]
        self.assertEqual(ar.merge(once, "plugin", HISTORY), (once, [], []))

    def test_the_colon_form_counts_as_present(self):
        allow, added, _ = ar.merge(["Bash(orch-a:*)", "Bash(orc-a *)", "Bash(orch-b:*)"], "plugin", HISTORY)
        self.assertEqual(added, [])
        self.assertEqual(allow, ["Bash(orch-a:*)", "Bash(orc-a *)", "Bash(orch-b:*)"])

    def test_a_stale_rule_of_this_group_is_removed(self):
        allow, _, removed = ar.merge(["Bash(orch-old:*)", "Bash(x)", "Bash(orch-old *)"], "plugin", HISTORY)
        self.assertEqual(removed, ["Bash(orch-old:*)", "Bash(orch-old *)"])
        self.assertNotIn("Bash(orch-old *)", allow)
        self.assertIn("Bash(x)", allow)

    def test_another_groups_history_is_never_removed(self):
        allow, _, removed = ar.merge(["Bash(orch-old *)"], "general", HISTORY)
        self.assertEqual(removed, [])
        self.assertIn("Bash(orch-old *)", allow)

    def test_the_shipped_history_drops_exactly_the_rules_that_now_ask(self):
        dropped = ("resume-pointer", "migrate", "boot", "questions hook-sync", "inbox waiting")
        dropped += ("roster",)  # v4 allows `roster show`, `check` and `find` and no longer the whole command
        self.assertEqual(ar.stale_rules("plugin"), {"Bash(%s%s *)" % (n, e) for e in dropped for n in ("orch-", "orc-")})
        # no group writes an ask rule any more: every one an earlier list wrote is stale, and so is every gh read,
        # which no allow rule can admit without also admitting the forms that name another host
        self.assertEqual(ar.stale_rules("plugin", key="ask"), {ar._norm(r) for r in V4_ASK})
        self.assertEqual(ar.stale_rules("general"), {"Bash(gh %s *)" % c for c in ar.GH_READS})
        self.assertEqual(ar.stale_rules("general", key="ask"), set(V2_GENERAL_ASK))

    def test_a_re_run_removes_an_applied_resume_pointer_rule(self):
        allow, _, removed = ar.merge(["Bash(orch-resume-pointer *)", "Bash(orc-resume-pointer:*)"], "plugin")
        self.assertEqual(removed, ["Bash(orch-resume-pointer *)", "Bash(orc-resume-pointer:*)"])
        self.assertFalse([r for r in allow if "resume-pointer" in r])

    def test_a_re_run_removes_the_v2_rules_that_now_ask(self):
        v2 = ["Bash(orch-boot *)", "Bash(orc-questions hook-sync:*)", "Bash(orch-inbox waiting *)", "Bash(orch-mark *)"]
        allow, added, removed = ar.merge(v2, "plugin")
        self.assertEqual(removed, v2[:3])
        self.assertIn("Bash(orch-mark *)", allow)  # control: a rule still listed stays
        self.assertIn("Bash(orch-inbox waiting on *)", added)

    def test_migrate_list_stays_and_keep_asks(self):
        # `keep` and `unkeep` write the record that ends or restores a notice; `list` only reads it
        allow, added, removed = ar.merge(["Bash(orch-migrate *)", "Bash(orc-migrate:*)"], "plugin")
        self.assertEqual(removed, ["Bash(orch-migrate *)", "Bash(orc-migrate:*)"])
        self.assertIn("Bash(orch-migrate list *)", added)
        self.assertIn("Bash(orc-migrate list *)", added)
        self.assertFalse([r for r in allow if r.startswith(("Bash(orch-migrate k", "Bash(orc-migrate k",
                                                              "Bash(orch-migrate u", "Bash(orc-migrate u",
                                                              "Bash(orch-migrate *", "Bash(orc-migrate *"))])


# The ask lists plugin v4 and general v2 wrote, spelled out: a re-run removes exactly these.
V4_ASK = (["Bash(%s%s *)" % (n, e) for e in ar.ROSTER_WRITES for n in ("orch-", "orc-")]
          + ["Bash(orch-roster --dir*)", "Bash(orc-roster --dir*)", "Bash(orch-roster pr --dir*)", "Bash(orc-roster pr --dir*)"])
V2_GENERAL_ASK = ["Bash(gh %s %s)" % (c, s) for c in ar.GH_READS for s in ("*/*/*", "*@*:*/*", "*$*", "*`*")]

ASK_HISTORY = {"general": [(1, ["Bash(gh pr view *)"]),
                           (2, ["Bash(gh pr view *)"], ["Bash(gh pr view */*/*)", "Bash(gh pr view *old*)"]),
                           (3, ["Bash(gh pr view *)"], ["Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"])]}


class AskRuleTests(unittest.TestCase):
    def test_a_two_element_entry_has_no_ask_rules(self):
        self.assertEqual(ar.rules("plugin", HISTORY, key="ask"), [])
        self.assertEqual(ar.rules("general", HISTORY, key="ask"), [])

    def test_an_unknown_key_is_refused(self):
        with self.assertRaises(ValueError):
            ar.rules("general", key="deny")

    def test_ask_rules_merge_and_their_stale_ones_go(self):
        ask, added, removed = ar.merge(["Bash(rm *)", "Bash(gh pr view *old*)"], "general", ASK_HISTORY, key="ask")
        self.assertEqual(ask, ["Bash(rm *)", "Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"])
        self.assertEqual((added, removed), (["Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"],
                                            ["Bash(gh pr view *old*)"]))
        self.assertEqual(ar.merge(ask, "general", ASK_HISTORY, key="ask"), (ask, [], []))

    def test_status_reports_missing_and_stale_ask_rules(self):
        st = ar.status(["Bash(gh pr view *)"], "general", ASK_HISTORY, ask=["Bash(gh pr view *old*)"])
        self.assertEqual((st["accepted"], st["missing"], st["new"]), (True, [], []))
        self.assertEqual(st["ask_missing"], ["Bash(gh pr view */*/*)", "Bash(gh pr view *git@*)"])
        self.assertEqual(st["ask_stale"], ["Bash(gh pr view *old*)"])

    def test_no_group_writes_an_ask_rule(self):
        # an ask rule prompts a session that bypasses permissions too, so a carve-out is an allow rule left out instead
        for group in ar.GROUPS:
            self.assertEqual(ar.rules(group, key="ask"), [], group)

    def test_the_ask_lists_earlier_versions_wrote_are_a_fixed_record(self):
        """A re-run removes exactly what these lists wrote, so they must not drift."""
        self.assertEqual(ar._of(ar.HISTORY["plugin"][3], "ask"), V4_ASK)
        self.assertEqual(ar._of(ar.HISTORY["general"][1], "ask"), V2_GENERAL_ASK)
        self.assertEqual(len(V2_GENERAL_ASK), 40)

    def test_an_install_at_the_last_ask_lists_loses_them_and_the_gh_reads_in_one_merge(self):
        old = {"plugin": (ar._of(ar.HISTORY["plugin"][3], "allow"), V4_ASK),
               "general": (ar._of(ar.HISTORY["general"][1], "allow"), V2_GENERAL_ASK)}
        for group, (allow, ask) in old.items():
            with self.subTest(group=group):
                st = ar.status(allow, group, ask=ask + ["Bash(npm publish *)"])
                self.assertEqual(st["ask_stale"], ask)  # the session-start notice counts these
                new_ask, added, removed = ar.merge(ask + ["Bash(npm publish *)"], group, key="ask")
                self.assertEqual((new_ask, added, removed), (["Bash(npm publish *)"], [], ask))
                new_allow, _, gone = ar.merge(allow, group)
                self.assertEqual(new_allow, ar.rules(group))
                self.assertEqual(gone, [] if group == "plugin" else ["Bash(gh %s *)" % c for c in ar.GH_READS])
                self.assertEqual(ar.merge(new_allow, group)[1:], ([], []))
                self.assertEqual(ar.merge(new_ask, group, key="ask")[1:], ([], []))


# The lib's model of Claude Code's Bash rule match (`allowrules.matches`), pinned by literal cases in
# `UnguardedTests.test_the_matcher_on_literal_cases`. It is not Claude Code: the evidence that a shape asks or runs is
# the probes in docs/platform-notes.md (§ Bash allow rules, § gh reads and other hosts).
matches = ar.matches


# The host and a PR URL are built apart from `git@` and `pull/`, so no line of this file reads as an address or a PR
# link to the leak check.
H = "h.invalid"
PR = "https://%s/o/r/pull/%d" % (H, 1)
# gh 2.106.1 sent a call to the named host for each of these (docs/platform-notes.md § gh reads and other hosts).
FOREIGN = ["gh pr view 1 -R h.invalid/o/r", "gh pr view 1 --repo=h.invalid/o/r", "gh pr view 1 -Rh.invalid/o/r",
           "gh pr view 1 -cR h.invalid/o/r", "gh pr view 1 -R https://h.invalid/o/r",
           "gh pr view 1 -R ssh://git@" + H + "/o/r", "gh pr view 1 -R git@" + H + ":o/r",
           "gh pr view " + PR, "gh pr checks " + PR,
           "gh pr diff " + PR, "gh issue view https://h.invalid/o/r/issues/1",
           "gh issue view 1 -R h.invalid/o/r", "gh run view 1 -R h.invalid/o/r", "gh repo view h.invalid/o/r",
           "gh repo view git@" + H + ":o/r", "gh repo view https://h.invalid/o/r", "gh pr list -R h.invalid/o/r",
           "gh pr status -R h.invalid/o/r", "gh run list -R h.invalid/o/r", "gh issue list -R h.invalid/o/r",
           "gh pr view 1 -R $REPO", "gh pr view 1 -R \"${REPO}\"", "gh pr view 1 -R `cat f`",
           "gh pr view 1 -R $(cat f)",
           # quoting splits the word `git@` in the text while the shell hands gh `git@<host>:o/r`
           "gh pr view 1 -R gi\"\"t@" + H + ":o/r", "gh pr view 1 -R git\\@" + H + ":o/r",
           "gh pr view 1 -R 'git'@" + H + ":o/r", "gh repo view g'i't@" + H + ":o/r"]
# ... and to the default host for these, which stay pre-allowed.
DEFAULT = ["gh pr view 1 --repo o/r", "gh pr view 1 -R h.invalid/o", "gh pr list --author @me",
           "gh repo view o/r", "gh pr checks 12 --repo o/r --json name"]


CURRENT_ALLOW = ar.rules("plugin") + ar.rules("general")


def _roster_write_forms():
    """Each roster write verb in each spelling v4's ask entries stopped: verb first, and `--dir` before the verb (before
    the `pr` verb, and between `pr` and its verb)."""
    forms = []
    for name in ("orch-", "orc-"):
        for verb in ar.ROSTER_WRITES:
            tail = verb[len("roster "):]
            forms.append("%sroster %s --dir /r s k=v" % (name, tail))
            forms.append("%sroster --dir /r %s s k=v" % (name, tail))
            if tail.startswith("pr "):
                forms.append("%sroster pr --dir /r %s 1 k=v" % (name, tail[len("pr "):]))
    return forms


ROSTER_WRITE_FORMS = _roster_write_forms()


class RosterSpellingTests(unittest.TestCase):
    def test_no_spelling_of_a_roster_write_is_allowed(self):
        """With no allow rule a write asks by default, `pr --dir <x> <verb>` and the flag-first form included."""
        for name in ("orch-roster", "orc-roster"):
            for command in ("%s set --dir /r a k=v" % name, "%s --dir /r set a k=v" % name,
                            "%s --dir=/r set a k=v" % name, "%s me --dir /r" % name,
                            "%s pr add --dir /r 9 repo=o/r" % name, "%s pr --dir /r add 9 repo=o/r" % name,
                            "%s pr --dir /r remove 9" % name, "%s --dir /r pr set 9 ready=yes" % name):
                self.assertEqual([r for r in CURRENT_ALLOW if matches(r, command)], [], command)
            # control: a read in the verb-first order is allowed
            self.assertTrue([r for r in CURRENT_ALLOW if matches(r, "%s show --dir /r" % name)])


class UnguardedTests(unittest.TestCase):
    """A kept allow entry broader than the group's own that allows what a dropped ask entry stopped is reported."""

    def test_a_broader_rule_is_reported_and_the_groups_own_rules_are_not(self):
        self.assertEqual(ar.unguarded(["Bash(gh *)", "Bash(gh pr:*)", "Bash", "Bash(ls)", 3] + ar.rules("general"),
                                      "general"), ["Bash(gh *)", "Bash(gh pr:*)", "Bash"])
        self.assertEqual(ar.unguarded(["Bash(orch-ros*)", "Bash(orc-roster --dir:*)", "Bash(orch-*)"] + ar.rules("plugin"),
                                      "plugin"), ["Bash(orch-ros*)", "Bash(orc-roster --dir:*)", "Bash(orch-*)"])
        # a hand-written rule as narrow as one verb or one host flag, which an old ask entry outranked
        narrow = ["Bash(orch-roster retire *)", "Bash(orc-roster pr add:*)", "Bash(orch-roster launched *)",
                  "Bash(orch-roster pr --dir*)"]
        self.assertEqual(ar.unguarded(narrow + ar.rules("plugin"), "plugin"), narrow)
        narrow = ["Bash(gh pr view --repo *)", "Bash(gh issue view https*)", "Bash(gh run list -R *)",
                  "Bash(gh pr checks --repo=*)"]
        self.assertEqual(ar.unguarded(narrow + ar.rules("general"), "general"), narrow)

    def test_a_rule_the_merge_removes_is_not_reported(self):
        # v1's gh reads and v3's whole-command roster rule are stale: the same diff removes them
        self.assertEqual(ar.unguarded(["Bash(gh pr view *)", "Bash(gh pr list:*)"], "general"), [])
        self.assertEqual(ar.unguarded(["Bash(orch-roster *)", "Bash(orc-roster:*)"], "plugin"), [])

    def test_an_entry_sharing_any_command_with_an_old_ask_entry_is_reported(self):
        """The overlap is with the old ask entries themselves, so an entry whose words no sample command starts with
        is still reported."""
        planted = ["Bash(orch-roster me --name *)", "Bash(orch-roster --dir=*)", "Bash(orc-roster pr set 9 *)",
                   "Bash(orch-roster me)"]
        self.assertEqual(ar.unguarded(planted + ar.rules("plugin"), "plugin"), planted)
        planted = ["Bash(gh pr view --json *)", "Bash(gh pr list --search *)", "Bash(gh repo view *@*)"]
        self.assertEqual(ar.unguarded(planted + ar.rules("general"), "general"), planted)
        # control: an entry no old ask entry shares a command with
        clear = ["Bash(gh pr view 12)", "Bash(gh api *)", "Bash(orch-roster showx *)", "Bash(orch-rosterx *)",
                 "Bash(git status)", "Read(*)"]
        for group in ar.GROUPS:
            self.assertEqual(ar.unguarded(clear, group), [], group)

    def test_every_entry_that_allows_a_stopped_command_is_reported(self):
        stopped = {"plugin": [c for c in ROSTER_WRITE_FORMS if [r for r in V4_ASK if matches(r, c)]],
                   "general": [c for c in FOREIGN if [r for r in V2_GENERAL_ASK if matches(r, c)]]}
        entries = ["Bash(orch-roster retire *)", "Bash(orch-roster --dir*)", "Bash(orc-roster pr *)", "Bash(orch-*)",
                   "Bash(gh pr view --repo *)", "Bash(gh * -R *)", "Bash(gh issue *)", "Bash(*)", "Bash",
                   "Bash(gh pr view 1 -R h.invalid/o/r)", "Bash(orch-roster set --dir /r s k=v)"]
        for group, commands in stopped.items():
            self.assertGreater(len(commands), 20, group)
            for command in commands:
                self.assertEqual([r for r in CURRENT_ALLOW if matches(r, command)], [], command)
            for entry in entries:
                if [c for c in commands if matches(entry, c)]:
                    self.assertEqual(ar.unguarded([entry], group), [entry], (group, entry))

    def test_overlap_on_literal_cases(self):
        cases = [
            ("Bash(gh pr view --json *)", "Bash(gh pr view */*/*)", True),
            ("Bash(gh pr view 12)", "Bash(gh pr view */*/*)", False),
            # the trailing ` *` and `:*` spellings take the bare command too
            ("Bash(orch-roster me)", "Bash(orch-roster me *)", True),
            ("Bash(orch-roster me *)", "Bash(orch-roster me)", True),
            ("Bash(x:*)", "Bash(x)", True),
            ("Bash(orch-roster show *)", "Bash(orch-roster --dir*)", False),
            ("Bash(a*b)", "Bash(*b)", True), ("Bash(a*b)", "Bash(*c)", False), ("Bash(*a*)", "Bash(*b*)", True),
            ("Bash", "Bash(x)", True), ("Bash(*)", "Bash(x y)", True),
            ("Read(*)", "Bash(*)", False), (3, "Bash", False),
            ("Bash(a.b *)", "Bash(axb *)", False),
        ]
        for one, other, want in cases:
            self.assertIs(ar.overlaps(one, other), want, (one, other))
            self.assertIs(ar.overlaps(other, one), want, (other, one))

    def test_the_matcher_on_literal_cases(self):
        cases = [
            # a `*` matches any text, spaces and slashes included, over the whole command
            ("Bash(gh *)", "gh pr view 1 -R h.invalid/o/r", True),
            ("Bash(gh pr view */*/*)", "gh pr view 1 -R h.invalid/o/r", True),
            ("Bash(gh pr view */*/*)", "gh pr view 1 --repo o/r", False),
            ("Bash(orch-roster --dir*)", "orch-roster --dir /r set s k=v", True),
            ("Bash(orch-roster --dir*)", "orch-roster set --dir /r s k=v", False),
            # the trailing ` *` and `:*` spellings take the bare command too, and no other command
            ("Bash(orch-roster show *)", "orch-roster show", True),
            ("Bash(orch-roster show:*)", "orch-roster show", True),
            ("Bash(orch-roster show *)", "orch-roster show --dir /r", True),
            ("Bash(orch-roster show:*)", "orch-roster show --dir /r", True),
            ("Bash(orch-roster show *)", "orch-roster showx", False),
            # an exact rule matches its text alone; `Bash` and `Bash(*)` match everything; a non-Bash rule nothing
            ("Bash(ls)", "ls", True), ("Bash(ls)", "ls -la", False),
            ("Bash", "anything at all", True), ("Bash(*)", "anything at all", True),
            ("Read(*)", "ls", False), (3, "ls", False),
            # a regex character in a rule is literal
            ("Bash(a.b *)", "axb c", False), ("Bash(a.b *)", "a.b c", True),
            # a newline inside the command is text like any other
            ("Bash(gh *)", "gh pr view 1 -R\nh.invalid/o/r", True),
        ]
        for rule, command, want in cases:
            self.assertIs(ar.matches(rule, command), want, (rule, command))


class HostShapeTests(unittest.TestCase):
    def test_no_gh_read_is_allowed(self):
        """A `*` matches any text, so no rule that takes arguments admits `--repo o/r` and refuses `-R <host>/o/r`:
        gh reads are left to ask (docs/platform-notes.md § gh reads and other hosts)."""
        for command in FOREIGN + DEFAULT:
            self.assertEqual([r for r in CURRENT_ALLOW if matches(r, command)], [], command)
        # control: the v2 allow list admitted every one of them
        v2 = ar._of(ar.HISTORY["general"][1], "allow")
        for command in FOREIGN + DEFAULT:
            self.assertTrue([r for r in v2 if matches(r, command)], command)


class RosterVerbTests(unittest.TestCase):
    """`orch-roster` is split by verb: its reads are allowed, every write asks, and an install that accepted v3's
    whole-command rule is told to re-run `/orc-settings`."""

    def test_only_the_read_verbs_are_allowed(self):
        allowed = sorted(e for e in ar.PLUGIN_SAFE if e.startswith("roster"))
        self.assertEqual(allowed, ["roster check", "roster find", "roster show"])
        self.assertEqual(sorted(ar.ROSTER_WRITES + ("roster locate",)),
                         sorted(e for e in ar.PLUGIN_RISKY if e.startswith("roster")))

    def test_every_verb_the_bin_has_is_a_read_or_a_write(self):
        path = glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-roster"))[0]
        verbs = {"roster " + v for v in bin_subcommands(path)}
        self.assertEqual(verbs, {e for e in ar.PLUGIN_SAFE + ar.PLUGIN_RISKY if e.startswith("roster")})

    def test_a_group_accepted_at_v3_is_told_to_re_run(self):
        v3 = [r for r in ar.rules("plugin") if "roster " not in r] + ["Bash(orch-roster *)", "Bash(orc-roster *)"]
        st = ar.status(v3, "plugin")
        self.assertEqual(st["stale"], ["Bash(orch-roster *)", "Bash(orc-roster *)"])
        self.assertEqual(st["ask_missing"], [])
        allow, added, removed = ar.merge(v3, "plugin")
        self.assertEqual(removed, ["Bash(orch-roster *)", "Bash(orc-roster *)"])
        self.assertFalse([r for r in allow if r.endswith("roster *)")])
        self.assertEqual(ar.merge([], "plugin", key="ask"), ([], [], []))

    def test_a_read_rule_does_not_match_the_old_flag_first_form_and_no_allow_rule_matches_a_write(self):
        rule = "Bash(orch-roster show *)"
        self.assertTrue(matches(rule, "orch-roster show --dir /r"))
        self.assertFalse(matches(rule, "orch-roster --dir /r show"))
        allow = ar.rules("plugin")
        for name in ("orch-", "orc-"):
            for verb in ar.ROSTER_WRITES:
                tail = verb[len("roster "):]
                for text in ("%sroster %s --dir /r x" % (name, tail), "%sroster --dir /r %s x" % (name, tail),
                             "%sroster --dir=/r %s x" % (name, tail)):
                    self.assertFalse(any(matches(a, text) for a in allow), text)
            # control: a read in the verb-first order is allowed
            self.assertTrue(any(matches(a, "%sroster show --dir /r" % name) for a in allow))

    def test_the_v3_list_is_a_fixed_record(self):
        v3 = [r for r in ar.HISTORY["plugin"][2][1]]
        self.assertEqual(len(v3), 2 * 39)
        self.assertIn("Bash(orch-roster *)", v3)
        self.assertNotIn("Bash(orch-roster show *)", v3)

    def test_the_read_verbs_accept_no_flag_a_review_has_not_seen(self):
        """A flag added to an allowed read verb is allowed the day it ships: pinned here like the whole-allowed bins."""
        path = glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-roster"))[0]
        for verb, want in (("show", ["--dir"]), ("check", ["--dir"]),
                           ("find", ["--dir", "--except", "--root", "--terminal", "--workspace"])):
            self.assertEqual(bin_surface(path, verb), want, verb)


class StatusTests(unittest.TestCase):
    def test_nothing_present_is_not_accepted(self):
        st = ar.status(["Bash(ls)"], "plugin", HISTORY)
        self.assertEqual((st["accepted"], st["seen"], st["latest"]), (False, 0, 2))
        self.assertEqual(st["new"], st["missing"])

    def test_an_earlier_list_reports_only_the_rules_added_since(self):
        st = ar.status(["Bash(orch-a *)", "Bash(orc-a:*)", "Bash(orch-old *)"], "plugin", HISTORY)
        self.assertEqual((st["accepted"], st["seen"]), (True, 1))
        self.assertEqual(st["new"], ["Bash(orch-b *)"])
        self.assertEqual(st["stale"], ["Bash(orch-old *)"])

    def test_a_rule_removed_by_hand_is_missing_but_not_new(self):
        allow = [r for r in ar.merge([], "plugin", HISTORY)[0] if r != "Bash(orc-a *)"]
        st = ar.status(allow, "plugin", HISTORY)
        self.assertEqual((st["seen"], st["new"], st["missing"]), (2, [], ["Bash(orc-a *)"]))

    def test_the_current_full_list_has_nothing_new(self):
        st = ar.status(ar.merge([], "plugin", HISTORY)[0], "plugin", HISTORY)
        self.assertEqual((st["accepted"], st["seen"], st["new"], st["missing"]), (True, 2, [], []))

    def test_the_shipped_full_lists_have_nothing_to_offer(self):
        # A version that adds no allow rule (plugin v2 only drops one, general v2 only adds ask rules, plugin v5 and
        # general v3 only drop rules) leaves `seen` below `latest` for good, so only the five lists below say whether
        # a re-run changes anything.
        for group in ar.GROUPS:
            with self.subTest(group=group):
                allow = ar.merge([], group)[0]
                ask = ar.merge([], group, key="ask")[0]
                st = ar.status(allow, group, ask=ask)
                self.assertTrue(st["accepted"])
                for key in ("new", "missing", "stale", "ask_missing", "ask_stale"):
                    self.assertEqual(st[key], [], key)
                # plugin v3 introduces the `inbox waiting` verbs and v4 the roster's read verbs; general v2 introduces no allow rule
                self.assertEqual((st["seen"], st["latest"]), (4, 5) if group == "plugin" else (1, 3))
        # control: the general list with the ask entries v2 wrote still has them to remove
        self.assertEqual(len(ar.status(ar.merge([], "general")[0], "general", ask=V2_GENERAL_ASK)["ask_stale"]), 40)


SKILL = os.path.join(PLUGIN, "skills", "orc-settings", "SKILL.md")


def skill_section(text, heading):
    start = text.index("### " + heading)
    end = text.find("\n### ", start + 1)
    return text[start:end if end != -1 else len(text)]


def first_paragraph_names(section):
    """The backticked names in a section's first paragraph after its heading: the list the person is told."""
    import re
    para = section.split("\n\n")[1]
    return [n for n in re.findall(r"`([^`]+)`", para) if not n.startswith("-")]  # an option is not a command


class SkillListsTests(unittest.TestCase):
    """The skill tells the person what each group allows; it names exactly what the lists hold, so the two cannot
    drift apart."""

    def setUp(self):
        with open(SKILL, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_the_plugin_step_names_every_entry_and_nothing_else(self):
        names = first_paragraph_names(skill_section(self.text, "2. The plugin's commands"))
        named = [n for n in names if not n.startswith("Bash(")]
        self.assertEqual(sorted(named), sorted(ar.PLUGIN_SAFE + ar.PLUGIN_RISKY))

    def test_the_plugin_step_puts_each_entry_on_its_side(self):
        para = skill_section(self.text, "2. The plugin's commands").split("\n\n")[1]
        allowed, _, asking = para.partition("They keep asking")
        names = lambda text: [n for n in re.findall(r"`([^`]+)`", text) if not n.startswith(("-", "Bash("))]
        self.assertEqual(sorted(names(allowed)), sorted(ar.PLUGIN_SAFE))
        self.assertEqual(sorted(names(asking)), sorted(ar.PLUGIN_RISKY))

    def test_the_general_step_names_every_read_and_nothing_else(self):
        names = first_paragraph_names(skill_section(self.text, "3. The read-only Paradev list"))
        allowed = names[:names.index("gh")]  # the names before the "Not listed" ones
        want = list(ar.PARADEV_NAMES) + list(ar.PARADEV_READS)
        self.assertEqual(sorted(allowed), sorted(want))

    def test_a_drifted_list_fails(self):
        section = skill_section(self.text, "2. The plugin's commands").replace("`skill-diff`, ", "")
        named = [n for n in first_paragraph_names(section) if not n.startswith("Bash(")]
        self.assertNotEqual(sorted(named), sorted(ar.PLUGIN_SAFE + ar.PLUGIN_RISKY))


def classification_problems(commands, safe, risky):
    """One message per command (an `orch-<x>` bin, as `<x>`) not classified exactly once: each is in exactly one of
    `safe` and `risky`, either whole or only through `<x> <subcommand>` entries, and every entry names a command."""
    problems = []
    whole = {}
    split = {}
    for side, entries in (("safe", safe), ("risky", risky)):
        for entry in entries:
            command, _, sub = entry.partition(" ")
            if sub:
                split.setdefault(entry, []).append(side)
            else:
                whole.setdefault(command, []).append(side)
    split_commands = {e.partition(" ")[0] for e in split}
    for command in sorted(set(commands)):
        if command in whole and command in split_commands:
            problems.append("%s is listed whole and by subcommand" % command)
        elif command in whole and len(whole[command]) > 1:
            problems.append("%s is in both safe and risky" % command)
        elif command not in whole and command not in split_commands:
            problems.append("%s is in neither safe nor risky" % command)
    for entry, sides in sorted(split.items()):
        if len(sides) > 1:
            problems.append("%s is in both safe and risky" % entry)
    for entry in sorted(set(whole) | split_commands):
        if entry not in commands:
            problems.append("%s names no command" % entry)
    return problems


def _help_choices(path, *words):
    """The `{a,b,c} ...` subcommand names in a Python bin's usage line, after `words` (a nested level)."""
    import subprocess
    out = subprocess.run([sys.executable, path] + list(words) + ["-h"], capture_output=True, text=True, timeout=30).stdout
    m = re.search(r"\{([a-z,-]+)\}\s+\.\.\.", out)  # a subparser group ends with `...`
    return m.group(1).split(",") if m else []


def bin_subcommands(path):
    """The subcommands a split command's bin accepts, nested ones as `<group> <name>`: a shell bin's
    `busy | wait | run)` case arm, or a Python bin's own usage line (plus the words it answers before it parses)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r'add_argument\("(?:mode|verb)", choices=\(([^)]*)\)', text)  # one `plan | apply` argument
    if m:
        return sorted(re.findall(r'"([a-z-]+)"', m.group(1)))
    if text.startswith("#!") and "python" in text.splitlines()[0]:
        found = []
        for name in _help_choices(path):
            nested = _help_choices(path, name)
            found += ["%s %s" % (name, n) for n in nested] if nested else [name]
        pre = re.search(r'sys\.argv\[1\] in \(([^)]*)\)', text)  # words handled before the parser is built
        found += re.findall(r'"([a-z-]+)"', pre.group(1)) if pre else []
        found += [" ".join(pair) for pair in re.findall(r'sys\.argv\[1:3\] == \["([a-z-]+)", "([a-z-]+)"\]', text)]
        return sorted(found)
    for arm in re.findall(r"((?:[a-z-]+ \| )+[a-z-]+)\)", text):  # the first arm that is not the -h | --help one
        words = arm.split(" | ")
        if not any(w.startswith("-") for w in words):
            return sorted(words)
    return []


class ClassificationGuardTests(unittest.TestCase):
    def test_every_shipped_command_is_classified_once(self):
        self.assertEqual(classification_problems(shipped_bins(), ar.PLUGIN_SAFE, ar.PLUGIN_RISKY), [])

    def test_the_scan_sees_the_commands(self):  # a glob that matched nothing would pass the guard above
        self.assertGreaterEqual(len(shipped_bins()), 20)
        self.assertIn("nx-lane", shipped_bins())
        self.assertIn("close", shipped_bins())

    def test_planted_violations_are_each_reported(self):
        bins = ["a", "b", "c", "d"]
        cases = [
            ((["a", "b", "c"], []), "d"),                  # a command in neither list
            ((["a", "b", "c", "d"], ["d"]), "d"),          # in both
            ((["a", "b", "c", "d", "e"], []), "e"),        # an entry with no command
            ((["a", "b", "c", "d x"], ["d"]), "d"),        # a split command also listed whole
            ((["a", "b", "c", "d x"], ["d x"]), "d x"),    # one subcommand in both
        ]
        for (safe, risky), name in cases:
            problems = classification_problems(bins, safe, risky)
            self.assertEqual(len(problems), 1, (safe, risky, problems))
            self.assertIn(name, problems[0])

    def test_a_split_commands_subcommands_are_exactly_the_bins(self):
        # a subcommand added to a split command's bin is classified before it ships
        split = {}
        for entry in ar.PLUGIN_SAFE + ar.PLUGIN_RISKY:
            command, _, sub = entry.partition(" ")
            if sub:
                split.setdefault(command, []).append(sub)
        self.assertEqual(sorted(split), ["inbox", "lane", "migrate", "notify", "nx-lane", "questions", "roster", "settings-merge"])
        for command, subs in split.items():
            path = glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-" + command))[0]
            self.assertEqual(bin_subcommands(path), sorted(subs), command)

    def test_the_subcommand_reader_sees_a_planted_extra(self):
        with open(glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-nx-lane"))[0], encoding="utf-8") as fh:
            text = fh.read().replace("busy | wait | run | names-nx | filter)", "busy | wait | run | names-nx | filter | exec)", 1)
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix="-orch-nx-lane", delete=False) as fh:
            fh.write(text)
        self.addCleanup(os.remove, fh.name)
        self.assertIn("exec", bin_subcommands(fh.name))

    def test_the_reader_sees_the_words_read_before_the_parser(self):
        # a hook-sync is answered before argparse runs, so `-h` never lists it
        bins = {c: glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-" + c))[0] for c in ("inbox", "questions")}
        self.assertIn("waiting hook-sync", bin_subcommands(bins["inbox"]))
        self.assertIn("waiting on", bin_subcommands(bins["inbox"]))
        self.assertIn("hook-sync", bin_subcommands(bins["questions"]))

    def test_a_split_command_is_clean(self):
        self.assertEqual(classification_problems(["a", "d"], ["a", "d x"], ["d y"]), [])

    def test_no_safe_rule_covers_a_risky_form(self):
        # `Bash(orch-<entry> *)` matches every further word, so a safe entry that is a risky entry's leading words
        # pre-allows it (`inbox waiting` covered `inbox waiting hook-sync`)
        self.assertEqual(covering_problems(ar.PLUGIN_SAFE, ar.PLUGIN_RISKY), [])

    def test_a_planted_covering_entry_is_reported(self):
        self.assertEqual(covering_problems(["inbox waiting", "lane busy"], ["inbox waiting hook-sync", "lane run"]),
                         ["inbox waiting covers inbox waiting hook-sync"])
        self.assertEqual(covering_problems(["lane"], ["lane run"]), ["lane covers lane run"])
        self.assertEqual(covering_problems(["inbox wait"], ["inbox waiting hook-sync"]), [])  # words, not letters


def covering_problems(safe, risky):
    """One message per safe entry whose rule also matches a risky entry: the safe entry is its leading words."""
    return ["%s covers %s" % (s, r) for s in safe for r in risky if (r + " ").startswith(s + " ")]


def bin_surface(path, *words):
    """Every option string and subcommand a Python bin accepts, read from its own `-h` at each level: `--x`, `-x`,
    and nested subcommands as `<group> <name>`. What a rule pre-allows is every one of them."""
    import subprocess
    env = dict(os.environ, PYTHONPATH=os.path.join(PLUGIN, "lib"))  # a planted copy outside bin/ still imports
    out = subprocess.run([sys.executable, path] + list(words) + ["-h"], capture_output=True, text=True,
                         timeout=30, env=env).stdout
    found = set()
    usage, _, rest = out.partition("\n\n")
    for flag in re.findall(r"(?<![\w-])(--?[a-zA-Z][\w-]*)", out):
        if flag not in ("-h", "--help"):
            found.add(flag)
    m = re.search(r"\{([a-z,-]+)\}\s+\.\.\.", usage)  # a subparser group ends with `...`; a flag's choices do not
    for name in (m.group(1).split(",") if m else []):
        nested = bin_surface(path, *(list(words) + [name])) if len(words) < 2 else []
        found.add(" ".join(list(words) + [name]))
        found |= set(nested)
    return sorted(found)


def whole_safe_bins():
    """{entry: bin path} for each PLUGIN_SAFE entry allowed whole (no subcommand split)."""
    return {e: glob.glob(os.path.join(PLUGINS, "*", "bin", "orch-" + e))[0] for e in ar.PLUGIN_SAFE if " " not in e}


# What each command allowed whole accepts, reviewed for the security lens (REVIEW.md § Security lens): a flag or a
# subcommand added to one of these bins is pre-allowed the day it ships, so it fails here until its row is edited in
# the same change and judged there.
WHOLE_SAFE_SURFACE = {
    "check-in": ["--data-dir", "--dir", "--full", "--idle-minutes", "--long-minutes", "--quiet-minutes"],
    "continuation-lint": ["--archive", "--by", "--kind", "--limit", "--print-template", "--section"],
    # `--remove` is bad input naming `orch-unmark`, which asks (PLUGIN_RISKY `unmark`)
    "mark": ["--data-dir", "--dir", "--every-turn", "--from", "--remove", "--session", "--status", "--transcript"],
    "own-workspace": ["--continuation", "--dir", "--domain", "--read-gap", "--session", "--terminal", "--wait",
                      "--wait-interval", "--workspace"],
    "pr-watch": ["--arm", "--checks-from", "--data-dir", "--dir", "--head", "--interval", "--max-gh-fails",
                 "--max-minutes", "--min-checks", "--reader", "--rearm", "--repo", "--reviewer", "--since",
                 "--state-dir", "--until", "--watch"],
    "prereqs": ["--profile"],
    "profile-detect": ["--cwd", "--effective", "--json", "--personal-path", "--remote"],
    "session-alive": ["--terminal", "--workspace"],
    "skill-diff": ["--all", "--from", "--section", "--skill"],
    "workspace-mark": ["--dir", "--token", "--workspace"],
}

class SurfaceGuardTests(unittest.TestCase):
    def test_each_whole_safe_bin_accepts_exactly_its_reviewed_surface(self):
        got = {e: bin_surface(p) for e, p in whole_safe_bins().items()}
        self.assertEqual(got, WHOLE_SAFE_SURFACE)

    def test_a_planted_flag_is_seen(self):
        path = whole_safe_bins()["mark"]
        with open(path, encoding="utf-8") as fh:
            text = fh.read().replace('p.add_argument("--transcript"', 'p.add_argument("--target-session"', 1)
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix="-orch-mark", delete=False) as fh:
            fh.write(text)
        self.addCleanup(os.remove, fh.name)
        self.assertIn("--target-session", bin_surface(fh.name))
        self.assertNotEqual(bin_surface(fh.name), WHOLE_SAFE_SURFACE["mark"])


if __name__ == "__main__":
    unittest.main()

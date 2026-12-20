"""Skill text for a seat's prompt-cache TTL under the `cache-ttl` policy key: who decides, the closed list `decide`
applies without a question, the measured default, the check after the first turn and the two-call create. Each rule is
a phrase a skill or reference must hold, matched with its whitespace collapsed, and each is checked against a planted
copy with the phrase removed. The modes the setup question offers must be the modes the skill's table acts on."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
ORCH = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrator", "SKILL.md")
SETUP = os.path.join(PLUGINS, "orchestrator", "skills", "orchestrator-setup", "SKILL.md")
CREATE = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter", "references", "create.md")

# (file, why, the phrase, whitespace collapsed).
RULES = (
    (ORCH, "an absent line asks", "An absent `cache-ttl` line means `ask`"),
    (ORCH, "the default is measured before a choice", "Measure the default before you choose."),
    (ORCH, "a measured 1h default writes nothing", "the default here is already 1h: write nothing for any seat"),
    (ORCH, "the table is chosen by the session", "Choose by the session, not by one stretch:"),
    (ORCH, "never lowered mid-session", "never lower it mid-session"),
    (ORCH, "the subagent bucket is left to the person",
     "so `--subagents unset` leaves that bucket to your partner's own settings"),
    (ORCH, "decide is a closed list", "**Under `decide`, a closed list.**"),
    (ORCH, "a key with an old value is asked", "`<key>: absent -> \"1h\"`"),
    (ORCH, "exit 5 is a re-plan, not a question", "exit 5 means plan again, not ask"),
    (ORCH, "the 1h check after the first turn", "orch-cache-ttl check --path <worktree> --since <the apply's time>"),
    (ORCH, "one 5m-only read is not yet a fail", "`write_1h=0` and `write_5m` above 0: not yet a fail on one read."),
    (ORCH, "only 5m with no 1h on two reads fails", "`write_1h=0` and `write_5m` above 0 on two reads: failed."),
    (ORCH, "a set key is not the default", "the tally shows that setting, not the default."),
    (ORCH, "the row value names the subagents bucket", "records `cache-ttl=1h,subagents=unset` on the seat's row"),
    (ORCH, "a failed check proposes off with its facts",
     "- cache-ttl: off (1h not honoured: <provider>, <model>, Claude Code <version>, <date>)"),
    (ORCH, "a shared folder stays ask", "A folder your partner also works in stays `ask` whatever the line says"),
    (CREATE, "decide creates the workspace with no agent first",
     "**A 1h seat under `decide`: two calls, the TTL between them.**"),
    (CREATE, "the reuse check comes before any apply", "read `alreadyExists` before anything else"),
    (CREATE, "the apply names the folder by --path", "--path <new worktree> --ttl 1h --subagents unset --dir <records> --seat <name>"),
    (CREATE, "a stop with no seat retires the row",
     "retire the row (`orch-roster retire --dir <records> <name>`), so its `branch=` claims no later session"),
    (SETUP, "setup asks for the key", "| `cache-ttl` |"),
)


def collapse(text):
    return re.sub(r"\s+", " ", text)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def missing(texts):
    """The `why` of every rule whose phrase is not in its file's text (`texts`: path -> text)."""
    return [why for path, why, phrase in RULES if collapse(phrase) not in collapse(texts[path])]


def skill_modes(text):
    """The `cache-ttl` values the skill's who-decides table has a row for, `absent` left out."""
    section = text.split("## A seat's prompt-cache TTL", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| ([^|]+) \| [^|]+ \|$", section, re.M)
    modes = set()
    for row in rows:
        modes.update(re.findall(r"`([a-z]+)`", row))
    return modes


def setup_modes(text):
    """The `cache-ttl` values the setup question's answers write."""
    row = re.search(r"^\| `cache-ttl` \|.*$", text, re.M)
    return set(re.findall(r"writes `- cache-ttl: ([a-z]+)`", row.group(0))) if row else set()


class CacheDecideTextTests(unittest.TestCase):
    def setUp(self):
        self.texts = {path: read(path) for path in {rule[0] for rule in RULES}}

    def test_every_rule_is_in_its_file(self):
        self.assertEqual(missing(self.texts), [])

    def test_a_rule_cut_from_its_file_is_reported(self):
        for path, why, phrase in RULES:
            with self.subTest(why):
                planted = dict(self.texts)
                planted[path] = collapse(planted[path]).replace(collapse(phrase), "", 1)
                self.assertEqual(missing(planted), [why])

    def test_the_setup_answers_are_the_modes_the_skill_acts_on(self):
        self.assertEqual(setup_modes(self.texts[SETUP]), {"ask", "decide", "off"})
        self.assertEqual(skill_modes(self.texts[ORCH]), {"ask", "decide", "off"})

    def test_a_mode_dropped_from_either_side_shows(self):
        setup = self.texts[SETUP].replace("writes `- cache-ttl: off`", "writes nothing", 1)
        self.assertEqual(setup_modes(setup), {"ask", "decide"})
        skill = re.sub(r"^\| `off` \|.*\n", "", self.texts[ORCH], count=1, flags=re.M)
        self.assertEqual(skill_modes(skill), {"ask", "decide"})


if __name__ == "__main__":
    unittest.main()

"""Skill and doc text for `orch-seat-mcp`: what the orchestrator and a seat are told, and that no text calls ask-first a
lock. Each rule is a phrase a file must hold, matched with its whitespace collapsed; a copy with the phrase removed must
be reported, so each rule is checked against a planted violation too."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
REPO = os.path.dirname(PLUGINS)
CORE = os.path.join(PLUGINS, "orchestrator", "skills")
REF = os.path.join(CORE, "orchestrator", "references", "seat-mcp.md")
ORCH = os.path.join(CORE, "orchestrator", "SKILL.md")
LIFECYCLE = os.path.join(CORE, "orchestrator", "references", "effort-lifecycle.md")
SEAT = os.path.join(CORE, "orchestrated-seat", "SKILL.md")
SETUP = os.path.join(CORE, "orchestrator-setup", "SKILL.md")
SETTINGS = os.path.join(CORE, "orc-settings", "SKILL.md")
ADAPTER = os.path.join(PLUGINS, "orchestrator-paradev", "skills", "paradev-adapter", "references")
CREATE = os.path.join(ADAPTER, "create.md")
ARCHIVE = os.path.join(ADAPTER, "archive.md")
REFERENCE = os.path.join(REPO, "docs", "reference.md")
NOTES = os.path.join(REPO, "docs", "platform-notes.md")
README = os.path.join(REPO, "README.md")
SPEC = os.path.join(REPO, "docs", "superpowers", "specs", "2026-12-22-seat-mcp-off-list-design.md")

# (file, why, the phrase)
RULES = (
    (REF, "the line and its example", "- seat-mcp-off: playwright, railway-mcp-server (ask first)"),
    (REF, "ask-first is a rule, not a lock", "This is a rule, not a lock"),
    (REF, "on is for one seat", "A yes covers one server in one seat"),
    (REF, "set runs before the launch", "orch-seat-mcp set --dir <records> --seat <name> --path <new worktree>"),
    (REF, "a refused set does not stop the launch", "A `set` that is refused does not stop the launch"),
    (REF, "the question goes up as printed, with no label", "The question goes up exactly as printed"),
    (REF, "a stated exception to the decision rule", "the stated exception in `orchestrator` § Surfacing a decision"),
    (REF, "the launch waits only when the first step needs it", "Wait for the answer before the\n   launch only when the dispatch's first step needs the server"),
    (REF, "a seat uses only the id it was given", "only with an id the orchestrator gave it"),
    (REF, "the way to ask is orch-questions how", "ask the way `orch-questions how` says"),
    (ORCH, "the decision rule names the exception", "nor does a seat's MCP-server question"),
    (REF, "the seat checks show first", "Run `orch-seat-mcp show --dir <records> --seat <name>` first"),
    (REF, "a plain server is said in the report", "Say so in the report"),
    (REF, "an ask-first need goes to the orchestrator", "report the need to the orchestrator"),
    (REF, "a refused or held on is the orchestrator's", "A seat whose `on` is refused, or held at a permission prompt, reports the need"),
    (REF, "the dispatch gives the folder and the row name", "its records folder and its roster row name"),
    (REF, "an exit 5 means plan again", "exits 5 after an `on` means the settings file changed under it: plan again"),
    (REF, "tools missing after 30 seconds are reported", "Tools still missing after 30 seconds: report it"),
    (REF, "the wait is about twelve seconds", "wait about 12 seconds"),
    (REF, "clear goes before retire", "`orch-seat-mcp clear --dir <records> --seat <name>`"),
    (REF, "retire refuses until the row is empty", "`orch-roster retire` refuses a row that still records `mcp-off=`"),
    (REF, "the by-hand way out is told to the partner", "tell your partner: they may run `orch-roster set <name> mcp-off=-`"),
    (REF, "a security control it is not", "never call it a security control"),
    (ORCH, "the dispatch names the servers", "which MCP servers it needs"),
    (SEAT, "a seat reads the reference", "`references/seat-mcp.md`"),
    (LIFECYCLE, "close-out runs clear before retire", "`orch-seat-mcp clear` before its"),
    (ARCHIVE, "the archive's clear step", "run `orch-seat-mcp\nclear --dir <records> --seat <name>` before `orch-roster retire`"),
    (CREATE, "set goes before the TTL plan", "BEFORE the TTL plan"),
    (CREATE, "a refused set starts every server", "the seat starts every server, as without the line"),
    (CREATE, "a stop with no seat runs clear", "A stop with no seat runs `orch-seat-mcp clear"),
    (SETUP, "setup asks for the line", "| `seat-mcp-off` |"),
    (SETUP, "setup says a connector name is untested", "a connector or plugin server's name is untested"),
    (SETUP, "setup adds to the line", "that line's names plus the new ones, so names another repo's seats rely on stay"),
    (SETTINGS, "seat-mcp keeps asking", "`seat-mcp` (set, on and clear write"),
    (REFERENCE, "the reference documents the command", "### The seat's MCP servers"),
    (REFERENCE, "the reference says rule, not a lock", "Ask-first is a rule, not a lock"),
    (NOTES, "the notes record the version", "Heavy MCP servers off in a seat (probed on Claude Code 2.1.355"),
    (NOTES, "the notes record the two disagreeing pages", "The docs disagree about the file."),
    (README, "the README has the policy row", "| `seat-mcp-off` |"),
)

# Every text that talks about ask-first, and must not call it a lock or a security control except to deny it.
LOCK_TEXTS = (REF, ORCH, SEAT, SETUP, CREATE, ARCHIVE, REFERENCE, NOTES, README, SPEC,
              os.path.join(PLUGINS, "orchestrator", "bin", "orch-seat-mcp"),
              os.path.join(PLUGINS, "orchestrator", "lib", "orchlib", "seatmcp.py"))


def collapse(text):
    return re.sub(r"\s+", " ", text)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def missing(texts):
    """The `why` of every rule whose phrase is not in its file's text (`texts`: path -> text)."""
    return [why for path, why, phrase in RULES if collapse(phrase) not in collapse(texts[path])]


ASK = re.compile(r"ask[- ]first", re.I)
CLAIM = re.compile(r"\block\b|security control", re.I)
DENIAL = re.compile(r"\bnot a (?:\w+ )?(?:lock|security control)\b|\bnever calls? it\b|\bno lock\b|\bnot (?:one|called)\b", re.I)


def lock_claims(text):
    """Sentences that speak of ask-first and of a lock or a security control without denying it."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+", collapse(text)):
        if ASK.search(sentence) and CLAIM.search(sentence) and not DENIAL.search(sentence):
            out.append(sentence)
    return out


class TextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = {path: read(path) for path, _, _ in RULES}

    def test_every_rule_is_in_its_file(self):
        self.assertEqual(missing(self.texts), [])

    def test_every_rule_is_reported_when_its_phrase_is_removed(self):
        for path, why, phrase in RULES:
            planted = dict(self.texts)
            planted[path] = collapse(self.texts[path]).replace(collapse(phrase), "")
            self.assertIn(why, missing(planted), why)

    def test_the_committed_spec_names_no_local_path_and_says_the_launch_rule(self):
        text = collapse(read(SPEC))
        self.assertNotRegex(text, r"/Users/|-records|brainstorms/")
        self.assertIn("the launch waits for the answer when the dispatch's first step needs the server", text)

    def test_no_text_beside_ask_first_calls_it_a_lock(self):
        for path in LOCK_TEXTS:
            self.assertEqual(lock_claims(read(path)), [], path)

    def test_the_lock_check_reports_a_planted_claim(self):
        self.assertTrue(lock_claims("An (ask first) server is locked by the policy lock."))
        self.assertTrue(lock_claims("Ask first is a security control."))
        self.assertEqual(lock_claims("Ask-first is a rule, not a lock."), [])


if __name__ == "__main__":
    unittest.main()

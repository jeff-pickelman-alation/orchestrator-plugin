"""The permission rules `orc-settings` offers, and how they merge into a settings file's `permissions.allow`; and the
`permissions.ask` entries earlier versions wrote, which a re-run removes.

Two groups, each offered on its own: `plugin`, the plugin's own everyday commands, not those that close or
re-seat a session, run a program, point a project's next session at a file, change who holds the address, message
another effort or answer a migration notice, and `general`, a fixed list of read-only Paradev CLI commands. An allow rule is
`Bash(<command> *)`: Claude Code matches the text Claude writes, so the trailing ` *` covers every argument and the bare
command, while a command chained after it (`&&`, `;`, `|`, `$(...)`) still asks on its own, and the `orc-` symlink
needs its own rule (docs/platform-notes.md § Bash allow rules). Because a rule allows every flag, a command that can run
a program or act on another session is split by subcommand (`lane run` executes whatever follows `--`; `notify send`
reaches another session), and no git rule is listed: `git diff *`
would allow `--output=<any path>`, which the built-in read-only check refuses, and that check already lets read-only
git run in the working folders.

No group writes an ask rule: Claude Code honours one even in a session that bypasses permissions, so it prompts the
sessions that chose not to be asked. A command that must keep asking is simply left off the allow lists, which asks
everywhere but in bypass. The cost is accepted on purpose (REVIEW.md § Security lens): in a bypassed session a roster
write or a gh read naming another host runs unasked, like every other command there, and so does one that a broader
allow entry in a settings file a re-run does not edit (a project's, a local one) admits; `unguarded` names such an
entry in the user file. That is why `general` no longer lists gh reads: gh sends a call to whatever host an argument
names (`-R <host>/<owner>/<repo>`, a URL, `git@<host>:<owner>/<repo>`), and a `*` in a rule matches any text, so no
rule that takes arguments admits `--repo <owner>/<repo>` and refuses the other-host forms. Versions 2 to 4 carved
those forms out with ask entries; the history below keeps them so a re-run removes them
(docs/platform-notes.md § gh reads and other hosts).

Every list is data for `orch-settings-merge allow-rules` and for the session-start notice (`migrations`); nothing
here reads or writes a file.
"""
from __future__ import annotations

import re

# Every `orch-roster` verb that changes the roster file. A row is plain text that a hook later acts on (it names a
# worktree a session watch matches, a workspace a turn end renames, a repository a check-in reads), so a write is the
# partner's to approve; only `show`, `check` and `find` are allowed reads. `me` writes the orchestrator's own row and asks too.
ROSTER_WRITES = ("roster add", "roster set", "roster me", "roster launched", "roster retire", "roster purge",
                 "roster pr add", "roster pr set", "roster pr remove")

PLUGIN_SAFE = (
    # core
    "check-in", "continuation-lint", "mark", "migrate list", "pr-watch", "prereqs", "profile-detect",
    "roster show", "roster check", "roster find", "skill-diff",
    "inbox write", "inbox list", "inbox claim", "inbox done", "inbox waiting on", "inbox waiting off",
    "inbox waiting list", "inbox address get", "inbox address find", "inbox address rename",
    "inbox address wait-online",
    "questions add", "questions list", "questions answer", "questions acted", "questions notified",
    "questions how", "questions snippet", "questions count",
    "notify match", "notify scope",
    "lane busy", "lane wait", "settings-merge plan",
    # orchestrator-nx
    "nx-lane busy", "nx-lane wait", "nx-lane names-nx",
    # orchestrator-paradev
    "own-workspace", "session-alive", "workspace-mark",
)
PLUGIN_RISKY = ("boot", "cache-ttl", "seat-mcp", "close", "reseat", "seat-reseat", "lane run", "nx-lane run", "nx-lane filter", "settings-merge apply",
                "inbox token", "inbox address set", "inbox waiting hook-sync", "questions withdraw", "questions mode",
                "questions hook-sync", "notify send", "resume-pointer", "migrate keep", "migrate unkeep", "unmark",
                "roster locate", *ROSTER_WRITES)
# `unmark` switches a session's hooks off (the context-seam notice, the question hooks, the Paradev close guard), so it
# asks. It is its own command, not a flag of the allowed `mark`: a rule cannot fence one flag, since the shell hands
# `"--remove"` or `\--remove` to the parser as `--remove` while the rule text sees neither.
# `roster locate` only reads, but its `--data-dir` reads a session state file in any folder and prints the terminal it
# names; `orch-own-workspace` and `orch-close` run it as their own child, so no rule is needed and typing it asks.
# `nx-lane filter` is the judge `orch-lane --filter nx` runs as its own child, never a command a Bash call types, so no
# rule is offered for it and typing it asks.
# `migrate keep` and `unkeep` write a record that ends or brings back a session-start notice. `resume-pointer set` tells the next session started by a /clear in that project, or below it when it is a repo's root, to read a file and
# continue from it: an instruction to another session, so it asks.
# `boot` mints a token and goes online over any holder's address (and `--reopen` lifts a closed effort): it is what
# `inbox token` and `inbox address set` do, and a session waiting for a hand-over's `reseating` could take the address
# in the window, so it asks; the prompt shows `--dir`, `--session` and `--reopen`. Each `hook-sync` files, answers or
# moves a waiting entry on the session id in a payload on stdin, and that id is plain text in the address file, so a
# forged payload would answer the partner's question: only hooks call them, by full path, and no rule governs a hook.

# `cache-ttl apply` writes a setting that changes what a session's next turns cost, `plan` reads the settings, exclude
# and roster files its `--path` and `--dir` name, `check` reads session transcripts and `forget` deletes a folder's
# record and settings backups; the command is listed whole, so all four ask. Allowing `plan` and `check` alone would need its own review of what `--path` lets them read.

# `seat-mcp` is listed whole too: `set`, `on` and `clear` write a seat's settings file, and `question` prints what the
# owner is asked, so each asks.

# The plugin list as v2 offered it, kept so a re-run removes what v3 no longer allows.
_PLUGIN_V2_SAFE = (
    "boot", "check-in", "continuation-lint", "mark", "migrate list", "pr-watch", "prereqs", "profile-detect",
    "roster", "skill-diff",
    "inbox write", "inbox list", "inbox claim", "inbox done", "inbox waiting", "inbox address get",
    "inbox address find", "inbox address rename", "inbox address wait-online",
    "questions add", "questions list", "questions answer", "questions acted", "questions notified",
    "questions how", "questions snippet", "questions count", "questions hook-sync",
    "notify match", "notify scope",
    "lane busy", "lane wait", "settings-merge plan",
    "nx-lane busy", "nx-lane wait", "nx-lane names-nx",
    "own-workspace", "session-alive", "workspace-mark",
)

GH_READS = ("pr view", "pr list", "pr checks", "pr diff", "pr status", "run view", "run list", "issue view",
            "issue list", "repo view")
PARADEV_READS = ("workspaces list", "terminals list", "terminals read", "panes list", "snapshot")
PARADEV_NAMES = ("superset", "paradev")  # one CLI under two names


# The shapes general v2 wrote as ask entries, kept as the record a re-run removes. Command-text shapes that can name a
# host other than the default one: two or more `/` (`<host>/<owner>/<repo>`, any
# URL), an `@`, then a `:`, then a `/` (the scp form `git@<host>:<owner>/<repo>`, matched by characters because quoting
# can split the word `git@` while gh still receives it whole), and a `$` or backtick, whose value the rule text cannot
# see. No shape ends in `:*`: Claude Code reads a trailing `:*` as the prefix form, and such a rule asked for none of
# the quoted scp forms (docs/platform-notes.md § gh reads and other hosts).
GH_HOST_SHAPES = ("*/*/*", "*@*:*/*", "*$*", "*`*")


def _plugin_rules(entries):
    return ["Bash(%s%s *)" % (name, entry) for entry in entries for name in ("orch-", "orc-")]


def _plugin_v1():
    # v1 listed `migrate` whole and `resume-pointer`; v2 lists `migrate list` alone and drops `resume-pointer`.
    return _plugin_rules(tuple("migrate" if e == "migrate list" else e for e in _PLUGIN_V2_SAFE) + ("resume-pointer",))


def _paradev_reads():
    return ["Bash(%s %s *)" % (name, c) for name in PARADEV_NAMES for c in PARADEV_READS]


def _general_v1():
    return ["Bash(gh %s *)" % c for c in GH_READS] + _paradev_reads()


def _general_ask_v2():
    return ["Bash(gh %s %s)" % (c, shape) for c in GH_READS for shape in GH_HOST_SHAPES]


# Each group's lists by version, oldest first; the last is current. An entry is `(version, allow rules)` or
# `(version, allow rules, ask rules)`; a rule on an earlier list that the current one dropped is stale and is offered
# for removal in the same diff, for each key on its own.
# v3 allowed `roster` whole; v4 allows its read verbs and listed the write verbs as ask rules. Plugin v5 and general v3
# write no ask rule (the module docstring says why), so a re-run removes v4's and v2's ask entries and general's gh
# reads (`stale`, `ask_stale`), which the session-start notice counts.
_PLUGIN_V3_SAFE = (
    "check-in", "continuation-lint", "mark", "migrate list", "pr-watch", "prereqs", "profile-detect",
    "roster", "skill-diff",
    "inbox write", "inbox list", "inbox claim", "inbox done", "inbox waiting on", "inbox waiting off",
    "inbox waiting list", "inbox address get", "inbox address find", "inbox address rename",
    "inbox address wait-online",
    "questions add", "questions list", "questions answer", "questions acted", "questions notified",
    "questions how", "questions snippet", "questions count",
    "notify match", "notify scope",
    "lane busy", "lane wait", "settings-merge plan",
    "nx-lane busy", "nx-lane wait", "nx-lane names-nx",
    "own-workspace", "session-alive", "workspace-mark",
)


def _roster_ask():
    """The ask rules of v4, kept as the record a re-run removes: each writing verb, and the flag-first spelling (`orch-roster --dir <x> <verb>`), which no
    verb rule matches (`pr --dir <x> <verb>` too, as the `pr` group takes `--dir`): a whole-command rule left in a settings file a re-run does not edit (a project's, or one saved
    by a prompt) would otherwise allow every write through that spelling, so it asks whatever the verb."""
    return (_plugin_rules(ROSTER_WRITES) + ["Bash(%sroster %s--dir*)" % (name, group) for group in ("", "pr ") for name in ("orch-", "orc-")])

HISTORY = {
    "plugin": [(1, _plugin_v1()), (2, _plugin_rules(_PLUGIN_V2_SAFE)), (3, _plugin_rules(_PLUGIN_V3_SAFE)),
               (4, _plugin_rules(PLUGIN_SAFE), _roster_ask()), (5, _plugin_rules(PLUGIN_SAFE))],
    "general": [(1, _general_v1()), (2, _general_v1(), _general_ask_v2()), (3, _paradev_reads())],
}
KEYS = ("allow", "ask")
GROUPS = tuple(HISTORY)


# What an `unguarded` entry of each group lets run unasked, for the note `orch-settings-merge` prints.
UNGUARDED_WHAT = {"plugin": "a roster write", "general": "a gh read that names another host"}


def _versions(group, history):
    if group not in history:
        raise ValueError("unknown group %r (known: %s)" % (group, ", ".join(history)))
    return history[group]


def _of(entry, key):
    """One history entry's rules under `key`; a two-element entry has no ask rules."""
    if key not in KEYS:
        raise ValueError("unknown key %r (known: %s)" % (key, ", ".join(KEYS)))
    return list(entry[1]) if key == "allow" else list(entry[2] if len(entry) > 2 else [])


def rules(group, history=HISTORY, key="allow"):
    """The group's current rules under `key` (`allow` or `ask`), in the order they are written."""
    return _of(_versions(group, history)[-1], key)


def _norm(rule):
    """A rule in the trailing-space form: `Bash(x:*)` and `Bash(x *)` match the same commands."""
    if isinstance(rule, str) and rule.endswith(":*)"):
        return rule[:-3] + " *)"
    return rule


def listed(rule, entries):
    """Whether `entries` (a settings list) holds `rule` in either spelling."""
    return _norm(rule) in {_norm(e) for e in entries if isinstance(e, str)}


def matches(rule, command):
    """Whether a `Bash` rule matches a command's text, as Claude Code's permissions page states it: a `*` matches any
    text, spaces included, over the whole command; `Bash` alone and `Bash(*)` match every command; and a rule ending in
    ` *` (or `:*`) also matches its bare command, as probed (docs/platform-notes.md § Bash allow rules)."""
    if rule == "Bash":
        return True
    if not (isinstance(rule, str) and rule.startswith("Bash(") and rule.endswith(")")):
        return False
    pattern = _norm(rule)[len("Bash("):-1]
    if pattern.endswith(" *") and command == pattern[:-2]:
        return True
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), command, re.S) is not None


def _patterns(rule):
    """The `*` patterns a rule stands for over a command's text: `Bash` is `*`, and a rule ending in ` *` (or `:*`) is
    also its bare command (`matches`). [] for a rule that is no Bash rule."""
    if rule == "Bash":
        return ["*"]
    if not (isinstance(rule, str) and rule.startswith("Bash(") and rule.endswith(")")):
        return []
    pattern = _norm(rule)[len("Bash("):-1]
    return [pattern, pattern[:-2]] if pattern.endswith(" *") else [pattern]


def _meet(a, b):
    """Whether some text matches both patterns, where `*` is any text and every other character itself: a walk over
    pairs of positions, each `*` either ending or taking one more character of the other side."""
    todo, seen = [(0, 0)], set()
    while todo:
        i, j = todo.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == len(a) and j == len(b):
            return True
        if i < len(a) and a[i] == "*":
            todo.append((i + 1, j))
            if j < len(b):
                todo.append((i, j + 1))
        if j < len(b) and b[j] == "*":
            todo.append((i, j + 1))
            if i < len(a):
                todo.append((i + 1, j))
        if i < len(a) and j < len(b) and a[i] == b[j] != "*":
            todo.append((i + 1, j + 1))
    return False


def overlaps(rule, other):
    """Whether two Bash rules match some command in common (each read as `matches` reads it)."""
    return any(_meet(a, b) for a in _patterns(rule) for b in _patterns(other))


def unguarded(entries, group, history=HISTORY):
    """The entries of a settings allow list that `merge` keeps and that allow some command an ask entry of an earlier
    list stopped: an entry that `overlaps` one of the group's old ask entries, such as `Bash(gh *)` or a hand-written
    `Bash(orch-roster me --name *)`, which only those entries held back."""
    stale = stale_rules(group, history)
    old_ask = stale_rules(group, history, "ask")
    return [e for e in entries if isinstance(e, str) and _norm(e) not in stale
            and any(overlaps(e, a) for a in old_ask)]


def stale_rules(group, history=HISTORY, key="allow"):
    """The rules under `key` of the group's earlier lists that its current list no longer has."""
    current = {_norm(r) for r in rules(group, history, key)}
    return {_norm(r) for entry in _versions(group, history)[:-1] for r in _of(entry, key)} - current


def merge(entries, group, history=HISTORY, key="allow"):
    """`(new list, added, removed)` for the settings list under `key`: every entry kept in place except this group's
    stale rules (in any spelling), then each current rule the list lacks, appended in list order. A second merge adds
    and removes nothing."""
    stale = stale_rules(group, history, key)
    removed = [e for e in entries if isinstance(e, str) and _norm(e) in stale]
    kept = [e for e in entries if not (isinstance(e, str) and _norm(e) in stale)]
    present = {_norm(e) for e in kept if isinstance(e, str)}
    added = [r for r in rules(group, history, key) if _norm(r) not in present]
    return kept + added, added, removed


def introduced(group, history=HISTORY):
    """{normalised allow rule: the version that first listed it}."""
    first = {}
    for entry in _versions(group, history):
        for rule in _of(entry, "allow"):
            first.setdefault(_norm(rule), entry[0])
    return first


def status(allow, group, history=HISTORY, ask=()):
    """What the allow and ask lists hold of the group, read from the lists themselves (no record of its own to drift).

    `seen`: the newest version that introduced an allow rule still present (0 when none), so a person who accepted a
    list and later removed one of its rules is still read as having seen that list. `accepted`: `seen` is not 0.
    `new`: the current allow rules introduced after `seen` that the list lacks, the ones a re-run would offer that the
    person has never been asked about. `latest`: the current version. `missing`: every current allow rule the list
    lacks. `stale`: the allow entries of this group's earlier lists that the current one dropped. `ask_missing` and
    `ask_stale`: the same two for the ask list; no current list has an ask rule, so `ask_missing` is empty and
    `ask_stale` holds every ask entry an earlier version wrote. `seen` can stay below `latest` for good: a version that adds no allow rule (one that only drops rules, or
    only adds ask rules) is never `seen`. Only a non-empty `new`, `missing`, `stale`, `ask_missing` or `ask_stale`
    means a re-run changes something. `removes_only`: `ask_stale` is not empty, so a re-run only removes (the old ask
    entries, and any stale allow rule) and adds nothing, whether the person pruned the group, removed it or declined
    it; once they are gone a later run offers the rest. The plan (`settingsmerge.plan_allow_rules`) and the
    session-start notice (`migrations.allow_groups`) both read it, so the notice counts what the plan does."""
    present = {_norm(e) for e in allow if isinstance(e, str)}
    first = introduced(group, history)
    seen = max([v for r, v in first.items() if r in present] or [0])
    stale = stale_rules(group, history)
    missing = [r for r in rules(group, history) if _norm(r) not in present]
    asked = {_norm(e) for e in ask if isinstance(e, str)}
    ask_stale = stale_rules(group, history, "ask")
    return {"accepted": seen > 0, "seen": seen, "latest": _versions(group, history)[-1][0],
            "new": [r for r in missing if first[_norm(r)] > seen], "missing": missing,
            "stale": [e for e in allow if isinstance(e, str) and _norm(e) in stale],
            "ask_missing": [r for r in rules(group, history, "ask") if _norm(r) not in asked],
            "ask_stale": [e for e in ask if isinstance(e, str) and _norm(e) in ask_stale],
            "removes_only": any(isinstance(e, str) and _norm(e) in ask_stale for e in ask)}

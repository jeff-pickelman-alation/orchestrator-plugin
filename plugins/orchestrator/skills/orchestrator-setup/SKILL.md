---
name: orchestrator-setup
description: Use when setting up the orchestrator plugin on a machine, when asked to write or change the personal orchestrator policy, to retire a hand-installed context-seam hook, to turn auto-compact back on after the old global setting, or to check which prerequisites the orchestrator skills need, when asked to set up or draft this repo's orchestrator profile, or when a teammate starts in a repo that has one.
---

# Orchestrator setup

## Overview

Setup has two entries. The machine steps (1-6) write the choices that belong to one person into a policy file, and
they can retire an older hand-installed seam hook so two warnings never fire; step 4b hands the permission rules to the
`orc-settings` skill. The repo profile entry (§ The repo
profile) is per repo: it drafts the repo's shared `orchestrator-profile` skill and the person's own per-repo file from
what the repo already states. Both edit only through `orch-settings-merge`, and both change nothing without a yes: a
config file edited without consent is one the person can no longer trust, and a second run must leave every file as the
first one did.

## The rules for every write

1. **Plan, show, wait, apply.** Run `orch-settings-merge plan <op>`, then paste its change lines into your reply as a
   code block, every line exactly as printed, in the same message as the question. For a settings file they are a
   `settings: <path>` line, each value the write changes at its key path with its old and new value (a list as the
   entries added and removed, an object entry that changed by its changed parts), and a count of the keys kept: a value
   the write keeps is never printed, since a settings file can hold a token. For the policy and a profile they are a
   unified diff. Every consent prompt before a write carries those lines themselves: a summary of them, a description of
   what they change, or "the plan above" are not the plan, because the person must be able to approve the exact change.
   Tool output can be collapsed on the person's screen, so it does not count as shown. Apply only after a plain yes to
   those lines. A yes to a different question, or to an earlier plan, is not a yes.
   - `plan` ends with a `fingerprint:` line. Apply with exactly that value:
     `orch-settings-merge apply <op> --fingerprint <value>`. The fingerprint is a hash of the operation, its value,
     the bytes of every file the operation reads and the exact bytes `apply` would write, taken when the plan was
     made. `apply` refuses (exit 5) and writes nothing when any of them has changed since. The same lines can come
     from two different edits, so only the hash proves the file is the one the person approved.
   - Run `apply` with the same `--cwd`, environment and scratch policy file path as its `plan`. The fingerprint covers
     the files those name, so a different one refuses with exit 5 even though nothing was edited.
   - A plan that prints `no change` needs no apply: there is nothing to write.
   - On a refusal for a changed file, say so, run `plan` again, show the new lines and ask again. Never reuse the old
     yes, and never edit the fingerprint or leave it out: `apply` refuses without one.
2. **Never edit a file by hand.** The command backs up to `<file>.bak-<UTC ts>`, merges, writes atomically and
   re-parses; a hand edit skips all four. Report each backup path. A `write-profile` backup goes under the config
   folder (`orchestrator-backups/`), never beside the file, so it cannot be committed by accident.
3. **Refusals are final.** If the command refuses (invalid JSON, not an object), say why and stop that step. Fixing
   the file is the person's job, and you never overwrite it.
4. **A managed settings file is reported, never edited.** Say which file holds the hook and that an administrator
   owns it.
5. **Never set a permission mode,** and never write `~/.claude.json`.
6. **Setup writes no threshold.** The seam thresholds and the warning on/off switch are plugin options, and setup
   has no operation that writes them. It asks only for the soft threshold (step 5), and the person applies it. For the
   hard threshold and the on/off switch, point to `/plugin configure`.
7. **"No change" is a success.** Running setup again, with the same answers, must print "no change" for every step
   and make no backup.

## The steps

Work in this order, one step at a time.

### 1. Prerequisites

Run `orch-prereqs`, adding `--profile <path to the repo's orchestrator-profile SKILL.md>` when the repo has one.
Show the `ok|missing|n/a` lines. It installs nothing and exits 0 whatever it finds, so you read the lines, not the
exit status. For each `missing`, give the hint and leave the install to the person.

When the `superset` line is `missing` (not installed, not logged in, or not checkable), say plainly that the core runs without the
paradev preset: the default adapter uses plain worktrees and a human `/clear` instead of a self re-seat. Offer that
path rather than going on into the paradev steps (`reseat-self`, workspace creation), which fail partway without a
working CLI.

### 2. Hand-installed seam hook

Run `orch-settings-merge plan retire-hook`. It scans the user, project and project-local settings files, in any form a
hook can be written (a tilde or absolute path, an env-var prefix, a renamed script found by its content). If it finds
one, offer to retire it, because the plugin's hook and the hand one would both fire. After a yes, apply with the plan's
fingerprint. It covers every settings file the scan reads and every script a hook runs, so a change to any one of
them refuses the apply. If it reports a managed source, relay that line and move on.

The plan and the apply also print `leftover:` lines: the seam scripts the retired entries ran, which stay on disk
(a script inside a git work tree or behind a symlink is marked, with the tree or the target). Relay them verbatim with
the `leftover-note:` line, and tell the person the files are theirs to keep, move or delete. Setup moves nothing and
prints no command for it. The check sees only the settings files the scan reads, so ask whether anything else still runs
a listed script; "leave them" is a complete answer. The plugin's own hook script is never listed.

### 3. Auto-compact

Setup no longer turns auto-compact off. The plugin holds auto-compaction off only in orchestrator and seat sessions
(option `autocompact_hold`, on by default), and only after the session's soft context-seam notice has told it to write
its continuation. Before that notice Claude Code compacts as it always does. After it, an automatic compaction is
refused, so at its window the session stops with `Prompt is too long` instead of being summarised; a manual `/compact`
still works. After a self re-seat the replaced orchestrator keeps the hold for a bounded time (`docs/reference.md`
§ What each hook reads and stores), so its closing reply is not summarised. Every other session keeps Claude Code's
auto-compact. State this to the person in those terms, and that on a 200k window with the default tiers the notice never
fires, so the hold never engages there (lower `seam_soft` and `seam_hard` in `/plugin configure` to use it).

Then run `orch-migrate list autocompact-global` (a bare `list` also prints the two `allow-rules-*` lines, which belong to `orc-settings`: do not relay them). When it prints `autocompact-global: pending`, an earlier setup (or the person) turned
auto-compact off in the user settings (so off everywhere a project's own settings do not turn it on), which the plugin no longer does. Say where the value is set (the `where:` or
`autoCompactEnabled is set to false in <path>` line), and ask: revert it, or keep it off. It is the person's call; and
"leave it" is a complete answer that needs no write (the notice then returns at the next session start).

- **Revert:** `orch-settings-merge plan set-autocompact true`, then the change lines and fingerprint as in the rules above, and
  `apply` after a plain yes. It writes `true` to the user `settings.json`, which then decides alone: a legacy
  `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`) value is ignored once the settings file sets the key, and
  the tool never writes that legacy file.
- **Keep it off:** `orch-migrate keep autocompact-global` records the choice and ends the notice;
  `orch-migrate unkeep autocompact-global` brings it back.

When the plan prints a `note:` line, relay it to the person verbatim, before you ask for the yes. The note means a
managed, project or environment setting overrides the user file, so the write will not change the effective value, and
only the person can act on that (ask an administrator, or change the project setting). Do not paraphrase it or drop it
because the change looks harmless.

### 4. The policy questions

Ask each question once, with the default first, and wait for the answer. Each answer becomes exactly one line in a
scratch file, `- <key>: <answer>`, in the order below. Write the scratch file outside the repo (the session's
scratchpad or the system temp dir), then run `orch-settings-merge plan write-policy <scratch file>`; the command merges
it into `$CLAUDE_CONFIG_DIR/orchestrator-policy.md` (default `~/.claude/orchestrator-policy.md`), replacing lines with
the same key and keeping every other line.

| Key | Question | Options, default first |
| --- | --- | --- |
| `merge` | Who merges a PR that is ready to merge? | (a) you, every time; nothing is delegated. (b) you, and an explicit "merge it" on a hand-off lets the orchestrator run that one PR's prepared, head-pinned merge and then verify it |
| `reseat-roster` | May the orchestrator re-seat its own roster seats (a fresh session in the same workspace) without asking each time? | (a) no, ask each time. (b) yes, own roster seats only, never any other action |
| `reseat-self` | May the orchestrator re-seat itself at a boundary, so nobody has to `/clear` it? It needs a backend that launches sessions. | (a) no. (b) yes; recommend it, and list it first, when a backend preset that launches sessions is installed |
| `standing-authorisations` | Which recurring outward-facing actions, each with a fixed format and trigger, are authorised in advance? | (a) none. (b) a list, one line per action with its trigger |
| `records-root` | Where do efforts keep their records folders (one per effort, created at `<root>/<domain>`)? | (a) `$HOME/orch-records`. (b) a directory of your own, outside any repo |
| `ask-mode` | How should the orchestrator ask you a question by default? You can switch it live with `/orch-ask-mode`. | (a) `auto`: the form when no seat is running, otherwise on disk with the footer row, plus one notification when the question blocks or the footer is not showing; writes `- ask-mode: auto`. (b) `footer`: always on disk, the form only when no seat runs and the footer is not showing; writes `- ask-mode: footer`. (c) `form`: always the form, even with seats running, so nothing watches the seats while a form is open (a to-do of your partner's is still filed on disk); writes `- ask-mode: form` |
| `model-tiers` | Which models are your top, mid and cheapest tiers (an alias or a full ID each)? | (a) the plugin's defaults, top `opus`, mid `sonnet`, cheapest `haiku`; writes `- model-tiers: top opus, mid sonnet, cheapest haiku`. Each alias follows the newest model in its family, and a newer family is not picked up. (b) your own three, an alias or a full ID each |
| `effort-tiers` | At which reasoning effort should a seat be launched, by what its next stretch does: deciding (design, an unexplained failure, unsettled findings), executing (implementing, a settled continuation) or only waiting and relaying? | (a) no line: no effort is passed at a seat's launch, so each seat runs at its own settings' level (an orchestrator re-seating itself keeps its own current level). (b) `deciding high, executing medium, waiting low`; writes `- effort-tiers: deciding high, executing medium, waiting low`. (c) your own three, each one of `low`, `medium`, `high`, `xhigh`, `max` |
| `billing` | How is your usage billed? | (a) subscription with a shared usage window. (b) per-token API. (c) a cloud provider, whose model-ID form differs |
| `cache-ttl` | Who chooses a seat's prompt-cache TTL (1h for a seat whose turns run 5 to 60 minutes apart)? Ask it only after a per-token API or a cloud-provider `billing` answer: on a subscription within its plan the main conversation is already at 1h, so the orchestrator writes nothing whatever this line says. | (a) the orchestrator shows you each write and waits for your yes; writes `- cache-ttl: ask` (no line means the same). (b) the orchestrator decides from how far apart the seat's turns run and writes without asking, inside a closed list; any other write is still asked; writes `- cache-ttl: decide`. (c) never 1h; writes `- cache-ttl: off` |
| `seat-mcp-off` | Which MCP servers should a seat start without (heavy ones that about every session never calls)? The question shows the current line, and the line it writes is that line's names plus the new ones, so names another repo's seats rely on stay; offer the servers from the repo's `.mcp.json` and the project entry in the Claude config, and say a connector or plugin server's name is untested. Mark a server `(ask first)` when the seat needs your yes before it turns it on: a rule the orchestrator and the seat keep, not a lock. | (a) none: no line, every seat starts every server. (b) a list: writes `- seat-mcp-off: playwright, railway-mcp-server (ask first)`. A per-repo personal file can override it, and `none` there turns it off for that repo |
| `attribution` | What attribution lines go on commits and PR bodies? | (a) none in commits, the harness default in PR bodies. (b) the harness defaults in both. (c) your own lines. A repo's own rule (its CLAUDE.md or profile) overrides this answer |

Self-re-seat and re-seating roster seats are standing authorisations, so their default is off. Never infer an answer
from the person's silence or from a default: an unanswered question writes no line, and an absent `reseat-self` line
means no, so a plugin update never changes what a person never chose. The one recommendation: when a backend preset
that launches sessions is installed (the Paradev preset, `orchestrator-paradev`), say so and recommend
`reseat-self: yes`, still as the person's answer to give.

Show the plan's diff, wait for a yes, then apply with the plan's fingerprint. Tell the person the file is read by
the `orchestrator` and `orchestrated-seat` skills, and that a later run replaces only the lines whose key it asks
again.

### 4a. The questions footer

The orchestrator can leave questions on disk, and a status-line segment shows how many wait, in an orchestrator's own
pane only (always with how it asks, `ask:<mode> (/orch-ask-mode)`). A plain session and a seat's session show nothing. Say
what it reads: the policy's `records-root` (the folder you just wrote, or `$HOME/orch-records`). Check it:
`orch-questions list --all` exits 2 with `no records root found` when that folder does not exist (and prints nothing
when it does and no question is open); if it exits 2, say so and offer to create the folder. The segment itself prints
nothing outside an orchestrator's pane, so `orch-questions count </dev/null` cannot show the folder is missing. To
confirm a pasted snippet works, look for the `ask:<mode> (/orch-ask-mode)` row in a booted orchestrator's pane: a plain
pane staying empty is the correct state, and so cannot prove it.

Then print the snippet and where it goes; **never edit the script or `settings.json`**. Read the person's status-line
script (the command in their `statusLine` setting) and fit the output of `orch-questions snippet` to it: add
`--payload-var <name>` when the script already reads stdin into a variable (a script that does and is handed the
snippet without it gets an empty payload and is never "here"), and `--leading-newline` when its own output ends
without a newline. Tell them to paste the lines before or after the script's last output line (both render). A `statusLine` that is inline
or not a shell script gets instructions, not a snippet (the segment must print its own line from the payload's
`session_id`; `orch-questions count` does it). With no status line, print a minimal whole script that reads stdin and
runs the snippet. The footer shows nothing in a `--plugin-dir` session, nor for a plugin installed at project or local scope (the
snippet reads the user-scope entry only).

Then print a key binding for the switch; **never write `keybindings.json`**. Suggest `alt+j` bound to
`command:orchestrator:orch-ask-mode` in the `Chat` context, the shape the probe used:

```json
{
  "bindings": [
    { "context": "Chat", "bindings": { "alt+j": "command:orchestrator:orch-ask-mode" } }
  ]
}
```

Say: a bound key passes no argument, so it toggles `auto` and `footer` (`/orch-ask-mode form` is typed); `alt+` keys need
the terminal's Option-as-Meta setting; other `alt+` keys may be taken by built-ins (not checked); the session restarts
to load the file; and the key fires in the pane that has focus, so it belongs in the orchestrator's pane. Suggest no
F-key (key delivery for F-keys is unclassified).

### 4b. Permissions

Run the `orc-settings` skill (`/orc-settings`) as this one step, and pass it the `records-root` answer just given, so
it does not ask again. It offers three groups, each with its own plan and its own yes: the records folder in
`permissions.additionalDirectories`, the plugin's own everyday commands (not those that close or re-seat a session, run a program, change who holds the address or message another effort), and a
read-only Paradev list in `permissions.allow`; it writes no `permissions.ask` entry and removes those earlier
versions wrote. It follows § The rules for every write above. A no, or silence,
to any group is a complete answer and writes nothing. Setup cannot tell which permission mode a person runs in, so the
skill always asks; with permissions bypassed there is no prompt to end. Its report (one line per group) is this step's
line in the report (step 6).

### 5. The soft seam threshold

Ask for the soft threshold once, and wait for the answer. **Suggest 200000 and give the trade-off:** the manifest
default is higher, and a session that has grown that large has little room left to write a careful continuation; a
lower threshold seams earlier and more often, so each stretch of work is shorter and costs more re-seats. The
threshold also has to cover a seat's boot cost plus one task's working room (`orchestrator` § Planning the clear, "Size a
stretch against the seat's working room", holds the rule); a stretch smaller than its boot spends its re-seats re-reading.
Boot cost is the context size, the hook's own sum (input, cache-creation and cache-read tokens of one main-thread
assistant entry), taken from a seat's transcript just after its boot reads; read that one entry's usage fields, never the
whole file. With no seat run yet, take the suggestion and revisit it after the first effort. On a large-window model that
measurement can argue for a value above 200000, not below it; a raised soft value stays below `seam_hard` with room for
a continuation, or both are raised (`/plugin configure`). A person on a model with a 200k window needs a value below
200000 whatever the measurement says, because the hook cannot see the window size (README § *The 200k note*): there
the boot or the task is cut to fit. Options, suggestion first: (a) 200000. (b) keep the manifest default. (c) their own number.

On (a) or (c), give them the exact command to run themselves, in a code block, with their number in it: `claude
plugin configure orchestrator@orchestrator-marketplace --values-stdin` with `{"seam_soft": "<number>"}` on stdin, or
`/plugin configure` in a session. Setup does not run it and writes no file for it. Say that it takes effect in new
sessions. On (b), do nothing.

### 6. Report

End with one line per step: what was found, what was written (with the backup path) and what was left alone. A rerun
with unchanged answers reports "no change" on every write step. When the repo profile entry ran, report it as well.

## The repo profile

Run this alone ("set up this repo's profile"), or after step 5 and before step 6, which then reports it too. Run alone,
it skips steps 1-5. It is per repo: a second repo doesn't repeat the machine steps. It reads facts with
`orch-profile-detect --json` and writes with `write-profile`, `write-profile-local` and `remove-policy`; those commands
own their behaviour (refusals, guards, backups), so run them and relay what they say instead of restating it here. The
rules for every write above hold for each of these writes.

1. **Detect, and settle the remote.** Run `orch-profile-detect --json` from the repo. If `repo.identity` is
   `ambiguous`, ask once which remote the team's PRs go to and print the two commands that record the answer
   (`gh repo set-default <owner>/<repo>`, or, for a forge that is not GitHub or a machine without `gh`,
   `git config remote.<name>.gh-resolved base`); the person runs one. Never run
   them yourself. Every later read, the personal file included, needs the settled remote.
2. **Is there a shared profile?** Read `profile.shared`. `present` or `on-default-branch`: skip to step 5 (the teammate
   path). `in-flight`: say "a profile is in flight on <branch or PR>", draft no shared profile, and offer the personal
   file only. `unknown`: say why (the fact's reason) and draft nothing shared until it reads. A hand-written profile with
   no keyed items takes the teammate path as it is: there is no annotate pass. Otherwise show a short summary of what
   was found, grouped by profile heading. Show `skills.user_only` as a count only.
3. **Draft the shared profile** in a scratch file outside the repo: keyed items under the seven headings of the example,
   one item per line (the merge wraps it). Each detected fact becomes an item at its `profile_heading` and
   `profile_key`, marked `Rule` or `Default` by its `kind_hint`; take the `lane.<slug>` key from the fact, never
   compose one by hand. The judgement parts are yours: which project skill fills each role-map entry, read from the
   skills' descriptions, and which docs the plan contracts point at. Mark each judgement line
   `<!-- source: read <repo-relative file> -->` and each asked line `<!-- source: asked <date> -->`. Ask only for what the
   facts leave open, one question at a time, the suggested default first, using these fixed keys (the kind is part of the
   item, so a rerun cannot flip it):

   | Key | Heading | Kind |
   | --- | --- | --- |
   | `pr-skill`, `stack-tool` | Role map | Default |
   | `ui-evidence`, `ui-look`, `behind-bar` | Readiness bar | Default |
   | `bot-review-when`, `bot-review-quota` | Review channel | Default |
   | the fact's `profile_key` (`lane.<slug>`), never composed by hand | Shared-resource lanes | Rule |
   | `merge-handover` | PR and tracker rules | Default |
   | `hook-skip` | PR and tracker rules | Rule |

   No personal-only key goes in the shared draft: it belongs in the personal file.
   **The UI keys wait on the `ui.present` fact.** On `yes`, read `references/ui-rows.md` (§ UI rows) before you ask
   `ui-evidence` or `ui-look`. On `no` or `unknown`, ask one yes/no first: "does this repo ship a UI?" (with the
   fact's reason: on `no`, no JS UI framework or component file is tracked; on `unknown`, why it could not say).
   Only a yes reads the reference. On a no (or "that is not a UI we verify" after a yes), draft neither key and say
   in step 6's report: "no UI detected; UI rows not drafted". A key that already has a value in the personal file is
   not asked again.
4. **Portability check.** For each skill the draft names that exists only in the person's own config folder
   (`skills.named_user_only`), offer two choices: copy the skill into the repo's `.claude/skills/` (print the command and
   the file list; the person runs it), or move that line to the personal file. Print the copy, `.gitignore`,
   `gh repo set-default` and `git config ... gh-resolved` commands; never run them.
5. **Draft the personal file** (both paths) in a second scratch file: `- <key>: <text>` items under the shared headings
   for the team defaults the person wants different, and `- <key>: <value>` lines before the first heading for per-repo
   personal-only keys (a local skill path, the merge hand-over). On the teammate path, report `skills.named_missing` and
   `skills.named_user_only` first. Lines already in the global policy are not repeated in the personal file. The lane
   count is per machine (settings `env`), not this file. A repo's lane item may name recommended extra targets for the
   Nx lane (heavy targets off its default list, such as `e2e`): the person adds them to `ORCH_NX_LANE_TARGETS` in
   their user `settings.json` `env`. It may also name a recommended `nx_wait_ignore` value (the `orchestrator-nx`
   option for light targets such as `nx run tools:lint`): the person sets it with `/plugin configure`, and the item
   says only uncached, dependency-free, short targets belong in it.
6. **Write each file:** `orch-settings-merge plan write-profile <draft>`, show the exact diff, wait for a yes, apply with
   the fingerprint; the same for `write-profile-local`. A refusal is final for that file (rule 3): say why. If the
   target is ignored, the refusal prints the `.gitignore` lines that un-ignore only the profile; the person adds them.
   Then tell the person the shared file is ready to commit through the repo's normal PR flow. Setup never commits.
7. **Old policy format.** If `policy.unowned_lines` is not empty, list those lines to the person in chat. Unowned policy
   lines are listed in chat and never drafted into a shared or tracked file: if one is a repo rule, the person writes it
   into the profile in their own words. Offer only to move a personal choice into its key line in the personal file
   (that diff first, then `remove-policy` with the moved line). A line that belongs to a different repo is listed and left
   alone, as is any line the person doesn't move.

## Common mistakes

| Mistake | Why it fails |
| --- | --- |
| Applying after a yes to "shall I continue?" | The yes must be to the change lines the person saw. |
| Asking "shall I apply this?" over a prose summary, or over output the person may not have expanded | Paste the change lines into the reply itself, verbatim, with the question. |
| Applying without the plan's `--fingerprint`, or with one from an earlier plan | `apply` refuses: the change the person approved must describe the file as it is now. |
| Dropping the `note:` line from a plan | It says the write will not take effect; only the person can act on that. |
| Editing `settings.json` or the policy file directly | It skips the backup, the atomic write and the re-parse. |
| Writing a threshold into settings | They are plugin options; a second copy drifts from the manifest default. Ask, and hand over the command |
| Filling in a default for an unanswered question | A standing authorisation nobody gave is one nobody can audit. |
| Reading `orch-prereqs` exit status | It exits 0 on purpose; the verdict is in its lines. |
| Deriving the personal file's path by hand | It is keyed by the chosen remote, so a worktree or a seat finds another file. Use `orch-profile-detect --personal-path`. |
| Drafting a second shared profile while one is in flight | Two profiles for one repo diverge. Say where it is in flight and offer the personal file only. |
| Putting a personal-only key (merge, billing, ...) in the shared draft | `write-profile` refuses it; it is one person's choice and belongs in the personal file. |
| Copying an unowned policy line into a shared draft | The line may name another repo or a person; list it in chat and let the person decide. |

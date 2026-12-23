---
name: orc-settings
description: Use when asked to stop permission prompts for the orchestrator plugin's commands or its records folder, to pre-allow the plugin's safe commands or a read-only Paradev list, after a plugin update adds commands, or when setup reaches its permissions step.
---

# Orchestrator settings

## Overview

On default permissions Claude Code asks before a session reads outside its working folder and before it runs a command
it has no allow rule for. Every seat reads the records folder and runs the plugin's commands, so a person is asked the
same things in every seat after every restart. This skill offers three groups, each with its own plan and its own yes:

1. the records folder, so sessions read it without asking;
2. the plugin's own everyday commands (not those that close or re-seat a session, run a program, point a project's next session at a file, change who holds the address, message another effort or answer a migration notice); some of them still write to the records folder or a session's own state, as the step says;
3. a fixed list of read-only Paradev CLI commands.

It writes no `ask` entry: Claude Code honours an ask entry even in a session that bypasses permissions, so one would
prompt the very sessions that chose not to be asked. A command that must keep asking is left off the allow lists
instead, which asks in every mode but bypass. A re-run removes the ask entries earlier versions wrote. While the
file holds a group's old ask entries, that group's plan only removes (those entries, and any rule the group dropped)
and adds nothing, whether the person removed some or all of its rules by hand or declined it; the session-start notice
counts only those removals then. Say so, and that a second run offers the group's missing rules.

It writes only the user `settings.json` of the session's config folder (`$CLAUDE_CONFIG_DIR/settings.json`, default
`~/.claude/settings.json`). A machine with two config folders runs it once in a session of each. It never sets a
permission mode, never writes `~/.claude.json`, never writes a project's settings and never allows a command that closes or re-seats a session, runs a
program, points a project's next session at a file, changes who holds the address, messages another effort or answers a migration notice: those keep asking. A repo that wants its own commands allowed commits them in its own
`.claude/settings.json`.

Run it alone (`/orc-settings`, or `/orch-settings`) whenever you like; setup runs it as one step. Every run asks again:
it cannot tell which permission mode a person runs in, and with permissions bypassed there is no prompt to end. A second
run with nothing new prints `no change` for each group.

A session-start notice says when to run it again: while a group the person accepted (one of its rules is in the file)
lacks rules the installed plugin lists, or holds one it dropped (an `ask` entry an earlier version wrote counts), every `startup` and `/clear` says so in one line and names this command, until the person runs it or answers no.
A no to that group here stops the notice for it (step 4), in this config folder only; it stays quiet when a later
release only adds rules, and comes back if a later release drops a rule the person still has. Seat sessions a roster row names by terminal or worktree are not told at their start; a brand-new seat that only its launch window matches may be told once.

## The rules for every write

Before the first write, Read the `orchestrator-setup` skill's file (`${CLAUDE_SKILL_DIR}/../orchestrator-setup/SKILL.md`), its
§ The rules for every write, and follow rules 1 to 5 and 7 by their bold lead words: **Plan, show, wait, apply**, **Never edit a file by hand**,
**Refusals are final**, **A managed settings file is reported, never edited**, **Never set a permission mode** and
**"No change" is a success**. Every write here is `orch-settings-merge`. A no, or silence, to one group is a complete
answer for that group and writes nothing; go on to the next group.

## The steps

Say first which file this edits (the resolved path), and that each group takes effect in sessions started afterwards.
Take the groups one at a time: plan, show, wait, apply, and only then plan the next. An apply rewrites the file, so a
plan made before it is refused as stale (exit 5) and the person would be asked again for the same lines.

Say also what no group can do: an unattended seat needs bypass or auto mode. These rules end the prompts for the
plugin's own everyday commands in an attended session, but a project's own commands (its tests and gates), a script
run (`bash <file>`) and a write outside the working folders and the records folder still ask (`docs/platform-notes.md` § Shell forms that
ask).
Bypass runs a seat with no stalls but is documented for isolated environments only, and auto mode has friction of its
own: name both, and point at `docs/guides/security-setup.md` § Permission modes for the trade-offs.

### 1. The records folder

Listing the records root in `permissions.additionalDirectories` ends the read prompt: a headless run on default
permissions read a listed folder without asking and was denied an unlisted one (`docs/platform-notes.md` § Additional
directories). A write there asks as a write in the working folder does, and an interactive session was not probed
separately. Say this, so the person knows what they are agreeing to; the key widens every future session's working
scope to that folder.

Say also what the key lets a write do, since it sits in the user `settings.json` and so reaches every session in every
project. In accept-edits mode a Write, an Edit, a shell redirect and `mkdir` into a listed folder run with no prompt
(`docs/platform-notes.md` § Shell forms that ask); auto mode was not probed. So a session in accept-edits mode
anywhere on the machine, one a prompt injection steers included, can create or rewrite any effort's records unasked; `rm`, `mv` and `sed` were not probed and may run unasked there too.
Name what the plugin does not check there:

- dispatches and continuations, which seats and resumed sessions are told to read and follow;
- roster rows, which the session-start hook and `orch-check-in` act on (a planted row can get a session watched at its
  start, and the pre-allowed `orch-check-in` then marks it);
- inbox items and `waiting/` entries, which the orchestrator is told to claim and act on and which drive the footer and a seat's marks;
- question and answer files, which the question hooks report into the orchestrator's session;
- the address file, whose `session:` line points an orchestrator's question hooks and footer at a folder, and whose
  `token:` line is a hash kept in that same file, so whoever rewrites it holds the address. An address naming a
  session does not mark it: only `orch-boot` marks an orchestrator.

A session started in `$HOME`, or in any folder that holds the records root, has the root inside its working folder
whether or not it is listed, so the same holds there without the key. On default permissions every such write asks;
with permissions bypassed nothing asks anyway.

Resolve the root: the `records-root` answer setup just collected, when setup runs this, else the `records-root` line in
the policy file, else `$HOME/orch-records`, as an absolute path (expand `$HOME`; never write a variable or `~`; symlinks
are not resolved, and whether a listed symlink covers its target was not probed). Then
`orch-settings-merge plan add-directory <root>`. It refuses `/`, `$HOME`, the config folder (`$CLAUDE_CONFIG_DIR` and
`~/.claude` both), any folder above them and any folder inside a config folder (exit 2), whichever way the path is spelled (as given, resolved, in
another letter case, or under `/System/Volumes/Data` on macOS): such a listing would let every session read all of it,
or the session transcripts and credentials in the config folder; report the refusal and ask for the records
folder itself. It knows no other sensitive folder (`~/.ssh`, a cloud tool's credentials folder), so before the yes,
say the path aloud and confirm it is the records folder and nothing else. It merges into an existing list and never replaces it. A plan that
prints `no change` means the root is already listed.

### 2. The plugin's commands

Say what this group allows and what keeps asking. Allowed, each as `Bash(orch-<command> *)` and `Bash(orc-<command> *)`:
`check-in`, `continuation-lint`, `mark`, `migrate list`, `pr-watch`, `prereqs`, `profile-detect`,
`roster show`, `roster check`, `roster find`, `skill-diff`, `inbox write`, `inbox list`, `inbox claim`, `inbox done`, `inbox waiting on`,
`inbox waiting off`, `inbox waiting list`, `inbox address get`, `inbox address find`, `inbox address rename`,
`inbox address wait-online`, `questions add`, `questions list`, `questions answer`, `questions acted`,
`questions notified`, `questions how`, `questions snippet`, `questions count`, `notify match`, `notify scope`,
`lane busy`, `lane wait`, `settings-merge plan`, `nx-lane busy`, `nx-lane wait`, `nx-lane names-nx`,
`own-workspace`, `session-alive` and `workspace-mark`. They keep asking: `close`,
`reseat`, `seat-reseat`, `lane run` and `nx-lane run` (they run whatever command follows `--`),
`settings-merge apply`, `cache-ttl` (a seat's cache setting, session transcripts it reads, and the prior-state
records and settings backups forget deletes),
`seat-mcp` (set, on and clear write a seat's settings file and its roster row; question prints what the owner is asked),
`boot`, `inbox token`, `inbox address set`, `questions withdraw`, `questions mode` and
`notify send` (they change who holds the address, withdraw a question, set the notification mode or message another
session), `questions hook-sync` and `inbox waiting hook-sync` (only hooks run them: they file and answer questions
or move a seat's waiting state for the session a payload on stdin names, and a command line can write that
payload), `nx-lane filter` (only the lane's own process check runs it, as its child), `roster locate` (it reads a
session state file in whatever folder its data-dir flag names; the own-workspace and close commands run it as their
child), `migrate keep` and
`migrate unkeep` (they end or bring back a session-start notice), `resume-pointer` (setting a pointer tells the next
session started by a /clear in that project to read a file and continue from it), `unmark` (it switches a session's
hooks off, the Paradev close guard included; the mark command's old remove flag is now bad input naming it), and every
roster verb that writes: `roster add`, `roster set`,
`roster me`, `roster launched`, `roster retire`, `roster purge`, `roster pr add`, `roster pr set` and
`roster pr remove` (a roster row is text that a session-start hook and a turn-end hook later act on).

Tell the person why it is shaped this way:

- The group means the everyday commands, not read-only ones: some write under the records folder (inbox write,
  questions answer, mark) and one sets a session's sidebar mark (workspace-mark).
- `boot` asks once per orchestrator start, a successor's included: it mints a token and goes online over whoever holds
  the address, and `--reopen` reopens a closed effort, so the prompt is where the person sees `--dir`, `--session` and
  `--reopen`. A session that waited for a hand-over's `reseating` could otherwise take the address with no prompt.
  Answer that prompt with a plain yes, never "don't ask again": that saves a rule which lets every later boot,
  `--reopen` included, run with no prompt. With permissions bypassed there is no prompt at all.
- `mark`, `inbox address rename` (and `boot`, at its prompt) refuse a `--session` naming another session than the one they run in
  (`$CLAUDE_CODE_SESSION_ID`; unsetting it takes a prefix the rule does not cover, so that asks). `inbox waiting on`
  and `off` act only for the session registered as the seat. `mark --dir <records> --from <seat>` registers a
  session only where the seat's row places it (its terminal, workspace, worktree or branch; a branch is a name, so
  any checkout of it counts), and takes a seat whose
  session still runs only from the row's terminal or workspace (a re-seat's successor). A row that names
  none of them takes any session but the address holder's, which then holds that seat's waiting state until the
  real seat runs `orch-mark --dir --from` once the taker has ended.
- `check-in`, `pr-watch`, `profile-detect` and `prereqs` call `gh`. A repository named by a roster row or `--repo`
  must be a plain `<owner>/<repo>` (no host), and check-in reads a head through `gh api`, which goes to gh's default
  host, not the folder's git remote (`docs/platform-notes.md` § gh reads);
  `profile-detect` asks `gh` only about github.com or a host gh already holds an account for.
- `roster` is allowed for its reads only (`show`, `check`, `find`). Every write asks, `me` included, because no rule
  allows it. The rule matches the text as typed, so the verb comes first with `--dir` after it
  (`orch-roster set --dir <records> <seat> key=value`); the older `orch-roster --dir <records> set` form matches no
  allow rule and asks too. A person who accepted the group earlier has either the whole-command `roster` rule or the
  ask entries for each write; this run removes both, and the session-start notice names this command until then. A
  whole-command `roster` rule kept in a settings file this run does not edit (a project's, or one saved at a prompt)
  still allows every write, and nothing here can see it. A close still asks, but it trusts the roster's rows.
- Some write or remove fixed-name files outside the working folders without the edit prompt, in the folder a flag names:
  `--data-dir` (pr-watch; mark and check-in only in the plugin's own data dir when they can find it, else they write
  but remove nothing in the folder named, `docs/reference.md` § Which sessions the hooks run in), `--state-dir` (pr-watch), `--dir` (check-in, inbox, questions, notify scope), and
  `continuation-lint --archive`, which appends a `-history.md` file beside the file it is given.
- `inbox write --file <path>` and `questions add --file <path>` copy a file into the records folder, which step 1 lets
  every session read without asking. They read only a regular file of the account's own, with one link, once symlinks
  are resolved, under the records root or in a `--dir` folder that lies under it or that a session went online in (its
  `ORCHESTRATOR` file carries a token), and never count `/`, `$HOME`, the config dir or a folder above one as either. So
  naming an ordinary project folder as `--dir` copies none of its files; `--file -` pipes in a report written elsewhere.
  What this does not honour: a deny or ask rule on one file or folder inside a records folder or under the records root
  (the copy has another name, which the rule does not match), and the same in a project that holds such an
  `ORCHESTRATOR` file, which a repo can ship and a session that may write there can create. The copy goes to the
  `inbox/` or `questions/` of the folder `--dir` names, whichever it is and whoever can read it.
- `skill-diff` prints the skills of two plugin folders it is given, and reads nothing through a symlink or a hard link,
  so a link planted in a version folder prints nothing from outside it, only a `skipped` line.
- `prereqs --profile` runs `claude mcp list`, which starts the MCP servers already approved for that folder to check
  them; a repo's `.mcp.json` server that was never approved is not started (`docs/platform-notes.md` § MCP list).
- A rule names the command as typed, so the `orc-` short name needs its own rule; both are written.
- A rule allows every argument of its command. A command chained after an allowed one (`&&`, `;`, `|`, `$(...)`)
  still asks on its own, so an allowed command cannot carry another one past the prompt
  (`docs/platform-notes.md` § Bash allow rules).
- A rule covers the plain call only. A call holding a `$?`, a `$(...)` or a `${...}` (such as
  `--data-dir "${CLAUDE_PLUGIN_DATA}"`, or a `$?` echoed after a command) still asks under a rule, as do `bash -c` and
  `bash <file>`; an unquoted `$HOME`, a quoted `"$VAR"` (in accept-edits) and a pipe to a read-only command (`| tail`) do not. A redirect
  to a file (`> gate.log 2>&1`) asked on default permissions; in accept-edits one into a working folder runs, and one
  into the records folder or any other folder outside them asks unless that folder is listed in step 1
  (`docs/platform-notes.md` § Shell forms that ask). Each was probed on a headless run; an interactive run was not.
- The commands of the `orchestrator-nx` and `orchestrator-paradev` presets are included whether or not those are
  installed: a rule for a command that is not there matches nothing.

Then `orch-settings-merge plan allow-rules plugin`. It adds the missing rules after the ones already there, keeps every
other entry, and counts a rule written `Bash(orch-inbox:*)` as present. When a plugin update has dropped a command from
the list, the same plan removes its old rule, even when the person wrote that exact rule by hand; say so before the yes when the
plan has `removed` lines.

### 3. The read-only Paradev list

Ask about this group on its own: it covers a tool outside the plugin. Allowed, for both names of the Paradev CLI,
`superset` and `paradev`: `workspaces list`, `terminals list`, `terminals read`, `panes list` and `snapshot`. None of
them writes a file. Not listed: `gh` (below), any git command (Claude Code already lets read-only git run in the
working folders, and a rule such as `git diff *` would also allow `git diff --output=<file>`, a write the built-in
check refuses).

Say plainly what these rules read: `terminals read` and `snapshot` read any terminal the Paradev account can see, on
any host, not only this effort's: whatever is on that screen, a secret included.

Say why no `gh` read is offered. Every `gh` call sends a request, to GitHub or to whatever host its arguments name
(`-R <host>/<owner>/<repo>`, a URL, `git@<host>:<owner>/<repo>`), and the command text goes with it, so an allowed read
could send what a session has read to a server of its choosing. A `*` in a rule matches any text, so no rule that takes
arguments admits `--repo <owner>/<repo>` and refuses the other-host forms (`docs/platform-notes.md` § gh reads and
other hosts). Earlier versions allowed ten `gh` reads and carved those forms out with ask entries; this run removes
both, so a raw `gh` read asks again outside bypass. The plugin's own `pr-watch` and `check-in`, allowed in step 2,
cover the usual reads and take a plain `<owner>/<repo>` only; the raw `gh` reads other skills show (`carrying-a-pr`
§ GitHub commands, a failed job's log among them) ask. Say before the yes that the plan's `removed` lines remove those
`gh` rules even where the person wrote one by hand; a no keeps them.

Then `orch-settings-merge plan allow-rules general`.

### 4. Record the answers, then report

For the plugin group and the Paradev group, record the answer so the session-start notice follows it
(`orch-migrate`, which keeps a record per group and per `settings.json` in the plugin's data folder):

- A **no** to a group: `orch-migrate keep allow-rules-plugin` or `orch-migrate keep allow-rules-general`. It writes the
  record whether or not the notice is showing now, because one rule of a group written by hand reads as having accepted
  it once a later release adds rules. Silence is not a no: write nothing.
- A **yes** that the apply carried out, or a plan that printed `no change`: `orch-migrate unkeep allow-rules-<group>`
  (`unkept` or `no keep record` are both fine). Never after a refused apply: nothing was written, and an earlier no
  stands.
- The commands print one line; relay it only when it is an error. A record that cannot be written (exit 2, for example
  an in-place plugin with no data folder) is one line to the person, and the group's answer stands: go on.
- `orch-migrate keep` and `unkeep` are not in the pre-allowed plugin group, so the person is asked to approve each
  call: say that it only records their answer.

Then the report.

Never read the settings file back for the report: it can hold an `env` token, and reading it puts every value in the
transcript. Show the person the change lines each group's `apply` printed (the entries added or removed under
`permissions.allow`, `permissions.ask` and `permissions.additionalDirectories`, never the values kept). Then one line
per group: what was added or removed (counts), the backup path, or `no change`, or `declined`. A plan prints two kinds
of `note:` line, each relayed verbatim before that group's question. One names a rule of the group that the user file's
`permissions.ask` or `permissions.deny` also lists exactly, which outranks the allow rule (a broader ask or deny pattern
is not checked). The other names an allow entry the run keeps, such as `Bash(orch-*)` or `Bash(gh pr view --repo *)`,
that lets a roster write or a `gh` read naming another host run with no prompt once the old ask entries are gone: tell
the person, before the yes, that it stays unless they remove it by hand. That note reads only the user file's allow
list: an ask or deny entry of the person's own that still stops the command is not looked at. An entry in a project's or
a local settings file is not checked by either note.

## Common mistakes

| Mistake | Why it fails |
| --- | --- |
| One question for all three groups | Each group is its own plan and its own yes; a yes to one is not a yes to another. |
| Adding `Bash(orch-*)` or a rule for a risky command to "save prompts" | A wildcard also allows `orch-close` and `orch-reseat`; those are meant to ask. |
| Writing a project's `.claude/settings.json` | This skill writes the user file only; a repo commits its own rules. |
| Editing `settings.json` by hand | It skips the backup, the atomic write and the re-parse. |

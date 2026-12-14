---
name: orc-settings
description: Use when asked to stop permission prompts for the orchestrator plugin's commands or its records folder, to pre-allow the plugin's safe commands or a read-only gh and Paradev list, after a plugin update adds commands, or when setup reaches its permissions step.
---

# Orchestrator settings

## Overview

On default permissions Claude Code asks before a session reads outside its working folder and before it runs a command
it has no allow rule for. Every seat reads the records folder and runs the plugin's commands, so a person is asked the
same things in every seat after every restart. This skill offers three groups, each with its own diff and its own yes:

1. the records folder, so sessions read it without asking;
2. the plugin's own everyday commands (not those that close or re-seat a session, run a program, point a project's next session at a file, change who holds the address, message another effort or answer a migration notice); some of them still write to the records folder or a session's own state, as the step says;
3. a fixed list of read-only `gh` and Paradev CLI commands, with `ask` entries for the `gh` calls that name another
   host.

It writes only the user `settings.json` of the session's config folder (`$CLAUDE_CONFIG_DIR/settings.json`, default
`~/.claude/settings.json`). A machine with two config folders runs it once in a session of each. It never sets a
permission mode, never writes `~/.claude.json`, never writes a project's settings and never allows a command that closes or re-seats a session, runs a
program, points a project's next session at a file, changes who holds the address, messages another effort or answers a migration notice: those keep asking. A repo that wants its own commands allowed commits them in its own
`.claude/settings.json`.

Run it alone (`/orc-settings`, or `/orch-settings`) whenever you like; setup runs it as one step. Every run asks again:
it cannot tell which permission mode a person runs in, and with permissions bypassed there is no prompt to end. A second
run with nothing new prints `no change` for each group.

A session-start notice says when to run it again: while a group the person accepted (one of its rules is in the file)
lacks rules the installed plugin lists (an `ask` entry it lacks counts, since it is a protection), or holds one it dropped, every `startup` and `/clear` says so in one line and names this command, until the person runs it or answers no.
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

### 1. The records folder

Listing the records root in `permissions.additionalDirectories` ends the read prompt: a headless run on default
permissions read a listed folder without asking and was denied an unlisted one (`docs/platform-notes.md` § Additional
directories). A write there asks as a write in the working folder does, and an interactive session was not probed
separately. Say this, so the person knows what they are agreeing to; the key widens every future session's working
scope to that folder.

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
`settings-merge apply`, `boot`, `inbox token`, `inbox address set`, `questions withdraw`, `questions mode` and
`notify send` (they change who holds the address, withdraw a question, set the notification mode or message another
session), `questions hook-sync` and `inbox waiting hook-sync` (only hooks run them: they file and answer questions
or move a seat's waiting state for the session a payload on stdin names, and a command line can write that
payload), `migrate keep` and `migrate unkeep` (they end or
bring back a session-start notice), `resume-pointer` (setting a pointer tells the next session started by a /clear
in that project to read a file and continue from it), `unmark` (it switches a session's hooks off, the Paradev close
guard included; the mark command's old remove flag is now bad input naming it), and every roster verb that writes: `roster add`, `roster set`,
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
- `roster` is allowed for its reads only (`show`, `check`, `find`). Every write asks, `me` included, and the group
  also writes an `ask` entry for each. The rule matches the text as typed, so the verb comes first with `--dir` after
  it (`orch-roster set --dir <records> <seat> key=value`); the older `orch-roster --dir <records> set` form
  matches no allow rule and has an `ask` entry of its own, so a whole-command rule kept in a settings file this run does not edit cannot allow it. A person who accepted the group before this change has the whole-command
  `roster` rule; this run removes it and adds the ask entries, and the session-start notice names this command until
  then. A close still asks, but it trusts the roster's rows.
- Some write fixed-name files outside the working folders without the edit prompt, in the folder a flag names:
  `--data-dir` (mark, check-in, pr-watch), `--state-dir` (pr-watch), `--dir` (check-in, inbox, questions, notify scope),
  and `continuation-lint --archive`, which appends a `-history.md` file beside the file it is given.
- `inbox write --file <path>` copies any file the account can read into the records folder's inbox, which step 1 lets
  every session read without asking, so a file a session would be asked about before reading can reach a folder it is
  not asked about, and the orchestrator's session reads it.
- `prereqs --profile` runs `claude mcp list`, which starts the MCP servers already approved for that folder to check
  them; a repo's `.mcp.json` server that was never approved is not started (`docs/platform-notes.md` § MCP list).
- A rule names the command as typed, so the `orc-` short name needs its own rule; both are written.
- A rule allows every argument of its command. A command chained after an allowed one (`&&`, `;`, `|`, `$(...)`)
  still asks on its own, so an allowed command cannot carry another one past the prompt
  (`docs/platform-notes.md` § Bash allow rules).
- A rule covers the plain call only. A call whose arguments hold a quoted `"${VAR}"` (such as
  `--data-dir "${CLAUDE_PLUGIN_DATA}"`) or that redirects output to a file (`> gate.log 2>&1`) still asks under a
  rule; an unquoted `$HOME` and a pipe to a read-only command (`| tail`) do not. This was probed on a headless run on
  default permissions; an interactive run was not.
- The commands of the `orchestrator-nx` and `orchestrator-paradev` presets are included whether or not those are
  installed: a rule for a command that is not there matches nothing.

Then `orch-settings-merge plan allow-rules plugin`. It adds the missing rules after the ones already there, keeps every
other entry, and counts a rule written `Bash(orch-inbox:*)` as present. When a plugin update has dropped a command from
the list, the same diff removes its old rule, even when the person wrote that exact rule by hand; say so before the yes when the
diff has `-` lines.

### 3. The read-only gh and Paradev list

Ask about this group on its own: it covers tools outside the plugin. Allowed: `gh pr view`, `gh pr list`,
`gh pr checks`, `gh pr diff`, `gh pr status`, `gh run view`, `gh run list`, `gh issue view`, `gh issue list` and
`gh repo view`; and for both names of the Paradev CLI, `superset` and `paradev`: `workspaces list`, `terminals list`,
`terminals read`, `panes list` and `snapshot`. None of them writes a file; `--web` opens a browser. Not listed:
`gh api` (it can write), `gh auth` (it can print the token) and any git command: Claude Code already lets read-only git
run in the working folders, and a rule such as `git diff *` would also allow `git diff --output=<file>`, a write the
built-in check refuses.

Say plainly that these rules reach the network. Every `gh` call here sends a request, to GitHub or to whatever host its
arguments name, and the command text (a repository name, a search) goes with it, so a session could send what it has
read to a server of its choosing without asking. The same diff therefore adds `permissions.ask` entries for each listed
`gh` command, and an ask entry outranks the allow rule: a call whose text holds two or more `/` anywhere
(`<host>/<owner>/<repo>`, a URL, also a jq `//`), an `@` followed by a `:` and a `/` (a `git@<host>:<owner>/<repo>`
address), a `$` or a backtick still asks. `--repo <owner>/<repo>` stays allowed. The ask entries also apply over any
broader `gh` rule the person already has, such as `Bash(gh *)`: for these ten commands those calls now ask where they
ran before. A repo whose own git remote names another host is not covered: `gh` reads the remote, not the command text
(`docs/platform-notes.md` § gh reads and other hosts), and a session allowed to write files could create a folder whose
git remote names another host, then run a listed read there. `terminals read` and `snapshot` read any terminal the Paradev account can see, on any host, not only this
effort's: whatever is on that screen, a secret included.

Then `orch-settings-merge plan allow-rules general`.

### 4. Record the answers, then report

For the plugin group and the gh and Paradev group, record the answer so the session-start notice follows it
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

Read the settings file back and show the person the lines this run added or removed under `permissions.allow` and
`permissions.ask`, and the `permissions.additionalDirectories` list. Then one line per group: what was added or removed (counts), the backup path,
or `no change`, or `declined`. A `note:` line from a plan (a rule that the user file's `permissions.ask` or `permissions.deny` also
lists exactly, which outranks the allow rule; a broader pattern such as `Bash(orch-*)`, or an entry in a project's
settings, is not checked) is relayed verbatim before that group's question.

## Common mistakes

| Mistake | Why it fails |
| --- | --- |
| One question for all three groups | Each group is its own diff and its own yes; a yes to one is not a yes to another. |
| Adding `Bash(orch-*)` or a rule for a risky command to "save prompts" | A wildcard also allows `orch-close` and `orch-reseat`; those are meant to ask. |
| Writing a project's `.claude/settings.json` | This skill writes the user file only; a repo commits its own rules. |
| Editing `settings.json` by hand | It skips the backup, the atomic write and the re-parse. |

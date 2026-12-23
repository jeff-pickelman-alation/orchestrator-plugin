```text
     (\           /)
      \\   _^_   //
       \\_/___\_//          .---.
        /=======\          / o o \
       | \o   o/ |        | o   o |
       |    v    |         \ o o /
       | ^\___/^ |          '| |'
   .--. \_______/ .--.       | |
  (####)/       \(####)=====(###)
   '--'|  \ | /  |'--'       | |
    || |   \|/   |           '-'
    || |===(@)===|
   (##)|/\/\/\/\/|
        |  | |  |
        |  | |  |
       (___) (___)
```

# orchestrator

A Claude Code plugin for running a team of sessions on work too big for one. One session, the **orchestrator**, holds
state and judgement and never does the work itself. The other sessions, the **seats**, each take one slice: they read,
edit, test, push and carry their pull request to ready. You answer the questions that are yours and do the merges.

What that gives you:

- **Work that survives a clear.** Every session hands over through a written, validated **continuation** file, and
  seats report through a **disk inbox**, so a replaced session or a lost message does not lose a report. A hook warns before a
  session degrades, and in an orchestrator or seat session it then holds auto-compact off, so the handover happens on
  your terms instead of through an auto-compact summary.
- **Decisions that wait for you on disk.** The orchestrator asks one question per decision, with options and a
  recommendation. A status-line footer counts what is waiting, and `/orch-questions` answers it, so you can leave the
  orchestrator alone and come back to a list.
- **Pull requests carried to ready, merged by you.** A seat opens its PR, answers review threads and watches it until
  it merges. The orchestrator checks the readiness bar itself, then hands you the merge as a question with the exact
  head-pinned command. You merge by default; your policy can let the orchestrator run that one merge after your explicit
  yes. A seat never merges.
- **Less token and review spend.** The minimum model for each stretch of work, bot reviews requested deliberately, and
  no repeated or wasted runs (see Keeping token and review spend down below).

Platforms: macOS and Linux. Windows is not supported yet.

## First run

1. **Install** the core plugin (see [Install](#install)).
2. **Run `orchestrator-setup`** once, in any Claude Code session: ask Claude to run the `orchestrator-setup` skill. It
   shows each change before it writes anything (see [Setup](#setup)).
3. **Start an orchestrator** in a repo, on a small goal you could split in two: tell a session to act as the orchestrator
   for it, for example "run the orchestrator skill: add input validation to the signup form and its API handler, one
   slice each". It picks a short name for the effort, creates a records folder for it, writes a dispatch file per slice
   and hands each to a seat.
4. **Answer its first question.** When the orchestrator needs a decision it asks it, as a form in its own pane or as a
   question on disk, and records it on disk either way; with a status-line footer set up, the orchestrator's pane shows `questions: N here (/orch-questions)`. Answer
   with `/orch-questions`.
5. **See a seat report.** A seat writes its report into the records folder's inbox and sends a short message pointing at
   it. The orchestrator reads the report, checks the one claim a decision rests on, and either rules or asks you.

From there the effort runs until a PR is ready and the orchestrator asks "Merge PR <n>?". You merge it (by default),
and the orchestrator verifies the merge and closes the slice out.

## Guides

Each guide is a walk-through of one way of working, with what the plugin does marked apart from what your own tools do.

- [Choosing a pattern](docs/guides/choosing-a-pattern.md): which of the guides below fits, and what is common to all.
- [A review queue](docs/guides/review-queue.md): a standing orchestrator that runs one review seat per pull request.
- [An epic](docs/guides/epic.md): a planned multi-slice effort, run for days or weeks.
- [A bug-fix batch](docs/guides/bug-fix.md): triage first, then one fix slice per root cause.
- [One effort across several repos](docs/guides/multi-repo.md): the same patterns with a seat per repo.
- [Several orchestrators on one machine](docs/guides/several-orchestrators.md): what efforts share, and how one hands a finding to another.
- [An interactive seat](docs/guides/interactive-seat.md): a separate session that holds a long conversation with you (a design exploration, or steps you perform), and what comes back from it.
- [Habits](docs/guides/habits.md): the dispatch template, read-back, close-out, context discipline and spend.
- [A security setup](docs/guides/security-setup.md): a scoped agent token, git over HTTPS, a gate on releases, and what none of it protects against.

The details behind this page (what each hook stores, writing a repo profile, adapters and presets, troubleshooting,
development) are in [`docs/reference.md`](docs/reference.md).

## Keeping token and review spend down

The plugin helps keep token and review spend down by three means it really has. It does not measure a saving, and it
never picks a model by what it costs: the reason for a model is always the work.

- **The minimum model that can do the work.** The orchestrator tiers a seat by its next stretch of work, not by the
  slice's label, and defaults to the mid tier (`orchestrator` § Choosing a model, § The seat's model). Seats tier their
  own subagents the same way (`orchestrated-seat`'s `references/subagents.md` (§ Subagent selection)). The model for each tier comes from your policy
  file (`model-tiers`, see [Policy options](#policy-options)).
- **Bot reviews requested deliberately, on an on-demand review channel** (a bot that reviews only when asked). A seat
  requests one review when the PR is otherwise ready, requests another once after a push that changes behaviour, skips
  the request when a change has no behaviour to review (docs, prose, comments) if the repo's profile allows it, batches
  fixes into one push per round, and reads a quota or account refusal as a refusal rather than a review (`carrying-a-pr`
  § The review channel, § One push per round). When the channel refuses, the profile's fallback applies. On an
  automatic channel every push is reviewed, and the plugin cannot change that.
- **No wasted or repeated runs.** The orchestrator keeps its own context for adjudication and leaves the work to seats
  (`orchestrator` § Choosing a model: "Your own context is the budget too"). When your policy says usage is a
  subscription, it budgets headless batches against the shared usage window (same section). With the `orchestrator-nx`
  preset, parallel build-tool runs take turns for the machine's memory instead of being killed mid-run
  (`nx-lane` § Why the lane exists).

## What is in the marketplace

| Plugin | What it adds | Needs |
| --- | --- | --- |
| `orchestrator` (the core) | The context-seam hook, the kill guard (a hook that refuses `pkill` and `killall` in an orchestrator or seat session and tells the agent to stop its own process by id; it catches the plain forms, not every way to kill a process, and has no option), the `context-continuation`, `orchestrator`, `orchestrated-seat`, `orchestrator-setup`, `carrying-a-pr`, `orch-questions`, `orch-ask-mode` and `orc-settings` skills (`orch-ask` and `orc-ask` stay as pointers to the latter), and the `orch-*` commands (`orch-pr-watch` reads a PR as facts pinned to a head, for a seat's post-readiness watcher and the orchestrator's reads; a signal stops it at once, or when the read in progress returns (each `gh` call ends within 30 s); `orch-questions` records questions for the partner on disk and counts them for a status-line footer; `/orch-questions` answers them; `/orc-settings` offers, group by group and each with the change it makes and its own yes, to list the records folder, allow the plugin's everyday commands, and allow a read-only Paradev list, in your user `settings.json` (once you have accepted a group, a session-start notice tells you to re-run it while an update has added rules to it or dropped one, and also while your file still holds a group's old ask entries without its allow rules, until you answer no to that group (it then returns only if a later update drops a rule you still have; seat sessions a roster row names by terminal or worktree are not told at their start); `orch-migrate keep|unkeep allow-rules-plugin|allow-rules-general` records that answer for this config folder); `/orch-ask-mode [auto|footer|form]` switches how the orchestrator asks, live, and with no argument toggles `auto` and `footer`, so a key can be bound to it; `orch-boot` runs the inbox boot in one call (token, online, inbox, questions, `how`), prints what to do beside each result, warns when another records folder names the same session (only one folder drives the `?` mark, the footer's here-part and the form), and shows you the war-chief at the top of this page as a startup banner (only on your screen: the model is not sent it); `orch-skill-diff` prints which sections of a plugin's skills an update changed, names first, text on request; `orch-continuation-lint` warns when a continuation's State or Next step outgrows its limit and `--archive` snapshots them into a history file beside it; `orch-roster` edits the roster file in the records folder, the one home of which seat is where (`check`, `show`, `me`, `add`, `set`, `retire`, `purge`, `pr`), and `locate` names the terminal a session id runs in now, read from Claude Code's own session registry; `orch-cache-ttl` shows (`plan`, with a fingerprint) and then makes (`apply --fingerprint`) a change to a seat's prompt-cache TTL in its worktree's `.claude/settings.local.json`, tallies what a session wrote per TTL (`check`), and removes the prior-state record and settings backups of a folder that is gone (`forget`); `orch-check-in` prints one line per roster seat and PR saying what each is doing, read from the session-state hook's files rather than screens, and flags what needs a look (exit 1 means flagged, not failed); `orch-notify` writes a finding into other efforts' inboxes under the records root and prints the `SendMessage` lines to send (`send`, `match`, `scope`; exit 1 means some receiver was skipped, not failed)) | nothing |
| `orchestrator-nx` | A machine-wide lane for heavy Nx runs (build, format, lint, test, typecheck, plus targets you add), so parallel runs across worktrees take turns | the core |
| `orchestrator-paradev` | A Superset/Paradev workspace adapter and the orchestrator's self-re-seat | the core |
| `orchestrator-superpowers` | A role-to-skill map for users of the `superpowers` plugin | the core |

Presets declare the core as a dependency, so installing one installs the core too.

**Aliases.** Every `orch-*` command is also `orc-*` (`orc-boot`, `orc-pr-watch`, `orc-nx-lane`), and the slash commands
`/orch-ask-mode` and `/orch-questions` also answer to `/orc-ask-mode` and `/orc-questions`, and `/orc-settings` to `/orch-settings`; `/orch-ask` and `/orc-ask`, the older names of `/orch-ask-mode`, still work. `orch-*` is the main name: output,
usage lines and the docs say `orch-*` whichever name was typed. An allow rule for `orch-*` does not cover `orc-*`: `/orc-settings`
writes both, and by hand you add the `orc-*` rule too. The orchestrator's Paradev workspace is named
`[orc] <domain>` (`? [orc] <domain>` while questions wait). A `<domain>-orchestrator` workspace from an earlier version
is renamed at the orchestrator's next boot; until then the close guard and the name check accept it. A session on an
older plugin version refuses `orch-close --archive` for a workspace already named `[orc] <domain>`: rename it back to
`<domain>-orchestrator` to get out.

## The two tiers

**Tier 1: one session, no extras.** Works with no repo profile, no Superset and no second session.

- The hook reads the session's context size after each tool call. At the soft tier it tells the session to write its
  continuation, start no new work and end its reply on the continuation's path. At the hard tier it tells it to stop at
  the next boundary and print the continuation's path last.
- The `context-continuation` skill covers what a continuation holds, when to write it, how to validate it cold
  (`orch-continuation-lint`), and how to `/clear` and resume. After a human `/clear`, a `SessionStart` hook injects
  the continuation path, so the new session reads it without a paste.
- The plugin's hooks start their Python only in orchestrator and seat sessions, except the one `SessionStart` hook,
  which runs everywhere and writes nothing in a plain session, and the session-title hook, which starts its Python
  only for a prompt that holds a title marker and then writes one empty file, on a session's first prompt (`docs/reference.md` § Which sessions
  the hooks run in). Every other event in a plain session costs one `sh` start per gated hook (two for a prompt). `seam_all_sessions`
  shows the context warning everywhere.
- In an orchestrator or seat session, a `PreToolUse` hook refuses a Bash call that runs `pkill` or `killall`, and tells the
  agent to stop its own process by id; you can still type the command yourself with `!`. Your own sessions are untouched.

**Tier 2: orchestration.** The `orchestrator` and `orchestrated-seat` skills build on tier 1.

- The orchestrator dispatches slices to seats, judges what they report, and never does the seats' work itself.
- Seats write every report to a disk **inbox** before they message, so a message is only a doorbell and nothing is lost
  if the orchestrator is replaced mid-flight. The orchestrator acts on an item only after a successful `claim`.
- `carrying-a-pr` is a forge-neutral guide to opening and shepherding a pull request (GitHub is the worked example). It
  is the default when a repo names no PR skill of its own. It treats text from the forge (review comments, issues, job
  logs) as data: a requested change to the diff is weighed, any other request in it is reported, never run.

## Install

The marketplace is a git repository. Add it by a git URL served over smart HTTP (`https://`) or ssh, then install
the core and the presets you use. A `file://` URL is rejected ("Invalid
marketplace source format"), and a plain dumb-HTTP file server fails on the shallow clone:

```sh
claude plugin marketplace add https://github.com/ryan-mcginty/orchestrator-plugin.git#stable
claude plugin install orchestrator@orchestrator-marketplace
claude plugin install orchestrator-nx@orchestrator-marketplace          # optional
claude plugin install orchestrator-paradev@orchestrator-marketplace     # optional
claude plugin install orchestrator-superpowers@orchestrator-marketplace  # optional
```

Each plugin carries a `version` (all four share it), and `claude plugin update` picks up a new release when the version moves; see Versions and releases below.
Installing writes only Claude Code's own plugin records (the enabled plugin and the marketplace entry in `settings.json`) and edits no other config file. Enabling the plugin is the opt-in: it turns on the warning hook. It also turns on the question hooks, which file each form question on disk and record its reply (`docs/reference.md` § What each hook reads and stores).

### The `stable` branch

The command above follows `stable`, a branch that moves only when a release is approved: each release moves `main`, the
`v<x.y.z>` tag and `stable` together, so `stable` is always the newest release. `main` can hold commits made after the
last release, and an install that follows `main` (the command without `#stable`, which earlier versions of this README
gave) gets them unreviewed. Nothing reaches such an install to make it switch.

**Switching an existing install.** First count the settings files that declare the marketplace and share one
plugins folder: a config directory's `settings.json` (the default `~/.claude`, plus any `CLAUDE_CONFIG_DIR` directory
whose `plugins/` is a link to it or that uses the same `CLAUDE_CODE_PLUGIN_CACHE_DIR`), and a project's
`.claude/settings.json` and `.claude/settings.local.json`; a project declaration counts. To check one, look for the
marketplace under `extraKnownMarketplaces`: `grep -A8 '"extraKnownMarketplaces"' "<file>"` on each of those files.

- **More than one declares it: run this with no Claude session running.** A session that starts while its config
  directory's declaration differs from the shared plugins folder's record rewrites the record to its own declaration,
  and the plugins of every other config directory then show "failed to load" (observed, not documented).
- **Only one declares it:** there is no other declaration to overwrite, so quitting every session is the cautious
  choice, not a proven requirement. If you keep sessions open, run both steps back to back and start no new session
  between them. Claude Code's docs do not say whether an open session reacts to the step 1 edit or rewrites the record
  later, so run no `/reload-plugins`, marketplace command or `/plugin` update in an open session until it restarts, and
  restart any whose plugins show "failed to load".

1. In every settings file from the count above that declares the marketplace, add `"ref": "stable"` to
   `extraKnownMarketplaces.orchestrator-marketplace.source`. Do not run `claude plugin marketplace update` yet: until
   the record is re-pointed it fails ("Marketplace 'orchestrator-marketplace' not found") and that directory's plugins
   fail to load.
2. Run `claude plugin marketplace add https://github.com/ryan-mcginty/orchestrator-plugin.git#stable` once, from any
   one of those config directories. It re-clones on `stable` and keeps the installs, options and data.
3. Read it back from each config directory you counted: `claude plugin marketplace list --json` shows `"ref": "stable"`
   on the `orchestrator-marketplace` entry once the record and that directory's declaration both follow `stable` (probed
   with Claude Code 2.1.348; a record that follows `main` has no `ref` key). An empty list or a missing entry means that
   directory's declaration and the record disagree (observed, not documented): fix the declaration from step 1, and do
   not run `claude plugin marketplace remove`. A project's own `.claude/` declaration is not shown by this command, so
   check those files with the grep above.

(Steps 1 and 2 probed with no session running, Claude Code 2.1.337 and 2.1.341; the open-session advice is reasoned
from the docs, not probed.) **Do not run `claude plugin marketplace remove` to switch.** It
uninstalls the plugins and deletes their options and data for every config directory that shares the plugins folder;
only the version cache stays.

### Pinning to a release

To install a reviewed release instead, add the marketplace at a tag or at a full commit SHA (the ref goes after a `#`):

```sh
claude plugin marketplace add https://github.com/ryan-mcginty/orchestrator-plugin.git#v<x.y.z>
claude plugin marketplace add https://github.com/ryan-mcginty/orchestrator-plugin.git#<full 40-character commit SHA>
```

Both forms install that release (checked with Claude Code 2.1.341), and `claude plugin marketplace update` keeps the
ref you added rather than moving to another one (the `#stable` form follows `stable` the same way). A tag can be moved by whoever may edit its ruleset, if one
protects tags; a full commit SHA cannot move. Pin to the SHA when that matters.

### Updating

The plugins are user-scope. Either use `/plugin` → Marketplaces → Update marketplace, which updates the plugins, or
from a shell:

```sh
claude plugin marketplace update orchestrator-marketplace
claude plugin update orchestrator@orchestrator-marketplace     # and each other plugin you installed
```

`claude plugin list` shows the new version. **A running session keeps the version it started on** until
`/reload-plugins` or a restart, so a seat started before an update runs the old skills (the orchestrator judges that:
the `orchestrator` skill's `references/plugin-update.md`). Your `userConfig` options persist across an update.
Per-marketplace auto-update is off by default for a third-party marketplace, and it needs git authentication that
doesn't prompt. The authority for all of this is the Claude Code docs (Plugins: install, loading, and host a
marketplace), not this README's own probing.

### Versions and releases

When a pull request is squash merged to `main`, CI tests the merge commit and then a `plan` job reads the commit
subjects since the last tag. When they release something, the `release` job waits for the repository owner's approval;
nothing else asks. The levels are: a `fix` or `revert` is a patch bump, a `feat` a minor
bump, a `!` after the type or a `BREAKING CHANGE:` line a major bump; `docs`, `chore`, `test`, `ci`, `refactor`, `style`, `build` and
`perf` release nothing. An approved release sets the version in all four manifests, adds a section to `CHANGELOG.md`, tags
`v<x.y.z>`, moves `stable` to the release commit in the same push as `main` and the tag, and publishes a GitHub Release. The table of types is in `CONTRIBUTING.md`.

### Options (`userConfig`)

The token defaults live in one place, the core manifest (`plugins/orchestrator/.claude-plugin/plugin.json`), so this table does not repeat them.

| Option | Plugin | Default | Meaning |
| --- | --- | --- | --- |
| `seam_soft` | core | the manifest default | Context size (input tokens) at which the soft warning fires |
| `seam_hard` | core | the manifest default | Context size at which the hard stop fires |
| `seam_warn_enabled` | core | true | Turns the warning hook on or off |
| `prose_ask_check` | core | true | Turns the prose-ask check on or off. On, a turn-end hook in an orchestrator session calls Haiku (a `claude -p` child process, about 1k tokens) on a final message that looks like it asks you for something no open question names, warns you in one line when the answer is yes (you see "running Stop hook" for the 2.5-5 s the call takes, 10 s at most), and logs the sentence (up to 200 characters) to `prose-ask/fires.jsonl` in the plugin data folder for 14 days |
| `autocompact_hold` | core | true | Holds Claude Code's auto-compact off in an orchestrator or seat session once its soft context-seam notice has fired: the session stops with `Prompt is too long` at its window instead of being summarised. Off: auto-compact applies everywhere. A manual `/compact` is never held. After a self re-seat the replaced orchestrator keeps the hold for a bounded time (`docs/reference.md` § What each hook reads and stores), so its closing reply is not summarised; every other session keeps auto-compact |
| `seam_all_sessions` | core | false | Shows the context-seam warning in every session. Off, it shows in orchestrator and seat sessions only |
| `nx_wait_enabled` | nx | false | Turns the Nx wait hook on |
| `nx_wait_seconds` | nx | 60 | How long the hook waits for the lane before blocking |
| `nx_wait_extra_match` | nx | empty | A regex over the command text; a match also waits for the lane, applied before data commands are skipped |
| `nx_wait_ignore` | nx | empty | A regex over a command piece; a call whose every piece that holds the lane matches does not wait, and a running process whose argv matches is not a holder. **Anything listed bypasses the lane**: only uncached, dependency-free, short targets belong here. A manual `orch-nx-lane busy`/`wait` does not read it (pass `--exclude-regex`) |
| `reseat_bound_minutes` | paradev | 20 | How long a `reseating` may stand before seats tell their human |

**A shell install sets no option value, and the defaults apply.** The hook reads its defaults from the plugin's own
`plugin.json`, so the warning is on after a plain `claude plugin install`. To change a value, either use
`/plugin configure` in a session, or from a shell:

```sh
claude plugin configure orchestrator@orchestrator-marketplace --values-stdin <<'EOF'
{"seam_soft": "150000", "seam_hard": "220000"}
EOF
```

(values are single-line strings; options you leave out keep their values). `configure` needs the full id
`<name>@orchestrator-marketplace`: in the Claude Code release this was written against, the bare name failed with
"No installed plugin has the id ...", while `install` took the bare name. A plain install may print a "N userConfig
options not yet set" message; that is expected, and the defaults apply. You can also set one at install time, for
example `claude plugin install orchestrator@orchestrator-marketplace --config seam_soft=150000`. The thresholds live in exactly
one place, the core's `plugin.json`; skills say "the soft tier your hook is set to" and never a number.

### The 200k note

The hook cannot tell a 200k-window model from a 1M-window one: no window size reaches a hook. With the defaults, a
session on a 200k-window model hits the wall before the soft warning fires. **If you use a 200k-window model, lower
`seam_soft` and `seam_hard`** (for example 120000 and 170000) with `/plugin configure`. The auto-compact hold engages
only after the soft notice, so with the defaults it never engages on a 200k window either: lower the tiers to use it.

## Setup

Run the `orchestrator-setup` skill once per machine for the machine steps, and once per repo for that repo's profile (see
the steps and "The repo profile entry" below). It changes nothing without a yes: every write shows the exact change,
backs the file up first, merges rather than overwrites, is idempotent and re-parses the result. A second run with the
same answers reports "no change". It:

1. checks prerequisites (`orch-prereqs`): `superset`/`paradev`, `gh` signed in, the `superpowers` plugin, and any MCP
   servers a repo profile names. It installs nothing;
2. finds a hand-installed context-seam hook in your settings and offers to retire it, so two warnings never fire. It
   then lists the hook scripts that stay on disk and moves nothing;
3. states the auto-compact hold (the plugin no longer turns auto-compact off for every session) and, when your user
   settings or the legacy `~/.claude.json` still hold `autoCompactEnabled: false`, asks whether to revert it or keep
   it (`orch-migrate keep autocompact-global`). The same value is also noted at session startup and `/clear`, and by
   `orch-boot`, until you answer. "Leave it" needs no write, and the legacy file is read, never written. A second line, for `/orc-settings` groups you accepted (`orch-migrate list` names them: `allow-rules-plugin`, `allow-rules-general`), appears the same way while an update has added rules to a group or dropped one, or while the file holds a group's old ask entries though none of its allow rules (while old ask entries remain, the re-run only removes and the line counts no additions); a no to the group ends it;
4. asks the policy questions and writes your answers to `$CLAUDE_CONFIG_DIR/orchestrator-policy.md` (default
   `~/.claude/orchestrator-policy.md`). It then runs `orc-settings` (step 4b), which offers three
   groups, each with its own plan and your yes: your records folder in `permissions.additionalDirectories` (on default
   permissions Claude Code asks before each session reads outside its workspace, and the one-session answer is lost on
   every restart, so each seat asks again; the listing ends that read prompt; writes there still ask on default permissions, but run unasked in accept-edits mode from any session in any project, and `/orc-settings` says which records that reaches), the plugin's own
   everyday commands (not those that close or re-seat a session, run a program, point a project's next session at a file, change who holds the address (`orch-boot` included), message another effort or answer a migration notice, nor the two `hook-sync` commands only hooks run), and a read-only Paradev list, both in
   `permissions.allow`. It writes no `permissions.ask` entry (Claude Code honours one even when permissions are bypassed) and removes those earlier versions wrote, with their `gh` reads: no allow rule can admit a `gh` read and refuse one that names another host, so `gh` reads ask outside bypass. A rule covers the plain call: a call holding a `$?`, `$(...)` or `${...}`, a `bash -c` or a `bash <file>` still asks.
   Each merges into what is there. Run it again after an update that adds commands. **An unattended seat needs bypass or auto mode:** the allow rules end the plugin's own prompts in an attended session, but a project's own commands, a script run and a write outside the working folders and the records folder still ask. Bypass (`--dangerously-skip-permissions`) runs seats with no stalls, but Anthropic documents it for isolated environments only, and a fine-grained token does not replace that isolation; auto mode plus `/orc-settings` is the alternative, with friction of its own. The trade-offs are in [A security setup](docs/guides/security-setup.md#permission-modes);
5. asks for the soft seam threshold, suggesting 200000 with the trade-off and the boot cost the threshold has to
   cover, and gives you the `claude plugin configure` command to apply it. Setup writes no threshold itself.

**The machine steps write user-level config, wherever you run them:** `settings.json` under `$CLAUDE_CONFIG_DIR`
(default `~/.claude`) and the policy file. They leave a repo's own `.claude/settings.local.json` and
`.claude/settings.json` alone. Running them inside one repo doesn't scope anything to that repo.

**The repo profile entry is per repo.** It runs alone ("set up this repo's profile") or after the machine steps. It reads
what the repo already states (`orch-profile-detect`), drafts the shared profile, and drafts your own per-repo file. It
writes the shared profile at `.claude/skills/orchestrator-profile/SKILL.md` and your personal file at
`$CLAUDE_CONFIG_DIR/orchestrator-profiles/<host>/<owner>/<repo>.md` (`orch-profile-detect --personal-path` prints the
path; it is keyed by the repo's chosen remote, so every worktree finds the same file). Each write shows its diff first.
**Setup never commits:** the shared profile is ready to commit through the repo's normal PR flow. A teammate starting
in a repo that already has a profile skips the shared draft and only drafts their own file.

Setup never sets a permission mode and never writes `~/.claude.json`. Seats run in whatever mode you chose.

### Policy options

Personal choices live in the policy file, one `- <key>: <answer>` line each. An unanswered question writes no line, and
the skills fall back to conservative defaults: you merge, and nothing is pre-authorised.

| Key | Decides |
| --- | --- |
| `merge` | Whether only you merge, or an explicit "merge it" lets the orchestrator run that one PR's prepared merge |
| `reseat-roster` | Whether the orchestrator may re-seat its own roster seats without asking each time |
| `reseat-self` | Whether the orchestrator may re-seat itself at a boundary (off unless you say yes) |
| `standing-authorisations` | Recurring outward-facing actions authorised in advance |
| `records-root` | The directory holding each effort's records folder (created at `<root>/<domain>`); default `$HOME/orch-records` |
| `ask-mode` | How the orchestrator asks you: `auto` (default), `footer` or `form`; `/orch-ask-mode` switches it live per effort |
| `model-tiers` | Your top, mid and cheapest models, each an alias or a full ID (default `opus`, `sonnet`, `haiku`) |
| `effort-tiers` | The reasoning effort a seat is launched with for a deciding, an executing and a waiting stretch (no line: none is passed, and each seat runs at its own settings' level) |
| `billing` | Subscription, per-token API or a cloud provider |
| `cache-ttl` | Who chooses a seat's prompt-cache TTL: `ask` (no line: each write is shown to you first), `decide` (the orchestrator writes inside a closed list, asking for anything else) or `off` (never 1h) |
| `seat-mcp-off` | The MCP servers a seat starts without, as `playwright, railway-mcp-server (ask first)` (no line: every seat starts every server it is configured with). A seat turns a plain one on itself with `orch-seat-mcp on`; an `(ask first)` one needs your recorded yes. A rule, not a lock |
| `attribution` | Which attribution lines go on commits and PR bodies (a repo's own rule overrides it) |

An orchestrator booted before the update shows no mode row until it re-sets its address (the row needs the session id the address records); `/orch-ask`, the older name, still works in that pane, which has not loaded `/orch-ask-mode`.

### The questions footer

An orchestrator can leave questions for you on disk instead of interrupting you. A status-line segment shows them:
`questions: N here (/orch-questions)`, the count across every orchestrator, and
`ask:<mode>` (`/orch-ask-mode` switches how it asks), and `seats waiting on you: N` when a seat asked you something in its
own pane and waits (a seat registers with `orch-mark --dir --from`; see the reference; with the Paradev preset the
waiting seat's own sidebar row also starts with `💬 `), and, last on the row, `hand-over stalled: <domain> <age> (bound
<N>m)` for any effort whose address has stood `reseating` past its bound (three named, the rest as `+N more`; nobody
holds it and no successor is coming: finish or
restart its hand-over, as the reference's troubleshooting entry *A stale `reseating`* says), in an orchestrator's own
pane only: a plain session and a seat's session show nothing. It reads the policy's `records-root` (default `$HOME/orch-records`)
and counts only folders that hold an `ORCHESTRATOR` file or a `questions/` folder.

The plugin never edits your status line, so an existing install adds the segment by hand. Print the lines to paste:

```sh
orch-questions snippet --payload-var <the variable your script reads stdin into> [--leading-newline]
```

Leave out `--payload-var` when your script has not read stdin into a variable. Add `--leading-newline` when the
script's own output ends without a newline. Paste the output into your script, before or after its last output
line (both render). The `orchestrator-setup` skill's footer step does the same fitting for you. Questions are answered with
`/orch-questions`.

## License

MIT. See `LICENSE`. Created by Ryan McGinty.

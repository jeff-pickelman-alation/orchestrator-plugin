# Design: a generic orchestrator plugin for Claude Code

Status: the design as built; the sections below record what was decided and why.

## Intent and the why

Long tasks outgrow one context window. Without a discipline, a session either lets auto-compact summarise it, losing
detail silently, or degrades as it fills. A pair of hand-tuned skills (`orchestrator`, `orchestrated-seat`) plus a
context-warning hook solved this on one repo:
- one session holds state and judgement, and worker sessions ("seats") do the heavy reading and editing;
- a hook warns before a session degrades;
- work hands over through a written, validated continuation file instead of a compacted summary.

Those skills are now tangled with one repo's tools, bots and one person's policies. This project extracts the generic
discipline into a plugin that anyone can install, while each repo and each person supplies its own specifics.

**Who:** anyone running Claude Code on long tasks: one person on several machines, a team, or a stranger who installs
it from the public marketplace.

**Success:** a new user installs the plugin, runs setup, and gets value from the single-session tier the same day with
no Superset and no second terminal. A repo with hand-tuned skills can move over to core + profile without losing
anything the hand-tuned version did.

## Goals

1. **Tier 1, single-session context hygiene, works standalone.**
   - A context-warning hook with a soft and a hard tier.
   - A skill teaching the continuation discipline: what goes in, when to write it, how to validate it, how to
     `/clear` and resume.
2. **Tier 2, orchestration.** The `orchestrator` and `orchestrated-seat` skills, generic, built on tier 1, plus the
   `carrying-a-pr` skill: forge-neutral PR shepherding with GitHub as the worked example, the default when a repo
   names no PR skill of its own.
3. **A workspace adapter layer:**
   - Superset/Paradev: create, re-seat, panes, archive.
   - Plain git worktrees plus a human-run `/clear` as the fallback.
4. **A repo profile mechanism:** an `orchestrator-profile` skill a repo commits in its own `.claude/skills/`.
5. **A personal policy file**, written per machine by setup and never shipped.
6. **An `orchestrator-setup` skill** that writes the personal policy and retires a hand-installed hook, with consent at every write. The hook itself ships in the plugin (below).
7. **Orchestrator auto-re-seat (in v1).** The orchestrator replaces itself at a boundary without a human
   `/clear`. The design notes are in `docs/auto-reseat-notes.md`. In brief:
   - **Disk inbox:** seats write every report to disk before messaging. Acting on an item moves it to `done/`, and
     the continuation is written after the last move.
   - **Address file:** holds the session name and a state, `online`, `reseating` or `closed` (the effort is over:
     seats report to the partner instead). Seats read it before every send, retry once on failure, and otherwise
     leave the item in the inbox.
   - **Seats under `reseating`:** they don't wait on reports. A blocking question goes to the inbox and the seat waits
     idle.
   - **The old session:** writes `reseating`, stops acting, launches its successor, reads back the banner, then
     closes.
   - **The successor:** writes its name and `online`, then processes `inbox/`.
   - **Gate:** no in-process subagent or background task running, and no question pending with the partner.

   Gaps the build must close:
   - a forced path at the hard tier when no boundary arrives;
   - split-brain;
   - a bound after which a standing `reseating` escalates to the human;
   - the orchestrator's continuation has no validator: at least a cold self-re-read checklist.

   Probe first whether a send to a closed session errors or drops silently, and how successor session names are
   assigned. Both are untested.

   The adapter matters: self-re-seat needs a backend that can launch a session (Superset). Without one, the
   fallback is the human `/clear`, with the continuation path printed last. A SessionStart(`clear`) hook that
   injects the continuation path is the candidate for that fallback. The builder decides, with a reason.

   Self-re-seat is a standing authorisation, so it is a policy option that setup asks about, never on by default.
8. **A README and a reference page (`docs/reference.md`)** covering what it is, the two tiers, install from the marketplace, setup, writing a repo profile,
   policy options, the adapters, and troubleshooting.

## Non-goals

- Replacing a person's existing hand-tuned skills, or migrating a repo for them. The plugin installs alongside them
  and the person decides when to migrate.

## Anti-goals (a failure even if it works)

- **Silently editing `settings.json` or any other config.** Installing the plugin changes nothing on its own. Every
  write shows the exact change and waits for a yes. Writes back up first, merge rather than overwrite, are
  idempotent, and validate the JSON afterwards.
- **Turning on bypass permissions, or any permission mode.** The plugin never does this. The Superset adapter
  states that seats run in whatever mode the person chose and leaves that to them.
- **Leaking anything private to a person**: email, home paths, repo or org names other than this repo's own, ticket
  keys, PR numbers, dollar figures, person-and-date stamps ("<name>, <date>"), or personal rules ("only X merges").
  These belong in the policy file or in a repo profile, never in the plugin. The two things the tree does name are this
  repo's own public URL and handle, and the author's name as author only (the license holder, the plugin and
  marketplace manifests, the README credit).

## Layers (decided)

| Layer | Holds | Lives in |
| --- | --- | --- |
| Core | Tier 1 context discipline; roles and the boundary, dispatch, seat model choice, seams and retirement, continuations and the ledger, the question form, adjudication, positive controls | The plugin |
| Workspace adapter | Seat lifecycle commands. Plain worktrees + `/clear` in the core; Superset/Paradev in a preset | Core and preset plugin |
| Presets | Tool-specific, repo-independent material (Nx lane, Paradev adapter, superpowers skill map) | Add-on plugins in the same marketplace |
| Repo profile (`orchestrator-profile` skill) | Role-to-skill map (review, PR, address-reviews, verify, create-library, debug), the readiness bar (which bots, thread rule), review channel, plan contracts, shared-resource rules **as scripts**, PR title and tracker rules | Each repo's `.claude/skills/`, committed |
| Personal policy | Merge authority, standing authorisations, model tiers, effort tiers, billing type, who chooses a seat's cache TTL and which MCP servers a seat starts without, co-author lines (thresholds are `userConfig`) | `~/.claude/`, written by setup |
| Per-repo personal file | One person's overrides for one repo: defaults they change, per-repo personal keys, local skill paths. Precedence: shared profile, then personal policy, then this file, the last one winning; a personal line never overrides a shared `Rule` | `$CLAUDE_CONFIG_DIR/orchestrator-profiles/<host>/<owner>/<repo>.md`, written by setup |

**Placement rule:** a sentence true in any repo goes in the core. One that names a tool, bot, channel or skill goes in
the profile. One that is a choice one person made goes in the policy. A forge's own reviewer bot is a forge fact, not
one repo's bot, so it sits in the core's forge-labelled part (`carrying-a-pr` § GitHub commands).

**Presets: add-on plugins in the same marketplace.** Some material is tool-specific but not
repo-specific, so it sits between core and profile. The placement rule is three-way:
- true in any repo → **core**;
- names a tool many repos share → **preset**;
- names this repo's bots, channels or skills → **profile**.

Each preset is its own plugin, and installing it is how it is enabled. That keeps unused skill descriptions out of
every session's context, which serves the plugin's own goal, and avoids mis-triggers. The core checks whether a preset
is present and uses it if so. v1 presets:
- **`orchestrator-nx`:** the build-tool lane as a script (the generic lane helper, preconfigured for Nx: match `node`
  processes, exclude the daemon, the MCP server and `serve`), the reason it exists, and the rule that a `git commit`
  firing lint hooks is a lane user. A repo profile adds only repo specifics.
- **`orchestrator-paradev`:** the Superset/Paradev workspace adapter (create, re-seat, panes, archive) and the
  orchestrator's self-re-seat, which needs a backend that can launch sessions. Without it, the core uses plain
  worktrees and a human `/clear`.
- **`orchestrator-superpowers`:** the role-to-skill map for superpowers users (systematic-debugging, TDD,
  writing-plans, brainstorming, code review). Without it, the core uses the project's own skills, otherwise asks the
  partner.

Layering when several apply: a profile overrides a preset, and a preset overrides a core default. On a new machine:
install the core plus the presets in use, run setup, and a repo needs only a thin profile (review, PR rules, readiness
bar, repo-specific lanes).

**Project standards default (no profile):** CLAUDE.md is loaded into every session automatically, the orchestrator and
every seat included. The core states that the project's standards apply to every slice whether or not a dispatch
repeats them, and that dispatches cite them, never restate them. Claude Code does not load a separate conventions doc,
so the core's default reading list is CLAUDE.md, every doc it marks required, and `CONTRIBUTING.md`, `AGENTS.md` or
`docs/conventions.md` if present. A profile may override the list.

**Plug-in mechanism:** the core says "invoke `orchestrator-profile` if this repo has one". Without one it falls back
to generic defaults: use the project's own review, PR and test skills if it has them, and otherwise ask the partner. A
project with no PR skill of its own gets the core's `carrying-a-pr`. The existing "Work | Who | Which
skill" table becomes the profile's role map.

**The seam thresholds live in one place**, the plugin's `userConfig` (see below).

## The hook and its settings

- The context-seam hook **ships inside the plugin** (`${CLAUDE_PLUGIN_ROOT}`), so plugin updates reach it. It is
  configured through the plugin's **`userConfig`**: soft threshold, hard threshold, and an on/off switch the hook
  script checks. **The warning is on by default.** Enabling the plugin is the opt-in: Claude Code's install pane lists
  the hook, and Claude Code prompts for the `userConfig` values on enable. Claude Code stores those values itself, so
  the plugin never writes `settings.json` for the hook. A shell `claude plugin install` applies the defaults without
  prompting; the README says so.
- **"The threshold lives in one place" = the plugin's `userConfig`.** The skills say "the soft tier your hook is set
  to", never a number. Changing it is `/plugin configure`.
- **Auto-compact:** the hook words its warning from the actual auto-compact setting. It never claims "auto-compact is
  off" unless it is. In a marked session whose soft or hard notice has fired, auto-compaction is held off by a
  `PreCompact` hook (§ Which sessions the hooks act in): the notice that starts the hold says so, and the session
  stops with `Prompt is too long` at its window instead of being summarised. A self re-seat's predecessor, no longer
  marked, keeps that hold for a bounded time after the hand-over (the marker bullet there).

## Which sessions the hooks act in

Enabling the plugin turns its hooks on in every Claude Code session, but almost every session is neither an
orchestrator's nor a seat's. The hooks therefore start their Python only where they act, and a plain session pays one
`sh` start per gated hook and leaves no file, except the session-title hook, which writes one empty record for a session
whose first prompt asks for a title (`docs/reference.md`, Session title row).

- **One rule, in one place.** Each gated hook's command is `sh hooks/gate.sh <mode> <script>`. The gate tests for a
  file under the plugin data directory and `exec`s the script only on a hit; the scripts do not re-check it. Modes:
  `marked` (the marker exists), `state` (marked, or watched), `seam` (marked, or the `seam_all_sessions` option is
  true), `banner` (`orch-boot` armed this session's startup banner, `banner/<session id>`), `kill` (the kill guard: the
  marker exists and the call's text holds `kill` or `pgrep`; it reads stdin itself so a call without those words starts
  no Python (and pipes the text to Python instead of `exec`, so Python's parent is the gate's `sh`; any status of the script but 2 is 0), and, unlike `marked`, it exits 0 for a session it cannot name, because the owner's own sessions must stay
  untouched). A missing or malformed
  session id or data directory runs the script: a plain session then gets the behaviour it had before. `banner` and
  the `PreCompact` hold (`block`) are the exceptions and exit 0 then: no flag can exist, and a hold never acts on a
  guess.
- **The kill guard** (`hooks/kill_guard.py`, `PreToolUse` on Bash) refuses a call that runs `pkill` or `killall`, in a
  marked session only: an agent's broad kill stops other sessions' processes, and the written rule did not hold. It reads
  the call as the close guard does (word test, parsed path, raw fallback; `lib/orchlib/killguard.py`), refuses from its
  first release and has no option, so no session can switch it off. A seat is unguarded until `orch-mark` has run (its
  first Bash call); a subagent's call carries the parent's session id and is guarded with it. The human's `!` command
  never reaches it. What it does not see is in the module's docstring.
- **The startup banner** is shown once per `orch-boot` that marks its session: `orch-boot` writes the flag, and the
  hook after that Bash call (`PostToolUse`, or `PostToolUseFailure` on a non-zero exit) takes it and prints the
  war-chief as a `systemMessage`, which the partner sees and the model is not sent (docs/platform-notes.md § Hook
  messages on screen). A seat's `orch-mark` never arms it, and the theme stays out of the skills and rules.
- **The marker** is `active/<session id>`. The orchestrator's own session is marked by `orch-boot`. A seat's session
  is marked when it is recognised at its start (the resume pointer it consumed was set by a marked session), when `orch-check-in` matches it to a roster row, or by `orch-mark`, the seat's own backup. An `online` address
  naming a session does not mark it: any session that can write the records folder can write that line.
  A seat's `orch-mark --dir --from` also registers it, only where its row places it (the row's terminal, workspace,
  worktree or branch; any session for a row naming none) and past a holder that still runs only from the row's
  terminal or workspace (a re-seat's successor; a worktree or branch match comes from the current directory), so the session-state and question-form hooks keep its
  waiting-on-the-partner entry in the orchestrator's records folder: a seat's hooks rename that one file, and the
  orchestrator's footer only lists its folder. In a self re-seat the successor's `orch-boot` unmarks the predecessor and
  leaves it a hold record, `held/<session id>`, which only the `block` mode reads, so the predecessor's closing reply
  is written from its own context; `hooks/gate.sh` bounds it.
- **The watch** covers the gap before a seat can be marked. A seat's session starts before its roster row carries
  its terminal, so the one SessionStart dispatcher (`hooks/session_start.py`, ungated and synchronous: Claude Code
  waits for it before the first prompt's hooks) tests each `online` or `reseating` effort's roster for a row that
  could be this session's: terminal equal, a working directory's own checkout root equal to the row's worktree (not
  a folder of worktrees, `/` or `$HOME`, and not a checkout holding the session's nested worktree), or dispatched
  in the last 15 minutes to a backend terminal where the launching effort put it: the row's workspace or successor
  terminal, or, while the row names neither a terminal nor a workspace (a create), its branch checked out there.
  That match identifies nothing, so one dispatch opens a watch for the first such session only, and it alone does
  not make a session a seat. A hit writes `watch/<session id>/<origin>`, which opens the `state` gate so the
  session's state is recorded; `orch-check-in` then marks it or releases the entry. Headless sessions are never
  watched.
- **Dispatcher limits.** The dispatcher prints before it does anything slow, skips a stage that would start more than
  8 seconds after it began, and bounds its `ps` call, because a hook killed by its timeout loses its output.
- **Accepted costs.** A human's plain session in a seat's worktree is watched while the row lives. A seat the check-in
  cannot match (`marker=no`) runs without the seam warning until the seat runs `orch-mark`.

## The prose-ask check (decided behaviour)

The core skill puts every ask of the partner on disk as a question. A turn-end hook (`hooks/prose_ask.py`, at `Stop`)
checks the final message of an orchestrator session for a sentence that asks the partner for something (waiting on
them, needing their approval, a direct question, a to-do for them) when no open question names it. A regex gate only
nominates the turn; a Haiku call decides. On an ASK verdict the partner sees one `systemMessage` line naming the
sentence (cut to 120 characters) and saying it is not in `/orch-questions`. Nothing reaches the model: no context, no
block, no continuation. Its own failure exits 0 and prints nothing.

- **Scope:** only the session an `online` address names (`here_records`); a seat, a subagent, a plain session and a
  `reseating` orchestrator are outside it. The `prose_ask_check` option (default on) turns the whole hook off; with it
  off nothing runs, so old lines stay until the file is deleted.
- **The gate:** the unnamed-ask gate with the any-question family (`Bq`): an ask sentence that no open question names
  by id, header, content overlap or its generic forms. Measured on a replay of real turns it nominates about 18% of
  orchestrator Stops and holds 18 of 19 known incidents. A turn it does not nominate costs no call and no line.
- **The judge:** `orchlib/proseaskjudge.py` runs `claude -p --model haiku` as a child process with the rule, the open
  questions (header, text, option labels) and the last 6000 characters of the message on **stdin** (never the
  command line). Verdict is exactly one of `ASK`, `CUT`, `OK`; anything else, a non-zero exit, a missing binary or a
  timeout is no warning, logged as `error` or `timeout`. About 1 to 4k tokens and 2.5 to 5 seconds a call.
- **Recursion guard:** the child runs with `--settings '{"disableAllHooks":true}'`, `--setting-sources ""`, no tools
  and no slash commands, so it fires none of this plugin's hooks (measured: 0 hook runs against 3 without the
  settings). It also carries `ORCH_PROSE_ASK_JUDGE=1`, and the hook exits 0 first thing when that is set.
- **Timeouts:** the judge's wait is 10 seconds; the hook's `timeout` in `hooks.json` is 20. The wait shows: while the judge runs the partner sees "(running Stop hook)" and a spinner after the reply (probed on 2.1.337: 2.5 to 4.7 s measured, 10 s at most), on about one Stop in five. Accepted by the owner. Not measured: whether a prompt typed during the hook is held. If the wait annoys, the fix is a detached judge with the warning shown at the next prompt.
- **What is written:** one line per nominated turn to `<plugin data>/prose-ask/fires.jsonl` (directory 0700, file
  0600, lines kept 14 days): the time, an id, the session id, the six gate flags, the family and up to 200 characters
  of one sentence, up to four open question headers and the open count, then the judge's verdict (`ASK`, `CUT`, `OK`,
  `error`, `timeout`), its latency and `warned`. Never the whole message. What leaves the machine is the judge's
  prompt (the message's last 6000 characters and the open questions), sent by the `claude` binary under your own login. Warned and unwarned turns are logged alike.
- **Filed afterwards (the metric):** a fire waits in `prose-ask/pending.json` (0600). At each later Stop of the same
  session the hook counts it and, once a question was filed strictly after the fire, or after 3 Stops, or after 30
  minutes, appends `{"t", "outcome_of": <id>, "filed", "stops"}`. Any question filed in the records folder counts,
  whoever filed it, and one filing credits every fire then awaiting; a second Stop of one turn counts as a Stop. Unwarned fires are scored the same way, so they are
  the baseline for the warned ones. Judging the numbers is a follow-up, not a gate on shipping.
- **Limits:** the final message only (the last 20000 characters; a Stop payload over 1 MiB is dropped whole); English
  only; a to-do or a label-first hand-back is mostly unmatched; a unit that names one open header and one unfiled item
  is excused whole; the quoted sentence is the gate's first unnamed ask, which can differ from the one the judge weighed
  (a follow-up); the child runs with `--setting-sources ""`, so it uses the stored login and not credentials a settings
  file supplies (a failed call logs `error`); the gate misses what it misses, and the judge only sees what the gate nominates. "Filed this turn"
  (gates `B2`, `B2q`) is a question file stamped in the turn; for a turn that began with no prompt it is unreliable.

## `orchestrator-setup` (decided behaviour)

- Writes the **personal policy file** (`~/.claude/`) by asking the questions: merge authority, standing authorisations
  (including self-re-seat), model tiers, effort tiers, billing type, the cache-TTL choice, co-author lines. Each answer is a policy line, never core text.
  It shows the file and waits for a yes before writing.
- Detects a **hand-installed** context-seam hook in `settings.json` and offers to retire it, so two warnings never
  fire. It never removes it without a yes; any `settings.json` edit backs up first, merges, is idempotent and is
  validated. It then lists the hook scripts left on disk (the person's to keep, move or delete) and moves nothing.
- Does not turn auto-compact off: the plugin holds it off in orchestrator and seat sessions only. When the user
  settings (or, while they are silent, the legacy `~/.claude.json`) hold `autoCompactEnabled: false`, it offers to
  revert it (the same write rules) or to keep it (`orch-migrate keep`), and a one-line notice repeats at session
  startup, `/clear` and `orch-boot` until one of those happens. A second notice line, for the `orc-settings` groups,
  follows the same path (see below). The legacy file is read, never written.
- Checks prerequisites and reports what is missing, installing nothing itself:
  - a workspace backend (Superset/Paradev or none);
  - `gh` signed in;
  - the `superpowers` plugin;
  - any MCP servers the repo profile names.
- **Profile drafting is a second entry, per repo.** It detects a repo's facts, drafts the shared profile (keyed items,
  each marked rule or default and sourced) and the person's own per-repo file, and writes each through
  `orch-settings-merge` with a diff and a yes. A personal-only skill goes in the personal file. Setup never commits.
- Hands permissions to the **`orc-settings`** skill (step 4b; it also runs alone; a session-start notice, one line at
  `startup` and `/clear` and in `orch-boot`, asks for a re-run while a group the person accepted lacks rules the
  installed lists name or holds a dropped one (or the file holds a group's old ask entries and none of its allow rules; while old ask entries remain, the re-run only removes), and a no to the group, recorded per group and per `settings.json` through
  `orch-migrate keep`, ends it for later additions and comes back for a later dropped rule; seat sessions are not
  told at their start): three groups, each its own change and
  yes (the records folder in `additionalDirectories`, the plugin's everyday commands, not those that close or re-seat a
  session, run a program, change who holds the address or message another effort, a read-only Paradev list), in the user `settings.json` only, through `orch-settings-merge`. A command
  that can run a program or act on another session is split by subcommand and keeps asking by having no rule, never
  by an ask rule (one prompts a bypassed session too); no git rule and no `gh` rule is offered
  (`docs/platform-notes.md` § Bash allow rules).
- Runs clean twice in a row.
- **Platforms: macOS and Linux.** The hook, the lane helper and setup's checks are tested on both.
  Windows is a later release; the README says so.

## Where the material came from

- The hand-tuned `orchestrator` and `orchestrated-seat` skills and the context-seam hook script that this plugin
  generalises.
- Four improvements reported back from a second machine that applied an early version, all in scope:
  1. Close a replaced seat's terminal through its pane (`panes list` → `panes close`). `terminals close` leaves a dead tab.
  2. Never choose a model by spend, a spend warning or a cap. The reason given for a model is always about the work.
  3. A review seat closes out when its review is posted and verified, not at merge.
  4. Make a new seat visible (`terminals list` → `panes new-tab`).
- The single-session tier also takes from the orchestrated-seat skill's "Before anyone clears you" and seam sections,
  which are already generic in substance.

Policies that machine declined (one-shot "merge it", a 5-hour quota lesson for subscription billing) are not wrong.
They are policy, so they become policy options or billing-conditional notes.

## Known gaps to resolve in the build

- **200k-window models never see a soft warning at 250k.** With the hold off or never engaged, they hit the wall (or
  are auto-compacted) with no continuation. Hook stdin carries no window size, but transcript entries record the model. Ship a guard that picks a
  lower threshold for known 200k-window models, or document the gap. The builder decides, with a reason.
- **Shared-resource lanes go in the profile as scripts, not prose.** The worked example is a build-tool lane, one task
  at a time across worktrees. Retyped from prose, its busy-probe failed four separate ways. Ship the lane as a script
  the skills call in one line, with the reason it exists. A `git commit` that fires lint hooks counts as a lane user.
- **Memory-dependent rules.** Some steps work only because a fact lives in the author's memory. Audit memory → skills:
  for each memory rule a skill relies on, confirm a skill or doc states it, with a positive control. Verify every quote
  by grep. A cheap subagent once fabricated quotes.
- **Generalising strips the specifics that make rules work.** Many rules exist because of a concrete failure. Keep
  the failure as a present-tense reason without the incident's identifiers.

## Done means

- The core and the three preset plugins install from a GitHub marketplace repo. The core alone works, and
  each preset works on top of it.
- `orchestrator-setup` runs clean twice in a row.
- Tier 1 works on a repo with no profile, no Superset and no second session.
- The core with no profile runs standalone. The core plus a profile for the existing repo reproduces that repo's
  current behaviour, checked against the hand-tuned skills: every rule there is in core, adapter, profile or policy,
  or recorded as deliberately dropped.
- A leak check finds no personal or private content in the tree or its git history (commit messages and diffs). A
  planted leak is caught, as a positive control. Run it before every push. Commit author fields are out of scope: the
  tool does not check author or committer emails, and `CONTRIBUTING.md` points contributors at a GitHub noreply
  address.
- The seam thresholds appear in exactly one place (`userConfig`), and the warning is on after a plain enable.
- Auto-re-seat works end to end on the Superset adapter: the orchestrator replaces itself mid-effort while a seat
  reports, and no report is lost or acted on twice. Positive control: a report sent during `reseating` is processed
  exactly once by the successor.
- The README and `docs/reference.md` cover everything in Goal 8.

## Calls made after the builder check

- **A repo's own profile and lane script, v1:** drafted outside this repo, used only for the reproduction check, and
  committed to the using repo only when its maintainer migrates it. That keeps the non-goal intact. The plugin ships a
  **generic lane helper**, a script with a configurable process matcher and exclusions, which a profile fills in. The
  shipped example profile is fictional.
- **Test environment:** automated acceptance runs in an isolated Claude Code config dir (`CLAUDE_CONFIG_DIR` pointed
  at a temp dir, so no user-level skills, hooks or memory). Confirm that mechanism in the current docs first. The
  final acceptance is a real install on another machine (`docs/acceptance-manual.md`). Setup must detect a
  hand-installed context-seam hook and offer to replace it, never run both.
- **Baseline for "every rule accounted for":** the live hand-tuned skills, which are the most complete version, plus the
  four improvements above. **Four further lessons are in scope:**
  - re-seat at task boundaries past the soft tier;
  - laptop sleep kills headless runs and seat turns;
  - a usage-limit banner can be stale;
  - headless batches share a subscription's quota, as a billing-conditional note.

  The seat skill has no history, but its live file is the baseline. A rule map needs no diff.
- **Memory audit scope:** only the rules the two skills rely on. A seat reads the memory and writes generic
  restatements. No memory text, identifiers or PR numbers are copied into the plugin.

## Left to the builder

- File layout within the plugin, skill names beyond those fixed above, and whether tier 1 is its own skill or a
  section of the seat skill. It must be usable without the orchestration skills.
- How the core and each preset are split into skills, scripts and docs.
- Hook language and implementation. The current hook is Python 3; keep it unless there's a reason.
- The example profile's content, and the leak check's implementation.
- Plugin and marketplace manifest details, per Claude Code's current plugin docs. Read them, don't recall them.

## Process

- The design was settled before anything was built.
- Planning and the build ran under a separate orchestrator session with its own domain.
- The local repo is a standalone git directory outside any existing repo.

# Create a seat's workspace and make its session visible

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Create a seat's workspace

1. **Name and tag your own workspace first,** at the start of an effort and whenever you find it untagged mid-effort.
   It is the one in `superset workspaces list --local --json` whose `id` is `$SUPERSET_WORKSPACE_ID` (your session
   has it set), else whose `worktreePath` equals your working directory.
   If it isn't named `[orc] <domain>` (with or without a leading `? `, which is the mark's, in `references/mark.md`) and tagged
   `<domain>` (the effort's kebab-case domain from your continuation), fix both:
   `superset workspaces update <id> --local --name '[orc] <domain>' --tag <domain>`
   (`--tag` replaces the workspace's whole tag set). A workspace still named `<domain>-orchestrator` is renamed with
   `superset workspaces update <id> --local --name '[orc] <domain>'` alone (the tags stay): `orch-own-workspace` prints
   that line, and the boot applies it. The close guard and the name check accept the old name, so the rename can wait for
   the next boot; a session on an older plugin version refuses `orch-close --archive` for a renamed workspace, and
   renaming back is the way out. **After any name or tag fix, run the mark** (`references/mark.md` § Mark open
   questions on your row); never type the `? ` prefix yourself, and a fix that drops the prefix is put back by the mark.
   Your partner reads the pool from the sidebar, and renaming doesn't change your message address.
2. **Before the first create in a project, read its workspace config** (`.paradev/config.toml`, or an older
   `config.json`): know what its setup runs on every create and what its run command does. Setup runs on every
   create, so a create in a project nobody read runs commands nobody chose.
3. **Look before you create.** `superset workspaces list --local --tag <domain> --json`. A workspace for this slice
   that is already there is the one to use: don't make a second. Then check the unfiltered list's `branch` fields: a
   workspace under any tag that holds your branch is one a create reuses (observed; whether anything else also
   triggers reuse isn't probed, so step 5's check stays the authority).
4. **Add the seat's row first** (so its first turn's state file is not older than `dispatched`): `orch-roster add --dir <records> <name> from=<the exact --from the dispatch names> branch=<branch> dispatched=now`
   (the branch is how the new session is recognised at its start, before the row names its workspace). Then `superset workspaces create --local --project <project id> --name <domain>-<slice> --branch <branch>
   --skip-branch-prefix --tag <domain> --agent <preset> --model <a model name the launcher accepts> [--effort <level>] --prompt "Read <dispatch path> and
   follow it." --json`. A new branch starts from `--base-branch` (default: the project's default branch). A review seat for a PR whose head is not your partner's alone: leave `--base-branch` at the default (the repo's default branch as the forge reads it), never the PR's head branch and never the PR's base when that base is another unmerged branch (a stacked PR): a checkout of either loads its `CLAUDE.md`, settings and hooks into the seat and runs its workspace setup. The model is
   the one the core's seat-model rule chose for the next stretch, and so is the effort: pass `--effort` only when that
   rule names a level (for the `claude` preset one of `low`, `medium`, `high`, `xhigh`, `max`, never `ultracode`, which
   also turns on dynamic workflows), else leave it out. `--skip-branch-prefix` makes `--branch` be used
   exactly as given, not namespaced under the project's branch prefix. Without it the branch can come out with a prefix,
   and the dispatch, the roster and the PR all name the branch you gave. **Assert the new workspace's base:** a create
   has cut from an old default branch before. `<new worktree>` is `worktreePath` in
   `superset workspaces get <workspace.id> --local --json` (a create with no agent was seen returning no worktree
   path, `docs/platform-notes.md` § Prompt-cache and effort facts, and the get has it either way). Run
   `git -C <new worktree> fetch origin +refs/heads/<base>:refs/remotes/origin/<base>` (by explicit refspec: in a clone
   whose fetch refspec leaves `<base>` out, a plain `git fetch origin` never updates `origin/<base>`, and the check
   below then passes against a stale ref), then check that
   `git -C <new worktree> merge-base --is-ancestor origin/<base> HEAD` holds (`<base>` is the `--base-branch` you
   passed, else the default branch), and record the base SHA (`git -C <new worktree> rev-parse HEAD`) as `base=<sha>` on the `seat` row
   (`orch-roster set`) and in the dispatch. If it fails, tell your partner; don't reset a seat's tree yourself.
   **An interactive seat** (the `orchestrator` skill's `references/interactive-seat.md`; a row or branch from before the rename says brainstorm, `role=brainstorm`):
   the project is the repo the decisions or steps concern most, else your own; the branch is `<domain>-interactive-<topic>-<n>`, still with
   `--skip-branch-prefix`, and a later stretch is created only after the earlier seat is closed out; the base assert and
   `base=` stay; add `role=interactive` to the row. Make it visible and focus it (§ Make a session visible), and tell
   your partner which workspace to open. The landed check is the seat's first reply on screen; once your partner may be
   at the pane, resend nothing. After that first reply, write `git status --porcelain --ignored` to a file beside the
   brief as its close-out baseline, and name the file on the roster row as `baseline=<path>` and in your *Carried to the partner*. Never
   start it as a second session in your own workspace: the own-workspace step reports any other terminal there as
   presumed your partner's.
5. Read the result before anything else. (A workspace the create reused or a session you adopted is not tagged by the create: add `--tag <domain>` to it with `superset workspaces update <id> --local --tag <domain>` before you write its row's `workspace=`, or the turn-end hook never puts its seat mark right; `--tag` replaces the whole tag set, so pass every tag the workspace should keep.) **`alreadyExists: true` means the create reused the existing workspace that
   holds that branch, and still started your agent in it with your prompt.** Observed: the result carries the
   existing workspace's id and name (your `--name` is dropped) and a new `agents[0].sessionId`, and that session runs
   your prompt in the existing worktree. List its terminals at once (`superset terminals list --workspace <id>
   --local --json`). If that workspace isn't this slice's on your roster, record and close the terminal your create started
   (`agents[0].sessionId`): `orch-roster launched --dir <records> <sessionId> of=<your name> workspace=<workspace.id>` first,
   then `orch-close` (§ Close through the pane in `SKILL.md`; the launch row is what lets the guard close that one
   terminal in a workspace that is not yours, within 30 minutes), check that tree's
   `git status --porcelain`, and tell your partner. **One that isn't on your roster isn't yours,** whatever its name: don't dispatch into it, add it or close
   anything else in it. To give a seat a branch already in progress, create a new branch based on it (`--branch
   <new> --base-branch <existing>`, still with `--skip-branch-prefix`). If it is this slice's workspace and `orch-roster show` lists a live `seat` row for it, the create started a second session beside that seat: close the new one
   (`agents[0].sessionId`) the same way (the launch row first, then `orch-close`) and record nothing else. Otherwise keep `workspace.id` and `agents[0].sessionId`
   (the seat's terminal id) for step 6, which gates `orch-roster set <name> terminal=<id> workspace=<id>
   worktree=<new worktree> [setup_terminal=<id>]`. **The setup terminal:** in a project with a setup script, the
   result also lists `terminals: [{"terminalId": <id>, "label": "Workspace Setup"}]`, the shell the host typed the
   setup command into, left open at its prompt. When `alreadyExists` is `false` and exactly one `terminals` entry has
   exactly that `label`, keep its `terminalId` and write it as `setup_terminal=` in that same write: the label is only
   in the create result (`terminals list` gives none), and the archive closes that terminal only when the row names it
   (`archive.md` condition 5). Anything else records none, and the archive then leaves the terminal to your partner. `worktree=` is what `orch-cache-ttl --dir <records> --seat <name>` reads for the seat's
   folder (without it the command needs `--path`), and the check-in reads it too. It goes in the same write as
   `terminal=`, never before: a row whose `worktree=` names a checkout claims any session started there, with no
   launch window, and before `terminal=` nothing else on the row says which session is the seat's.
6. Once step 5 leaves the new session standing, read it back as `references/reseat.md` § *Re-seat a seat* step 3 does (`terminals wait` for
   the banner, then read the screen, with `--workspace <workspace.id> --local --terminal
   <agents[0].sessionId>`): the banner names the model you passed. Its model row (the line under `Claude Code v`)
   shows a model Claude Code recognises by its display name (`opus` and `claude-opus-5-5` both read `Opus 5.5`) and one
   it does not as given, with an `isn't recognized` notice (`docs/platform-notes.md`): the name as given, or that
   notice, is a mismatch. With `--effort`, the same row ends in ` with <level> effort`: a missing or different tail
   is told to your partner, never a mismatch (the tail was seen missing on Sonnet and Haiku at their default level,
   `docs/platform-notes.md`, so its absence proves nothing). Set the row's `terminal=` only once it matches (a mismatch retires the row). If it doesn't, close the new session as in step 5 (`orch-roster launched` with the
   workspace id, then `orch-close`) and tell your partner. **Then check that the prompt
   landed:** read the screen (`terminals read`): a seat that is working shows a running turn and a token count. If it
   shows neither a few minutes after the banner, the prompt didn't land. Send it once, and only then, with
   `superset terminals send --workspace <id> --local --terminal <tid> --text "Read <dispatch path> and follow it."
   --wait --until working --json` (flags checked against `superset terminals send -h`), and read
   the screen back.
7. The seat's session name is not in the create result's JSON. It is `<worktree folder name>-<2 random hex chars>`,
   unique among live sessions, so don't predict it. The seat learns its own name from the first line of
   `ListAgents` (`This session is <name> [<ref>]`). Record `<name> [<ref>]` from its first message, or from
   `ListAgents` yourself.

**Cache TTL.** The core's `orchestrator` § A seat's prompt-cache TTL says whether a seat gets 1h and whether your
partner is asked first. The launcher has no TTL option, so how the seat is created follows from that:

- **Under `ask`, or a write outside `decide`'s closed list:** the one-call create above, and once step 5 leaves the
  session standing, plan, show your partner, yes, apply for the new worktree. The seat's first turn is already written
  at the default and its next turn picks the setting up (`docs/platform-notes.md` § Prompt-cache TTL), so the seat
  never waits on a cost question.
- **A 1h seat under `decide`: two calls, the TTL between them.** A settings write before the launch governs the first
  turn (`docs/platform-notes.md` § Prompt-cache and effort facts):
  1. Step 4's row, then step 4's `superset workspaces create` without `--agent`, `--model`, `--effort` and `--prompt`.
     It starts no session.
  2. **Then read `alreadyExists` before anything else.** `true` on a workspace that isn't this slice's on your roster:
     fetch nothing, apply nothing, launch nothing, retire the row (the closing rule below), and tell your partner; a
     create with no agent started no session, so there is nothing to close. `true` on this slice's workspace with a
     live `seat` row: stop, since it has its session.
  3. Step 4's base assert, with `<new worktree>` from `workspaces get`. A fail stops here, before the apply and the
     launch, under the closing rule below.
  4. `orch-cache-ttl plan --path <new worktree> --ttl 1h --subagents unset --dir <records> --seat <name>`, then
     `apply` with its fingerprint, under the closed list. The plan's `seat <name> has no worktree= on its row` note is
     the expected one: the row gains `worktree=` only with `terminal=` (step 5). Note the apply's time for the check
     after the first turn.
  5. `superset agents create --workspace <workspace.id> --local --agent <preset> --model <a model name the launcher
     accepts> [--effort <level>] --prompt "Read <dispatch path> and follow it." --json`, the call `orch-seat-reseat`
     makes. Its `sessionId` is the seat's terminal id. Then steps 5 to 7 above (the tag a reused workspace needs,
     `terminal=`, `workspace=` and `worktree=` in one write once the banner matches, the prompt-landing check), and the
     core's check that 1h took. The setup terminal's id for that write comes from item 1's create result, by step 5's
     rule: the workspace create is the call that started it.

  **Any stop after item 1 with no seat** (item 2's foreign workspace, a failed base assert, a refused or failed
  apply, a failed launch, a mismatched banner): retire the row (`orch-roster retire --dir <records> <name>`), so its
  `branch=` claims no later session started on that branch. Before that, if item 4 wrote anything (an apply that
  exited 0, or one that printed `settings written; roster not: ...`), reset the folder with `--path <new worktree>
  --ttl unset --dir <records> --seat <name>`: the apply writes its record before the settings, so the reset runs
  without a yes. A workspace this create made (`alreadyExists: false`) holds no session; leave it for the close-out
  archive and name it to your partner.

**Heavy MCP servers.** When your partner's policy has a `seat-mcp-off` line (the core's `orchestrator` skill,
`references/seat-mcp.md`), the create is the two-call path above whatever the TTL is, with one more step: at item 4, run
`orch-seat-mcp set --dir <records> --seat <name> --path <new worktree>` BEFORE the TTL plan (the plan then finds the
settings file already ignored), then `orch-seat-mcp on <server> --dir <records> --seat <name> --path <new worktree>` for
each plain server the dispatch names, and ask for each ask-first one as that reference says; item 5's launch follows. A
refused `set` does not stop the launch: the seat starts every server, as without the line, and your partner is told. A
stop with no seat runs `orch-seat-mcp clear --dir <records> --seat <name> --path <new worktree>` before the row's
`orch-roster retire`, which refuses while `mcp-off=` is set. A re-seat in the same worktree needs nothing.

The setting outlasts the seat: the core section says how and when to reset it, and `archive.md` what to run before an
archive.

A session started this way runs in whatever permission mode your partner's defaults give it. **The plugin never sets
a permission mode,** and neither do you. Messages between sessions of different permission-mode classes are held
for a human and can expire unseen, which is one reason the inbox, not the message, is the report.

## A seat that needs no repository: a session workspace

**When.** A slice that reads and writes nothing in any repository (a watcher that polls a channel and writes to the
records folder, a relay, a read-only pass over external APIs) runs in a session workspace: a project-less folder the
host makes outside every project, so no project setup runs and no project's `CLAUDE.md` loads. A slice that edits,
tests or opens a PR keeps the project workspace above, and so do a review seat and an interactive seat: both read a
repository's tree.

**What the folder is** (`docs/platform-notes.md` § Session workspaces): a repository of its own, with its `.git`
inside the folder, one empty commit the host makes, branch `main`, and no remote. Whatever the seat keeps there goes
with the folder, so a seat in one writes everything it keeps to the records or evidence folder its dispatch names.

1. Step 1 above (your own workspace) holds as written. **Look before you create:** `superset workspaces list --local
   --tag <domain> --json`, and in the unfiltered list any `type: session` workspace named for this slice (an
   untagged one may be a create whose tag step never ran). A tagged one on your roster is the one to use. An untagged
   one is yours only when your own records name its id (a roster row, or the continuation of the create that made
   it): one that isn't on your roster isn't yours, whatever its name (step 3), so tell your partner and create under
   another name.
2. **Create it with no agent:** `superset workspaces create --local --session --name <domain>-<slice> --json`. Keep
   `workspace.id` (`type` reads `session`).
3. **Tag it at once:** `superset workspaces update <id> --local --tag <domain>`, the same fix step 5 gives a reused
   workspace (`--tag` replaces the tag set). Until it is tagged, no tag look finds it and the turn-end hook does not
   mark its seat.
4. **Read its folder from the listing:** the `worktreePath` of its entry in `superset workspaces list --local
   --json`. Never build it from the name: the host cuts the folder name and suffixes it (`-2`) when that is taken.
   Nothing checks the row's folder against the listing, so a built path shows only as a seat that is never
   recognised at its start.
5. **Add the seat's row with its place:** `orch-roster add --dir <records> <name> from=<the exact --from the dispatch
   names> workspace=<id> worktree=<worktreePath> dispatched=now`, with **no `branch=`**: every session folder is on
   `main`, so `branch=main` would claim any newly launched session whose folder is on `main`. The workspace and the
   folder are what recognise the new session at its start. `orch-roster add` takes a `branch=` here without
   complaint, so leaving it out is yours to check.
6. **Launch the seat:** `superset agents create --workspace <id> --local --agent <preset> --model <a model name the
   launcher accepts> --prompt "Read <dispatch path> and follow it." --json`. Its `sessionId` is the seat's terminal
   id. Then step 6 above (the banner read-back, `terminal=` once it matches, the prompt-landing check), and § Make a
   session visible.

**Steps of the project path a session skips, and why:**

- Step 2, reading the project's workspace config: there is no project, and no setup runs on a session create.
- Step 3's branch check: no branch to reuse. The tag look stays, plus the untagged look in item 1.
- Step 4's `branch=` on the row: every session folder is on `main` (item 5). The row names its workspace and folder
  from the start instead, which is why the row comes after the create here.
- The create's project flags (`--project`, `--branch`, `--skip-branch-prefix`, `--base-branch` and the other flags
  that name a branch, a checkout, a PR or a task) and `--tag`: a session takes none of them. `--tag` is refused
  (`--tag requires --project`), so the tag is item 3.
- The base assert and `base=`: the folder's repository has no remote and nothing to be an ancestor of.
- The interactive-seat and review-seat paragraphs: those seats keep a project workspace.
- Step 5's `alreadyExists` reuse by branch: a session create has no branch to reuse (not seen on a session create).
  Read the result anyway.
- Step 7's name prediction: the session name is still `<folder name>-<2 hex>`, and since the folder name is cut, the
  seats of one effort can share the stem. Take the name from the seat's own `ListAgents` line, as there.

**Not skipped: the cache TTL.** A session seat takes the 1h TTL like any other. Its create is already two calls, so
under `decide` the apply goes between item 5 and item 6 (`--dir <records> --seat <name>` with no `--path`: the row
already names the folder), and under `ask` after item 6 leaves its session standing (the project path's "after step
5"). With a `seat-mcp-off` line, `orch-seat-mcp set --dir <records> --seat <name>` (no `--path`: the row names the folder) goes between items 5 and 6, before that apply, and a stop with no seat runs `clear` before `retire`. `orch-cache-ttl apply` writes its settings file into the session folder and its exclude line into the folder's own
`.git/info/exclude`; the archive leaves that one file out of what it counts as work (`references/archive.md` § A
session workspace), and the reset follows the archive as for any seat.

The close-out conditions of a session workspace are in `references/archive.md` (§ A session workspace).

## Make a session visible

A session launched from the CLI runs in a terminal that no pane shows (`attached: false`). To show it:

1. `superset panes list --workspace <id> --json` first. **If a pane already shows the terminal, focus that pane with `superset panes focus --workspace <id> --pane <paneId>` and stop.** `agents
   create` can open a tab itself, and `attached` is no guide to panes: it is `true` only while the terminal is on screen, and read `false` for one with
   two panes showing it. A second `new-tab` makes a second pane on one terminal, and closing either ends it (§ *Close through the pane* in `SKILL.md`).
2. `superset terminals list --workspace <id> --local --json` and pick the terminal by `terminalId`.
3. `superset panes new-tab --workspace <id> --terminal <terminalId> --json`, then `superset panes focus --workspace <id> --pane <paneId> --json`, with `paneId` from the `new-tab` output (if it carries none, `panes list` and take the pane whose `terminalId` is the terminal, as in step 1). The new tab opens behind the active one, so focus it;
   the `--focus` flag on that command is not accepted by every CLI version.
4. If `new-tab` fails with "This workspace has no pane layout in the desktop app yet. Open it there once, then
   retry.": run `superset workspaces open <id> --local`, then list the panes again and retry `new-tab`, up to 5
   times, 1 s apart. If a pane now shows the terminal, focus it instead of running `new-tab` again. The app may
   act a moment after the command returns, so the first retries can still report no layout. If all 5 do, the open has
   already run and raised the app: do not run it again; tell the human, or list the panes later and run `new-tab` only if none shows the terminal. A `new-tab`
   that fails any other way (a timeout, or no `paneId`) may still have made its pane: list the panes and focus one that
   shows the terminal before any second `new-tab`. The error was seen on
   workspaces created from the CLI that the desktop app had never opened. Run the open when that error appears, not
   before it: `workspaces open` is a deep link, and it brings the Paradev app to the front over whatever the human is
   working in (`open -g` on the link does not stop it), so an open you did not need costs them their focus.
   `orch-seat-reseat` does this in code with three differences: it lists the panes once more after a `new-tab` that
   worked, focusing the first pane shown and noting when more than one shows the terminal; a list that fails uses up a try; and
   where a person may run a second `new-tab` when no pane shows, it stops (exit 7) and says what to run.
   Each call in it has a 10 s limit.

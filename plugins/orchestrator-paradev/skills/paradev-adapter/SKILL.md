---
name: paradev-adapter
description: Use when an orchestrator works through Superset or Paradev workspaces - creating a seat's workspace, showing a seat's session in a pane, re-seating a seat on a fresh session or a different model, closing a terminal, archiving a workspace at close-out, or checking which terminals and panes are still live.
---

# Paradev adapter

## Overview

This is the workspace backend for the `orchestrator` skill when seats run in Superset (Paradev) workspaces. It
supplies the commands behind core's workspace steps: create, make visible, re-seat a seat, close, archive. Core's
rules about when to do each still apply; this skill says how.

**Core principle: every id you act on comes from a command's own JSON, and every close is re-checked after it.**
Names and titles can collide and change; workspace, terminal and pane ids don't.

**REQUIRED BACKGROUND:** `orchestrator` § *Seat ownership* (the roster), § *One workspace per slice* (when to close
out) and the replacement protocol. Re-seating **yourself** is `orchestrator-reseat`, not this skill.

Say "you" to the human, never "your partner": "partner" is the plugin's word for the human in agent-to-agent text
(`orchestrator` § Surfacing a decision). A line here that says "tell your partner" tells you what to do; say it to the
human as "you". A refusal's `partner: ! <command>` line is the human's to type: show them "type `! <command>` at the
prompt", not the label.

Every command here takes `--json` (on by default under an agent). Always pass `--local` to the `workspaces`, `agents`
and `terminals` commands: a `workspaces create` without `--local` or `--host` makes a **cloud** workspace whenever the
account has cloud workspaces, and the seat then runs somewhere that isn't this machine's worktree. `panes` commands
take `--workspace` and reject `--local`.
Check a command's flags with `superset <group> <command> -h`; `--help` after a subcommand is rejected.

## Boot: your own workspace

After `orch-boot`, run `orch-own-workspace --dir <records> [--continuation <the path you were started from>] --domain
<domain> --wait 240` (leave `--continuation` off only on a first boot, when no continuation exists yet; give the Bash
call a timeout above the wait: 300000 ms), act on each `->` and `close:` line (a `close:` line is an `orch-close` command: fill in `--token <yours>` and run it), run
the `roster:` line (your own terminal; fill in `--name`) once the closes are done, `orch-workspace-mark --dir <records> --token <yours>` at boot, after applying any printed name/tag fix, and report every
`report:`, `other terminal` and `dead pane` line to your partner. A `report:` line whose close or keep is your partner's decision is asked as a question (`orchestrator` § Surfacing a decision), not reported in prose. A close is done only when a run prints no `close:`
and no `running` line; never message a predecessor.

## Operations

The `orch-roster` lines in these references put the verb first and `--dir` after it (`orch-roster set --dir <records> ...`), which needs the core of this release; an older core answers `unrecognized arguments`, and the fix is to update the core, not to change the order.

Every other operation's rules live in a reference file beside this one. **Read `references/<file>.md` before you run
any command of that operation:** a command run from memory of this table skips rules the file holds (the base check
on a create, the read-back, the idle gate on a re-seat), and each of them exists because a seat was once hurt without
it. Read every file the row names. **A file that cannot be read (denied, missing) is a step not taken:** do not run that operation, do not get the text another way, and tell your partner which file, as a question on disk.

| Operation | Read before any command of it | When |
| --- | --- | --- |
| Create a seat's workspace, make its session visible | `references/create.md` and `references/reseat.md` (a create's read-back step runs on every create) | A new slice needs a workspace (one that needs no repository: a session workspace, `references/create.md` § A seat that needs no repository: a session workspace); a session launched from the CLI shows in no pane |
| Re-seat a seat | `references/seat-reseat.md` (the `orch-seat-reseat` command); `references/reseat.md` only when the command is not on PATH or exited 4 to 7, plus `references/create.md` for a new workspace | The replacement protocol in `orchestrator` says a seat is replaced |
| Reconcile after a restart | `references/reconcile.md`, plus `references/reseat.md` | The app or Paradev restarted or updated; a re-seat left a second tab |
| Archive a workspace | `references/archive.md` | The close-out conditions in `orchestrator` § *One workspace per slice* hold |
| Close out the effort | `references/archive.md` (§ Closing out the effort) | The core's effort close-out reaches its archive steps |
| Mark open questions on your row | `references/mark.md` | At boot by hand; the preset's hooks run it at the question tool, after each `orch-questions` call and at every turn end |
| Close a terminal | this file, § Close through the pane | Every operation above ends in it |

## Close through the pane

Run `orch-close`; it is the one checked way to close a terminal or a pane or to archive a workspace:

```
orch-close --dir <records> --token <yours> --workspace <id> --terminal <terminalId>
orch-close --dir <records> --token <yours> --workspace <id> --pane <paneId> [--keep-terminal]
```

Add `--continuation <path> --session <id>` for your own predecessor (the `close:` line `orch-own-workspace` prints
already carries them), and `--dry-run` to see the verdict without acting. It judges the target against the roster and
the address AND against what the host lists right now (the target must be live in its workspace; your own terminal is
never closable), then does the three steps below itself:

1. It finds the pane whose terminal is the one you're closing (`panes list`).
2. If a pane shows it, it runs `panes close --pane`. That ends the terminal too, **even when a second pane shows the
   same terminal** (observed once, on a plain shell with two panes in separate tabs: the survivor stayed in `panes
   list`, but its terminal was gone from `terminals list` and `terminals read` errored). So never close one of two
   panes on a terminal you mean to keep. If no pane shows it (it was never made visible), it runs `terminals close
   --local` and checks that `status` reads `disposed`.
3. It re-lists (`panes list` and `terminals list`): the closed terminal is gone. A pane pointing at a gone or exited
   terminal is a dead pane; it closes the second pane of the terminal it just closed and **reports any other dead
   pane, never closing it:** it may be the owner's.

Exit 0 is done and re-listed; 1 a `superset` call failed; 2 bad input; 3 refused; 6 the close ran and the re-list
disagrees (look before any retry). A refusal prints `refused: <the failed condition>` and `partner: ! <the raw
command>`: that line is for your partner to type at your prompt, never yours to run. The other two forms: `orch-close
--dir <records> [--token <yours>] --archive <workspace id>` (a clean worktree on a roster row, or any tagged workspace
once the address is `closed`; no token needed then; a session workspace's folder also holds nothing beyond the
host's empty first commit, `references/archive.md` § A session workspace; while `online`, no live terminal or chat session in the workspace:
close the seat's first, the archive closes the seat's idle setup terminal itself (`references/archive.md` condition 5), and its refusal's `partner:` lines close any other) and `--archive <your workspace id> --own` (closed address
only; it clears your tags first, since an older CLI's archive ends your session). An archive prints a `worktree:` line
and a `branch:` line saying what it left (`references/archive.md`). **A probe workspace** (a throwaway one a seat or
you made, on no roster row): create it with `--agent` in one call, record its terminal with `orch-roster launched
<terminal> of=<name> workspace=<id>`, and archive it with `orch-close --archive` alone, while its launch terminal is still open: the archive closes that terminal
itself. A `--terminal` close first, or a workspace created without `--agent` and given one later, leaves the archive
refused (`references/archive.md` § A probe workspace).

`orch-close` enforces this rule: close only terminals on your records (the roster file's `seat` rows, a `retired` row's
terminal, a `retired-terminal` row with `seat=`, or one `orch-roster launched` row's terminal within 30 minutes of the
row, or, by the archive of a probe workspace, the launch terminals it lists, or, by the archive of a seat's workspace,
the idle setup terminal the row records as `setup_terminal=`, `references/archive.md` condition 5); the one other case is your own predecessor's, once positively identified (`references/reconcile.md` § *Your own
workspace*). A session you don't own is hands off, even when it looks idle.

A Bash hook of this plugin watches for the raw destructive verbs (closing a pane, a terminal or a chat session,
archiving or deleting a workspace, stopping the host) in a session an orchestrator records folder names. For now it only logs them (one line in the plugin's data folder, which the partner reads); once it refuses, its message names
the `orch-close` form and a `partner: ! <command>` line, which is the partner's to type, never yours. A call that only
mentions the text of a verb (a note, a commit message) is not a close: write that text with the Write tool, not on a
command line the hook reads.

## Quick reference

| Step | Command (all `--json`) | Read first |
| --- | --- | --- |
| Name and tag your own workspace | `superset workspaces update <id> --local --name '[orc] <domain>' --tag <domain>`, then the mark (never type a `? ` yourself) | `references/create.md` (step 1), `references/mark.md` |
| Mark your row while questions are open | `orch-workspace-mark --dir <records> --token <yours>` (by hand at boot, after a name or tag fix, or when a hook printed that it failed; the hooks run it otherwise) | `references/mark.md` |
| Find an existing workspace | `superset workspaces list --local --tag <domain>` | `references/create.md` |
| Create | `superset workspaces create --local --project <p> --name <domain>-<slice> --branch <b> --skip-branch-prefix --tag <domain> --agent <preset> --model <id> --prompt "Read <path> and follow it."` | `references/create.md`, `references/reseat.md` |
| Create a session workspace (a seat that needs no repository) | `superset workspaces create --local --session --name <domain>-<slice>`, then `superset workspaces update <id> --local --tag <domain>`, the row, then `superset agents create --workspace <id> --local --agent <preset> --model <id> --prompt "Read <path> and follow it."` | `references/create.md` (§ A seat that needs no repository: a session workspace), `references/reseat.md` |
| Re-seat a seat | `orch-seat-reseat --dir <records> --seat <name> --model <id> --continuation <path> --token <yours> --no-seat-work` | `references/seat-reseat.md` |
| New session in a workspace | `superset agents create --workspace <id> --local --agent <preset> --model <id> --prompt "Read <path> and follow it."` | `references/reseat.md` |
| Read a screen | `superset terminals read --workspace <id> --local --terminal <tid>` (the `text` field) | `references/reseat.md` (step 1 says what a screen is evidence for) |
| Wait for the banner | `superset terminals wait --workspace <id> --local --terminal <tid> --match 'Claude Code v[0-9]' --timeout 120` | `references/reseat.md` |
| Show a terminal | `superset panes new-tab --workspace <id> --terminal <tid> --json`, then `superset panes focus --workspace <id> --pane <paneId> --json`; if `new-tab` reports no pane layout, `superset workspaces open <id> --local` (it brings the app to the front), then list the panes again and retry `new-tab`, up to 5 times, 1 s apart, focusing a pane that now shows the terminal instead; retry only while `new-tab` still reports no pane layout, and after any other failure list the panes and focus one that shows the terminal first (`references/create.md` § Make a session visible) | `references/create.md` (§ Make a session visible) |
| Reconcile after a restart | `panes list` + `terminals list` per `seat` row of the roster file and your own; close by pane only a recorded retired terminal (a `retired` / `retired-terminal` row) (or your predecessor's, once positively identified); leave a row's `setup_terminal=` to the archive; report the rest | `references/reconcile.md`, `references/reseat.md` |
| Close | `orch-close --dir <records> --token <yours> --workspace <id> --terminal <tid>` (or `--pane <pid>`) | this file, § Close through the pane |
| Archive | `orch-close --dir <records> --token <yours> --archive <id>` after the close-out gate and the seat's terminal closed | `references/archive.md` |

## Common mistakes

| Mistake | Instead |
| --- | --- |
| Treating `alreadyExists: true` as "nothing happened" | Your agent is already running in that workspace. List its terminals; if it isn't yours, close the one you started and tell your partner |
| Re-seating on the agent-state field alone | Read the screen for an empty prompt or a queued line, and decide prompt text from the turn |
| Clearing the prompt box so the read passes | Hold and tell your partner; the clear destroys their draft |
| Closing the predecessor before the read-back | Close it after a good read-back; until then it is your fallback |
| Running the five steps by hand when `orch-seat-reseat` is on PATH | Run the command: it holds the gate, the read-back, the close and the row in one process. The by-hand steps are for an install without it, or to finish after exit 4 to 7 |
| Messaging a seat by terminal id | Once a seat's name and ref are on the roster, message it by `<name> [<ref>]`: a terminal id names a pane a re-seat or restart reuses, so the message lands in the wrong session or none. The one send by terminal id is the create's prompt-landing step (`references/create.md`), before any name exists |
| Predicting a successor's name (`-02`) | Names carry a random suffix; take it from the session's own `ListAgents` line |
| Switching a seat's model with `/model` | A fresh session with `--model` |
| Closing a terminal because it isn't a `seat` row's terminal | Paradev records no creator: `orch-close` closes only ids recorded on your records, and reports the rest |
| Closing with a raw `superset panes close`, `terminals close` or `workspaces archive` | `orch-close`: it judges the id against the roster and the live listing and re-lists. A refusal's `partner: ! ...` line is your partner's to type |
| Opening a second pane on a terminal a pane already shows | `panes list` first; closing either pane ends the terminal and strands the other |
| Typing `? ` into a workspace name, or fixing the name and leaving the mark off | The mark owns the prefix: run `orch-workspace-mark` after any name or tag fix. A partner's rename between its read and its write is overwritten |
| Archiving at "ready to merge" | Archive after the merge is read from the forge |

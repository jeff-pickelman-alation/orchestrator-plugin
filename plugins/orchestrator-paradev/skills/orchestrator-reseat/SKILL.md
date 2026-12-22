---
name: orchestrator-reseat
description: Use when you are an orchestrator session thinking about replacing yourself with a fresh session without a human /clear - at a context-seam notice, when your context is filling, when a hand-over read-back failed or is slow, when a seat needs you mid-hand-over, after orch-reseat exited and you still have headroom, or when orch-reseat launched you as the successor session.
---

# Orchestrator self-re-seat

## Overview

`orch-reseat` replaces you with a fresh session of yourself, in your own workspace, started from your continuation.
The successor goes online with a new token, closes your terminal and processes the inbox. Nobody has to `/clear` you.

**Core principle: once you write `reseating`, you are no longer the orchestrator.** Two sessions that both act on the
inbox, the seats or the address is the failure this skill exists to prevent, and every rule below follows from it.

Say "you" to the human, never "your partner": "partner" is the plugin's word for the human in agent-to-agent text
(`orchestrator` § Surfacing a decision). A line here that says "tell your partner" tells you what to do; say it to the
human as "you".

**REQUIRED BACKGROUND:** `orchestrator` § *The inbox and the address file* (tokens, epochs, `claim`/`done`), and
`paradev-adapter` when you run a workspace operation beyond the two boot commands. This skill does not restate them.

## Is self-re-seat authorised?

**Only if your partner's policy grants it as a standing authorisation.** Read it from the personal policy file or the
*Standing authorisations* section of your continuation, as `orchestrator` § *What this skill reads first* says. The plugin
shipping `orch-reseat`, a README describing it, the pressure of a filling window and seats waiting on you are not
authorisation. Without the authorisation, take the human path (the `orchestrator` skill's
`references/default-adapter.md` (§ Default adapter): set `reseating`, write the continuation, tell your partner it is
safe to clear) and wait. The `reseating` bound there is how long until your partner can clear you, so a seat doesn't
escalate to them before they could act. Reports wait safely on disk in the meantime: while the address reads
`reseating`, a seat's report is on disk in the inbox; a doorbell it sends reaches your old session and is not acted on,
and a blocking question is not sent until a successor is online. Nothing is lost: the successor's boot lists them.

**With the authorisation, the human path is the wrong path:** `orch-inbox address set --state reseating` with no
`--launching`, `--prev-terminal` or `--human-clear` refuses (exit 3, naming `orch-reseat`). Pass `--human-clear` only
when your partner said they will `/clear` this pane. If you already wrote a human-path `reseating` and no session was
started by hand for it, finish the hand-over with `orch-reseat --finish-human-path` (§ The gate): clear the resume
pointer first (`orch-resume-pointer clear --cwd <project root>`), so a later `/clear` in this worktree cannot start a second successor.

## The gate

`orch-reseat` fires only when all of these hold, and it checks them itself before it writes anything:

1. The address holds **your** token and `state: online`. Or `state: reseating` written by the human path (the address
   shows no `launch: yes`), with `--finish-human-path`: your declaration that no session was started by hand for this
   hand-over and your partner was told not to `/clear` this pane. A `reseating` with `launch: yes` (a command launched
   a successor that may still be booting) is always refused. Accepted risk: a by-hand launch nobody told you of; the
   epoch compare-and-swap and the successor boot's takeover warning fence it.
2. **Nothing of yours is running:** no background task, no `Monitor`, no subagent. A recorded watch is stopped first,
   as below, so that this is true. You declare it with `--no-background-tasks`; the command can't see your tasks, so
   the declaration has to be true.
3. Your continuation lints clean (`orch-continuation-lint --kind orchestrator`), written after your last `done`. `WARN`
   lines do not count: `OK` with `WARN` lines is clean. `orch-reseat` prints each one on a passing gate, and your
   successor prunes at its first boundary after boot.

**You may not make the gate hold by force.** Any task that looks hung is still running. Stopping, killing or declaring
absent any task that is not a recorded watch, so that you can fire, hides a state your successor needs. A hung task
that is not a recorded watch means: **hold, and tell your partner**, with what it was doing and since when. While you
hold, start nothing new. If the task ends on its own while you still have room, the gate holds and you fire then.

**A recorded watch may be stopped before you fire, hung or alive.** A recorded watch is a task that meets (a)-(d),
judged from the command you launched and can quote, never from how the task looks: (a) it is one whole command, with
no step after the wait that acts (no `&& gh pr merge`, no `&& orch-notify`); (b) everything it would report is a level
that one later command re-reads from the forge or disk, or its baseline is in a state file on disk (`orch-pr-watch
--watch` qualifies; a loop that holds its baseline in memory, such as "new since" or "flips", does not); (c) it changes nothing but its own state file
and log, takes no lane and is not a subagent; (d) before stopping it you read its output so far and record what it
already saw. Then, in this order: stop it with `TaskStop`; in a later tool call confirm that it returned success and
`ps` shows no process of its command (for `orch-pr-watch`, also that a read of the PR shows `watch=exited ...`, not
`running` or `silent`; `unrecorded` proves nothing); write the
continuation's *In flight* (what was watched, the re-check command, "re-arm with a deadline if still pending", what it
had already reported); lint; fire. A task stopped with `TaskStop` was observed to send no turn-starting exit
notification (`docs/platform-notes.md` § Waits and wakes); if a turn starts anyway, act on nothing and say you are
re-seated. Your reply says it was stopped and names
the re-check. Reason: the successor re-reads the result (`orchestrator` § Planning the clear), so stopping it loses
nothing, while holding idles the effort until it ends.

## When to fire

| Situation | Do this |
| --- | --- |
| Soft tier, authorised | Re-seat at your next boundary, once the gate holds |
| HARD STOP tier, authorised | Write the continuation, then re-seat at the **first** moment the gate holds, even mid-stage. Don't finish the stage first: a claimed-but-not-done item resurfaces for your successor as `reconcile`, which is what that state is for |
| HARD STOP tier, the gate can't hold (a task still running that the recorded-watch exception does not cover) | **Never fire.** Tell your partner why, and print your continuation's absolute path as the **last line** of your reply |
| A plugin update installed (the status line shows an "Update installed" notice; its wording varies by harness version) | A trigger to judge at a boundary, not to fire on at once: judge it (the `orchestrator` skill's `references/plugin-update.md` (§ A plugin update is a re-seat trigger)). When it touches your next stretch, re-seat then, once the gate holds |
| Not authorised | The human path; never `orch-reseat` |

Run it with `--dry-run` first when you are unsure of the arguments: it runs the whole gate (a refusal exits 3 with the
real run's message, so a dry run never passes what the real run refuses), prints `gate: ok (online)` or `gate: ok
(finishing a human-path reseating)` and every command, runs none that writes or launches, and does run the model check (read-only), saying `model check: accepted`, `rejected` or `not run (<reason>)`
(on a launcher that takes any model: `not run (launcher does not validate models: CLI <version>); the banner read-back
checks it`, since only a real launch can show the model). A real
run takes up to the three timeouts together (about 9.5 minutes at the defaults, 570 s: launch 120 + banner 120 + 30 +
online 300); give the shell call a 600000 ms timeout. The command refuses a sum over 570 s (exit 2, `--dry-run`
included), so keep any override's total under that. The gate's, the model check's and the poll's own calls ride on top
(up to 140 s when every one hangs, more when a model read-back closes the successor), so a very slow run can still
outlive the shell call: see the background row below.

```
orch-reseat --dir <records> --workspace <your workspace id> --agent <preset> --model <a model name the launcher accepts> \
  [--effort <level>] --prompt-file <continuation> --token <yours> --no-background-tasks --domain <domain>
```

`--domain` titles the successor's session `[orc] <domain>`, so `ListAgents` and seats see that name, not the
continuation's path. It is the effort's domain, the value the successor passes `orch-own-workspace` in its boot, so
read it from your own continuation (the Roster section names it; write it there if it does not). Leave it off when
the effort has no domain; a domain outside letters, digits, `.`, `-`, `_` and
inner spaces gets a warning and no title, and the re-seat goes on. With a core plugin older than the title hook the
successor gets no title (the marker stays plain text at the end of its prompt) and the re-seat goes on.

Pass `--effort` with your policy's `deciding` level when it has an `effort-tiers` line (an orchestrator's next stretch
is deciding). Without the line, leave it out: the command carries your own session's level (`$CLAUDE_EFFORT`, which
Claude Code sets in your shell) and says so in an `effort:` line, so the successor runs at yours. With `--effort` or a
carried level, an `effort read-back:` line reports the banner's ` with <level> effort` tail where the model read-back
reads the banner; it is never a close.

Pass the model by a name the launcher accepts (the one the policy names: no provider or region prefix, so not the id your
own session reports if that carries one), so the successor runs on the model the next stretch needs, never on whatever
default the launcher has. `orch-reseat` checks the name BEFORE it writes `reseating`: a prefixed id, or a name the
launcher's own list lacks, is refused with exit 2 and nothing written, and the error prints the accepted names.

A launcher that takes any model (Paradev CLI 2.0.20 and later, read from `superset --version`) has no list to read
and would start a session for the probe, so none runs. The check moves after the launch: the successor's banner shows
a model Claude Code recognises by its display name and one it does not as given, with an `isn't recognized` notice.
That notice, or the name as given, on two reads in a row closes the successor and exits 4 (`reseating` stands), unless
the address shows the successor online by then: it is not closed, and the run exits 7 (§ After `reseating`: you only read back). One that goes
online between that read and the close can still be closed; the exit 4 line then says so. A
recognised name that shares no word with `--model` (`default` reads `Opus 5.5`) is printed for you to judge, and the
hand-over goes on; so does a banner whose model row cannot be read within 20 s, said in a `model read-back: not read`
line. This read-back proves only that Claude Code knows the name, never which version runs.

Pass `--no-model-check` only when the message says the list or the launcher's version could not be read, and only
with a name you know the launcher takes (an alias the policy names); never after a rejection. A probe that started a
session is closed by the command, which then checks the banner as it does from 2.0.20. After an `isn't recognized`
exit 4 from `orch-seat-reseat` (the seat untouched), the one other case: your partner confirms the name is served (a
model newer than this Claude Code). The same exit from `orch-reseat` leaves `reseating` standing, so you stop as its
exit-4 row says; any retry is your partner's to start. `--no-model-check` skips the launcher check and the banner
read-back; it does not skip the prefixed-id refusal. In `orch-seat-reseat` the same rule holds, with one more case: there a banner whose model row
cannot be read before the prompt lands fails closed (exit 4, the seat untouched), and that message is one too.

## After `reseating`: you only read back

`orch-reseat` writes `reseating` (with the bound and your terminal id), launches the successor, and waits until both
the successor's screen shows the Claude Code banner **and** the address file shows a new epoch at `state: online`.
That read-back is your last act. From the moment `reseating` is written:

- **Act on nothing.** No `claim`, no `done`, no dispatch, no reply to a seat, no `address set`. Your claims are
  refused anyway; a reply or a dispatch isn't, which is exactly why you mustn't send one.
- **Never reclaim `online`,** not even to back out of a launch that seems to have failed. A successor you can't see
  may be booting, and two `online` holders is the split-brain. The one exception is the command's own, never yours:
  `orch-reseat` exit 6, after it closed the only successor it launched, the re-list showed that successor gone, and the
  address still read your `reseating` with its launch at that epoch (never in a run that began by finishing a
  human-path reseating). It writes `online` at the next epoch, so a late `orch-boot` of the closed successor is
  refused as stale.
- **Never launch a second successor** and never close the successor's terminal. `orch-reseat` itself closes one whose
  banner says Claude Code does not recognise the model; that is the command's act, never yours.
- **Don't close your own terminal.** The successor closes it through its pane, after it is online.

| `orch-reseat` exit | Meaning | Do this |
| --- | --- | --- |
| 0 | Successor online at a new epoch | End your turn. Issue nothing further, not even a `done` you forgot: the successor reconciles it. **Your reply's LAST line is your continuation's absolute path, nothing after it:** your successor closes your terminal by what it finds: that path as your finished turn's last line, or the address naming your terminal and your successor online (the hand-over path), so keep the path last either way |
| 2 | Bad arguments (timeouts summing past 570 s included), a model the launcher does not accept (or a check that could not be made, or one that started a session it could not close: the error names it), or a command missing from `PATH`; nothing was written | The address is as it was: still online, or, for a `--finish-human-path` run, the human path's `reseating` stands and you still act on nothing (§ After `reseating`: you only read back). Fix what the error names, or hold |
| 3 | The gate refused; nothing was written | The address is as it was, as for 2. Fix what the refusal names, or hold |
| 4 | Launched, but the read-back failed (no banner; the banner said Claude Code does not recognise the model, and the command closed the successor; or no new epoch in time: the successor's `orch-boot` waiting at its permission prompt is one cause, since it asks unless permissions are bypassed); or the `reseating` write timed out and its outcome could not be read, or another session now holds the address (nothing was launched) | Leave `reseating` standing. Tell your partner in your own reply (not a message to a seat): the successor's terminal id (none if nothing was launched; say when the command closed it), the item paths anyone is waiting on, and that the bound runs out at `since + bound_minutes`. Print your continuation's path last. Then stop |
| 5 | The launch command failed, or hung past `--launch-timeout` (default 120 s) | As for 4: leave `reseating`, tell your partner, stop |
| 6 | The banner said Claude Code does not recognise the model; the command closed the successor and took the address back `online` at the next epoch, with your token | You hold the address again, at a new epoch, and no boot read the inbox for you: run `orch-inbox list --dir <records>` and act on every row, `pending` (reports seats wrote while the address read `reseating`) and `reconcile` (an item you claimed before the run is under the old epoch now: claim it again before its `done`). Re-arm, with a deadline, any recorded watch you stopped for the gate (your continuation's *In flight* names it). Then go on with your stretch. Tell your partner the model name was not recognised, and re-seat later with one the policy names |
| 7 | Handed over, the model unconfirmed: the successor went online while the banner's `isn't recognized` read stood (one read or two, with no recognised read since), so the command closed nothing and reclaimed nothing | The successor holds the address: act on nothing, as for 0. Tell your partner in your reply which model you asked for (`--model`) and what the `model read-back:` line said the banner showed, so they can check the successor's model. **Your reply's LAST line is your continuation's absolute path,** as for 0: the successor closes your terminal by it |
| none: the shell call reports it is still running in the background | The call outlived its limit | Do nothing else. Treat its eventual exit by this table, and never start a second `orch-reseat` |

**A seat asking you a question during the hand-over gets no answer from you,** however easy it is. Its question is
an inbox item; the successor answers it. If nobody comes online in time, the seat's `wait-online` exits 2 at the bound
and the seat escalates to your partner itself.

## The successor's boot

If `orch-reseat` launched you, read only this section: the rest of the skill is the predecessor's. Run its steps in
order before the continuation's Next step.

The successor is a fresh session reading the predecessor's continuation; `orch-reseat`'s launch prompt tells it to run
this boot before the continuation's Next step. It boots in this order (online before the close), and
needs no `paradev-adapter` text for it:

1. `orch-boot --dir <records> --name <name> --ref <ref> --live-seats <n>`, the name and ref from the first line of
   `ListAgents` (`This session is <name> [<ref>]`). It mints the token, goes online and reads the inbox and the
   questions. It asks for permission unless permissions are bypassed (`orc-settings` keeps it asking), and your
   predecessor's read-back waits on that yes. Process what it prints as `orchestrator` § *The inbox and the address file* says (`reconcile` rows
   included; `answered` and `orphan-withdrawn` question rows are acted on like `reconcile` items). Exit 3: re-read and
   stop. (When it prints a standalone `->` line about the workspace backend's own-workspace step, that is step 2.)
2. `orch-own-workspace --dir <records> --continuation <your continuation's path> --domain <domain> --wait 240`, with
   the Bash call's timeout above the wait (300000 ms). It reads your own workspace and classifies your predecessor's
   terminal. Act on each `->` and `close:` line: it prints the close command, never runs it, and the close is done
   only when a run prints no `close:` and no `running` line. Report every `report:`, `other terminal` and `dead pane`
   line to your partner. A `report:` line whose close or keep is your partner's decision is asked as a question (`orchestrator` § Surfacing a decision), not reported in prose. Never message a predecessor. Always pass `--continuation` here: a successor was started from one, and without it the
   `by: screen` path is off (a predecessor that wrote no `reseating`, or one whose session is not located, has no
   `prev_terminal` or `prev_session` that names it, so it is not a candidate unless a roster row names it, and its tab
   stays open). The address's
   `prev_session` is a candidate too: `orch-roster locate` names the terminal that session runs in now (the core's
   session state and Claude Code's own session registry must agree), so a predecessor started by hand or resumed
   after a restart is found by its session id; a `note:` line says why when it is not located. A `finished` close has three independent paths, and its `by:` line says which. By
   `screen`: the predecessor's last turn began before your online stamp and ended within five minutes after it, while
   the stamp is under 12 hours old, with the continuation path on its screen (a feedback survey line pair, an idle-compaction block, a resumed session's `Background shell command didn't finish before the previous session ended` line, which prints a `restored:` line under `by: screen`, or the right-aligned harness lines (a notice, the usage-credits line, the auto-compact hint, the wrapped idle-subscription notice), a resumed session's `∷ Copied to <address>. The original stays with the account that started it.` line, after the
   `✻` line is accepted; the input box's top rule may carry the session's title). By `hand-over`: the address's
   `prev_terminal` or the terminal its `prev_session` is located to names the predecessor (the Me line alone does
   not; after a hand-over started by hand, `handover_by: hand`, the `prev_terminal` counts only when it is the located
   terminal; two live targets that differ close neither), the address is `online` for your session id (`$CLAUDE_CODE_SESSION_ID`, or `--session`) and its `handover_since` (the
   time your token went online over the reseating) is under an hour ago,
   and its screen is not running and ends idle at the input box on two reads a few seconds apart; the text above the
   box is ignored. A read that lost the box's rules (a hidden terminal's buffer) still closes by `hand-over` when the pane
   listing reports the predecessor's agent `idle` before the first read and again after the second, two reads match, the
   continuation path and its `done` line are on the screen with nothing after it but a resumed session's `Background shell command didn't finish before the previous session ended` line (this path prints no `restored:` line), an idle-compaction block, a survey pair, the `Copied to` line and the right-aligned harness lines above (a
   recap block reads `other`), and the footer names no shell, task or monitor and never says `esc to interrupt`;
   otherwise its `hand-over:` line says `input box rules missing from the read`, and one run after the workspace is shown in the app
   with the pane in view may close it. An exit 4 or 5 predecessor is closed this way once you are online, which is what it was waiting
   for; a predecessor that wrote no `reseating`, or whose session is not located, still needs the screen path. What neither path closes reads `other` (its `reason:` and `hand-over:` lines say why) and goes to your
   partner to close. Accepted risk: an owner who resumes the predecessor and leaves it idle at the prompt within the
   hour of the hand-over (`handover_since`, which no later write moves) has it closed. By `older orchestrator`: an
   EARLIER orchestrator's terminal (not your direct predecessor), named by a roster `retired-terminal` row with `handed=`
   (`orch-roster me` writes it only for a terminal that was the address's `prev_terminal`; rows without it read `other`),
   with the address `online` for your session, an idle screen with an EMPTY prompt row and an idle agent on two reads, and
   no other roster row or records folder naming it; it has no age bound, and its `close:` line goes through `orch-close`
   like the others. An address
   with a `prev_terminal` and no `handover_since` (written before the field) gets the screen path only.
3. `orch-roster me --dir <records> --name <name> --workspace "$SUPERSET_WORKSPACE_ID" --terminal <own terminal>`, after step 2 has read the predecessor's terminal, so the
   `retired-terminal` row it writes keeps the predecessor a candidate. `orch-own-workspace` prints the whole line
   (`roster:`), with your own terminal and, when one pane shows it, `--pane`; pass `--pane` yourself only for that pane
   (a terminal shown in no pane yet gets no `--pane`: re-run `orch-own-workspace` once its tab is open for the new line).
   When it prints `own terminal: unknown` there is no `roster:` line: leave `--terminal` off, never guess one; the
   predecessor's ids are dropped, and a later `me` with the real id corrects the row.
   A changed terminal without `--pane` drops the old pane. With `--terminal` left off while the stored one is the
   address's `prev_terminal`, `me` drops the predecessor's `terminal=` and `pane=` and writes its `handed=` row. The continuation's *Roster* has a `Roster file:` line naming
   the file, which the lint reads.
4. `orch-workspace-mark --dir <records> --token <yours>`, after applying any name or tag fix it printed.

**When your partner asks about work your predecessor did, search the records before re-running it.** Its full
conversation is the transcript of the session `orch-boot`'s `previous:` line names (`session=<id>`); name that id when
you report the close. Read it only through a subagent or one filter command that prints the last assistant texts
matching a word, never a `Read` of the file: it runs to hundreds of KB.

Run `orch-continuation-lint --kind orchestrator <your continuation>` once after boot: the launch prompt does not carry
the predecessor's size WARN. If it WARNs on size, prune at your first boundary, while the window is empty
(`context-continuation` § Clear and resume).

## The bound

`reseat_bound_minutes` (this plugin's `userConfig`) is how long a `reseating` may stand before seats stop waiting.
`orch-reseat` writes it to the address file. If your partner set a value other than the default, pass it as
`--bound-minutes`: a configured option may not reach the command. Past it, each waiting seat's `orch-inbox address wait-online` exits 2 and
the seat tells your partner. Nobody else extends it or resets it.

## Red flags: you are about to break split-brain

- "The question is easy, I'll just answer it" while `reseating` is written
- "The read-back failed, so I'll set myself online again"
- "The task is obviously hung, I'll stop it so the gate passes" (a task that is not a recorded watch)
- "I still have headroom, one `done` won't hurt" after the successor is online
- "The plugin ships the command, so I'm allowed to use it"
- "Let me finish this stage before I re-seat" at the HARD STOP tier

## Common mistakes

| Rationalisation | Reality |
| --- | --- |
| "Seats are waiting; my partner would want me to re-seat" | Only a standing authorisation in the policy says so. Reports wait on disk |
| "I'll roll back to `online` since the successor never started" | You can't know it never started. Leave `reseating`; your partner decides |
| "Killing a hung monitor is cleanup" (a monitor that is not a recorded watch) | It manufactures the gate. Hold and tell your partner |
| "I'll message the successor about the leftover claim" | It lists it as `reconcile` itself. Your message is one more act after you stopped being the orchestrator |
| "I'll close my own terminal to tidy up" | The successor closes it through the pane once it is online; closing it first loses your read-back |

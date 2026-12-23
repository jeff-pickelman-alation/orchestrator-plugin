# Reconcile after a restart

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Reconcile after a restart

Run this when the app or Paradev was restarted or updated (core's boot step names the trigger), and after any re-seat
that left a second tab. A restart can resume a retired seat's session in the live seat's worktree, leave a retired
seat's idle shell tab, or leave a roster terminal dead. Paradev records **no creator** for a terminal (`terminals
list` gives id, createdAt, title, customTitle, attached, exited; a pane's `agent` field was null for owner-opened and
orchestrator-opened tabs alike), so nothing on the screen says whose a terminal is. **Off the records means the
owner's.**

**A restored session keeps its old context** (it may be well past its seam): never dispatch into a RETIRED seat's
restored session, or one past its soft seam, or one whose context you cannot read. Re-seat it as a fresh session
(`references/reseat.md` § *Re-seat a seat*, under the same authorisation as any re-seat; a retired seat's session is handled by step 2, never re-seated). **The one exception is a live
seat's own latest session** that step 3 positively identifies and that is under its seam (the context figure on its
screen, read now and stamped, with no soft seam notice shown): it is adopted and woken by one message (step 3), whether it resumed in a new terminal or in the seat's own roster terminal. Where the context cannot be read, or the soft seam notice shows, adopt the row and re-seat; send nothing.

For each `seat` row of the roster file, re-run it until a pass changes nothing:

1. `superset panes list --workspace <id> --json` and `superset terminals list --workspace <id> --local --json`.
2. Sort every terminal into one of four:
   - **The roster terminal** of that workspace's live seat: keep it. Check `exited: false`.
   - **The setup terminal** a `seat` or `retired` row of that workspace records as `setup_terminal=`: leave it for the
     workspace's archive, which closes it once it is idle and the only live terminal (`references/archive.md`
     condition 5). `orch-close --terminal` refuses it.
   - **A terminal whose id you recorded as a retired seat's** (a `retired` / `retired-terminal` row, not a guess from its title):
     read its screen (`terminals read`). If it runs a retired session, or is that seat's idle shell, close it with
     `orch-close` (§ *Close through the pane* in `SKILL.md`). Never send to it first.
   - **Any other terminal:** presumed the owner's. Leave it, and report its id, title and what its screen shows. A
     bare shell, an idle prompt and "not the roster terminal" are not reasons to close it. **A restart can resume a
     retired seat's session in a new terminal whose id you never recorded.** If its screen shows a retired seat's
     session, it is still not yours to close: tell your partner it is a second session in that worktree, and close it
     only on their word (it may be an owner's `claude --resume`). Never send to it.
3. **A roster terminal that looks dead** (`exited: true`, or gone from the list): before any `agents create`, read each
   unrecorded terminal in that workspace. If one shows the live seat's own session (it resumed in a new terminal),
   confirm it is the seat's and not the owner's `claude --resume` of that session (Paradev records no creator): its
   session name, from the first line of its own `ListAgents`, matches the `seat` row's `session` key, or your partner says so. Only
   then adopt it (`orch-roster set <name> terminal=<id> session=<name>`, keeping the row's `workspace=`, by which the
   adopted session registers) instead of creating a second session; if you can't tell, hold and ask your partner
   before any create or send. A row whose `session` is `pending`, or a resumed session under a new name, has nothing
   to match: that is the "can't tell" case, so ask your partner once for all such seats; a screen that looks right is
   not identification. Before adopting, check that no other process holds that session or the worktree: an `ambiguous(<n>)` activity on
   the seat's check-in row, or your partner saying they resumed it, blocks the adoption and goes to them as a question. **Wake an adopted seat with one message, only after the seam read above shows it under its seam,** that says its terminal was restarted and tells it to find
   what was cut off (its screen and task list), to check for an in-place change before re-running anything, and to take
   any machine-wide lane as on any run; it is not told what was killed, which you do not know. An interactive seat
   (`role=interactive` or `role=brainstorm`) is adopted and not messaged: tell your partner. When none shows the seat's session, create a fresh
   session in the same workspace from the seat's continuation or dispatch (`references/reseat.md` § *Re-seat a seat* steps 2-3), then close
   the dead pane. Read the seat's work back from the worktree, not from the dead session.
4. `orch-roster set` per seat with the new session names and terminal ids, then re-list as in § *Close through the pane* in `SKILL.md`
   step 3. The pass is idempotent: it closes nothing that a second run would have to close, and a resumed session
   present or absent gives the same result.

### Your own workspace

The reconcile covers the workspace you run in as well as your seats'. A restart or a re-seat started by a human can
leave your predecessor's terminal beside yours. The roster file's `orchestrator` row is your own terminal and workspace, written by `orch-roster me --name <name> --workspace "$SUPERSET_WORKSPACE_ID" --terminal <own terminal>` (`orch-own-workspace` prints the line)
(`orchestrator` § *Seat ownership*) at every boot, after the own-workspace step, so you can tell yours from the rest.

`orch-own-workspace` (`paradev-adapter` § Boot: your own workspace) does the reads and the classification of steps 1-3
for you: it prints the `orch-close` command where these rules allow one and never runs it, and every rule below still
holds. A terminal named only by its screen (no record, no continuation path) is your partner's: `orch-close` refuses it.
Where its class and step 3's list differ, its class decides: it reads a session that exited to a bare shell as `other`
(reported, not closed) until a real capture of one exists.

1. Do it after your own boot is done (token, `online`, `list`), never before. `panes list` and `terminals list` for
   your workspace; leave your own terminal alone.
2. **A predecessor's terminal is positively identified only by being recorded** (the roster file's `retired-terminal` rows, or the
   address file's `prev_terminal`), **or by its last turn printing the continuation path you were started from.**
   Nothing else on the screen says whose a terminal is. Never a terminal on your live roster. Check a recorded id
   against `terminals list` first; a row whose `terminal` is absent identifies nothing. The address's
   `prev_terminal` is the stronger record: it is written by the predecessor's own re-seat and cleared on a later boot
   over a non-reseating address, so it names a hand-over to the session that read it, not an old one. An EARLIER
   orchestrator's terminal is identified by a roster `retired-terminal` row with `handed=` (written by `orch-roster me`
   only for a terminal that was the address's `prev_terminal`); a row without it identifies nothing. The address's
   `prev_session` identifies a terminal too, by `orch-roster locate --session <prev_session>` (`located <terminal>`:
   the session state and Claude Code's session registry agree that this session runs there now), which finds a
   predecessor started by hand or resumed after a restart. After a hand-over started by hand (`handover_by: hand`),
   the `prev_terminal` alone is not the stronger record: only the located terminal is.
3. **Close it with `orch-close`, with no question,** only when it is positively identified AND its screen (`terminals
   read`) shows one of: an exited session, a bare shell, that predecessor's finished turn ending with the
   continuation path you were started from (a feedback survey, or an idle-compaction block, after the turn's `✻` line is accepted), **or, when
   the address's `prev_terminal` (not after a hand-over started by hand, unless located there) or the located
   `prev_session` names it, and no other such terminal is live, the address is `online` for your own session id with a `handover_since` under an hour old and the
   screen is idle at the input box** (not running, a short footer, no dialog or selection, unchanged across two
   reads: the hand-over path, whatever else the screen shows above the box). Say each close in one line. Anything
   else (a running turn, a dialog, an unidentifiable terminal, a Me-line-only terminal whose screen is not the strict
   form) is reported with its id, title and screen, not closed. A resumed predecessor that is idle at its prompt
   within the hour is closed by the hand-over path: accepted, since its transcript survives. An earlier orchestrator's
   `handed=` terminal that is idle with an empty prompt and an idle agent is closed at any age (`orch-own-workspace`
   says `by: older orchestrator`): accepted the same way.
4. **Never message a predecessor.** `ListAgents` can show an exited one as `idle`. With no address file, nothing
   fences a live predecessor: report it, and rewrite every live dispatch's report-to to your own address before you
   send anything.
5. Restarting in the **same** pane leaves no predecessor terminal behind; there is nothing to close.

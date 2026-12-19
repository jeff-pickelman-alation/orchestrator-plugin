# Re-seat a seat

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Re-seat a seat

Use the replacement protocol in `orchestrator` first (draft, the seat validates, "safe to clear" as its own message,
nothing in flight). Re-check each of those right before acting, then:

1. **Read the seat's screen right before launching:** `superset terminals read --workspace <id> --local --terminal
   <tid> --json` (the `text` field). Don't trust the agent-state field in `terminals list` alone; the screen is the
   evidence for an empty prompt and for a queued-messages line. It is not evidence for what prompt text is: the read
   cannot tell the harness's suggested next prompt from text someone is typing (both show as `❯ <text>`, byte for
   byte), so decide from the turn, not from the prompt row.
   - **Passes** only if the prompt row is empty, or it has text AND the seat's last turn finished with its own "safe
     to clear" message, a seam report, or the acknowledgement of a halt you requested that says its continuation is
     current, AND nobody has sent the seat anything since. Prompt text in that state is the suggestion. The halt
     request and the seat's reply to it are the one exchange the gate allows; an acknowledgement that doesn't say the
     continuation is current fails the gate, because the halt may have caught the seat mid-edit. The seat's word isn't
     enough either: run `orch-continuation-lint` on its continuation yourself before you pass.
   - **A done line or footer naming a running shell or monitor** ("· 1 shell still running", "1 monitor still
     running") means the seat waits on its own background task (observed on the version in `docs/platform-notes.md`):
     it fails the gate. Read it as a positive only: a screen without it proves nothing armed or unarmed.
   - **Fails** (hold and tell your partner) on a queued-messages line under the prompt, a turn still running, or any
     input since "safe to clear", from you or your partner. A re-seat now loses that input or lands it in the
     closing session.
   - **A test or gate the seat started is in flight even when its prompt is empty.** Closing its terminal kills it.
     Find it (`ps` for the pid, or the log it writes) and wait on that before you launch. A watcher armed on a ready PR
     (`carrying-a-pr` § Post-readiness watch) is in flight too: the successor re-arms it.
   - Your one-line re-seat report says what the prompt row showed.
   - **"Safe to clear" is a decision you record, not a message you send.** A message into the seat wakes the old
     session and fails this gate. Send it only when a human will `/clear` that seat (the default adapter).
   - Never clear the prompt box to make the read pass: `ctrl+u` destroys a partner's draft.
2. Launch the successor as a **fresh session**, even when the model stays the same: `superset agents create
   --workspace <id> --local --agent <preset> --model <a model name the launcher accepts> [--effort <level>] --prompt "Read <continuation path> and follow
   it." --json`, and note its `sessionId`. To change the model, pass a different `--model` here; to change the effort,
   a different `--effort` (the level the core's seat-model rule chose; left out, none is passed). **Never send
   `/model` or `/effort` into a session:** each in-session switch rewrites your partner's default. Pass the full model ID
   the policy names rather than an alias, since an alias can resolve to an older model; it is the launcher's own name (no
   provider or region prefix, so not the id a session on a hosted provider reports). Below Paradev CLI 2.0.20 the CLI
   rejects an ID it doesn't know and prints the ones it accepts; choose from that list. From 2.0.20 it takes any
   `--model` and rejects nothing (`superset --version`; `docs/platform-notes.md`), so only the banner in step 3 can show
   a bad name. `orch-reseat` and `orch-seat-reseat` make the check themselves. Where you pass an alias (the core's no-policy
   default, or a model the list names only by alias), the banner in step 3 is what confirms the model it resolved to.
3. Read it back: `superset terminals wait --workspace <id> --local --terminal <sessionId> --match 'Claude Code v[0-9]'
   --timeout 120 --json`, then read the screen: the banner's model row must match, as `references/create.md` § Create a seat's workspace
   step 6 says (the name shown as given, or an `isn't recognized` notice, is a mismatch: close the new session, never
   the predecessor). The banner proves a Claude
   Code screen drew, not that the successor read its prompt; its first report proves that. If its screen shows no running
   turn a few minutes later, the prompt didn't land: send it once, with the full command of `references/create.md` § Create a seat's workspace
   step 6, then read back again. A seat that is merely slow and is sent the prompt twice runs it twice.
4. **Only after a good read-back, close the predecessor** with `orch-close` (§ Close through the pane in `SKILL.md`; a
   failed launch you started by hand gets `orch-roster launched <id> of=<name> workspace=<id>` first). Until then both sessions are in the worktree, and
   only the predecessor's idle state (step 1) keeps them from colliding, so close it at once. If the
   read-back failed, the predecessor is your fallback: keep it, close the failed launch, and tell your partner.
   Then, as the last action, `panes list`, find the pane showing the successor's terminal and make it the active one (`panes focus --pane <id>`, as in `references/create.md` § Make a session visible): closing the predecessor can activate another tab, and nobody should type into the old one.
5. Update the row: `orch-roster set <name> terminal=<id> session=<name> dispatched=<now>`, with `dispatched` set before the launch and `terminal` after the read-back (the old terminal id stays on a `retired-terminal ... seat=<name>` row), and tell your partner in one line:
   the new terminal id, the model and the continuation path. A row that keeps a `pane=` gets the successor's pane in the same
   write (`pane=<id>` from step 4's `panes list`): the old one names a closed pane, and nothing else updates it. Keep the row's `workspace=`: the successor is recognised
   at its start, and its `orch-mark --dir --from` takes the seat over from the predecessor, by that workspace (or the
   row's terminal or `successor=` terminal).

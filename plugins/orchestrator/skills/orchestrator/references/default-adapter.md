# Default adapter: worktrees and a human clear

How seats and your own session are replaced without a workspace backend, or without a `reseat-self` grant; reached
from `orchestrator` § Planning the clear and § Retiring a seat.

## Default adapter: worktrees and a human clear

Without a workspace backend, a seat is a session your partner starts in a plain git worktree, and only your partner
can clear a session.

- **Create a worktree only as `orchestrator` § One workspace per slice says:** when your partner asks, or the policy
  covers it.
- **Replacing a seat mid-slice:** after step 3 of the protocol, the seat records its resume pointer
  (`orch-resume-pointer set --cwd <worktree> --data-dir "${CLAUDE_PLUGIN_DATA}" <continuation path>`), run from that
  worktree. When `set` refuses (exit 2: `context-continuation` § Clear and resume says when), the seat records none and
  gives your partner the continuation's path to paste after the clear. Your partner
  runs `/clear` in that session; **send the next dispatch only after they confirm the clear:** a message sent before
  it goes into the old context and is lost. The plugin's `SessionStart(clear)` hook tells the fresh session to read
  the pointer's file, and, in a marked session's successor, to run `orch-mark` first. If the model is changing, your partner starts a new session with the model passed instead of
  clearing, because the in-session model switch rewrites the global default.
- **Replacing yourself:** **first decide how.** With a backend preset that launches sessions and a `reseat-self`
  grant in the policy, this section doesn't apply: use `orchestrator-reseat`, and don't set `reseating` yourself
  (`orch-reseat` writes it after its gate, and the token that wrote `reseating` returns to `online` only through
  `orch-reseat`'s own exit 6). With that grant, the plain `reseating` write below is refused (exit 3, naming
  `orch-reseat`) unless you pass `--human-clear`, which says your partner will `/clear` this pane; one already written
  by mistake is finished with `orch-reseat --finish-human-path` (`orchestrator-reseat` § Is self-re-seat authorised?).
  Otherwise your partner clears you. In order:
  1. If you keep an address file (`orchestrator` § The inbox and the address file), set `reseating` first, so a seat
     doesn't misread silence as a dead orchestrator: `orch-inbox address set --dir <records> --token <yours> --epoch
     <current> --state reseating --bound-minutes <how long the clear may take>`. It records your session's own
     backend terminal as `prev_terminal` when the environment names one, so a successor started by hand in another
     terminal finds it. From here on, act on nothing: your claims are refused anyway.
  2. Write your continuation after your last `done`, lint it with `--kind orchestrator`, and re-read it cold.
  3. Record your pointer: `orch-resume-pointer set --cwd <your project root> --data-dir "${CLAUDE_PLUGIN_DATA}" <path>`.
     Run it from that root. When it refuses (exit 2: `context-continuation` § Clear and resume says when), record none
     and your partner pastes the path.
  4. Tell your partner it is safe to clear, and print the continuation's absolute path as the **last line**. While the
     address reads `reseating`, a seat's report is on disk in the inbox; a doorbell it sends reaches your old session
     and is not acted on, and a blocking question is not sent until a successor is online. Nothing is lost: the
     successor's boot lists them.
  5. On resume, boot as `orchestrator` § The inbox and the address file says (a new token, `online` with your new name
     and ref, then `list`) before acting on anything. A clear in the **same** pane leaves no predecessor terminal
     behind, so there is nothing to reconcile; a restart in a new pane does
     (`orchestrator` § The inbox and the address file, "after a restart").

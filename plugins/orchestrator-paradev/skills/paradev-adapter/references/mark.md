# Mark open questions on your row

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Mark open questions on your row

While you have open questions, your own sidebar row starts with `? ` so your partner sees at a glance that you wait
on them. The prefix belongs to this command: `orch-workspace-mark --dir <records> --token <yours>`. It counts your
open questions (`orch-questions list --dir <records> --count`, the footer's own scan, so a file it can't parse
counts), then adds or strips exactly that leading `? ` on your workspace's name and prints `marked: <name>`,
`unmarked: <name>` or `unchanged: <name>`. It never passes `--tag`.

- **When:** the preset's hooks run it: before a form shows, after it returns, after each `orch-questions` call and at
  every turn end. Run it by hand at boot, after a name or tag fix, and when a hook printed that it failed.
- **Whose row:** only yours: `$SUPERSET_WORKSPACE_ID`, or with that unset (a plain terminal) your roster
  `orchestrator` row's `workspace=`, taken only when `orch-inbox address find --session` shows the records folder held
  online by this session; never the current directory. `--workspace <id>` must name that same row. It refuses (exit
  3, nothing renamed, no retrier) any other id, a check that could not run, and a token that does not hold the
  address, so a seat, or you standing in a seat's worktree, cannot mark a row that isn't yours. Exit 1 renamed
  nothing: on a transient failure (the count timed out, or the `superset` call failed or timed out) the command starts one
  retrier per records folder, session and row (a row taken from the roster has its own) that re-tries every 60 s for up to 4 h and stops once the row is right or you no longer
  hold the address; a failure before the row is resolved (the token check timed out) starts none and says to run it
  again; any other failure prints what to fix and says so once (a hook: once per session and channel). A
  failed mark never blocks asking: the question on disk is the record.
- **Hooks:** the preset's hooks run the command for you (`docs/platform-notes.md` § The question tool's hooks); the
  hook acts only for the session the address names (`session:`), so a seat's hooks never put a `? ` on any row.
- **A `?` nobody cleared:** a question withdrawn with `--orphan` from another pane leaves the `?` on the dead
  orchestrator's workspace, and so does an answer or withdrawal made from another orchestrator's pane (its own mark runs on its
  own row only); the `?` clears at that workspace's next mark or boot, or by hand (`superset workspaces update <id>
  --local --name "<name without the prefix>"`). A transient failure of the last unmark at close-out starts a retrier
  that stops at `closed` without unmarking: strip the `? ` by hand.
- **Your partner's own rename:** a rename between the command's read and its write is overwritten, and a `? ` the
  partner typed by hand is removed at the first run with nothing open. That is by design: the prefix is the mark's.

## A seat waiting on its partner: the seat mark on its row

A seat registered with `orch-mark --dir <records> --from <seat>` that waits on its partner in its own pane (the core's
waiting entry, the one your footer counts as `seats waiting on you`) gets `💬 ` in front of its own sidebar row, so your
partner sees which seat waits, not only how many. Nobody runs a command for it: the preset's hook does it.

- **The seat's own hook** (`UserPromptSubmit`, the question tool, a Bash call that ran `orch-inbox waiting`, and every
  turn end), when the session is not an orchestrator's, asks the core's `orch-inbox waiting hook-sync` for its state
  and its roster row's `workspace=`. It marks only that row, and only when it is the row the session runs in
  (`$SUPERSET_WORKSPACE_ID`). A small cache per session and row under the plugin's data folder holds the state the
  session last put on it (`idle` for a session that is not a seat there), so a turn that changes nothing calls no
  `superset` at all, and a prompt asks the core only when that cache does not say `idle`. A session that put the mark
  on a row it no longer holds (retired, or its roster row moved) takes it off at its next event.
- **Your own hook, at each of your turn ends,** puts every seat row that carries your effort's tag right from the roster (`ORCH_HOOK_SYNC_SEATS`; the tag is the one your own workspace is named for, so a workspace not yet named and tagged for the effort reconciles nothing, and a row naming a workspace without the tag is left alone):
  it adds the mark to a waiting seat's row its own hook missed and strips it from one that no longer waits, from a
  retired row, and from a dead seat's once its entry has moved (its `SessionEnd`, or `orch-check-in`). It uses the
  listing your own `? ` mark already reads, and its renames share what is left of the hook's time: rows left over
  wait for your next turn end. The question tool's hooks never do it. A row it renamed makes that seat's own hook look
  again at its next event, in case your snapshot raced the seat's own rename.
- **Never on an orchestrator's row:** a row whose name is an orchestrator's, starts with `? ` or `-`, with or without
  the seat mark in front, is never marked or unmarked. The two marks never strip each other.
- **A failed rename** is silent and tried again at the seat's next event or your next turn end; there is no retrier for
  the seat mark. Strip a stray one by hand with `superset workspaces update <id> --local --name "<name without it>"`.

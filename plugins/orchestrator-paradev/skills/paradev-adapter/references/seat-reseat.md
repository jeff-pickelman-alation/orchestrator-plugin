# Re-seat a seat with `orch-seat-reseat`

The rules of re-seating a seat with the command; reached from `paradev-adapter` § Operations. The by-hand steps are
`references/reseat.md`: read it only when `orch-seat-reseat` is not on PATH, or when the command exited 4 to 7 and
you finish by hand.

## The command

Run the replacement protocol in `orchestrator` first (you draft, the seat validates, you record "safe to clear",
nothing in flight). Then, from the orchestrator's session:

```
orch-seat-reseat --dir <records> --seat <roster name> --model <a model name the launcher accepts> [--effort <level>]
                 --continuation <the seat's continuation> --token <your token> --no-seat-work
                 [--accept-turn "<why>"] [--accept-stopped-agents "<why>"] [--accept-rules-missing "<why>"]
                 [--ignore-terminal <id> ...]
```

Give the Bash call a timeout above the run's budget (600000 ms). The command holds the gate, the launch, the
read-back, the close, the pane and the roster row in one process, and prints only verdict lines: `gate:`, `model
check:`, `launched:`, `banner:`, `model read-back:` (on a launcher that takes any model), `effort read-back:` (with `--effort`: the banner's ` with <level> effort` tail, printed and never a close, since a missing tail proves nothing), `landed:`, `closed:`, `shown:`, `re-seated:` (and `redraw:` after `gate:` when the gate had to make the seat's terminal draw its screen again, `restored:` after `gate:` when a restored-session line was accepted, or before `closed:` when it first showed after the gate's reads). Its docstring (`orch-seat-reseat -h`
prints the flags) holds every step. Pass `--effort` with the level the core's seat-model rule chose for the next
stretch; left out, no level is passed and the row's `effort=` is set to `-`. A row's `effort=` holds the level passed,
not the banner's.

| Exit | Meaning | What you do |
| --- | --- | --- |
| 0 | re-seated: the successor is live, shown and on the row; the seat's old session is closed | Check the `banner:` line names the model you passed (a mismatch retires the row, as `references/create.md` step 6 says); a `model read-back: recognised; ... shares no word with --model` line is that check left to you; when a `restored:` line says the session "was restarted during the re-seat", read the successor's screen first; tell your partner in one line: the new terminal, the model, the continuation path, and the prompt row the `gate:` line printed |
| 2 | bad input, or the launcher refuses the model: nothing done | Fix the input. A model check that started a session it could not close names it for your partner (one it closed goes on to the banner read-back). `--no-model-check` only as `orchestrator-reseat` § When to fire says |
| 3 | the gate refused: nothing launched | Read the line. Hold and tell your partner; run again only once what it names has changed |
| 4 | launched, and the read-back failed (on a launcher that takes any model, also: the banner says Claude Code does not recognise the model, or its model row could not be read before the prompt landed): the seat's session is untouched | The line says whether the failed launch was closed; if not, run the `orch-close` line it prints (with your token). The seat keeps its session |
| 5 | the launch failed: the seat's session is untouched | Look with the `terminals list` the line prints: a timed-out launch may have started a session |
| 6 | **two sessions are live in the workspace** | Close neither until you have looked (below) |
| 7 | re-seated, and showing it or the roster write failed | Run the command the line names |

## What the command cannot see

- **`--no-seat-work`** is your declaration that nothing the seat started is in flight: a gate, a test, a watcher armed
  on a ready PR. Closing the terminal kills it. It is false whenever you have not checked: find it (`ps` for the pid,
  or the log it writes) and wait on it first. The footer check is an additional test, never a substitute.
- **`--accept-turn "<why>"`** is your assertion, after reading the screen, that the seat's last turn is its stop
  though it did not end on the continuation path: the acknowledgement of a halt you requested that says its
  continuation is current, or a seam report that printed the path above its last line. The reason is printed on the
  `gate:` line and saved beside the turn's last `⏺` line. It is false when anyone has sent the seat anything since
  that turn. It never gets past a running turn, a queued message or a screen with no done line: those refuse anyway.
- **`--accept-stopped-agents "<why>"`** is your assertion that no subagent of the seat is running, read from the
  seat's own agents list on a focused read; the gate cannot see the list (it is not on the screen it reads). What the
  footer segment shows, per form: the `↓ to manage` tail drew in real reads (Claude Code 2.1.354) while a subagent of
  the session ran, so a showing tail contradicts the flag and refuses with it too, whole or cut to its `↓`: wait for the
  subagent to finish (the tail can also give way to `/tasks to see subagents` before the subagent ends, so a missing tail
  proves nothing); the `←` part drew as
  `← 1 done · ↓ to manage` beside one finished `claude --bg` session and as `← for agents` in a fresh session, so its count
  is the agent view's background sessions, machine-wide (inferred, not proven); `← <n> agent` with a count is a peer's
  report, not captured here. On a read with rules a bare `← <n> agent` names nothing busy and passes without the flag,
  so the flag changes the verdict only beside `--accept-rules-missing` (below). It drops the bare `← <n> agent` alone, and
  only when no other counted segment shares its line; a shell, task, monitor, `esc to interrupt` or
  any other `to manage` source still refuses. The reason and the dropped segment are printed on the `gate:` line, saved
  beside the prompt row, and must match on every read. Another spelling is simply refused.
- **`--accept-rules-missing "<why>"`** is your assertion, from your own read of the seat's pane after focusing it, that
  a read which lost the input box's rules, and which the gate's own redraw did not bring back (below), shows the seat
  stopped on its continuation with an empty prompt row. It never passes a read whose `❯` row holds text or is gone. Focus
  the seat's pane (the `panes focus` or `panes new-tab` command the refusal names), read it again (`superset terminals read`), and pass
  the flag only if that focused read shows the seat idle that way; quote what it showed as the reason. The command
  checks the workspace's own focus when the run starts, not the read: it refuses (exit 3) unless the `panes list` it
  takes before its first read shows a pane of the seat's terminal `active` in the main-area tab `activeTabId` names,
  with the sidebar not full screen over it (a sidebar pane never counts: open it in a main-area tab), and names the
  `panes focus` or `panes new-tab` command. A listing that does not say which pane is focused is refused with "hold,
  and tell your partner". Focusing before the read you vouch for is still yours. When neither the gate's redraw nor showing the workspace in the app
  brings the rules back, that focused read is your evidence for the flag, or hold. The refusal
  itself stays: the flag is yours to give, never a path the command
  takes on its own, because a stale buffer can hide a later turn or a draft. It stands in for the rules alone. The read
  must still show a bare `❯` row between blank rows, a footer with no shell, task, monitor or trace of an agents
  segment (a read that lost the rules loses cells inside rows too, so a bare `← 1 agent` is refused as well: it may be
  `← 1 agent · ↓ to manage` with its tail blanked, and the read cannot tell them apart), and the last turn ending
  on the continuation path with only the harness's own lines after it. With no rule there is no width, so such a read
  joins no path wrapped over two rows, takes a recap of one line only, and refuses a path that starts its row under a
  row ending in a path (it may be a longer path's tail): those screens refuse with the flag too. Every pane showing the terminal must report its
  agent idle on a listing before the first read, after the second and before the close, and the reads must match on
  every row, footer included. An agents row refuses it alone: wait for the row to clear, or, after checking the seat's
  agents list as `--accept-stopped-agents` (above) requires (no subagent of the seat running), pass that flag too.
  Together they drop the agents segments `--accept-stopped-agents` drops on a read with rules, and any trace left (a cut
  noun, a segment beside another counted one, and the forms `← 1 done` and `← for agents`, which the flag never drops)
  still refuses, so such a read cannot pass with any flag: wait for a read with rules. It cannot be combined with `--accept-turn`. The reasons are printed on the `gate:` line and saved
  beside the prompt row.
- **The auto-compact hint and the idle-subscription notice** need no flag: the gate skips the right-aligned
  `<N>% until auto-compact` / `auto-compact next` line (real capture, once, in the slot above the box) and the wrapped
  `∷ ... asked to be told when this session is next idle —` notice with its `it will get one automated status notice`
  wrap lines (reported, never captured), the `✘ Auto-update failed · Run claude doctor` notice (real capture, alone or
  joined to the other notices), and a resumed session's `∷ Copied to <address>. The original stays with the account that
  started it.` (real capture, after the session was copied to another Claude account; the address is the only part
  that varies, so the line with any other text on it still refuses). The footer rule ignores only the status line's `⎇ <branch>` token and the questions footer's
  `hand-over stalled:` segment (other efforts' folder names), the segment only when it is whole in the core's grammar
  (one to three `<name> <age> (bound <N>m)` items, an optional `+<N> more`, a `·` or the line's end after it): a branch
  or an effort named for a shell is idle, and every other shell, task or monitor word still refuses. A segment the pane
  cut is read as text, so an effort named for a busy word refuses then: widen the pane and run again. A hint beside a joined notice row, a weekly-limit line or an effort line is
  refused until a capture backs it.
- **A titled top rule and a restored session's line** need no flag. The input box's top rule may carry the session's
  title inline (`──── <title> (Branch) ─`, a real capture); it counts when it is as wide as the plain bottom rule and
  its title holds no `❯`, `⏺`, `✻`, `⎿`, `※` or `esc to interrupt`; a titled bottom rule is refused. A title with an emoji or a joiner is measured per code point and may read as no box (no capture settles how the harness pads it), and the gate then refuses: hold and tell your partner, as for any exit 3 (focusing the pane does not help: the width mismatch is in the title, not the read). The one line
  `⏺ Background shell command didn't finish before the previous session ended` (a session resumed after an app restart; the
  sentence is from Claude Code's binary, its position a peer's report) is skipped right after the done line or the recap,
  once; any other `⏺` text there, the line twice or with extra words still refuses. When it is there the gate prints a `restored:` line after `gate: ok (...)` (a dry run too), and `orch-own-workspace` one under `by: screen` (a hand-over close accepts the line too, through the same reading, and prints none): the seat's session was resumed by a restart and a background shell command it had running was cut off, so check what that command was doing before you rely on the seat's last report. A line that is absent at the gate's two reads and present at the read just before the close prints a second `restored:` wording (before `closed:`): the seat's session restarted during the re-seat, so the `--no-seat-work` declaration did not hold, and the successor may have been restarted too: read its screen. The run still closes (the gate accepts the line it saw, and two live sessions cost more than the line); a line that shows between the gate's own two reads refuses.
- **A continuation path the terminal wrapped** needs no flag. A path longer than the pane is drawn over two or more rows; the gate joins the rows (up to four) when every row but the last fills the terminal's width exactly (the width of the input box's plain rule; a real capture, Claude Code 2.1.348 in a 120-column pane, shows a space-free path hard-wrapped at the width with each later row indented two spaces), the next row's leading spaces are cut, and the joined text is the continuation's own path. A path that breaks early, has a blank or other row between its rows, is the tail of a longer path, or sits in or under an echoed `❯` prompt block (the contiguous non-blank rows above it hold a `❯` row, however short the rows between) is refused (at the gate), whether the path is wrapped or on one row. For a one-row path the tail test also needs the last word of the full row above to hold a `/` (a long paragraph of prose ending at the last column is not a tail). Known gap: a blank row ends a prompt block, so an echoed prompt with a paragraph break above the path is not seen as one. It also applies to `orch-own-workspace`'s `by: screen` read and to the hand-over path's `/tasks`-hint check, which share the reading. The successor's landing check joins rows the same way (the echoed `❯ Read <path>` prompt is what it looks for).
- **Prompt row text.** The read cannot tell the harness's suggested next prompt from a draft your partner is typing
  (both show as `❯ <text>`), so the command passes the row on the turn, never on its text. It prints the text on
  `gate:` and `closed:`, and saves it to `<records>/seat-reseat/` before the close. **The printed text is the check:**
  if it reads like your partner's words, give them the saved file's path.
- **A message into the seat fails this gate.** "Safe to clear" is a decision you record, not a message you send: a
  message wakes the old session, and its turn no longer ends on the path.
- **`--ignore-terminal <id>`** passes the fence for a live terminal that is not a session for this seat (your
  partner's shell). Pass it only after you have read that terminal: a successor an earlier run or a by-hand re-seat
  started looks exactly like it, and the fence refuses both so that a seat never gets two successors. The row's own
  `setup_terminal=` passes without it only while it is what the create left: no pane showing it lists an agent, and two
  process samples, one at the fence and one after the gate's second read, find the same shell idle at its prompt in the
  worktree with nothing running from it. The re-seat leaves it open for the archive. Otherwise the refusal names the
  reason and the id to pass. After an app restart expect that refusal: the host gives the terminal a new `createdAt`,
  the shell can no longer be matched to it, and only your own look can say it is idle.
- **A read that lost the input box is drawn again first, once per run.** After an app restart the host holds only the
  cells drawn since, so a read of a hidden pane can lack the box's rules. The gate then sets the seat's terminal one row and one column smaller and
  back (a dry run too): Claude Code draws its whole screen again, no key is sent, no pane moves and a draft stays. It
  judges the redrawn read like any other and prints a `redraw:` line after `gate:`. The terminal is the one whose
  Claude process runs in the workspace's worktree, at the size the read reported: with none, two, or another size
  the gate changes nothing and judges the read it has, which refuses unless `--accept-rules-missing` passes it. A numbered choice (a dialog) is not redrawn, and the read before the close never is.
- **A refusal that says the input box rules are missing** is a read that stayed without them. It says what the redraw
  did or why it could not run, and, when the `❯` row holds text, that it does (unread, so never printed). It also says what stands where the two rules belong (`blank` for a lost read, or a rule's `─` count, width and the classes of
  any other characters; never a title or other text), so quote that part when you report it. **The
  remedy is a change of size: show the seat's workspace in the app with that pane in view, then run again.** The
  `panes focus` or `panes new-tab` command it names picks the tab; for a workspace that is not on screen it changes no size and
  brings nothing back by itself. It names the main-area pane `panes list` shows for the row's
  terminal (a sidebar pane never counts, as under `--accept-rules-missing`; with none, `panes new-tab`), never a
  `pane=` kept on the row; when that `pane=` is stale it also names the `orch-roster set` line that refreshes it (the gate writes
  nothing). If a run with the pane in view still refuses, read the
  pane again and pass `--accept-rules-missing` (above) only if that read shows the seat idle, or hold and tell
  your partner. The by-hand steps
  (`references/reseat.md`) keep none of the checks the flag keeps, so an exit 3 is never a reason for them.

## Exit 6: two sessions live

The command launched and read back the successor, then found the seat's screen changed since the gate (a new turn, a
prompt row that changed, a running turn) or could not close it. It closed neither, and the row keeps `terminal=` on
the old session with `successor=` naming the new one. The default: **keep the session that holds your partner's
input,** and close neither without your look. Read both screens, ask your partner when the input is theirs, then run
the `orch-close` command the line prints (with your `--token`) for the session you drop and the `orch-roster set` it names. Until the row's
`successor=` is back to `-`, a new run for the seat refuses and prints the same finishing commands.

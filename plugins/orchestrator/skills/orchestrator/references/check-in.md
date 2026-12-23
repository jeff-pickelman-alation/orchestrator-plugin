# Reading a check-in

How to read `orch-check-in`'s output; reached from `orchestrator` § Planning the clear, which says when to run it.

## Reading a check-in

`orch-check-in --dir <records>` prints one line per `seat` row of the roster file and one per `pr` row, read from the
session state the plugin's hook writes, never from a screen. Run it with a Bash timeout of 300000 ms: it can spend
about 40 s per seat and 100 s per PR. It is not read-only: each PR read rewrites that PR's watch state. Pass
`--full` to print every row, `--data-dir <dir>` when it cannot find the plugin data dir (a plugin loaded in place: it
then removes nothing there, and says so in its last line).

**Exit 1 means something is flagged, never a failure: do not chain it with `&&`.** Exit 0 nothing flagged; exit 2 usage,
no roster file, a roster that does not parse, no data dir, or a `--data-dir` naming another folder than the plugin's
own.

A flag is a reason to look, never a verdict. Line 1 always prints: `CHECK-IN <time> data=<dir> files=<n> seats=<n>
flagged=<n> new=<n> still=<n> calm=<n>; log <path>`. Then only the rows whose state changed since the last run print;
a quiet run is that one line (with a data dir taken as given, also its last `->` line). `new` is a flag not seen on the last run, `still` one already shown, `calm` a seat with
no flag. Detail goes to the log on disk. A row starting `! ` is flagged and ends in `flags=<list>`.

A seat row: `<name> activity=<..> proc=<..> session=<..> report=<age> running=<..> local=<sha> last="<line>"`.

- `activity=`: `working <age> quiet=<age>` (a turn is open; `quiet` is how long since the transcript moved);
  `working? quiet=<age>` (the turn reads closed but the transcript moved later than the hook's last write: a turn the
  hook never saw open); `idle <age>`; `failed:"<error>"`; `ended <reason>`; `unknown`; `ambiguous(<n>)`.
- `proc=`: `alive`, `gone` or `unknown`, from the Claude process the state file names.
- `session=`: the backend's own answer (`alive agent=<state>`, `alive-unshown`, `no-session <why>`, `unknown <why>`) or
  `n/a` with no backend command.
- `report=`: age of the newest inbox item from the row's `from`, `none`, or `unknown`.
- `mode=<seat> orchestrator=<yours>`: the last permission mode each session's transcript records, printed only when the
  two differ or one could not be read (`unknown`: no record near the transcript's end, no address, or no state file for
  the session the address names). Not printed for a seat whose session ended or was not found.
- `partner=waiting <age>`: the seat waits on your partner in its own pane (a form, a prose question it marked, or a
  interactive seat's finished turn), shown only then. A text field, not a flag: it never reprints a quiet row. The
  check-in also clears the entry of a seat whose session ended or whose process is gone (not on the states of a data
  dir taken as given), and drops one whose `from`
  has no live seat row.
- `running=`: the longest tool call or detached job in the seat's worktree, `(+n)` for more; `none`; `unknown`.

What to do on each flag:

- **`moved <old> -> <new>`:** the seat's session now runs in another terminal. Run the `->` line under it
  (`orch-roster set <name> terminal=<new>`) once you know the move is real; the roster then matches.
- **`ambiguous`:** two sessions both claim the terminal, or a mix of interactive and headless files. Read the seat's
  screen once, then fix the row; do not pick one by guess. A row with no `terminal=` whose worktree holds one live session
  and an ended one marks the live one; with several live sessions it marks none, and the line says what settles it (the
  `orch-roster set` command that takes a terminal id on a backend, else end the stale session or have the seat run
  `orch-mark`).
- **`marker=no`:** the check-in could not mark that seat's session (the row is ambiguous or matches no session, or
  the marker could not be written), so the plugin's hooks stay off there. Fix the row, or tell the seat to run
  `orch-mark`. Its `--dir --from` registration takes only a session the row places (`orchestrator` § Seat
  ownership): fix the row first when it names somewhere else.
- **`no-session`:** the backend says the workspace or terminal holds no live session. Confirm with `proc=`, then
  re-seat or retire the row. `alive-unshown` is never a flag by itself.
- **`unknown` (`activity-unknown`, `proc-unknown`, `session-unknown`, `report-unknown`, `local-unknown`,
  `running-unknown`, `pr-unknown`):** a read failed or has no data. It never means healthy. A seat parked more than
  14 days loses its state file and reads `unknown`; a seat just dispatched is not flagged for 5 minutes.
- **`quiet` / `quiet-unknown`:** an open turn, or `working?`, with no transcript movement for longer than
  `--quiet-minutes` (default 20). The process may be alive and stuck on a prompt, or killed. Read its screen.
- **`agent-idle`:** the backend shows the agent idle while the turn reads open.
- **`mode-differs`:** the seat and you are in different permission modes, so messages between you, both ways, may be held
  for a human's approval and can expire unread. The plugin never sets a mode: tell your partner which pane shows which
  mode, and that Shift+Tab in the pane that changed, until its footer shows the other's mode, ends the holds. Read the
  inbox for that seat meanwhile: an item on disk is never held. `mode=unknown` is not a flag and not a difference.
- **`proc=gone`:** the Claude process is dead. Re-seat the seat from its continuation.
- **`ended`:** the session closed (`SessionEnd`, with its reason). A `clear` reason means a new session id in the same
  terminal should follow; anything else, treat as `proc=gone`.
- **`failed`:** the last turn stopped on an error (for example a usage limit). Read why before calling it a seam.
- **`idle-no-report`:** a turn ended with no inbox item from the seat since the turn began, a one-line "hold" answer
  included. It stays in `still` until a report arrives. Ask the seat for the report. A seat whose roster row
  says `role=interactive` (or `role=brainstorm`, an older row; `orch-roster show`; the name alone is a hint, not the test): `idle-no-report` is expected while its stretch is open
  and re-flags after every prompt of your partner's, and `quiet` on an open turn is your partner reading. Read its
  screen if anything; never send it a message. An interactive seat that is gone or has waited a day with no report is
  caught by the quiet-seat fallback (`references/interactive-seat.md` § While it is live).
- **`long-tool`, `long-detached`:** a tool call or a detached process outlived `--long-minutes` (default 60).
- **`local-detached`:** the seat's worktree is on a detached HEAD.
- **PR rows:** `trigger`, `bang` and `pr-fail` mean the PR watch saw something to act on; `ready-unwatched` means a
  ready PR has no armed post-readiness watcher (a CI or review wait does not count);
  `green-unreported` means the checks on the head read green on one read, nothing is armed on it and no watcher is
  running, so nobody is waiting on it; `pr-unknown` means the read timed out or failed.

A screen is a diagnosis for a flagged seat, not a routine read.

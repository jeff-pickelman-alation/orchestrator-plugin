# Archive a workspace

The rules of this operation; reached from `paradev-adapter` § Operations, which names every file an operation needs. The `--json` and `--local` rules and the close (§ Close through the pane) are in `SKILL.md`.

## Archive a workspace

This is the command core's close-out rule calls (`orchestrator` § *One workspace per slice*). Run it only once every
condition there holds, each re-checked right before acting, because the archived folder is deleted with any
uncommitted change in it: by the host, 15 days after the archive (CLI 2.0.19, per its archive help text), or by the
archive itself on an older CLI:

1. The PR has merged, read from the forge.
2. The seat validated its continuation, or had nothing to hand over.
3. Every only-copy in the worktree was copied out and the copy verified.
4. The worktree holds no work, and the local head equals the merged PR's head (`git -C <worktree> rev-parse HEAD`
   against the PR's `headRefOid`; if the forge advanced the branch past your head, fetch and check that every local
   commit is in the PR's head). Read the first half with `orch-close --dir <records> --token <yours> --archive
   <workspace id> --dry-run`, not a plain `git -C <worktree> status --porcelain`, which reads clean when the worktree's
   git config hides untracked files, a skip-worktree or assume-unchanged file differs, or a submodule's change is
   ignored: the judge reads past each, and checks a roster row's worktree before any live terminal or chat, so a refusal
   for one of those means the worktree holds no work (a probe workspace's route checks it later: read its refusal as
   saying nothing about the worktree). It also refuses commits on a detached HEAD that no ref holds: create a branch on them
   (`git -C <worktree> branch <name>`), then run it again: switching back to the workspace's branch first leaves them
   on no ref, lost with the folder. A `note:` counting
   untracked files hidden by `.git/info/exclude` or `core.excludesFile` does not refuse: read them, and copy out any
   only copy (condition 3).
5. No process the seat started is still running in the worktree, and the seat's terminal is closed
   (`paradev-adapter` § Close through the pane): on an `online` address `orch-close` refuses the archive while any
   terminal or chat session the workspace lists is live, naming each, since the host archive leaves a live session
   running where no checked close reaches it. `orch-close` has no chat close of its own: a chat on a terminal the
   refusal names ends with that terminal's close; for any other chat whose id it can print, the refusal offers a
   `partner:` line, your partner's to type or to close in the app.
   **The setup terminal** a create recorded on the seat's row (`setup_terminal=`, `references/create.md` step 5) is
   the one exception, on an `online` address only: once the seat's terminal is closed and it is the only live
   terminal, the archive closes it first (through the pane that shows it, else `terminals close`), lists the
   workspace again and archives. It does so only when all of these hold, and otherwise refuses with the reason and
   leaves the terminal to your partner, as before:
   - exactly one roster row names it as `setup_terminal=`, with this `workspace=`, and no other row of this folder
     names it; no other records folder names it, and the search finds this folder's own row (an orchestrator plugin
     too old to read the field refuses here);
   - the host lists it live, its `createdAt` not over 5 s before the workspace's (a later one is judged by the shell, in
     the next item: a restarted host stamps a running terminal again when something reads or shows it), with `attached` exactly
     `false` (a terminal a `terminals attach` or the app has on screen is `true`; a missing value refuses) and no live
     chat session in the workspace (with a chat on the setup terminal itself, the refusal's `partner:` line closes it). `false` does not rule out a pane in a background tab, and such a pane is not
     by itself a sign of use: the app opens a tab on the setup terminal when your partner opens the workspace;
   - two process samples at least a second apart each find exactly one shell, started within 5 s of the workspace's own
     `createdAt` (so the create started it), in the
     worktree, holding its tty's foreground, with no child and nothing else on its tty, and the same shell with
     unchanged CPU time in both: a setup script, or anything started from that shell, still running refuses. When the
     terminal's `createdAt` is over 5 s after the workspace's, the shell must also be a child of the one pty daemon on the
     machine, the same daemon in both: the host starts a new shell under the same id when it lost the first, so the start
     alone no longer proves the shell is this terminal's. No daemon, several, or another parent (expected after an app
     update hands the terminals to a new daemon) refuses;
   - its screen ends at the prompt the setup command was typed after: text typed at that prompt and not sent refuses;
   - all but the rows, the other folders and the screen is read a second time right before the close: no live chat, the
     same idle shell with unchanged CPU time (and the same one daemon, where it was asked for), then, last, the terminal still the only live one and `attached` still
     `false`. A change, or a read that fails, refuses with nothing closed.

   What it cannot see: a key typed, or the terminal opened in the app, between that last listing and the close, a command that already finished in that
   shell (its output and the shell's own state go with the terminal; files it wrote stay in the worktree, which the
   work check reads), and a process that left the shell's session and tty. A row with no `setup_terminal=` (written
   before this field, or by a create that listed no setup terminal) keeps the refusal. On a `closed` address the
   terminal is not closed: it is one more `terminal: live` line (§ Closing out the effort). `orch-close --terminal`
   on it refuses and names the archive.

A seat with no PR (a review seat, an interactive seat): conditions 1 and the PR-head half of 4 do not apply;
the worktree holds no work (the `--dry-run` of condition 4) and every local commit is on a remote ref; an interactive seat's `git -C
<worktree> rev-parse HEAD` must also equal the `base=` on its roster row (it commits nothing). An interactive seat's `git status --porcelain --ignored` equals the baseline file written at its start; on a
difference in the `--ignored` listing alone, read each new entry and copy out any only copy first.

A seat whose roster row has `cache-ttl=`: write down the row's `worktree=` now, and after `orch-close` below follow
`orchestrator` § A seat's prompt-cache TTL, Resetting, keyed on the `worktree:` line it prints: `gone` is the case
where the close-out deletes the folder, `kept` the case where the folder stays.

A seat whose roster row has `mcp-off=`: after the archive, and whether the folder stayed or went, run `orch-seat-mcp
clear --dir <records> --seat <name>` before `orch-roster retire`, which refuses a row that still records it
(`orchestrator`'s `references/seat-mcp.md` § Close-out).

Then `orch-close --dir <records> --token <yours> --archive <workspace id>`, as a background task when the worktree
holds large dependency trees: an older CLI's archive deletes the folder, and a large delete blocks your session for its
whole run. It judges the workspace first (the effort's tag, a roster row, a closed address or a probe's launch rows (§ A probe
workspace), a worktree holding no work
(condition 4), no live terminal or chat session while `online` but the setup terminal of condition 5), runs `superset workspaces archive <id> --local --json`, checks that the id is in `deleted` and
that `failed` is empty (exit 6 otherwise), and clears the tags only when the address is `closed`. It prints one
`worktree:` line: `gone <path>`, or `kept <path>: the host archive leaves the folder on disk until the host deletes the
workspace` (CLI 2.0.19). A kept folder is not an error: removing it sooner deletes what the host would keep for 15
days, so it is your partner's call, never a step you add. Then, once `orch-close` printed `archived:` (a refused or failed archive leaves the workspace in place, so its row stays
as it is; joined with `;` the retire would run anyway), run `orch-roster retire --dir <records> <name> archived=<iso>`, which keeps the workspace id in the file's `retired` row; copy it to the history file under its own `##` heading when the record is trimmed (`orchestrator` § *Writing the record*): an
effort's close-out finds archived workspaces only by those ids. The archive keeps the branch on purpose, and `orch-close` deletes it for you afterwards when that is safe: the folder
is gone and every commit on it is on a remote ref, after it fetched the branch's remote (a push URL the branch tracks is
mapped to the remote that names the same repository; a remote git does not know keeps the branch) and the head of the
branch's merged pull request (so a squash-merged branch counts; the pull request is found by the branch name, and with
none found a squash-merged branch is kept, never guessed safe). While the folder remains, it still has the branch
checked out, so the line is `branch: kept <name>: its worktree at <path> remains (...)`, saying whether every commit is
on a remote ref, so the branch can go once the folder does. The branch is the roster row's `branch=` (the worktree's checked-out branch when the row names none); a worktree on a different branch than the row names keeps it. The remote's default branch is never deleted. It prints one
line, `branch: deleted <name>` or `branch: kept <name>: <why>` (commits on no remote ref, still checked out in another
worktree, no such branch, the remote could not be fetched); a kept branch is not an error. `--keep-branch` opts out.
An interactive seat's branch holds only its base commit, so the same check deletes it once the folder is gone; it needs
no exception.

## A session workspace

A seat in a session workspace (`references/create.md` § A seat that needs no repository: a session workspace) opens
no PR, and its folder is a repository of its own whose `.git` goes with the folder. So conditions 1 and 4 change, and
2, 3 and 5 hold as written:

- Condition 1 and the PR-head half of condition 4 do not apply.
- The first half of condition 4 (the folder holds no work) and, in place of "every local commit is on a remote ref",
  **the folder's repository holds nothing beyond the host's empty first commit:** no other commit on any branch, tag,
  stash or detached HEAD, no files in that one commit, no other worktree of it, no path a `.gitignore` inside the
  folder ignores (no reviewed tree keeps such a file), and no file the folder's own `.git/info/exclude` hides (that
  file is inside the folder too), except the settings file `orch-cache-ttl` and `orch-seat-mcp` write and exclude there. `orch-close --archive` reads all of it, for the workspaces
  `superset workspaces list` shows as `type: session` or with a null `projectId`, under `--own` too, and refuses
  the archive while any of it holds, naming what; a `--dry-run` shows the verdict. It also refuses when another
  listed workspace names the same folder. A file an exclude rule outside the folder (`core.excludesFile`) hides is
  the same `note:` as for a worktree. Not read: a commit only a reflog reaches, and a commit message.
- What to copy out first: anything the refusal names, to the records or evidence folder. Never commit it to the
  session folder.

The archive leaves the folder on disk like any other (`worktree: kept ...`, CLI 2.0.20), and prints `branch: none: a
session workspace has no project branch (its repository is its folder's own)` in place of the branch step: no branch
of the folder's repository is deleted or kept by name. Retire the row as for any seat.

## A probe workspace

A throwaway workspace a seat or you made to measure or try something is never left for your partner to archive.
Create it with `--agent` in one `superset workspaces create` call and record its terminal at once with `orch-roster
launched <terminal> of=<name> workspace=<id>`. When done, copy out any only copy, then run `orch-close --dir <records>
--token <yours> --archive <id>` with its launch terminal still open, on an `online` address. A workspace on no roster
row is archived on this route only when every check holds, each read from the host or git, never from a record alone:

- every terminal it lists is named there by a `launched` row of this folder, none on a seat-side or orchestrator row;
- the first of them was started within 5 s of the workspace's own `createdAt`: one `create --agent` made both. A
  launch row alone also records a terminal you started in a workspace a create reused, which may be your partner's, so
  a workspace created without `--agent` and given an agent later is refused, as is one a create reused;
- no other records folder names the workspace or its terminals (searched under the policy's records root and beside
  this folder; a folder the search skips refuses too);
- no live chat session on any other terminal, and the worktree holds no work (as condition 4 reads it);
- its branch is a linked worktree's (not the main checkout's), not the remote's default branch, not a seat row's
  `branch=`, checked out nowhere else, and every commit on it is on a ref of its remote after a fetch.

The archive then closes those terminals (printing `closed:` for each), lists the workspace again, and stops before the
archive when a terminal is still listed or the worktree now holds work. Once a launch terminal is closed, a stop or a
failed archive leaves the workspace refused on this route (it lists no launch terminal): the effort's close-out
archives it on the closed address, as it does any tagged workspace with a clean worktree. A `--terminal` close first
removes the host's only link between the workspace and the launch row, so the archive then refuses: close nothing
first. `--dry-run` names the terminals it would close; it fetches the remote to count the commits.

## Closing out the effort

The backend steps of the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort). The end
state is no `<domain>` folder in the sidebar. Read from the app's code (version in `docs/platform-notes.md`), not
seen: a folder is derived from the tags of workspaces that are not archived; an archive keeps the archived
workspace's tag; a folder ever collapsed, renamed or recoloured in the app is a stored row that only the app's delete
removes.

- **Each remaining domain workspace, one at a time, as one unit:** record its id in your continuation, re-check the
  conditions above, then `orch-close --dir <records> --archive <id>` (no token on a `closed` address): it archives,
  checks the id is in `deleted`, and runs `superset workspaces update <id> --local --clear-tags`. A `closed` address
  does not refuse a live terminal or chat session (`--terminal` needs `online`, so a refusal would leave no checked way
  on): it prints `terminal: live <id> (<title>) when archived` or `chat: live <id> (<title>) when archived` (with
  `on terminal <id>` when the host names one) for each, and a chat listing it cannot read is a `note:`; name each to
  your partner in your reply, since the final report has gone out by then. Ask your partner to close them while still
  `online` (`orchestrator`'s `references/effort-lifecycle.md` (§ Closing out the effort), **The roster is empty**); that
  step names live terminals, so raise each live chat session there too. Read them with `superset sessions list
  --workspace <id> --local --json` (read-only; a row with `"live": true` is live): a `--dry-run` names them only for a
  workspace on a roster row or a probe workspace, since it refuses any other while `online` before it reads the chats. Never clear the tags of a workspace you are not archiving in that unit: the tag is how a later look
  finds it, and a seat your partner keeps keeps its tags.
- **Workspaces archived earlier:** clear the tags by id of each one whose id you still have (the history file, the
  continuation), and report any you cannot identify: an un-archive would bring its tag, and the folder, back.
- **Your own workspace, last.** The final report ends with these commands, run from outside the worktree, and the
  look that decides:

  ```
  superset workspaces archive <your workspace id> --local --json
  superset workspaces update <your workspace id> --local --clear-tags
  ```

  "After they run, look at the sidebar: if the `<domain>` folder is still there, delete it there (delete, not
  hide)." On CLI 2.0.19 the folder stays on disk until the host deletes the workspace; on an older CLI the archive
  removes it and leaves the branch-prefix parent empty: then add `rmdir <that parent>`, never `rm -r`. If your partner named you to run it: one
  call as your literal last call, from outside the worktree: `cd <outside the worktree> && orch-close --dir <records>
  --archive <id> --own` (it checks the branch first, deletes it when every commit is on a remote ref, and prints the one
  `branch:` line; then it clears the tags and archives; on a closed address it needs no token). Nothing is chained after it: an older CLI's
  archive ends the session that runs it; on CLI 2.0.19 the session may outlive it and print the `worktree:` line. The
  look stays your partner's.

  **The branch.** Run through `orch-close --own`, it is deleted for you or the line says why not. The commands above
  are the partner-run form, which does not delete it, so the final report adds the branch delete only then, or when a
  `branch: kept <name>` line said the branch was kept. Run the check first: `git worktree list | grep -F <worktree path>`
  prints nothing (run `git worktree prune` first when the folder is gone), because git refuses to delete a branch a
  worktree still has checked out, and on CLI 2.0.19 the folder stays until the host deletes the workspace: until then
  the branch stays too. Then `git -C <another
  checkout of the repo> branch -D <your branch>`; for a branch kept for unique commits, push or merge them first, or
  say they are to be discarded.

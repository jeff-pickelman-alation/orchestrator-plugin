# Effort lifecycle: closing out an effort and renaming its domain

Rare steps; reached from `orchestrator` § One workspace per slice, which holds the per-slice rules. An orchestrator
that serves a standing queue of work (reviews, say) holds no backlog of its own and closes out each unit of work, one
seat per unit; if its partner closes it, the steps below apply.

## Closing out the effort

When the effort's last slice has merged, or your partner closes the effort. **The order is the rule:** everything
that needs your partner, the inbox or the questions happens while the address is `online`, because `closed` refuses
your own claims and question commands too. Then `closed`. Then the archives, and nothing after your own.

While `online`, in this order:

1. **Branches.** Delete, on the remote and locally, every effort branch whose head equals a merged PR's head: compare
   the heads, because a squash merge makes `git branch -d` refuse a merged branch. Git refuses to delete a branch a
   worktree has checked out (`git worktree list`), so a branch with a workspace is deleted by that workspace's archive
   (step 11): on a backend with a checked close, the close deletes it when its folder is gone and every commit on it is
   on a remote ref, and says why when it keeps it. An archive that leaves the folder on disk keeps the branch with it:
   the line says so. Report any other effort branch; never delete it.
2. **The roster is empty,** every seat closed out by the slice rules (`orchestrator` § One workspace per slice),
   except seats your partner names to keep. A terminal still live in a workspace step 11 will archive (a swept one,
   on no roster row, which a checked close does not reach) is your partner's to close: ask now, while `online`, and
   name any left in the final report, since an archive may leave its session running. Name each kept seat in the
   final report and say its watcher is now your partner's to read: no orchestrator will. A folder you set to 1h with
   `orch-cache-ttl` (your own, or a kept seat's) is reset as `orchestrator` § A seat's prompt-cache TTL says, or named
   in the report as still on 1h. A seat row that records `mcp-off=` is emptied with `orch-seat-mcp clear` before its
   `orch-roster retire` (`references/seat-mcp.md` § Close-out); `retire` refuses until it is.
3. **Durable records re-read:** close any state that decays (project memory, hand-over notes that read as live).
4. **Every parked item** ruled, filed, or put to your partner now.
5. **Your own workspace's only copies.** The slice conditions "the PR has merged" and "`git status --porcelain` is
   empty" do not fit it: plans, continuations and evidence are usually ignored files, which plain porcelain never
   shows. List them with `git status --porcelain --ignored` (untracked included); your partner rules keep, copy out or
   discard per group; check each copy by count and checksum. A records folder inside the worktree is the first only
   copy. Copy it out and keep it readable at its recorded path until no seat can write to it: archive its worktree
   last, never while a kept or late seat can still write (the archived folder goes, at once or when the host deletes
   it, with the `closed` address, and a late `orch-inbox write` then recreates the path where nobody reads it).
6. **Ask who runs your own workspace's archive** (your partner, by default, or you as your literal last call),
   through `orch-questions how` like any decision.
7. **Questions:** withdraw every open one (`orch-questions withdraw <id> --dir <records> --token <yours> --reason
   "effort closed"`), act on every answered or orphan-withdrawn one (`orch-questions acted`). A backend
   preset's hooks re-mark your row; follow the mark step the command prints (`withdraw` prints one).
8. **Inbox:** `orch-inbox list` prints no item row (a `->` plugin-update line may follow), and every item you claimed is `done`. A peer item that lands after
   this: claim it, mark it done, retry the close; it needs no action.
9. **Final report,** written to the records folder and sent to your partner: what each step found, the kept seats, and
   that a session on an older plugin reads a closed address as unreadable until it restarts (every other orchestrator on
   this machine restarts, or expects that). It ends with the exact commands for your own workspace (your own branch's
   local delete among them only when the archive will not make it, or a `branch: kept` line said it was kept) and the end-state check your backend gives (`paradev-adapter`'s
   `references/archive.md` (§ Closing out the effort)). No session records the end-state result: your partner's own
   look, after the commands, is the check.

Then:

10. `orch-inbox address set --dir <records> --token <yours> --epoch <current> --state closed`. It is refused while an
    item is pending, any claimed item is not done, or an answered question is not acted on: process it and retry.
    From here a seat's `orch-inbox write` is refused with "report to your partner instead".
11. **The archives:** each remaining domain workspace by your backend's step (on a backend that ships a checked close,
    that step is its command, and it needs no token on a `closed` address), then the local delete of the branch
    step 1 recorded for it once its folder is gone (a backend's checked close deletes it itself, when run through that
    command; while the archive leaves the folder, the branch stays checked out there and no delete is run: report it);
    then your own, last, by whoever step 6 named. Nothing follows your own archive: it may end the session that runs
    it.

**A session that boots onto a `closed` address mid-close-out** (`orch-boot` exit 3, "this effort was closed") stays
off the address: it finishes the remaining archive steps without going online (no hook guards that session: the
address names no session of it, so its checked close is the only guard it has). A records folder with no roster, no
`orchestrator` row or no `workspace=` on it refuses the tokenless archive paths until a boot under the current text
writes the row. Reopening (`orch-boot --reopen`) is
your partner's word only, asked for in chat first; where permissions prompt, `orch-boot`'s own prompt is a backstop,
not the consent.

**A domain whose orchestrator is already gone** still reads `online`. On your partner's word, a new session boots onto
it with `orch-boot` (a new token; read its WARNING lines out), runs the steps above that still apply, and sets
`closed`. Never touch another pool's records folder without its own partner's word; the one exception is an inbox item written through `orch-notify`, and the only message is the doorbell line it prints, to that effort's orchestrator, never its seats. The scope file stays in the records folder; a closed address already stops deliveries.

## Renaming the domain

A domain may change mid-effort; your partner's word, or a slug that no longer reads true.

- **The records folder keeps the absolute path it was created at.** Never re-derive it from the domain: your
  continuation records the path, and every `--dir` uses it. Seats change nothing: their dispatch holds the path.
- **The continuation's Roster names the current domain and "was `<old>`".** The current one is what every
  `--domain` and every new workspace name takes.
- **Rename and retag every live roster workspace and your own in the same step,** by your backend's create rules (a
  tag option may replace a workspace's whole tag set). Then read back: a list by the new tag shows every live roster
  workspace and your own, and a list by the old tag shows none. On any miss, stop before any look-before-create: a
  workspace left on the old tag gets a duplicate made beside it.
- **Tell your partner** that the footer and `orch-questions list --all` keep showing the folder's name, which is the
  old domain.

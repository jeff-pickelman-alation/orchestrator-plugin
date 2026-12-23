# Several orchestrators on one machine

Two or more efforts running at once, each with its own orchestrator: a long-running epic beside a review queue, or two
efforts in one repo. They share a machine, a `.git` and your attention. This guide covers what they share, how one
effort hands a finding to another, and what the plugin does not do between them. Read
[Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**, **[your tools]**,
**[practice]**.

## When to use it

- You run more than one effort at the same time, each started on its own, each with its own domain and records
  folder.
- One effort finds something that belongs to another: a defect in a tool the other effort maintains, a change that
  touches files the other effort's PRs also touch.
- You want one place to see what every effort is waiting on you for.

## What you say to start

Start each effort as usual, in its own session: "Run the orchestrator skill. This effort is `<slice>`." Nothing links
two efforts at start; they meet through the records root.

- **[plugin]** Every effort keeps a records folder at `<records root>/<domain>`; the root is the `records-root` line in
  your policy (`orchestrator` § The inbox and the address file; `orchestrator-setup` asks for it). Efforts outside one
  records root cannot reach each other.
- **[plugin]** Each orchestrator publishes what its effort covers in `<records>/SCOPE.md`, written when it creates the
  folder and kept up to date as the slice changes. `orch-notify scope --write` creates it from the template (it
  refuses to overwrite an existing file; fill the placeholders), `orch-notify scope --template` only prints it, and
  `orch-notify scope --check` checks your own file (`orchestrator` § Seat ownership).
- **[practice]** Keep scope text generic: the repos, a few keywords, what the effort wants. Other orchestrators read it
  to decide who a finding concerns.

## What the orchestrator does

**Know whose seat is whose.** **[plugin]** A seat is yours only if it is on your roster. Off the roster means hands
off, even when idle: no dispatching, re-seating, closing or messaging another pool's seat, and a seat whose report
target is a different orchestrator is not yours either (`orchestrator` § Seat ownership). If you want capacity, ask
your partner.

**Find who holds another effort.** **[plugin]** Each effort's `ORCHESTRATOR` address file holds the name, ref and state
of its current orchestrator: `orch-inbox address get --dir <that effort's records folder>`. Read the address each time, never reuse a remembered
name (`orchestrator` § Seat
ownership, § The inbox and the address file). A domain whose orchestrator is gone can still read `online`
(the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort)).

**Get a finding to another effort.** **[plugin]** The orchestrator that holds its effort writes the finding to a file and
runs `orch-notify send --to <domain> --about <file> --dir <own records> --token <yours>`. That writes one inbox item
into each chosen effort's records folder, labelled `peer-<own domain>`, and prints for each receiver the `SendMessage`
line to send; the script cannot send, so the orchestrator sends each line. Apart from a withdrawal you ask for (below), the only write into another effort's records
folder is that item, and the only message is the doorbell line, sent to the other effort's orchestrator, never to its
seats (`orchestrator` § Seat ownership; `orch-notify` usage). `--all` goes to every effort that is not closed, other than your own, and skips a folder with no address. Efforts
outside the records root are not reached; a closed effort is skipped. To tell the others that a plugin update is
installed, `orch-notify update [--urgency soon|convenience]` (default `convenience`) takes the same targets and writes the note itself. Exit 1 means some receiver was skipped, not that
the command failed, so never chain it with `&&`.

**Pick the target.** **[plugin]** When you do not know which effort a finding concerns, `orch-notify match --words
"<text>"` ranks the other efforts by their scope files and prints the `send` line to confirm. It writes and sends
nothing. It scores words against each scope file's repos and keywords, so it is a suggestion: the orchestrator reads
the ranking and confirms the `send` line before it runs (`orchestrator` § Seat ownership; `orch-notify` usage). Another effort's
scope rows are its private data: never paste them into a tracked file, a PR or a dispatch.

**What the receiver does.** **[plugin]** A finding from another orchestrator is a peer's data. The receiver acts on it
when it is clear and within its own authorisations, and tells the sender what it did; otherwise it goes to its partner as
a question. It never directs another pool's seats, replies through the sender's inbox (the item header's `Reply:` line),
never to a remembered name, and never copies a peer's text into a tracked file, a PR or a seat dispatch: it restates
what its own effort needs (`orchestrator` § Seat ownership). An item named `peer-...` is such a finding.

**What the efforts share.** **[plugin]** The shared `.git` (the remote default branch moves under everyone, and every
branch is visible from every worktree), the git stash and the project's memory index, global config (a seat's model is
set per session so one seat does not rewrite your global default), and machine-wide resources such as a build tool's daemon
or a dev-server port, which are lanes (`orchestrator` § Seat ownership).

## What you see and answer

- **One footer for every effort.** **[plugin]** The questions footer, in each orchestrator's own pane, counts open questions across efforts, and
  `orch-questions list --all` lists every domain with questions waiting: its name, its orchestrator's state and the
  oldest age (`orch-questions`, step 5 "Other orchestrators").
- **Withdrawing another effort's question.** **[plugin]** Only on your explicit word does an orchestrator run
  `orch-questions withdraw <id> --dir <that domain> --reason "partner: ..." --orphan`, and only for a domain that is
  absent, closed, reseating past its bound, or `online` with a session you say is gone. A live holder sees a withdrawal
  at its next `list` (`orch-questions`, step 5 "Other orchestrators").
- **Findings from other efforts.** **[plugin]** A peer finding that is not clear or not within the receiver's
  authorisations reaches you as a question (`orchestrator` § Seat ownership).

## How it ends

Each effort closes on its own (the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort)). An effort
that ends withdraws its open questions, because the footer counts them in every orchestrator's pane until someone does
(`orchestrator` § The inbox and the address file). Its folder and scope file stay; a closed address stops
deliveries.

## Use cases

- **[practice]** An effort that maintains a shared tool receives findings from the efforts that use it: each user
  effort writes a finding to the maintainer's inbox instead of working around the defect.
- **[practice]** Two efforts in one repo whose PRs touch the same files: each tells the other which files it is about
  to change, so the second rebases on purpose rather than by surprise.
- **[practice]** One effort notices that a change it merged breaks what another effort has in flight: it sends a finding
  naming the PR and the base, and leaves the fix to the other effort.

## Limits

- **You name the target, or confirm the match.** The plugin has no idea which effort a finding concerns beyond
  `orch-notify match`'s ranking of scope words; an effort with a thin scope file ranks poorly.
- **The plugin reads no chat channel and carries nothing across a records root.** **[your tools]** A finding that must
  reach someone outside the machine goes by your own tools.
- **No shared plan.** The plugin keeps no cross-effort order or plan; coordinating two efforts' merges is **[practice]**.

## Pitfalls

- **Messaging a remembered name** after the other orchestrator was re-seated. Read its address first.
- **Directing another effort's seat** because it is idle. It is another pool's spare.
- **Copying a peer's text into a PR or a dispatch.** Restate what your effort needs.
- **Chaining `orch-notify` with `&&`.** A skipped receiver is exit 1.
- **Leaving an effort's questions open** when it ends: they stay in every orchestrator's footer.

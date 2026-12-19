# A bug-fix batch

A batch of related bugs, run triage-first: one seat reproduces and root-causes the batch, you rule on scope, and each
root cause then gets its own fix slice, usually a small number of seats at a time. Read
[Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**, **[your tools]**,
**[practice]**.

## When to use it

- Several reports probably share causes, so fixing them one by one would repeat work.
- You want a reproduction and evidence before anyone writes a fix.
- Fixes need your judgement on scope (split, fold in, defer) before they start.

## What you say to start

Name the batch and where the reports live: "Run the orchestrator skill. The batch is the bugs under this parent item.
Dispatch a triage seat to reproduce and root-cause them, with one evidence file per cause. Stop there and ask me."

- **[your tools]** The reports and their parent item live in your tracker. The orchestrator reads them with whatever
  tracker access the session has.
- **[plugin]** Triage is a seat's work, and the orchestrator keeps to adjudication (`orchestrator` § The boundary).

## What the orchestrator does

**Triage.** **[practice]** The first seat reproduces each report and writes an evidence file per cause: what was run, what
was seen, the root cause. The orchestrator checks the one claim each ruling rests on (`orchestrator` § Adjudicating).

**Rulings.** You decide scope: split or fold in, file or defer, design choices. **[plugin]** Each is asked as one
question with concrete options (`orchestrator` § Surfacing a decision), and each answer is recorded as a ruling in the
continuation. **[practice]** A ruling that must outlive the effort gets its own file.

**Tickets.** **[plugin]** Filing a ticket is the orchestrator's, once you rule it should exist
(`orchestrator` § Skill-driven work; the `orchestrator` skill's `references/filing-a-ticket.md` (§ Filing a ticket)), with the access your
tracker connector gives it. **[practice]** File what your rulings say to file, one item per root cause; out-of-scope
findings are ruled on like anything else.

**Fix slices.** One workspace per slice (`orchestrator` § One workspace per slice). The dispatch carries stop conditions,
**[practice]** such as ready for review, unexplained failures, or anything you want to see first. It also pins anything
that would collide between seats on one machine.

**The pipeline for each fix.** **[practice]** Local checks green, required CI green, the repo's review bots on the head
commit, a full review of the local branch before the PR opens (`orchestrated-seat`'s `references/implementing.md` (§ Project standards)), and any pass of
your own on the final head; a later push voids it. Bots are **[your tools]**.

**The review request.** **[your tools]** Once the fix is ready, the orchestrator can post the human-review request in
your team channel. **[plugin]** That is an outward-facing action, so it needs your ask each time, or a standing
authorisation you have given for exactly that, with the trigger and the format fixed (`orchestrator` § The boundary).

## What you see and answer

- Triage rulings, as questions with options (above).
- A UI check on the final head, when the repo's readiness bar asks for your pass. **[plugin]** Get your design look
  before the PR opens, and batch the feedback into one push (`orchestrator` § Merging and readiness).
- The merge hand-off: "Merge PR <n>?" with the exact head-pinned command (`orchestrator` § Merging and readiness).
  **[your tools]** If your repo merges through a queue, you enqueue; the orchestrator hands you the command and reads the
  merged state afterwards (`carrying-a-pr` § Merge queue).

## How it ends

- **Merged is the end of the fix for the effort.** **[plugin]** Read from the forge, not assumed
  (`orchestrator` § Merging and readiness). **[practice]** Whether the ticket then reads done is your tracker's rule;
  follow it.
- **When a fix waits on something outside the repo** (a change that must be live first), **[practice]** wait for it with a
  watcher you start, with a time cap, and dispatch a fresh seat when it lands. A watcher may outlive the session that
  armed it, so check for one before arming another.
- **Close-out.** **[plugin]** Close out a slice's workspace when the PR has merged, the seat's continuation is validated,
  any only copy is copied out and checked, and the worktree is clean (`orchestrator` § One workspace per slice).
  **[practice]** Stop anything the seat left running, then archive, delete the branch, and update the roster.

## Pitfalls

- **Assert the base before the first commit** (`carrying-a-pr` § Before the first commit: assert the base).
- **Address a seat by the name your adapter documents** (the Paradev preset uses the session name). **[practice]**
- **Read a CI log from its first error** before relaying a failure. **[practice]**
- **Update a dispatch when a ruling it calls pending is settled,** or the seat keeps working to the old line. **[practice]**

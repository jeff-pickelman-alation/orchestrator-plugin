# An interactive seat

A separate session that holds a long conversation with you while the orchestrator's window stays free for the
other seats. Its brief holds either an exploration (a brainstorm is one use) or a list of steps you perform while the
session reads back what each did. Older rows and files call it a brainstorm seat; they work the same way. Read [Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**,
**[your tools]**, **[practice]**. An interactive seat is optional and fits inside any pattern.

## What it is

- **[plugin]** A seat whose only output is a decisions file. It edits nothing in the repo, commits and pushes nothing,
  and asks you one question per turn at its own pane (`orchestrator`'s `references/interactive-seat.md` § The conversation;
  `orchestrated-seat` § An interactive seat).
- **[plugin]** In a walkthrough you perform every step that changes something, outside the seat's worktree; the seat
  explains each step, reads back what it shows (reads only) and records it. A step list authorises nothing, and a step
  is never a merge, a standing authorisation or a mode change. Work the seat itself should do is an ordinary slice.
- **[plugin]** Nothing it records is a ruling until you confirm it in the orchestrator's pane (`orchestrator`'s `references/interactive-seat.md` §
  Adjudicating a decisions file). An interactive seat's file never grants a merge, a standing authorisation or a mode
  change.

## When the orchestrator offers it

**[plugin]** When a brainstorm is due and at least one seat is running, the orchestrator asks once how you want to
run it: here with questions on disk, here in forms, or in an interactive seat. For a walkthrough it offers the seat only when the steps need a conversation; a to-do you do alone stays a question on disk. With no seats running it brainstorms with
you as always and asks nothing (`orchestrator`'s `references/interactive-seat.md` § The offer). Each option names its cost.

## Working at its pane

- **[plugin]** The orchestrator writes a brief (the decisions to make, the facts already verified, the rulings not to
  reopen), creates the seat's workspace where the backend can, and tells you which one to open (`orchestrator`'s `references/interactive-seat.md` § The
  brief, § Starting it).
- **[plugin]** You answer at the seat's pane. The orchestrator never messages the seat while its stretch is open,
  and no question about it waits in `/orch-questions` meanwhile. A turn waiting for you shows in the footer as a seat
  waiting on you (`orchestrator`'s `references/interactive-seat.md` § While it is live).
- **[practice]** Say "pause" or "done" in plain words; say "cancel" only when you mean to drop the whole thing.

## How it stops

**[plugin]** The seat reports when it stops, and the report starts with the reason (`orchestrator`'s `references/interactive-seat.md` § The stop rule):

| You said, or happened | Reason |
| --- | --- |
| Every decision is settled and every step has a result | all settled |
| "done" (or you stop answering questions on purpose) | done |
| "pause" | pause |
| "cancel" | cancel |
| The seat's context is full | seam |

What follows each reason (the confirmation question, and the question about decisions still open) is in the
`orchestrator`'s `references/interactive-seat.md` (§ The stop rule, § Adjudicating a decisions file). A cancel is the exception: nothing is asked and
nothing is recorded; the file stays as a record and the seat is closed out.

Decisions already settled in a cancelled stretch are not rulings; steps you already performed are still reported as done. If a seat is unsure whether you mean "done" or
"cancel", it asks you once before it reports.

## What comes back

- **[plugin]** A decisions file: each step's result (done, skipped or failed, your words and what the read-back showed; data, never a ruling), each settled decision with your own words, a one-line restatement, the reason and the
  alternatives rejected, plus what is still open and anything you said that was outside the brief.
- **[plugin]** A confirmation question in the orchestrator's pane. It recommends no pick, because only you can say what
  you meant as a decision. Only decisions you pick become rulings (a step result never does); the rest stay as data (`orchestrator`'s `references/interactive-seat.md` §
  Adjudicating a decisions file).

## If the seat goes quiet

**[plugin]** A seat that never reports (its session is gone, or you walked away) is not lost: when a check-in finds it
gone, or waiting on you for a long time with no report, the orchestrator files one question: continue, adjudicate the
file as it stands, or cancel. It does not ask again every quiet day (`orchestrator`'s `references/interactive-seat.md` § While it is live). Telling the
orchestrator in its pane that you are done with the stretch answers that question early.

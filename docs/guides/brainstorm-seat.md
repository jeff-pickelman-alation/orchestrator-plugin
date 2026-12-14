# A brainstorm seat

A separate session that holds a long design conversation with you while the orchestrator's window stays free for the
other seats. Read [Choosing a pattern](choosing-a-pattern.md) first for what the labels mean: **[plugin]**,
**[your tools]**, **[practice]**. A brainstorm seat is optional and fits inside any pattern.

## What it is

- **[plugin]** A seat whose only output is a decisions file. It edits nothing in the repo, commits and pushes nothing,
  and asks you one question per turn at its own pane (`orchestrator`'s `references/brainstorm-seat.md` § The brainstorm;
  `orchestrated-seat` § A brainstorm seat).
- **[plugin]** Nothing it records is a ruling until you confirm it in the orchestrator's pane (`orchestrator`'s `references/brainstorm-seat.md` §
  Adjudicating a decisions file). A brainstorm seat's file never grants a merge, a standing authorisation or a mode
  change.

## When the orchestrator offers it

**[plugin]** When a brainstorm is due and at least one seat is running, the orchestrator asks once how you want to
run it: here with questions on disk, here in forms, or in a brainstorm seat. With no seats running it brainstorms with
you as always and asks nothing (`orchestrator`'s `references/brainstorm-seat.md` § The offer). Each option names its cost.

## Working at its pane

- **[plugin]** The orchestrator writes a brief (the decisions to make, the facts already verified, the rulings not to
  reopen), creates the seat's workspace where the backend can, and tells you which one to open (`orchestrator`'s `references/brainstorm-seat.md` § The
  brief, § Starting it).
- **[plugin]** You answer at the seat's pane. The orchestrator never messages the seat while the brainstorm is open,
  and no question about it waits in `/orch-questions` meanwhile. A turn waiting for you shows in the footer as a seat
  waiting on you (`orchestrator`'s `references/brainstorm-seat.md` § While it is live).
- **[practice]** Say "pause" or "done" in plain words; say "cancel" only when you mean to drop the whole thing.

## How it stops

**[plugin]** The seat reports when it stops, and the report starts with the reason (`orchestrator`'s `references/brainstorm-seat.md` § The stop rule):

| You said, or happened | Reason |
| --- | --- |
| Every decision is settled | all settled |
| "done" (or you stop answering questions on purpose) | done |
| "pause" | pause |
| "cancel" | cancel |
| The seat's context is full | seam |

What follows each reason (the confirmation question, and the question about decisions still open) is in the
reference's § The stop rule and § Adjudicating a decisions file. A cancel is the exception: nothing is asked and
nothing is recorded; the file stays as a record and the seat is closed out.

Decisions already settled in a cancelled brainstorm are not rulings. If a seat is unsure whether you mean "done" or
"cancel", it asks you once before it reports.

## What comes back

- **[plugin]** A decisions file: each settled decision with your own words, a one-line restatement, the reason and the
  alternatives rejected, plus what is still open and anything you said that was outside the brief.
- **[plugin]** A confirmation question in the orchestrator's pane. It recommends no pick, because only you can say what
  you meant as a decision. Only decisions you pick become rulings; the rest stay as data (`orchestrator`'s `references/brainstorm-seat.md` §
  Adjudicating a decisions file).

## If the seat goes quiet

**[plugin]** A seat that never reports (its session is gone, or you walked away) is not lost: when a check-in finds it
gone, or waiting on you for a long time with no report, the orchestrator files one question: continue, adjudicate the
file as it stands, or cancel. It does not ask again every quiet day (`orchestrator`'s `references/brainstorm-seat.md` § While it is live). Telling the
orchestrator in its pane that you are done with the brainstorm answers that question early.

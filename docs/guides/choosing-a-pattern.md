# Choosing a pattern

Four ways of working with an orchestrator have settled out in use: a standing review queue, a planned epic, a
triage-first bug batch, and any of those spread across several repos. A separate page covers running several
orchestrators at once. An interactive seat, a session that holds a long conversation with you (a design exploration, or steps you perform) while the others
work, fits inside any of them. This page helps you pick one and lists what all
of them share. It is the index of the guides in this folder.

## What the labels mean

Every guide marks who does what, because the plugin is a set of skills, commands and hooks, and most of a working
pattern runs on your own tools:

- **[plugin]** the plugin does it. A skill, an `orch-*` command or a hook; the line cites the skill and section.
- **[your tools]** your own tools do it: a chat connector, a forge search, a tracker, review bots, a merge queue, a
  background watcher you start. The plugin reads no chat channel, and it files a ticket only once you have ruled one should exist or an approved plan names it.
- **[practice]** a practice that works. It is not a plugin rule, and you can run the pattern without it.

Only a **[plugin]** line claims plugin behaviour. The plugin's rules live in its skills; the guides point at them by
name and section instead of restating them.

## Which pattern

| You have | Use | The shape |
| --- | --- | --- |
| A stream of things that arrive and each need handling, on demand (pull requests to review, feedback to triage) | [A review queue](review-queue.md) | One long-lived orchestrator, one short-lived seat per item |
| A planned body of work you can split into slices, running for days or weeks | [An epic](epic.md) | A slice plan, 2-4 seats at a time, each slice carried to a merge |
| A batch of related bugs | [A bug-fix batch](bug-fix.md) | A triage seat first, then one fix slice per root cause |
| Any of the above across more than one repo | [Several repos](multi-repo.md) | The same orchestrator, one seat per repo, each under its own repo's rules |
| More than one effort running at once on a machine | [Several orchestrators](several-orchestrators.md) | One orchestrator per effort; findings pass between their inboxes |

A long design question that should not fill the orchestrator's window is an [interactive seat](interactive-seat.md),
used inside whichever pattern you picked.

**[practice]** If you are unsure, start with an epic of one slice: its plan is cheap to change, and the pattern
shows itself as the work comes in.

## What is common to all of them

- **The orchestrator never implements.** It triages, briefs, adjudicates and holds state; seats edit, test, push and
  answer review threads. **[plugin]** `orchestrator` § The boundary, § Recognising that you are about to break the
  boundary.
- **Briefs are files, and results come back as files.** Each seat gets a dispatch file naming its task, the rulings
  that apply, the gates and where it stops; it writes its report to the inbox, and the orchestrator cites the report by
  path instead of pasting it. **[plugin]** `orchestrator` § Dispatching, § The inbox and the address file;
  `orchestrated-seat` § One turn, one report.
- **One question per decision.** What needs you is asked as a question with concrete options and a recommendation,
  never buried in a report. **[plugin]** `orchestrator` § Surfacing a decision. Before it asks, the orchestrator
  re-derives the single claim the decision rests on (`orchestrator` § Adjudicating).
- **Standing authorisations are narrow.** One recurring outward-facing action with a fixed trigger and format can be
  authorised in advance. Merging is never one. **[plugin]** `orchestrator` § The boundary; your policy file records them
  ([Policy options](../../README.md#policy-options)).
- **Merged is read from the forge, never inferred.** A queued PR can look open, clean and approved. **[plugin]**
  `orchestrator` § Merging and readiness; `carrying-a-pr` § Merge queue.

Habits that apply to every pattern (the dispatch template, read-back, close-out, context discipline, spend) are in
[Habits](habits.md). What a session's credential can reach, and the gates in front of a release, are in
[A security setup](security-setup.md).

## Before you start

Install the plugin and run `orchestrator-setup` once (see the [README](../../README.md#first-run)). For a repo you will
run efforts in, also run its repo-profile step, which names that repo's review skill, its readiness bar and its review
channel (`orchestrator-setup` § The repo profile). Without a profile the orchestrator asks you what "ready" means for
the repo and records the answer in its continuation (`orchestrator` § Dispatching).

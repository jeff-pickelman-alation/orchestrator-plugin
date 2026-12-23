# Habits

Habits that make every pattern in [Choosing a pattern](choosing-a-pattern.md) work: how to brief a seat, how to check
what comes back, how to end a slice, how to keep the orchestrator's context for judgement, and how to keep spend down.
Labels: **[plugin]** the plugin does it; **[your tools]** your own tools do it; **[practice]** a practice that works,
not a plugin rule.

## A dispatch template

A dispatch is a file at an absolute path, written completely before the seat starts, because the seat reads it the moment
it starts (`orchestrator` § Dispatching). **[plugin]** It holds these, among others (the skill's full list is the authority):

1. **The task**, with every step enumerated, and "complete all of these in one turn, report once at the end".
2. **The rulings that apply**, as evidence and not conclusions: paths, `file:line`, each marked verified or assumed. A
   set derived from the tree goes in as the command that derives it, plus your count as a control.
3. **The gates**, by name: the review gate for runtime code, the checks, the readiness bar.
4. **The stop conditions**, and where the slice ends.
5. **The model** for the seat and for its subagents.
6. **Where to report:** the records folder, with the instruction that the message starts with the report's absolute
   path.
7. **A pointer to the standing rules,** not a restatement: "run `orchestrated-seat` in full", and "read `<skill>`
   yourself".

**[practice]** Keep a shared standing-rules file for a domain, covering what every seat in it must know, and point
dispatches at it. Send a mid-flight ruling as a small overrides file plus a one-line message, and update a dispatch when a
ruling it calls pending is settled. **[plugin]** The prompt that starts a seat is one line pointing at the dispatch file
(`orchestrator` § Retiring a seat).

A seat also gets an explicit invitation to push back: "verify against the tree you are on, and say which tree".

## Read-back

Verify what was posted, merged or filed from the source of record, not from a report about it.

- **[plugin]** A seat's data is usable and its verdict is not: re-derive the one claim a decision rests on
  (`orchestrator` § Adjudicating). A seat's "ready" is re-checked on the current head before the orchestrator says
  "ready", and a pending check is not a passing one (`orchestrator` § Merging and readiness).
- **[plugin]** Before text built from a seat's report leaves the effort, each fact in it is checked at its source, cut,
  or marked unverified; a seat cites the source of any label it attaches to an identifier, or marks the label inferred
  (`orchestrator` § Adjudicating; `orchestrated-seat` § Evidence rules).
- **[plugin]** After a merge, the PR reads merged and each ticket it should close reads closed; only the forge's merged
  timestamp counts (`orchestrator` § Merging and readiness; `carrying-a-pr` § Merge queue).
- **[plugin]** A review on the head is not a review until its body is read (`carrying-a-pr` § The review channel).

## Close-out

**[plugin]** Close out a slice's workspace only when every condition holds, each re-checked right before acting: the PR
has merged (read from the forge), the seat has validated its continuation or has nothing to hand over, anything that is the
only copy has been copied out and the copy checked, and `git status --porcelain` is empty. Then drop it from the roster
(`orchestrator` § One workspace per slice). The effort has its own close-out, in a fixed order
(the `orchestrator` skill's `references/effort-lifecycle.md` (§ Closing out the effort)).

**[practice]** A short checklist per slice: stop anything still running, copy untracked artifacts out of the worktree and verify the
copy, confirm a clean tree, archive the workspace, delete the branch once the archive reports deleted, update the roster.

## Context discipline

**[plugin]** The orchestrator's context cannot be refilled, so it is spent on judgement (`orchestrator` § Overview).

- **Every fact has one home.** Cite a seat's report by its path and never restate it (`orchestrator` § Anti-patterns).
  **[practice]** State goes in the continuation, rulings in ruling files, evidence in a reports folder.
- **Rewrite the continuation at each seam,** snapshotting the old State and Next step into a history file first
  and reading that file only on demand (`orchestrator` § Writing the record; `context-continuation` § What a continuation
  holds).
- **Decide where a seat is cleared when you size the slice,** with a scope cap on the dispatch, so a clear is planned and
  not lucky (`orchestrator` § Planning the clear).
- **Validate a continuation cold** before a clear (`context-continuation` § Validate it cold).
- **Seats push heavy checks into subagents** and return paths and counts (`orchestrated-seat` § Subagent selection for paths and counts, `orchestrated-seat`'s `references/implementing.md` (§ Project standards) for the heavy checks).

## Spend

The same three means as in the [README](../../README.md#keeping-token-and-review-spend-down), as habits:

- **Pick the model by the next stretch of work.** State the seat's model in every dispatch and justify the top tier by the
  work, not the slice's label (`orchestrator` § Choosing a model, § The seat's model). **[plugin]** Never by what it
  costs. Your policy file holds the model for each tier.
- **Spend bot reviews deliberately.** On an on-demand channel, request once when the PR is otherwise ready, once more
  only after a push that changes behaviour, and batch your fixes into one push per round (`carrying-a-pr` § The review
  channel, § One push per round). **[practice]** Get your own design pass in before the first push, since every push after
  a PR opens buys a CI run and a new review round or a re-request (`orchestrator` § Merging and readiness).
- **Avoid wasted and repeated runs.** Keep the orchestrator's own calls to adjudication reads
  (`orchestrator` § Choosing a model). With the `orchestrator-nx` preset, run build-tool commands through its lane so
  parallel runs do not exhaust memory and get killed mid-run (`nx-lane` § Why the lane exists). **[practice]** A run killed
  by an outside limit is a void, not a pass or a fail: re-run it after the limit resets.

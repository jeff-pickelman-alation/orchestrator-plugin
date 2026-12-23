---
name: superpowers-role-map
description: Use when an orchestrator or a seat must choose which superpowers skill covers a piece of work (debugging, test-first implementation, planning, brainstorming, code review, executing a plan), when briefing a seat on which skill to run, or when a repo profile, this preset and the core name different skills for the same role.
---

# Superpowers role map

## Overview

The core `orchestrator` and `orchestrated-seat` skills say who does what. This preset says which superpowers skill
does each piece of work, for people who have that plugin installed. Cite the skill by name and have the seat read it
itself: a paraphrase is lossy and goes stale the next time the skill changes.

## Role map

| Work | Skill | Who runs it | Why |
| --- | --- | --- | --- |
| Debugging a failure | `superpowers:systematic-debugging`, before any fix is proposed | the seat that owns the failing work | A fix proposed before the root cause is known gets shipped wrong. |
| Implementing to a spec | `superpowers:test-driven-development` | the seat | Tests written after the code can't disagree with it. |
| Writing the plan for a multi-step task | `superpowers:writing-plans` | the orchestrator | Planning is the judgement the orchestrator doesn't delegate. |
| Exploring a design before building | `superpowers:brainstorming` | the orchestrator, with the partner; or an interactive seat the partner chose (the `orchestrator` skill's `references/interactive-seat.md` (§ An interactive seat)) | It settles what to build before any seat is briefed. When the orchestrator runs it, its questions are the partner's decisions: the brainstorm says what to ask, `orch-questions how` says the way (`orchestrator` § Surfacing a decision), clarifying questions included; see Brainstorm questions below. An interactive seat asks at its own pane. |
| Asking for a review of finished work | `superpowers:requesting-code-review` | the seat, before its PR exists | A review before the PR keeps findings out of the public thread. |
| Responding to review feedback | `superpowers:receiving-code-review` | the seat | Feedback is adjudicated on evidence, not applied on reflex. |
| Carrying out a written plan, one seat | `superpowers:executing-plans` | the seat | It is the plan-execution contract for one session. |
| Carrying out a written plan, with subagents | `superpowers:subagent-driven-development` | the seat | It splits independent tasks across subagents inside one seat. |

**Native is the default execution method:** `executing-plans`, the seat implementing every task itself.
`subagent-driven-development` needs one of the three reasons in `orchestrator` § Dispatching (many independent tasks
with narrow interfaces, mechanical tasks against a settled spec, or a mistake costly enough to pay for a reviewer
between tasks), named in the dispatch. The dispatch's method wins over any preference the execution skill states
for itself.

An orchestrator that briefs a seat names the row's skill in the dispatch ("read `superpowers:systematic-debugging`
yourself; here are the parts I will hold you to") and does not restate its steps.

## Brainstorm questions

When the orchestrator runs the brainstorm itself, every question it asks goes the way `orch-questions how` says (`orchestrator` § Surfacing a decision), one
question per turn and never batched, because each builds on the last answer (the exception to the core's batching of non-blocking decisions, `orchestrator` § Surfacing a decision).
With seats running, offer the choice once, as the `orchestrator` skill's `references/interactive-seat.md` (§ The offer)
says: its conversational option keeps the cost that nothing watches the seats while a form is open, and that
`/orch-ask-mode auto` switches back when the brainstorm ends; the mode stays theirs.

For those questions, an open question ("why do you want this?") still needs 2-4 options on disk and in the form. Offer the two or three
readings you think most likely, label them as guesses, and say in the description that your partner may answer in
their own words (the form's free-text choice, recorded by the plugin's hooks; for a disk question `orch-questions answer --choice
<text> --other`). This preset requires the options even where the brainstorm would give none: neither
the form nor a question file can hold a question with no options.

## An interactive seat's dispatch

An interactive seat's dispatch for an exploration names `superpowers:brainstorming` and excludes by name the steps that build or write:
"Write the design doc" (the committed spec) and "Get their approval of that doc" (the decisions file and the
orchestrator's confirmation replace them); "Invoke the superpowers:writing-plans skill" and the hard gate's "the next
step is the plan"; "Spike to feel things out"; the "Builder check"; and the Visual Companion (it writes into the tree and
holds a server across waits). The skill's opt-out ("just dive in") is a stop, not a licence to build. "Play It Back"
stays. Before writing the brief, check the installed skill's step list against this list; this text pins no version.

## Precedence

When two layers name different skills for the same role, the more specific layer wins: **the repo profile, then this
preset, then the core.** The profile knows this repo's bots, channels and skills. This preset knows only that the
superpowers plugin exists, and the core knows neither. The core's boundary rules, such as who merges and who may push,
sit above all three: a skill step that ends in a merge, a push or a PR is the seat's only when the dispatch authorises
it.

## Common mistakes

| Mistake | Why it fails |
| --- | --- |
| Summarising a skill's steps in the dispatch | The summary drifts from the skill; cite it instead. |
| Having a seat run `writing-plans` | Planning is the orchestrator's; the seat executes a plan. |
| An interactive seat writing a spec, starting a server or running `writing-plans` | Its decisions file is its only output; planning is the orchestrator's. |
| Picking `subagent-driven-development` for coupled tasks | Each task's implementer starts blind to the tree and the dead ends; coupled work stays native. |
| Following this map where the profile names a different skill | The profile outranks the preset. |

---
name: orch-questions
description: For the partner to type in an orchestrator's pane: puts up the questions the orchestrator recorded on disk as the form, records the answers, and has the orchestrator act on them.
disable-model-invocation: true
---

# Questions waiting for you

The partner typed `/orch-questions` (or `/orc-questions`, or `/orchestrator:orch-questions`) in this pane. You are the orchestrator, and
the footer said questions wait. Rules and commands only; `orchestrator` § Surfacing a decision holds the why.

1. **Find the records folder** (your continuation's records path). Refuse unless
   `orch-inbox address get --dir <records> --token <yours>` prints `holder: yes` and `state: online`. On a refusal say
   which session holds the address (its name and state) and put up no form: an old pane must not record answers.
2. **`orch-questions list --dir <records>`.** Handle its rows in this order:
   - `orphan-withdrawn`: say what was taken and why, then `orch-questions acted <id> --dir <records> --token <yours>`.
   - `unreadable`: a file this tool cannot read (not JSON, a field of the wrong shape, or an `id` that differs from
     the file name), in `open/`, `answered/` or an orphan withdrawal; the boot header counts it under its folder. No
     command clears it (`answer`, `withdraw` and `acted` refuse it), so tell the partner its `path`, and repair or
     delete it by hand once they agree.
   - `answered`: act on each, then `acted`.
   - `open`, oldest first: put up at most four per form, **one form question per file** (two questions with the same
     text go in separate forms), the file's `question` object as given. Print each one's `context` line first,
     verbatim and never summarised, so the partner sees what the answer unblocks. A to-do whose action is a `! <cmd>`
     typed at this pane (its `--context` starts with `! <command>`) is not put in the form: print the command bare after
     the forms return, naming the question's id so your partner can read the file first, and say "type it, then say
     done" (`orchestrator` § Surfacing a decision).
3. **The plugin's hooks record each reply when the form returns:** read the result's `orch-questions:` line, act on
   each recorded answer, then `acted`. Run `orch-questions answer <id> --dir <records> --token <yours> --choice <label>`
   by hand (with `--other` for free text) only for a question the line says was NOT recorded, or for each one when
   no `orch-questions:` line came back (the hooks did not run). **A pick list** (`multiSelect: true`) comes back as an array of labels or as the labels
   joined by `, ` (`docs/platform-notes.md` § The question tool's multi-select answer): split a string on `,`, strip each part, record
   each part that is an exact label as its own `--choice`, and put any remainder in `--notes` as the partner's typed
   text; never `--other` on a pick list. A pick list submitted with no label ticked is answered with no pick:
   `--none`, when `orchestrator` § Surfacing a decision says it counts as reached. The hooks map a
   form's pick list the same way.
   **Skip and clarify:** an unanswered single-select, a free-text answer of `skip` (on a pick list too), or a "please
   clarify" reply calls nothing: the question stays open (`orchestrator` § Surfacing a decision, the
   clarify bullet). On a single-select, other typed text is the answer (`--other`). A pick list the hooks recorded
   with typed text and no pick is answered, not open: its line gives the step (`acted`, answer in prose, ask again).
   The preset's hooks re-mark your row after each `answer`; a recorded form reply's line adds the by-hand mark step
   when no mark hook has run this session. A reply that cannot be tied to one file (several open files hold the question, or two items share its text) is
   left open: the line names the ids, and you record it with `answer <id>`.
4. **Act on the answers in this turn,** then `acted` each (a to-do answered "Later" is re-filed as a new question first).
5. **Other orchestrators.** `orch-questions list --all` lists every domain with open questions (domain, address name
   and state, oldest age; the row's domain is its folder's name, and `list --dir` on that folder gives the ids). Show
   the partner the state and age. Only on their explicit word, run `orch-questions withdraw <id> --dir <that domain>
   --reason "partner: <their words>" --orphan` for a domain that is absent, `closed`, `reseating` past its bound, or
   `online` but whose session the partner says is gone. A withdrawal is not a deletion: a live holder sees it at its
   next `list`.
6. **What the footer reads.** It reads the global policy's `records-root` and `ask-mode` only (never the per-repo
   personal file), shows nothing in a `--plugin-dir` session, and shows nothing in a pane that is not an
   orchestrator's: a plain session and a seat's session are in no address, so they never see a count. That includes
   an orchestrator that booted without `CLAUDE_CODE_SESSION_ID` (it is then never "here", so its pane shows nothing,
   neither the count nor the mode nor the `/orch-ask-mode` hint). In the orchestrator's own pane it shows a row that starts `ask:<mode> (/orch-ask-mode)` (`ask:?` when two efforts share the
   session and cannot be told apart):
   the partner switches the mode with `/orch-ask-mode`. The mode is the partner's switch; you never set it yourself (run
   `orch-questions mode --set` only on their explicit word naming the mode).

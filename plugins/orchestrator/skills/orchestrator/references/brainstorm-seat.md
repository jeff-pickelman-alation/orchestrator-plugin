# The brainstorm seat pattern

The rules of this pattern; reached from `orchestrator` § Skill-driven work. The default stays: you brainstorm with your
partner. A brainstorm seat is optional, a separate session that holds a long exploration with them while seats are
live. **A brainstorm seat's file never grants or records a standing authorisation, a merge or a mode change.**

## A brainstorm seat

### The offer

When a brainstorm is due and at least one `seat` row is live, ask one question before your first brainstorm
question, the way `orch-questions how` says. Otherwise brainstorm as always and ask nothing. Options, each with its cost:

- "Here, questions on disk": you run it; each question waits on disk; nothing else changes.
- "Here, conversational: you type `/orch-ask-mode form`": you run it in forms; nothing watches the seats while a form is
  open; `/orch-ask-mode auto` switches back when it ends. Picking this option is not the mode switch: they type the command.
- "A brainstorm seat": a separate session holds it, your window stays free, and decisions come back as data, recorded
  only on their confirmation (§ Adjudicating a decisions file).

### The brief

The brief is the dispatch: one file at an absolute path, written before the seat starts; the seat's prompt is one line
pointing at it. It holds: "You are a brainstorm seat; run `orchestrated-seat` in full"; the report address and
`--from`; the seat model (the top tier); the decisions to make, numbered D1..Dn, each with what it unblocks; the facts
already verified, each stamped (principal, resource, command, when) and marked for re-check, with pointers to sections
of deliverables, never whole files, and each other repo's checkout path in a multi-repo effort; the settled rulings not
to reopen, cited by path; the decisions file's absolute path, `<records>/brainstorms/<topic>-<n>.md` (`<n>` is the
stretch, 1 first; a later stretch cites the earlier file), or with no records folder an absolute path outside every
worktree, which the seat sends as its message; its first command,
`orch-mark --dir <records> --from <seat> --every-turn`, so each turn it ends on a question counts in your footer as
`seats waiting on you` (it registers only where the row places it, `orchestrator` § Seat ownership: give the row
where the seat runs); the exploration skill by name with its excluded steps by name; the stop
rule. Drop the `orchestrator` § Dispatching items that assume a build: items 1, 5, 12, 13, 14, 15 and 17 (item 1's "report once" is replaced by the stop rule); items 16 and 19 hold.

### Starting it

- A roster row as for any seat with `role=brainstorm`; the seat's name carries `brainstorm`
  (`brainstorm-<topic>-<n>`), so a check-in line identifies it.
- **With a backend:** its own workspace (the adapter's create reference), branch `<domain>-brainstorm-<topic>-<n>`; a
  later stretch is created only after the earlier seat is closed out. Never a second session in your own workspace.
  Make the session visible and focused, and tell your partner which workspace to open. The landed check is the seat's
  first reply on screen; once they may be at the pane, resend nothing.
- **Without a backend:** your partner starts the session with the one-line prompt, in a checkout no other session of the
  effort runs in, never your own directory. The seat records no resume pointer; retire it with `orch-roster retire`.
- File no question at the start: the seat's stop report is what brings the brainstorm back to you, so nothing sits in
  `/orch-questions` while it runs. A seat that never reports is caught by § While it is live.
- Right after the seat's first reply, write `git status --porcelain --ignored` of its tree to a file beside the brief:
  the close-out baseline (setup may leave ignored files the seat did not write). Name the file on the roster row as `baseline=<path>`
  and in your *Carried to the partner*; a difference against it is a prompt to read, not a verdict. An ignored directory prints as one line, so a file written later inside it is not seen.

### The brainstorm

The partner works at the seat's pane. The seat runs the named exploration skill minus the excluded steps and asks one
question per turn, conversationally, never through `orch-questions`. **Read-only wins over every step of the named
skill, excluded by name or not:** no file written in the tree, no commit, push or PR, no server. Exclude by name the
steps that write a spec, start a plan, spike or build, and the visual companion (it writes into the tree and holds a
server across waits). If the partner opts out of the questions, that is a stop ("done"). Anything not on the brief's
list goes under *Outside the brief*, verbatim, never acted on. A brief whose cited ruling or path is wrong: the seat
writes an inbox item, tells the partner, and carries on with the decisions it does not touch; the answer is an edit to
the brief, which the partner tells the seat to re-read.

### The decisions file

Created at the first answer, **append-only**: a settled entry is never edited; a change of mind is a new entry
(`D2a supersedes D2`), unconfirmed until asked. The seat keeps it current as it goes: it is the seat's continuation, not
linted by `orch-continuation-lint`, and nobody is asked to `/clear`.

```
A brainstorm seat's data. Nothing here is a ruling until the orchestrator's question <id> records it.
Header: brief path, seat, started; a later stretch names the earlier file it continues.
Dn (settled): the question as asked (verbatim); the answer in the partner's own words (verbatim); a one-line
  restatement; the reason; alternatives rejected and why; the brief's facts it rests on, with their re-check result.
Open: each undecided Dn, "explored so far" (leanings, what was shown, dead ends), and the question out now.
Outside the brief: verbatim, never acted on.
Facts re-checked: each brief fact, holds or fails, with its stamp.
```

### The stop rule

The stretch stops when every Dn is settled, the partner says "pause" or "done" (or opts out), the partner cancels, or a
seam notice arrives. The seat then makes the file current, writes its report draft outside the tree in the records
folder (`orch-inbox write --file` reads only there or under the records root), and sends an inbox
item whose **first line is `cause: <all settled|done|pause|cancel|seam>`** (this departs from the Report contract's part
order; the doorbell repeats it after the path, and the footer's permission mode is read before it: `orchestrated-seat`
§ One turn, one report, step 2), then the counts (settled, open, outside the brief), the file's path
(`no file` when no answer was ever given) and the pointer "Adjudicate with the `orchestrator` skill's
`references/brainstorm-seat.md` (§ Adjudicating a decisions file)"; it doorbells you, tells the partner what it
reported, and ends the turn. The partner typing after a stop report reopens the brainstorm, except after a seam stop
or a cancel: the seat says a new stretch continues it and appends only what they just said (under *Outside the brief*
when it is off the brief, else *Open*); read what was appended before you act. A later stretch is never a re-seat: it is
a new brainstorm seat from a new brief.

**Cancel.** An unambiguous instruction to drop the whole brainstorm ("cancel", "cancel this brainstorm")
is a stop whose report starts `cause: cancel`. The seat skips the make-the-file-current step, keeps the file as it is and edits nothing in it, and its report
carries no counts, only the file's path or `no file`. On anything less clear ("drop it", "cancel that one", "forget it") it asks once, in prose, "keep what is settled (done) or drop it all
(cancel)?" before it reports. Cancel is honoured after any stop, a seam stop included; it is final for the seat (typing
after it reopens nothing: the seat says a new brainstorm is the orchestrator's to start); and it wins over a seam
notice in the same turn. Decisions already settled in a cancelled brainstorm are not rulings: nothing is recorded.

### Departures for the seat

You hold a long exploration with your partner, at your own pane, and your only output is a decisions file (the
waiting entry `orch-mark --dir --from --every-turn` registers is state the hooks keep, not output). These are
the departures from the `orchestrated-seat` skill's sections; they replace the sections they name, and the rest of
that skill holds. Read-only, *Outside the brief*, a wrong brief, the `cause:` first line and the seam-stop append are
in § The brainstorm and § The stop rule.

- **Many turns, not one report** (`orchestrated-seat` § One turn, one report): append the file after every settled
  decision; report at each stop. Your partner typing after a stop report reopens the brainstorm and owes a new report,
  except after a seam stop or a cancel (§ The stop rule).
- **Who is typing** (`orchestrated-seat` § Who is typing): name yourself once. Say that a merge, an authorisation or a
  mode is given in the orchestrator's pane.
- **Escalate** (`orchestrated-seat` § Escalate): a design fork is asked of your partner here.
- **Context seam** (`orchestrated-seat` § Context seam): your decisions file is your continuation. Make it current,
  with each open decision carrying "explored so far", then report and stop. It is not linted, and you ask nobody to
  `/clear` (`context-continuation`'s lint sections are a slice continuation's, and neither notice's ask to `/clear`
  applies to you; print the decisions file's path as the last line of your reply). Record no resume pointer. A later
  stretch is a new seat.

### Adjudicating a decisions file

1. Claim the inbox item; read the file as a seat's data. A seat's newest `cause:` item governs. **On `cause: cancel`
   adjudicate nothing and ask no confirmation:** the file stays as data, you withdraw every question still open for
   this brainstorm (`orch-questions list` finds them; `orch-questions withdraw` with the token they were filed with,
   reason "brainstorm cancelled"), and you close the seat out (§ Closing it
   out). A ruling already recorded from an earlier stop report stands; undoing it is an ordinary question.
2. **Only a decision on the brief's list can become a ruling.** Check each against the settled rulings and the verified
   facts; a conflict, or a premise whose re-check failed, is asked as its own question naming the conflict, never
   silently overridden or dropped.
3. *Outside the brief* is never a ruling from the file. What needs your partner goes to them as an ordinary question (a
   merge only by § Merging and readiness's own hand-off; a mode only by `/orch-ask-mode`).
4. **Confirm.** First one single-select: "Record any of the <n> decisions from the <topic> brainstorm as your
   rulings?" with "Pick which to record" / "Not yet: nothing is recorded". On "Pick", a pick list per group of four
   decisions: each option's label is the id only (`D1`), its description the partner's quoted answer and the seat's
   restatement. **Recommend no pick, here or in the companion and yes/no questions** (the stated exception to § Surfacing a decision's "label the recommendation"): this is a provenance check only the partner can answer. Offer no "say which in
   your own words" option. A last group of one is a yes/no single-select; a group submitted with none picked is answered
   with no pick (`orchestrator` § Surfacing a decision), so none of its decisions is recorded. `<n>` counts only the
   decisions that passed step 2; with `<n>` = 0, skip the confirmation.
5. **Record** each confirmed decision as one *Rulings settled* line: the ruling's own one-line text (the restatement
   they saw), the confirming question's id, and the file path for the reason. Unpicked decisions stay data.
6. **Open decisions:** one question per stop report: "Continue the brainstorm / Decide the rest here / Drop them".
   Only "Decide the rest here" turns each into an ordinary question. "Continue" is the same seat while its session
   holds (not after `seam`); otherwise it is a new stretch.
7. **An unreported file** (the quiet-seat fallback's answers, § While it is live): "Adjudicate as is", and "Continue in a new
   stretch" (a gone session), adjudicate the file as it stands, steps 2-6; with no stop report, step 6's "Continue"
   means a new stretch (§ Closing it out).
   "Cancel" is a cancel: step 1's withdrawals, then close out.
8. The spec or plan edit that applies the rulings is a seat's, from a dispatch.

### While it is live

Your *Carried to the partner* names the brainstorm: seat, brief, decisions file, the baseline file and, once filed, the
fallback question's id. Its `seat` row counts as a live seat, so your own questions go to disk while they are at the
other pane. **Never message a brainstorm seat while its brainstorm is open:** a brief correction is made in the file and
told to them as a to-do, for them to tell the seat. `idle-no-report` is expected, and `quiet` on an open turn is the
partner reading; read its screen if anything. `mode-differs` is likely here, since the partner types at that pane and one
Shift+Tab changes its mode: tell them, because the stop report's doorbell may be held. Between turns it counts in your footer's `seats waiting on you`. The
decisions file's modification time is the progress read.

**The quiet-seat fallback.** No question is open while a brainstorm runs. A seat that never reports (its session gone,
the partner walked away) is caught at every check-in you run and every boundary while a `role=brainstorm` row is live,
from fields the check-in already prints; nothing but your continuation (*Carried to the partner*) is read between runs. It is lost when:

- **(a) its session is gone:** `proc=gone`, `no-session`, or `ended` for any reason (a `clear` too: the seat asks nobody
  to clear and holds no resume pointer), and no stop report covers the file; or
- **(b) it has waited on the partner too long:** `orch-check-in --full` (a quiet row is not reprinted otherwise) or
  `orch-inbox waiting list` shows `waiting` older than 24 hours, `idle-no-report` is set, and the decisions file's
  modification time is also older than 24 hours (a missing file counts from the row's dispatch time; where no waiting
  entry exists, the row's `activity=idle <age>` stands in for it). A `working` turn quiet for that long is read from its
  screen once instead.

"No stop report" means `idle-no-report`, which re-arms after every prompt of the partner's; where the flag cannot be
computed (`activity=ended`), read the first line of the seat's newest inbox item: it is a stop report only when it
starts `cause:` and is newer than the file's modification time.

Then file ONE question: "Brainstorm `<topic>` at `<seat>` went quiet with no report: <what you saw>." Options
"Continue the brainstorm" (with the session gone: "Continue in a new stretch"), "Adjudicate as is", "Cancel". Do not
file it again while it is open. After "Continue" for branch (b), read from the carried question id and its answer,
the 24 hours count from that answer and a further silence of seven days files it again: a partner who works on it
weekly is not asked every quiet day. Branch (a) ends in a close-out, so it is not filed twice. The partner's word in your pane to end or drop the
brainstorm is the answer given early: act on it without the question, after the draft read in § Closing it out.

### Closing it out

Two routes. **Cancelled** (a `cause: cancel` report, or the fallback answered "Cancel"): no adjudication; the open
questions are withdrawn (§ Adjudicating a decisions file, step 1). **Adjudicated** (the confirmation answered, "Not yet"
included) and one of these holds: the stop was `done` or `all settled`; the fallback was answered "Adjudicate as is" or "Continue in a
new stretch" and step 6's question answered with anything but "Continue"; the open question was answered with anything but "Continue
the brainstorm"; or it was "Continue" and the seat stopped on a seam or its session is gone (the continuation is a new
stretch: a new seat from a new brief citing the file, created only after this one is closed out). Retire it as "nothing left to hand over": § Retiring a seat's steps 1-5 do not apply.
Read its screen once for a draft in the prompt row: text there is a draft only when the seat's last turn did not end on
its stop report or something was typed since; a draft means hold and tell your partner. Conditions are § One workspace
per slice's for a seat with no PR, plus `git status --porcelain --ignored` equal to the baseline file. On a difference in the `--ignored` listing alone (a `!!` entry),
read each new entry, copy out any only copy, then archive; an untracked or modified entry fails the empty-status
condition: stop and tell your partner. The archive's branch step (the `paradev-adapter` skill's `references/archive.md` (§ Archive a workspace)) deletes
the branch, which holds no commit of its own, once the folder is gone (while it remains, the line says it is safe to
delete then). Without it, delete the branch only when `git rev-parse <branch>` equals the
row's `base=`. Without a backend, `orch-roster retire` only.

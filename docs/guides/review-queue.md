# A review queue

A standing orchestrator that, when you ask, finds the pull requests waiting for your review, runs one review seat per
PR, puts the findings to you to pick, and has the seat post the review. Read [Choosing a pattern](choosing-a-pattern.md)
first for what the labels mean: **[plugin]**, **[your tools]**, **[practice]**.

## When to use it

- Review requests arrive faster than you want to read diffs, and a review is worth a seat's full attention each.
- You want findings checked against the code before anything is posted under your name.
- The same shape fits feedback intake or any other stream of items that each need a bounded piece of work.

**[your tools]** The plugin watches no channel. Requests reach the orchestrator however your setup delivers them: you
paste a link, a chat connector the session has is read from a stored position, a forge search lists the PRs waiting on
you or your teams, or a loop you run asks it to check. Check every route requests can arrive by, since some routes do
not show up in chat.

## What you say to start

Start one orchestrator for the queue and give it its standing rules once: where requests come from, what to skip, how
to rank. For example: "Run the orchestrator skill as the review queue. When I ask, list the PRs waiting on me, skip the
ones I say to skip, and review the ones I name first."

- **[plugin]** The orchestrator picks a domain name and creates one records folder for the queue, kept for good
  (`orchestrator` § One workspace per slice, § The inbox and the address file).
- **[practice]** Write your intake filters down as a standing-rules file the dispatches point to (what to skip, what
  always counts, when a skipped item comes back), so they are stated once.
- **[plugin]** The review model is picked per stretch of work and stated in every dispatch (`orchestrator` § Choosing a
  model, § The seat's model).

## What the orchestrator does

For each PR it takes:

1. **One seat, in a fresh workspace.** **[plugin]** A seat is a workspace created for one slice and closed out when the
   slice is done, not a pool member kept for the next review (`orchestrator` § One workspace per slice). **[practice]** A PR in another
   repo gets its seat in a worktree of that repo **on its default branch**, so that repo's own review skills load from
   the default branch, not from the PR ([multi-repo](multi-repo.md)).
2. **A dispatch** (**[plugin]** `orchestrator` § Dispatching says what one holds) naming the PR, the head commit (the full SHA, as data), the repo's review skill (from its profile), where the findings file
   goes, and where the seat stops: after the findings, before anything is posted.
3. **The seat reviews and writes a findings file:** path, line and quoted evidence for each finding. **[practice]** Line
   numbers in a dispatch are hints; the seat re-derives them at the head commit and re-checks each finding before it
   counts.
4. **The orchestrator spot-checks the important findings** against the code before they go to you (`orchestrator`
   § Adjudicating: take a seat's data, re-derive the one claim a decision rests on).

## What you see and answer

**[plugin]** One question per PR, through the question form or on disk (`orchestrator` § Surfacing a decision). The
useful shape (the question form is **[plugin]**, its content a **[practice]**):

- The orchestrator puts the review event and the findings to post to you as questions, each finding described in prose
  first, and checks any recommendation against the PR's current state before offering it. (The plugin's form holds up to
  four questions with two to four options each, so a long list of findings is split across questions.)

Before the seat posts, **[practice]** check the PR has not changed since the review, and ask again if it has.

The seat then **posts only the picks the dispatch names.**
**[your tools]** The post itself is your forge's review API; **[plugin]** the seat reports what it posted as an inbox
item, and the seat is the one that edits, pushes and posts (`orchestrator` § The boundary).

## How it ends

**[plugin]** A review seat closes out when its review is posted and verified, not when the PR merges: the review id,
its event and its comment count read back (`orchestrator` § One workspace per slice). **[practice]** Then close out the
workspace as in [Habits](habits.md#close-out).

**[practice]** The orchestrator reads the posted review back from the forge, not from the seat's report.

## Pitfalls

- **Approvals belong to a commit.** Read which commit an approval was given on before saying someone approved the
  current head. **[practice]**
- **A claim about another component is checked at its source of truth,** not a copy. **[practice]**
- **A dispatch must not contradict the standing rules.** **[practice]**
- **After your own checkout moves, reinstall before any read that depends on installed packages.** **[practice]** The
  plugin's rule for a seat is the same (`orchestrated-seat` § Evidence rules: after a rebase or any ref move, re-install
  dependencies before trusting a red, a green or a complete), on a branch you or your partner wrote. A reviewed head is
  never installed (`orchestrated-seat`'s `references/reviewing-a-pr.md` (§ Reviewing someone else's PR)).
- **A review bot's review on the head is not a review until you have read its body.** The bot is **[your tools]**; the
  rule is **[plugin]** (`carrying-a-pr` § The review channel).

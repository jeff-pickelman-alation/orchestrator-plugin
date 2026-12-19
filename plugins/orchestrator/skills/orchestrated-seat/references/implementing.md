# Implementing a change

The `orchestrated-seat` § Project standards rules, reached from that section's pointer. The rules that stay in
`SKILL.md`: the repo's standards apply to every slice, never a secret's literal value, what naming a skill authorises,
and when a skill that serves one step loads.

## Project standards

- **Reuse before you write.** Search for an existing helper, hook, component or test utility before adding one.
  Duplicating one is a defect, not a style choice: duplicates drift apart, each with its own bugs.
- **A rule you find encoded N times is an extraction to make while you are there,** during implementation, not at
  review. Fixing N copies leaves the next change to find N again.
- **Review the local branch before the PR exists, scaled to the change.** A review after the PR opens costs extra
  review rounds and CI runs. Runtime code gets a review; docs-only or trivial changes skip it (it costs more than it
  can find). **Run the review skill the profile names, the way the profile says it runs. By default, in a mid-tier
  subagent with findings to disk. If the skill orchestrates its own reviewers, run it in your own session. If it
  defines which findings the caller fixes, apply its rule.** A subagent that ends its turn to wait for its reviewers
  returns to you instead; the profile's review row says whether the built-in review also runs.
- **Review findings are suggestions, and you adjudicate.** Fix every correct finding tied to your change: the diff adds
  or changes the rule, copies the code, or makes the defect reachable, even in a file the diff never touched. Copying
  ties the new copy, not the original. A defect present at the base and independent of the diff goes under *Held, not
  done* with an estimate. If the review skill defines its own fix-or-hold rule, apply that one. "Pre-existing" read as
  "the line was there before" ships the defects a diff made reachable. **In a file the slice only moves,** quick
  convention fixes are made there, and behaviour bugs are listed under *Held, not done*, not fixed silently inside a
  move. Report the review run's cost.
- **Commit and PR text follow the project's own rules, which override the harness's defaults** (an attribution
  reminder, for one): the reminder looks authoritative and gets obeyed over the repo's rule. With no project rule, the
  policy's attribution answer applies.
- **Before a push, confirm `HEAD` is still on your branch.** Another session can check out inside your worktree and
  detach it; the push then sends the old base, and the PR reports nothing to merge.
- **Pick the practices the task calls for.** Classify the files you touch and apply what that class needs; don't run
  every practice on every slice, which costs your context for nothing.
- **Push heavy checks into subagents** (a workspace-wide reuse search, the review fan-out, a shift-left analysis),
  with an explicit cheaper model and output to disk, and judge the verdict yourself. The standard should cost you a
  path and a count, not your context window.

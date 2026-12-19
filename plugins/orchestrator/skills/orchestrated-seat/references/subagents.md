# Subagents and gate runs

The `orchestrated-seat` § Subagent selection rules, reached from that section's pointer. The rules that stay in
`SKILL.md`: delegate any bounded work whose output you can verify and always pass `model:`, never choose a model by
spend, bulk output goes to disk (a subagent returns paths and counts), the machine-wide lanes, and releasing them before
a wait.

## Subagent selection

| Work | Tier |
| --- | --- |
| Single-shot retrieval: counts, existence checks, a grep, git or forge state reads, collecting a log tail | Cheapest |
| Mechanical work against a settled spec: a many-file rewrite, a gate run and summary, the review skill, an inventory, a reuse search, a PR-body draft | Mid |
| Adjudication: whether a finding is real, a boundary verdict, the fix for a failure you don't yet understand | Yourself, never delegated |

The policy file names the model ID for each tier; without it, `haiku`, `sonnet` and `opus`.

- **Take its data, re-derive its verdict.** The one claim your report rests on, you check yourself: cheap subagents
  fabricate (quotes for lines that don't exist), so grep-verify every quote and line number before you act on it.
- **Don't delegate a 1-2 call lookup whose target you already know.** Spawning costs more than the lookup.
- **Verify with one batched invocation of the build tool over everything the change affects,** never a hand-picked
  project list (it skips suites that guard other paths) and never a sequence or parallel set of separate invocations.
  **When a subagent runs a gate, hand it the exact batched command,** and the pipe rule (`orchestrated-seat` § Evidence rules): output to
  a file as its own call, its status read from the Bash tool's report, the path returned. Left to choose, a subagent writes per-project commands and pipes
  through `tail`.
- **Nothing that can write to a working tree runs alongside anything else in that tree.** Two read-only reviewers may
  run together only if you hold every fix until both return; separate worktrees may write in parallel. Stage explicit
  paths, never everything: a concurrent stage-all sweeps another task's lines into an unrelated commit.
- **Report the spend:** list each subagent with its model, and whether it ran on a cheaper tier. Unreported, nobody
  can see whether the rule held.

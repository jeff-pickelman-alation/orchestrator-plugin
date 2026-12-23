# Acceptance checklist (run on another machine)

`tools/acceptance.sh` covers what a script can: a git-based install into an isolated config dir, the commands that install
puts on `PATH`, the validate gate, and a headless session showing the seam warning. This checklist covers what needs a
person at a real install. Tick each box and note the result.

Use a clean machine or a fresh `CLAUDE_CONFIG_DIR`. Never test against a config you rely on.

## 1. Install from the marketplace

- [ ] `claude plugin marketplace add https://github.com/ryan-mcginty/orchestrator-plugin.git#stable` succeeds.
- [ ] `claude plugin install orchestrator@orchestrator-marketplace` installs the core alone. `claude plugin list` shows
      only the core.
- [ ] Installing each of `orchestrator-nx`, `orchestrator-paradev` and `orchestrator-superpowers` works, and each one
      reports the core as a dependency.
- [ ] From the cache, `orch-nx-lane busy` and `orch-reseat --help` run as bare commands in a Bash tool call.
- [ ] Installing wrote only Claude Code's own plugin records (the enabled plugin and the marketplace entry in `settings.json`) and edited no other config file. Diff `settings.json` before and after: any other change is a defect.

## 2. The warning is on for marked sessions after a plain enable

The notice shows only in a marked session (an orchestrator or seat session, or one where you ran `orch-mark`) unless
`seam_all_sessions` is true. Run every check in this section in such a session, or set that option first: in an
unmarked session no notice appears, so the "no notice" check below would pass for the wrong reason.

- [ ] With no other option set, start a session and work until it passes the soft tier, or lower `seam_soft` with
      `/plugin configure` and make one tool call. The `[context-seam]` notice appears once.
- [ ] Set `seam_warn_enabled` to false: the next session prints no notice.
- [ ] If you use a 200k-window model, lower `seam_soft` and `seam_hard` as the README says, and confirm the notice
      arrives before the window fills.

## 3. Setup, twice

- [ ] Seed a hand-installed seam hook in a project's `.claude/settings.local.json`.
- [ ] Run `/orchestrator:orchestrator-setup`. It shows each diff, waits for a yes, writes a backup, retires the hook and
      keeps every other key, and lists the hook script it leaves on disk without moving it. The policy file is written only
      after a yes.
- [ ] Run it again with the same answers. It reports "no change" for every write and makes no new backup.
- [ ] A managed settings file, if you have one, is reported and never edited.

## 4. Tier 1 on a repo with no profile and no Superset

- [ ] Use the `context-continuation` skill to write a continuation, validate it (`orch-continuation-lint`), set the
      resume pointer (`orch-resume-pointer set --cwd <project root> --data-dir <dir> <path>`) and `/clear`. Run it in a
      project folder: `set` refuses `/`, `$HOME` and any folder above `$HOME` (exit 2, one line).
- [ ] The new session is told "Read the file named on the next line and continue from it" exactly once, and reads the
      file. The text ends "If this session is an orchestrator's seat, run orch-mark first.", then the path alone on its
      own line.
- [ ] A second `/clear` injects nothing (the pointer was consumed).

## 5. A repo profile

- [ ] Copy the example profile into your repo's `.claude/skills/orchestrator-profile/SKILL.md`, track it in git (add a
      negation line if the repo ignores `.claude/`), and edit it to your repo.
- [ ] Name a custom review skill in the review row (`Runs`, `Findings`, `Outcome rule`, `Also runs the built-in
      review`). A dispatch the orchestrator writes cites it and says how it runs; a seat runs it that way.

## 6. Self-re-seat (needs Superset/Paradev and `reseat-self` in your policy)

- [ ] With an orchestrator session and one seat in a scratch workspace, a report sent before the re-seat is acted on
      once by the old session, and a report sent while `reseating` is acted on once by the successor. `inbox/done/`
      holds both, the action log has two lines, and the old pane is gone.
- [ ] Without `reseat-self`, the orchestrator takes the human path: it sets `reseating`, writes the continuation, and
      tells you it is safe to clear.
- [ ] A `reseating` left standing past `reseat_bound_minutes` makes a waiting seat's `orch-inbox address wait-online`
      exit 2 and tell you.
- [ ] Closing out an effort (the orchestrator skill's `references/effort-lifecycle.md`): the final report reaches you
      while the address is `online`, `address set --state closed` succeeds only with the inbox empty, a seat's
      `orch-inbox write` is then refused with "report to your partner instead", and after the commands the report
      ends with, no `<domain>` folder is left in the sidebar.

## 7. Platform

- [ ] The unit suite passes on this machine (`sh tools/ci-suites.sh`, the one list of suites).
- [ ] `tools/leak-check.sh --history` is clean before anything is pushed to a remote.

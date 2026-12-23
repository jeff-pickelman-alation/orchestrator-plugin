# CLAUDE.md

Rules for working in this repo. This file is public: it holds rules only, never state.

- **This repo is public, so everything you write for it is world-readable and permanent:** every commit, PR title and
  body, review-thread reply and issue comment. None may carry a secret or a personal detail. It extends § Private
  material and § Leak check below.

## Identity and attribution

- Commits use the owner's name and their GitHub noreply address, never a personal email. The leak check run by hand does not
  assert this (the pre-push hook does, for what a push publishes; § Leak check): check it yourself before a push: `git log --format='%ae%n%ce' origin/main..HEAD | sort -u` must print only the
  noreply address (GitHub's own committer address may also appear on merged commits).
  `CONTRIBUTING.md` tells outside contributors the same.
- **No attribution lines in commits or PR descriptions:** no `Co-Authored-By` trailer, no "Generated with" line.
  This deliberately overrides any default attribution instruction from the harness or a system reminder.
  - Squash merges write the PR title and body into `main`, so an attribution line in a PR body lands there.
  - A trailer carries an email address, which matches the leak check's email pattern.
- **One exception to the owner as author:** the release workflow's `chore(release): v<x.y.z>` commits and `v<x.y.z>`
  tags are made by a GitHub App's bot identity, not the owner. They are the only commits not by the owner. The same App
  also moves the `stable` branch, in the same push.

## Private material

- Private records live outside the repo. In tracked files write them as `$PRIVATE`, never as a literal path.
- Tracked files never name private projects, people, machines or personal content (`docs/design.md` § Anti-goals).
  Two exceptions: this repo's own public URL and handle, and the owner's name as author only (the license holder, the
  manifests, the README credit). Use placeholders (`<partner>`, `~/.claude`, `$CLAUDE_CONFIG_DIR`) for everything else.
- Never commit tokens, credentials, config directories or session transcripts.

## Leak check

- Commit with `tools/leak-check.sh && git commit ...`. Use `&&`, never `;`, so a failing check blocks the commit.
- Run `tools/leak-check.sh --history` before every push.
- A clone that ran `sh tools/install-prepush.sh` also refuses a push whose range (messages, authors, paths, added lines,
  merge resolutions, ref names, tags) holds a hit: `tools/prepush-check.sh`, run from origin's main, never from the
  checked-out branch. `git push --no-verify` skips it and CI stays the backstop. The owner installs it once per clone.
- Before a PR is handed off as ready, check its title and body with `tools/leak-check.sh --message <file>`: squash
  merge writes both into `main`, where `--history` then scans them.
- A `--history` hit already on `main` is exempted only by a reviewed line in `tools/leak-history-accepted.txt`
  (commit, location and pattern). A private-pattern hit is never exempted.
- Private patterns come only through `LEAK_PATTERNS_PRIVATE`. That pattern file is never committed.

## Workflow

- Changes go through pull requests, squash merge only, with a conventional-commit title.
  - The title's type decides the release (type table: `CONTRIBUTING.md` § Releases). A releasing type (`feat`, `fix`,
    `revert`, or a breaking marker) only when the change alters what an installed plugin does: its skills, hooks,
    commands or code under `plugins/`, not its tests. Any other change takes a non-releasing type.
  - Never edit a plugin manifest's `version`, a `CHANGELOG.md` version section or a `v<x.y.z>` tag by hand: the
    release job owns them.
- Resolve every review thread.
- A change to what a bin, hook, option or skill does updates its `docs/reference.md` or `README.md` line in the same PR.
- Run the review as `REVIEW.md` § Running the review says: in a fresh clone at the base, in its own session.
- When a `release` deployment waits for approval, run `REVIEW.md` § Release review over its range and give the owner
  the findings file before they approve.
- Request Copilot by hand, once, when the PR is otherwise ready: gates green, local review adjudicated, threads
  resolved. Not on every push. Each request spends review quota.
- After Copilot has reviewed a PR, re-request it only when a later push changes behaviour: code logic, test
  assertions, guard tooling such as the leak check, or what a skill instructs. Batch such fixes.
- No re-review for doc typos and wording, comment-only changes, a rebase-only push with an identical diff, or an
  exact one-line application of Copilot's own suggestion. List each skipped commit with its reason in a PR comment.
  The PR is ready when Copilot reviewed the last behaviour-changing commit and every later commit is on that list.
- Merging is always the owner's. Never merge your own PR.
- **One exception to "through pull requests":** the release workflow pushes its `chore(release)` commit and tag
  straight to `main` (and moves `stable`) as a GitHub App, which is the only bypass actor of the ruleset holding the
  pull-request rule. Every other change to `main` is a squash-merged pull request.

## Before you edit

Read these before editing a path of the class. A path takes every class it matches; the paths of each class are in
`REVIEW.md` § Classes.

| Class | Read first |
| --- | --- |
| `code` | § Code standards, § Testing, § Workflow; `REVIEW.md` § Code lens |
| `skill` | § Workflow; `REVIEW.md` § Skill lens; `docs/design.md` § Layers |
| `test` | § Testing; `REVIEW.md` § Test lens |
| `tooling` | § Leak check, § Code standards, § Workflow; `REVIEW.md` § Tooling lens |
| `doc` | § Specs, plans and local files; `REVIEW.md` § Doc lens |

Every class also reads `REVIEW.md` § Security lens: what it reads depends on what a change does, not on its class.

## Testing

- Python 3.9 compatible, stdlib only. `plugins/orchestrator/tests/test_stdlib_only.py` checks every Python file's syntax
  and imports, bin scripts included.
- The unit suite runs on macOS and on Linux (`python:3.9-slim` with `procps` and `git` installed).
- The plugin validate gate is the one in `docs/platform-notes.md` (§ Version). Follow it; don't restate it here.

## Code standards

Each rule names what enforces it; "review" means judgement only. The table in `CONTRIBUTING.md` lists the gaps.

- **Reuse before you write.** Search for an existing helper first. A helper copied into a second file of the same
  plugin moves to that plugin's `lib/` in the same PR. A copy across two plugins is allowed: plugins install
  separately. (`test_duplicate_bodies` for an exact copy inside a plugin; review for the rest)
- **Layering.** New logic goes in `lib/`. A bin script or hook that already holds logic is moved when it is next
  changed for another reason. `lib/` has no argument parsing and no `sys.exit`, except each plugin's own args module,
  which holds the parser and the argument helpers that plugin's bin scripts share. A preset's `lib/` never imports the
  core's `orchlib`: plugins install separately. (`test_lib_layering` for `lib/`; review for logic left in a bin or hook)
- **One `gh` runner.** In the core plugin only `lib/orchlib/ghrun.py` looks up or starts `gh`; everything else calls it.
  (`test_gh_runner`)
- **Tests.** A claim is tested in the cheapest layer that can fail: a unit test of a `lib/` function, then a bin
  subprocess test, then a shell suite. A new guard ships with a planted violation that makes it fail. (review)
- **Comments** say why the code is this shape, in the present tense, not its history. (review)
- **Lint.** CI runs `tools/lint.sh` with the pinned tools; run it locally with the same pins before a push. A guard
  passes on day one and is widened, not deleted. (the `lint` suite)
- **Suppressions** (`# noqa`, `# shellcheck disable`) name a rule code and a reason. (`tools/lint.sh`)
- **CLI errors.** Bad input is one line on stderr and exit 2; every other failure is one line and the script's
  documented exit code; never a traceback. Every argparse script builds its parser from its plugin's args module
  `Parser`. Two exceptions, each a contract: `orch-session-alive` prints its usage line on stdout (the liveness contract
  every backend's command keeps), and `orch-questions count`, which a status line runs, exits 0 on every path and never
  writes to stderr; an unknown flag is ignored. (`test_cli_bad_input` for an unknown flag, the no-arguments run, a
  subcommand's own error and a parser built another way; review for the rest)
- **Hooks.** A plugin hook's own failure never blocks or breaks the session (exit 0); a hook blocks only as its documented
  function (`nx_wait` exit 2, `close_guard` exit 2 in its `refuse` mode, `kill_guard` exit 2, the `PreCompact` hold's `gate.sh block` exit 2). The pre-push hook (§ Leak check) is not a
  plugin hook: it fails closed by design, refusing the push when its check cannot run. (`test_hook_inputs` for fail-open
  on malformed input; review for the rest)

## Specs, plans and local files

- Committed: design docs and specs (`docs/design.md`, `docs/superpowers/specs/`).
- Not committed: plans (`docs/superpowers/plans/`) and brainstorming artifacts (`.superpowers/`).
- `.claude/` is never committed. It holds local settings and session state that can carry secrets.
  Skills in this repo live under `plugins/`, so no exception is needed.

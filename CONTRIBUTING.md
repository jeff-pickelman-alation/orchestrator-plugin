# Contributing

Thanks for helping. Changes go through pull requests, squash merged, with a conventional-commit title
(`fix: ...`, `feat: ...`, `docs: ...`). `CLAUDE.md` holds the working rules for agents; they apply to people too.

## Before you open a pull request

- Python is 3.9 compatible and standard library only; shell is POSIX `sh`.
- Run the unit suite, the shell suites and `tools/test_leak_check.sh` (see `docs/reference.md` § Development).
- Run `sh tools/lint.sh` with the pinned tools: `python3 -m pip install --require-hashes -r tools/lint-requirements.txt`
  (into a virtual environment, so nothing is installed system-wide). Without them it prints `lint: skipped (...)`, which
  CI does not accept. A suppression carries a rule code and a reason.
- Run `tools/leak-check.sh` before every commit. It scans for personal or private content, so keep real names, home
  paths, private repo names and credentials out of the tree. In a commit message or PR body (not in a file) it lets two
  PR-number shapes through: the squash subject's one trailing ` (#N)` and the `#N` right after a closing keyword such
  as `Fixes`, `Closes` or `Resolves`.
- Once per clone, after a fetch that brought `tools/prepush-check.sh` into `origin/main`, run `sh tools/install-prepush.sh`.
  It installs a pre-push hook that scans exactly what a push publishes (`tools/leak-check.sh --range`: commit messages,
  author and committer addresses, paths, added lines, merge resolutions, ref names and annotated tags) and refuses the
  push on a hit. The hook runs a copy of `tools/` taken from `origin/main`, never the checked-out branch's own, so every
  remote you push to is checked with the check `origin/main` carries (in a contributor's clone `origin` is the fork, so its
  `main` must carry `tools/` too). It trusts the last fetch: the range is what the remote's tracking refs do not hold.
  `git push --no-verify` skips it, and a `core.hooksPath` set later turns it off silently (`sh tools/install-prepush.sh --check`
  reports both states); CI's leak check is the backstop. Private patterns reach it only through `LEAK_PATTERNS_PRIVATE` in the
  pushing shell, as an absolute path; unset, the hook says so and checks the public patterns only.

## Continuous integration

Every pull request and every push to `main` runs the test suites on GitHub Actions (`.github/workflows/ci.yml`): the
unit suite and the lane suite as separate jobs on Linux (`python:3.9-slim`) and on macOS (the other shell suites run with the
unit suite), and the leak check on the tree and the history. A pull request into `main` that changes only `*.md` files at the top
level or under `docs/` skips the macOS and acceptance jobs; the Linux unit and lane jobs still run. Run
`sh tools/ci-suites.sh` locally to see what it sees (set `CI_REQUIRE_PY=3.9` and the skip counts from `ci.yml` to see
the version and skip gates too). The leak check's `--history` scans every commit on every branch of
the clone, so one stale branch holding a hit turns every pull request red: delete the branch or fix the hit. The
private leak patterns stay a local check (`CLAUDE.md`, Leak check); CI uses the public ones only. CI runs the leak check
and its allow-lists from the pull request's own checkout, so review any change to `tools/leak-check.sh`, its pattern
files or `tools/leak-history-accepted.txt` by hand. The unit and lane jobs compare each suite's skip count to the one
measured on that runner (`CI_EXPECT_UNIT_SKIPS`, `CI_EXPECT_LANE_SKIPS` in `ci.yml`): when you add a test that skips on
one platform, update the count in the same pull request. `CI_SUITES_SKIP=lane` leaves out the lane suite when another
session holds the lane lock on your machine. `CI_SUITES_NAMES=lane` runs that suite alone, which is what the
`lane-linux` and `lane-macos` jobs do beside the unit jobs (a name no suite has exits 2); with no environment
`sh tools/ci-suites.sh` still runs every suite one after another, and the unit suite in one process unless
`CI_UNIT_SHARDS` is set. The unit jobs set it, and `tools/unit-shards.py` then splits the test files into that many
parallel processes (capped at twice the cpu count, balanced by the seconds in `tools/unit-times.txt`), sums them into
one `Ran <n> tests` and one `OK (skipped=<k>)` line, so the floor and the skip count judge the whole suite, and prints a
failing shard's output. `python3 tools/unit-shards.py --timing` runs each file alone and prints its seconds, longest
first; its rows can be pasted into `tools/unit-times.txt`, and a row ending `EXIT` is a file that fails when run alone.
A test file that is renamed or removed needs its row in that file renamed or removed in the same pull request
(`test_unit_shards` fails otherwise); a file with no row weighs the median. The `lint` suite (`tools/lint.sh`) runs on the Linux job
only, with the pinned
ruff and shellcheck installed from `tools/lint-requirements.txt` and `CI_REQUIRE_LINT=1`, so a missing tool fails there; on a machine
without them `sh tools/ci-suites.sh` prints `suite: lint skipped (...)`, which is not a pass.

Dependabot (`.github/dependabot.yml`) opens a monthly pull request for the GitHub Actions the workflows use and for the hashed lint pins in `tools/lint-requirements.txt`. Treat it as
a notification, not a pull request to merge: a squash merge would author the commit as `dependabot[bot]`, which only the
release workflow's own commits may be, and its body carries upstream `#N` and `pull/N` references that the leak check's
`--message` pass refuses, so `pr-meta` fails it by design. Re-apply its diff on your own branch under your own identity,
with a conventional title (`ci(deps): ...`) and a plain body, open that pull request, and close Dependabot's with a link
to it before you hand the new one off. Closing deletes Dependabot's branch; run `git fetch --prune` (or `git remote
prune origin`) afterwards, because a clone that fetched `dependabot/...` keeps its remote-tracking ref until pruned, and
`--history` scans it. Dependabot's commit messages end with a sign-off carrying GitHub's public bot address, which
`tools/leak-allowlist.txt` absorbs (and only that address) so that branch never turns the `leak` check red. The allowlist
drops generic hits only, never a private-pattern hit, and the check refuses to run (exit 2) when an entry matches one of
its built-in canary shapes, which is what a blanket entry such as `.*` does.

## Releases

The pull request title decides what a merge releases: it becomes the squash commit subject, and the `plan` job reads the
subjects since the last tag. A merge that releases something waits for the repository owner's approval of the `release`
environment before it ships; one that releases nothing asks for nothing. Before that approval, a session runs
`REVIEW.md` § Release review over the release range and gives the owner its findings.
Titles follow [Conventional Commits](https://www.conventionalcommits.org/): `type(scope)!: description`.
The `pr-meta` check fails on an unknown type or an unparseable title, and its job summary says what the merge will
release.

| Type | Release |
| --- | --- |
| `fix`, `revert` | patch (a revert of released behaviour must reach users) |
| `feat` | minor |
| `!` after the type or scope, or a `BREAKING CHANGE: <text>` line in the last paragraph of the body | major |
| `docs`, `chore`, `test`, `ci`, `refactor`, `style`, `build`, `perf` | none |

Only a change to what an installed plugin does (its skills, hooks, commands or code under `plugins/`, not its tests)
is a new version. Any other pull request takes a non-releasing type (`ci`, `build`, `docs`, `test`, `chore` or
`refactor`, as fits), never `feat` or `fix`. Never edit a manifest's `version`, a `CHANGELOG.md` version section or a `v<x.y.z>` tag by hand:
the release job writes them. The `pr-meta` check fails a pull request whose diff changes a plugin manifest's top-level
`version` or adds, edits or removes a `CHANGELOG.md` version heading (`## <x.y.z>`).

GitHub's default title for a revert, `Revert "<title>"`, is not accepted: retitle it `revert: <the reverted title>`.
`BREAKING CHANGE` is upper case and counts only at the start of a line in the body's last paragraph, outside a code
fence. A release commits `chore(release): v<x.y.z>` (the version in the four manifests and a `CHANGELOG.md` section),
tags `v<x.y.z>`, moves the `stable` branch to the release commit in the same atomic push as `main` and the tag, and
publishes a GitHub Release. Release commits are made by a bot and are unsigned. Plugin installs follow `stable` (see
the README), so an unapproved change on `main` reaches no one who installed from it. A release job that failed after its
push can be re-run: the Release step creates a missing GitHub Release from the tag's own `CHANGELOG.md`.
A release run covers every commit since the last tag, and only the run for the newest tip of `main` releases. When that newer
run's CI fails or is cancelled, the older run's range is not released either (the older run finds `main` has moved and
stops), and the next green push to `main` releases both.
Changelog and release notes link commits, never pull requests.
A mention in a title (`@user`, `@org/team`) is written into the changelog and the release notes as inline code, so
it notifies nobody.

## What enforces each standard

The code rules are in `CLAUDE.md` § Code standards; the other rows are the repo's other guards. This table says what
fails when one is broken, and where nothing does.
*Proven by* names the test whose planted violation fails; a row with none is never skipped in review (`REVIEW.md`
§ Register).

| Standard | Enforced by | Proven by | Gap |
| --- | --- | --- | --- |
| Stdlib only, 3.9 syntax | `test_stdlib_only` (the file set comes from `tools/pyfiles.py`) | `test_stdlib_only` `PlantedTree` (a planted third-party import, a post-3.9 module, a `match` statement) | 3.9 runtime behaviour (a call that exists only on a newer Python) is caught only by the unit suite under `CI_REQUIRE_PY=3.9`. Python embedded in shell (`tools/acceptance.sh`, `tools/ci-suites.sh`) is outside the walk. Only `import` statements are read: `__import__` and `importlib.import_module` are not. A tracked file named like a package (`requests.py`) makes that import pass. |
| Every `bin/orch-X` has an `orc-X` symlink alias | `test_bin_aliases` (`check_aliases` over `git ls-files -s` plus `readlink`) | `test_bin_aliases` `CheckAliasesTests` (planted rows: a missing alias, a regular-file alias, a wrong target, a stray `bin/` file) | Only `plugins/*/bin/`; whether an install keeps the link is not asserted: `tools/acceptance.sh` checks that one alias per plugin runs from the install cache. |
| A tracked symlink is not in the bin file sets | `tools/pyfiles.py`, `test_cli_bad_input` and `tools/lint.sh` skip index mode 120000 | `test_stdlib_only` `PlantedTree` (a planted link to a python bin is not listed, its target is) | Three copies of the skip (the python lists share `pyfiles.py`, the other two read the index themselves). |
| Each slash command has an `orc-X` alias skill (`orc-settings` is the main name, `orch-settings` its pointer), and a renamed command's older names point at its body | `test_skill_aliases` (name, description, `disable-model-invocation`, and a body that is the one pointer line; for an older name, one fixed sentence plus the pointer, and a target that holds the steps) | `test_skill_aliases` `test_a_body_one_character_off_fails` and `test_an_older_name_that_grows_steps_or_chains_fails` | Only `orch-*` skill directories (a stray `orc-*` one is caught only through the pairs listed); that a pointer resolves in a session was probed once for a typed command, not for a key binding, and not on every run. |
| The lane's liveness probe knows the `orc-lane` alias | `test_lane.sh` (a run held through `orc-lane` blocks a second run) | the same row run against the old `pid_alive` grep fails (the second run did not wait) | The probe matches the name in a process's argv, so a differently named wrapper is not a holder. |
| Python and shell lint | the `lint` suite (`tools/lint.sh`, pins in `tools/lint-requirements.txt`) | `tools/test_lint.sh` (a hit from a fake linter, a stray backup file, an empty file set) | It runs where the pinned tools are installed; elsewhere it skips, and only `unit-linux` requires it. Its test runs fake linters, so `ruff.toml` itself is not exercised. Shellcheck lints every script as POSIX `sh`; a bin script with a bash shebang is not linted. The pre-push shim is written by `tools/install-prepush.sh` from a heredoc and is outside the lint scope; the suite runs it. |
| Suppressions carry a code and a reason | `tools/lint.sh` | `tools/test_lint.sh` (planted suppressions without a code or a reason) | The scan runs without the linters, but only over the files `tools/lint.sh` names (`tools/*.sh`, `plugins/*/tests/*.sh`, `plugins/*/hooks/*.sh` and the bin files whose shebang is sh or dash): a bash script elsewhere is not scanned. |
| Every plugin command is classified once for `orc-settings`: in `PLUGIN_SAFE` or `PLUGIN_RISKY`, whole or by subcommand, and a split command's subcommands equal its bin's | `test_allow_rules` (`ClassificationGuardTests`) | `test_allow_rules` `ClassificationGuardTests` (planted: a command in neither list, in both, an entry naming no command, a whole-and-split command, a planted extra subcommand in a bin) | A subcommand a bin handles outside its parser and outside a `sys.argv[1] in (...)` check is not seen. The guard checks that a command is classified, never that the class is right: whether a command on `PLUGIN_SAFE` is safe, when added or after a later change, is review (`REVIEW.md` § Security lens). |
| Reuse before you write | `test_duplicate_bodies` (exact copies inside one plugin) | `test_duplicate_bodies` `PlantedTests` (a copy under another name and docstring, a method copy, a pair at the threshold, a stale exception) | Not caught: a renamed parameter or variable, a reordered statement, a near copy, a copy across plugins (allowed), a function under 12 AST nodes (counted with the `Load`/`Store` context nodes, so a one-expression body is about 14 and a 3-argument delegation 10), a nested def, a dunder method, code outside a function. The scan reads `lib/`, `bin/` and `hooks/`. |
| Layering: logic in `lib/` | `test_lib_layering` (`lib/` has no argument parsing or process exit outside each plugin's args module; a preset's `lib/` does not import `orchlib`) | `test_lib_layering` `PlantedTests` (one plant per rule, controls that must not match, an undeclared args module, a declared one naming no file, a stale exception) | Logic left in a bin or hook is review. Known exceptions that hold logic outside `lib/`: `orch-session-alive`. Hand parsing is found only as a `-`-prefixed constant tested against a parameter, so `argv[0] == name` and a call through an alias of `sys` are not. |
| One `gh` runner: only `ghrun.py` starts `gh` in the core | `test_gh_runner` | `test_gh_runner` `SpawnSiteScanner` (planted Python, shell and `hooks.json` sites) | A name built at run time (`"g" + "h"`), a command held in a variable and run later, an untracked file, a shell wrapper with options (`timeout 5 gh x`) and a command string passed to a callee outside the test's list are not caught. The preset plugins are not scanned. |
| Tests in the cheapest layer; a guard ships with a planted violation | review | none | Judgement only. |
| Comments say why | review | none | Judgement only. |
| What a change lets a session do with no prompt (`REVIEW.md` § Security lens), per change and over each release range | review | none | Judgement only. |
| CLI bad input: one line on stderr, exit 2 | `test_cli_bad_input` | `test_cli_bad_input` `PlantedViolationTests` (a plain `ArgumentParser(`, a `parser_class=` keyword, an own subclass, a `print_usage` call, an aliased `from argparse import`, a shell usage of several lines, a bin that prints argparse's block, an exception naming no bin) | The runs cover an unknown flag, no arguments and a subcommand's own error, per bin, not every flag. A bad value a handler rejects after parsing, and "every other failure is one line", are review. `orch-questions count` is exempt by contract and is not run. The shell check reads only a function named `usage` (a script that prints from an inline `case`, as `orch-nx-lane` does, is covered by its runs and `test_lane.sh`); the static walk reads a call by its name, so a `getattr` call, or a `print_help` on an unrelated object, is not told apart. |
| Hook behaviour: fail open on malformed input | `test_hook_inputs` (every script a `hooks.json` runs, seven inputs, two states) | `test_hook_inputs` `PlantedTests` (no wrapper; a hook catching only `JSONDecodeError`; one that fails on invalid bytes alone; a traceback with exit 0; an entry shape with no runner) | A well-formed payload's behaviour is each hook's own test. That the hooks rule names every blocking hook is review. |
| Plugin writes are owner-only and never through a link at the name | `test_private_writes` (an AST walk over both plugins' `lib/`, `hooks/` and Python `bin/`) | `test_private_writes` `PlantedTests` (a planted `open(p, 'w')`, a bare `makedirs`, a `makedirs` with `0o700`, a modeless `os.open`, an `os.open` with `O_CREAT` and neither `O_EXCL` nor a `NOFOLLOW`, a `.tmp.<pid>` name, a stale `ALLOWED` row) | Shell writers (`orch-lane`, `gate.sh`) are outside the walk; a write through a third-party call or `shutil` is caught only if the pattern lists it; a mode or open flags held in a variable are not read; a link in a folder above the name is not the guard's (`private.open_own_dir` is review). |
| A behaviour change updates its `docs/reference.md` or `README.md` line in the same PR (`CLAUDE.md` § Workflow) | review | none | Judgement only. |
| Workflow rules: pinned actions, container images pinned by digest, triggers, read-only permissions, `set -eu`, no PR text in `run:` | `test_workflows` (`WorkflowRuleTests`, `PrMetaTests`) | `test_workflows` (`test_planted_violations_of_the_plan_and_release_wiring_are_caught`, `test_planted_mint_step_violations_are_caught`, `test_planted_concurrency_violations_are_caught`, `test_a_tag_only_container_fails`, `test_a_mapping_image_by_tag_fails`, `test_a_dependabot_config_with_another_prefix_is_reported`, `test_a_dependabot_config_the_line_parser_misreads_is_reported`) | The `plan`/`release` wiring, the mint step's permissions and the per-run concurrency plant a bad copy; the other rules are read from the real workflow files and nothing plants a bad workflow for them. The parser is line-based; a pinned SHA or digest is not compared with the tag in its comment or with the registry, and a digest refresh is a hand edit (Dependabot does not read `container:`). The non-blank, non-comment lines of `dependabot.yml` are also compared with a copy in the test, so any change to them edits that copy. |
| Unit suite sharding | `tools/unit-shards.py` (the unit entry of `tools/ci-suites.sh`; `CI_UNIT_SHARDS` in `ci.yml`) | `test_unit_shards` (a failing shard, a shard with no `OK` verdict, a line after the verdict hiding a skip, a shard with no tests, a floor and a skip count that apply to the sum, `CI_UNIT_SHARDS` unset on a unit job) | A test that depends on another file's import side effect fails only in the partition that separates them; `--timing` runs each file alone to find one. |
| CI suite verdicts | `tools/ci-suites.sh` | `test_workflows` `CiSuitesTests` (a failing count line, a zero count, a good line with a non-zero exit) | A suite passes on its exit status and the pattern of its last line; what it ran is not checked. |
| The docs-only fast path | `tools/ci-classify.py`, the `changes` step of `.github/workflows/ci.yml` | none | `ClassifyTests` and `ClassifyStepTests` plant bad inputs, but no mutation of the classifier has been shown to fail them. |
| Hook registrations and seam thresholds | `test_manifests` | `test_manifests` (`test_table_check_catches_*`, `test_thresholds_check_fails_on_planted_literal`) | The hook table reads every `plugins/*/hooks/hooks.json` (the superpowers preset has none). The threshold scan skips `docs/` and `CHANGELOG.md`. The shared version and changelog-heading checks have no planted case. |
| Every section reference resolves | `tools/check-section-refs.py` (the `section-refs` suite of `tools/ci-suites.sh`, and `tools/acceptance.sh`) | `test_section_refs` (a planted dangling reference in a skill, `REVIEW.md` and `CONTRIBUTING.md`) | Only the scanned files: skills, `README.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `REVIEW.md`, `docs/**`. A reference resolves when it starts with a heading's text, so trailing words after a real heading pass, and so does a reference of two or more words that only starts a longer heading; an unbackticked misspelt skill name falls back to the citing file. |
| Skill text never runs a raw close or archive | `test_close_guard_text` | `test_close_guard_text` `test_planted_raw_line_fails_the_scan` | Only `*.md` under `plugins/`, tests excluded. Any line of an allow-listed file that contains its marker passes. |
| No code span or fenced line of skill text holds a `$?` in a command, or a `$(...)`, `${...}`, backtick or `<(...)` substitution in a segment (split on `;`, `&&`, `\|\|`, `\|`) that a `plugin` group allow rule matches (`allowrules.matches`) | `test_prompting_shell_text` | `test_prompting_shell_text` `test_planted_line_fails_the_scan` | Only code spans and fenced lines of `*.md` under `plugins/`, tests excluded; README and `docs/` are not scanned. A span that is only an expansion (`$?`) is read as a name, not a command. `bash -c` and `bash <file>` are not flagged: they ask too, but a skill may need a script. A `$(...)` or `${...}` after a command the plugin does not allow (`test "$(...)" = <sha>`, `git`) is not flagged, though it asks too. A fenced command is joined across a trailing `\` or `&&` (`mdshell`, shared with the forge-text scan), but a code span wrapped across two lines is read as two pieces, and bin `->` hints and hook messages are not scanned. A segment is matched from its first word, so a plugin command after `$(`, `do`, `then` or an environment assignment (`x=$(orch-inbox list ...)`, `X=1 orch-mark ...`) is not seen. A form the probe in `docs/platform-notes.md` § Shell forms that ask did not cover is not known to ask. |
| Forge text is never retyped into a command | `test_forge_text_commands` | `test_forge_text_commands` `test_a_planted_retyped_title_fails` | Only the listed prose placeholders (`<title>`, `<body>`, `<reply>` and the like) sharing a code span with `gh` or `git`; `<branch>` and `<path>` are prose-rule only (too common in own-branch commands to pattern-match); a command written without a placeholder (a literal example title) is not seen; a fenced command is read as one span across `\\` and `&&` line ends, an inline span per line only; `~~~` fences and other placeholder spellings (`<PR title>`) are not seen. |
| No private material in tracked files, history or PR text | `tools/leak-check.sh` (CI, and `--history`, `--message` by hand) | `tools/test_leak_check.sh` (a planted leak per pattern shape, in a file, a commit and a message; a private word the allowlist names; a blanket allowlist entry; each credential shape in a file and a message, and two of them in history) | Private patterns never run in CI. The credential shapes are GitHub, Anthropic, AWS and Slack tokens and private-key headers; other providers' keys pass. Binary files and PR comments are not scanned, and author and committer emails, ref names and tags are read only by the pre-push hook, where it is installed and not bypassed. |
| PR title and no hand release edit | the `pr-meta` workflow (`tools/release.py check-title`, `check-hand-release`; `tools/leak-check.sh --message`) | `test_release` `CheckTitleTests`, `HandReleaseEditTests`; `tools/test_leak_check.sh` | The title's type is not compared with the diff, so a releasing type on a docs-only change passes. Nothing runs the workflow file itself on a bad PR. |

## Use a GitHub noreply address for your commits

A commit carries the author email in its history for good. GitHub gives every account a noreply address of the form
`<id>+<username>@users.noreply.github.com`. Set it for this repository before your first commit:

```sh
git config user.email "<id>+<username>@users.noreply.github.com"
```

In your GitHub email settings, turn on "Keep my email addresses private" and "Block command line pushes that expose my
email", so a commit made with a personal address is refused instead of published. `--history` and the tree scan do not
read author or committer emails; the pre-push hook above does, but only where it is installed and not bypassed, so this
stays your own safeguard.

## Pull request text

The PR title and description become the squash commit message on `main`. Write them in plain words, with no secrets and
no personal details.

`pr-meta` refuses a title that holds a backtick, `$`, a double quote, a backslash or a control character (a newline or
a tab, for example): exit 1, one line on stderr saying to retitle. A command that retypes a title inside double quotes
would otherwise evaluate it. Parentheses and single quotes stay allowed. It also refuses markup that a release note
would render: a link or image (`](`), an HTML tag or autolink (`<` before a letter, `/`, `!` or `?`), a bare
http, https or ftp URL or `www.`. A subject already on `main` that holds such markup is shown as inline code in the notes.

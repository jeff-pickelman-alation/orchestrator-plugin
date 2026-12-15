---
name: nx-lane
description: Use when about to run an Nx command (build, test, lint, affected, run-many) or a `git commit` whose hooks run Nx while other worktrees or sessions may be running one, when a seat gate or a dispatch involves Nx, when an Nx run was killed mid-way or the machine ran out of memory, when the lane reads busy forever, when a task is labelled flaky after a rebase, when the Nx graph or daemon looks stale, or when judging an Nx cache hit as evidence or timing Nx runs.
---

# Nx lane

## Overview

Nx and its daemon are one **lane** for the whole machine. By default it holds one job at a time (see Slots), counted
across every orchestrator and every worktree. `orch-nx-lane` is that lane. It is the core's `orch-lane` preset with `--match node`, and it counts
a node process only when its **argv names nx**: a word `nx`, `nx.js` or `nx@<version>`, or a path ending in `/nx` or
`/nx.js`. That covers every launcher: `node …/node_modules/.bin/nx build`, `node …/nx/bin/nx.js test`, and the
`pnpm nx`, `pnpm exec nx`, `yarn nx`, `npx nx` and `pnpm dlx nx@<version>` processes that start them.

**Why a positive match:** a developer machine always runs long-lived node processes: the Nx daemon and its plugin
workers, MCP servers, watchers, dev servers. Counting every node process made the lane read busy forever on a real
machine, and a gate that can never clear teaches everyone to ignore it, which is worse than no gate. None of those
processes names nx. A real Nx run does: its nx process is alive for the whole run, so the run is seen even though the
test runner or compiler it starts is not matched on its own.

## Which runs hold the lane

Of the processes that name nx, a run holds the lane only when one of its **targets is on the list**: build, format,
lint, test and typecheck, plus the names in `ORCH_NX_LANE_TARGETS`. `nx reset` holds too: it deletes the cache or stops
the daemon a run uses. Everything else runs without waiting and does not hold the lane by its own targets: dev servers
of any name (`serve`, `dev`, `preview`, `serve-static`), storybook, `nx watch`, `nx graph`, `nx show`, `nx report`,
`nx mcp`, and custom targets (a server can still hold while it runs a listed build below it: the last bullet). One rule
(`lib/nxtargets.py`) reads both a running process's argv and the wait hook's Bash call text:

- `nx <target> <project>`, `nx <project>:<target>` and `nx run <project>:<target>[:<config>]` read the target. In a
  `<project>:<target>` word only the part after the `:` counts, so a project named like a target (`nx test-app:serve`)
  is free; Nx's own `format:check` and `format:write` are the exception. Nx's aliases count (`nx t web` is test). A name after a listed target and a `:` is listed (`format:check`,
  `build:production`), and so is one after a listed target and a dash (`build-storybook`, `build-deps`, `test-ci`,
  `lint-fix`).
- `run-many` and `affected` read every value of `-t`, `--target` and `--targets`: a run holds if **any** is listed, so
  `nx run-many -t serve,lint` holds (lint) and `nx serve web` does not.
- **Fail safe:** a run whose targets cannot be read holds, and `busy` says why: `affected` or `run-many` with no `-t`, a
  target that is a variable or a substitution (`nx $T web`, `nx run web:$T`), `nx exec`, `nx run` with no
  `<project>:<target>`, and an nx run by `xargs` or `parallel` (they add words the text does not show). A wrong "free"
  costs a build killed for memory; a wrong "held" costs a wait.
- **A server's hidden build:** a run that reads free still holds while a process below it runs a listed Nx task. A
  server target that depends on a build (`preview` on a Vite project, `serve-static` with a `buildTarget`) holds while
  that build runs and frees the lane once only the server runs. The task is read from the process's environment
  (`NX_TASK_TARGET_TARGET`, which Nx sets on every task process it starts), never from the project graph.

So `nx build serve`, `nx run serve:build`, `nx build graph` and `nx show projects; nx build web` hold: a project named
like a free command, or a free command beside a build, never hides the build.

**Adding a target.** Set `ORCH_NX_LANE_TARGETS` in `settings.json`'s `env` block (names separated by commas or blanks),
then restart the sessions:

```json
{ "env": { "ORCH_NX_LANE_TARGETS": "e2e component-test" } }
```

It only adds: a default is never removed. Each session judges every worktree's runs by its own list, so set it in the
user settings file, the same on every session; a repo's own `settings.json` would make only that repo's waits wait.

## Why the lane exists

Parallel build-tool runs across worktrees exhaust memory, and the operating system kills them mid-run. A killed run
leaves a half-finished result that looks like a failure of the code, so people debug the wrong thing. One lane, one
run at a time by default, removes the whole class.

## The lane

With the default of one slot, one Nx command at a time across worktrees, including from subagents. Parallel subagents may read and grep, but they
do not run Nx side by side.

Use the one-line calls, from any worktree:

- `orch-nx-lane run -- <command>`: takes the machine-wide lock, waits until no other Nx run is active, runs the
  command, releases the lock, and exits with the command's status. This is the call to reach for. The one exception:
  a command that is exactly one Nx invocation that holds no listed target (`nx serve web`, `nx e2e web-e2e`) runs at
  once, without the lock, and says so on stderr: it does not queue, so a server's build is not kept in turn either
  (the known limits below).
- `orch-nx-lane busy`: exit 0 and a list of every process that holds the lane (§ Which runs hold the lane) when it is
  busy, exit 1 when it is free.
  Each holder is printed as its pid and argv, then `cwd <dir>`: the worktree it runs in, read from `/proc` or `lsof`.
  With more than one slot it ends with `slots: <jobs> of <N> in use`, busy or free.
- `orch-nx-lane wait [--timeout <s>]`: block until the lane is free. While it waits it names the holders, with their
  cwd, on stderr: once when it starts, and again if it times out.

The lane's state is that process probe, never the load average. Core rule (orchestrated-seat § Evidence rules).

## Slots: more than one job at a time

A bigger machine can run more than one Nx job at once. `ORCH_NX_LANE_SLOTS` sets how many the lane holds on this
machine: a whole number from 1 to 64, default 1 (unset or empty means 1; anything else is a usage error that names the
variable). Set it in `settings.json`'s `env` block, which reaches Bash calls and hooks, then restart the sessions:

```json
{ "env": { "ORCH_NX_LANE_SLOTS": "2" } }
```

- **A job is a launcher and the nx child it starts together.** `pnpm nx build` is one job, not two, so two slots mean
  two builds. Counting is by the process tree `ps` shows: a matched process with no matched ancestor is a job. If the
  tree can't be read, the lane reads busier, never freer.
- `busy`, `wait` and `run` all use the count. `run` takes any free one of N slot locks (slot 0 keeps today's lock name,
  so a lane run by an older copy still excludes this one at 1 slot) and then waits for fewer than N jobs.
- The wait hook follows the same count, because it calls `orch-nx-lane wait`. A bad value makes the hook allow the
  call with a note, as any lane error does.
- **The trade-off:** more slots, more memory, and more runs that can be killed together when memory runs out. The
  default 1 is the machine-load rule: one heavy run at a time. Raise it only on a machine that has the memory for it.

**Known limits:**

- The lane's own lock is the guarantee between lane runs: while one `orch-nx-lane run` holds it, the next one waits.
- Seeing an Nx process started outside the lane is best-effort, read from `ps`. Run Nx through the lane rather than
  rely on `busy` to spot it. If the process check fails (`ps` or `awk` errors), the lane reads as busy, never free,
  and says so on stderr.
- Only a node process whose argv names nx counts. What nx starts (a test runner, a compiler, a dev server) is not
  matched on its own, so a worker that outlives its nx process (nx was killed and the worker was not) is not seen.
- A listed target in watch mode (`nx test web --watch`, `nx run web:test:watch`) holds for its whole life, and so do a
  listed dependency a server runs in watch mode (Nx continuous tasks) and a long-lived watcher named `build-*` or
  `test-*` (a dash name). Name watchers otherwise, or exclude them (`--exclude`, `nx_wait_ignore`).
- Text cannot show a target's `dependsOn`, so `nx preview web` does not wait before it starts; it holds once its build
  runs. A run that starts while the server's build task is alive waits for it; the graph phase before that task and any
  gap between tasks are free. Wrapping a server target in `orch-nx-lane run` does not queue its build either (a free run
  takes no lock). To keep the build in turn, build through the lane first (`orch-nx-lane run -- nx build web`), then
  start the server: its build is then a cache hit.
- A task Nx runs inside its own process (no child process, or batch mode, whose tasks carry no target) is not seen, and
  on macOS neither is a task made only of the system's own binaries (`ps` shows no environment for them).
- Off-list names run free even when they are heavy (`e2e`, `component-test`): add them to `ORCH_NX_LANE_TARGETS`.
- A wrapper (`bash -c`, `ssh`, a `( ... )` group) decides as the command it runs typed on its own. The exceptions are
  decided as the line is written: a payload that ends in a bare
  `nx`, a nesting more than four deep, a wrapper that is not the call's only piece (it is piped on, or sits in a list
  with other commands, so the outer call may run what it prints or writes), a wrapper inside a payload that holds other
  pieces (`bash -c "cd app && bash -c 'nx run web:serve'"` still waits), and a wrapper with a word that runs on this
  machine outside its string (a substitution or an `ssh -o ProxyCommand` option, an input redirection).
- A node process that renames its title (`process.title`) is not seen.
- With more than one slot, a copy of the lane that predates slots (one lock, slot 0) can overlap runs on the other slots, and
  a nested run only looks for an ancestor's lock within its own `--slots` count. Keep every copy on one version.
- A lock directory shared across users (uids) is not supported. Keep `ORCH_LANE_DIR` per user, as the default is.
- The lane tracks the command's pid, not its process tree. A grandchild of a killed command can outlive the lock, so
  a second run can overlap it. After killing a run, check `orch-nx-lane busy` before starting another.

The probe never matches itself, its parent shell, or grep, ugrep and rg, and it reads node processes only, so a
waiter chained before its command (`orch-nx-lane wait && pnpm nx test`) does not wait on its own shell. Do not
retype a probe from prose in a dispatch: hand-written probes failed by matching themselves, by missing a differently
named grep, and by waiting on an idle dev server forever.

**When `busy` names a holder that is not really using the lane,** add an exclude instead of waiting for it:
`orch-nx-lane busy --exclude <substring of its argv>`. The output lists each matched process with its argv and cwd
for this reason. A profile can carry the extra excludes its repo needs, and a recommended `nx_wait_ignore` value (the
setting below; the person sets it, a profile only names it).

## The opt-in wait hook

The preset can make a Bash call that runs Nx wait for the lane before it starts. It is **off by default**: enabling the
preset never blocks a Bash call by itself. Turn it on with `/plugin configure` for `orchestrator-nx`
(`nx_wait_enabled` = true), or with `claude plugin configure`.

What it does: a PreToolUse hook on Bash. When the command text holds the lane (the rule in § Which runs hold the lane,
read through `orch-nx-lane names-nx`), or matches `nx_wait_extra_match` (an extended regex, empty by default; set
`^git (commit|push)` where commit hooks run Nx), it calls `orch-nx-lane wait --timeout <nx_wait_seconds>` (default 60,
capped below the hook's own 90 s timeout). The lane clear: the call runs. Still held when the wait ends: the call is
**blocked**, and the message says why the call holds the lane, names the holders and says to retry with
`orch-nx-lane run -- <command>`. A part of the command already wrapped in `orch-nx-lane run` or `orch-lane run` passes
through. If the hook itself breaks (the lane tool is missing, a bad regex, a lane check that never once succeeded during
the wait), the call runs and a note says why. It waits and never locks.

### `nx_wait_ignore`: light commands that skip the lane

**Anything listed bypasses the lane. Only an uncached, dependency-free, short target belongs there** (a script run
through `nx:run-commands` with `cache: false` and no `dependsOn`, such as `nx run tools:lint` over a few files).
A heavy target on the list brings back the memory contention the lane exists to prevent: ignored runs never wait, and
nobody waits for them. An off-list target never waits anyway, so the setting only trims runs that would hold the lane: a
listed target, an added one, or a watcher named `build-*` or `test-*`.

`nx_wait_ignore` is an extended regex over a command piece, empty by default, set like the other options. It does two
things:

- **Waiter side (the hook):** a Bash call whose every piece that holds the lane matches it does not wait. One holding
  piece that does not match (`nx run tools:lint && nx build web`) still waits, and an ignored run inside a wrapper (`ssh host '...'`) is
  judged part by part, so a heavy run beside it still waits. It also wins over `nx_wait_extra_match`.
- **Holder side:** the hook calls `orch-nx-lane wait --exclude-regex <the setting>`, so a running process whose argv
  matches is not counted as a holder, and one short ignored run never makes another call wait. That is the lane's
  existing `--exclude-regex` (an exclude on the process's whole argv); nothing about it changes for anyone who does not set
  the option.

Writing the regex: the hook reads it with `grep -E` over the command piece, the lane with awk over the process argv, so
write it for both.

- A target runs as `pnpm exec nx run x:y` (launcher) and as a child `node .../nx.js run x:y`. A pattern that says
  `nx run` misses the child, which then holds the lane. Write `nx([.]js)? run tools:lint( |$)`.
- End a word with `( |$)`, not `\b` (awk has no `\b`). `( |$)` also keeps `tools:lint` from ignoring `tools:lint-all`.
- Stay in plain POSIX extended syntax: no `\s`, `\d`, `\w`, `\b` and no `{n}` intervals. grep and the lane's awk read
  those differently, so the hook could ignore a call while the lane still counts its process (or the reverse).
- The pattern is unanchored over the whole argv in the lane, so a heavy process that merely contains the ignored text
  (`nx build web --note "nx run tools:lint"`) is excluded from holder counting too. In the hook the same call still
  waits, because the text is judged part by part (cut at `;`, `&`, `|`, parentheses, quotes and redirections).
- A pattern that matches every command (`a|`, `.*`) is refused with a note, since it would turn the lane off.
- Anchors (`^`) differ: a piece starts at the command, an argv starts at `node`. Prefer an unanchored pattern.
- An invalid regex is a no-op with a note: the call waits as it would without the setting, and is never blocked by the
  setting itself.

**A manual `orch-nx-lane busy` or `wait` does not read the setting.** The hook reads it from its own environment; a
plugin's options are not reliably exported to a `bin/` command run by the Bash tool (`docs/platform-notes.md` § userConfig delivery). Pass the same text yourself: `orch-nx-lane busy --exclude-regex '<the pattern>'`. `orch-nx-lane run` queues
every run that holds the lane, ignored or not; a command that is one Nx invocation reading free (`nx serve web`) runs at
once without the lock and says so.

Known limits:

- It reads the command text only. A package script that runs Nx, a script file the call does not itself write
  (`bash x.sh`, `./x.sh`, `cat x | bash`, `source x.sh`), a human at a terminal and a session on another config dir are
  not seen. A command is split at `&&`, `||`, `;`, `|`, `&` and newlines, so `nx serve web && nx build` still waits
  for the build.
- It skips text that only mentions Nx. A piece whose program is on a short data list (`cat`, `tee`, `echo`, `printf`,
  `grep`, `ls`, `cd`, `orch-inbox`, `orch-questions`, `orch-workspace-mark`, `orch-notify` with `scope` or `match` (not `send`, which copies a file the call may have written), `gh` with a built-in command group (`pr`, `issue`, `api`...; an extension or alias is not data), and `git` with `status`, `add`, `commit`, `log`, `diff`, `push` and similar
  subcommands, but not `config`, which can define an alias that runs Nx) is dropped before the match, so `git commit -m "fix nx build"` and `grep -rn 'nx build' docs/` pass. A heredoc
  body is dropped when its owner is on that list (`cat > f <<'EOF'`), and so is the commit-message and pull-request
  body idiom `"$(cat <<'EOF' ... EOF )"`. Everything else is matched as before, including `docker exec c nx build` and
  `ssh host nx build`.
- It still waits whenever the text could run Nx: an executor among the shell words (`bash`, `sh`, `zsh`, `eval`, `xargs`,
  `node`, `python*` and the like, even after `sudo` or `env`; a quoted multi-word argument such as `-m "bump node"` is one word and does not count; the first word of a
  substitution is read too, so a data heredoc that names Nx beside `echo "node $(node -v)"` or a backtick pair around
  `bash` waits; text in single quotes, an escaped opener and `<(` in double quotes are not substitutions), a heredoc owned by anything but a listed program, a
  file the call writes and then uses in a piece that is not on the list (`cat > g.sh <<'EOF'` then `./g.sh`) or as the
  first word of a substitution in any piece (`echo $(./g.sh)`), a
  substitution (`$(`, a backtick, `<(`, `>(`) on a listed piece, an unquoted heredoc whose body has a substitution,
  an unterminated heredoc, a piece that a pipe feeds and that is not on the list (`echo 'nx build' | ssh host`),
  a piece with a leading `NAME=value` word, and the body idiom handed to a program off the list. A comment is ignored
  and a backslash-newline joins its lines. Not seen: a substitution whose first word is a wrapper or an assignment
  (`$(env ./g.sh)`, `$(FOO=1 ./g.sh)`, `$(time ./g.sh)`), a written file after a `;`, `&&` or `|` inside a quoted
  substitution (`echo "$(true && ./g.sh)"`) or behind a dot (`$(. ./g.sh)`), and, in a call matched raw, a run that a
  backslash-newline splits (a raw match reads the original text).
- A file the call writes is matched by its name, wherever the call reaches it (`./x`, `dir/x`, a `cp` or `mv` copy). A
  file a tool runs without being told its name also makes the call wait: a write to `Makefile`, `GNUmakefile`, `*.mk`,
  `justfile`, `Rakefile`, `Taskfile.yml`, `package.json`, `project.json`, `nx.json`, `setup.py`, `conftest.py`, `tox.ini`,
  `pyproject.toml`, `build.gradle`, `lefthook.yml`, `.pre-commit-config.yaml`, `.envrc`, `*.config.ts` and similar task-runner,
  build-tool and hook-manager files (a fixed list: a convention file it lacks is not recognised), to a file under `.husky/`, `.git/hooks/` or the configured
  `core.hooksPath`, to a glob, or through `dd of=`, and a `cp` or `mv` whose destination is one of those. Writing a
  message file and then committing with it (`cat > /tmp/msg <<'EOF'` ... `git commit -F /tmp/msg`) still passes. A file
  reached through a loop or another writer (`sed -i`, `curl -o`) is not recognised. A write to a target the hook cannot
  resolve (`~`, a `$` expansion), or a write in a call that also changes directory or repo (`cd`, `pushd`, `popd`,
  `git -C`, `--git-dir`, `--work-tree`, `env -C`), makes the call wait.
- A listed program holding an option that runs a program (`rg --pre`, `sort --compress-program`, `git fetch
  --upload-pack`, `--receive-pack`, `--exec`, a global `git -c`, `gh alias set --shell` or a `!` expansion) is matched
  as before, so text naming Nx there waits.
- A call that only mentions Nx but waits anyway (a program missing from the data list) can be blocked while the lane is
  held. When the call was matched raw (the whole text was read, not only its pieces off the data list), the refusal
  also says `matched raw because: <reason>` and names the first route taken (a word that runs a program, a write to a
  file a tool runs by convention, a later piece naming a written folder, a substitution running a written file, an
  unterminated heredoc...). The refusal
  says: put the text in a file with the Write tool, or move the line that names Nx out of the
  call. Retrying through `orch-nx-lane run -- <command>` also works, but queues a plain write behind a long Nx run.
- `nx` written straight after `$(`, a backtick, `(`, a quote or a backslash (`echo $(nx build)`, `bash -c "nx build"`)
  is a run and waits: the hook puts a blank after each of those before the match, so a quoted or parenthesised mention
  such as `(nx build)` or `'nx build'` in text that is not on the data list waits too.
- The match also reads each kept line, and its lead-in copy, cut at `;`, `&` and `|` inside quotes too, so a dev
  server and a build in one quoted string (`bash -c 'cd x && nx serve web && nx build'`,
  `ssh host "nx build web && nx serve web"`) wait for the build. A part that opens a substitution it does not
  close (`--projects="$(cat p | tr a b)"`), or ends in a bare `nx` (a regex such as `sed -n '/nx|turbo/p' f`,
  `pkill -f "nx.js|vite"`), is not used. A cut adds lines and removes none, so it never hides a run; only a wrapper line is replaced, by its
  payload (see the wrapper limit above). A bracket or a backtick is
  not a cut point, so a scope (`git commit -m "fix(nx): x"`) does not wait, and neither is a quote, so a quoted
  `"nx"` (a JSON key) does not wait. Not seen: a bare `nx` with no arguments (it prints help) closed by a quote, a
  bracket or a backtick (`bash -c "nx"`, `(nx)`, `echo $(nx)`).
- Wait-then-run is not atomic: two waiters can both see the lane clear and both start. Use `orch-nx-lane run` for the
  guarantee.
- A background Bash call is waited for when it starts, not while it runs.
- `wait` watches the processes that hold the lane (§ Which runs hold the lane), not the lane's lock, so a holder that is
  not an nx process is not waited for.

## A `git commit` is a lane user

A commit whose hooks run Nx (a sync, a format or an affected lint over the staged files) runs Nx, so it is a lane
user: run it through the lane when another run may be active. Hooks like these run many lint tasks with few cache
hits, so a commit can take over a minute of the whole machine. Say so before you start it, as you would for any
long run. A commit that stages only files no hook targets is cheap.

A failing commit's real error is in the middle of the hook output, so capture all of it. Core rule
(orchestrated-seat § Evidence rules).

## While you hold the lane

Prefer commands that run no Nx: `git` and `gh` work, a single-file lint or format through the tool directly, a
script run with node. Reserve Nx for what needs the project graph. When one run is the result that matters (an e2e
run, a timing measurement), give it the machine alone: run typecheck and lint before or after it, never during.

## A stale graph or daemon: reset the daemon only

When the project graph looks stale (a hook or a run fails on a project that exists, or an old graph), restart the
daemon with `nx reset --onlyDaemon`, through the lane, then retry.

- **Never run a bare `nx reset`, `--onlyCache` or `--onlyWorkspaceData`.** They delete the task cache and the
  workspace data. Where the cache directory is shared across worktrees (`cacheDirectory` in `nx.json` or
  `NX_CACHE_DIRECTORY` pointing outside the worktree), that wipes every peer's cache, and even a per-worktree cache
  costs you a cold rebuild of everything. The stale part is the daemon; reset only that.
- **The daemon reads its environment when it starts.** Changing an `NX_*` variable for the daemon does nothing until
  the daemon restarts: reset the daemon first, then run with the variable set.

## After a rebase: check the install before calling a red flaky

A rebase or any ref move can change the lockfile under you: the remote default branch is shared by every worktree, so a
peer's fetch moves it. Re-install before trusting a red, a green or a complete (core rule, orchestrated-seat § Evidence
rules). A task that goes red in a project you did not touch and that Nx labels **flaky**, because the same commit passed
elsewhere, is usually a stale install: check the installed dependency versions first, then reproduce the red in a
worktree whose install matches its lockfile before calling it the code's. With pnpm, `cmp -s
node_modules/.pnpm/lock.yaml pnpm-lock.yaml` is a read-only check: a difference means the install is stale. A rebase
that adds a workspace package makes lint fail in every project that imports it (unresolved imports) until you
re-install, which reads as "my change broke lint".

## Batching

Batch several targets or projects into one `run-many` or `affected` invocation. Never run separate Nx commands in
parallel: parallel invocations exhaust memory and get killed mid-run. Never chain them either (`nx a && nx b`): a
chain is serial, but each chained invocation starts the tool's processes again, where one batched invocation starts
them once. A batch that also runs a few target-project pairs you didn't need is still the one command to run; don't
split it to avoid them. When a subagent runs a gate, hand it the exact batched command; one left to choose writes per-project
commands, often as parallel tool calls.

- **A batch that resolved zero projects can still exit 0** (seen when a project list failed to expand: a shell
  variable that didn't word-split). Read the task count in the run's summary and assert it is above 0 before you call
  the gate passed (orchestrated-seat § Evidence rules, the zsh bullets).
- **Never pass `--fix` to a batch that includes `typecheck`.** It is a lint option, and a batch hands it to every
  target. Run the fixing lint on its own, then the check batch.

## The cache

An Nx cache hit replays a run that passed on identical inputs. That is the original execution the evidence rule asks
you to name: report it as a pass, and do not bypass the cache to re-verify it. Bypassing burns time and proves nothing
new.

Bypass the cache only to hunt a flake, to fix a wrong cache configuration, or to time a run. The runtime version and
dependency trees are not hashed, so environment drift looks like a wrong cache. When a cached result and a fresh one
disagree, check CI first, because blaming the cache for drift sends the diagnosis the wrong way.

**Timing is the one place a replay lies.** A replay exits 0 and writes no output file, even with a different
`--outputFile` each time, so a "minimum of three" silently becomes a minimum of two. For a timing comparison:

- pass `--skip-nx-cache` on every repetition;
- check that each repetition's output file is newer than that repetition's start, so a replay is caught;
- interleave the arms (A, B, A, B, …) and take the minimum of at least three repetitions of each.

A single-repetition difference on a machine shared with other sessions cannot be put down to any one cause.

## Common mistakes

| Mistake | Why it fails |
| --- | --- |
| Starting a second Nx command "because it is only a lint" | It still starts a daemon and a worker pool; memory is shared. |
| Waiting on a `busy` holder that is a watcher (`nx test web --watch`, a `build-*` watcher) | It never exits. Exclude it (`--exclude`, `nx_wait_ignore`). |
| Wrapping a server target in `orch-nx-lane run` to queue its build | A free run takes no lock. Build through the lane first, then start the server. |
| Re-running with the cache off to "be sure" | A hit already names the original passing run. |
| Calling a gate passed because the batch exited 0 | A batch with no resolved projects exits 0 too. Assert the task count is above 0 |
| `--fix` on a `run-many` that includes typecheck | It is passed through to the compiler. Fix in a separate lint run |
| Chaining `nx a && nx b` in one dispatch | Two invocations, each starting the tool's processes again; use one `run-many` or `affected`. |
| `nx affected --head=HEAD` on an uncommitted change | `--head` compares commits, so it sees only committed changes and verifies the uncommitted tree over nothing. Drop `--head` before committing. |
| A bare `nx reset` for a stale graph | It deletes caches, possibly every worktree's; reset the daemon only. |
| Setting an `NX_*` variable without restarting the daemon | The running daemon keeps its old environment. |
| Calling a red "flaky" after a rebase | Check the install against the lockfile first. |
| Timing runs with the cache on, or one repetition each | A replay writes nothing and exits 0; single samples lie. |
| Starting a hooked `git commit` without saying so | It can take the whole machine for a minute or more. |

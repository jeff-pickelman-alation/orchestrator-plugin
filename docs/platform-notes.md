# Platform notes

What the current Claude Code docs say and what was probed on a real install. Everything here was read or run on
Claude Code 2.1.322 (macOS) in an isolated config dir. Re-probe after a major Claude Code upgrade.

Docs read (all under `https://code.claude.com/docs/en/`): `plugins-reference` (plugin manifest), `plugins/marketplace-reference`,
`plugins/loading`, `plugins/dependencies`, `hooks`.

## Manifest and marketplace schemas

- `plugin.json`: only `name` is required. Unknown top-level keys are stripped (a warning under `validate`); an unknown
  key inside a `userConfig` option is an error and the plugin does not load.
- `userConfig` option: `type` (`string|number|boolean|directory|file`), `title` and `description` are required.
  `default`, `min`, `max`, `required`, `sensitive`, `options`, `multiple` are optional.
- `marketplace.json` (at `.claude-plugin/marketplace.json`): `name`, `owner.name` and `plugins[]` are required; each entry
  needs `name` and `source` (a `./`-prefixed relative path resolves from the marketplace root). Marketplace and plugin
  names allow letters, digits, `.`, `_`, `-`.
- `hooks/hooks.json` wraps the event map in a top-level `"hooks"` key; a file without that wrapper fails to load.
- Plugin `name` may not start with `claude-`, `anthropic-` or `cc-plugin-` (validate errors).

## dependencies

`"dependencies": ["orchestrator"]` is supported (string, `name@marketplace`, or `{name, marketplace, version}`).
Probed: installing a preset from a local-path marketplace printed `(+ 1 dependency: orchestrator)` and
`claude plugin list` then showed both enabled. Uninstalling the preset reports the auto-installed core as no longer
needed (`claude plugin prune` removes it). So presets declare the dependency and need no runtime fallback.

## bin/ on the Bash PATH

Docs: files in a plugin's `bin/` are on the Bash tool's `PATH` while the plugin is enabled. Probed: a throwaway plugin's
`bin/probe-bin` ran as a bare command from a headless session and its stdout came back in the `PostToolUse`
`tool_response`. The `CLAUDE_PLUGIN_*` variables are **not** in the Bash tool's environment (docs), so a skill that
needs a plugin path writes `${CLAUDE_PLUGIN_ROOT}` in its Markdown body, which Claude Code substitutes on load.

## In-place vs cached loading

- A relative-path plugin in a marketplace added from a **local path** loads in place (`claude plugin list` shows
  `Read from: <source dir>`), `CLAUDE_PLUGIN_ROOT` is the source dir, and edits take effect at the next session start.
- A marketplace added from git copies each plugin to `plugins/cache/<marketplace>/<plugin>/<version>/`. Files outside the
  plugin dir are not copied, so nothing may reach above its own plugin root. The cached path was
  not probed here; acceptance (git-based install) covers it.
- `${CLAUDE_PLUGIN_DATA}` is `<config dir>/plugins/data/<id>/` with `<id>` = plugin id with every non-alphanumeric,
  non-`_`, non-`-` character replaced by `-` (probed: `seam-probe-probe-mp` for `seam-probe@probe-mp`). It survives updates.

## Version

The four plugins carry one shared `version` in each `plugin.json` (the marketplace entries carry none), and
`.github/workflows/ci.yml` moves it: a merged `fix`, `feat`, `revert` or breaking change releases a new version once
the repository owner approves it, and the release also moves the `stable` branch that installs follow
(CONTRIBUTING.md, Releases; README, The `stable` branch). **An update reaches users only when the version moves.** Probed 2026-12-03 against a
marketplace served over smart HTTP, in a throwaway config dir: with the manifests at `1.0.0`, a docs-only commit leaves
`claude plugin update` at "already at the latest version"; bumping to `1.0.1` updates; the same plugin with no
`version` updates on every commit, because its version is then the source commit SHA shortened to 12 characters; an
install made at a SHA version is not stranded when the marketplace later carries `1.0.0` (the update is taken); a fresh
install takes the marketplace's current content. The cache directory of an installed plugin is named by that version.
`claude plugin validate --strict` fails on a missing `version` ("No version specified") and passes once it is set, so
`--strict` is now a pass/fail gate: it exits 0 on all four plugins and the marketplace, and `tools/acceptance.sh` keeps
one negative, a manifest copy without `version` that fails with that one line. Non-strict `validate` also exits 0 on
every target. `validate` prints informational "plugin directory" notes (README, LICENSE, icon); those do not change the
exit status.

2026-12-03: Claude Code 2.1.336 adds a warning to `validate` for a plugin with a `bin/` folder (`orchestrator`,
`orchestrator-nx`, `orchestrator-paradev`): "bin: claude.ai refuses a plugin with files in its bin/ folder, though
Claude Code loads it." Non-strict `validate` still exits 0; `--strict` promotes the warning and exits 1, and no flag
scopes it away. The plugin keeps `bin/`, because that is how its `orch-*`
commands reach `PATH` and Claude Code is its target. `tools/acceptance.sh` therefore keeps `--strict` and passes a
`--strict` run that fails only on that one line (`tools/strict-filter.sh`, matched by its stable parts; the real output
is recorded in `tools/fixtures/strict-bin-warning.txt`). Any other warning, an error, or the line reworded (for
example Claude Code itself refusing) still fails, with planted controls for each.

2026-12-04: CI pins 2.1.337 from today. Its strict validate run exits 1 on the three plugins with `bin/` and passes
only through `tools/strict-filter.sh`.

2026-12-11: the auto-compact hint's screen layout, replayed from raw logs of a probe run of Claude Code 2.1.340 (80 columns; the logs are kept outside the repo). It is one row
directly above the input box's top rule, right-aligned to end two columns from the edge: `auto-compact next` after 61
spaces on an idle screen, `<N>% until auto-compact` after 55 spaces on a busy one (under the spinner row, with `esc to
interrupt` in the footer), so the hint alone never says idle. The row is shared: a weekly-limit line and an effort line
were seen in the same place and are not accepted by the re-seat gate. `orch-seat-reseat` skips the hint in the notice slot
after the done line (`screens.AUTO_COMPACT_HINT`). The wrapped idle-subscription notice (first line ending ` —`, then
`it will get one automated status notice; ...`) is a peer's report (2.1.346), not a capture.

## userConfig delivery

Probed with a throwaway plugin (exec-form `SessionStart` and `PostToolUse` hooks dumping their environment), one
`number` option (default 250000), one `boolean` (default true), one `string` (no default), headless `-p` runs:

| State | `CLAUDE_PLUGIN_OPTION_*` seen by the hook |
| --- | --- |
| freshly installed, nothing set | **none exported at all**, defaults included |
| number set to 300000, boolean to false, string to hello | `..._SEAM_NUM=300000`, `..._SEAM_ON=false`, `..._SEAM_STR=hello` |
| boolean set back to true | `..._SEAM_ON=true` (other values kept) |
| all three set to `""` via `--values-stdin` | string becomes `""`; the number and boolean **keep** their last value (an empty string does not unset them) |

Consequences: a plain enable or shell install exports nothing, so the hook must read the defaults from the plugin's own
`plugin.json`; configured values arrive as the strings `"300000"`, `"true"`, `"false"` (parse them, treat anything else
as unset). Values are stored typed (number, boolean) under `pluginConfigs.<id>.options` in the user `settings.json`.
`claude plugin install` also prints "N userConfig options not yet set" even when defaults exist. Variable names are
`CLAUDE_PLUGIN_OPTION_<KEY uppercased>`. `${user_config.KEY}` substitutes in exec-form `args` but is rejected in
shell-form commands. Other env the hook did receive: `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`, `CLAUDE_CONFIG_DIR`.

## Hook stdin (probed)

- `SessionStart`: `cwd, hook_event_name, session_id, source, transcript_path`. **No `model`** in headless runs.
- `PostToolUse`: `cwd, duration_ms, effort, hook_event_name, permission_mode, prompt_id, session_id, tool_input, tool_name,
  tool_response, tool_use_id, transcript_path` (plus `agent_id` inside a subagent, per the docs).
- Docs: the `SessionStart` matcher values are `startup`, `resume`, `clear`, `compact`, `fork`; only `SessionStart` can
  receive `model`, and "Claude Code doesn't always include it". `additionalContext` goes in
  `hookSpecificOutput`; strings over 10,000 characters are saved to a file and truncated to a preview.

### Hook inputs for the session-state hook (probed on Claude Code 2.1.335)

Probed with the hook registered in the shipped form (`hooks.json` `command` + `args`), scratch sessions in an isolated
config, haiku via `--model`. The raw lines are in `plugins/orchestrator/tests/fixtures/hook/2.1.335/`.

| Case | Result |
| --- | --- |
| Interactive, typed turn | `SessionStart`, `UserPromptSubmit`, `Stop` fire. `scratchpad_dir` is in stdin of every interactive event; `CLAUDE_CODE_ENTRYPOINT` is `cli`. `model` is on the interactive `SessionStart` only |
| Headless (`claude -p`, `--resume`, `stream-json`, and one started from an interactive session's own Bash tool) | `scratchpad_dir` absent from every event; `CLAUDE_CODE_ENTRYPOINT` is `sdk-cli`; `SessionEnd` `reason` is `other`. The hook inherits the parent environment, so the launching terminal's backend terminal id is in a headless child's hook |
| Marker | `scratchpad_dir` separates every interactive event from every headless one on this version, so the hook uses it. The entrypoint also separates them here, but an IDE or desktop entrypoint was not probed |
| Turn starts | `UserPromptSubmit` fires for a launch-time positional prompt, a peer message (`<cross-session-message ...>`), a session timer fire and a background task's exit (`<task-notification>`). On 2.1.345 a `CronCreate` one-shot's fire carries the cron's own prompt verbatim, with the same payload keys as a typed prompt, and the transcript entry that labels it scheduled is written after the hook; the `Stop` before the fire lists it in `session_crons` (with its `prompt`), the one after does not. So a seat's waiting entry is not cleared by a prompt equal to one the previous `Stop` listed. Not covered: a `ScheduleWakeup` (`/loop`) fire and a recurring cron (unprobed), and a partner who types a pending cron's exact text (not cleared); an `--every-turn` seat waits again at that turn's `Stop` anyway |
| `--resume <id>` | `SessionStart` `source: resume`, the same session id, a NEW backend terminal id, and a transcript touch at `SessionStart`; extra stdin keys `seconds_since_last_response`, `context_tokens`, `prompt_cache_likely_expired`, `estimated_cache_write_usd` |
| `/clear` | `SessionEnd` (`reason: clear`) fires for the OLD session id, then `SessionStart` `source: clear` with a new session id; same process and terminal |
| `Stop` stdin | includes `background_tasks` (a list of `{id, type, status, description, command}`; empty when none), `session_crons`, `stop_hook_active`, `last_assistant_message` |
| A second `Stop` hook that blocks once | two `Stop` events for the turn (`stop_hook_active` false, then true) and no `UserPromptSubmit` between them |
| Hook's parent process | `os.getppid()` is the `claude` process (first token of its `ps` args; a hook wrapped in `sh -c` has the shell as parent, so the pid is read from the nearest `claude` ancestor then) |
| `ps -o lstart=` | under `LC_ALL=C TZ=UTC` it is stable across reads and across another `TZ` in the environment; an unset `TZ` reads differently |
| Transcript writes after a `Stop` | idle for 700 s after a `Stop`: none. A `--resume` with no turn, idle 700 s: only the resume's own touch at `SessionStart`. A second `Stop` hook sleeping 10 s: the transcript was written 10.1 s after the `stop` write. A manual `/compact` at rest: written 21.6 s after the last `stop` and 0.1 s after the `SessionStart` `source: compact` write (no `Stop` fires for it) |
| A silent background subagent (a `sleep`) | `Stop` fires at once with one background task; neither the transcript nor the subagent directory moved for about 194 s while it ran |

`working?` compares against the state file's last write, with a 120 s margin for slow Stop hooks.

### Hook environment and the SessionStart notice (probed on Claude Code 2.1.341)

Probed with a top-level interactive `claude`, started in a pseudo-terminal from a clean environment, no prompt sent,
plugins loaded with `--plugin-dir`.

| Case | Result |
| --- | --- |
| `CLAUDE_CODE_CHILD_SESSION` in a hook's env | `1` at `startup` and at `clear`, though nothing that launched the session set it. The env-vars reference says Claude Code sets it for every hook command it runs. It says "spawned by Claude Code", not "child session", so the migration notice does not test it |
| `CLAUDE_CODE_ENTRYPOINT` in the same env | `cli` (headless is `sdk-cli`, above), so the notice skips a session by its `sdk-` entrypoint alone, its only guard. One probe on one version (n=1): a future non-`sdk-` entrypoint for a session nobody reads would show the notice there |
| SessionStart `systemMessage` | shown on the terminal at `startup` and after `/clear`, and recorded in the transcript as a `hook_system_message` attachment. A hook that prints nothing gets no transcript attachment at all |

### The session-state file

The hook (`hooks/session_state.py`, registered on `SessionStart`, `UserPromptSubmit`, `Stop`, `StopFailure` and
`SessionEnd`) writes `<plugin data dir>/sessions/<session id>.json`. Its `event` is `start`, `resume`, `clear`,
`compact`, `fork` (the `SessionStart` sources), `prompt`, `stop`, `stop-failure` or `end`. Fields: `session`, `event`, `at`
(the last write, any event), `turn` (`open` or `closed`), `turn_at` (the last turn event), `prompt_at`, `error`
(`StopFailure` only; a later `stop` clears it), `reason` (`end` only), `last` (the latest `Stop`'s first line),
`background_tasks` and `session_crons` (counts from the latest `Stop`), `transcript_path`, `cwd`, `terminal` and
`terminals_before` (the backend's terminal id, from `SUPERSET_TERMINAL_ID` in the hook's environment, and the earlier ones
with when each was left), `pid` and `pid_start` (the Claude process, read from `ps` under `LC_ALL=C TZ=UTC`), and `marker`
(`scratchpad`, `entrypoint`). `SUPERSET_TERMINAL_ID` is present in a hook's environment, and a resumed session's terminal
id is new (§ *Hook stdin (probed)* above and § *Sessions and the Superset CLI (probed)*; the earlier hook-environment probe
used the string command form, § Real-harness check of the seam hook, whole). A resume starts a new process, so
`SessionStart` rewrites `pid`. The directory is `0700`, each file `0600`, and a file untouched for 14 days is deleted.
`orch-check-in` reads it, and so does `orch-notify send`: `event`, `at`, `reason` and `pid_start` of the session an
effort's address names decide its `check:` line. That read is best effort: a `SessionStart` the hook skipped leaves no
`pid_start` to compare, so it says nothing.

The permission mode is not in that file: the transcript holds it, as top-level records `{"type": "permission-mode",
"permissionMode": "<mode>", ...}` (Claude Code 2.1.354; every one of 80 recent transcripts had some, the last at most 34 KB
from the end in a sample of 60; over the 80 newest, the longest stretch with no record passed 1 MiB once, at 1080 KB).
`orch-check-in` reads the last one in the final 1 MiB of the seat's transcript and of the orchestrator's, and, when that
holds none, in the final 8 MiB; it reads a regular file only. Messages between two sessions in different modes may be
held for approval, and some expired (read from transcripts of one such pair).

`Notification`: unvalidated, not hooked. `StopFailure` for a real usage limit: unvalidated (it never fired in the probe
sessions).

### Claude Code's session registry (probed on Claude Code 2.1.353)

Claude Code itself keeps `$CLAUDE_CONFIG_DIR/sessions/<pid>.json` per live process: `pid`, `procStart` (the `ps`
lstart form, in UTC) and `sessionId`, with a `<pid>.key` file beside it. Probed in a throwaway workspace: a `/clear`
rewrites `sessionId` in the same file (same pid, same `procStart`); `/exit` removes the file while the backend still
lists the terminal (a shell now). So the registry names the session a live process runs now, which the hook-written
state cannot: after a successor's boot unmarks the predecessor, the hook no longer records a later `/clear` there.
Same leaf folder name as the plugin's `<plugin data dir>/sessions/`, a different folder. `orch-roster locate` joins
the two: the state file gives the terminal, pid and start; the registry must name that pid, start (within 2 s) and
session id, and no other entry the id. The registry's format is Claude Code's own and undocumented: a change to it
makes `locate` answer `unlocated`, never a wrong terminal.

Unvalidated: a session launched by a backend's agent command (`agents create`) was not probed, because it cannot carry
the probe plugin; it is checked after install by reading a real seat's state file `marker`. `Notification`:
unvalidated, not hooked. `StopFailure` for a real usage limit: unvalidated (it never fired in the probe sessions).

## 200k guard

**Gap, documented; no guard shipped.** No reliable window signal was found:

- `SessionStart` stdin carries no `model` in headless runs.
- Transcript assistant entries record `message.model` as a bare id (`claude-sonnet-5-5`), and so does the usage block
  (no window field).
- A run started with `--model 'claude-sonnet-5-5[1m]'` produced the same bare id in the transcript, the same request
  betas and the same `modelUsage` key as one started without the suffix, so even the user's window choice is not
  recoverable from what a hook can read.

Not probed: an interactive `SessionStart` (the isolated dir was still at first-run onboarding, so no hook fired). If an
interactive `model` field turns out to carry a window suffix, a per-session hint written by a `SessionStart` hook could
add the guard later. Until then, the continuation skill tells a session on a 200k-window model to lower its soft tier
with `/plugin configure`. The README tells 200k-window users to lower `seam_soft` and `seam_hard`. The interactive
`SessionStart` `model` probe is recorded as an observation and does not block v1.

## Isolated runs and auth

- `CLAUDE_CONFIG_DIR` points a run at a separate config dir (no user skills, hooks or memory). Log in there once,
  by hand.
- **A copy of a logged-in config dir is not logged in.** Probed: a headless run against a copy printed "Not logged in",
  while the original dir worked. On macOS the credential is a keychain item named per config dir path, so tests run
  against the persistent dir itself and must remove what they install (uninstall plugins, remove marketplaces).
- Never fall back to an API key or change billing: run with `ANTHROPIC_API_KEY` unset (`env -u ANTHROPIC_API_KEY`) and
  stop and report if the isolated dir is not logged in.
- `claude -p` reads stdin; pass `</dev/null` to avoid a 3-second wait.
- **Install and validate need no login.** Probed in a clean `python:3.9-slim` container with Claude Code 2.1.335 and
  no credentials: `tools/acceptance.sh --skip-session` (marketplace add by git URL, install, validate, the commands run
  from the cache) passed 64 checks with 0 failed, the same as in a logged-in config dir. CI runs it as the
  `acceptance` job. Install is by `npm install -g @anthropic-ai/claude-code`; a config dir that is also the exported
  `CLAUDE_CONFIG_DIR` is refused, so CI exports none.

## Real-harness check of the seam hook

Installed the core from a local-path marketplace into the isolated config, set `seam_soft` low with
`claude plugin configure --values-stdin`, and ran a headless session that makes one Bash call with
`--output-format stream-json --verbose --include-hook-events`. The `PostToolUse:Bash` `hook_response` carried the
`[context-seam]` text with the configured threshold. With `seam_warn_enabled` set to `false` the same run produced a
hook response with no seam text (positive and negative from the same install). `stream-json` without
`--include-hook-events` does not show hook output, so a run that omits it proves nothing.

## Linux runs

The `python:3.9-slim` image has no `git`, and the leak-check tests build temporary git repositories, so the container
command installs `git` as well as `procps`:
`apt-get install -y -qq procps git`. Mount the repo read-only and run Python with `-B` so no `.pyc` files are written.

## Hook gating and session ids (probed on 2.1.340)

What the gate relies on, each probed on Claude Code 2.1.340 (macOS) in child sessions:

- `CLAUDE_CODE_SESSION_ID` is in every hook's environment and equals the `session_id` in the hook's stdin on every
  event, `StopFailure` and `PreCompact` included. `CLAUDE_PLUGIN_DATA` is in every hook's environment too.
- A hook in exec form (`"command": "sh", "args": ["${CLAUDE_PLUGIN_ROOT}/hooks/gate.sh", "<mode>",
  "${CLAUDE_PLUGIN_ROOT}/hooks/<script>.py"]`) gets `${CLAUDE_PLUGIN_ROOT}` substituted in a non-first argument,
  receives the stdin unchanged, and a script it `exec`s has `claude` as its parent. The gate runs under `/bin/sh`
  (macOS `sh`, Linux `dash`); an empty `sh` costs about as much as the gate.
- `SessionStart` fires on every source: `startup`, `resume`, `clear` and `compact`. A synchronous `SessionStart`
  command hook finishes before the first prompt's `UserPromptSubmit` hooks run, headless and interactive. A
  `SessionStart` hook killed by its `timeout` loses its output, even output it had flushed. An `async` entry does not
  wait.
- `--resume` keeps the session id. `/clear` mints a new one in the same process (the same `claude` pid), which is why a
  seat's successor session needs marking again.
- Exports written to `CLAUDE_ENV_FILE` do not reach later hooks.
- The Paradev launch paths write a roster row's `dispatched=` before they start the session and `terminal=` only after
  the banner is read back, so a seat's first hooks can run before its row names its terminal. The watch's launch-window
  test covers that window: dispatched in the last 15 minutes, in a backend terminal where the launching effort put it
  (the row's workspace or successor terminal, or, while the row names neither a terminal nor a workspace, its branch
  checked out there), one claim per row.
- A `SessionStart` `systemMessage` shows on `startup` and `clear`, not on `resume`.

Recipe: run a throwaway copy of the plugin with `--plugin-dir`, log each python start from a `sitecustomize.py` on
`PYTHONPATH`, and compare a plain session with the same session marked.

## Hook messages on screen (probed on 2.1.346)

What the startup banner rests on. Probed on Claude Code 2.1.346 (macOS), interactive, in a Paradev terminal of 120
columns, with a throwaway plugin loaded with `--plugin-dir` in an isolated config dir; each message carried its own
nonce, and the model was then asked to list every nonce it could see. The raw captures are not kept in this repo.

- **A `systemMessage` is drawn for the partner as `⎿  <event>:<matcher> says: <first line>`** (`SessionStart:startup`,
  `PostToolUse:Bash`, `PostToolUseFailure:Bash`), under the tool call's collapsed `Ran N shell commands` row. Every
  later line is drawn indented by 5 columns with its own spacing kept, backslashes included. The first line follows
  the label, so a picture whose first row is on that line is skewed against the rest; a message that starts with a
  newline leaves the label alone on its line and every row aligned.
- **It is not sent to the model.** Asked to list the nonces in its context, the model named only the one sent as
  `PostToolUse` `additionalContext` (the positive control), none of the four sent as `systemMessage` (one-line and
  multi-line, `SessionStart` and `PostToolUse`). The transcript agrees: its `api-request-blob` records carry the
  `additionalContext` nonce and none of the `systemMessage` ones, which are recorded only as `hook_system_message`
  attachments. The hooks reference says the same ("Warning message shown to the user") and caps the string at 10,000
  characters.
- **A Bash call that exits non-zero fires `PostToolUseFailure`, not `PostToolUse`.** Its `systemMessage` is drawn the
  same way. A background Bash call (`run_in_background`) fires `PostToolUse` when it is launched, before the command
  has run.
- **A subagent's Bash call** carries a string `agent_id` in its `PostToolUse` payload, and its `systemMessage` is not
  drawn in the main view (it is recorded in the subagent's own transcript).
- **Width:** a terminal narrower than a line plus its 5-column indent wraps that line onto the next row (at 38 columns
  the three 35-column rows of the banner wrapped). The banner is 35 columns wide, so 40 columns on screen.
- Not probed: a desktop or IDE client; `source=clear` for a `PostToolUse` message (the banner does not use
  `SessionStart`); two plugins' `systemMessage`s on one call.

## Resume pointer and the data dir

`CLAUDE_PLUGIN_DATA` is exported to hooks but not to commands the Bash tool runs, so `orch-resume-pointer` cannot rely
on it. It takes `--data-dir` (a skill writes `"${CLAUDE_PLUGIN_DATA}"` in its Markdown, which Claude Code substitutes
on load), then the environment variable, then derives the directory from a cached install layout
(`plugins/cache/<marketplace>/<plugin>/<version>/` maps to `plugins/data/<plugin>-<marketplace>`). A plugin loaded in
place has no such layout, so without a flag the command exits 2 and says so. Not probed in a real session: an
interactive `/clear` (acceptance covers it); the hook's behaviour is unit-tested against the documented `SessionStart`
payload (`source`, `cwd`).

## Session titles (probed)

Probed on Claude Code 2.1.350 (the hook) and 2.1.354 (the launcher), with scratch sessions; a session's `name` and
`nameSource` are in `~/.claude/sessions/<pid>.json`, and `ListAgents` shows that name.

- A hook's `hookSpecificOutput.sessionTitle` on `UserPromptSubmit` renames the session (`nameSource: hook`), and a
  `SendMessage` to the new name resolves to that session (the probe session held the message for approval, so delivery
  to its model was not observed). The same output on `SessionStart` with source `startup` was not applied. The plugin
  therefore titles from a prompt (`orchlib.sessiontitle`, `hooks/session_title.py`): the launch prompt, which ends with
  the marker.
- The launcher keeps the marker: `superset agents create --local --agent claude --prompt "... (orch-session-title=[orc]
  probe)"` started `claude` with the prompt intact, and `ListAgents` then showed `[orc] probe [<ref>]`. The session's input box
  then carried the title in its top rule (`... [orc] probe ─`, 120 columns), which `orch-own-workspace` reads as an idle box.
- A `SendMessage` to `<title> [<ref>]` also resolves to the session (same hold) when the title has brackets and a space
  (`[orc] <domain> [<ref>]`).
- A session given a title by `-n` or `/rename` has it in the hook input as `session_title`; a session with none has no
  such key. The plugin never overrides one.
- `claude --resume <id>` keeps the session id and the title and gives a new `ListAgents` ref; a resumed holder
  re-stamps its address (`orchestrator` skill; `orch-notify send` prints a `check:` line).
- The hook sees the session's transcript path. At a session's first prompt the transcript file does not exist yet; at the
  second prompt it exists and holds the first user turn (probed on 2.1.354). The hook uses that to title only a first prompt.
- The same read, probed on 2.1.356 with a logging hook of our own on `UserPromptSubmit`: an ordinary session (control) has
  no file at its first prompt and a file holding a user row at its second. A session that writes no transcript
  (`claude -p --no-session-persistence`, three prompts) has no file at any prompt, so each reads as a first prompt. After
  `/clear` the next prompt has a new session id and a file that already holds a user row, so it is not titled. A fork
  (`--resume <id> --fork-session`) has a new id and no file at its first prompt, so that counts as its first prompt.
- The marker is not authenticated, and the owner accepted that (no secret, no new command). Its reach is three limits:
  only a session's first prompt counts (a cron fire, a paste or a peer message on a later turn does not; the known
  exception is a session that writes no transcript, where every prompt reads as the first: with a plugin data directory
  it is titled at most once, without one each such prompt can title it), the title is a
  plain name (`orchlib.sessiontitle.clean`: an optional `[label] ` then letters, digits, `.`, `-`, `_` and inner spaces,
  at most 48 characters: a superset of what `orch-reseat --domain` produces, since the hook also takes a name with no
  label and any label of 1 to 16 letters, digits or `-`), and the hook records the session before it names
  it, so a title whose record cannot be written is not printed. With no plugin data directory there is no record to
  write, so the title is printed, and the first-prompt and plain-name limits remain. Whoever can launch a session can still
  pick its name, so a session can share a name with a real orchestrator; senders send as `orch-notify` prints the
  address, never to a name picked from `ListAgents`.

## Sessions and the Superset CLI (probed)

Probed with scratch workspaces and sessions (Claude Code 2.1.327, superset CLI 2.0.5):

- A session's name is `<worktree folder name>-<2 random hex chars>`, unique among live sessions; it is not a sequence,
  and no CLI result returns it. A session learns its own name and ref from the first line of `ListAgents`
  (`This session is <name> [<ref>]`). A ref survives `/rename` and resume.
- A bare name names whoever holds it now: after its holder exits another session can take it, and `/rename` lets two
  live sessions share one (a bare send then fails closed). `<name> [<ref>]` resolves from text and errors once that
  session is gone, so the address file carries a `ref:` line.
- A send to a session that holds it for its human (a different permission-mode class) or refuses peer messages still
  reports success to the sender; any delivery notice arrives only after the sender's turn ends.
- `agents create --json` returns `{kind, sessionId, label}`, and `sessionId` is the terminal id. A terminal launched
  from the CLI is not shown in a pane (`attached: false`) until `panes new-tab --terminal <id>`. `new-tab --focus` is rejected by some CLI versions (reported, not probed
  here); `panes focus --pane <id>` after the `new-tab` is the portable form.
- `panes new-tab` can fail on a workspace created from the CLI with "This workspace has no pane layout in the desktop
  app yet. Open it there once, then retry." Observed 2026-12-16 on two workspaces created back to back with `--agent`
  (the CLI version was not recorded; 2.0.16 was installed on 2026-12-18): the human's sidebar did not list them and
  `panes list` was empty. `workspaces open <id> --local`, the plain form run by hand, fixed it: the workspace came up
  with a pane already on the seat's terminal. The date and CLI version of that by-hand run were not recorded (it
  followed the 2026-12-16 observation), and it was not re-run on 2.0.22. The `--json` form and the command's output
  were never run or seen.
  Probed 2026-12-18 on 2.0.16: a workspace created with `--command` and no agent had an empty `panes list`, yet
  `new-tab` succeeded with no open. Not re-probed on 2.0.22. What triggers the error is unknown.
- `workspaces open` is a deep link (`--print` prints it, `paradev://v2-workspace/<id>`: seen 2026-12-18 on CLI 2.0.16
  only), and it brings the app to the front (from the undated, unversioned by-hand run above; the probe below saw it
  after `open -g`). Neither was re-run on 2.0.22. `open -g <url>` on macOS does not stop that: probed 2026-12-18 on CLI 2.0.16 only, with Finder frontmost, the
  frontmost process read `Superset` three seconds after `open -g` exited 0. Not re-probed on 2.0.22.
- `workspaces create --agent`, `agents create`, `panes new-tab` and `panes focus` do not bring the app to the front.
  Probed 2026-12-18 (`agents create`, `panes new-tab`) and 2026-12-21 (`workspaces create --agent`, `panes focus`),
  CLI 2.0.16 only, with Finder frontmost: the frontmost process, read each second for 20 to 30 seconds after each,
  stayed Finder, and the human saw no flash and no Dock bounce (sound on, for `panes focus`). Not re-probed on 2.0.22.
- A failed `--json` call prints its error on stderr and exits 1 with empty stdout: probed with a missing terminal on
  2.0.16 (2026-12-21) and again on 2.0.22 (2026-12-21). The no-layout error's own stream was not seen, so
  `seatreseat.show` matches it in stderr, else in stdout.
- The screen's banner line carries `Claude Code v<version>`; `terminals wait --match 'Claude Code v[0-9]'` exits 0 on
  a match. It proves a Claude Code screen drew, not that the session read its prompt.
- `panes close --pane <id>` ends the pane's terminal; `terminals close` returns `status: disposed`.
- `workspaces create` with a `--branch` an existing workspace already holds returns `alreadyExists: true` with that
  workspace's id and name (the new `--name` is dropped) and still starts the requested agent there: a new
  `agents[0].sessionId` ran the new `--prompt` in the existing worktree, next to its first session. Not probed:
  whether the reuse key is the branch alone.
- `--model` takes the CLI's own aliases (`haiku`, `sonnet`, `opus`, ...) and a fixed list of full ids; a full id missing
  from that list exits 1 with `Unsupported model`, prints the accepted list (`Choose one of: …`) and creates
  nothing (probed below CLI 2.0.20; `workspaces create -h` on 2.0.20 says `agent-specific`, and that was not re-probed).
  That is `workspaces create`; the `orch-reseat` model check rests on `agents create` (next entry).
- `agents create --workspace <own> --local --agent claude --model <an unknown name> --prompt <text> --json` (probed on
  CLI 2.0.13, non-TTY, stdout and stderr captured separately, 2026-12-02): exit 1, stdout empty, stderr
  `Error: Unsupported model "<name>" for Claude. Choose one of: fable, opus, sonnet, haiku, claude-fable-5-2, ...,
  claude-haiku-4-5.` (the list ends with a sentence period; aliases and full names mixed). `terminals list` for the
  workspace was byte-identical before and after: nothing was created. `orch-reseat` reads the accepted names from that
  rejection and uses an invalid sentinel as the model. `superset schema` and `agents list --local --json` carry no
  model list. Unprobed: whether the launcher's match is case-sensitive, other agent presets (`orch-reseat` checks
  `claude` only; any other agent is "cannot check"), and the message under a CLI version that words it differently
  (the check then fails closed). A provider-prefixed id (`<prefix>.<vendor>.<name>`) is refused locally, with no call.
- **CLI 2.0.20 does not validate `--model` in `agents create`** (2026-12-18). `agents create -h`: `--model <string>
  Model for this launch (agent-specific; omit to use the agent default)`; `agents list --local --json` carries no model
  list; `superset --version` prints `2.0.20` alone. Launched on a throwaway session workspace (`--agent claude --prompt
  <one-word reply>`): `--model __orch_probe_invalid__`, `claude-opus-9-9`, `opus` and `default` each exited 0 with a
  `sessionId`, and each session started. So the sentinel probe starts a real session from this version on, and the
  model check (`orch-reseat` docstring) gates it on the version. Not probed: which version between 2.0.14 and 2.0.19
  changed it, if any did.
- **Claude Code shows a model it recognises by its display name and one it does not as given** (Claude Code 2.1.352,
  2026-12-18; first in a pty with no prompt, then through the launches above, read with `terminals read`). The row under
  the banner's `Claude Code v` row read `Opus 5.5 with high effort · <plan>` for `opus`, `claude-opus-5-5` and
  `default`, `Sonnet 5.5 · <plan>` for `sonnet[1m]`, `Haiku 5.5 · <plan>` for `haiku` (those two in the pty only), and
  `<m> · <plan>` for `__orch_probe_invalid__` and `claude-opus-9-9`, each of those two with a notice above the prompt
  row: `⚠ Model "<m>" isn't recognized · context assumed to be 1m tokens · update Claude Code, or see <docs URL>`.
  After the turn the same two showed `∷ There's an issue with the selected model (<m>). It may not exist or you may not
  have access to it. Run /model to pick a different model.` and the input row `❯ Once fixed, send a message`. In the
  pty a startup with two notices folded one under `1 more notice hidden`, so the row shown as given is the read-back's
  first signal and the notice its second. Captures: `plugins/orchestrator/tests/fixtures/screens/successor-model-*-real.txt`.
  Not probed: a narrow pane's banner layout.
- Probed on CLI 2.0.15 and Claude Code 2.1.339 (two scratch sessions in one workspace, 103 `terminals read`s over
  about 7 minutes each, 2026-12-08):
  - A message sent while a turn runs is drawn above the input box as `❯ <message>` with `⎿  Queued · ctrl+x ctrl+s to
    send now` under it, the prompt row reads `Press up to edit queued messages`, and the footer says `esc to interrupt`
    (`tests/fixtures/screens/queued-message-real.txt`). It is drawn only while a turn runs: when the turn ended, the
    message was submitted and its answer drawn.
  - Every read kept the input box's two rules: 57 of a terminal no pane showed and 46 of one shown in a background tab.
  - `panes new-tab` gave the pane an `agent` of `{"id": "claude", "state": "starting"}` at once, before the banner; it
    then read `working` and `idle` with the turn. `agents create` opened no tab by itself in either run.
  - No recap block and no suggested prompt were drawn in 5 to 6 idle minutes after a turn (the prompt row stayed one
    no-break space). A 2-second turn still drew its `✻ <word> for 2s · done <time>` line.
  - A submitted prompt is drawn above the input box with the same `❯ ` its row had.
  - The harness refused a foreground `sleep 60` and the session ran it as a background shell instead: its turn ended at
    once with `· 1 shell still running` on the done line and `1 shell · ↓ to manage` in the footer.
- Not probed: whether `CLAUDE_PLUGIN_OPTION_*` reaches a plugin's `bin/` command run by the Bash tool (the docs say the
  `CLAUDE_PLUGIN_*` variables don't), so `orch-reseat` falls back to its manifest default and takes `--bound-minutes`.

## Nx wait hook (probed)

Probed with a throwaway plugin (PreToolUse on Bash, `timeout: 3`) in the isolated config, Claude Code 2.1.328; the raw
runs are not kept in this repo.

- Stdin: `session_id, transcript_path, cwd, prompt_id, permission_mode, effort, hook_event_name, tool_name,
  tool_input{command, description, run_in_background (boolean)}, tool_use_id`.
- Exit 2 with stderr blocks the call; the model sees an error result `PreToolUse:Bash hook error: [...]: <stderr>`.
  Exit 0 runs it. Exit 1 does **not** block: the call runs.
- A hook that outlives its `timeout` is cancelled and the call **proceeds**. The wait must stay below the timeout.
- The exec-form hook (`command: python3`, `args: [${CLAUDE_PLUGIN_ROOT}/hooks/...]`) is honoured: the live check's
  hook ran and blocked through it.
- A plugin's `bin/` is **not** on a hook's PATH (`command -v` of an enabled plugin's command found nothing). The hook
  finds the core's `bin/` through `$CLAUDE_CONFIG_DIR/plugins/installed_plugins.json`, else the sibling directory of
  its own plugin root.

## Close guard hook (probed and read)

What the close guard hook (`orchestrator-paradev/hooks/close_guard.py`) rests on. The Task 0 probe ran a throwaway plugin
(PreToolUse and PostToolUse on every tool, `UserPromptSubmit`, `SubagentStart`, `Stop`) in an isolated config, Claude Code
2.1.339, Paradev CLI 2.0.16, 2026-12-08; the raw runs are not kept in this repo.

- **A `!` command typed at the prompt does not reach PreToolUse** (it ran, wrote its marker, and no `PreToolUse`,
  `PostToolUse` or `UserPromptSubmit` fired for it; the transcript records it as a `<bash-input>` user turn). So the
  partner's way past a refusal is typing `! <the printed command>` in the orchestrator's own pane, or using the app. The
  hook never reads the transcript for an approval.
- **An ordinary Bash call, a subagent's and a `run_in_background` call all reach PreToolUse**, each with the parent's
  `session_id` (a subagent's payload adds `agent_id` and `agent_type`). A subagent of a guarded session is guarded with
  no rule of its own.
- The payload keys are those of § Nx wait hook; a plugin's `bin/` is not on the hook's PATH, so the hook finds the core's
  `bin/` as that hook does and runs `orch-inbox address find --session <id>` by its full path (5 s timeout inside the hook's
  10 s). A finder that cannot answer (an older core, a crash, a timeout) is a `systemMessage` note and the call runs.
- **Gate.** `hooks.json` runs the hook through `hooks/gate.sh marked`, like the other paradev hooks: it starts only in a
  session the core plugin marked as an orchestrator or seat, and fails open when the marker cannot be read. A predecessor
  unmarked at `reseating` therefore no longer runs it, and neither does a session that ran `orch-unmark`, which is not
  pre-allowed, so the person saw the prompt that turned it off.
- **Mode.** The `close_guard_mode` option is `log` (the default) or `refuse`; anything else reads as `log`. In `log` the hook
  exits 0 and appends one line to `${CLAUDE_PLUGIN_DATA}/close-guard/would-refuse.log` per destructive call in a guarded
  session (`$TMPDIR/orchestrator-paradev-close-guard-<uid>/` when the data variable is unset). The line holds the time, the
  session id, the verb pair, its `orch-close` form (literal ids only) and the raw-read reason, and no other command text.
  The default flips to `refuse` in a later release, once the logged raw closes fall below about 10 a day. A line count over the
  week is `wc -l`; the pairs are `cut -f3 | sort | uniq -c`.
- **What it matches** (`lib/closeverbs.py`): the program words `superset` and `paradev` (or a path to either), after the
  global options (`--json`, `--quiet`, `--api-key <v>`) and the aliases (`term`, `ws`):
  `panes close`, `terminals close`, `workspaces archive`, `workspaces delete`, `workspaces restart`, `workspaces sleep`,
  `sessions close`, `hosts remove`, `environments replace`, `environments save`, and `stop` as the first non-option word.
  `workspaces delete` is its own pair, not an alias of `archive` (CLI 2.0.19 made it its own command, § Archiving and the
  sidebar): `orch-close` has no form for it, and a refusal says the delete removes the folder and is the partner's
  decision, with `orch-close --archive` named as a different action. A pair `orch-close` does that the call's raw read
  found gets "read raw, so no form" in place of a form. A pair with `-h` or
  `--help` among its words is not destructive. The call is read in three passes: a word test (no program word, allowed at
  once), a parse (the Nx wait hook's splitter, copied into `lib/shellsplit.py`), and a raw read of the whole text when the
  call holds something that can run text the parse did not read (a shell it cannot unwrap, a pipe into one, `xargs`,
  `find -exec`, `eval`, `sudo`, `timeout`, `watch`, `script`, `trap`, an inline interpreter, a heredoc fed to a program
  that is not data, a substitution or variable in program position) and that text names a destructive pair. A heredoc body
  owned by `cat`, `tee`, `echo` and the like, or by `orch-inbox` or `orch-questions`, is data, unless its delimiter is
  unquoted and it holds a substitution, which the shell runs.
- **What it cannot see:** a close inside a program the call runs that is not a shell and whose text does not name the verb
  (a script file, `make`, a binary, an interpreter that builds the verb at run time); the host service's HTTP endpoint; a
  `!` command; a program word the word test cannot see (`super''set`, a glob); tools other than Bash and Monitor that run a
  shell command (not probed); keystroke closes (`terminals send --keys ctrl+c`); sessions no records folder names (the finder
  matches `session:`, `closed_session:` and `prev_session:` of an address file under the records root).
- **Probed before the first release** (`$PRIVATE` evidence, 2026-12-09, Claude Code 2.1.340, `claude -p --model
  claude-haiku-4-5` in an isolated config, the plugin loaded with `--plugin-dir` beside its core, which it declares as a
  dependency: loaded alone it is not enabled and no hook runs). A fake `superset` first on `PATH` logged its argv; no real
  Paradev call was made.
  - Default mode, a guarded session: the raw close ran and one line reached the log; an unguarded session's identical call
    logged nothing.
  - `refuse` mode: the same call was blocked and the model was shown the `orch-close` form. With `-h` after a complete argv
    (`panes close --workspace W --pane P -h`) the call ran; without it, it was blocked.
  - **`Monitor` is covered.** A hook registered on the `Bash` matcher also runs for a `Monitor` call and receives
    `tool_name: "Bash"` with the Monitor's `command`, so a close inside a Monitor is refused in `refuse` mode. No other tool
    in these runs carried a `command`; other command-carrying tools were not probed.
  - The word test sent 18.7 % of 87,424 Bash calls in one machine's transcripts (16,320) to the parser, 1,060 of them with a
    destructive pair and 62 read raw; the detector raised on none. A count only: no transcript text is kept.

## Kill guard hook (read, and probed by `tools/acceptance.sh`)

What the kill guard hook (`orchestrator/hooks/kill_guard.py`, started by `hooks/gate.sh kill`) rests on.

- **Exit 2 on a PreToolUse Bash hook refuses the call and its stderr reaches the model**, the same fact the close guard
  and the Nx wait hook rest on (§ Close guard hook, § Nx wait hook). A `!` command typed at the prompt never reaches
  PreToolUse (§ Close guard hook), so it is the human's way round.
- **A subagent's Bash call reaches PreToolUse with the parent's `session_id`** (§ Close guard hook, probed 2026-12-08 on
  2.1.339), so the marker `active/<session id>` guards a subagent with no rule of its own.
- **A seat is guarded from its `orch-mark`**, not from its session start: the marker is written by the seat's own first
  `orch-mark` call (or the start-time recognition `docs/design.md` § Which sessions the hooks act in names), and the call
  that runs `orch-mark` is itself unguarded. A call before that, and a session with no marker, runs as before.
- **The gate's text test reads the JSON text of the payload**, which holds a command verbatim except where the harness
  escapes a character (`\uXXXX`): a program name spelled with such an escape inside the payload is not seen (not observed;
  the harness has no reason to write one).

## Close guard facts (probed)

What the archive guard's launch route (`closeguard._archive_launched`, `CREATE_GAP_MS`) rests on. Probed on Paradev CLI
2.0.20, 2026-12-18, against throwaway workspaces made for it; the raw outputs are kept outside this repo.

- **One `workspaces create --agent` call writes both `createdAt` stamps a fraction of a second apart.** The
  workspace's (`workspaces list`, an ISO string) and its agent terminal's (`terminals list`, epoch milliseconds) were
  110, 110, 111, 194 and 206 ms apart over five creates. Starting an agent in an existing workspace takes another call:
  a scripted `agents create` straight after a create without `--agent` started its terminal 12.4 s after the
  workspace. The bound is 5 s: over 20 times the largest gap seen, and under both a later agent and any reuse.
- **A closed terminal leaves the listing.** `terminals list` showed no exited row over 25 workspaces, so once a terminal
  is closed nothing on the host ties it, or the workspace, to the record that launched it. The archive therefore closes
  the launch terminals itself, after its checks, and a `--terminal` close first leaves the archive refused.

### A read that lost the input box (probed on CLI and app 2.0.22, macOS, 2026-12-21)

What the re-seat gate's redraw rests on (`lib/redraw.py`, `shellprocs.agent_tty`), probed with a real Claude Code session in a throwaway
workspace no window showed.

- **The shape.** After an app restart, reads of hidden sessions held no rule line, with the prompt row's text still
  there. The cause is inferred: the restarted host registers the session again with an empty screen and sees only the
  cells drawn from then on. The probe made the same shape by clearing the host's copy (a clear sequence written to the
  session's tty); a restart itself was not reproduced.
- **A change of size brings the screen back.** Claude Code draws everything again on SIGWINCH. Setting the tty one row
  and one column smaller and back (`TIOCSWINSZ`, 0.1 s and 0.5 s between) took a read from no rules to both in each of
  three runs, kept the draft in the prompt row and ended at the old size. A program logging every input byte on such a
  tty logged none; the control, `terminals send`, was logged. Showing the workspace in the app does the same through its own
  resize (seen on one terminal).
- **What does not:** `panes focus`, `panes new-tab` and `panes split` with `panes resize` changed no size in a
  workspace that was not on screen.
- **`terminals attach` resizes, and writes into the session:** a focus report on attach and one on detach (`ESC [ I`,
  `ESC [ O`) when the program asked for them, as Claude Code does. The app's source (read, not run) also starts a new
  session when the host has lost the one attached to.
- **Finding the tty.** The listing has no pid or tty. Over 27 live agent terminals, the one foreground `claude` on a tty
  with its folder inside the worktree named exactly one tty for 26 and two for the last; matching a start time to the
  terminal's `createdAt` found none for 12, since a restarted host gives a session a new `createdAt`. Where both named
  one tty it was the same.

### The setup terminal (probed on CLI 2.0.21, 2026-12-21)

What the archive guard's setup route (`closeguard._setup_rule`, `lib/shellprocs.py`) rests on, probed against a
throwaway project with a setup script (one that ends in 3 s, one that runs 15 minutes).

- **The create names it, and nothing else does.** `workspaces create --agent` in a project with a setup script returns
  `terminals: [{"terminalId": <id>, "label": "Workspace Setup"}]` beside `agents[0]`. `terminals list` gives that
  terminal `title: null` and no label, so the create result is the only record of which terminal it is.
- **Both terminals start within the create's own bound.** The setup terminal's `createdAt` was 334 and 1256 ms after
  the workspace's over two creates, the agent's 286 and 665 ms: both inside `CREATE_GAP_MS` (5 s).
- **It is a login shell the host types the setup command into, and it stays open.** The pty daemon starts it as the
  leader of its own session and process group, on its own tty, with the new worktree as its working folder. After the
  script ends it sits at a prompt: `stat` `Ss+`, `tpgid` equal to its `pgid`, no child, and `lsof` of its tty device
  shows only that shell (the daemon does not hold the slave side). That `lsof` runs without `-b`: under `-b` macOS
  lsof cannot stat a device named on its command line (`status error on /dev/ttys045: Resource temporarily
  unavailable`), prints its usage and exits 1 with nothing on stdout, the same exit as "nobody has it open". While the script runs, `tpgid` is the script's
  group, with `sh` and `sleep` children on the same tty. The screen reads `<prompt> sh ./<setup script> ...` followed
  by the script's output and the same prompt again.
- **The terminal id cannot be read off the shell.** `ps -E` shows no environment for `/bin/zsh`, `/bin/sh` or
  `/bin/sleep` (macOS hides it for platform binaries), and the terminal listing has no pid, so the shell is found by
  host facts: its start second against the workspace's `createdAt` and its working folder against the worktree. The
  seat's own shell starts in the same second with the same folder, so the two are told apart only once the seat's
  terminal is closed.
- **`attached` says whether something has the terminal on screen; a pane does not.** A `terminals attach` running in
  the background turned the setup terminal's `attached` to `true`, and ending it turned it back to `false`, with no
  pane in the workspace. Opening the workspace in the app made a tab for each terminal, the setup terminal's included,
  and `attached` was `true` only for the terminal of the active tab. So a pane showing the setup terminal is the app's
  own doing, and `attached: false` is the sign that nobody is looking at it.

### A terminal's `createdAt` moves, and its id can get another shell (CLI and app 2.0.22, macOS, 2026-12-22)

Why the archive's setup route matches a setup terminal by its shell's start against the workspace's `createdAt`, and asks
for the pty daemon as the shell's parent once the terminal's own value moved. The re-seat fence does neither: the seat's
own terminal is live there, so a moved value refuses and `--ignore-terminal` is for after a look.

- **What moves it (read in the app's host code).** The host keeps its terminals in memory; a restart of the host starts
  that list empty, and a lost connection to the pty daemon clears it, while the daemon keeps the shells. The first
  `terminals read`, `terminals send`, `terminals attach` or tab that touches a terminal missing from the list registers it
  again and sets its `createdAt` to that moment, in the host's database too. Until then `terminals list` shows the old
  value. So the screen read of an `orch-close --archive --dry-run` can itself move the value the next run reads.
- **The same shell under a moved value is not reproduced live** (that needs the host alone to restart). One machine's host
  log and database agree with the source: of 47 terminals the host had registered again, none was still listed within 5 s
  of its workspace; 77 it never had were.
- **What does not move it** while the host has the terminal in memory: 20 s of nothing, `terminals read`, `terminals
  attach` (started and ended), `panes new-tab`. The shell's pid and start stayed the same throughout.
- **The same id can get a new shell.** When a tab attaches to a terminal whose shell the daemon no longer has, the host
  starts a new shell under the same id, in the worktree, and logs `respawning lost session` (51 times in the same log). Seen
  live after a restart of the Mac: a setup terminal was listed under its old id with a new `createdAt` and a shell started
  in that second, under a new daemon. So neither the id nor a moved `createdAt` says which shell it is.
- **An idle shell ends with its pty:** `zsh`, `bash` and `sh` at a prompt each exited when the pty's master side closed.
- **One daemon holds one live session per id, in its records** (read in the daemon's code). So an old idle shell beside a
  newer one under its id needs a second daemon that still holds the old pty. It is not quite so of the processes: a close
  frees the id at once, while the old shell is still being ended (about 6 s at most). Harmless to the guard, since only an
  idle shell can be its match, and that one ends as its pty closes.
- **How the daemon is found:** `ps` `comm` shows only the app's binary, so it is matched on `pty-daemon.js` in the
  arguments. One ran on the machine, the parent of 33 of the 34 tty session leaders.
- **An app update can hand the terminals to a new daemon** (read in the code). The shells then keep another parent than
  the running daemon, so a moved value refuses. Inferred, not probed.

## GitHub reads (probed)

What `orch-pr-watch` rests on. Probed read-only against GitHub (`gh` 2.105) on 2026-11-20 to 2026-11-23, plus one
throwaway PR for the mergeability sequence; the raw runs are not kept in this repo. Each line says how far it was checked.

- **Branch activity gives when a head arrived** (`GET repos/<o>/<r>/activity?ref=refs/heads/<branch>`): a normal push,
  a force push and both update-branch forms (merge and rebase) each show a row whose `after` is the new head, newest
  first; a branch creation shows too, and rows survive the branch's deletion (the oldest read was 11 days). The
  GraphQL `pushedDate` is null. An update-branch merge is a plain push. **Not probed:** pushes by a bot, fork PRs, how
  long rows are kept. The tool never falls back to a commit date.
- **Checks:** `statusCheckRollup` is `null` when a repo runs no checks, so "no checks" is not
  "failing 0". Contexts page at 100 (`hasNextPage`); a red context sorted first was observed, not relied on.
  **Required checks were not probed:** `isRequired` is read as the schema documents it. A required check that never
  reported is absent from the rollup, so the tool prints `required` with nothing failing; `mss=BLOCKED` with no red
  check and no unresolved thread is the only sign.
- **Mergeability is stale on the first read after a base push.** On one PR, across three base pushes, the first read
  returned the old `MERGEABLE`, then `UNKNOWN` (about 5 s), then the new value (`CONFLICTING` at about 15 s, `MERGEABLE`
  at about 13 to 18 s). `baseRefOid` did not move with the base on any read (observed, one PR, 2026-11-22), so no rule
  may compare it with the base tip. `orch-pr-watch` trusts `MERGEABLE` only on two reads at least 15 s apart in the
  same run (`UNKNOWN` re-reads for up to 60 s, then prints `mergeable=unknown`), and `CONFLICTING` at once. Residual: a
  base push in the few seconds before the confirming read can still give a stale value; the next read catches it.
- **The rollup lists every run's context for one head, and a `needs:`-gated job has no check run until the job it needs
  ends** (read-only GraphQL on this repo's merged PRs, 2026-12-05, and on a public repository's runs, 2026-12-05/06). A superseded run (a title edit cancels
  and restarts the PR-metadata workflow) leaves two contexts of one name on the head, one of them CANCELLED, so a
  count over the raw list reads red on a green head.
  `orch-pr-watch` keeps the newest context per (app, workflow file, event, check name) by `startedAt` (a queued run, with
  no start yet, is the newest; a settled run with no start time is the oldest) and per context name by `createdAt` for a
  status. The workflow file is its `databaseId`, else its name when the id is null, so two workflow files that share a
  `name:` and a job name stay two checks; the app is `checkSuite.app.slug`, so two apps that post one check name stay
  two. Contexts of one Actions check that share a check suite (`checkSuite.id`) are the same-named jobs of one workflow
  run (two jobs that share a `name:`; a matrix leg carries its matrix values in its name, so matrix legs do not collide)
  and read as one check: any pending leg is pending, else any red leg is red. The newest-started context picks the run,
  so a superseded run (another suite) replaces the older one; a re-run attempt reuses the suite and the forge lists only
  the latest attempt's check runs. A non-Actions check keeps the newest only, because an app may post a re-run into the
  same suite (not probed). **Probed:** `CheckRun.startedAt`, `checkSuite.app.slug` (`github-actions`) and `checkSuite.workflowRun.{event,
  workflow.{databaseId, name}}` exist and carry those values; every duplicate seen on this repo was a `pr-meta` pair; same-named jobs of one workflow run are listed one context each under one `checkSuite.id`; a re-run attempt keeps its suite and the earlier attempt's check runs are no longer listed (carried-over jobs get new check runs); superseding runs of one check on this repo carry distinct suites; a superseding
  workflow run was created three seconds before the run it replaced was cancelled, and its check run started three
  seconds after; the rollup's own `state` read `FAILURE` on such a head. **Not probed:** a run cancelled before it started (the rule above is the safe reading); a check from a
  non-Actions app (no `workflowRun`: keyed on its app and name); two workflow files sharing a name; a null workflow id;
  a null `workflow` inside a run (the schema says non-null, so it is a parse failure, not a key); what the rollup lists while a
  re-run is in flight; a late leg of an older run that starts after every leg of a newer run of the same workflow and
  event (the older run's suite wins, as before); a renamed `pull_request_target` workflow file, which gets a new id and so
  errs red; and whether a superseding run's check run is listed before the run it replaces is cancelled. So a lone
  CANCELLED run with no later run reads red in the counts and the post-readiness trigger, and a read inside that few-second window costs one wake: re-read,
  then re-arm.
- **`--until green` ends on a fact about every context, not the required ones.** It needs the same deduplicated
  context set (names and states) on two reads 60 s apart with nothing pending, so the few seconds in which only one
  workflow has reported, and a late `needs:` job, never read as green; a settled red ends CHECK. `mss=BLOCKED` with no
  red check, no unresolved thread and no required review or changes request is held 300 s past the settle (a required
  check that did not report is absent from the rollup) and then ends GREEN with a note; **not probed:** other causes
  of BLOCKED that set neither field (a draft, a rule this tool does not read) hold GREEN the same 300 s. Zero contexts
  for 600 s ends NO-CHECKS. The `gh` retry wait is capped at 300 s, so at the default interval a watcher survives about
  43 minutes of outage; past the deadline a retrying watcher ends TIMEOUT, while a permanent failure or the
  allowed number of failures still ends GH-FAIL.
- **Checks refused to a token** (probed 2026-12-10 and 2026-12-11 UTC, read-only: a fine-grained token on a private
  repository, the owner's login on this repository as control). The token is refused the rollup's contexts: the core
  query exits 1 with the PR in `data`, the context nodes null and one error per node, each `FORBIDDEN` with the message
  `Resource not accessible by personal access token` and a path under `statusCheckRollup.contexts.nodes`; REST check
  runs and annotations answer 403. The rollup's own `state` and `contexts.totalCount`, the PR's merge facts,
  `actions/runs?head_sha=`, `runs/<id>/jobs?filter=latest`, `commits/<sha>/status`, `rules/branches/<b>`,
  `branches/<b>`, `apps/github-actions` and the activity and reviews reads all answer. `mergeStateStatus` read the same
  with the token as with the owner's login on five PRs (none UNSTABLE). A job's id, name and check suite are its check
  run's, and `jobs?filter=latest` over every run of a head plus its statuses count what the rollup lists, on 12 of 13
  heads of this repository with superseded runs and re-run attempts; the 13th held a check from another app. Runs
  whose `event` is `dynamic` (a review bot, dependency updates, the dependency graph) were in no rollup (9 runs on 8
  heads), so they are not read (`runsread.is_read`). `orch-pr-watch` detects the refusal structurally
  (`prwatch.checks_refused`), confirms it once, and reads Actions (`src=runs`, `runsread`), with required checks from
  the base branch's rules (`branchrules.required_checks`). The rollup's `state` read `FAILURE` on a green head beside a
  superseded cancelled run, so a FAILURE never ends the wait CHECK. **Not probed:** a head with a commit status (the
  status leg rests on the schema), a check from another app on the private repository, reusable-workflow job names,
  what the jobs read lists in a re-run's first seconds. Residual: when only `mergeStateStatus` can vouch, whether CLEAN
  excludes a pending non-required check is GitHub's documented wording, not probed.
- **A review's `commit_id` is not always the commit it was given on** (probed 2026-12-08, read-only REST and GraphQL).
  In this repo, 35 of 35 `COMMENTED` reviews followed by a force-push kept the pre-push commit. On public repositories,
  11 of 13 approvals followed by a force-push kept theirs, and 2 named a commit first pushed after the approval was
  submitted (one approval named a commit created 8 minutes after it). What moves an approval is not characterised; it is
  not limited to rebase-only pushes. So a review is of the head only when its commit is the head AND its `submitted_at`
  is after the head arrived, as `orch-pr-watch` checks (`prwatch.review_is_of_head`); the commit alone never shows it
  (`carrying-a-pr` § GitHub commands). `orch-pr-watch --until review --since <time>` adds one bound: strictly after `<time>`,
  for a reviewer re-run by a PR comment, which (not probed: taken from the issue's timeline, not from a recorded run) adds
  no `ReviewRequestedEvent`. A reviewer that edits its earlier review in place instead of submitting a new one never
  ends such a wait.
- **A squash merge given no message takes the repository's setting** (`squash_merge_commit_title`,
  `squash_merge_commit_message`). `COMMIT_MESSAGES` lists the branch's commit messages, trailers included; observed on
  two public repositories (2026-12-07): squash commits on the default branch carried 13 and 46 `Co-authored-by:` lines
  from the PR's commits, where the PR bodies had none. This repo is set to `PR_TITLE`/`PR_BODY`, and its last five
  multi-commit squashes carry the title and body only. `gh pr merge --subject`/`--body` set the message instead.
- **A reply in a review thread is a review** by the replier (`state COMMENTED`, an empty body, `commit_id` the then
  current head), so the newest review can be the author's own: the tool never shows the PR author's review as line 2.
- A review request is a `ReviewRequestedEvent` whose reviewer is a `Bot` node for an on-demand bot; its REST login
  carries a `[bot]` suffix the GraphQL login lacks, so logins are matched by prefix.
  With no review of the wanted reviewer, line 2 still names the newest matching request (`requested=` and
  `requested-by=`); a team reads as its slug (its name when it has none). When a `--reviewer` prefix matches two
  logins, the one asked last is shown, by name: pass the full login to pin one.
- `gh api` writes a multi-line hint to stderr on some reads, and a missing PR exits 1 with a `NOT_FOUND` error on
  stdout: stdout is parsed, and a failing call is classified from its exit code and stderr (below).
- **A permanent `gh` failure ends the watch at once** (`orch-pr-watch --watch`; the classifier is `prwatch.gh_json`).
  **Probed** (`gh` 2.105.0, 2026-11-24, a throwaway `GH_CONFIG_DIR`, never the logged-in config): not logged in is exit
  4 with empty stdout and a `gh auth login` hint on stderr; an invalid token is exit 1 with stderr `gh: Bad credentials
  (HTTP 401)` and, on stdout, a JSON object with `status "401"` (a one-element list on the slurped reviews call). **Not
  probed, written from `gh`'s documented behaviour:** every other class: 403 and SAML forms, missing scopes,
  `FORBIDDEN` and `INSUFFICIENT_SCOPES` GraphQL errors, REST 404 on the activity and reviews calls, and every
  rate-limit wording. A REST 404 and a GraphQL `FORBIDDEN` are "soft": a just-opened PR can answer them for a moment, so they get one confirm read (`RETRY ... confirm ...`) even on the first read; the others end the first read at once. An unmatched failure is retried, so a missed wording costs one retry, not the watch. stdout is
  read only as parsed JSON, never searched as text; the status is matched on a `gh: <message> (HTTP <code>)` stderr line, exit 4 on its own, and two fixed phrases anywhere in stderr.
- **One watcher per PR is checked, not locked.** `--watch` refuses to start over a record with a live pid and a fresh
  heartbeat, but the check and the record write are two steps: two watchers started in the same instant can both run.
  A seat arms one watcher once, so this was left open; a second one reads as `watch=` of whichever wrote last.
- **The merge queue was not probed** (the probe repo had none): the entry state, the two queue events and the `UNMERGEABLE`
  trigger are unvalidated.

## settings.json `env` (probed)

Probed in the isolated config, Claude Code 2.1.328, with a throwaway plugin hook loaded in place (`--plugin-dir`): a
variable in `settings.json`'s `env` block is seen by a Bash tool call and by a plugin PreToolUse hook (`CLAUDE_CONFIG_DIR`
was the control, present in both). That is how `ORCH_NX_LANE_SLOTS` and `ORCH_NX_LANE_TARGETS` reach `orch-nx-lane`
from a Bash call and from the wait hook. An installed (not in-place) hook was not probed separately.

## Additional directories (probed on 2.1.345)

Isolated config, `claude -p --permission-mode default`, cwd a scratch directory, target file in a sibling directory
outside it (`settings.json` restored and diffed after).

| Case | Result |
| --- | --- |
| Read outside the cwd, no setting | denied (the control) |
| Same Read, that directory in `permissions.additionalDirectories` | succeeds, no permission denial |
| Write there with the setting | denied, as is a Write inside the cwd: a headless run has no one to answer the edit prompt, so this shows nothing about the key. The key widens the working scope; it does not turn off the edit prompt |

`orch-settings-merge add-directory` writes this key; `orc-settings` offers it for the records root (setup step 4b runs that skill).

## Bash allow rules (probed on 2.1.346)

Isolated config, `claude -p --permission-mode default`, the rules passed with `--settings`, a throwaway `orch-probe` bin
that logs its own arguments, so "ran" is what the program did. A headless run denies a command that would prompt.

| Case | Result |
| --- | --- |
| `Bash(orch-probe *)`: the command with extra flags, and the bare command | allowed; `Bash(orch-probe:*)` behaves the same |
| `Bash(orch-probe plan *)`: `orch-probe apply`, `orch-probe planx` | ask; only the listed subcommand is covered |
| Another command chained after an allowed one (`&&`, `;`, `\|`, `\|\|`, a subshell, `$(...)`, backticks, `<(...)`) | asks; nothing ran. Two allowed commands chained run |
| `bash -c '<allowed command>'`, an env prefix (`FOO=1 cmd`), an absolute path to the command | ask |
| A rule on `orch-x` against the `orc-x` symlink, and the reverse | neither covers the other: both names need a rule |
| An argument holding a quoted `"${VAR}"`; output redirected to a file (`> gate.log 2>&1`, in the working folder too) | ask under the rule on default permissions. An unquoted `$HOME` and a pipe to a read-only command (`\| tail`) run. In accept-edits a quoted `"$HOME"` runs and `${HOME}` asks, so the braces decide, not the quotes, and a redirect into the working folder runs (§ Shell forms that ask) |
| `Bash(git diff *)` against `git diff --output=<path outside the working folders>` | ran, and wrote the file. With no rule the built-in read-only check refused that flag and still ran plain `git log` |
| `Bash(gh pr view *)`, `Bash(superset workspaces list *)` | allowed |

A prefix rule therefore allows every flag of its command. `orc-settings` lists no git rule, and splits a plugin command
by subcommand where a flag or subcommand runs a program or acts on another session (`lane run`, `notify send`). The
rules were probed on a headless run; an interactive prompt was not.

## Shell forms that ask (probed on 2.1.346)

Which shell forms ask even when every command in them is allowed. Isolated config, `claude -p --permission-mode
acceptEdits --permission-prompts none` (a would-prompt call is denied, and its result says so), the rules passed with
`--settings`, one Bash call per form, each call's result read from the stream-json output. Rule sets: the `plugin` and
`general` lists `orc-settings` wrote at the time (allow and ask); the same plus the probe's output folder in
`permissions.additionalDirectories`; plus `Bash(echo *)`; plus a blanket `Bash`; the first set under
`--permission-mode auto`; and, in a later run, the allow list plus the exact rule `Bash(echo EXIT=$?)`.

| Form, every command in it allowed | Result |
| --- | --- |
| A single allowed command; `a && b`, `a; b`, `a \| b`, a quoted heredoc, `"$HOME"` | run under every set |
| `$?` (`cmd; echo EXIT=$?`, `echo EXIT=$?`, `cmd > log 2>&1; echo $?`), `$(...)`, `${...}` | ask under every set short of a blanket `Bash` rule or auto mode; `Bash(echo *)` does not pass `echo EXIT=$?`. The exact rule `Bash(echo EXIT=$?)` passes that text alone: `ls; echo EXIT=$?`, `cmd > log 2>&1; echo EXIT=$?` and `echo EXIT=$? extra` still ask under it |
| `bash -c '...'`, `bash <file>`, `sh <file>`, `sh <file> > log 2>&1` | ask under every set short of a blanket `Bash` rule or auto mode |
| `cmd > log 2>&1` into the working folder | runs (on default permissions it asked: § Bash allow rules) |
| A redirect, `mkdir`, the Write tool or a read outside the working folders; `git -C <dir>`, even naming the working folder | ask; listing the folder in `permissions.additionalDirectories` lets the redirect, `mkdir` and Write there run |
| A failing allowed command (`ls <missing path>` under a blanket rule) | runs; the Bash tool's result reports `Exit code 1` with the error |
| An allowed command redirected into the working folder, failing (`orch-skill-diff --no-such-flag > log 2>&1`, alone or followed by `&& echo GATE-PASSED`), and succeeding | runs; on failure the result is `Exit code 2` (the error is in the file), on success it is empty, or the echo's line |
| `git rev-parse HEAD \| grep -Fx <sha>` | runs; on a match it prints the SHA, on a mismatch the result is empty and not an error (the tool reads grep's exit 1 as "no matches") |
| `git rev-parse HEAD \| grep -Fx <sha> && echo HEAD-MATCH` (a later run, the `plugin` and `general` allow lists alone) | runs; on a match it prints the SHA and `HEAD-MATCH`, on a mismatch the result is `Exit code 1` |

So a skill that wants a command's status redirects its output to a file as its own call and reads the Bash tool's
report; no rule but a blanket `Bash` one passes a `$?` after a command.

An ask entry outranks bypass. With `permissions.ask` holding `Bash(orch-roster me *)` and `Bash(orc-roster me *)` and
no allow rule, a `claude -p --permission-mode bypassPermissions --permission-prompts none` run (2.1.346) was denied
`orch-roster me --help` as a call that needs approval, while `ls` and `orch-roster show --help` ran; the same run with
an empty ask list ran all three. So an ask entry prompts a session that bypasses permissions, which is why
`orc-settings` writes none. With no allow rule at all, `gh pr view 1 --repo o/r`,
`gh pr list`, `gh pr checks`, `gh run view` and `gh api` each asked: Claude Code has no built-in allow for gh reads.

## gh reads and other hosts (probed on gh 2.106.1 and Claude Code 2.1.346)

Why the `general` group lists no `gh` read, and what the ask entries it wrote in version 2 rested on (a re-run now
removes them: an ask entry prompts a session that bypasses permissions too). gh was run with `GH_DEBUG=api` behind a proxy on a closed local port, an
empty `GH_CONFIG_DIR` and a dummy token, against `.invalid` hosts only, so no request left the machine; the debug
line names the host gh aimed at.

| Argument form | Host gh aimed at |
| --- | --- |
| `-R h/o/r`, `--repo=h/o/r`, `-Rh/o/r`, `-cR h/o/r` (a shorthand cluster), `-R https://h/o/r`, `-R ssh://git@h/o/r`, `-R git@h:o/r`, on every listed read | `h` |
| A PR or issue URL to `pr view`, `pr checks`, `pr diff`, `issue view`; `repo view h/o/r`, `repo view git@h:o/r`, `repo view https://h/o/r` | `h` |
| `-R o/r`, `-R h/o`, `-R h:o/r`, `-R foo@h:o/r`, `repo view git@h:o` | api.github.com |
| `-R https:h/o/r`, `-R ssh:h/o`, `-R git+ssh:h:o/r`, a run URL to `run view`, `h/o/r/pull/<n>` as a PR | none (an error) |

Every form that reached `h` has two or more `/`, or an `@`, then a `:`, then a `/` (the scp form), so the ask entries
match the argument's shape, not the flag: a flag-shaped rule (`gh * -R *`) misses `-cR` and `repo view h/o/r`. The scp
shape is matched by characters, not by the word `git@`: quoting can split that word in the text (`gi""t@h:o/r`) while
the shell still hands gh `git@h:o/r`. gh also takes the host from the git remote of the folder it runs in, which no rule
on the command text sees. `gh api` does not: in a folder whose `origin` is the scp form of an `.invalid` host, `gh api repos/o/r/pulls/1` (with or without
`--jq`) and `gh api graphql` aimed at api.github.com, and `pr view 1` there refused the unknown host; the control
`gh api --hostname h.invalid repos/o/r/pulls/1` aimed at `h.invalid` (same recipe, gh 2.106.1).

Claude Code's permissions page says a `*` "matches any text, including spaces" and that ask is checked before allow.
Slashes, `$` and quoting are not stated, so they were probed: isolated config, `claude -p --permission-mode default`,
`gh` a stub first on `PATH` that logs its arguments, each call's result read from the stream-json output (not from the
model's own account).

- First probe, the ask entries passed with `--settings` on `pr view` and `repo view`: these asked and did not run:
  `-R h/o/r`, `-cR h/o/r`, a PR URL, `-R git@h:o/r`, `repo view h/o/r`, `-R $V`, `-R ${V}`, `-R "h/o/r"`,
  `--repo=h/o/r` and `-R h\/o\/r`. These ran: `pr view 1 -R o/r`, `repo view o/r`, `pr list --author @me`, and
  `pr list -R h/o/r`, the same shape on a command with no ask entry (the positive control).
- The shipped `general` lists written to the user `settings.json`: these asked as well: `` -R `cat f` ``, `-R $(cat f)`,
  a value split by a backslash-newline, a newline before the value, `gh  pr` (two spaces), a `GH_REPO=` prefix,
  `export GH_HOST=... && gh ...`, and a jq filter holding `//`. Brace expansion was refused outright.
- An ask entry ending in `:*` is read as the legacy prefix form: with `*@*:*`, the quoted forms `gi""t@h:o/r`,
  `git\@h:o/r`, `'git'@h:o/r` and `g'i't@h:o/r` ran. With the shipped `*@*:*/*`, those four, `-R git@h:o/r`,
  `repo view git@h:o/r` and `"git"@h:"o/r"` asked. These ran: `--repo o/r`, `--repo o/r 2>/dev/null`,
  `pr list --search "review-requested:@me"`, `pr list --author @me --repo o/r`, the jq form
  `([.name, .context] | map(values) | .[0])`, and `label list -R git@h:o/r` (no ask entry: the positive control).
- An env prefix alone, the shipped lists in the user `settings.json`: `GH_HOST=h gh pr view 1`, `GH_HOST=h gh pr list`
  and `FOO=1 gh pr view 1 --repo o/r` asked, as did `GH_REPO=h/o/r gh pr view 1`. A redirect inside quotes is not
  stripped: `gh pr view 1 -R "h/o/r 2>/dev/null"` asked, while `--repo o/r 2>/dev/null` ran. `GH_HOST=h gh label list`
  under its own exact allow rule ran (the positive control: the prefix asks for want of a rule, not because it cannot
  run).

## Paradev reads in the general group (help text, CLI 2.0.16)

What the `general` group's `Bash(superset <read> *)` and `Bash(paradev <read> *)` rules let a session run with no
prompt, from each read's own `--help` on CLI 2.0.16 (the help text only: no read was probed against another host or
account).

| Read | What it returns | Flags that pick what it reads |
| --- | --- | --- |
| `workspaces list` | the account's workspaces: the cloud ones when the account has any, else this machine's | `--host <machineId or cloud>`, `--local` |
| `terminals list` | the live terminal sessions in a workspace | `--workspace`, `--host`, `--local` |
| `terminals read` | a terminal's current screen, as text | `--workspace`, `--terminal`, `--host`, `--local`, `--max-lines` |
| `panes list` | a workspace's tabs, in the main area and the right sidebar, and the split tree of panes in each | `--workspace`, `--host` |
| `snapshot` | one view of a host: every workspace, its terminals, the agent in each and its state, and the pane layout | `--host` (`cloud` with `--workspace`), `--workspace` |

Each also takes the global `--json`, `--quiet` and `--api-key <key>`: a Paradev API key (`sk_live_…`) used in place of
the OAuth login, also read from `$PARADEV_API_KEY` or `$SUPERSET_API_KEY`. So the rules reach every workspace and
terminal of the logged-in account on each of its hosts, `snapshot` all of one host at once, and with `--api-key` the
same of any account whose key the session holds; a key typed into the command lands in the transcript. No help text
names a write.

## MCP list (probed on 2.1.346)

`orch-prereqs --profile` runs `claude mcp list` to see which MCP servers are configured. Isolated config, a scratch
project whose `.mcp.json` names a stdio server that appends to a marker file: in an untrusted folder, and in a trusted
folder with the server not approved, the list showed it as pending approval and the marker stayed absent; once the
project approved it, in `.claude.json` or in the project's committed `.claude/settings.json` (`enabledMcpjsonServers`),
the list started it (marker written). A folder below that trusted project, holding its own `.mcp.json` and its own
`.claude/settings.json` approving that server, run from there: both servers showed pending approval and neither
started. The command's own help says the same, and it takes no `--strict-mcp-config`. So the list starts only servers
already approved for that folder, which a session started there starts too.

## Prompt-cache TTL (probed on 2.1.346)

What `orch-cache-ttl` rests on, from runs on Claude Code 2.1.346 (a haiku session, usage read from the transcript's
`usage.cache_creation.ephemeral_1h_input_tokens` and `ephemeral_5m_input_tokens`, a streamed message counted once per
`message.id` and `requestId`):

- `promptCacheTtl` covers the main conversation only and `subagentPromptCacheTtl` covers subagents; each key moves only
  its own bucket. With only one of them set, the other bucket kept writing 5m. Both settings need 2.1.242 or later.
- A folder's `.claude/settings.local.json` is read at session start and again mid-session: a session started on `{}`
  wrote 5m (2.1.346; not reproduced on 2.1.353, § Prompt-cache and effort facts), and after the file was edited to 1h
  its next turns wrote 1h. The turn right after the edit rewrote the whole
  prefix at 1h (a cache read of 0), a one-time cost. The same held for this plugin's own command run in a seat's
  worktree, with the seat's next three requests all 1h.
- Documented, not tested: `FORCE_PROMPT_CACHING_5M` and managed settings outrank the file, so a seat under either shows
  5m writes in `orch-cache-ttl check`; the per-bucket environment variables; a subagent's `cacheTtl` frontmatter.
- `idleCompaction` needs Claude Code 2.1.290 or later (per the Claude Code docs, not checked here; `docs/reference.md`
  says the same) and is documented to fire only for an interactive session on a 1h TTL at 200K or more context after
  about an hour idle. It was not observed to fire in a run of 71 idle minutes at 100K context, and no run showed a
  compaction, so nothing here shows whether the plugin's `PreCompact` hold stops it. The command leaves it alone unless
  asked (`--idle-compaction off`, only with `--ttl 1h`), and `orchestrator-setup` treats the sibling
  `autoCompactEnabled` as the person's call.
- Not probed: what `ENABLE_PROMPT_CACHING_1H` does when a settings file also names a TTL. Per the Claude Code docs'
  precedence (not retested) a bucket setting outranks it, so the command names it in a `note:` for an `unset` bucket
  only, when it is truthy (`1`, `true`, `yes`, `on`); and names `FORCE_PROMPT_CACHING_5M`, which the docs say overrides
  the file, for a `1h` request when it is truthy.
- The transcript layout `check` reads (`projects/<working folder, every non-alphanumeric character a dash>/<session>.jsonl`,
  with subagents under `<session>/subagents/`) was read from this version's files; a folder name past 200 characters is
  matched by its first 200, which was not observed.

## Prompt-cache and effort facts (read and probed 2026-12-18)

Numbers the skills' rules rest on, read on 2026-12-18 in the Claude API docs
(<https://platform.claude.com/docs/en/build-with-claude/prompt-caching>,
<https://platform.claude.com/docs/en/build-with-claude/effort>) and the Claude Code docs
(<https://code.claude.com/docs/en/prompt-caching>, <https://code.claude.com/docs/en/model-config>,
<https://code.claude.com/docs/en/cli-reference>, <https://code.claude.com/docs/en/env-vars>). The skills state rules
only; re-read these pages before a number here is used for a new decision.

- **Cache prices** (API caching page): a 5-minute write is 1.25x the base input price, a 1-hour write 2x, a read 0.1x;
  hits and refreshes are 0.05x on Opus 5.5 and Sonnet 5.5 and 0.025x on the Fable and Mythos 5.1 and 5.2 models. The
  extra 0.75x of a 1h write is paid on every token written at 1h, so 1h pays back per gap of 5 to 60 minutes while
  each write stays near the context's size.
- **The lifetime** is measured from the start of the request that writes or reads the entry, not the end of its
  response. A read refreshes a 5-minute entry at no cost; the page does not say so for a 1-hour entry in words.
- **The 1h case** (API caching page): prompts used less often than every 5 minutes but more often than every hour.
- **Claude Code's default TTL** (Claude Code caching page): on a Claude subscription within plan usage, the main
  conversation is requested at 1h and everything else (subagents, workflows, compaction) at 5m; on usage credits past
  the plan, an API key or a cloud provider, every bucket is 5m. Probed on 2.1.353 (subscription, no TTL setting, no TTL
  environment variable): an interactive opus session wrote main `write_5m=0` and only 1h, its subagents only 5m; a
  `claude -p --model haiku` run in a scratch folder wrote main only 1h (`write_1h=21125`). The 2.1.346 result in
  § Prompt-cache TTL (a haiku session on `{}` wrote 5m) was not reproduced; whether the version or a usage-credit state
  then explains it is not known.
- **A settings write before the launch governs the first turn** (probed 2026-12-18, Paradev CLI 2.0.20, Claude Code
  2.1.353): `orch-cache-ttl apply --ttl 5m` in a fresh worktree before `agents create` made the first session write
  main only 5m, against the subscription's 1h default.
- **A cloud provider honoured `promptCacheTtl: "1h"`** (the maintainer's probe, 2026-12-18, Claude Code 2.1.353,
  reported on the issue that asked for `cache-ttl`; not reproduced here): a poller at 15-minute gaps wrote all 6
  requests to the 5m bucket (`write_1h=0`) before `orch-cache-ttl apply --ttl 1h`; the next poll wrote the prefix to 1h
  and nothing new to 5m, and the poll 15 minutes after that read about the whole prefix and wrote only the new tail to
  1h, so the entry outlived a gap a 5m entry would not. It does not show a read refreshing a 1h entry: that read fell
  inside the first hour.
- **Effort levels** (`--effort`, Claude Code CLI reference): `low`, `medium`, `high`, `xhigh`, `max`, or `ultracode`,
  which requests `xhigh` with ultracode (dynamic workflows) turned on. `--effort` overrides the `modelSettings` and
  `effortLevel` settings for that session and does not persist. Precedence (Claude Code model config):
  `CLAUDE_CODE_EFFORT_LEVEL`, then a level picked in the session (`/effort`, the `/model` picker), then `--effort`,
  then the settings, then the model's default. A level typed after `/effort` is saved as the person's default. A
  level the model does not support falls back to the highest supported level at or below it (`xhigh` runs as `high`
  on Opus 4.6; read, not probed), so by the docs a carried level does not fail a launch on a model that lacks it.
- **Default levels disagree between the two docs:** the API effort page gives `medium` for Opus 5.5 and Haiku 5.5 and
  `high` for every other model; the Claude Code model config gives `medium` for Fable 5.2, Opus 5.5, Sonnet 5.5 and
  Haiku 5.5. The plugin never relies on a default: an absent `effort-tiers` line passes no `--effort` to a seat, and the
  orchestrator's self re-seat carries its own session's level (`CLAUDE_EFFORT`). Setting effort to
  the model's default is equivalent to omitting it (API effort page) and does not invalidate the cache (API caching
  page).
- **A mid-session effort change and the cache:** through the API it can invalidate the message blocks, and on some
  models the tool and system caches too. Through Claude Code with an API key or a subscription it keeps the cache on
  Fable 5.1 and later, Opus 5.5, Sonnet 5.5 and Haiku 5.5; on Amazon Bedrock, Google Cloud's Agent Platform, a Claude
  apps gateway, with `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS` set, or under a HIPAA configuration it works as on most
  models (Claude Code caching page).
- **`CLAUDE_EFFORT`** is set in a Bash tool subprocess and a hook command to the session's level (`low` to `max`), only
  when the model supports effort (Claude Code env vars). A subagent or teammate on the main conversation's model with
  no level of its own runs at the session's level; on another model it does not apply (Claude Code model config).
- **The Paradev `claude` preset passes `--effort` through** (probed 2026-12-18, CLI 2.0.20, Claude Code 2.1.353):
  `agents create --agent claude --model haiku --effort low` showed `Haiku 5.5 with low effort · <plan>` under the
  banner, and the session's `printenv CLAUDE_EFFORT` printed `low`. The tail showed on Haiku with a level set, where
  § Sessions and the Superset CLI saw none on Haiku and Sonnet at their default level.
- **`workspaces create` with no agent** (probed 2026-12-18, CLI 2.0.20): returned in about 2 s with `terminals: []`,
  `agents: []` and no worktree path in its JSON (`workspaces get <id> --local --json` has `worktreePath`); a second
  create on the same branch returned `alreadyExists: true` with the existing id and its original name, and still
  started no session.

## Auto-compact setting location (read from the bundle, not observed)

Read from the Claude Code 2.1.330 bundle and its public settings docs; no session was run to watch compaction. `/config`'s
Auto-compact toggle writes `autoCompactEnabled` to the user `settings.json`. The reader walks the settings sources from
highest to lowest precedence and takes the first that sets the key. Only when none does is the global config
(`$CLAUDE_CONFIG_DIR/.claude.json` when that variable is set, else `~/.claude.json`) read, as a legacy fallback. So the
settings files win and a legacy value never overrides one; `config.autocompact_enabled` encodes the same order for the
hook; it no longer reads a stray `~/.claude/.claude.json` when `CLAUDE_CONFIG_DIR` is unset. `orch-settings-merge plan set-autocompact` follows it: it prints `no change` and a `where:` line when the legacy file
already holds the value and the user `settings.json` sets none, and writes `settings.json` otherwise. Re-read the bundle
after a major Claude Code upgrade: the fallback is a legacy path and may be dropped. Observed on 2.1.340 in headless
child sessions: a project-layer `autoCompactEnabled: true` and a user-layer one (a scratch config dir with the key in
its `settings.json` and `false` in its legacy `.claude.json`) each gave auto-compaction where the legacy `false` alone
gave none (3 and 2 compactions against 0).

## PreCompact hold (probed on 2.1.340)

What the auto-compact hold relies on. Each row is Claude Code 2.1.340 in headless child sessions (n=1 per row unless
stated), with the run that shows the opposite beside it.

- A `PreCompact` hook registered for the matcher `auto` that exits 2 (stderr line), or prints `{"decision":"block"}`,
  stops proactive auto-compaction and the turn finishes (0 compactions; an allowing hook: 2). Only the `auto`
  registration runs for an automatic compaction, so a manual `/compact` is unaffected (1 manual compaction in the
  same session).
- `PreCompact` `auto` fires before every model call once the context is past the compaction threshold (four calls for
  a three-tool turn, six for five), so the hold's hook must be cheap: it is `sh` with no python.
- The threshold route is logged as `autocompact: routing through reactive`, and both block forms are honoured on it.
- **The API-rejection route honours the block, in both forms.** With a real 200k window (`claude-haiku-4-5`; the
  `haiku` alias had a 380k window), eight to twelve Reads of about 25k tokens each ended with the API's 400 `prompt is
  too long: 200318 tokens > 200000 maximum`, then `Reactive compact blocked by PreCompact hook`, `Reactive compact
  skipped`, and the result `Prompt is too long` with 0 `compact_boundary`. Run for the JSON form and for the shipped
  exit-2 form; the same shape unheld compacted (1 `compact_boundary`). The binary also holds a string saying a reactive
  compaction runs despite a block; no run reached it.
- **A subagent's compaction fires `PreCompact` too**, with a string `agent_id` and the parent's `session_id`; a main
  session's stdin has no `agent_id` key. `gate.sh block` therefore never holds a call whose stdin has a string
  `agent_id`.
- Not observed: idle (cache-expiry) compaction and precomputed compaction. Two interactive runs each (haiku, the
  settings `idleCompaction` and `precomputeCompactionEnabled` on, about 7.5 minutes idle past a 5-minute cache
  lifetime) showed no such compaction, and the unheld control compacted at its turns, so the harness could see one.
  Whether either needs a one-hour cache, a larger context or a server flag is unknown, and so is whether a block stops
  them. The proactive and reactive routes, which a session on a held window meets, are observed.
- Where a message renders: a `SessionStart` `systemMessage` shows on `startup` and `clear`, not on `resume`; a
  `PreCompact` block's `systemMessage` never shows. Interactively a blocked compaction shows only a transient
  `Running PreCompact hooks…` and the status line `auto-compact next`. So the hold is announced by the context-seam
  notice that starts it (a `PostToolUse` message, which renders), not by the block.
- A `SessionStart` hook is awaited before the session's first prompt's hooks run (a 3-second hook, headless and
  interactive), and one killed by its `timeout` loses its output, even output already printed.

Recipe for the reactive row: a throwaway plugin registering only the `PreCompact` `auto` entry of `hooks/hooks.json`
(`sh gate.sh block`); a first call that marks the session and writes `seam/<session id>.soft` in its data dir; then
the Reads above, under `claude -p ... --model claude-haiku-4-5 --settings '{"autoCompactEnabled":true}'
--output-format stream-json --verbose --debug-file <file>`, counting `compact_boundary` in the output.

## Heavy MCP servers off in a seat (probed on Claude Code 2.1.355, 2026-12-22)

What `orch-seat-mcp` rests on. Probed in interactive sessions on a pty with an isolated config dir; the stand-in
servers were small local ones, one declared in a repo's `.mcp.json` and one as a project entry in the config.

- **`deniedMcpServers` by name in the worktree's `.claude/settings.local.json` keeps a server from starting** (both
  kinds: a `.mcp.json` server and a project entry). Entries of the form `{"serverName": name}`. In a worktree's local
  file, `disabledMcpjsonServers` and `disabledMcpServers` did not stop the server (it connected), so they are not what
  this uses.
- **Taken off the list in a running idle session, a denied server starts within 9 s** (both kinds), with no restart.
  Claude Code re-reads the settings file before a turn.
- **A model can take a server off the list and call its tool in the same turn**: its tools were found and the call
  succeeded 48 s into the turn (haiku, `.mcp.json` server).
- **The docs disagree about the file.** The settings reference names managed, user and `--settings` as the places for
  this key; the MCP page says any settings file. The local file worked on this version; if a later version ignores it,
  seats start every server, as without the line. `orch-seat-mcp show` reads the file, not the session, so it cannot see
  that: a seat that finds a listed server's tools present has been given it by the version.
- **Not probed:** a connector or plugin server's name (the line accepts any name; setup says so), and a server
  switched off for the project in `/mcp`, which cannot be turned on from the file.

## Status line (probed)

Probed in the isolated config, Claude Code 2.1.330 (macOS), with a status-line script that logged its own environment
and the payload on every render. These are the facts the open-questions footer rests on.

- **The script's PATH has no plugin `bin/`, and `CLAUDE_PLUGIN_*` is not set.** `CLAUDE_CONFIG_DIR` and
  `CLAUDE_CODE_SESSION_ID` are set; `CLAUDE_PROJECT_DIR` is set for the script and unset in the Bash tool. The
  working directory is the session's, so the snippet reaches the plugin through `installed_plugins.json`'s
  `installPath` and runs `python3 -I -c`: a plain `-c` imports from the current directory, and a repo file named like
  a standard module (`json.py`) was executed by the status line when it did.
- **A non-zero exit, or no output, blanks the whole status line.** A second printed line is a second row. The
  snippet therefore can never change the script's exit status, and prints nothing rather than a partial line.
- **No render while idle** unless the setting has a `refreshInterval` (27 seconds without one). A footer stamp can be
  old for that reason alone, so the "footer seen" window is hours, not seconds.
- **The payload's `session_id` equals `CLAUDE_CODE_SESSION_ID` in the Bash tool** for the same session: 0 of 20
  renders differed. `/clear` changes both together (the cleared orchestrator boots again and records the new id);
  `--resume` keeps the id. Not probed: `--continue`, `--fork-session`, an app restart, auto-compaction.
- **`payload.cwd` and `workspace.current_dir` follow the Bash tool's `cd`;** `workspace.project_dir` does not. The
  footer therefore keys "here" on the session id only, never on a directory. A pane whose session no address names
  (a plain session, a seat) prints nothing at all, so the segment is an orchestrator's own pane's alone.
- **`session_name` is null at first, then an AI title;** it equals the session's name only after a rename, so it is
  never a key.
- **A key binds a skill.** In the `Chat` context, `command:<plugin>:<skill>` and the bare `command:<skill>` both bound
  for `alt+` keys (`alt+j`, `alt+k` probed); the binding runs the skill as a prompt and passes no argument, and fires
  in the pane that has focus. A restart loaded the file (a live reload is unprobed). F-keys are unclassified: the
  terminal tool did not deliver them. A skill with `disable-model-invocation: true` was absent from the model's skill
  listing (self-reported, with a control).
- **The footer's text is plain, with no escape bytes.** The host already writes every status-line row in its own grey
  (`ESC[38;5;246m`), so an extra "dim" would only fight it, and a reset in the middle of a row would end the host's grey.
- **A marketplace install is a commit-keyed copy** whose `installPath` changes on update; `--plugin-dir` records no
  `installPath`, so the footer shows nothing in a `--plugin-dir` session. The snippet also reads only a `user`-scope
  entry: a project- or local-scope install shows nothing either.

## Waits and wakes (probed)

Probed with scratch sessions (Claude Code 2.1.332, `claude-sonnet-5-5`, launched with `--permission-mode acceptEdits
--dangerously-skip-permissions`). Each fact is marked observed (runs) or read (a tool description).

- A harness background task woke an idle session when it finished, in every run: a `run_in_background` Bash call
  (after 60 s, 6 min and 25 min), a Monitor (on its event, and on its expiry), a background subagent (observed, 10
  runs). Not covered: a session that is gone, or one whose turn is open on a prompt or a form.
- A job started with `&` or `nohup` inside a foreground Bash call never woke its session (observed, 2 runs, each with
  a typed-message control that started a turn). Its screen reads exactly like an idle one.
- A Monitor call returns at once and never holds a turn open; it expires at its timeout, default 5 minutes, at most
  30 (read; the expiry wake observed at 1 minute).
- A foreground Bash call is clamped at 600 s: a larger `timeout` is accepted silently, and at 600 s the command is
  moved to the background, not killed (observed).
- A foreground Bash call that begins with `sleep` is refused before it runs (observed in a seat's session); one that
  begins `date; sleep N` was not.
- A session waiting on its own task shows it on screen: the done line ends "· 1 shell still running" (or "1 monitor
  still running") and the footer reads "· 1 shell · ↓ to manage" (observed).
- Probed on Claude Code 2.1.337 (the bullets above are from 2.1.332): a background Bash call and a Monitor stopped with `TaskStop` left no child process (`ps` empty on the next call,
  controls shown before the stop), and neither sent an exit notification that started a turn in the next 8 minutes
  (observed once each; a task that exits on its own does notify, above).

## Archiving and the sidebar (probed and read)

Superset CLI 2.0.9 and Superset.app 2.0.9, Claude Code 2.1.333.

- A session that runs `superset workspaces archive <its own id>` from inside its workspace is ended by it (observed, 1
  run, the call chained after `cd /tmp`): the archive completes (the workspace leaves `workspaces list`, its folder is
  removed), the call returns "Exit code 1" with no JSON, nothing chained after it runs, and the session's process is
  gone. Claude Code asked for permission first ("Dangerous rmdir operation on working directory or its ancestor") for
  the chained `rmdir` of the empty branch-prefix parent, and blocks such a prompt by itself after about two minutes.
- An archive keeps the archived workspace's tag row and leaves an empty branch-prefix parent folder under the
  project's worktrees folder (observed). `workspaces update <id> --local --clear-tags` works on an archived workspace
  (observed), though `workspaces get` on it errors "not found" and `list --tag` hides it.
- Read in the app's code, not seen: a sidebar tag folder is derived from the tags of workspaces that are not archived;
  a folder ever collapsed, renamed or recoloured becomes a stored row, which only the app's own delete removes. The CLI
  has no folder command.
- **CLI 2.0.19 changed the host archive (read in `--help`, 2026-12-17).** `workspaces archive --help`: "On a host
  nothing on disk changes: the workspace leaves the sidebar, and the host deletes it 15 days later, keeping its branch
  and saving uncommitted changes (not gitignored files) to refs/paradev/archived/<workspace-id>". `workspaces delete` is
  now its own command: "the project's teardown runs, then the worktree folder is removed with any uncommitted changes,
  and the workspace cannot be restored. Its branch stays." Observed on 2.0.19 by close-outs: after `archived:` the
  folder was still on disk and in `git worktree list`, and a live seat session in the workspace ran on for minutes,
  out of reach of `orch-close --terminal` ("Workspace not found on host"). `orch-close --archive` therefore refuses a live
  terminal or chat session while `online` and reports the folder it leaves (`paradev-adapter`'s `references/archive.md`).
  The first bullet's "its folder is removed" is the 2.0.9 behaviour.
- **Chat sessions (CLI 2.0.19, read from the host's source in the app bundle, 2026-12-18; not seen on a populated
  listing).** `superset sessions list --workspace <id> --local --json` lists a workspace's chat sessions, each with a
  `sessionId`, a `live` boolean and the `terminalId` it runs on; it starts and messages nothing. `live` means "in the
  host's live registry", so a chat whose agent died stays `live` until it is closed. The host orders rows newest update
  first, includes closed ones, cuts the list at `--limit` (1-200, read in `--help`; the command has no paging) and only
  then drops rows of an unknown harness, so a cut page can hide older rows and can come back shorter than the limit:
  `orch-close` asks for 200 and prints a `note:` when it gets that many, and a workspace past 200 chat sessions with
  rows of an unknown harness among the newest can hide an older live one from it unnoticed (a known limit). The close
  a refusal offers, `superset sessions close --workspace <id> --local --session <id> --json`, is the form `sessions
  close --help` gives. A host with no chat runtime
  answers "chat sessions are not available on this host", which `orch-close` reads as no chats. Closing a pane, or a
  terminal, ends the chat sessions the host lists on that terminal (a row with no `terminalId` counts as on the terminal
  of its own id): `orch-close` prints a `note:` for each before such a close, and refuses none.
- **What the archive's worktree check reads (git 2.54, probed 2026-12-18 by `test_worktree_work`'s planted repos).**
  `git status --porcelain`
  reads clean with `status.showUntrackedFiles=no`, with a submodule's `ignore=all`, and for a file marked skip-worktree or
  assume-unchanged that differs from the index; `--untracked-files=normal --ignore-submodules=none` outrank the config,
  and `git update-index` applies one of `--no-skip-worktree` and `--no-assume-unchanged` per call, so the check clears
  both on a copy of the index in two calls. Commits on a detached HEAD that no ref holds are lost with the folder. Not
  read: a mode change under `core.fileMode=false`, commits reachable only from the HEAD reflog, and work inside a
  submodule. The list and its reasons: `lib/worktreework.py`.

## Session workspaces (probed on CLI 2.0.20, 2026-12-18)

`superset workspaces create --local --session` makes "a project-less session (a managed scratch folder) on a host,
outside every project" (its `--help`). Probed with throwaway workspaces on CLI 2.0.20 and Claude Code 2.1.353; how the
adapter uses one: `paradev-adapter`'s `references/create.md` (§ A seat that needs no repository: a session workspace).

- **`--tag` is refused on a session create:** `Error: --tag requires --project`, with the hint "Sessions are
  project-less scratch folders with no git branch semantics" (exit 1). Created without `--tag`, a later `superset
  workspaces update <id> --local --tag <domain>` exits 0 and the tag shows in `workspaces list` and `list --tag`.
- **The listing entry:** `type: "session"`, `projectId: null`, `branch: "main"`, `projectName: "session"`, a
  `worktreePath` under the host's sessions folder and `worktreeExists`. The create's own JSON has no path. Other
  entries on the same host read `type: "worktree"` or `"local"`, each with a `projectId`.
- **The folder name is cut, and suffixed when taken:** `--name` values of 30 to 33 characters gave folders named by
  their first 25 characters, and two later creates whose names shared those 25 got `-2` and `-3` appended. The
  workspace's own name is kept whole. Read the folder from `worktreePath`; never build it from the name.
- **The folder is a repository of its own:** `.git` is a folder inside it (not a linked worktree's `.git` file), with
  one commit, `Initial commit`, whose tree is the empty tree, on `main`, with no remote, and a clean status. A commit
  made there lives only in that folder, which is why `orch-close --archive` reads a session folder's whole
  repository (`lib/worktreework.py`, `session_held`).
- **The archive leaves the folder on disk** (`workspaces archive` exit 0, the id in `deleted`, the folder and its
  `.git` still there afterwards), as for a project workspace. When the host deletes a session folder was not probed.
- **A session started by the create** (`--agent claude --model haiku --prompt ...`) ran its prompt with no
  folder-trust question first; its banner showed the folder as the working directory, and its footer `⎇ main`.
- **A session started later on the tagged workspace** (`superset agents create --workspace <id> --local --agent claude
  --model haiku --prompt ...`, the order `create.md` gives) behaved the same: it returned a `sessionId`, ran its prompt
  with no folder-trust question, and the user-level plugins' commands ran there. Its `orch-mark --dir <records> --from
  <seat>` printed `registered:` against a roster row with `workspace=` and `worktree=` and no `branch=`, and
  `orch-check-in` read that seat with `local=` the folder's first commit.

## The question tool's multi-select answer (documented and probed)

What the pick-list rule in `orch-questions` and the question-form hook's mapping rest on. Read from Claude Code's Agent
SDK documentation ("Handle approvals and user input", `https://code.claude.com/docs/en/agent-sdk/user-input.md`, read
2026-12-04), then probed on Claude Code 2.1.337 (§ The question tool's hooks).

- **Documented:** for a multi-select question the answer the app hands back is an array of labels, or the labels joined
  with `", "` in one string. A free-text "Other" answer is the user's own text as the value.
- **Probed:** the tool result's answer is one string. Two labels ticked and text typed came back as `"Apple, Plum,
  kiwi"`: the labels in option order, then the typed text. A question left unanswered on a submitted form has no key.
- **Observed on a real form, not probed (2026-12):** a pick list submitted with nothing ticked also has no key. So
  within a submitted form an unticked pick list and one the person skipped past look the same; a form dismissed
  before submit fires no `PostToolUse` at all (§ The question tool's hooks).
- **Not probed, so not relied on:** whether the labels follow the option order or the order they were ticked in, and
  what a pick list answered with typed text alone returns.
- **So the mapping is built to be exact whatever the shape:** `orch-questions` refuses a `multiSelect: true` question
  whose label contains a comma or an edge space, the answer is split on `,`, each part that is an exact label is
  recorded as a pick and any remainder goes in `notes`. A reply with no label (no key, a blank string, an empty list
  or text alone) is an answer with no pick only when the form shows it was reached (`orchestrator` § Surfacing a
  decision holds the rule). The hook files a form's pick list as the form holds it; a pick list with a comma in any
  label (`add` refuses one, the tool does not) cannot be split back reliably, so the hook records nothing for a reply
  with text and the question stays open with a by-hand line.

## The question tool's hooks (probed)

What the core's question-form hook and the paradev preset's mark hook rest on. Probed on Claude Code 2.1.337
(macOS), interactive, with a throwaway plugin loaded with `--plugin-dir` in a scratch terminal; the raw captures are
not kept in this repo.

- **The events fire from a plugin.** `PreToolUse`, `PermissionRequest` and `PostToolUse` hooks with the matcher
  `AskUserQuestion` in a plugin's `hooks.json` (exec form, `${CLAUDE_PLUGIN_ROOT}`) all run for the question tool.
  `PermissionRequest` runs after `PreToolUse` and before the form is drawn.
- **The input:** `tool_input` is `{questions: [{question, header, options: [{label, description}], multiSelect}]}`.
  `PostToolUse` carries the same object in `tool_input` and `tool_response`, with `answers: {<question text>:
  <string>}` and `annotations: {}` added. The answers are keyed by question text, so the hook binds a reply to the
  question it filed through the call's `tool_use_id`, never by matching the text.
- **The answer strings:** a picked label is the label (`"Red"`); text typed on a single-select is the text itself; a
  pick list with two labels ticked and text typed is `"Apple, Plum, kiwi"` (the labels in option order, then the
  text); a question left unanswered on a submitted form has no key.
- **No `PostToolUse` without an answer.** A form dismissed with Esc fires no `PostToolUse`, no `PostToolUseFailure`
  and no `Stop` (the turn is interrupted). The form's "Chat about this" choice fires no `PostToolUse` or
  `PostToolUseFailure`; the model is told the user wants to clarify, and `Stop` fires. So a question filed before the
  form stays open on disk in both cases, which is what the footer and the sidebar mark should show.
- **The form waits for `PreToolUse`.** With a `PreToolUse` hook sleeping 6 s the screen read "running PreToolUse hook
  · 7s" and the form was drawn only after the hook ended. A question the hook files is on disk before the form shows.
- **`additionalContext` reaches the model** from both `PreToolUse` and `PostToolUse` (the model quoted both).
- **A detached child outlives the hook.** A child started in a new session with its stdio on `/dev/null` kept running
  after the hook returned, and the hook did not wait for it.
- **The status line is hidden while the form is up.** The footer rows were not on screen under the form and came back
  after the reply, so the asking pane's own footer cannot count a question while its form is up; the other orchestrators'
  footers and the sidebar mark do.
- **The hook's environment** carries `CLAUDE_CODE_SESSION_ID`, `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA` and, in a
  Superset terminal, `SUPERSET_WORKSPACE_ID` and `SUPERSET_TERMINAL_ID`; its working directory is the session's.
  `superset` is on its `PATH`; no plugin's `bin/` is (§ Nx wait hook). `CLAUDE_CONFIG_DIR` is not exported when it is
  unset.

## The prose-ask check hook (Stop; what it relies on)

The core's `prose_ask.py` runs at `Stop`, calls a Haiku child process on a nominated turn and may print one
`systemMessage`. What it relies on, on Claude Code 2.1.337 (the payload fields from the session-state hook's probe,
§ Hook inputs for the session-state hook):

- **The `Stop` payload** carries `session_id`, `hook_event_name`, `last_assistant_message` (the final text of the
  turn) and, on a second `Stop` of one turn after another hook continued it, `stop_hook_active: true`. A subagent's
  payload carries `agent_id`; the hook ignores it.
- **The output is one `{"systemMessage": ...}` line on an ASK verdict, else nothing.** It never prints
  `additionalContext` or `decision`; its failure exits 0 and prints nothing.
- **The child process:** `claude -p --model haiku --tools "" --no-session-persistence --disable-slash-commands
  --output-format json --setting-sources "" --settings '{"disableAllHooks":true}' --strict-mcp-config` with the
  prompt on stdin. The alias `haiku` resolves to the current Haiku. The binary is `CLAUDE_CODE_EXECPATH`, else
  `claude` on `PATH`. `--bare` is unusable (it never reads the OAuth login). With `disableAllHooks` and no setting
  sources the child ran 0 hooks of a counter plugin; without the settings it ran 3 and saw `ORCH_PROSE_ASK_JUDGE`.
- **Timeouts:** the judge's 10 seconds sit inside the hook's 20 (`hooks.json`).
- **The wait is visible (probed, interactive):** a Stop hook that sleeps 5 s shows "(running Stop hook · Ns)" and a spinner under the reply, and its `systemMessage` renders when it returns. Not measured: whether a prompt typed during the hook is held.
- **Two `Stop` hooks in one plugin run in parallel:** the check and the session-state hook do not wait for each other,
  so the check reads `prompt_at` (set at the prompt, not at `Stop`) rather than anything the `Stop` event writes.
  Not validated for a turn that began with no prompt, where the session-state hook moves `prompt_at` at that Stop.
- **A question file's name keeps its creation stamp across every move** (§ The question tool's hooks), so "a
  question was filed" is read from names in all four folders, including a form answered inside the turn.
- **Not validated:** a run through a real session's Stop (the judge was run through its module and the hook through
  a fake `claude`; the hook itself was run once against the real binary, see the PR); that `CLAUDE_CODE_EXECPATH` is
  in a hook's environment (the hook falls back to `claude` on `PATH`); whether a message typed mid-turn fires `UserPromptSubmit` and moves `prompt_at`; whether a prompt typed
  during the hook is held.

## The sidebar's question mark and the app's attention dot (read)

Superset.app 2.0.14, CLI 2.0.14, Claude Code 2.1.337. Read in the app's bundled code, not seen, except where marked.

- The `? ` in front of an orchestrator's row is part of the workspace name, written by `orch-workspace-mark`. The app
  draws no question glyph on a sidebar row: a row's lead is a creating or working spinner, a status dot, a pull
  request icon, or a grey idle dot. The app's own question components (`QuestionForm`, `MessageCircleQuestionMark`)
  render in its chat pane, not on a sidebar row.
- The app's own attention signal is a pulsing yellow dot with the tooltip "Needs input". It shows while the last hook
  event of the terminal's agent maps to `PermissionRequest` (the host maps `PermissionRequest`, `Elicitation`,
  `Notification` and `PreToolUse`, plus other harnesses' names, to it). `Stop` turns the dot green ("Ready for
  review") until the terminal is seen, then idle. The events reach the app through the hook script it installs in the
  user's Claude settings, which forwards `Notification` only for elicitation dialogs.
- **The name `[orc] <domain>` and `? [orc] <domain>` round-trip exactly** (probed on Paradev CLI 2.0.16, 2026-12-10, on
  a scratch workspace that was then archived: `superset workspaces update <id> --local --name '[orc] probe' --json` echoed
  `[orc] probe`, `workspaces list --local --json` returned it, and the same for `? [orc] probe` and back). How the label
  looks in a narrow sidebar panel, and where it sorts inside the tag folder, is unverified: the owner's look.
- **The seat mark `💬 ` (U+1F4AC and a space) round-trips byte for byte** (probed on Paradev CLI 2.0.16, 2026-12-11, on
  a scratch workspace that was then archived; the names built and passed by `python3` + `subprocess`, never typed in
  a shell): `workspaces update <id> --local --name <name> --json` echoed, and `workspaces list --local --json`
  returned, the exact UTF-8 bytes sent for `💬 probe`, `💬 ? probe`, `? 💬 probe`, and `probe` after the strip. How
  the glyph renders in the sidebar is unverified: the owner's look.
- The question tool fires `PermissionRequest` (probed, § The question tool's hooks), so the host's mapping sees it
  while a form is up; the dot itself was not watched. A session that ends its turn after recording a question on disk
  shows ready-for-review, then idle, never "Needs input", and no CLI command sets the dot. The plugin relies on the
  `? ` and the footer only.

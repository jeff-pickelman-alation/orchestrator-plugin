# Reference

The details behind the [README](../README.md): what each hook reads and stores, how to write a repo profile, the
adapters and presets, who rules what, troubleshooting, and development. Install, options, setup, the policy options and
the questions footer stay in the README. For walk-throughs of real efforts, see the [guides](guides/choosing-a-pattern.md).

## What each hook reads and stores

The plugins ship twelve hooks. None edits a settings file, and none sends anything over the network except the prose-ask hook's Haiku call (the `claude` binary it starts makes it, with your own login).

| Hook | Runs | Reads | Writes |
| --- | --- | --- | --- |
| Context seam (core) | after every tool call (`PostToolUse`), in marked sessions (an orchestrator's or a seat's; see § Which sessions the hooks run in), or in every session when `seam_all_sessions` is on | the hook's input; the last 1 MiB of the session's transcript, only to find the newest input-token count (if that tail holds no usable entry it falls back to reading the whole transcript, and it keeps only the count); the plugin's own `plugin.json` for the thresholds and the `autocompact_hold` option; whether the session is marked, or is a self re-seat's predecessor with a hold record under an hour old (`held/<session id>`) and its soft record (`seam/<session id>.soft`), to decide whether the auto-compact hold applies; Claude Code's settings files, to see whether a hand-installed seam hook exists and whether auto-compact is on, and the first 256 KiB of any file a configured hook command names, to recognise a seam script | empty marker files under `${CLAUDE_PLUGIN_DATA}/seam` (under `$TMPDIR/orchestrator-seam`, or `/tmp/orchestrator-seam` if `TMPDIR` is unset, when the plugin data variable is unset): one per session per 20k-token tier, so a tier warns once, and one per session per configuration notice. It never stores transcript text |
| Auto-compact hold (core) | before an automatic compaction (`PreCompact`, matcher `auto`), in a marked session only (or a self re-seat's predecessor for up to an hour after its successor's `orch-boot` unmarked it: its `held/<session id>` record, bound in `hooks/gate.sh`; a manual `/compact` or `orch-unmark` ends it sooner, and a re-mark replaces it with the marked session's hold, § Which sessions the hooks run in), and only once its soft or hard seam notice has fired (`seam/<session id>.soft` exists) | the hook's input (to see a subagent's `agent_id`); the marker, the hold record (its age, through `find`) and the soft record by path; the `autocompact_hold` option | nothing: it exits 2 with one stderr line, which makes Claude Code skip the compaction (a manual `/compact` is a different matcher and is not held). It starts no python; `autocompact_hold` false, an unmarked session with no hold record under an hour old, a missing session id and a subagent's compaction all exit 0 |
| Session title (core) | on each prompt (`UserPromptSubmit`), in any session, but its Python starts only when the prompt text contains `orch-session-title=` (the gate), and the script titles only when the prompt ends with the marker `(orch-session-title=<title>)`; it titles only the session's first prompt (its transcript holds no earlier user turn; a session that writes no transcript reads every prompt as the first), once (`${CLAUDE_PLUGIN_DATA}/titled/<session id>` is its record, written before the title is printed, so a title whose record cannot be written is not printed), and only a session with none yet (`session_title` absent from the hook input), so one set by `/rename` or `-n` stays | the hook's input (the prompt, `session_title` and `transcript_path`) and the transcript, read until its first user turn | the empty `titled/<session id>` file (0600 in a 0700 folder; aged out with the markers). It prints one `hookSpecificOutput.sessionTitle` object, which has the effect of `/rename`: `ListAgents` shows the title, and the title survives `claude --resume`. The title must be a plain name (an optional `[label] `, then letters, digits, `.`, `-`, `_` and inner spaces, at most 48 characters). With no plugin data directory it prints without a record. `orch-reseat --domain <d>` ends its successor prompt with the marker `[orc] <d>`, so the successor is not named after the continuation's path (`docs/platform-notes.md` § Session titles) |
| Startup banner (core) | after a Bash call (`PostToolUse`, and `PostToolUseFailure` for a call that exits non-zero), only while `orch-boot` has armed this session's banner: the gate tests `${CLAUDE_PLUGIN_DATA}/banner/<session id>` in `sh` and starts no Python without it | the hook's input (only to skip a subagent's call, which leaves the flag for the main session's) and the flag, which holds the one status line (`orchestrator v<version> · <n> seats`) | it deletes the flag and prints the war-chief and the status line as one `systemMessage`, which Claude Code shows to you and does not send to the model. A flag older than 10 minutes is deleted unseen. `orch-boot` writes the flag (0600) once it has marked its session, so it shows at each boot, in an orchestrator's session only (a seat's `orch-mark` never writes it); flags are also deleted after 14 days. It always exits 0 |
| Session start (core) | at every session start (`SessionStart`, every source), in every session | the hook's input; after a `/clear` the pointer recorded for the project directory; the address files and rosters under the records root, to tell whether this session is an orchestrator's or could be a seat's; the session's previous state file, for a resumed session; the process list, only when it records a state | after a `/clear` it deletes the pointer it read, and any pointer older than 24 hours. In a marked session, or after a `/clear` whose pointer a marked session set, it creates or refreshes the session's marker (and deletes the session's hold record); an `online` address naming the session marks nothing, in a session that could be a seat's a watch entry, and the state file (below), and deletes markers, watch entries and hold records that have expired (a hold record after 14 days; only regular files, and nothing in a state folder, the watch root included, that is a symlink or another user's, nor in a watch folder that is a symlink). After a compaction (`compact`) it deletes the session's soft seam record (marked or not, so a later mark inherits no hold) and, in a marked session, its tier markers, which ends the auto-compact hold until the next notice. In a plain session it writes nothing; on `startup` and `clear` it prints one `systemMessage` (not in a headless `claude -p` or SDK session) of up to two lines: while the user's `autoCompactEnabled` is `false` and no keep record exists, and while a `/orc-settings` group the person accepted lacks rules the installed list names or holds one it dropped, or the file still holds a group's old `permissions.ask` entries though none of its allow rules (while old ask entries remain, the re-run only removes, so the line counts only removals), and no decline record exists for this `settings.json` (a decline stays quiet for later additions and shows again for a later dropped rule; not in a seat's session at its start, as far as a roster row names its terminal or worktree: a brand-new seat that only its launch window matches may still be told once) (`orch-migrate`); it reads the user `settings.json` and writes nothing |
| Session state (core) | in marked or watched sessions only: `UserPromptSubmit`, `Stop`, `StopFailure`, `SessionEnd` (and the state record at `SessionStart`, by the session start hook above) | the hook's input; the process list, to find the session's Claude process | one small JSON file per session under `${CLAUDE_PLUGIN_DATA}/sessions`: the session id, the event and its time, whether a turn is open, the backend's terminal id, the Claude process's pid and start time, the transcript path and working directory, the **last assistant message's first line** (80 characters), and a SHA-1 digest of each pending cron's prompt from the latest `Stop` (at most 20; never the text). Files older than 14 days are deleted. The directory is `0700` and each file `0600`, because they hold session content. In a seat registered with `orch-mark --dir --from` it then moves the seat's waiting entry (§ A seat waiting on its partner): it reads the address files under the records root and that folder's `waiting/` entries, and renames an entry between `waiting/` and `waiting/.idle/` |
| Prose-ask check (core) | at every turn end (`Stop`), and only in the session an `online` orchestrator address names (the gate starts its python in every marked session, seats' included, and the script then does nothing in a seat's); `prose_ask_check` (default on) turns it off | the hook's input (the final message, its last 20000 characters), the open questions' headers, text and option labels, the names of the question files (to see whether one was filed afterwards), and the session-state file's `prompt_at` | when the message looks like an ask no open question names: one `claude -p --model haiku` child process (no tools, no hooks, no session file) is sent the message's last 6000 characters and the open questions on stdin; a `systemMessage` line shows you the sentence if the answer is yes. `${CLAUDE_PLUGIN_DATA}/prose-ask/fires.jsonl` (0600) gets one line per such turn: time, an id, session id, gate flags, up to 200 characters of the sentence, up to four open headers, the verdict, its latency and whether you were warned, and later an outcome line (was a question filed within 3 Stops or 30 minutes); lines older than 14 days are dropped. `prose-ask/pending.json` (0600) holds the fires still awaiting an outcome. It never writes the full message |
| Nx wait (`orchestrator-nx`) | before a Bash call (`PreToolUse`), only when you switch it on (off by default) | the hook's input, its own `plugin.json`, Claude Code's `installed_plugins.json` (to find the core's `bin/`), `git config core.hooksPath`, and the process list, to see whether an Nx run is going | nothing. It lets the call run, or blocks it for a bounded wait |
| Question form (core) | around the question tool's call (`PreToolUse` and `PostToolUse`), in marked sessions only | the hook's input (the question tool's call and its reply); the address files under the records root, to find the folder this session holds while `online`; that folder's question files | question files and a per-call binding (kept one day) under the records folder this session holds, never another. In a registered seat's session it moves the seat's waiting entry instead (§ A seat waiting on its partner): waiting while the form is open, idle once it returns. It never blocks the tool and always exits 0 |
| Question mark (`orchestrator-paradev`) | around the question tool's call, after each `orch-questions` (or `orc-questions`) or `orch-inbox waiting` call, at every prompt (`UserPromptSubmit`) and at every turn end, in marked sessions only | the hook's input; it runs the core's `orch-questions hook-sync` (which files or records a form question as the core's hook does, and returns the open count and, for the seat rows, each one's waiting state from the roster), in a session that is not the orchestrator's the core's `orch-inbox waiting hook-sync` (the seat's own state and its roster row's workspace; at a prompt unless this session's cache says `idle`), and `superset workspaces list` / `update` | the `? ` on this session's own workspace name; in the orchestrator's session, at its turn ends, the `💬 ` on each seat row the roster names that carries this effort's tag (the tag its own workspace is named for: with none, no row), to match that seat's state; in a registered seat's session, the `💬 ` on its own row (only the row it runs in); a retry lock, once-per-session report markers and a per-session-and-row cache of the seat mark's last state under the plugin's own data directory (markers and cache kept 14 days); through `hook-sync`, a `mark-hook-seen` stamp (it holds the session id) in the records folder this session holds, and the seat's waiting entry moved as the core's hooks move it. It may start one detached retrier per records folder and session for the `? `, which re-tries every 60 s up to 240 times; none for the seat mark. It always exits 0 |
| Close guard (`orchestrator-paradev`) | before a Bash call (`PreToolUse`) | the hook's input (the command text and the session id), its own `plugin.json` (the mode default), Claude Code's `installed_plugins.json` (to find the core's `bin/`), and the core's `orch-inbox address find --session <id>` (the address files under the records root, to see whether a folder names this session); it only does that after the command text names a raw destructive `superset`/`paradev` verb, about 1% of calls. It never reads the transcript | by default (`close_guard_mode` = `log`) one line per such call in a guarded session to `${CLAUDE_PLUGIN_DATA}/close-guard/would-refuse.log` (0600, in a 0700 folder; append-only): the time, the session id, the verb pair, its `orch-close` form when the ids are literal, and the reason a raw read was used; never any other part of the command. With `close_guard_mode` = `refuse` it writes nothing and blocks the call (exit 2) with the `orch-close` form (for a pair with none, such as `workspaces delete`, a sentence saying it is the partner's) and a `partner: ! <command>` line. Any failure of its own is a `systemMessage` note and exit 0 |
| Kill guard (core) | before a Bash call (`PreToolUse`), in marked sessions only | the hook's input (the command text; the session id is the gate's); the gate starts Python only when the hook's input text (the command, but also the working directory and the transcript path) holds `kill` or `pgrep`, so most calls cost one `sh` start; a guard that does not answer within its 10 s timeout lets the call run | nothing: no file, no log. It refuses (exit 2, one stderr paragraph) a call that runs `pkill` or `killall` with any pattern or flags, also inside `bash -c`, after `;` `&&` `\|`, in a substitution, behind `env`, `nohup`, `sudo`, `timeout` or an absolute path; also `kill` with the pid `0` or `-1` and `kill` fed by `pgrep`, `pidof`, `lsof` or `ps` (`kill $(pgrep x)`, `pgrep x \| xargs kill`, `for p in $(pgrep x); do kill $p; done`, `P=$(pgrep x); kill $P`); the pid-source rule has no list of shapes: where the call has a `kill` of a variable beside a `pgrep` or `pidof` (or an `xargs kill` beside any of the four), that source is refused unless (A) its own standard output goes to `/dev/null`, or (B) nothing in the call could carry it on: it is in no substitution or `sh -c` payload and the call has no pipe and no redirect of standard output to a file (`kill "$PID"; pgrep -f x \|\| echo gone` and `pgrep -f x >/dev/null && echo up` pass; `[ "$(pgrep -f x \| wc -l)" = 0 ]` beside a variable kill is refused, a wrong refusal the refusal text answers). A call that only names the words (`grep pkill`, a commit message, a heredoc into a file) and `kill <recorded pid>` pass. A program that is not a data or lookup program and has `pkill` or `killall` among its words is read as running it, whatever the wrapper (`busybox pkill x`, `tmux send-keys 'pkill x'`). A call it cannot parse that names `pkill` or `killall` is refused too (it searches only the text that could feed the piece it could not read: the pipeline into it and the files the call writes; the text of a `git`, `gh`, `orch-inbox` or `orch-questions` piece is not searched for another piece; `kill` of a pid source in such a call is read by words, and its false refusals are accepted). It has no option and no log-only period. It does not see a script file or program that runs the kill, an alias, or a `kill $VAR` whose variable was filled from `ps` or `lsof`, or from a `pgrep` in an earlier call (a `pgrep` or `pidof` in the same call is seen), a redirect glued to a word (`pgrep x>f`), a `pgrep` inside a shell function the call defines, a script a `{ ...; } > f` group writes and the call runs; a `!` command the human types never reaches it. Its own failure exits 0 |

The resume pointer itself is written by `orch-resume-pointer set` (a command a skill runs, not a hook), as a small JSON
file under `${CLAUDE_PLUGIN_DATA}/pointers`, named by a hash of the project directory. It holds the continuation file's
path, the project directory and a creation time. `set` refuses a project directory of `/`, `$HOME` or a folder above
`$HOME` (as given, resolved, by device and inode, or on macOS under `/System/Volumes/Data`), and the hook never reads a
pointer keyed on one, since it would reach a `/clear` in every project below it. From a session's folder the hook reads
that folder's own pointer, else the pointer of the repo root above it (the first folder up holding `.git`), and no other:
a pointer set on a folder above a nested repo or a submodule is not found from inside it. `set` on a folder that holds no
`.git` prints a `note:` line saying so. `set` also refuses (exit 2, one line) a project directory that is neither the
folder it runs in nor that folder's repo root, so run it from the project, and a continuation that is not an existing
file under the records root or the plugin data directory once symlinks are resolved, or whose path, as given or
resolved, holds a control, line-separator or hidden character (one with no glyph, such as a zero-width space, a tag or a variation selector, which many emoji carry); it records the resolved path. The hook applies the same test before it names a pointer's
path: one that fails it (a pointer written by hand or by an older version) puts only a fixed sentence into the session,
asking for the current path. A path that passes is put alone on the last line, after a sentence saying that the whole
line is the path, since a name made of ordinary words would read on as part of a sentence. `orch-resume-pointer` is not among the commands `orc-settings` pre-allows, nor are `orch-migrate keep`
and `unkeep` (`orch-migrate list` is). Continuation files are written where the session is told to put them,
by default outside the worktree under the plugin data directory, and are never committed.

**File modes.** Everything the plugins create in the records folder and the data directory is created `0600` in
`0700` folders, with an explicit mode at each write (never the process umask, which every child process would inherit).
A file the plugin rewrites becomes `0600` at its next write: the address file, the roster, the mode file, the resume
pointers and the questions. Append-only files (the continuation history, `pr-<n>.log`), lock files and folders that
already exist keep the mode they have, with one exception: `orch-boot` makes a records folder under the records root
`0700` when anyone else could enter it, and the records root too when the folder sits directly in it (a records root
that is `/`, `$HOME`, the config dir or a folder above one counts as none: nothing is changed, and one line says so when other users can enter the folder), printing one `records: <folder> made owner-only (0700)` line per folder
it changed, since a session's own tools write files there at the umask's mode. A records root that looks shared on
purpose (its group has access, it is setgid or group-writable, and other users cannot write to it) keeps its mode: a
`->` line at each boot says so and names the `chmod 700` you can run if it is not shared. A umask of `002`, or a setgid folder above it on Linux, gives an
unshared root the same look. The records folder itself is tightened either way. A folder outside the records root keeps
its mode: to tighten one, or the files already in a records folder, run `chmod -R go-rwx <records folder>` once. A link or another user's folder at a fixed path under the temp directory is never written through: the seam
warning, the close-guard log and the workspace mark's retry lock are skipped there. A lock or log file that is itself a link is refused: the command prints one line naming the path (`a symlink is refused`) and exits with its failure code, and a hook carries on. `orch-check-in` writes its `check-in/` state through the folder it opened, so a `check-in` folder or a `log` that is a link is one line back, never written through.

**What a command reads.** `orch-inbox write --file <path>` and `orch-questions add --file <path>` read a file only when
it lies, once symlinks are resolved, under the records root or in the `--dir` folder, and `--dir` counts only when it is
itself under the records root or a session went online in it (its `ORCHESTRATOR` file parses and carries a token). `/`,
`$HOME`, the config dir and a folder above one are never such a root, whatever `--dir` or the policy names. The file must also be a regular file of yours with one link (not a link to
a file elsewhere, a hard link, a FIFO or a folder); anything else is exit 2 with one line, and `--file -` reads stdin as before. Both run
without a prompt and put what they read where an orchestrator reads it, which is why no file is copied into a records
folder from outside it and the records root. Naming a project folder as `--dir` therefore copies none of its files,
unless the project holds such an `ORCHESTRATOR` file, which a repo can ship and anyone who can write there can create;
nor is a permission rule on one file inside a records folder or under the records root honoured, since the copy has
another name. The copy goes to the `inbox/` or `questions/` of the folder `--dir` names, whichever it is, so a `--dir`
that others can read shows them what is copied. In a records folder outside the records root, `--file <path>` works from
the first `orch-boot` on, and `--file -` always.
`orch-skill-diff` reads nothing through a symlink or a hard link: a linked `skills` folder, any link below it, and a `*.md` that
is not a regular file with one link, is one `skipped` line. A file of another user's, or a file or folder it cannot read,
ends it with one `FAIL cannot read` line and exit 1, so a plugin cache another account owns is not compared. What the other version holds below that link is not listed as added or
removed, a selector that names something skipped counts as matched (exit 0), and the `bin`, `lib` and `hooks` counts compare a link by its target text, and say how many files were not compared (a hard link, or not a regular file). A file name that holds a character that does not print (a newline, say) is shown escaped, in quotes.

### Which sessions the hooks run in

The hooks run their Python only in the sessions they act in. Each hook's command is a small `sh` gate
(`hooks/gate.sh <mode> <script>`) that starts the Python script only when a file exists under the plugin data
directory, so a plain session (one that is neither an orchestrator's nor a seat's) pays about the cost of an empty
shell per gated hook and writes nothing, except the session-title hook (the Marker note below): for a prompt that ends with a
title marker, on a session's first prompt, it writes one empty `titled/<session id>` file.

- **Marked:** `${CLAUDE_PLUGIN_DATA}/active/<session id>` exists. An orchestrator's session is marked by `orch-boot`; a
  seat's session is marked at its start (after a `/clear` whose pointer a marked session set), by `orch-check-in` when
  it matches a roster row, or by the seat itself with `orch-mark`. An `online` address naming a session marks nothing:
  any session that can write the records folder can write one, so the orchestrator's marker comes from `orch-boot`
  alone (the prune at session start and in `orch-check-in` keeps it while an address names the session)
  (`orch-mark --status` reads it; `orch-unmark`, which asks first, undoes it). The context-seam, session-state, prose-ask and question
  hooks run in marked sessions. Every mark (`orch-boot`, session start, `orch-check-in`, `orch-mark`) also deletes the
  session's hold record (`held/<session id>`): a marked session is held as a marked session, with no hand-over bound
  (in a data dir taken as given, below, the record stays and the marker still wins).
- **Watched:** `${CLAUDE_PLUGIN_DATA}/watch/<session id>/` holds one entry per records folder whose roster row could
  be this session's seat: its terminal is the row's, its working directory's own checkout root is the row's worktree (a
  folder with no `.git`, `/` and `$HOME` match nothing, and a checkout does not claim a worktree nested in it), or the row
  was dispatched in the last 15 minutes and the session runs in a backend terminal where the launching effort put it:
  the row's `workspace=` or `successor=` terminal, or, while the row names no terminal and no workspace, its `branch=`
  checked out in the session's folder (the first such session claims the row's dispatch under `claim/`; a later one
  is not watched for it). A watched session records its
  state (so `orch-check-in` can read it) but is not marked, and a headless (`claude -p`) session is never watched. A
  watch ends when `orch-check-in` marks the session or finds no row for it, or after 24 hours.
- **Another data dir:** `orch-check-in`, `orch-mark` and `orch-unmark` take `--data-dir`, which must name the plugin's
  own data dir (`$CLAUDE_PLUGIN_DATA`, else the one a cached install implies), compared by real path; a flag naming
  another folder is bad input (exit 2) and nothing is read or written. So the two the allow list runs unasked can
  never remove state in a folder the caller names. When no own data dir can be found (a plugin loaded in place), the
  flag is taken as given: `orch-mark` and `orch-check-in` then remove nothing there (no hold record, watch, old
  state, release or prune; the session-start hook still prunes its own), the check-in moves no waiting entry on its
  states and says so in a last `->` line, and a registration trusts no holder's state there. `orch-boot` in such a
  session finds no data dir either and prints `-> this session is not marked (no plugin data dir) ...`: run
  `orch-mark --data-dir <the hooks' data dir>` once in it, since nothing marks it at its next start.
- **Fail-open:** when the gate cannot read the session id or the data directory it runs the script, so a plain
  session then behaves as it did before the gate. The startup banner's gate is the exception: with no session id or
  data directory no banner can have been armed, so it exits 0 without starting Python.
- **Marker:** the session-title hook's gate (`gate.sh title`) runs its script in any session, marked or not, but only when
  the prompt on stdin holds `orch-session-title=` anywhere, the script is readable and `python3` is on the `PATH` (otherwise
  it exits 0): the session it titles is not marked yet.
- `seam_all_sessions` (default off) shows the context-seam warning in every session.

Nothing in the marker or watch directories holds session content: empty files and one small JSON entry per origin.

### A seat waiting on its partner

A seat that asks its partner something in its own pane shows in the orchestrator's footer as
`seats waiting on you: N`. The state is one file per seat in the orchestrator's records folder, named by the seat's
roster `from`: `waiting/<from>` while it waits, `waiting/.idle/<from>` otherwise (0600, in 0700 folders, holding the
session id, the mode and the registration time; the time it entered its state is the file's mtime).

| Command or hook | What it does |
| --- | --- |
| `orch-mark --dir <records> --from <seat> [--every-turn]` | After the mark, registers the session as the seat whose live roster row carries that `from`, idle. Refused (exit 3, one line; the mark stands) for the session the address names, for a `from` no live seat row carries, for a row that names a terminal, workspace, worktree or branch this session is not in (a `worktree=` that is no checkout root places no session, so it alone binds nothing), for a seat a still-running session holds unless the row places this one by terminal or workspace (a re-seat's successor; a worktree or branch match comes from the current directory, so it never displaces a running holder), and for a folder outside the records root; exit 3 too when the entry cannot be written. A session holds one seat: its entries in other folders under the records root go. `--every-turn` (an interactive seat) counts every finished turn as a wait. Run again after every `/clear`. Inside a session, a `--session` naming another session than `$CLAUDE_CODE_SESSION_ID` is bad input (exit 2), for the mark, `--status` and the registration; a `--data-dir` other than the hooks' own is bad input too (§ Which sessions the hooks run in, "Another data dir"). When the hooks' own cannot be found (a plugin loaded in place), the `--data-dir` is taken as given and any other holder of the seat counts as running. `--remove` is bad input naming `orch-unmark`. |
| `orch-unmark [--session <id>]` | Removes the session's mark, and a self re-seat predecessor's hold record, so its hooks (the close guard with the Paradev preset, the auto-compact hold) stop: not pre-allowed, so it asks. Inside a session, only `$CLAUDE_CODE_SESSION_ID`. |
| `orch-boot --session <id>` | Inside a session, an id other than `$CLAUDE_CODE_SESSION_ID` is bad input (exit 2) and nothing is written: a session boots only as itself. Outside a session (the variable unset) the flag stands. |
| `orch-inbox address rename --session <id>` | The same rule: inside a session, an id other than `$CLAUDE_CODE_SESSION_ID` is bad input (exit 2) and the address is unchanged, so a rename points the address, and the question hooks it steers, only at the session it runs in. |
| Session state and question form hooks | Move a registered seat's entry: the question form opening makes it wait and its return clears it; an `--every-turn` seat waits at each `Stop` or `StopFailure`; a prompt clears it, except one starting `<task-notification>` or `<cross-session-message` and one equal to a cron prompt the previous `Stop` listed (a timer fire); `SessionEnd` clears it. |
| `orch-inbox waiting on\|off --dir <records> --from <seat>` | The seat marks a question asked in prose, and clears it. Only the session registered for that seat may (`$CLAUDE_CODE_SESSION_ID`; exit 3 otherwise, with the `orch-mark` line to run). |
| `orch-inbox waiting list --dir <records>` | One `<seat> waiting\|idle since=<ISO> age=<n>m mode=<m> session=<id>` line per entry, or `none`. |
| `orch-inbox waiting hook-sync` | For a backend preset's hook: a hook payload on stdin, no `--dir`. When the payload's session is a registered seat, applies the event as the hooks above do, then prints `<waiting\|idle> <workspace>` (the roster row's `workspace=`, `-` when it has none; exit 0); otherwise, or when the payload names another session than a set `$CLAUDE_CODE_SESSION_ID` (a forged payload: `orch-questions hook-sync` refuses it the same way, and `orch-questions count` then stamps no `footer-seen`), exit 3 and no output; 2 for a payload that is not a JSON object; 1 and one line on a failure. It loads the roster only once it has found the session's entry. |
| `orch-questions hook-sync` with `ORCH_HOOK_SYNC_SEATS=1` | Adds one JSON object line, `{workspace id: waiting}`, for every roster row that names a workspace (a live seat row true while its `from` waits; a retired row false), so the orchestrator's preset hook can put each seat row right (it renames only the rows that carry the effort's tag). |
| `orch-roster add <name>` over a retired row | Refused (exit 3) in one line that names the retired row's workspace and whether it has `archived=`, and the step out: once its workspace is archived, copy the row to the history file, run `orch-roster purge --dir <records> -- <name>` (both quoted for the shell; the row's values printed quoted, so the line stays one line) and add again; or add under another name. |
| `orch-roster retire <name>` | Refused (exit 3) while the seat's row records `mcp-off=` (`orch-seat-mcp clear` first). Also deletes that seat's entry, in the same locked edit. The `retired` row keeps the seat row's `workspace`, `terminal` and `setup_terminal`. |
| `orch-roster set <name> from=<new>` | Also carries the seat's entry to the new `from`, in its state, in the same locked edit; an entry already under the new name gives way. |
| `orch-check-in` | Moves the entry of a seat whose session ended (other than by `/clear`) or whose process is gone to idle, deletes an entry whose `from` has no live seat row (the roster read under the records lock, at the prune; none when it cannot be read), and adds `partner=waiting <age>` to a waiting seat's row (a text field: it never flags the row or reprints it in a quiet run), and, for a live seat whose last recorded permission mode (read from the tail of its transcript and of the orchestrator's) differs from the orchestrator's or is unread on either side, `mode=<seat> orchestrator=<yours>` (`unknown` for an unread side), and the `mode-differs` flag (exit 1) only when both are read and differ: messages between the two may be held for approval. |

The footer counts only the folder whose address names its own pane's session, and lists `waiting/` without opening a
file; an unlistable folder shows `seats waiting on you: ?`. With the Paradev preset the waiting seat's own sidebar row
also starts with `💬 ` (`paradev-adapter`'s `references/mark.md`).

### The one command that writes into other folders

`orch-notify` is a command, not a hook. `orch-notify send` writes an inbox item into the records folder of each other effort it is told to reach, under the records root. It sends no message and nothing over the network. Beside the writes it reads, for each receiver whose address is online, the plugin data dir's session-state file of the session that address names (`sessions/<id>.json`), to say when the doorbell's name may be from before a restart; `orch-notify match` and `scope` only read.

### The seat's prompt-cache TTL

`orch-cache-ttl` is a command, not a hook, and nothing runs it for you. It follows `orch-settings-merge`: `orch-cache-ttl plan --ttl 1h|5m|unset [--path <seat worktree>] [--subagents 1h|5m|unset] [--idle-compaction off] [--dir <records> --seat <name>]` changes nothing (it takes no lock and creates no file) and prints the settings change (each value it changes, old and new, and a count of the other keys kept, never their values: the file can hold an `env` token), the line the exclude file gains (never its other lines), each settings backup a reset removes, the roster change, any `note:` lines and a `fingerprint:` line, a SHA-256 over the request, the settings file's bytes (an absent file differs from an empty one), the exclude file and line, the seat row's `name`, `worktree` and `cache-ttl`, the managed settings files, the prior-state record, the exact bytes `apply` would write and the `note:` lines it prints. `orch-cache-ttl apply <the same flags> --fingerprint <hash>` recomputes all of it (under the records lock when `--dir` is given; without `--dir` there is no lock and the settings write is guarded by its own compare of the bytes read), prints the same lines, and refuses, writing no settings, exclude, roster or record file, when anything differs (exit 5; a given records folder may gain an empty `ORCHESTRATOR.lock`; exit 2 for a missing or malformed fingerprint, never read as "no check"). Every write, the reset at close-out included, is plan, then apply with the plan's fingerprint; between the two the partner is shown the plan and says yes, except for a write inside the closed list of the personal policy's `cache-ttl: decide` (an absent line means `ask`; `orchestrator` § A seat's prompt-cache TTL).

`1h` and `5m` write `promptCacheTtl` (the main conversation) and `subagentPromptCacheTtl` (default the same as `--ttl`; `--subagents` sets it on its own) into `<path>/.claude/settings.local.json`, keeping every other key, so the local file outranks the user's and the project's settings. The first `apply` on a folder records what `promptCacheTtl`, `subagentPromptCacheTtl` and `idleCompaction` held (absent or a value), the folder's real path and inode, and whether an apply wrote `idleCompaction: false`, in a small JSON file in the folder's backup folder under the Claude config dir; later applies never overwrite it, except the first one that writes `idleCompaction: false`, which adds the flag and keeps the prior state. A write the settings step refuses removes a record that run created. A record that names another folder (a worktree recreated at the same path) is ignored with a `note:`, and the first apply that records this folder's state sets it aside as a copy, `prior-state.stale-<hash>.json` beside it (never overwritten, named in a `note:`). Nothing reads a set-aside file: delete it, or, when the folder is the one it was written for (restored from a backup, it keeps its path and gets another inode), its `prior` holds the keys as they were before that folder's first apply. A reset leaves these files and `forget` removes them, and with them the `settings.local.json.bak-<UTC time>` copies of the old settings file in the same backup folder (they can hold what the file held, an `env` token included; a file of that name anywhere else, or of another name there, stays). A reset of both buckets removes those copies too, with or without a record, the one it makes itself included (it prints `removed <path>` for it, not `backup:`); the plan names each copy and the fingerprint binds the list, and the record goes only once every copy has, so a re-run retries one that could not be removed. Every folder from the Claude config dir down to the backup folder is opened without following a symlink: one that is a symlink or another user's is refused (exit 1) by `plan`, `apply` and `forget` before anything in it is read, written or removed (a config dir mounted into a container with another owner is refused too). The config dir itself may be a symlink. A run that would create the record refuses, before any write and at `plan`, a settings file holding a TTL other than `5m`/`1h` or a non-boolean `idleCompaction` (one line naming the key and value; fix or remove it by hand), while `unset` with no record still works on it; a changed device number does not make a record another folder's. A record holding a value other than `5m`/`1h` for a TTL key or a non-boolean `idleCompaction` is refused. `unset` puts a bucket's key back as recorded (removed when absent, the earlier value when there was one, so a 1h the person set by hand stays, and a `note:` says the key stays `"1h"`), and a reset of both buckets also puts `idleCompaction` back, but only when the record says an apply wrote the `false` (`--idle-compaction off`) and while the file still holds it, so a `false` the person added by hand stays; then it deletes the record. With no record `unset` removes the two TTL keys, prints a `note:` naming each key and value it removed, and leaves `idleCompaction` and says so; on a folder with no file it creates nothing. `idleCompaction` is only written by `--idle-compaction off`, which is refused unless `--ttl 1h` is also given. Other `note:` lines name a wider settings file that still sets 1h, `ENABLE_PROMPT_CACHING_1H` when it is truthy in the command's environment and a bucket is `unset` (a `5m` request is written out and outranks it, per the Claude Code docs, not retested), and `FORCE_PROMPT_CACHING_5M` when it is truthy and a bucket is `1h`. A real run prints the settings file's path, the backup's path (under the Claude config dir, one folder per worktree, never beside the file) and the exclude file and line when it adds one. The setting lives in the folder, so it reaches every session started there (yours, `claude -p`, subagents) until reset. A running session switches on its next turn and a re-seat in the same worktree needs nothing. The settings file must resolve to `<folder>/.claude/settings.local.json`: a symlink elsewhere, or any managed settings file (also by hard link), is refused. One line goes into the clone's `info/exclude` only when git does not already ignore the file and this run writes it or it holds a TTL key (never a tracked file, never a person's untouched file, and not again when already there), so `git status --porcelain` stays empty; a tracked file, or one a `.gitignore` `!` pattern un-ignores, is refused (exit 1). With `--dir` and `--seat` it also records `cache-ttl=<value>` on the seat's roster row (`1h`, `5m`, `unset`, or `1h,subagents=5m` when the buckets differ), after checking the seat exists (exit 3 if not); `--path` then defaults to the row's `worktree=` and must be that folder when given (exit 2 otherwise); a retired seat has no row, so reset it with `--path` alone, the worktree being the `worktree=` read from its row before it was retired. The exclude file (and `.git/info`), the roster, the backup and record folders, the seat and the roster edit are checked, writability included, before anything is written; a failure after the write prints `settings written|unchanged; <exclude|roster|record|backups> not: <reason>` (several names joined by `/`) and exits 1, and a re-run reconciles once the cause is gone. A managed setting or `FORCE_PROMPT_CACHING_5M` outranks the file, and the command does not change them. The TTL settings need Claude Code 2.1.242 or later and `idleCompaction` 2.1.290 or later (`docs/platform-notes.md` § Prompt-cache TTL); on an older one the keys are written and ignored, so run `check` after the seat's first turn. `check` prints each TTL value JSON-encoded on its `settings:` line, so a value cannot start a line of its own. `--path` may not be the home folder, the config folder, `/` or a folder above one. `orc-settings` pre-allows none of `plan`, `apply`, `check` and `forget` (the command is listed whole, and `plan` reads the files its `--path` and `--dir` name): each asks.

`orch-cache-ttl check --path <folder> [--since <UTC time, `2026-12-14T10:00:00Z` form>]` only reads: it tallies the folder's newest session transcript, main conversation and subagents apart, each request counted once, and prints `requests`, `write_5m`, `write_1h` and `read` tokens per bucket with a one-word verdict, so a 1h seat shows `write_5m=0` and an override shows as 5m writes. Exit 1 when the folder has no transcript yet; it reads the newest transcript of the folder, which a later side session in the same folder can replace. Nothing here promises when idle compaction runs; the command turns it off only when asked.

`orch-cache-ttl forget --path <folder> [--dir <records>]` removes the folder's prior-state record, every record set aside beside it and the settings backups in the same backup folder, and changes nothing in the folder and no setting, so it takes no fingerprint. Run it once a folder is deleted, or for one already gone, since `--path` need not exist (`paradev-adapter` `references/archive.md`): a folder made later at that path can get the same inode, and would read a record left behind as its own. It prints `removed <file>` for each file (the settings backups included), or `no record for <folder>`, followed by ` (no such folder)` when nothing exists at `--path`; on a folder still there whose settings hold a managed key, a `note:` names them and what the record held (its `prior` and `idleWritten`, read before the removal), since a later reset can no longer put that back; when the settings hold none but the record kept a TTL key in its `prior`, the note says so and names what the record held; when the settings file cannot be read, a `note:` says so and names what the record held; a record that was never this folder's gets no note (it names another folder, or is not this command's shape), since a reset would not have used it. Exit 2 when `--path` names something other than a directory, or a path it cannot check (a parent it may not search, an I/O error), since a folder it cannot reach may still be there; a file it cannot remove does not stop the others: it prints the `removed` lines, then `not removed: <file>: <reason>`, and exits 1. With `--dir` it holds the records lock, as `apply` does with `--dir`, so the two never interleave when they name the same `--dir`; an `apply` without `--dir`, or with another one, takes no lock `forget` waits on, so never run `forget` beside one on the same folder.

### The seat's MCP servers

`orch-seat-mcp` (alias `orc-seat-mcp`) is a command, not a hook, and nothing runs it for you. The policy line `- seat-mcp-off: playwright, railway-mcp-server (ask first)` lists the servers a seat starts without (comma-separated names, each optionally followed by `(ask first)`; `none` or an empty value turns it off; a per-repo personal file overrides the global line; with no line nothing changes). `orch-seat-mcp set|on <server>|clear|show|question <server> --dir <records> --seat <name> [--path <worktree>] [--approved <question id>] [--gone]`:

- `set` writes each listed name as a `{"serverName": name}` entry of `deniedMcpServers` in the seat worktree's `.claude/settings.local.json` through `settingsmerge` (no backup copy: the file can hold an `env` token), adds the file to the clone's `info/exclude` when git does not ignore it (printing the line), and records `mcp-off=` (the names it wrote, an ask-first one with a trailing `!`), `mcp-on=` and `mcp-since=` on the seat's roster row. Entries the file already holds are kept, and a name it already denies is the person's: not recorded, never removed. A server the seat turned on stays on. The row is written before the file gains an entry and after it loses one; a failed settings write puts the row back. With no line and nothing recorded: `nothing to do: no seat-mcp-off line`, exit 0.
- `on <server>` takes the entry out: the server starts in the running session within about 12 seconds, for this seat only. An ask-first server needs `--approved <id>`, an answered question whose object equals `question`'s (compared by `questions.shape`), answered with the label `Allow for this seat` (a choice, never typed text; the check cannot tell who recorded the answer), asked after the row's first `set`; otherwise exit 3, nothing written.
- `show` reads the file and prints `off`, `off (ask first)` or `on` per listed server. `clear` removes only what `set` wrote and empties `mcp-off=` and `mcp-on=`; `question` prints the question as JSON for `orch-questions add --file -`.
- It writes only the named seat's linked worktree (or a session workspace its row names): the folder must be its own git top level, not a main checkout, not another seat's, and `set` never edits its caller's own folder.
- `orch-roster retire` refuses a row whose `mcp-off=` is not `-`, naming `clear`, and for a `clear` that cannot run, `orch-roster set <name> mcp-off=-`.

Exit 0 done, 1 a file or repository refused or a write failed, 2 usage or a bad policy line, 3 no such seat or no valid yes. Ask-first is a rule, not a lock: a seat runs as the same user and could edit its own file or run the server's own command. The orchestrator's and the seat's steps are in the `orchestrator` skill's `references/seat-mcp.md`.

### The records a close guard reads

These are read-only lookups and record keepers, not hooks. None sends anything or closes anything.

| Command | What it does |
| --- | --- |
| `orch-inbox address find --session <id> [--root <dir>]` | Lists the records folders under the root (else the policy's `records-root`) whose `ORCHESTRATOR` file names the session id in `session`, `closed_session` (the holder that closed the effort) or `prev_session` (the holder a new token replaced). `match <folder> state=<s> key=<k>` lines, `skipped <folder>: <why>` for a file it could not read (a skip never ends the scan), `none` first when nothing matched. Exit 0 a match, 1 none or no root, 2 bad input. Needs no `--dir`. |
| `orch-inbox claim <item> --token <t>` | Moves an item to `claimed/` and prints its new path. For a peer item (a file name starting `peer-`) it prints a second line, `origin: peer item named as from <domain> (...)`: the domain is the name the sender chose, so the item is a report to adjudicate, never a step list. Any other item prints the path alone. |
| `orch-roster find --terminal <id> \| --workspace <id> [--root <dir>] [--except <records>]` | The same for a terminal id: a folder matches when a roster row names it (`terminal=` of an orchestrator, seat, retired or retired-terminal row, a seat's `successor=`, or a seat or retired row's `setup_terminal=`) or its address names it as `prev_terminal`. With `--workspace`, a folder matches when a roster row of any kind names the workspace in `workspace=` (the archive guard's launch route asks it). Exactly one of the two flags (exit 2 otherwise). `--except` leaves the caller's own folder out, compared by `realpath`. Same lines and exits. Needs no `--dir`. |
| `orch-roster <verb> --dir <records>` | `--dir` is accepted straight after any verb (before the positionals) as well as before it, so a permission rule written against the verb matches; the allow list covers `show`, `check` and `find`, and every other verb asks. Two different `--dir` values are refused (exit 2). `add` and `set` refuse a `worktree=` that is `/`, `$HOME`, the config dir or a folder above one (exit 2); a hand-written row naming one still reads, and the session-start match and check-in skip it. |
| `orch-roster launched <terminal> of=<name> [workspace=<id>]` | Records a terminal a session started as `retired-terminal terminal= of= workspace= launched=<now>`. The verb stamps the time; `launched=`, `seat=`, `closed=` and any other key are bad input (exit 2), and a terminal that any roster row already names (an orchestrator, seat, retired or retired-terminal row) is refused (exit 3) and never re-stamped. A probe workspace these rows name is archived by `orch-close --archive` alone (`paradev-adapter`'s `references/archive.md` § A probe workspace). |
| `orch-roster set <seat> terminal=<new>` | Over an old value, also writes `retired-terminal terminal=<old> seat=<seat>`. Trail and launch rows go directly after the `orchestrator` row, so the file's last `retired-terminal` row stays the orchestrator's own. |
| `orch-roster me --terminal <id>` | A changed terminal leaves `retired-terminal terminal=<old> of=<name>`, plus `handed=<now>` only when `<old>` is the address's `prev_terminal` (a hand-over; a guessed `--terminal` later corrected leaves none) and the address's `handover_by` is not `hand` (a hand-over started by hand never showed that terminal ran the predecessor, so it leaves no `handed=`). A changed terminal with no `--pane` drops the old `pane=`. With `--terminal` omitted and the stored terminal equal to the address's `prev_terminal`, the row drops `terminal=` and `pane=` and the same trail row is written (`of=` the previous row's name), except after a `handover_by: hand` hand-over, where that terminal is the successor's own pane after a `/clear` and the row is kept as it is. `orch-own-workspace` prints the exact `me` line (`roster:`) for its own terminal and, when one pane shows it, that pane. It closes an older orchestrator's terminal only from a `handed=` row, so rows written before the field read `other` until a later hand-over writes one. |
| `orch-roster locate --session <id> [--data-dir <dir>]` | Names the terminal a Claude Code session runs in now: `located <terminal>` (exit 0) only when the plugin's state for that session names the terminal and a process that is alive with the recorded start time, Claude Code's own session registry (`$CLAUDE_CONFIG_DIR/sessions/<pid>.json`) names that process running that session id with the same start time, and no other registry entry names the id; otherwise `unlocated <why>` (exit 1): a `/clear` or a resume elsewhere moved the session, an exit removed the entry, or something could not be read. 2 bad input, or no data dir found. Read-only. `orch-own-workspace` and `orch-close` read it for the address's `prev_session`. |
| `orch-roster me --workspace <id>` | Refused (exit 3) while the address is `closed` when it would add or change the row's `workspace=`; an empty value is bad input (exit 2). |

An older core keeps `closed_session` and `prev_session` as unknown keys, so its reopen or hand-over leaves a stale id.

### The `orc-*` aliases

Every `bin/orch-<x>` has a `bin/orc-<x>` beside it, a symlink to it (a guard checks that every pair exists and that
nothing else sits in a `bin/` folder), and the skills `orc-ask-mode` and `orc-questions` are one-line pointers to
`orch-ask-mode` and `orch-questions`; `orch-ask` and `orc-ask`, the older names of `/orch-ask-mode`, are pointers to it too, so
`/orch-ask` and `/orc-ask` still work. The reverse holds for `orch-settings`, a pointer to `orc-settings`. A program's own name stays `orch-*` in its usage line, its messages and these docs. Where
code decides by a command's name (the lane's liveness probe, the Nx wait hook's wrapper and data lists, the watcher
count, the question-mark hook, the prose-ask excuse) it accepts both names. An allow rule names one of them: `orc-settings` writes both (`orch-settings-merge plan allow-rules <plugin|general>`; the
lists are in `lib/orchlib/allowrules.py`). No group writes a `permissions.ask` entry (one prompts a session that
bypasses permissions too), and a re-run removes those earlier versions wrote, with the `gh` reads the `general` group
no longer lists: no allow rule can admit a `gh` read and refuse one that names another host. `add-directory` refuses `/`, `$HOME`, the config folder (`$CLAUDE_CONFIG_DIR` and `~/.claude` both), any folder above
them and any folder inside a config folder, compared as given, resolved, by device and inode (a case variant), and on macOS under `/System/Volumes/Data`.

The orchestrator's workspace is named `[orc] <domain>`, with a leading `? ` while questions wait (`orch-workspace-mark`
adds and removes the `? `; never type it). `orch-own-workspace --domain <d>` prints `name/tag: ok` for that name,
a rename-only fix line for a legacy `<d>-orchestrator` name whose tag is present (the other tags are kept), and the
name-and-tag fix line otherwise. The close guard accepts either name. The boot applies a printed fix, so a legacy
workspace is renamed at its next boot.

## Write a repo profile

What is true in any repo is in the core. What names a tool many repos share is in a preset. What names *your* repo's
bots, channels and skills goes in a **repo profile**: an `orchestrator-profile` skill your repo commits. Setup drafts it
for you (see [Setup](../README.md#setup)). To write one by hand, start from `plugins/orchestrator/examples/orchestrator-profile/SKILL.md` (a
fictional repo): copy it to `.claude/skills/orchestrator-profile/SKILL.md` in your repo and replace each section's
content.

- **The profile must be tracked in git under `.claude/skills/`**, because that is the only place Claude Code discovers
  project skills. If your repo ignores `.claude/`, add a negation line such as `!.claude/skills/orchestrator-profile/`.
- Keep all seven headings; the core reads them by name, and a section whose answer is "none" still says so:
  `## Role map`, `## Readiness bar`, `## Review channel`, `## Plan contracts`, `## Shared-resource lanes`,
  `## PR and tracker rules`, `## Required MCP servers` (a fenced `text` list of names that `orch-prereqs --profile`
  checks).
- **A review-channel fallback.** The example's *Review channel* has a `Review channel fallback:` line: what to do when
  the reviewer refuses (quota, account). Write "none: ask the partner" if the repo has none.
- **The review row.** The role map's review row says which skill reviews a local branch and how it runs, in four
  fields: `Runs` (where: a mid-tier subagent, or the skill's own fan-out), `Findings` (where they go), `Outcome rule`
  (whose rule decides which findings the caller fixes) and `Also runs the built-in review` (yes or no). Without a
  profile the core runs the built-in `code-review` at `high` in a mid-tier subagent, findings to a file.
- Shared machine-wide resources (a build-tool lane) go in `## Shared-resource lanes` **as scripts**, never as prose a
  session retypes: hand-written busy-probes failed by matching themselves and by waiting on idle servers.
- **A profile that names a user-level skill** (a PR skill under `~/.claude/skills/`, for one) isn't portable: another
  machine, or a teammate, doesn't have it, and the role-map row then points at nothing. Name a skill the repo commits
  or a plugin ships, or put that line in your personal file.
- **Two layers per repo.** The committed profile is the team's. Your own overrides for one repo go in the personal file
  (the path is in the README's [Setup](../README.md#setup)): `- <key>: <text>` items under the same headings, and key
  lines for per-repo personal choices. `orch-profile-detect --effective` prints the merged view. Precedence: shared
  profile, then your global policy, then the personal file; the last wins, except that a personal line never
  overrides a team `Rule`.
- Layering when several apply: a profile overrides a preset, and a preset overrides a core default. With no profile the
  core uses your project's own review, PR and test skills if it has them, then `carrying-a-pr`, and otherwise asks you.

## Adapters

How a seat's workspace is created, re-seated and closed depends on the backend.

- **Plain git worktrees plus a human `/clear` (core, the default).** One worktree per slice. To replace the
  orchestrator, it sets the address file to `reseating`, writes and lints its continuation, records a resume pointer
  (`orch-resume-pointer set`, used only when no orchestrator holds the session) and prints the continuation path last.
  You `/clear`; the `SessionStart` hook tells the new session to read that file and continue from it, once. A pointer is keyed by the
  project directory and expires after 24 hours.
- **Superset/Paradev (`orchestrator-paradev`).** Creates a workspace per seat, makes a new session visible
  (`terminals list` then `panes new-tab`; only if that reports no pane layout, `workspaces open`, which brings the app to
  the front), re-seats a seat as a fresh session with `--model` and an optional
  `--effort` (never `/model` or `/effort`; showing the successor runs `workspaces open` only when `panes new-tab` reports no pane layout), closes a
  replaced session through its pane, and archives a finished workspace. It also supplies `orch-session-alive`, which prints one line saying whether a seat's terminal still holds a live session, and `orch-own-workspace`, which reads the session's own workspace after a boot, classifies the predecessor's terminal and prints (never runs) the close command where the rules allow one (the direct predecessor by its screen or the hand-over, its candidates including the terminal `orch-roster locate` names for the address's `prev_session`, so a predecessor started by hand or resumed after a restart is found by its session id; after a hand-over started by hand the recorded `prev_terminal` closes by hand-over only when it is that located terminal, and two live targets that differ close neither; and an earlier orchestrator's terminal only from a `handed=` roster row on an idle screen and agent), `orch-close`, the one checked way to close a terminal or pane or archive a workspace (it judges the target against the roster, the address and live facts, prints `refused:` and exits 3 otherwise, and takes `--dry-run`; an archive is refused while a terminal or chat session in the workspace is live on an `online` address (a chat listing that cannot be read exits 1 there, and is a `note:` on a `closed` address, which prints a `chat: live` line per live chat instead of refusing), and while the worktree holds work git's own config hides from a plain `git status` (untracked files under `status.showUntrackedFiles=no`, a changed skip-worktree or assume-unchanged file, a submodule's ignored change; every git call it makes turns off the fsmonitor command and the hooks that the worktree's config or hooks folder names, refreshes no index and fetches into no submodule, so the hooks a checked-out submodule's own config names do not run on them either; still run: a content filter, and the commands a fetch reads from config, such as `core.sshCommand` or `core.alternateRefsCommand`) or commits on a detached HEAD that no ref holds (create a branch on them, then run again: switching back first loses them); for a session workspace (`type: session`, or a null `projectId`, in the listing), also while its folder's own repository holds anything beyond the host's empty first commit (another commit on any ref, files in that commit, another worktree of it), while a `.gitignore` inside the folder ignores a path there or the folder's own `.git/info/exclude` hides a file there (but the settings file `orch-cache-ttl` writes), and while another listed workspace names the same folder, under `--own` too; it then prints `branch: none` in place of the branch step; a terminal or pane close prints a `note:` for each chat session it ends; it prints a `worktree:` line saying whether the folder is gone or kept on disk, deletes the workspace's branch when the folder is gone and every commit on it is on a remote ref (a push URL the branch tracks is mapped to the remote that names it), prints a `branch:` line either way, and takes `--keep-branch` to opt out; a branch or remote name starting with `-` is refused, never passed to git; a probe workspace on no roster row that this folder's `launched` rows name is archived on an `online` address when its terminals are exactly those rows', the first started within 5 s of the workspace's own creation, no other records folder names it, its worktree holds no work and its branch no commit only there: the archive closes those terminals first and re-reads the workspace before it runs, and a `--terminal` close first leaves it refused; on an `online` address the setup terminal a seat or retired row of that workspace records as `setup_terminal=` is closed by the archive, through its pane when one shows it, when it is the only live terminal and no chat is live, no other row or records folder names it, the listing shows it `attached: false`, two process samples a second apart find the shell that started within 5 s of the workspace idle at its prompt with nothing running from it (the terminal's own `createdAt` may be later, since a restarted host stamps a running terminal again when something first reads or shows it, and a `--dry-run` there is such a read; once it is over 5 s after the workspace's, the shell must also be a child of the one pty daemon running on the machine, the same one at each look, or the archive refuses), and its screen ends at that prompt, the chats, the shell, the live terminals and `attached` being read again right before the close; otherwise the archive refuses, saying why and that the roster row stays as it is, and `--terminal` on it refuses), and `orch-workspace-mark` (a workspace name starting with `-` is refused, never passed to `superset`), which puts a `? ` on the orchestrator's own
  sidebar row while it has open questions: `$SUPERSET_WORKSPACE_ID`, else the roster `orchestrator` row's workspace from
  a records folder this session holds online, never the current directory; any other `--workspace`, or a check that
  cannot run, is refused (exit 3) with no retrier, `orch-seat-reseat`, which re-seats a roster seat on a fresh session in one
  process (a gate on the workspace's live terminals, where only the row's `terminal=`, and its `setup_terminal=` while its shell is proven idle with no agent on it, pass
  without `--ignore-terminal`, and on the seat's screen, the launch, the read-back, the close and the roster row, which sets
  a hand-kept `pane=` to `-` as it moves `terminal=`, then to the successor's pane once it is shown; it prints only verdict lines; a read that lost the input box is first drawn again, once per run, by setting the seat's terminal one row and one column smaller and back, which sends no key; one that stays without the box's rules is
  refused, naming the remedy (show the workspace in the app with that pane in view), unless the `❯` row is bare and the orchestrator vouches for it with `--accept-rules-missing` with the seat's pane focused when the run
  starts, every other check still running; `--accept-stopped-agents` beside it also passes a bare `← <n> agent` in the
  footer, never one showing its `↓ to manage` tail, which draws while a subagent runs; on a launcher that takes any model, Paradev CLI 2.0.20 and later, it runs
  no probe and reads the successor's banner instead: a model Claude Code does not recognise, or a model row still
  unread when the prompt lands, closes the launch with exit 4 and the seat untouched, failing closed where
  `orch-reseat` goes on; `--effort <level>` (with the `claude` agent one of `low`, `medium`, `high`, `xhigh`, `max`;
  `ultracode` is refused as bad input, since it also turns on dynamic workflows) is passed to the launch, read back from
  the banner's ` with <level> effort` tail as an `effort read-back:` line that never closes, and written as `effort=`
  beside `model=` on the row, `effort=-` when none was passed), and
  `orch-reseat`, the
  orchestrator's **self-re-seat**: at a boundary, when no subagent or background task is running and no question waits
  on you, the orchestrator writes `reseating`, launches its successor, reads back the banner and the address epoch, and
  closes. On a launcher that takes any model (Paradev CLI 2.0.20 and later) its model check reads the successor's
  banner instead of probing the launcher, and closes a successor whose banner says Claude Code does not recognise the
  model. It takes `--effort` as `orch-seat-reseat` does; omitted, it carries the session's own `$CLAUDE_EFFORT` (set
  by Claude Code in a Bash subprocess) when that is one of the levels, says so in an `effort:` line, and reports the
  banner's tail as `effort read-back:` where it reads the banner. `--domain <d>` (optional) titles the successor
  `[orc] <d>`; a domain outside letters, digits, `.`, `-`, `_` and inner spaces gets a warning and no title, and the
  re-seat goes on. The successor's first prompt tells it to run every step of the `orchestrator-reseat` successor boot before
  the continuation's Next step, and, with `--domain`, ends with the marker that titles the session `[orc] <domain>`; a hand-cleared orchestrator's prompt does not name it, so it runs `orch-boot` itself first (`context-continuation` § Clear and resume). The successor
  sets `online` with a new token and processes the inbox. This is a standing authorisation, so it is off unless your
  policy says `reseat-self: yes`. Without it, take the human path above. With it, `orch-inbox address set --state
  reseating` refuses the human path's plain write (exit 3, naming `orch-reseat`) unless `--human-clear` says your
  partner will `/clear` the pane; the human path's `reseating` records the session's own terminal as `prev_terminal`.
  An orchestrator that already wrote a human-path `reseating` (no successor launched) can still finish with
  `orch-reseat --finish-human-path`; a `reseating` a command launched a successor for is never taken over.
  `orch-reseat --dry-run` runs the whole gate, so it refuses what the real run refuses. When `orch-reseat` closes the
  successor it launched (an unrecognised model on the banner) and the address still reads its own `reseating`, it
  takes the address back `online` at the next epoch (exit 6): the one way back from `reseating`. A successor the
  address shows online while the banner's `isn't recognized` read stands is not closed: the hand-over stands with exit 7, the model
  unconfirmed, and the old session tells its partner which model was asked and what the banner said.

Self-re-seat is designed so that a report sent before or during a hand-over is acted on exactly once: only the session
holding the current token can claim an item, and a report written under `reseating` waits on disk for the successor.

## Presets

- `orchestrator-nx`: `orch-nx-lane busy|wait|run`. One heavy Nx run at a time across every worktree on the machine, by
  default. A run holds the lane only when one of its targets is on the list: `build`, `format`, `lint`, `test`,
  `typecheck` (and `<target>:<x>` or `<target>-<x>` names such as `format:check` or `build-storybook`), plus the names
  in `ORCH_NX_LANE_TARGETS` (`settings.json`'s `env` block, separated by commas or blanks; it only adds). A run whose
  targets cannot be read (`affected` with no `-t`, `nx $T web`, `nx exec`) holds, and so does `nx reset`; dev
  servers, storybook, `nx watch`, `nx graph`/`show`/`mcp` and other off-list targets run free, except while a server's
  own dependency build runs.
  A bigger machine can raise the count: set `ORCH_NX_LANE_SLOTS` (a whole number from 1 to 64, default 1) in
  `settings.json`'s `env` block and restart the sessions. One job is a launcher and its nx child together; more slots
  need more memory, and the wait hook follows the same count.
  A `git commit` whose hooks run Nx is a lane user too. `busy` prints each process that holds, with its argv, the
  reason it holds and its working directory, so a false holder gets an `--exclude` instead of a wait.
  It also ships an **opt-in wait hook**, off by default (`nx_wait_enabled`): with it on, a Bash call that holds the
  lane waits up to `nx_wait_seconds` (default 60, capped 10 s below the hook's 90 s timeout) for the lane to clear, then is blocked with the holders named and the advice to
  retry through `orch-nx-lane run`. `nx_wait_extra_match` (a regex, empty by default, e.g. `^git (commit|push)`) adds
  commands whose hooks run Nx. `nx_wait_ignore` (a regex over a command piece, empty by default) does the opposite for
  light targets: a call whose every piece that holds the lane matches does not wait, and the hook tells the lane not to count a running
  process that matches. Anything listed bypasses the lane, so only uncached, dependency-free, short targets belong
  there; a manual `orch-nx-lane busy`/`wait` does not read it (the `nx-lane` skill has the pattern rules).
  A call whose Nx mentions are all data (a commit message, a heredoc that writes a file, a `grep`) is not waited for; a call it cannot parse, or that hands text to a program off its short data list, waits. Limits: it reads the command text only (package
  scripts, script files the call does not write and other sessions are not seen), two waiters can both start, and a
  background call is waited for at its start only. A wait whose lane check never once succeeded allows the call with a
  note (the hook's own failure never blocks). `orch-nx-lane run -- <cmd>` runs a command that is exactly one Nx
  invocation reading free (a dev server) at once, without the lock; any other command takes the lock.
- `orchestrator-paradev`: the adapter and self-re-seat above.
- `orchestrator-superpowers`: maps roles (debugging, TDD, planning, brainstorming, code review, plan execution) to the
  `superpowers` skills. Without it the core uses your project's own skills or asks you.

## Who rules what

An FYI on how decisions flow when an orchestrator runs seats. The skills hold the rules; this says where to look.

- **Adjudication vs escalation.** The orchestrator rules on what seats report: it takes their data, re-derives the one
  claim a decision rests on, checks each fact in text built from a seat's report before it leaves the effort, and
  decides. It brings you only what is yours: scope, anything irreversible or outward facing, and choices whose options
  have different consequences (`orchestrator` § The boundary, § Adjudicating).
- **Questions.** Each one that needs you arrives in a structured question form, with options and a recommendation, and
  as one line of prose in the same reply, so a form that vanished on a stray click can be recovered. An answer you say
  you didn't see is not a ruling, "please clarify" leaves the question open, and a pick list you submit with nothing
  ticked is answered "none of these" (`orchestrator` § Surfacing a decision).
  Either way the question is recorded on disk, so the footer and the sidebar mark count it.
- **Standing authorisations.** One recurring outward-facing action with a fixed format and trigger can be authorised
  in advance. It is recorded in your policy file and in the orchestrator's continuation, and it never covers
  merging (`orchestrator` § The boundary).
- **Who merges.** You do, by default. The policy's `merge` choice lets the orchestrator run one PR's prepared,
  head-pinned merge after your explicit "merge it". A seat never merges (`orchestrated-seat` § Ready to merge).

**Your own memory is a second source of rules, and it can disagree with the skills.** Auto memory and its `MEMORY.md`
index are loaded by sessions that know nothing of the effort's rules:

- A recalled rule can be stale. When it conflicts with a skill or the repo's own rules, the skill and the repo win;
  fix the memory.
- The index is shared by every session that loads it, so an edit lands in all of them, not only the one you meant.
- A correction you give goes into the effort's durable record (the continuation) first. A correction held only in
  memory is lost to a successor that doesn't load it.
- A generic rule that lives only in memory is invisible to anyone without that memory, seats included. If it is
  generic, it belongs in a skill.

## Troubleshooting

**Two warnings fire.** A hand-installed seam hook is still in your settings next to the plugin's. The plugin's hook
defers to a hand hook it finds in user, project or local settings and prints one `[context-seam:config]` line per
session instead. Run `orchestrator-setup` and say yes to retiring the hand hook. A hand hook in a managed settings
file is reported and never edited: ask the administrator who owns it.

**No warning.** Check in this order: `seam_warn_enabled` is true (`/plugin configure`); the plugin is enabled
(`claude plugin list`); the session has crossed `seam_soft` (a 200k-window model may hit its limit first, see
[The 200k note](../README.md#the-200k-note)); you are looking at the main session, since the hook stays silent inside a subagent; and the warning
fires once per 20k-token step above each threshold in a session, not on every tool call. A `[context-seam:config]` line is informational (it says why
the hook stood down); only `[context-seam]` and `[context-seam:hard]` are instructions. The hook prints nothing and
exits 0 on a malformed transcript, by design.

**A cross-session message was held or refused.** A message is only a doorbell. The report is already on disk, so run
`orch-inbox list` against the records directory: the orchestrator does that at every boundary and every wake, and an
item stays there until it is claimed. A send to a session held for its human (a different permission-mode class), or to
one that refuses peer messages, still reports success to the sender, and any delivery notice arrives only after the
sender's turn ends. So never treat a send result as proof of delivery. Run all sessions in one permission-mode class.

**A stale `reseating`.** The address file has stood at `reseating` past its `bound_minutes`, so a seat's
`orch-inbox address wait-online` exited 2 and told you, every orchestrator's footer shows `hand-over stalled: <domain>`,
and a peer's `orch-notify send` prints a `stalled:` line for it. The successor did not come online (a failed launch, a
slow boot, or a `/clear` the human path asked for that never happened). Check `orch-inbox address get`. If a session is alive, have it set `online` with a fresh token
(`orch-inbox token`, then `address set --state online` from the epoch `get` shows). If not, start a fresh
orchestrator from the continuation file; any item left under `claimed/` from the old epoch is listed for
reconciliation. The old session never reclaims `online` itself, with one exception: `orch-reseat`'s exit 6, after it
closed the one successor it launched and read its own `reseating` still standing at that epoch.

**The Nx lane reads busy and will not clear.** Run `orch-nx-lane busy`: it names every holder. If one is not really
using the lane, add `--exclude <substring of its argv>` rather than waiting; each holder line says why it holds. A run
whose targets cannot be read holds until it ends, and so does a watcher on a listed name (`nx test web --watch`, a
`build-*` or `test-*` target): exclude it or rename the target. Known limits, all documented in the `nx-lane` skill: a
node process that renames its title is not seen; a lock directory shared across users is not supported; the lane
tracks a command's pid, not its process tree, so after killing a run check `busy` before starting another; and a
server that depends on a build (`nx preview web`) does not wait before it starts: it holds once that build runs.

**Plugin environment and the Bash tool.** Do not rely on `CLAUDE_PLUGIN_*` variables reaching commands the Bash tool
runs. Pass what a command needs as a flag (`--bound-minutes`, `--data-dir`).

## Development

Python 3.9 and the standard library only; shell is POSIX `sh`. The unit suite is
`python3 -m unittest discover -s plugins/orchestrator/tests`, plus the two shell suites (`plugins/orchestrator/tests/test_lane.sh` and `test_prereqs.sh`),
`tools/test_leak_check.sh`, `tools/check-section-refs.py` and the lint (`tools/lint.sh`: ruff and shellcheck at the versions pinned in `tools/lint-requirements.txt`, which prints `lint: skipped (...)` where they are not installed) with its tests (`tools/test_lint.sh`). `sh tools/ci-suites.sh` runs all of them (the unit suite in `CI_UNIT_SHARDS` parallel processes through `tools/unit-shards.py`, one by default) and judges each by its own pass line (each suite's last line
must show a count above zero and no failure), and it is what CI runs on every pull request and every
push to `main`. On a machine where another session may hold the lane lock, `CI_SUITES_SKIP=lane` leaves out the lane suite. `tools/leak-check.sh` scans the tree and the history for personal or private content and
must pass before every commit; its `--range` mode, run by the pre-push hook that `tools/install-prepush.sh` installs, scans what a push publishes. `tools/acceptance.sh` runs the automatable acceptance checks, and
`docs/acceptance-manual.md` is the checklist for a real install on another machine. See `docs/design.md` for the
design and `docs/platform-notes.md` for what was read and probed on a real install.

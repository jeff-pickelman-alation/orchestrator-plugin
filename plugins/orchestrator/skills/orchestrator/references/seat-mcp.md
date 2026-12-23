# Heavy MCP servers off in a seat

Read when your partner's policy has a `seat-mcp-off` line, when a dispatch names an MCP server a seat needs, or when a
seat finds a server's tools missing. With no such line nothing here applies and every seat starts every server it is
configured with.

## The line and its two levels

`- seat-mcp-off: playwright, railway-mcp-server (ask first)` lists the servers a seat starts without: comma-separated
names, each optionally followed by `(ask first)`; `none` or an empty value turns it off (a per-repo personal file may
override the global line). Anything not listed is untouched: the host's own server, the claude.ai connectors, every
other server. `orch-seat-mcp` writes each listed name into the seat worktree's `.claude/settings.local.json`
(`deniedMcpServers`) and records it on the seat's roster row (`mcp-off=`, `mcp-on=`, `mcp-since=`).

- **Plain:** the seat turns it on itself and says so in its report.
- **`(ask first)`:** the seat asks through the orchestrator, and your partner's answer is recorded on disk before the
  server goes on. **This is a rule, not a lock:** a seat runs as the same user, and could edit its own settings file or
  run the server's own command. The command and this page never call it a security control.
- **On is for one seat.** A yes covers one server in one seat; another seat asks again. Nothing here touches an
  orchestrator's folder, a main checkout or your partner's own sessions: the command refuses any folder that is not the
  named seat's own linked worktree (or the session workspace its row names).

## The orchestrator, before a launch

When the line exists, a seat's create is two calls (the paradev adapter's `references/create.md` says where `set`
goes): workspace and row, then `orch-seat-mcp set --dir <records> --seat <name> --path <new worktree>`, then the launch.
A `set` that is refused does not stop the launch: the seat starts every server, as without the line, and your partner is
told.

1. Run `set`. It reads the line as the seat's folder sees it, writes the entries, and prints what it did.
2. For each **plain** server the dispatch names as needed, run `on <server>` before the launch.
3. For an **ask-first** server the dispatch names, ask after `set` and before the launch: `orch-seat-mcp question
   <server> --dir <records> --seat <name> | orch-questions add --file - ...`, then ask the way `orch-questions how`
   says, with the same object (a form, or on disk with the turn ended). The question goes up exactly as printed, with no
   recommendation label: the stated exception in `orchestrator` § Surfacing a decision, since a label would make a yes
   the default. Wait for the answer before the
   launch only when the dispatch's first step needs the server; otherwise the seat starts without it and you run
   `on <server> --approved <the answered id>` when the yes comes, then tell the seat.
4. Give the seat, in its dispatch, its records folder and its roster row name: it needs both for `on` and `show`.

A re-seat in the same worktree needs nothing: the file stays, and what the seat turned on stays on.

## The seat, when it needs a server

Run `orch-seat-mcp show --dir <records> --seat <name>` first: it reads the file and says `off`, `off (ask first)` or
`on` for each listed server.

- **Plain:** `orch-seat-mcp on <server> --dir <records> --seat <name>`, then wait about 12 seconds and find the tools
  with ToolSearch. Say so in the report.
- **Ask-first:** report the need to the orchestrator and keep going on what does not need it. The orchestrator asks as
  above and, after a yes, runs `on` itself and tells the seat. A seat runs `on` for an ask-first server only with an id
  the orchestrator gave it; the command checks the id, not who runs it.
- A seat whose `on` is refused, or held at a permission prompt, reports the need and the orchestrator runs it.
- Tools still missing after 30 seconds: report it. A server switched off for the project in `/mcp` cannot be turned on
  from here.
- A waiting `orch-cache-ttl` plan that exits 5 after an `on` means the settings file changed under it: plan again.

## Close-out

`orch-roster retire` refuses a row that still records `mcp-off=` entries, so the record cannot go before the clean-up.
After the archive, and before `retire`: `orch-seat-mcp clear --dir <records> --seat <name>`, for a folder the archive
kept and for one it deleted (a row's own `worktree=` that no longer exists only empties the row). A row with no
`worktree=` and a folder that is really gone takes `--gone`. When `clear` cannot run (a settings file it refuses, a
folder git no longer reads), tell your partner: they may run `orch-roster set <name> mcp-off=-`, once the folder's
entries are dealt with. The settings file is the one hidden file an archive's count of the folder's work leaves out
beside the cache setting's.

## Why a rule

The seat's own settings file is the only place a server can be switched off for one session. The line's second level
asks your partner before a sensitive server starts, and the answer is checked on disk (the question's own text, the
seat, the server, the time against the row's first `set`), but a session with a shell can still bypass any of it. A real
lock (a limited login, isolation) is a separate design.

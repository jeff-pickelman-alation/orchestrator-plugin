# Heavy MCP servers off in seats, on when needed: design

## What and why

Every seat starts every MCP server its repo configures. Where a repo configures a heavy one (a browser driver, a
database or deploy server), that is on the order of 200 MB per seat for servers almost no session calls. Seats should
start without the heavy ones, and a seat that needs one should get it without a restart. A sensitive server needs the
owner's yes first.

## How it behaves

- **One policy line lists what is off**, for example `- seat-mcp-off: playwright, railway-mcp-server (ask first)`. The
  per-repo personal file can override it, and `none` turns it off. With no line, nothing changes for anyone.
- **Everything not listed is untouched:** the host's own server, the claude.ai connectors, any other server.
- **Two levels per listed server.** Plain: the seat turns it on itself and says so in its report. `(ask first)`: the
  seat asks through the orchestrator, and the owner's answer is recorded on disk before the server goes on.
- **On is for one seat only.** Each seat has its own list in its own worktree. Turning a server on in one seat changes
  no other seat, no later seat and none of the owner's sessions. The next new seat starts with it off again.
- **A yes covers one server in one seat.** Another seat asks again.
- **Known in advance:** the dispatch names the server. A plain server is turned on before the launch. For an ask-first
  server the owner is asked after the list is written and before the launch; the launch waits for the answer when the
  dispatch's first step needs the server, and otherwise the seat starts without it and the orchestrator turns it on
  when the yes comes. (A seat whose first step needs the server is launched with it on, once the owner has said yes.)
- **Partway:** it starts in the running seat within seconds. Usually the seat does this; the orchestrator can tell a
  seat to, or do it for the seat after a yes.
- **Off again:** a server that is on runs until that session ends. A re-seat of the same slice keeps what was turned on.
- **Seats only.** Never an orchestrator's folder, never the owner's own sessions or main checkout.

## How it is built

- A core command, `orch-seat-mcp`: write the list before launch, turn one server on, show the state, and clean up at
  close-out. It refuses a folder that is not a roster seat's linked worktree (or a session workspace its row names),
  and refuses an ask-first server without the id of the owner's recorded yes.
- It writes `deniedMcpServers` in the worktree's `.claude/settings.local.json` through `settingsmerge`, the writer
  `orch-cache-ttl` uses. Entries the owner put there are kept, and clean-up removes only what the command added.
- When the line exists, a seat's create is two calls (workspace, write, then launch): the path the create reference
  already has for the 1h cache setting.
- The roster row records what the command wrote (`mcp-off=`), what was turned on (`mcp-on=`) and when the first write
  was made (`mcp-since=`). `orch-roster retire` refuses a row that still records `mcp-off=`, so the record cannot go
  before the clean-up.
- `orchestrator-setup` asks for the line; the orchestrator and seat skills and `docs/reference.md` say how to use it.

## Not a goal

- **Not a security lock.** Ask-first is a rule. A seat runs as the owner's user and could edit its own file or run the
  server's own command. The command and the docs say so. A lock (a limited login, isolation, a check that warns when
  a "locked" login is readable by every seat) is a separate later design.
- Stopping a running server; a per-seat host preset.

## Approaches considered

- **Heavy servers off:** leaves everything else alone and works live. Cost: a new heavy server runs in every seat until
  it is listed.
- **Only named servers on:** new servers are off automatically, but it also turns off the host's own server and the
  connectors, whose names that list does not accept.
- **A second host preset:** made by hand in the app, all or nothing, cannot change partway.
- **Off for the whole project in `/mcp`:** nothing to build, but no single seat can get a server back under its own
  name.

## Tested

Tested on Claude Code 2.1.355 (`docs/platform-notes.md` § Heavy MCP servers off in a seat): a listed server does not
start; taken off the list, it starts in an idle running session within 9 s, both for a repo's `.mcp.json` and for a
project entry; a model takes a server off the list and calls its tool in the same turn.

Risk: one docs page names only managed, user and `--settings` as sources for this key, another says any file. If a later
version ignores the local file, seats start every server, as today.

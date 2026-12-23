# A plugin update is a re-seat trigger

How to judge an update; reached from `orchestrator` § Planning the clear, which holds the rule: a live session keeps
the version it started on, and an installed update is a named trigger, judged at the next boundary, per seat and for
yourself.

## A plugin update is a re-seat trigger

- **The signal is a `->` line:** `orch-boot`, `orch-inbox list` and `orch-check-in` print `-> plugin orchestrator
  <running> is running, <installed> is installed` when the script's own version folder differs from the user-scope
  entry in `installed_plugins.json`. Silence means the versions match or could not be read (a checkout, a missing
  file); it never proves no update. The status line's "Update installed" notice never reaches a session's tool output,
  so do not wait for it. The line is advisory: act on it at the next boundary, not mid-stretch.
- **A peer's plugin-update notice maps onto the same outcomes.** `orch-notify update` (the orchestrator that
  installed the update runs it after re-seating onto it, as a session on the previous version has no such command;
  `--urgency` is `soon` only when your partner asked for it, else the default `convenience`) writes a peer item that `orch-boot` and
  `orch-inbox list` answer with a `->` hint, re-derived from your own install record. `soon` means finish the item you
  are on, then re-seat yourself (with `reseat-self`) or ask your partner to clear you; `convenience` means re-seat at
  your next seam or boundary. The hint says "already runs" when you are current: claim, reply, done. It changes only
  when you re-seat, never which of your seats need it: that is the judgement below.
- **Tell a seat's version** from its start time against the plugin cache's version folders (each is named by its
  source commit), or from its status line.
- **Judge the diff:** both versions sit in the cache. Run `orch-skill-diff --from <the base directory your loaded
  skill's header names>` (it takes the version folder out of `<version folder>/skills/<name>`), once per plugin whose
  skills the seat reads: an update moves each plugin to its own folder, and the command finds the new one from the
  install record, never by date. It prints the changed sections by name; read only the ones that touch the seat's next
  stretch with `--section "<skill>:<heading>"`. A change to a skill every seat reads (`orchestrated-seat`,
  `context-continuation`) touches every seat; a change to a preset touches only the seats that use it. A new address
  state touches every session on the machine, orchestrators included: one on an older plugin reads that address as
  unreadable (its footer counts it, `orch-inbox address get` refuses) until it restarts.
- **Pick an outcome per seat, with a reason, and record it in the continuation:** *re-seat* (the change touches its
  next stretch), *close out* (it is finishing anyway), or *leave* (the change doesn't touch what it does next).
  Record the installed version as "installed: read by command", never as a number: a number is stale by the next
  update, and the `->` line gives the current one.
- **The light path:** the protocol's steps 1-3 (`orchestrator` § Retiring a seat) are met by the seat's own halt-time
  continuation update plus a short override dispatch stating what changed, when nothing else needs the full cycle.
  The same holds for yourself: your own session runs the version it started on too.

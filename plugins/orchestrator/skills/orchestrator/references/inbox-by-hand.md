# The inbox by hand

For an install without `orch-boot` on `PATH`, and the address file's own lines; reached from
`orchestrator` § The inbox and the address file, which holds the rules (the token, the epoch, claim before acting).

## Booting by hand

In order: `orch-inbox token`; `orch-inbox address get` (the epoch is 0 with no address file or a `legacy: true`
file); `orch-inbox address set --token <new> --epoch <that epoch> --state online --name <name> --ref <ref> --session
"$CLAUDE_CODE_SESSION_ID"` (leave `--session` off when the variable is unset); `orch-inbox list`; `orch-questions list
--dir <records>`; `orch-questions how`. Pass `--dir <records>` to each `orch-inbox` command except `token`. A `set`
refused because the effort was closed is not the moved-epoch case: stop and tell your partner; `--reopen` is their
call only. With a workspace backend preset installed, its own-workspace step comes next (`paradev-adapter` § Boot: your
own workspace): `orch-boot` prints it as a `->` line, and a by-hand boot has no such line, so take the step yourself.

## The address file's lines

The address file is line-oriented: your bare session name on line 1, `state: online`, `reseating` or `closed` on line 2,
then `ref`, `token`, `epoch`, `since`, `bound_minutes`, `prev_terminal`, `session` and `handover_since` lines. A seat needs the name, the
state and the ref: it sends to `<name> [<ref>]`, because a bare name can pass to a later session or be shared by two;
when that ref is no longer live (a resume gives a session a new one), it sends to the bare name only if exactly one live
`ListAgents` row has that exact name.
The `token` line holds `sha256:` and a hash of the token, never the token (a file written by an older version may
still hold a raw one until its holder next writes it). `orch-inbox address get` never prints that line, so a seat that runs `get` never sees it. To ask whether a token holds
the address, run `orch-inbox address get --token <yours>`: it adds one line, `holder: yes` or `holder: no`. The epoch
counts holders: each new token that goes online increments it, so a predecessor's token stops working the moment you
are online.

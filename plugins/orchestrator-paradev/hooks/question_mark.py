#!/usr/bin/env python3
"""Keep the orchestrator's own sidebar row's `? ` current: run the mark at the question tool (PreToolUse and
PostToolUse), after a Bash call that ran `orch-questions`, and at every turn end (Stop, StopFailure). Keep a waiting
seat's own row's seat mark (`orcname.SEAT_MARK`) current too.

It asks the core's `orch-questions hook-sync` (by its full path: a hook's PATH holds no plugin `bin/`) whether this
session is the online holder of a records folder; that call also files or records a form question (idempotent with
the core's own hook) and returns the records dir, the open count and each seat row's waiting state. No core, an older
core: nothing happens. Then it marks, every time (the mark is idempotent and bounded at 8 s per `superset` call), and
at a turn end puts the seat mark right on every seat row the roster names, from the same listing.

Not the holder: the seat path. At a prompt (`UserPromptSubmit`), the question tool, a Bash call that ran
`orch-inbox waiting` and every turn end, it asks the core's `orch-inbox waiting hook-sync` for this session's seat
state and its roster row's workspace, and puts the seat mark on that row or takes it off, only when it is the row
this session runs in. A per-session cache of the row's state skips the `superset` calls when nothing changed; every
seat-path failure is silent (the orchestrator's next turn end puts the row right). A transient
failure starts one detached retrier per records folder and session (`--retry`, gated on the session id, every 60 s, up to 240
attempts); a failure that needs a fix is said once per session, reason and channel: `additionalContext` for the
model at the question tool, `systemMessage` for the partner at a turn end.

`question_mark.py --retry <records>` is the retrier itself. It exits at once when another holds the lock. It marks the row
`ORCH_MARK_WORKSPACE` names (set by a by-hand run that took its row from the roster), else the env/cwd row. The logic is `workspacemark`'s
(`run_hook`, `run_retrier`); this file reads, prints and exits.

The hook never blocks: every path exits 0, and nothing is printed but that one JSON object.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))

MAX_STDIN = 1 << 20


def main(argv):
    import workspacemark  # inside the never-fail wrapper: a missing lib/ must still exit 0 silently

    if len(argv) == 2 and argv[0] == "--retry":
        workspacemark.run_retrier(argv[1], os.path.abspath(__file__), PLUGIN_ROOT, os.environ)
        return
    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        return
    out = workspacemark.run_hook(raw, os.path.abspath(__file__), PLUGIN_ROOT, os.environ)
    if out is not None:
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except BaseException:  # the hook never blocks or breaks the session, and the retrier dies quietly
        pass
    sys.exit(0)

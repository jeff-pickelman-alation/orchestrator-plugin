#!/usr/bin/env python3
"""Kill guard hook: a PreToolUse hook on Bash that refuses a call that runs `pkill` or `killall` in an orchestrator or seat
session, and tells the agent to stop its own process by id.

`hooks/gate.sh kill` starts it only in a marked session and only for a call whose text holds `kill` or `pgrep`. The logic
(the detector, the refusal text, what the hook cannot see and who is not guarded) is `lib/orchlib/killguard.py`'s, with its
docstring; this file reads stdin, prints and exits. The platform facts it rests on are in docs/platform-notes.md § Kill guard
hook.

Every failure of the hook's own, a missing lib included, is a `systemMessage` note and exit 0: it never blocks or breaks the
session. Only a refusal exits 2.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        from orchlib import killguard

        out = killguard.oversize(raw)
        return out.code, out.stderr, out.message
    from orchlib import killguard  # inside the never-fail wrapper: a missing lib/ is a note, not a crash

    out = killguard.run(raw)
    return out.code, out.stderr, out.message


if __name__ == "__main__":
    code, stderr, message = 0, "", None
    try:
        code, stderr, message = main()
    except BaseException as exc:  # a broken helper must not wedge every Bash call
        code, stderr = 0, ""
        message = "kill guard: internal error (%s: %s); the Bash call was allowed" % (type(exc).__name__, exc)
    if stderr:
        sys.stderr.write(stderr)
    if message and code != 2:  # one JSON object on stdout, never beside a refusal
        json.dump({"systemMessage": message}, sys.stdout)
    sys.exit(code if code == 2 else 0)

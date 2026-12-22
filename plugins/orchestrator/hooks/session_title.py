#!/usr/bin/env python3
"""UserPromptSubmit: title a session from the launch prompt that asks for one (`orchlib.sessiontitle`).

`gate.sh title` starts it only for a prompt carrying the marker, in any session: the successor that needs the title is
not marked yet. It prints one JSON object (`hookSpecificOutput.sessionTitle`) or nothing, and never fails: exit status
is always 0.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE), "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

MAX_STDIN = 1 << 20


def main():
    from orchlib import pointer, sessiontitle  # inside the wrapper: a missing lib/ must still exit 0

    try:
        raw = sys.stdin.read(MAX_STDIN + 1)
        if len(raw) > MAX_STDIN:
            return 0
        payload = json.loads(raw or "{}")
    except (ValueError, OSError):
        return 0
    data_dir = pointer.data_dir_for(None, os.environ, __file__)
    out = sessiontitle.hook_output(payload, data_dir)
    if out is None:
        return 0
    # Claim first: a title is printed only when its once-only record was written. With no data dir there is no record
    # to write, so the title is printed (docs/reference.md, Session title row).
    if data_dir and not sessiontitle.claim(data_dir, payload.get("session_id")):
        return 0
    json.dump(out, sys.stdout)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:  # the hook never blocks or breaks the session
        code = 0
    sys.exit(0 if code is None else code)

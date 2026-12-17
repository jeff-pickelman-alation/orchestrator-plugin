#!/usr/bin/env python3
"""Warn a session that it is approaching the context seam, then tell it to stop. Thin: the logic is
`orchlib.contextseam.run`.

A PostToolUse hook. It reads the hook's stdin JSON, hands it to `run` with the core plugin.json, and prints what `run`
emits as `hookSpecificOutput.additionalContext` (and a `systemMessage`): the `[context-seam]`, `[context-seam:hard]`
and `[context-seam:config]` notices `orchlib.contextseam` describes.

The hook observes; it never blocks. Exit status is always 0 and any failure prints nothing.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))


def read_hook_input():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def emit(event, message, system_message=None):
    out = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    if system_message:
        out["systemMessage"] = system_message
    json.dump(out, sys.stdout)


def main():
    from orchlib import contextseam  # inside the wrapper: a lib/ without the module must still exit 0

    manifest = os.path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")
    return contextseam.run(read_hook_input(), os.environ, manifest, emit)


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:  # the hook observes; no failure may block or print
        code = 0
    sys.exit(0 if code is None else code)

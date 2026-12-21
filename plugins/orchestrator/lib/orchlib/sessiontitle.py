"""A session's title, set from a launch prompt.

Claude Code titles a session from its first prompt, so a session launched with a prompt that begins with a file path
shows in `ListAgents` under that path, and `ListAgents` is what a peer sends to. A launcher that wants a readable name
ends its first prompt with `(orch-session-title=<title>)`. The UserPromptSubmit hook answers a first prompt carrying
it with `hookSpecificOutput.sessionTitle`, which has the effect of `/rename`. The launcher chooses the title, so the
core plugin holds no preset's naming rule.

Only that hook output names a session: a SessionStart `sessionTitle` was not applied at `startup` (docs/platform-notes.md
§ Session titles), so nothing here uses it. A title survives `claude --resume`, so it is set once.
"""
from __future__ import annotations

import os
import re

from orchlib import private, sessionstate

MARKER = "orch-session-title="
DIR = "titled"  # per-session records of a title applied; `activation.prune` ages them
# At the end of the prompt, as a launcher writes it: a copy of the text quoted mid-prompt is not one.
_PATTERN = re.compile(r"\(" + re.escape(MARKER) + r"([^()\r\n]+)\)\s*\Z")
MAX_TITLE = 80


def clean(title):
    """`title` trimmed, or None when it is empty, longer than `MAX_TITLE`, holds a control character or a
    parenthesis (the marker's own delimiters)."""
    if not isinstance(title, str):
        return None
    title = title.strip()
    if not title or len(title) > MAX_TITLE or "(" in title or ")" in title:
        return None
    if any(not ch.isprintable() for ch in title):
        return None
    return title


def title_from_prompt(prompt):
    """The title a prompt asks for: its closing marker, cleaned; None when it has none or it is unusable."""
    if not isinstance(prompt, str):
        return None
    found = _PATTERN.search(prompt)
    return clean(found.group(1)) if found else None


def claimed(data_dir, session):
    """Whether the session was titled before. A hook-set title may not appear as `session_title` on later prompts, so
    this record, not the payload, keeps a prompt that quotes the marker from renaming the session again. With no
    `data_dir` nothing is recorded, and so nothing is claimed."""
    path = sessionstate.session_path(data_dir, DIR, session)
    return path is not None and os.path.lexists(path)


def claim(data_dir, session):
    """Record that the session was titled; True when this call recorded it. The hook calls it after the title is
    printed, so a hook that failed before printing leaves the next prompt to retry."""
    path = sessionstate.session_path(data_dir, DIR, session)
    if path is None:
        return False
    try:
        if not private.safe_dir(os.path.dirname(path)):
            return False
        private.write_new(path, b"")
    except OSError:  # FileExistsError: this session was titled before
        return False
    return True


# The marker is not authenticated, as ruled: the prompt is the only channel a launcher has. Any prompt that ends with
# one can title a session that has no title yet, once, and nothing else (docs/platform-notes.md § Session titles).
def hook_output(payload, data_dir=None):
    """The UserPromptSubmit hook's JSON object for `payload`, or None for no output.

    None whenever the payload names a title already (`session_title` is set by a person's `/rename` or `-n`, or by an
    earlier prompt's hook: either way it stays), when it is not a UserPromptSubmit payload, or when the prompt carries
    no usable marker, and, with a `data_dir`, once the session has been titled before (`claimed`)."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "UserPromptSubmit":
        return None
    if payload.get("session_title"):
        return None
    title = title_from_prompt(payload.get("prompt"))
    if title is None or claimed(data_dir, payload.get("session_id")):
        return None
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": title}}

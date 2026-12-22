"""A session's title, set from a launch prompt.

Claude Code titles a session from its first prompt, so a session launched with a prompt that begins with a file path
shows in `ListAgents` under that path, and `ListAgents` is what a peer sends to. A launcher that wants a readable name
ends its first prompt with `(orch-session-title=<title>)`. The UserPromptSubmit hook answers a first prompt carrying
it with `hookSpecificOutput.sessionTitle`, which has the effect of `/rename`. The launcher chooses the title, so the
core plugin holds no preset's naming rule, only the plain shape a title may have (`clean`).

Only that hook output names a session: a SessionStart `sessionTitle` was not applied at `startup` (docs/platform-notes.md
§ Session titles), so nothing here uses it. A title survives `claude --resume`, so it is set once.
"""
from __future__ import annotations

import json
import os
import re

from orchlib import private, sessionstate

MARKER = "orch-session-title="
DIR = "titled"  # per-session records of a title applied; `activation.prune` ages them
# At the end of the prompt, as a launcher writes it: a copy of the text quoted mid-prompt is not one.
_PATTERN = re.compile(r"\(" + re.escape(MARKER) + r"([^()\r\n]+)\)\s*\Z")
MAX_TITLE = 48  # a title sits in the input box's top rule, which a narrow pane shortens (screens.TITLED_RULE)
# A plain name: optionally one short bracketed label and a space (`[orc] `), then letters, digits, `.`, `-`, `_` and
# inner spaces: the name part is the same pattern as `orch-reseat --domain`'s. No other bracket, so a title cannot
# carry a look-alike ` [<ref>]` tail; ASCII only, so no homoglyph or pane glyph.
_TITLE = re.compile(r"(?:\[[A-Za-z0-9-]{1,16}\] )?(?:[A-Za-z0-9][A-Za-z0-9._ -]*[A-Za-z0-9._-]|[A-Za-z0-9])\Z")


def clean(title):
    """`title` when it is a plain name of at most `MAX_TITLE` characters (`_TITLE`), else None. It is not trimmed:
    a title with a leading or trailing space is refused."""
    if not isinstance(title, str) or len(title) > MAX_TITLE:
        return None
    return title if _TITLE.fullmatch(title) else None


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
    """Record that the session was titled; True when this call recorded it. With a data directory the hook calls it
    before it prints the title and prints only when it returns True. A claim whose print then fails leaves the session
    untitled for good, on purpose: it is the safe side, since a title set twice is the harm the record guards against."""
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


def first_prompt(payload):
    """Whether this prompt is the session's first: the transcript file does not exist yet (a launch prompt reaches
    the hook before it is written) or holds no user turn. A session that writes no transcript has no file at any
    prompt, so every prompt of it reads as the first. A payload with no `transcript_path`, or a transcript that
    cannot be read, is not shown to be a first prompt: False."""
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict):  # valid JSON that is not a row: `null`, `[]`, `7`
                    continue
                message = entry.get("message")
                if entry.get("type") == "user" and isinstance(message, dict) and message.get("role") == "user":
                    return False
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


# Accepted by the owner (REVIEW.md § Security lens, Text into a session): the marker is not authenticated, and there is
# no secret or new command. Its reach is three limits: only a session's first prompt counts (`first_prompt`; every
# prompt of a session that writes no transcript reads as its first, so with a data directory such a session is titled at
# most once and without one each such prompt can title it), only a
# plain name (`clean`), and, when there is a plugin data directory, the session is recorded before it is named (the hook
# calls `claim` first; with no data directory it records nothing and prints the title). Whoever can launch a session can
# still pick its name (docs/platform-notes.md § Session titles).
def hook_output(payload, data_dir=None):
    """The UserPromptSubmit hook's JSON object for `payload`, or None for no output.

    None whenever the payload names a title already (`session_title` is set by a person's `/rename` or `-n`, or by an
    earlier prompt's hook: either way it stays), when it is not a UserPromptSubmit payload, when the prompt carries
    no usable marker, when it is not the session's first prompt, and, with a `data_dir`, once the session has been
    titled before (`claimed`). With a data directory the hook then calls `claim` and prints only when it recorded
    the title."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "UserPromptSubmit":
        return None
    if payload.get("session_title"):
        return None
    title = title_from_prompt(payload.get("prompt"))
    if title is None or claimed(data_dir, payload.get("session_id")) or not first_prompt(payload):
        return None
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": title}}

"""A session's title, set from a launch prompt, and the resume reminder for an orchestrator whose ref moved.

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

from orchlib import private

MARKER = "orch-session-title="
# At the end of the prompt, as a launcher writes it: a copy of the text quoted mid-prompt is not one.
_PATTERN = re.compile(r"\(" + re.escape(MARKER) + r"([^()\r\n]+)\)\s*\Z")
MAX_TITLE = 80


def marker(title):
    """The prompt text a launcher appends, or "" when `title` is not one `clean` accepts."""
    cleaned = clean(title)
    return "(%s%s)" % (MARKER, cleaned) if cleaned else ""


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


def claim(data_dir, session):
    """True once per session: the first call creates `<data dir>/titled/<session id>`. A hook-set title may not appear
    as `session_title` on later prompts, so this, not the payload, keeps a prompt that quotes the marker from renaming
    the session again. A session id or data dir the file cannot be named by claims nothing."""
    if (not data_dir or not isinstance(session, str) or not session or len(session) > 64
            or not re.fullmatch(r"[A-Za-z0-9-]+", session)):
        return False
    folder = os.path.join(data_dir, "titled")
    try:
        if not private.safe_dir(folder):
            return False
        private.write_new(os.path.join(folder, session), b"")
    except OSError:  # FileExistsError: this session was titled before
        return False
    return True


def hook_output(payload, data_dir=None):
    """The UserPromptSubmit hook's JSON object for `payload`, or None for no output.

    None whenever the payload names a title already (`session_title` is set by a person's `/rename` or `-n`, or by an
    earlier prompt's hook: either way it stays), when it is not a UserPromptSubmit payload, or when the prompt carries
    no usable marker, and, with a `data_dir`, once the session has been titled before."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "UserPromptSubmit":
        return None
    if payload.get("session_title"):
        return None
    title = title_from_prompt(payload.get("prompt"))
    if title is None or (data_dir is not None and not claim(data_dir, payload.get("session_id"))):
        return None
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": title}}


def resume_text(records, name, ref):
    """The SessionStart `resume` context for the holder of an online address: a resumed session keeps its session id
    and its title but `ListAgents` gives it a new ref, and a hook cannot read the ref, so the model is told to
    update the address. `name` and `ref` are the address's own."""
    old = " [%s]" % ref if ref else ""
    return ("This session was resumed. It holds the orchestrator address in %s as %s%s, but a resumed session gets a "
            "new ref. Read your name and ref from the first line of ListAgents. If the ref differs from %s, run "
            "`orch-inbox address rename --dir %s --token <your token> --name <name> --ref <ref, without brackets>` so "
            "seats send to the live session. Your token is the one orch-boot printed; it is in your conversation or "
            "your continuation."
            % (records, name, old, ref or "the one on the address", records))

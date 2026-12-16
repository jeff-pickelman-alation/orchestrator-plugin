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
import shlex

from orchlib import private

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


def _record(data_dir, session):
    """The path of the session's once-only record, or None when `data_dir` or `session` cannot name one."""
    if (not data_dir or not isinstance(session, str) or not session or len(session) > 64
            or not re.fullmatch(r"[A-Za-z0-9-]+", session)):
        return None
    return os.path.join(data_dir, DIR, session)


def claimed(data_dir, session):
    """Whether the session was titled before. A hook-set title may not appear as `session_title` on later prompts, so
    this record, not the payload, keeps a prompt that quotes the marker from renaming the session again. With no
    `data_dir` nothing is recorded, and so nothing is claimed."""
    path = _record(data_dir, session)
    return path is not None and os.path.lexists(path)


def claim(data_dir, session):
    """Record that the session was titled; True when this call recorded it. The hook calls it after the title is
    printed, so a hook that failed before printing leaves the next prompt to retry."""
    path = _record(data_dir, session)
    if path is None:
        return False
    try:
        if not private.safe_dir(os.path.dirname(path)):
            return False
        private.write_new(path, b"")
    except OSError:  # FileExistsError: this session was titled before
        return False
    return True


# The marker is not authenticated, by design: the launcher has no secret the hook could check (the prompt is the only
# channel), so any prompt that ends with one titles a session that has no title yet, once (`claimed`). It renames and
# nothing else; the reach is recorded in docs/platform-notes.md § Session titles.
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


def resume_text(records):
    """The SessionStart `resume` context for the holder of an online address: a resumed session keeps its session id and
    its title but `ListAgents` gives it a new ref, and a hook cannot read the ref, so the model is told to update the
    address. The text is fixed apart from the records folder, which is shell-quoted and left out altogether when it holds
    a character that is not printable: the address's own name and ref are not echoed."""
    if not isinstance(records, str) or not records.isprintable():
        return None
    records = shlex.quote(records)
    return ("This session was resumed. It holds the orchestrator address in %s, but a resumed session gets a new ref. "
            "Read your name and ref from the first line of ListAgents. If that ref differs from the `ref:` line of "
            "`orch-inbox address get --dir %s`, run `orch-inbox address rename --dir %s --token <your token> --name "
            "<name> --ref <ref, without brackets>` so seats send to the live session. Your token is the one orch-boot "
            "printed; it is in your conversation or your continuation." % (records, records, records))

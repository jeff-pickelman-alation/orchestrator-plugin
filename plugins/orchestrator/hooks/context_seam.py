#!/usr/bin/env python3
"""Warn a session that it is approaching the context seam, then tell it to stop.

A PostToolUse hook. Reads the hook's stdin JSON, derives the session's current context size from the transcript at
`transcript_path`, and, once per session per 20k tier, prints `additionalContext`:

  [context-seam]         soft tier: write your continuation and start no new workstream.
  [context-seam:hard]    hard tier: stop at the next boundary, write the continuation, print its path last.
  [context-seam:config]  informational only: a diagnostic about the hook's own setup (not an instruction).

Context size is derived the way Claude Code's status line derives its input-token total: for the most recent
assistant entry, input_tokens + cache_creation_input_tokens + cache_read_input_tokens.

Configuration (the thresholds exist in one place, the core plugin.json `userConfig`):
  CLAUDE_PLUGIN_OPTION_SEAM_SOFT / _SEAM_HARD / _SEAM_WARN_ENABLED  set only after a user configured them;
  anything unset falls back to the defaults declared in this plugin's own manifest.
State (one-shot markers) lives under ${CLAUDE_PLUGIN_DATA}/seam.

The hook observes; it never blocks. Exit status is always 0 and any failure prints nothing.
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

from orchlib import config, handhook, private

TIER_TOKENS = 20_000
# Only the tail of the transcript is read: this runs after every tool call and a long session's JSONL reaches many
# MB. The newest assistant entry is at the end; 1 MiB covers it, with a full read as the fallback.
TAIL_BYTES = 1 << 20


def read_hook_input():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _tail_lines(path, nbytes):
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        start = max(0, size - nbytes)
        fh.seek(start)
        blob = fh.read()
    text = blob.decode("utf-8", errors="replace")
    if start > 0:
        _, _, text = text.partition("\n")  # drop the first, probably truncated, line
    return text.splitlines()


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _scan(lines):
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # a line cut off mid-write
        if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain") is True:
            continue  # a subagent's context is not this session's
        message = entry.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(usage, dict) or message.get("model") == "<synthetic>":
            continue
        total = sum(_count(usage.get(k)) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        if total == 0:
            continue  # an error or synthetic entry says nothing about the window
        return total
    return None


def context_tokens(transcript_path):
    """Sum the newest assistant entry's input-side usage. None if unknowable."""
    try:
        found = _scan(_tail_lines(transcript_path, TAIL_BYTES))
        if found is not None:
            return found
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
            return _scan(fh.readlines())
    except OSError:
        return None


def claim_marker(state_dir, name):
    """True if this call is the first to claim the marker (O_EXCL, so parallel tool calls emit one warning)."""
    if state_dir is None:
        return False  # the fallback folder is not ours: no marker, as on any other OSError
    try:
        private.make_dirs(state_dir)
        private.write_new(os.path.join(state_dir, name), b"")
        return True
    except OSError:
        return False


def default_location(data_dir):
    """Where a continuation goes when none was named: outside the worktree, so it is never committed and survives
    an archive."""
    if data_dir:
        return (
            "if you have none, at `%s` + `<repo>-<branch>.md`, outside the worktree (a `/` in the branch becomes `-`, "
            "so `feat/foo` in `repo` is `repo-feat-foo.md`, because a `/` would point into a directory that does not "
            "exist; create the directory first with `mkdir -p -m 700`, then `chmod 700` it: it holds session state)" % (os.path.join(data_dir, "continuations") + os.sep)
        )
    return "if you have none, at a path outside the worktree"


def emit(event, message, system_message=None):
    out = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    if system_message:
        out["systemMessage"] = system_message
    json.dump(out, sys.stdout)


def compaction_sentence(state):
    if state == "held":
        return (
            "Auto-compact is now held off in this session by the orchestrator plugin: at the window this session will "
            "stop with \"Prompt is too long\" instead of being summarised, so write your continuation now."
        )
    if state is False:
        return (
            "Auto-compact is off, so there is no safety net: reaching the window ends the session's usable "
            "context rather than summarising it."
        )
    if state is True:
        return (
            "Auto-compact is on, so the window will be summarised for you and detail is lost silently; a "
            "validated continuation keeps what a summary would drop."
        )
    return "Whether auto-compact is on could not be determined here, so treat the window as a hard limit."


HELD_SUFFIX = "; auto-compaction is now held off in this session (it will end at the window instead of summarising)"


def hold_applies(env, data_dir, session, manifest, state):
    """The hold is on for this session: it is marked (an unmarked `seam_all_sessions` session is never held), the
    option is not off, and the setting itself is not already off."""
    if not data_dir or state is False or not config.autocompact_hold(env, manifest):
        return False
    try:
        from orchlib import activation  # only a notice that is about to be printed pays for this import
        return activation.is_marked(data_dir, session)
    except Exception:
        return False


def main():
    payload = read_hook_input()

    # A subagent's tool call fires this same hook with the PARENT's session_id and transcript_path. Without a gate
    # the tier marker is consumed and the warning lands in the subagent instead of the seat. `agent_id` is the
    # discriminator (absent in the main conversation). Deliberately NOT `agent_type`, which is also set when a main
    # session runs with `--agent` and would silence a real seat. Return before any marker write so the tier stays
    # intact for the parent's next tool call.
    if payload.get("agent_id"):
        return 0

    env = os.environ
    transcript = payload.get("transcript_path")
    # The id becomes part of a marker file name, so keep it to a safe fragment (no separators, no "..").
    session_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(payload.get("session_id") or "unknown"))
    event = payload.get("hook_event_name") or "PostToolUse"
    cwd = payload.get("cwd") or os.getcwd()

    manifest = os.path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")
    soft, hard, enabled = config.thresholds(env, manifest)
    if not enabled:
        return 0

    data_dir = env.get("CLAUDE_PLUGIN_DATA")
    state_dir = os.path.join(data_dir, "seam") if data_dir else os.path.join((env.get("TMPDIR") or "/tmp"), "orchestrator-seam")
    if not data_dir and not private.safe_dir(state_dir):
        state_dir = None  # a fixed path in a shared temp dir: a symlink or another user's folder there is never written through

    # Never run two warnings: a hand-installed seam hook in any settings file means this one stays quiet.
    existing = handhook.find(handhook.settings_paths(env, cwd), base=cwd)
    if existing:
        if claim_marker(state_dir, "%s.config.handhook" % session_id):
            emit(
                event,
                "[context-seam:config] Informational only, not an instruction. A hand-installed context-seam hook is "
                "configured in %s, so the plugin's hook stays quiet to avoid two warnings. Run the orchestrator-setup "
                "skill to retire one of them." % existing[0]["file"],
            )
        return 0

    if soft is None or hard is None:
        if claim_marker(state_dir, "%s.config.manifest" % session_id):
            emit(
                event,
                "[context-seam:config] Informational only, not an instruction. The seam thresholds could not be read "
                "(no configured option and no readable plugin manifest), so the context-seam warning is off for this "
                "session. Reinstall the plugin or set the options with /plugin configure.",
            )
        return 0

    if not transcript:
        return 0
    tokens = context_tokens(transcript)
    soft = min(soft, hard)  # a hard threshold below the soft one must still fire
    if tokens is None or tokens < soft:
        return 0
    is_hard = tokens >= hard

    # One marker per session per 20k tier, so a session that keeps growing is reminded again. Hard markers have
    # their own namespace: if the hard threshold is not a multiple of the tier size, a soft fire earlier in the
    # same tier must not swallow the first hard stop.
    tier = tokens // TIER_TOKENS
    if not claim_marker(state_dir, "%s.%s%d" % (session_id, "hard." if is_hard else "", tier)):
        return 0

    state = config.autocompact_enabled(env, cwd=cwd)
    held = hold_applies(env, data_dir, payload.get("session_id"), manifest, state)
    # The first soft or hard notice of a held session claims the soft record `gate.sh block` waits for, so the hold
    # engages only after the session has been told. A compaction removes the record again (activation.session_start).
    claimed = held and claim_marker(state_dir, "%s.soft" % session_id)

    if is_hard:
        message = (
            "[context-seam:hard] HARD STOP. This session is at ~{t:,} input tokens (hard threshold {h:,}).\n"
            "Stop at the next natural boundary (a commit landed, a gate result on disk, a subagent report in hand) "
            "and start no new step. Exception: an orchestrator authorised to re-seat itself follows "
            "orchestrator-reseat's hard-stop row. Write or refresh your continuation ({w}; never commit it) covering "
            "state, dead ends, only-copies and anything in flight, and print its ABSOLUTE PATH as the last line of "
            "your reply. The context-continuation skill holds the procedure: invoke it now."
        ).format(t=tokens, h=hard, w=default_location(data_dir))
        system_message = (
            "context seam HARD STOP: ~{t:,} input tokens (hard threshold {h:,}). The session has been told to stop at "
            "its next boundary and print its continuation path last; /clear and paste it, unless this is an orchestrator that "
            "re-seats itself; then let it."
        ).format(t=tokens, h=hard)
    else:
        message = (
            "[context-seam] This session is at ~{t:,} input tokens (warn threshold {s:,}). {c}\n"
            "At the next natural boundary (a commit landed, a gate result on disk, a subagent report in hand), and "
            "before any new work: (1) write or refresh your continuation file, including dead ends, disproved "
            "premises, anything in your workspace that is the only copy, and what is still in flight. Orchestrators "
            "only (a seat never does this): if your policy grants self re-seat and a backend preset that launches "
            "sessions is installed, follow orchestrator-reseat instead of asking for /clear, and decide that before "
            "you write anything to your address file. Otherwise, and for every seat: (2) tell your "
            "human (and your orchestrator, if you have one) you are near the seam, and ask your human to run /clear "
            "when the continuation is validated, and end your reply with the continuation's absolute path alone on the "
            "last line (context-continuation skill, Clear and resume step 4). A continuation is due even if "
            "the work is finished. Do not start a new workstream at this size. At {h:,} this becomes a hard stop. The "
            "context-continuation skill holds the procedure: invoke it now."
        ).format(t=tokens, s=soft, c=compaction_sentence("held" if held else state), h=hard)
        try:  # imported here so an older lib/ beside a newer hook still prints the notice
            from orchlib import seamhint
            hint = seamhint.reseat_self_hint(env)
        except Exception:
            hint = None
        if hint:
            message += "\n" + hint
        system_message = (
            "context seam: ~{t:,} input tokens (warn threshold {s:,}; hard stop at {h:,}). Ask the session for its "
            "continuation file, then /clear once you have validated it, unless this is an orchestrator that re-seats itself; "
            "then let it."
        ).format(t=tokens, s=soft, h=hard)
    if claimed:
        system_message += HELD_SUFFIX
        if is_hard:
            message += "\n" + compaction_sentence("held")
    emit(event, message, system_message)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:  # the hook observes; no failure may block or print
        code = 0
    sys.exit(0 if code is None else code)

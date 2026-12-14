"""`orch-cache-ttl`: choose a seat's prompt-cache TTL, and check what a session actually wrote.

`set` merges the TTL keys into the seat's worktree `.claude/settings.local.json` (through `settingsmerge`, the one
writer) and, when asked, records `cache-ttl=<value>` on the seat's roster row. Claude Code reads that file at start and
again before a turn, so the next turn of a running session switches, and a re-seat in the same worktree needs nothing.
`promptCacheTtl` covers the main conversation only and `subagentPromptCacheTtl` covers subagents, so each is its own
bucket here.

`check` is read-only: it tallies the newest session transcript of a folder, main conversation and subagents apart,
counting each request once (a streamed message is logged more than once under one `message.id` and `requestId`).
A 1h seat shows `write_5m=0`; a managed setting or `FORCE_PROMPT_CACHING_5M` that overrides the file shows as 5m writes.
"""
import glob
import json
import os
import re

from orchlib import address, checkin, config, roster, settingsmerge

MAX_NAME = 200
_ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z?\Z", re.ASCII)


def _ttl(value, flag):
    if value not in settingsmerge.CACHE_TTLS:
        raise address.BadInput("%s must be one of %s, got %r" % (flag, ", ".join(settingsmerge.CACHE_TTLS), value))
    return value


def _folder(path):
    if not path or not os.path.isdir(path):
        raise address.BadInput("--path is not a directory: %s" % path)
    return os.path.abspath(path)


def roster_value(main, sub):
    """What `cache-ttl=` records: the main TTL, with the subagents' when it differs."""
    return main if main == sub else "%s,subagents=%s" % (main, sub)


def _require_seat(records, seat):
    if (roster.read(records) or roster.Roster()).seat(seat) is None:
        raise roster.EditRefused("no seat named %r" % seat)


def _record(records, seat, value):
    """Set `cache-ttl=` on the seat's row under the records lock; roster.EditRefused when there is no such seat."""
    with address.locked(records):
        r = roster.read(records) or roster.Roster()
        roster.set_seat(r, seat, {"cache-ttl": value})
        roster.check_edit(r)
        roster.write_locked(records, r)


def set_ttl(env, path, ttl, subagents=None, records=None, seat=None):
    """Apply `ttl` (and `subagents`, default the same) to the folder at `path`. Returns the lines to print. The
    write's backup of the old file goes under the Claude config dir, never beside the target, where it would show in
    the work tree's `git status`. Raises
    address.BadInput for a bad value or folder, settingsmerge.Refused for a file or repo it will not touch,
    settingsmerge.WriteFailed, roster.EditRefused when `seat` has no row (checked before anything is written)."""
    main = _ttl(ttl, "--ttl")
    sub = _ttl(subagents, "--subagents") if subagents is not None else main
    if (records is None) != (seat is None):
        raise address.BadInput("--dir and --seat go together")
    folder = _folder(path)
    if records is not None:
        _require_seat(records, seat)
    (target, old, new), = settingsmerge.plan_cache_ttl(folder, main, sub)
    lines = []
    if old != new:
        ignore = settingsmerge.plan_local_settings_ignore(folder)  # may refuse, so before anything is written
        backups = os.path.join(config.config_dir(env), "orchestrator-backups", "cache-ttl")
        settingsmerge.apply_edit(target, old, new, settingsmerge.verify_json(new), managed=[], backup_dir=backups)
        # after the write, so a write that fails leaves the clone's exclude file alone; the file is ignored before
        # anything can run `git status` again
        if ignore is not None:
            settingsmerge.add_exclude_line(*ignore)
        lines.append("wrote %s: main=%s subagents=%s (5m is Claude Code's default, so its keys are removed)" % (
            settingsmerge.LOCAL_SETTINGS_REL, main, sub))
    else:
        lines.append("unchanged %s" % settingsmerge.LOCAL_SETTINGS_REL)
    if records is not None:
        _record(records, seat, roster_value(main, sub))
        lines.append("roster: %s cache-ttl=%s" % (seat, roster_value(main, sub)))
    return lines


# ------------------------------------------------------------------------------------------------------- check

def project_dir_name(folder):
    """Claude Code's folder name under `projects/` for a working folder: every character outside [A-Za-z0-9] is a `-`."""
    return re.sub(r"[^A-Za-z0-9]", "-", folder)


def newest_transcript(env, folder):
    """The newest top-level session transcript for `folder` (tried as given and as its realpath), or None."""
    projects = os.path.join(config.config_dir(env), "projects")
    best = None
    for spelling in dict.fromkeys((os.path.abspath(folder), os.path.realpath(folder))):
        name = project_dir_name(spelling)
        # a name past MAX_NAME may be cut and given a suffix by Claude Code (not observed here), so its prefix matches too
        pattern = glob.escape(name) if len(name) <= MAX_NAME else glob.escape(name[:MAX_NAME]) + "*"
        for path in glob.glob(os.path.join(glob.escape(projects), pattern, "*.jsonl")):
            if best is None or os.path.getmtime(path) > os.path.getmtime(best):
                best = path
    return best


def _since(text):
    if text is None:
        return None
    if not _ISO.match(text):
        raise address.BadInput("--since must be an ISO UTC time like 2026-12-14T10:00:00Z, got %r" % text)
    return text[:19]


def tally(files, seen, since=None):
    """{requests, write_5m, write_1h, unsplit, read} over the assistant lines of `files`; a (message id, request id) already in
    `seen` is skipped, and a line stamped before `since` (compared on the UTC second) is not counted."""
    out = {"requests": 0, "write_5m": 0, "write_1h": 0, "unsplit": 0, "read": 0}
    for path in files:
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "assistant":
                    continue
                message = entry.get("message")
                usage = message.get("usage") if isinstance(message, dict) else None
                if not isinstance(message, dict) or not isinstance(usage, dict):
                    continue
                stamp = entry.get("timestamp")
                if since and not (isinstance(stamp, str) and stamp[:19] >= since):
                    continue
                key = (message.get("id"), entry.get("requestId"))
                if key != (None, None):  # a line with neither id cannot be a repeat of another
                    if key in seen:
                        continue
                    seen.add(key)
                made = usage.get("cache_creation")
                made = made if isinstance(made, dict) else {}
                out["requests"] += 1
                if not made:  # no per-TTL split (an older build): the flat total is writes of an unknown TTL
                    out["unsplit"] += checkin.count_or_none(usage.get("cache_creation_input_tokens")) or 0
                out["write_5m"] += (checkin.count_or_none(made.get("ephemeral_5m_input_tokens")) or 0)
                out["write_1h"] += (checkin.count_or_none(made.get("ephemeral_1h_input_tokens")) or 0)
                out["read"] += (checkin.count_or_none(usage.get("cache_read_input_tokens")) or 0)
    return out


def verdict(bucket):
    if bucket["write_5m"] + bucket["write_1h"] == 0:
        return "writes of unknown TTL: no per-TTL split in the transcript" if bucket["unsplit"] else "no cache writes"
    if bucket["write_5m"] == 0:
        return "1h only"
    if bucket["write_1h"] == 0:
        return "5m only"
    return "mixed: %d%% of write tokens are 1h" % (100 * bucket["write_1h"] // (bucket["write_5m"] + bucket["write_1h"]))


def _bucket_line(name, bucket):
    unsplit = " unsplit=%d" % bucket["unsplit"] if bucket["unsplit"] else ""
    return "%s: requests=%d write_5m=%d write_1h=%d%s read=%d (%s)" % (
        name, bucket["requests"], bucket["write_5m"], bucket["write_1h"], unsplit, bucket["read"], verdict(bucket))


def configured(folder):
    """The two TTL keys as the folder's settings file holds them, for the line that sits beside the tally."""
    path = os.path.join(folder, settingsmerge.LOCAL_SETTINGS_REL)
    try:
        data = settingsmerge.parse_settings(path, settingsmerge.read_text(path))
    except settingsmerge.Refused:
        return "unreadable"
    return " ".join("%s=%s" % (k, data.get(k, "unset")) for k in ("promptCacheTtl", "subagentPromptCacheTtl"))


def check(env, path, since=None):
    """(lines, found) for `check`: `found` is False when the folder has no session transcript yet."""
    folder = _folder(path)
    floor = _since(since)
    transcript = newest_transcript(env, folder)
    if transcript is None:
        return ["no session transcript for %s" % folder], False
    seen = set()
    main = tally([transcript], seen, floor)
    subs = sorted(glob.glob(os.path.join(glob.escape(transcript[:-len(".jsonl")]), "subagents", "*.jsonl")))
    sub = tally(subs, seen, floor)
    return ["session: %s" % os.path.basename(transcript)[:-len(".jsonl")],
            "settings: %s" % configured(folder),
            _bucket_line("main", main),
            _bucket_line("subagents (%d files)" % len(subs), sub)], True

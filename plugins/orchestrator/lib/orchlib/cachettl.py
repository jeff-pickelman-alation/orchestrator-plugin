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
import contextlib
import glob
import hashlib
import json
import os
import re

from orchlib import address, checkin, config, roster, settingsmerge

MAX_NAME = 200


def _ttl(value, flag):
    if value not in settingsmerge.CACHE_TTLS:
        raise address.BadInput("%s must be one of %s, got %r" % (flag, ", ".join(settingsmerge.CACHE_TTLS), value))
    return value


def _folder(path, env):
    if not path or not os.path.isdir(path):
        raise address.BadInput("--path is not a directory: %s" % path)
    if config.too_broad_worktree(path, env):
        raise address.BadInput("--path covers every project (the home folder, the config folder, / or a folder above "
                               "one): %s" % path)
    return os.path.abspath(path)


class Partial(Exception):
    """The settings file was written and a later step (the exclude line, the roster row) was not. `lines` are what the
    run did print-worthy before the failure; a re-run reconciles."""

    def __init__(self, lines, message):
        Exception.__init__(self, message)
        self.lines = lines


def wider_scope_notes(env, folder, main, sub):
    """`note:` lines for a bucket asked for `unset` whose key a wider settings file (the user's, or the folder's
    committed `.claude/settings.json`) sets to 1h, and for any request below 1h while `ENABLE_PROMPT_CACHING_1H` is set
    in `env`: removing the local key leaves those in force. A `5m` request is written out and needs neither."""
    out = []
    for label, path in (("your user settings.json", settingsmerge.user_settings_path(env)),
                        ("the folder's .claude/settings.json", os.path.join(folder, ".claude", "settings.json"))):
        data = config.load_json_object(path) or {}
        for bucket, ttl, key in (("main", main, "promptCacheTtl"), ("subagents", sub, "subagentPromptCacheTtl")):
            if ttl == "unset" and data.get(key) == "1h":
                out.append("note: %s sets %s=1h, so the %s bucket stays on 1h here" % (label, key, bucket))
    if env.get("ENABLE_PROMPT_CACHING_1H") and (main != "1h" or sub != "1h"):
        out.append("note: ENABLE_PROMPT_CACHING_1H is set in this command's environment (a seat's own may differ) and "
                   "may keep 1h writes whatever the file says; run `check` after the seat's next turn")
    return out


def roster_value(main, sub):
    """What `cache-ttl=` records: the main value, with the subagents' when it differs."""
    return main if main == sub else "%s,subagents=%s" % (main, sub)


def _seat_row(records, seat):
    row = (roster.read(records) or roster.Roster()).seat(seat)
    if row is None:
        raise roster.EditRefused("no seat named %r" % seat)
    return row


def _record_dry_run(records, seat, value):
    """The roster edit `_record` will make, applied to a copy in memory: whatever would refuse it refuses now."""
    r = roster.read(records) or roster.Roster()
    roster.set_seat(r, seat, {"cache-ttl": value})
    roster.check_edit(r)


def _record(records, seat, value):
    """Set `cache-ttl=` on the seat's row; the caller holds the records lock."""
    r = roster.read(records) or roster.Roster()
    roster.set_seat(r, seat, {"cache-ttl": value})
    roster.check_edit(r)
    roster.write_locked(records, r)


def _backup_dir(env, folder):
    """A backup folder of this worktree's own, so one worktree's old settings never sit among another's."""
    real = os.path.realpath(folder)
    tag = "%s-%s" % (re.sub(r"[^A-Za-z0-9]", "-", os.path.basename(real))[:40],
                     hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:10])
    return os.path.join(config.config_dir(env), "orchestrator-backups", "cache-ttl", tag)


def _resolve_path(path, records, seat):
    """(path, notes): `path` as given, or the seat row's `worktree=` when there is none; a `--path` that is not that
    worktree is refused, so the roster never records a TTL for another folder."""
    notes = []
    if records is None:
        return path, notes
    worktree = _seat_row(records, seat).get("worktree")
    if not worktree:
        if not path:
            raise address.BadInput("seat %r has no worktree= on its row: give --path" % seat)
        notes.append("note: seat %s has no worktree= on its row, so --path was not checked against it" % seat)
    elif not path:
        path = worktree
    elif os.path.realpath(path) != os.path.realpath(worktree):
        raise address.BadInput("--path %s is not seat %s's worktree %s" % (path, seat, worktree))
    return path, notes


def set_ttl(env, path, ttl, subagents=None, records=None, seat=None, idle_compaction=None, plan=False):
    """Apply `ttl` (and `subagents`, default the same) to the folder at `path`. Returns the lines to print; with `plan`
    it writes nothing (no settings, exclude or roster) and returns the diff and the other steps it would take. The
    write's backup of the old file goes under the Claude config dir, never beside the target, where it would show in
    the work tree's `git status`. Raises address.BadInput for a bad value or folder, settingsmerge.Refused for a file
    or repo it will not touch, settingsmerge.WriteFailed, and roster.EditRefused when `seat` has no row. Everything
    that can be known to fail (the target's identity, the exclude file, the roster edit) is checked before the settings
    are written; a failure after it is a `Partial` that still carries the printed lines, and a re-run reconciles."""
    main = _ttl(ttl, "--ttl")
    sub = _ttl(subagents, "--subagents") if subagents is not None else main
    if idle_compaction not in (None, "off"):
        raise address.BadInput("--idle-compaction must be off, got %r" % idle_compaction)
    if (records is None) != (seat is None):
        raise address.BadInput("--dir and --seat go together")
    path, lines = _resolve_path(path, records, seat)
    folder = _folder(path, env)
    (target, old, new), = settingsmerge.plan_cache_ttl(folder, main, sub, idle_compaction == "off")
    if os.path.realpath(target) != os.path.join(os.path.realpath(folder), settingsmerge.LOCAL_SETTINGS_REL):
        raise settingsmerge.Refused("%s resolves to %s, outside this folder's own %s; nothing was changed" % (
            target, os.path.realpath(target), settingsmerge.LOCAL_SETTINGS_REL))
    managed = settingsmerge.managed_paths(None)
    settingsmerge.refuse_managed([(target, old, new)], managed)
    # a settings file that will exist is ignored whether or not this run changes it, so a run after a failed exclude
    # write repairs the work tree; the plan may refuse (a tracked file), so it comes before any write
    ignore = settingsmerge.plan_local_settings_ignore(folder) if new is not None else None
    if ignore is not None:
        settingsmerge.check_exclude_writable(ignore[0])
    value = roster_value(main, sub)
    locking = address.locked(records) if records is not None else contextlib.nullcontext()
    with locking:
        if records is not None:
            _record_dry_run(records, seat, value)
        notes = _notes(env, folder, main, sub, idle_compaction, old, target)
        if plan:
            return lines + _plan_lines(target, old, new, ignore, seat, value) + notes
        lines.extend(notes)
        if old != new:
            backup = settingsmerge.apply_edit(target, old, new, settingsmerge.verify_json(new), managed=managed,
                                              backup_dir=_backup_dir(env, folder))
            lines.insert(0, "wrote %s: main=%s subagents=%s" % (target, main, sub))
            if backup:
                lines.insert(1, "backup: %s" % backup)
        else:
            lines.insert(0, "unchanged %s" % target)
        failed = []
        if ignore is not None:
            try:
                if settingsmerge.add_exclude_line(*ignore):
                    lines.append("git exclude: added %s to %s" % (ignore[1], ignore[0]))
            except settingsmerge.WriteFailed as exc:
                failed.append(("exclude", exc))
        if records is not None:
            try:
                _record(records, seat, value)
                lines.append("roster: %s cache-ttl=%s" % (seat, value))
            except (roster.EditRefused, roster.RosterError, OSError) as exc:
                failed.append(("roster", exc))
    if failed:
        raise Partial(lines, "settings written; %s not: %s" % (
            "/".join(name for name, _ in failed), "; ".join(str(exc) for _, exc in failed)))
    return lines


def _notes(env, folder, main, sub, idle_compaction, old, target):
    out = wider_scope_notes(env, folder, main, sub)
    held = settingsmerge.parse_settings(target, old).get("idleCompaction")
    if main == "unset" and idle_compaction is None and held is False:
        out.append("note: idleCompaction=false stays in the file: this command cannot tell whether it or you wrote it; "
                   "remove it by hand if you want idle compaction back")
    return out


def _plan_lines(target, old, new, ignore, seat, value):
    out = ["plan (nothing is written):"]
    if old == new:
        out.append("settings: no change to %s" % target)
    else:
        out.append("settings: %s" % target)
        out.extend(settingsmerge.diff(target, old, new).splitlines())
    if ignore is not None:
        out.append("git exclude: %s would get the line %s (when it is not already there)" % ignore)
    if seat is not None:
        out.append("roster: %s cache-ttl=%s" % (seat, value))
    return out


# ------------------------------------------------------------------------------------------------------- check

def project_dir_name(folder):
    """Claude Code's folder name under `projects/` for a working folder: every character outside [A-Za-z0-9] is a `-`
    (two for a character outside the Basic Multilingual Plane, as a per-UTF-16-unit replace would give; not observed)."""
    return re.sub(r"[^A-Za-z0-9]", "-", re.sub("[\U00010000-\U0010ffff]", "--", folder))


def _cwd_of(path):
    """The `cwd` the first line of a transcript that has one names, or None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("cwd"), str):
                    return entry["cwd"]
    except OSError:
        pass
    return None


def newest_transcript(env, folder):
    """The newest top-level session transcript for `folder` (tried as given and as its realpath), or None. A folder
    name past MAX_NAME may be cut and given a suffix by Claude Code (not observed here), so its prefix is matched too,
    and a transcript whose own `cwd` names another folder never counts: two folders can share a name (`a-b` and `a/b`) or a long prefix."""
    projects = os.path.join(config.config_dir(env), "projects")
    best = None
    spellings = tuple(dict.fromkeys((os.path.abspath(folder), os.path.realpath(folder))))
    for spelling in spellings:
        name = project_dir_name(spelling)
        cut = len(name) > MAX_NAME
        pattern = glob.escape(name[:MAX_NAME]) + "*" if cut else glob.escape(name)
        for path in glob.glob(os.path.join(glob.escape(projects), pattern, "*.jsonl")):
            cwd = _cwd_of(path)
            if (cut or cwd is not None) and cwd not in spellings:
                continue  # another folder whose name maps to the same dashes (`a-b` and `a/b`)
            if best is None or os.path.getmtime(path) > os.path.getmtime(best):
                best = path
    return best


def _since(text):
    if text is None:
        return None
    if not roster.valid_iso(text):
        raise address.BadInput("--since must be a UTC time like 2026-12-14T10:00:00Z, got %r" % text)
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
    extra = ", plus %d tokens of unknown TTL" % bucket["unsplit"] if bucket["unsplit"] else ""
    if bucket["write_5m"] + bucket["write_1h"] == 0:
        return "writes of unknown TTL: no per-TTL split in the transcript" if bucket["unsplit"] else "no cache writes"
    if bucket["write_5m"] == 0:
        return "1h only" + extra
    if bucket["write_1h"] == 0:
        return "5m only" + extra
    return "mixed: %d%% of write tokens are 1h%s" % (
        100 * bucket["write_1h"] // (bucket["write_5m"] + bucket["write_1h"]), extra)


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
    folder = _folder(path, env)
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

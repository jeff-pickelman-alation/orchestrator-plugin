"""`orch-cache-ttl`: choose a seat's prompt-cache TTL, and check what a session actually wrote.

`plan` and `apply` merge the TTL keys into the seat's worktree `.claude/settings.local.json` (through `settingsmerge`,
the one writer) and, when asked, record `cache-ttl=<value>` on the seat's roster row. They follow `orch-settings-merge`:
`plan` reads, prints the diffs and a `fingerprint:` line (a hash over everything it read and would write) and changes
nothing; `apply` needs that fingerprint, recomputes everything under the records lock and refuses (`Stale`, nothing
touched) when anything differs. Claude Code reads the settings file at start and again before a turn, so the next turn of
a running session switches, and a re-seat in the same worktree needs nothing. `promptCacheTtl` covers the main
conversation only and `subagentPromptCacheTtl` covers subagents, so each is its own bucket here.

The first `apply` on a folder records the prior state of the three keys this command manages (a small JSON file in the
folder's backup directory), and `unset` returns the folder to that record, so a setting the person made by hand before
survives the reset.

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

from orchlib import address, config, private, roster, settingsmerge

MAX_NAME = 200
RECORD_NAME = "prior-state.json"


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
    """A later step (the exclude line, the roster row, the record) failed after the run began writing. `lines` are what
    the run did print-worthy before the failure; a re-run reconciles."""

    def __init__(self, lines, message):
        Exception.__init__(self, message)
        self.lines = lines


def wider_scope_notes(env, folder, main, sub):
    """`note:` lines for a bucket asked for `unset` whose key a wider settings file (the user's, or the folder's
    committed `.claude/settings.json`) sets to 1h, for `unset` while `ENABLE_PROMPT_CACHING_1H` is truthy in `env`, and
    for a 1h request while `FORCE_PROMPT_CACHING_5M` is. A `5m` request is written out, and a bucket setting outranks
    ENABLE_PROMPT_CACHING_1H (per the Claude Code docs, not retested), so it needs no note."""
    out = []
    for label, path in (("your user settings.json", settingsmerge.user_settings_path(env)),
                        ("the folder's .claude/settings.json", os.path.join(folder, ".claude", "settings.json"))):
        data = config.load_json_object(path) or {}
        for bucket, ttl, key in (("main", main, "promptCacheTtl"), ("subagents", sub, "subagentPromptCacheTtl")):
            if ttl == "unset" and data.get(key) == "1h":
                out.append("note: %s sets %s=1h, so the %s bucket stays on 1h here" % (label, key, bucket))
    if config._truthy(env.get("ENABLE_PROMPT_CACHING_1H")) and "unset" in (main, sub):
        out.append("note: ENABLE_PROMPT_CACHING_1H is set in this command's environment (a seat's own may differ) and "
                   "may keep 1h writes whatever the file says; run `check` after the seat's next turn")
    if config._truthy(env.get("FORCE_PROMPT_CACHING_5M")) and "1h" in (main, sub):
        out.append("note: FORCE_PROMPT_CACHING_5M is set in this command's environment (a seat's own may differ) and "
                   "overrides the file, so 1h writes will not happen there; run `check` after the seat's next turn")
    return out


def roster_value(main, sub):
    """What `cache-ttl=` records: the main value, with the subagents' when it differs."""
    return main if main == sub else "%s,subagents=%s" % (main, sub)


def _backup_dir(env, folder):
    """A backup folder of this worktree's own, so one worktree's old settings never sit among another's."""
    real = os.path.realpath(folder)
    tag = "%s-%s" % (re.sub(r"[^A-Za-z0-9]", "-", os.path.basename(real))[:40],
                     hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:10])
    return os.path.join(config.config_dir(env), "orchestrator-backups", "cache-ttl", tag)


def record_path(env, folder):
    return os.path.join(_backup_dir(env, folder), RECORD_NAME)


def _load_record(env, folder):
    """The prior-state record of `folder` ({key: value} of the managed keys that were there), or None."""
    path = record_path(env, folder)
    text = settingsmerge.read_text(path)
    if text is None:
        return None
    try:
        prior = json.loads(text)["prior"]
        if isinstance(prior, dict):
            return prior
    except (ValueError, KeyError, TypeError):
        pass
    raise settingsmerge.Refused("%s is not a prior-state record this command wrote; fix or remove it, nothing was "
                                "changed" % path)


def _render_record(folder, data):
    keys = settingsmerge.TTL_KEYS + (settingsmerge.IDLE_KEY,)
    return json.dumps({"folder": os.path.realpath(folder), "prior": {k: data[k] for k in keys if k in data}},
                      indent=2, sort_keys=True) + "\n"


def _resolve_path(path, row, seat):
    """(path, notes): `path` as given, or the seat row's `worktree=` when there is none; a `--path` that is not that
    worktree is refused, so the roster never records a TTL for another folder. `row` is None without a seat."""
    notes = []
    if row is None:
        return path, notes
    worktree = row.get("worktree")
    if not worktree:
        if not path:
            raise address.BadInput("seat %r has no worktree= on its row: give --path" % seat)
        notes.append("note: seat %s has no worktree= on its row, so --path was not checked against it" % seat)
    elif not path:
        path = worktree
    elif os.path.realpath(path) != os.path.realpath(worktree):
        raise address.BadInput("--path %s is not seat %s's worktree %s" % (path, seat, worktree))
    return path, notes


class Prepared(object):
    """Everything one run reads and would write, computed with nothing written. `fingerprint` hashes it."""


def prepare(env, path, ttl, subagents=None, records=None, seat=None, idle_compaction=None):
    """Read everything and decide every step, writing nothing and taking no lock. Raises address.BadInput for a bad value
    or folder, settingsmerge.Refused for a file or repo it will not touch (everything known to fail is refused here, so
    the plan refuses what the apply would), and roster.EditRefused when `seat` has no row."""
    main = _ttl(ttl, "--ttl")
    sub = _ttl(subagents, "--subagents") if subagents is not None else main
    if idle_compaction not in (None, "off"):
        raise address.BadInput("--idle-compaction must be off, got %r" % idle_compaction)
    if idle_compaction == "off" and main != "1h":
        raise address.BadInput("--idle-compaction off needs --ttl 1h: idle compaction only runs on a 1h cache")
    if (records is None) != (seat is None):
        raise address.BadInput("--dir and --seat go together")
    p = Prepared()
    p.main, p.sub, p.idle_off, p.seat, p.records = main, sub, idle_compaction == "off", seat, records
    p.value = roster_value(main, sub)
    row, r = None, None
    if records is not None:
        r = roster.read(records) or roster.Roster()
        row = r.seat(seat)
        if row is None:
            raise roster.EditRefused("no seat named %r" % seat)
        row = dict(row)
    path, p.lines = _resolve_path(path, row, seat)
    p.folder = _folder(path, env)
    p.env = env
    p.record = record_path(env, p.folder)
    prior = _load_record(env, p.folder)
    (p.target, p.old, p.new), = settingsmerge.plan_cache_ttl(p.folder, main, sub, p.idle_off, prior)
    p.expect_real = os.path.join(os.path.realpath(p.folder), settingsmerge.LOCAL_SETTINGS_REL)
    if os.path.realpath(p.target) != p.expect_real:
        raise settingsmerge.Refused("%s resolves to %s, outside this folder's own %s; nothing was changed" % (
            p.target, os.path.realpath(p.target), settingsmerge.LOCAL_SETTINGS_REL))
    p.managed = settingsmerge.managed_paths(None)
    settingsmerge.refuse_managed([(p.target, p.old, p.new)], p.managed)
    data = settingsmerge.parse_settings(p.target, p.old)
    p.wrote = p.old != p.new
    if p.wrote and not settingsmerge.writable(p.target):
        raise settingsmerge.Refused("%s is not writable; nothing was changed" % p.target)
    # a record is made by the first apply that sets something, and used up by a reset of both buckets
    resets = main == "unset" and sub == "unset" and not p.idle_off
    p.prior = prior
    p.record_new = _render_record(p.folder, data) if prior is None and not resets else None
    p.record_delete = prior is not None and resets
    if p.record_new is not None or p.record_delete:
        if not settingsmerge.writable(p.record):
            raise settingsmerge.Refused("%s is not writable; nothing was changed" % p.record)
    if p.wrote and p.old is not None and not settingsmerge.writable(_backup_dir(env, p.folder)):
        raise settingsmerge.Refused("%s is not writable; nothing was changed" % _backup_dir(env, p.folder))
    # the exclude line goes in only when this run writes the file or the file already holds a key this command owns:
    # an untracked file of the person's that the run leaves alone is not hidden clone-wide
    p.ignore = None
    owns = any(k in data for k in settingsmerge.TTL_KEYS)
    if p.wrote or owns:
        planned = settingsmerge.plan_local_settings_ignore(p.folder)
        if planned is not None:
            exclude, line = planned
            settingsmerge.check_exclude_writable(exclude)
            before = settingsmerge.read_text(exclude)
            if line in (before or "").splitlines():
                raise settingsmerge.Refused("%s already holds %s and git still does not ignore %s; nothing was "
                                            "changed" % (exclude, line, settingsmerge.LOCAL_SETTINGS_REL))
            p.ignore = (exclude, line, before)
    if records is not None:
        if not settingsmerge.writable(roster.path(records)):
            raise settingsmerge.Refused("%s is not writable; nothing was changed" % roster.path(records))
        roster.set_seat(r, seat, {"cache-ttl": p.value})
        roster.check_edit(r)
    p.notes = _notes(env, p, data)
    p.fingerprint = _fingerprint(p, row)
    return p


def _exclude_new(ignore):
    exclude, line, before = ignore
    return (before or "") + ("" if not before or before.endswith("\n") else "\n") + line + "\n"


def _fingerprint(p, row):
    """The one value `plan` prints: a hash over the request, every file read and the exact bytes `apply` writes."""
    inputs = [p.target, p.record] + list(p.managed)
    edits = [(p.target, p.old, p.new)]
    if p.ignore is not None:
        inputs.append(p.ignore[0])
        edits.append((p.ignore[0], p.ignore[2] or "", _exclude_new(p.ignore)))
    if p.record_new is not None:
        edits.append((p.record, "", p.record_new))
    what = ["orch-cache-ttl", "main=" + p.main, "subagents=" + p.sub, "idle-off=%d" % p.idle_off,
            "folder=" + p.folder, "real-folder=" + os.path.realpath(p.folder),
            "records=" + (os.path.realpath(p.records) if p.records is not None else "-"), "seat=%s" % (p.seat or "-"),
            "row=" + json.dumps([row.get("name"), row.get("worktree"), row.get("cache-ttl")] if row else None),
            "roster=" + (p.value if p.records is not None else "-"),
            "ignore=" + json.dumps(list(p.ignore[:2]) if p.ignore else None),
            "record=%s" % ("create" if p.record_new is not None else "delete" if p.record_delete else "-")]
    return settingsmerge.combine(settingsmerge.fingerprint(inputs, what), settingsmerge.output_fingerprint(edits))


def _notes(env, p, data):
    out = wider_scope_notes(env, p.folder, p.main, p.sub)
    after = settingsmerge.parse_settings(p.target, p.new)
    if p.prior is None:
        for key, ttl in zip(settingsmerge.TTL_KEYS, (p.main, p.sub)):
            if ttl == "unset" and key in data:
                out.append("note: removed %s=%s, which this command has no record of writing" % (
                    key, json.dumps(data[key])))
    if p.main == "unset" and not p.idle_off and after.get(settingsmerge.IDLE_KEY) is False:
        out.append("note: idleCompaction=false stays in the file: this command cannot tell whether it or you wrote it; "
                   "remove it by hand if you want idle compaction back")
    return out


def _diff_lines(p):
    out = []
    if p.old == p.new:
        out.append("settings: no change to %s" % p.target)
    else:
        out.append("settings: %s" % p.target)
        out.extend(settingsmerge.diff(p.target, p.old, p.new).splitlines())
    if p.ignore is not None:
        out.append("git exclude: %s" % p.ignore[0])
        out.extend(settingsmerge.diff(p.ignore[0], p.ignore[2], _exclude_new(p.ignore)).splitlines())
    if p.record_new is not None:
        out.append("record: %s would hold the prior state of the managed keys:" % p.record)
        out.extend(p.record_new.splitlines())
    if p.record_delete:
        out.append("record: %s is removed after the keys are put back" % p.record)
    if p.records is not None:
        out.append("roster: %s cache-ttl=%s" % (p.seat, p.value))
    return out


def plan(env, path, ttl, subagents=None, records=None, seat=None, idle_compaction=None):
    """The lines `plan` prints: the diffs, the other steps, the notes and a `fingerprint:` line. Writes nothing and
    takes no lock (it does not even create the lock file); a roster write is atomic, so a read is consistent."""
    p = prepare(env, path, ttl, subagents, records, seat, idle_compaction)
    return ["plan (nothing is written):"] + p.lines + _diff_lines(p) + p.notes + ["fingerprint: %s" % p.fingerprint]


def apply(env, path, ttl, subagents=None, records=None, seat=None, idle_compaction=None, fingerprint=None):
    """Do what `plan` showed, once `fingerprint` (its value) still matches everything read again under the records
    lock; settingsmerge.Stale, with nothing touched, when it does not. Returns the lines to print (the diffs included).
    A failure after the settings step is a `Partial` that still carries the printed lines; a re-run reconciles."""
    if not fingerprint or not re.fullmatch(r"[0-9a-f]{64}", fingerprint.strip()):
        raise address.BadInput("apply needs --fingerprint <the 64 hex characters `plan` printed>; refusing to apply "
                               "unchecked")
    locking = address.locked(records) if records is not None else contextlib.nullcontext()
    with locking:
        p = prepare(env, path, ttl, subagents, records, seat, idle_compaction)
        if p.fingerprint != fingerprint.strip():
            raise settingsmerge.Stale("the files or the request changed since the plan was shown (fingerprint mismatch)")
        return _execute(p)


def _execute(p):
    lines = list(p.lines)
    failed = []
    if p.record_new is not None:
        try:
            private.make_dirs(os.path.dirname(p.record))
            private.write_replace(p.record, p.record_new.encode("utf-8"))
        except OSError as exc:
            raise settingsmerge.WriteFailed("%s: %s" % (p.record, exc))
    if p.wrote:
        backup = settingsmerge.apply_edit(p.target, p.old, p.new, settingsmerge.verify_json(p.new), managed=p.managed,
                                          backup_dir=_backup_dir(p.env, p.folder), expect_real=p.expect_real)
        lines.append("wrote %s: main=%s subagents=%s" % (p.target, p.main, p.sub))
        if backup:
            lines.append("backup: %s" % backup)
    else:
        lines.append("unchanged %s" % p.target)
    lines.extend(_diff_lines(p))
    lines.extend(p.notes)
    if p.ignore is not None:
        try:
            settingsmerge.add_exclude_line(p.ignore[0], p.ignore[1])
            lines.append("git exclude: added %s to %s" % (p.ignore[1], p.ignore[0]))
            if not settingsmerge.is_ignored(p.folder):
                failed.append(("exclude", "the line is in %s and git still shows %s" % (
                    p.ignore[0], settingsmerge.LOCAL_SETTINGS_REL)))
        except settingsmerge.WriteFailed as exc:
            failed.append(("exclude", exc))
    if p.records is not None:
        try:
            r = roster.read(p.records) or roster.Roster()
            roster.set_seat(r, p.seat, {"cache-ttl": p.value})
            roster.check_edit(r)
            roster.write_locked(p.records, r)
            lines.append("roster: %s cache-ttl=%s" % (p.seat, p.value))
        except (roster.EditRefused, roster.RosterError, OSError) as exc:
            failed.append(("roster", exc))
    if p.record_delete:
        try:
            os.unlink(p.record)
            lines.append("record: removed %s" % p.record)
        except OSError as exc:
            failed.append(("record", exc))
    if failed:
        raise Partial(lines, "settings %s; %s not: %s" % (
            "written" if p.wrote else "unchanged", "/".join(name for name, _ in failed),
            "; ".join(str(exc) for _, exc in failed)))
    return lines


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
                    out["unsplit"] += config.count_or_none(usage.get("cache_creation_input_tokens")) or 0
                out["write_5m"] += (config.count_or_none(made.get("ephemeral_5m_input_tokens")) or 0)
                out["write_1h"] += (config.count_or_none(made.get("ephemeral_1h_input_tokens")) or 0)
                out["read"] += (config.count_or_none(usage.get("cache_read_input_tokens")) or 0)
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

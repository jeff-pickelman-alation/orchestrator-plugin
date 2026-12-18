"""`orch-cache-ttl`: choose a seat's prompt-cache TTL, and check what a session actually wrote.

`plan` and `apply` merge the TTL keys into the seat's worktree `.claude/settings.local.json` (through `settingsmerge`,
the one writer) and, when asked, record `cache-ttl=<value>` on the seat's roster row. They follow `orch-settings-merge`:
`plan` reads, prints the changes and a `fingerprint:` line (a hash over everything it read, would write and prints) and
changes nothing; `apply` needs that fingerprint, recomputes everything (under the records lock when `--dir` is given) and
refuses (`Stale`, no settings, exclude, roster or record file written) when anything differs. Claude Code reads the settings file at start and again before a turn, so the next turn of
a running session switches, and a re-seat in the same worktree needs nothing. `promptCacheTtl` covers the main
conversation only and `subagentPromptCacheTtl` covers subagents, so each is its own bucket here.

The first `apply` on a folder records the prior state of the three keys this command manages (a small JSON file in the
folder's backup directory) and which folder it was written for (real path and inode), and `unset` returns the
folder to that record, so a setting the person made by hand before survives the reset. A record that names another
folder (a worktree recreated at the same path) is ignored with a `note:`, and the first apply that records this
folder's state copies it to a sibling `prior-state.stale-<hash>.json` (never overwritten) before it writes the new one.
What `plan` and `apply` print of the settings file is `settingsmerge.change_lines`: each value that changes, old and
new, and a count of the other keys kept, never those keys' values (a local settings file can hold an `env` token, and
the skill relays this output); of the exclude file, only the line it gains. A reset of both buckets also removes the
folder's settings backups (each can hold what the file held), record or not, each named in the plan and bound by the
fingerprint, its own new backup included, and the record only once every backup went, so a re-run retries.

The backup folder sits below the config dir (which may itself be a link); every folder from there down is opened with
`O_NOFOLLOW` through its parent's fd, and one that is a symlink or another user's is refused before anything in it is
read, written, listed or removed (`settingsmerge.backup_dir_fd`), so a config dir whose files show another owner (a
bind mount in a container) is refused too. Listing and removing go through that fd. The record's own read, write and
set-aside copy still go by path after that check: the bound is a writer inside the config dir that swaps a folder for a
link between the check and the write.
A settings file whose managed keys the record could not hold (a TTL other than 5m or 1h, a non-boolean
`idleCompaction`) is refused by a run that would
make the record. The record also
says whether an apply wrote `idleCompaction: false`; only then does a reset touch that key. `forget` removes a folder's
record, the ones set aside beside it and its settings backups, for a folder already deleted (the path need not exist): a folder made later at
that path can get the same inode, and would read a record left behind as its own.

`check` is read-only: it tallies the newest session transcript of a folder, main conversation and subagents apart,
counting each request once (a streamed message is logged more than once under one `message.id` and `requestId`).
The settings line prints each TTL value JSON-encoded, so a value cannot start a line of its own.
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


def _gone(path):
    """True when nothing exists at `path`: `stat` says no such file, or a parent is not a directory. Any other error (a
    parent this user cannot search, an I/O error) is exit 2, since a folder that cannot be reached may still be there.
    `stat` follows a symlink, so one left dangling by its folder's delete counts as gone, and resolves to that folder."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError as exc:
        raise address.BadInput("--path cannot be checked: %s: %s" % (path, exc.strerror or exc))
    return False


def _folder(path, env, gone_ok=False):
    """`path` made absolute; exit 2 when it is not a directory (with `gone_ok`, a path where nothing exists passes) or
    covers every project."""
    if not path or not (os.path.isdir(path) or (gone_ok and _gone(path))):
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


@contextlib.contextmanager
def _backup_folder(env, folder):
    """An fd on `folder`'s backup folder, each folder below the config dir opened without following a symlink
    (`settingsmerge.backup_dir_fd`: a link or another user's folder on the way is `Refused`), or None when it does not
    exist yet. Everything this command lists or removes there goes through the fd."""
    try:
        fd = settingsmerge.backup_dir_fd(_backup_dir(env, folder), config.config_dir(env))
    except FileNotFoundError:
        fd = None
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def _is_set_aside(name):
    """Whether `name` is one `_aside_path` makes; the whole name, since `forget` prints and removes what matches."""
    return re.fullmatch(re.escape(os.path.splitext(RECORD_NAME)[0]) + r"\.stale-[0-9a-f]{12}(?:-[0-9]+)?\.json",
                        name) is not None


def _is_settings_backup(name):
    return settingsmerge.is_backup_of(settingsmerge.LOCAL_SETTINGS_REL, name)


def _remove(fd, directory, names, lines, failed):
    """Unlink each of `names` in the folder `fd` holds open (`directory` is its path, for the lines), by `dir_fd`, never
    by path, so a folder swapped for a link since it was opened is not followed. Appends `removed <path>` for each that
    went and `<path>: <reason>` to `failed` for each that did not; a name already gone is skipped. True when none
    failed."""
    ok = True
    for name in names:
        path = os.path.join(directory, name)
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            continue
        except OSError as exc:
            failed.append("%s: %s" % (path, exc.strerror or exc))
            ok = False
            continue
        lines.append("removed %s" % path)
    return ok


class Record(object):
    """A prior-state record read back: `prior` ({key: value} of the managed keys that were there) and `idle_written`
    (an apply wrote `idleCompaction: false`)."""

    def __init__(self, prior, idle_written):
        self.prior, self.idle_written = prior, idle_written


def _valid_entry(key, value):
    if key in settingsmerge.TTL_KEYS:
        return value in ("5m", "1h")
    return key == settingsmerge.IDLE_KEY and isinstance(value, bool)


def _valid_prior(prior):
    return isinstance(prior, dict) and all(_valid_entry(k, v) for k, v in prior.items())


def _identity(folder):
    """Real path and inode only: a device number is assigned at mount on some filesystems and changes without the folder
    changing."""
    return {"folder": os.path.realpath(folder), "inode": os.stat(folder).st_ino}


def _load_record(env, folder):
    """(Record or None, stale, text) for `folder`; `stale` is True for a record naming another folder (the same path,
    recreated), which is no record, and `text` is the file as read (None when there is none). A record that is not this
    command's shape is refused. A record from before the inode field is matched by the real path alone, and a `device`
    field an older run wrote is ignored."""
    path = record_path(env, folder)
    text = settingsmerge.read_text(path)
    if text is None:
        return None, False, None
    try:
        data = json.loads(text)
        prior, idle = data["prior"], data.get("idleWritten", False)
        if _valid_prior(prior) and isinstance(idle, bool) and isinstance(data["folder"], str):
            ours = _identity(folder)
            if data["folder"] == ours["folder"] and data.get("inode") in (None, ours["inode"]):
                return Record(prior, idle), False, text
            return None, True, text
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise settingsmerge.Refused("%s is not a prior-state record this command wrote; fix or remove it, nothing was "
                                "changed" % path)


def _aside_path(record, text):
    """A sibling of `record` named for its content, one that does not exist yet."""
    base = "%s.stale-%s" % (os.path.splitext(record)[0], hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:12])
    path, n = base + ".json", 1
    while os.path.lexists(path):
        n += 1
        path = "%s-%d.json" % (base, n)
    return path


def _render_record(folder, data, idle_written, prior=None):
    """The record text: the keys of `data` as they stand (the prior state), or `prior` as it was read."""
    keys = settingsmerge.MANAGED_KEYS
    held = prior if prior is not None else {k: data[k] for k in keys if k in data}
    body = dict(_identity(folder), prior=held, idleWritten=idle_written)
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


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
    p.backup_dir = _backup_dir(env, p.folder)
    # a record is made by the first apply that sets something, and used up by a reset of both buckets, which also
    # removes the folder's settings backups (each can hold what the file held), record or not
    p.resets = resets = main == "unset" and sub == "unset" and not p.idle_off
    with _backup_folder(env, p.folder) as fd:  # refused before anything in it is read
        p.purge = sorted(n for n in os.listdir(fd) if _is_settings_backup(n)) if resets and fd is not None else []
    rec, stale, p.record_old = _load_record(env, p.folder)
    prior = rec.prior if rec is not None else None
    (p.target, p.old, p.new), = settingsmerge.plan_cache_ttl(p.folder, main, sub, p.idle_off, prior,
                                                              rec is not None and rec.idle_written)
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
    p.prior = prior
    p.rec = rec
    if rec is None and not resets:
        # the record would hold these values and every later run would refuse it, so a value it would not accept stops
        # the run here, plan included
        for key in settingsmerge.MANAGED_KEYS:
            if key in data and not _valid_entry(key, data[key]):
                raise settingsmerge.Refused("%s holds %s=%s, which this command cannot record and restore (a TTL is "
                                            "5m or 1h, idleCompaction true or false); fix or remove it by hand, "
                                            "nothing was changed" % (p.target, key, json.dumps(data[key])))
        # idleCompaction=false counts as this run's only when the file did not already hold it
        p.record_new = _render_record(p.folder, data, p.idle_off and data.get(settingsmerge.IDLE_KEY) is not False)
    elif rec is None:
        p.record_new = None
    elif p.idle_off and not rec.idle_written and data.get(settingsmerge.IDLE_KEY) is not False:
        p.record_new = _render_record(p.folder, data, True, rec.prior)  # the flag is added; the prior state is kept
    else:
        p.record_new = None
    p.record_delete = rec is not None and resets
    # a record for another folder is never overwritten: a run that makes a new one copies it to a sibling first
    p.aside, p.stale_note = None, None
    if stale:
        if p.record_new is not None:
            p.aside = _aside_path(p.record, p.record_old)
            p.stale_note = ("note: %s was written for another folder at this path; it is set aside as %s, which nothing "
                            "reads: delete it, or, if this is the folder it was written for (restored from a backup, "
                            "say), its \"prior\" holds the keys as they were before that folder's first apply" % (
                                p.record, p.aside))
        else:
            p.stale_note = ("note: %s was written for another folder at this path, so it is ignored; the next apply "
                            "that records this folder's state sets it aside" % p.record)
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
        edits.append((p.record, p.record_old or "", p.record_new))
    what = ["orch-cache-ttl", "main=" + p.main, "subagents=" + p.sub, "idle-off=%d" % p.idle_off,
            "folder=" + p.folder, "real-folder=" + os.path.realpath(p.folder),
            "records=" + (os.path.realpath(p.records) if p.records is not None else "-"), "seat=%s" % (p.seat or "-"),
            "row=" + json.dumps([row.get("name"), row.get("worktree"), row.get("cache-ttl")] if row else None),
            "roster=" + (p.value if p.records is not None else "-"),
            "ignore=" + json.dumps(list(p.ignore[:2]) if p.ignore else None),
            "aside=%s" % p.aside,
            "record=%s" % ("write" if p.record_new is not None else "delete" if p.record_delete else "-"),
            "purge=" + json.dumps(p.purge),
            "shown=" + json.dumps(p.lines + p.notes)]
    return settingsmerge.combine(settingsmerge.fingerprint(inputs, what), settingsmerge.output_fingerprint(edits))


def _notes(env, p, data):
    out = wider_scope_notes(env, p.folder, p.main, p.sub)
    after = settingsmerge.parse_settings(p.target, p.new)
    if p.stale_note:
        out.append(p.stale_note)
    if p.prior is None:
        for key, ttl in zip(settingsmerge.TTL_KEYS, (p.main, p.sub)):
            if ttl == "unset" and key in data:
                out.append("note: removed %s=%s, which this command has no record of writing" % (
                    key, json.dumps(data[key])))
    for key, ttl in zip(settingsmerge.TTL_KEYS, (p.main, p.sub)):
        if ttl == "unset" and p.prior is not None and p.prior.get(key) == "1h":
            out.append('note: %s stays "1h", as recorded before the first apply%s' % (
                key, " (the folder stays on 1h, though the roster row reads cache-ttl=%s)" % p.value
                if p.records is not None else ""))
    if p.main == "unset" and not p.idle_off and after.get(settingsmerge.IDLE_KEY) is False:
        if p.rec is None:
            out.append("note: idleCompaction=false stays in the file: this command cannot tell whether it or you wrote "
                       "it; remove it by hand if you want idle compaction back")
        elif not p.rec.idle_written:
            out.append("note: idleCompaction=false stays in the file: the record shows no apply of this command wrote "
                       "it; remove it by hand if you want idle compaction back")
    return out


def _diff_lines(p):
    if p.old == p.new:
        out = ["settings: no change to %s" % p.target]
    else:
        out = settingsmerge.change_lines(p.target, p.old, p.new)  # never the file's other values
    if p.ignore is not None:
        # the one line appended, never the file's neighbouring lines, which can name the person's paths
        out.append("git exclude: %s gains %s" % (p.ignore[0], p.ignore[1]))
    for name in p.purge:
        out.append("backups: %s is removed after the keys are put back" % os.path.join(p.backup_dir, name))
    if p.resets and p.wrote and p.old is not None:
        out.append("backups: the copy of %s this run makes before writing it is removed too" % p.target)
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
    """Do what `plan` showed, once `fingerprint` (its value) still matches everything read again (under the records lock
    when `records` is given; without it the settings write is guarded by `apply_edit`'s own compare and the exclude
    append is not); settingsmerge.Stale, with no settings, exclude, roster or record file written, when it does not (a
    given `records` folder may gain an empty ORCHESTRATOR.lock). Returns the lines to print (the diffs included).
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


def _undo_record(p):
    """Put the record back as this run found it (removed when there was none); best effort, the write error stands."""
    if p.record_new is None:
        return
    try:
        if p.aside is not None:
            os.replace(p.aside, p.record)
        elif p.record_old is None:
            os.unlink(p.record)
        else:
            private.write_replace(p.record, p.record_old.encode("utf-8"))
    except OSError:
        pass


def _execute(p):
    lines = list(p.lines)
    failed = []
    if p.record_new is not None:
        try:
            private.make_dirs(os.path.dirname(p.record))
            if p.aside is not None:
                # a new file, which any filesystem takes; O_EXCL fails on a name taken since the plan,
                # so a record set aside is never overwritten, and the copy holds the bytes the plan read and hashed
                aside = os.fdopen(private.open_new(p.aside), "wb")
            try:
                if p.aside is not None:
                    with aside:
                        aside.write(p.record_old.encode("utf-8"))
                        aside.flush()
                        os.fsync(aside.fileno())
                # the record's own name holds the old record until the new one replaces it
                private.write_replace(p.record, p.record_new.encode("utf-8"))
            except OSError:
                if p.aside is not None:
                    with contextlib.suppress(OSError):
                        os.unlink(p.aside)  # the old record is still at its name: the copy is all this run added
                raise
        except OSError as exc:
            raise settingsmerge.WriteFailed("%s: %s" % (p.record, exc))
    if p.wrote:
        try:
            backup = settingsmerge.apply_edit(p.target, p.old, p.new, settingsmerge.verify_json(p.new),
                                              managed=p.managed, backup_dir=p.backup_dir,
                                              backup_root=config.config_dir(p.env), expect_real=p.expect_real)
        except Exception:
            _undo_record(p)  # a refused write leaves no record of a state this run never changed
            raise
        lines.append("wrote %s: main=%s subagents=%s" % (p.target, p.main, p.sub))
        if backup and not p.resets:  # a reset removes it below, with a `removed` line
            lines.append("backup: %s" % backup)
    else:
        backup = None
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
    if p.resets:
        _reset_removals(p, backup, lines, failed)
    if failed:
        raise Partial(lines, "settings %s; %s not: %s" % (
            "written" if p.wrote else "unchanged", "/".join(name for name, _ in failed),
            "; ".join(str(exc) for _, exc in failed)))
    return lines


def _reset_removals(p, backup, lines, failed):
    """A reset's last steps: the backups the plan listed and this run's own, then the record, and the record only once
    every backup went, so a re-run, which finds the record, retries what is left."""
    gone = []
    try:
        with _backup_folder(p.env, p.folder) as fd:
            names = p.purge + ([os.path.basename(backup)] if backup else [])
            if fd is not None and _remove(fd, p.backup_dir, names, lines, gone) and p.record_delete:
                try:
                    os.unlink(RECORD_NAME, dir_fd=fd)
                    lines.append("record: removed %s" % p.record)
                except OSError as exc:
                    failed.append(("record", "%s: %s" % (p.record, exc.strerror or exc)))
            elif fd is None and p.record_delete:
                failed.append(("record", "%s: the folder is gone" % p.record))
    except (settingsmerge.Refused, OSError) as exc:
        gone.append(str(exc))
    if gone:
        failed.append(("backups", "; ".join(gone) + (" (the record stays, so a re-run retries)"
                                                     if p.record_delete else "")))


def _held(folder):
    """`key=value` for each managed key `folder`'s settings file holds, or None when the file cannot be read."""
    target = os.path.join(folder, settingsmerge.LOCAL_SETTINGS_REL)
    try:
        data = settingsmerge.parse_settings(target, settingsmerge.read_text(target))
    except (settingsmerge.Refused, OSError):
        return None
    return ["%s=%s" % (k, json.dumps(data[k])) for k in settingsmerge.MANAGED_KEYS if k in data]


def forget(env, path, records=None):
    """The lines to print after removing `path`'s prior-state record and the records set aside beside it. Nothing in
    the folder and no setting changes, so there is no plan or fingerprint. It is for a folder already deleted, which is
    why `path` need not exist: a folder made later at that path can get the same inode and would read a record left
    behind as its own. On a folder still there whose settings hold a managed key and whose record is its own, a `note:`
    names the prior state the record held, which a later reset can no longer put back; so does one whose settings hold
    none when the record kept a TTL key in its `prior`; so does one whose settings file cannot be read. It also removes
    the command's own `settings.local.json.bak-*` copies in that folder, each of which can hold what the settings file
    held (an `env` token, say); a file of that name anywhere else is left alone. Every name is tried: one that cannot
    be removed is a `Partial` after the rest, carrying the lines of those that were. With `records` it holds the
    records lock, as `apply` does with the same `records`, so those two never interleave; an `apply` without it, or
    with another records folder, takes no lock this one waits on."""
    folder = _folder(path, env, gone_ok=True)
    record = record_path(env, folder)
    lines, failed = [], []
    with address.locked(records) if records is not None else contextlib.nullcontext():
        there = os.path.isdir(folder)
        with _backup_folder(env, folder) as fd:  # refused before the note reads the record through it
            if fd is not None:
                note = _forget_note(env, folder) if there else []  # read before the unlink: it names what it held
                names = os.listdir(fd)
                _remove(fd, os.path.dirname(record), [RECORD_NAME] * (RECORD_NAME in names)
                        + sorted(filter(_is_set_aside, names)) + sorted(filter(_is_settings_backup, names)),
                        lines, failed)
                if "removed %s" % record in lines:
                    lines.extend(note)
    if failed:
        raise Partial(lines, "not removed: %s" % "; ".join(failed))
    return lines or ["no record for %s%s" % (folder, "" if there else " (no such folder)")]


def _forget_note(env, folder):
    """The `note:` for removing the record of `folder`, which is still there: the managed keys its settings hold and the
    prior state the record keeps for them. Also when the settings hold no managed key but the record kept a TTL key in
    its `prior`. Nothing when it kept none, or when the record is not this folder's (it names another folder, or is not
    this command's shape): a reset already ignores or refuses such a record, so removing it takes nothing a reset
    would have put back."""
    try:
        rec = _load_record(env, folder)[0]
    except (settingsmerge.Refused, OSError):
        return []
    if rec is None:
        return []
    prior = "%s; idleWritten=%s" % (", ".join(
        "%s=%s" % (k, json.dumps(rec.prior[k])) if k in rec.prior else "%s absent" % k
        for k in settingsmerge.MANAGED_KEYS), json.dumps(rec.idle_written))
    held = _held(folder)
    target = os.path.join(folder, settingsmerge.LOCAL_SETTINGS_REL)
    if held is None:
        return ["note: %s could not be read, so it may hold a key whose prior state a later `--ttl unset` can no "
                "longer put back; the record held: %s" % (target, prior)]
    if not held:
        if not any(k in rec.prior for k in settingsmerge.TTL_KEYS):
            return []
        return ["note: %s holds no managed key now, but the record held prior state a later `--ttl unset` would have "
                "put back, and with the record gone it cannot; the record held: %s" % (target, prior)]
    return ["note: %s still holds %s; with the record gone, a later `--ttl unset` cannot put back what these keys "
            "held before the first apply: it removes the TTL keys and leaves idleCompaction; the record held: %s" % (
                target, ", ".join(held), prior)]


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
    return " ".join("%s=%s" % (k, json.dumps(data[k]) if k in data else "unset") for k in settingsmerge.TTL_KEYS)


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

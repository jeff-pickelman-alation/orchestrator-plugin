"""`orch-seat-mcp`: start a seat without the heavy MCP servers a policy line lists, and turn one on for one seat.

The policy line `- seat-mcp-off: playwright, railway-mcp-server (ask first)` lists the servers that are off in a seat.
`set` writes each as a `{"serverName": name}` entry of `deniedMcpServers` in the seat worktree's
`.claude/settings.local.json` (through `settingsmerge`, the one settings writer); `on` takes one entry out again, which
Claude Code picks up in a running session within seconds; `clear` removes what `set` wrote. The seat's roster row records
what this command did: `mcp-off=` the names it put in the file (an ask-first one with a trailing `!`), `mcp-on=` the
names turned on since, `mcp-since=` the time of the first `set`. `orch-roster retire` refuses a row that still records
`mcp-off=` entries, so the record cannot go before the clean-up.

The file may hold the person's own `deniedMcpServers`: every entry this command did not write is kept, and a name the
file already denies is the person's, never recorded in the row and never removed.

Order, under the records lock: the row is written BEFORE the file gains an entry and AFTER it loses one, so a crash
leaves the row naming too much and never too little; a settings write that fails puts the row back as it was.

`ask first` is a rule for the orchestrator and the seat, not a lock: a seat runs as the same user and could edit its own
file or run the server's own command. `on` for an ask-first server needs the id of an answered question whose object is
the one `question_for` makes, answered `Allow for this seat`, asked after this row's first `set`.
"""
import os
import re

from orchlib import address, cachettl, config, profilelines, questions, repoid, roster, settingsmerge

KEY = "seat-mcp-off"
MAX_NAME = 100
ALLOW = "Allow for this seat"
KEEP = "Keep it off"
_SUFFIX = re.compile(r"^(.*\S)\s*\(([^()]*)\)$")


class NoYes(Exception):
    """`on` for an ask-first server without a valid recorded yes (exit 3)."""


# ------------------------------------------------------------------------------------------------- the policy line

def parse_line(value):
    """[(name, ask_first)] in line order for a `seat-mcp-off` value: comma-separated names, each optionally followed by
    `(ask first)` (any case). `none`, an empty value or None is []. Raises `address.BadInput` naming the item for a
    suffix that is not `(ask first)` (a mistyped one is never read as part of a name), an empty or repeated item, a name
    over 100 characters or holding a control character, a parenthesis or ending in `!` (the row's ask-first mark)."""
    if value is None or not value.strip() or value.strip().lower() == "none":
        return []
    out, seen = [], set()
    for raw in value.split(","):
        item = raw.strip()
        if not item:
            raise address.BadInput("%s has an empty item: %r" % (KEY, value))
        ask = False
        match = _SUFFIX.match(item)
        if match:
            if " ".join(match.group(2).lower().split()) != "ask first":
                raise address.BadInput("%s item %r: the only suffix is (ask first)" % (KEY, item))
            name, ask = match.group(1).strip(), True
        else:
            name = item
        if "(" in name or ")" in name:
            raise address.BadInput("%s item %r: a name holds no parenthesis; the only suffix is (ask first)" % (KEY, item))
        if len(name) > MAX_NAME:
            raise address.BadInput("%s item %r…: a name is at most %d characters" % (KEY, name[:20], MAX_NAME))
        if any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise address.BadInput("%s item %r: a name holds no control character" % (KEY, name))
        if name.endswith("!"):
            raise address.BadInput("%s item %r: a name does not end in !" % (KEY, name))
        if name in seen:
            raise address.BadInput("%s item %r is listed twice" % (KEY, name))
        seen.add(name)
        out.append((name, ask))
    return out


def _read(path):
    """(text or None, ok): a missing file is ok (no line there); one that exists and cannot be read is not."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read(), True
    except FileNotFoundError:
        return None, True
    except (OSError, UnicodeDecodeError):
        return None, False


def _read_line(env, folder):
    """([(name, ask_first)], [notes], complete): `complete` is False when a file that may hold the line could not be
    read (the personal file of an ambiguous remote, or one that exists but cannot be opened), so an empty list is then
    no evidence the line was deleted."""
    notes = []
    complete = True
    personal_path = repoid.personal_profile_path(env, folder)
    personal = None
    if personal_path is None:
        complete = False
        notes.append("note: the repo has more than one remote, so the personal file was not read; only the global "
                     "policy's %s line applies" % KEY)
    else:
        personal, ok = _read(personal_path)
        complete = complete and ok
    policy, ok = _read(config.policy_path(env))
    complete = complete and ok
    choice = profilelines.policy_choice(policy, personal)
    return parse_line(choice.get(KEY, (None, None))[1]), notes, complete


def read_line(env, folder):
    """([(name, ask_first)], [notes]): the line as the SEAT's folder sees it, from the global policy and the per-repo
    personal file keyed by that folder's remote (`profilelines.policy_choice` decides which wins). No `gh` call and no
    shared profile: a shared line cannot set this key. An ambiguous remote, where the personal file cannot be found, is
    a `note:`. Takes no lock."""
    names, notes, _ = _read_line(env, folder)
    return names, notes


# ------------------------------------------------------------------------------------------------- the row

def _row_list(row, key):
    value = row.get(key)
    if not value or value == "-":
        return []
    return [(x[:-1], True) if x.endswith("!") else (x, False) for x in value.split(",") if x]


def _row_value(items):
    return ",".join(n + ("!" if ask else "") for n, ask in items) if items else "-"


def _on_names(row):
    return [n for n, _ in _row_list(row, "mcp-on")]


def _seat_row(r, seat):
    row = r.seat(seat)
    if row is None:
        raise roster.EditRefused("no seat named %r" % seat)
    return row


def _write_row(records, r, seat, fields):
    roster.set_seat(r, seat, fields)
    roster.check_edit(r)
    roster.write_locked(records, r)


def _restore_row(records, seat, original):
    """Put the row's three fields back as they were (an absent one removed), under the lock the caller holds."""
    r = roster.read(records) or roster.Roster()
    row = r.seat(seat)
    if row is None:
        return
    for key, value in original.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value
    roster.check_edit(r)
    roster.write_locked(records, r)


FIELDS = ("mcp-off", "mcp-on", "mcp-since")


def _fields_of(row):
    return {k: row.get(k) for k in FIELDS}


# ------------------------------------------------------------------------------------------------- the folder guard

def _own_folder(path):
    """The top level of the git work tree `path` is in, resolved, or None."""
    top = repoid.git_out(path, ["rev-parse", "--show-toplevel"])
    return os.path.realpath(top) if top else None


def _resolved_git_dir(real, flag):
    out = repoid.git_out(real, ["rev-parse", flag])
    return os.path.realpath(os.path.join(real, out)) if out else None


def _is_linked(real):
    return _resolved_git_dir(real, "--git-dir") != _resolved_git_dir(real, "--git-common-dir")


def _is_session_workspace(real):
    """A session workspace is a repository of its own with no remote, and the host's empty first commit."""
    return (repoid.git_out(real, ["remote"]) == "" and repoid.git_out(real, ["ls-tree", "-r", "HEAD"]) == "")


def start_folder(row, path):
    """`path`, or the row's `worktree=` when there is none, as given; BadInput when neither."""
    folder = path or row.get("worktree")
    if not folder:
        raise address.BadInput("the seat's row has no worktree=: give --path")
    return folder


def _guard(env, r, row, seat, path, caller_cwd=None):
    """The real path of the folder this run may touch, or `Refused`/`BadInput`. Only a roster seat's own worktree
    passes: the folder is its own git top level and not a folder above every project; a row with `worktree=` must name
    it; a row without one needs `--path`, no other seat's row naming that folder, and the row's `branch=` checked out
    there; and it is a linked worktree, or else a session workspace the row names. `caller_cwd` (given by `set`) names
    the caller's own folder, which `set` never touches."""
    folder = start_folder(row, path)
    if not os.path.isdir(folder):
        raise address.BadInput("--path is not a directory: %s" % folder)
    real = os.path.realpath(folder)
    if _own_folder(real) != real:
        raise settingsmerge.Refused("%s is not the top level of a git work tree; nothing was changed" % real)
    if config.too_broad_worktree(real, env):
        raise settingsmerge.Refused("%s covers every project (the home folder, the config folder, / or a folder above "
                                    "one); nothing was changed" % real)
    named = row.get("worktree")
    if named:
        if os.path.realpath(named) != real:
            raise address.BadInput("--path %s is not seat %s's worktree %s" % (folder, seat, named))
    else:
        if not row.get("branch"):
            raise settingsmerge.Refused("seat %s's row names neither worktree= nor branch=, so nothing shows %s is its "
                                        "folder; nothing was changed" % (seat, real))
        for other in r.seats:
            if other is not row and other.get("worktree") and os.path.realpath(other["worktree"]) == real:
                raise settingsmerge.Refused("%s is seat %s's worktree, not seat %s's; nothing was changed" % (
                    real, other["name"], seat))
        branch = row["branch"]
        if repoid.git_out(real, ["symbolic-ref", "--short", "-q", "HEAD"]) != branch:
            raise settingsmerge.Refused("%s does not have seat %s's branch %s checked out; nothing was changed" % (
                real, seat, branch))
    if not _is_linked(real) and not (named and _is_session_workspace(real)):
        raise settingsmerge.Refused("%s is a main checkout, not a seat's linked worktree; nothing was changed" % real)
    if caller_cwd is not None and _own_folder(caller_cwd) == real:
        raise settingsmerge.Refused("%s is the folder this command runs in; `set` never edits its caller's own "
                                    "folder; nothing was changed" % real)
    return real


# ------------------------------------------------------------------------------------------------- the settings file

class _File(object):
    """The folder's settings file as one run reads it: what the file holds now, and what it denies by name."""

    def __init__(self, env, folder):
        self.folder = folder
        self.target, self.expect_real = settingsmerge.local_settings_target(folder)
        self.managed = settingsmerge.managed_paths(None)
        self.old = settingsmerge.read_text(self.target)
        self.denied = settingsmerge.denied_names(settingsmerge.parse_settings(self.target, self.old), self.target)

    def edit(self, add, remove):
        """(old, new) text after adding and removing names; checks the file may be written."""
        (_, old, new), = settingsmerge.plan_denied_servers(self.folder, add, remove)
        settingsmerge.refuse_managed([(self.target, old, new)], self.managed)
        if old != new and not settingsmerge.writable(self.target):
            raise settingsmerge.Refused("%s is not writable; nothing was changed" % self.target)
        return old, new

    def write(self, old, new):
        settingsmerge.apply_edit(self.target, old, new, settingsmerge.verify_json(new), managed=self.managed,
                                 expect_real=self.expect_real, backup=False)


def _exclude(folder, needed):
    """`settingsmerge.plan_exclude_line` when this run needs the settings file ignored, else None."""
    return settingsmerge.plan_exclude_line(folder) if needed else None


def _add_exclude(folder, planned, lines, failed):
    if planned is None:
        return
    try:
        settingsmerge.add_exclude_line(planned[0], planned[1])
        lines.append("git exclude: added %s to %s" % (planned[1], planned[0]))
        if not settingsmerge.is_ignored(folder):
            failed.append("the line is in %s and git still shows %s" % (planned[0], settingsmerge.LOCAL_SETTINGS_REL))
    except settingsmerge.WriteFailed as exc:
        failed.append(str(exc))


def _check_roster(records, r):
    if not settingsmerge.writable(roster.path(records)):
        raise settingsmerge.Refused("%s is not writable; nothing was changed" % roster.path(records))
    roster.check_edit(r)


def _level(off, name, policy):
    """True when `name` is ask-first by the stricter of the row's level and the policy's, so a line edited or unread
    since the `set` never turns an ask-first server into a plain one."""
    return dict(off).get(name, False) or dict(policy).get(name, False)


# ------------------------------------------------------------------------------------------------- set

def set_off(env, records, seat, path=None):
    """Write the policy's names into the seat folder's file and record them on the row; the lines to print.

    Names the seat turned on (`mcp-on=`) stay on; names the row records that the policy no longer lists come out; a
    name the file already denies is the person's, kept and not recorded. With no line and nothing recorded, nothing is
    written."""
    r0 = roster.read(records) or roster.Roster()
    first = start_folder(_seat_row(r0, seat), path)
    policy, notes, complete = _read_line(env, first)
    with address.locked(records):
        r = roster.read(records) or roster.Roster()
        row = _seat_row(r, seat)
        off, on = _row_list(row, "mcp-off"), _on_names(row)
        lines = list(notes)
        if not complete and off:
            # an unread line is not a deleted one: the recorded names stay as they are, at the stricter level
            lines.append("note: the policy line could not be read in full, so no recorded name is taken out")
            policy = policy + [(n, a) for n, a in off if n not in dict(policy)]
        if not policy and not off:
            return lines + ["nothing to do: no %s line" % KEY]
        folder = _guard(env, r, row, seat, path, caller_cwd=os.getcwd())
        if folder != os.path.realpath(first):
            raise settingsmerge.Refused("the seat's folder changed while this ran; nothing was changed")
        f = _File(env, folder)
        listed = [n for n, _ in policy]
        keep = [(n, a) for n, a in off if n in listed]
        out = [n for n, _ in off if n not in listed]
        add, theirs = [], []
        for name, ask in policy:
            if name in on:
                lines.append("left on: %s (turned on in this seat)" % name)
            elif name in dict(off):
                keep = [(n, a or ask) if n == name else (n, a) for n, a in keep]
            elif name in f.denied:
                theirs.append(name)
                lines.append("note: %s is already denied in %s by an entry this command did not write; it is left as "
                             "it is and not recorded" % (name, f.target))
            else:
                keep.append((name, ask))
                add.append(name)
        # a recorded name the file lost is written again; a name the policy dropped is taken out
        add += [n for n, _ in keep if n not in f.denied and n not in add]
        old, new = f.edit(add, [n for n in out if n in f.denied])
        record = {"mcp-off": _row_value(keep), "mcp-on": row.get("mcp-on") or "-",
                  "mcp-since": row.get("mcp-since") or address.stamp()}
        ignore = _exclude(folder, old != new or bool(keep))
        _check_roster(records, r)
        original = _fields_of(row)
        # the row names too much while the file is written (the union of what it had and what it will have), then the
        # right amount: a crash between leaves a row that over-claims, which a re-run or `clear` puts right
        union = dict(off)
        for name, ask in keep:
            union[name] = union.get(name, False) or ask
        _write_row(records, r, seat, dict(record, **{"mcp-off": _row_value(list(union.items()))}))
        try:
            if old != new:
                f.write(old, new)
        except Exception:
            _restore_row(records, seat, original)
            raise
        failed = []
        lines.append(("wrote %s" if old != new else "unchanged %s") % f.target)
        for name, ask in keep:
            lines.append("off%s: %s" % (" (ask first)" if ask else "", name))
        for name in out:
            lines.append("on again: %s (no longer in the policy line)" % name)
        _add_exclude(folder, ignore, lines, failed)
        try:
            r = roster.read(records) or roster.Roster()
            _write_row(records, r, seat, record)
            lines.append("roster: %s mcp-off=%s" % (seat, record["mcp-off"]))
        except (roster.EditRefused, roster.RosterError, OSError) as exc:
            failed.append(str(exc))
        if failed:
            raise cachettl.Partial(lines, "settings %s; not: %s" % ("written" if old != new else "unchanged",
                                                                    "; ".join(failed)))
        return lines


# ------------------------------------------------------------------------------------------------- show

def show(env, records, seat, path=None):
    """One line per policy server, from the FILE (not the row): `off`, `off (ask first)` or `on`; plus a `note:` where
    the row and the file disagree."""
    r0 = roster.read(records) or roster.Roster()
    row0 = _seat_row(r0, seat)
    first = start_folder(row0, path)
    lines = []
    try:
        policy, notes = read_line(env, first)
        lines += notes
    except address.BadInput as exc:
        policy = []
        lines.append("note: the policy line cannot be read (%s); showing the row's servers only" % exc)
    with address.locked(records, shared=True):
        r = roster.read(records) or roster.Roster()
        row = _seat_row(r, seat)
        folder = _guard(env, r, row, seat, path)
        f = _File(env, folder)
    off, on = _row_list(row, "mcp-off"), _on_names(row)
    names = [n for n, _ in policy] + [n for n, _ in off if n not in dict(policy)]
    if not names:
        return lines + ["nothing listed: no %s line and nothing recorded" % KEY]
    for name in names:
        ask = _level(off, name, policy)
        lines.append("%s: %s" % (name, ("off (ask first)" if ask else "off") if name in f.denied else "on"))
        if name in dict(off) and name not in f.denied:
            lines.append("note: the row records %s as off, but the file does not deny it" % name)
        if name in on and name in f.denied:
            lines.append("note: the row records %s as turned on, but the file denies it" % name)
    return lines


# ------------------------------------------------------------------------------------------------- clear

def clear(env, records, seat, path=None, gone=False):
    """Take out of the folder's file what `set` put there and empty `mcp-off=` and `mcp-on=` on the row. When the row's
    own `worktree=` no longer exists it only empties the row; with no `worktree=` on the row, a `--path` where nothing
    exists is refused unless `gone` is passed, so a typo cannot empty the row of a folder that is still there."""
    with address.locked(records):
        r = roster.read(records) or roster.Roster()
        row = _seat_row(r, seat)
        named = row.get("worktree")
        off = _row_list(row, "mcp-off")
        empty = {"mcp-off": "-", "mcp-on": "-"}
        if row.get("mcp-off") in (None, "-") and row.get("mcp-on") in (None, "-"):
            return ["nothing to clear: the row of %s records no MCP server" % seat]
        folder = start_folder(row, path)
        if named:
            vanished = cachettl.path_gone(named)  # tested on the row's own worktree= before the guard, never on a typed path
        else:
            vanished = cachettl.path_gone(folder)
            if vanished and not gone:
                raise address.BadInput("--path does not exist: %s (pass --gone when the folder really is gone)" % folder)
        if vanished:
            _check_roster(records, r)
            _write_row(records, r, seat, empty)
            return ["gone: %s no longer exists; emptied mcp-off= and mcp-on= on the row of %s" % (named or folder, seat)]
        real = _guard(env, r, row, seat, path)
        f = _File(env, real)
        old, new = f.edit([], [n for n, _ in off if n in f.denied])
        _check_roster(records, r)
        if old != new:
            f.write(old, new)
        _write_row(records, r, seat, empty)
        return [("wrote %s" if old != new else "unchanged %s") % f.target,
                "roster: %s mcp-off=- mcp-on=-" % seat]


# ------------------------------------------------------------------------------------------------- on and the question

def question_for(seat, server):
    """The question an ask-first `on` needs a yes to, in the `orch-questions add` shape. The text is fixed: a yes is
    accepted only for a question whose `questions.shape` equals this one's."""
    return {"question": "May seat %s turn on the MCP server %s?" % (seat, server), "header": "MCP server",
            "options": [{"label": ALLOW, "description": "Turns it on in this one seat, re-seats of it included. No "
                                                        "other seat is affected."},
                        {"label": KEEP, "description": "The seat goes on without it."}]}


def _check_yes(records, seat, server, approved, since):
    """Raise NoYes unless `approved` is an answered question the owner said yes to, for this seat and server, after
    the row's first `set`."""
    if not approved:
        raise NoYes("%s is ask-first and needs the owner's recorded yes: pass --approved <question id>" % server)
    try:
        _, data = questions.read_question(records, approved)
    except questions.Refused as exc:
        raise NoYes("no yes: %s" % exc)
    answer = data["answer"]
    if questions.shape(data["question"]) != questions.shape(question_for(seat, server)):
        raise NoYes("no yes: %s is not the question for server %s in seat %s" % (approved, server, seat))
    if since and str(data.get("created") or "") < since:
        raise NoYes("no yes: %s was asked before this seat's first `set` (%s), so it may be an earlier seat's" % (
            approved, since))
    if answer.get("other") is not False or answer.get("choice") != ALLOW:
        raise NoYes("no yes: the answer to %s is not `%s`" % (approved, ALLOW))


def turn_on(env, records, seat, server, approved=None, path=None):
    """Take `server` off the seat folder's list, so it starts in the running session, and record it on the row; the
    lines to print. An ask-first server needs `approved` (`_check_yes`); a name the person denies in the file is theirs
    and is refused; a name that is not off in this seat, or is already on, writes nothing."""
    r0 = roster.read(records) or roster.Roster()
    first = start_folder(_seat_row(r0, seat), path)
    try:
        policy, notes = read_line(env, first)
    except address.BadInput as exc:
        policy, notes = [], ["note: the policy line cannot be read (%s); the row's own record decides" % exc]
    with address.locked(records):
        r = roster.read(records) or roster.Roster()
        row = _seat_row(r, seat)
        off, on = _row_list(row, "mcp-off"), _on_names(row)
        folder = _guard(env, r, row, seat, path)
        f = _File(env, folder)
        if server in on and server not in f.denied:
            return notes + ["already on: %s in seat %s" % (server, seat)]
        if server not in dict(off):
            if server in f.denied:
                raise settingsmerge.Refused("%s is denied in %s by an entry this command did not write: it is not "
                                            "this command's to turn on; nothing was changed" % (server, f.target))
            return notes + ["not off in seat %s: %s is not in the row's mcp-off=; nothing was changed" % (seat, server)]
        if _level(off, server, policy):
            _check_yes(records, seat, server, approved, row.get("mcp-since"))
        old, new = f.edit([], [server])
        _check_roster(records, r)
        if old != new:
            f.write(old, new)  # the file loses the entry first, then the row
        rest = [(n, a) for n, a in off if n != server]
        _write_row(records, r, seat, {"mcp-off": _row_value(rest), "mcp-on": _row_value(
            [(n, False) for n in on + [server]])})
        return notes + ["on: %s in seat %s only" % (server, seat),
                        "wait about 12 seconds, then find its tools with ToolSearch",
                        "it stays on in this seat's folder, re-seats included"]

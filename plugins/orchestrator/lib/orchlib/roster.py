"""The roster file: `<records>/roster`, the one home of which seat is where.

UTF-8, line-oriented. `#` comment lines and blank lines are kept as they are. Every other line is a row kind followed
by space-separated `key=value` tokens (`=` is allowed in a value after the first). A value never holds raw whitespace:
whitespace and `%` are percent-encoded on write (`%20`, `%09`, `%25`) and decoded on read; a `%` not followed by two
hex digits is a parse error.

    orchestrator name= terminal= workspace= pane=          (0 or 1, the first row)
    seat name= from= session= workspace= terminal= worktree= branch= base= dispatch= dispatched= model= effort= slice=
         cache-ttl=
         [mcp-off=] [mcp-on=] [mcp-since=]      (`orch-seat-mcp`: the MCP servers it switched off in the seat's
                                                 folder, a trailing `!` marking an ask-first one; the ones turned
                                                 on there since; the UTC time of its first `set` on the row. `-`
                                                 when empty)
         [pane=]                                (kept by hand; `orch-seat-reseat` sets it to `-` as it moves `terminal=`,
                                                 then to the successor's pane once shown)
         [setup_terminal=]                      (the terminal the create ran the project's setup script in, written
                                                 with `terminal=`; the workspace's archive closes it when idle)
    retired name= workspace= terminal= [setup_terminal=] archived=
    retired-terminal terminal= of= [handed=]  (the orchestrator's own replaced terminal; `handed=<time>` only when it
                                              was the address's prev_terminal as `me` replaced it: a hand-over, not
                                              a `handover_by: hand` one)
    retired-terminal terminal= seat=          (a seat's replaced terminal: `set <seat> terminal=` leaves it)
    retired-terminal terminal= of= workspace= launched=
                                              (a terminal a session started: `orch-roster launched` stamps it)
    pr number= repo= seat= ready=

`seat=` and `launched=` mark a `retired-terminal` row as not the orchestrator's: `of=` cannot, because a seat that was
retired and purged leaves an `of=` naming nothing. Those rows are written directly after the `orchestrator` row (or
where `me` would insert it), before the orchestrator's own rows, so the file's last `retired-terminal` row stays the
orchestrator's for a reader that takes the last one. Unknown keys are kept and rendered back unchanged; an unknown row
kind is an error. All values are kept as strings
(a `pr` row's `number` is validated as an integer but stays text, so a round trip never changes it).

Every write holds `address.locked(records)` and lands by temp file + `os.replace`.
"""
from __future__ import annotations

import datetime
import os
import re
import shlex
import urllib.parse

from orchlib import address, config, private, repoid

ROSTER_NAME = "roster"

KINDS = ("orchestrator", "seat", "retired", "retired-terminal", "pr")
REQUIRED = {
    "orchestrator": ("name",),
    "seat": ("name", "from"),
    "retired": ("name",),
    "retired-terminal": ("terminal",),
    "pr": ("number", "repo"),
}
_KEY = re.compile(r"^[A-Za-z0-9_.-]+$")
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_COMMENT = "#"
_ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z", re.ASCII)
_NUMBER = re.compile(r"^(0|[1-9][0-9]*)\Z", re.ASCII)


class RosterError(Exception):
    """The roster text is not valid. `line` is the 1-based offending line, or None for a whole-file problem."""

    def __init__(self, why, line=None):
        message = "roster line %d: %s" % (line, why) if line else why
        super().__init__(message)
        self.line = line
        self.why = why


class EditRefused(Exception):
    """An edit that is well-formed but not allowed: an unknown name, a duplicate, a row something still names."""


def _retired_exists(name):
    return "a retired row named %r exists" % name


class RetiredName(EditRefused):
    """`add` over a name whose retired row still stands. `row` is that row: the command names the step out of it
    (copy the row to the history file, then `purge`), since only the command knows its records folder."""

    def __init__(self, name, row):
        super().__init__(_retired_exists(name))
        self.name = name
        self.row = row

    def step(self, records):
        """The refusal with the step out of it, for the records folder `records`, on one line: the row's values are
        decoded, so each is printed with `%r` and a `%0A` in one cannot start a line of its own. A row with no
        `archived=` may name a workspace that still exists: purging it then takes that workspace and terminal off the
        records the close guard reads, so the step waits for the archive. The history-file copy keeps the archived
        workspace's id, which the effort's close-out finds archived workspaces by. `--` keeps a name that starts with
        `-` from reading as a flag."""
        workspace = self.row.get("workspace")
        named = "workspace %r" % workspace if workspace else "no workspace named"
        where = ("%s, archived %r" % (named, self.row["archived"]) if self.row.get("archived") else
                 "%s, no archived=: it may still exist" % named)
        purge = "orch-roster purge --dir %s -- %s" % (shlex.quote(os.path.abspath(records)), shlex.quote(self.name))
        return ("%s (%s): once its workspace is archived, copy the row to the history file, run %s and add again; or "
                "add under another name" % (self, where, purge))


def path(records):
    return os.path.join(records, ROSTER_NAME)


def encode(value):
    out = []
    for ch in value:
        if ch == "%" or ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append("".join("%%%02X" % b for b in ch.encode("utf-8")))
        else:
            out.append(ch)
    return "".join(out)


def decode(value):
    if _BAD_PERCENT.search(value):
        raise ValueError("a `%` not followed by two hex digits")
    return urllib.parse.unquote(value, errors="strict")


def valid_number(value):
    return bool(_NUMBER.match(value))


def valid_iso(value):
    if not _ISO.match(value):
        return False
    try:
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


class Roster:
    """`rows` is the file in order: `(None, raw_line)` for a comment or blank line, `(kind, dict)` for a row. The
    kind lists are views onto the same dicts."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def _of(self, kind):
        return [d for k, d in self.rows if k == kind]

    @property
    def orchestrator(self):
        found = self._of("orchestrator")
        return found[0] if found else None

    @property
    def seats(self):
        return self._of("seat")

    @property
    def retired(self):
        return self._of("retired")

    @property
    def retired_terminals(self):
        return self._of("retired-terminal")

    @property
    def prs(self):
        return self._of("pr")

    def seat(self, name):
        for row in self.seats:
            if row["name"] == name:
                return row
        return None

    def retired_row(self, name):
        for row in self.retired:
            if row["name"] == name:
                return row
        return None

    def pr(self, repo, number):
        for row in self.prs:
            if row["repo"] == repo and row["number"] == str(number):
                return row
        return None


def _parse_row(kind, tokens, n):
    row = {}
    for tok in tokens:
        key, sep, raw = tok.partition("=")
        if not sep or not _KEY.match(key):
            raise RosterError("not a `key=value` token: %r" % tok, n)
        if key in row:
            raise RosterError("key %r given twice" % key, n)
        try:
            row[key] = decode(raw)
        except ValueError as exc:
            raise RosterError("%s in %r" % (exc, tok), n)
    for key in REQUIRED[kind]:
        if not row.get(key):
            raise RosterError("%s row needs %s" % (kind, key), n)
    return row


def _check_row(kind, row, n):
    for key in ("dispatched", "archived", "launched", "handed"):
        if key in row and not valid_iso(row[key]):
            raise RosterError("%s must be YYYY-MM-DDTHH:MM:SSZ, found %r" % (key, row[key]), n)
    if kind == "seat" and "worktree" in row and not row["worktree"].startswith("/"):
        raise RosterError("worktree must be an absolute path, found %r" % row["worktree"], n)
    if kind == "pr":
        if not _NUMBER.match(row["number"]):
            raise RosterError("number must be an integer, found %r" % row["number"], n)
        if not repoid.valid_owner_repo(row["repo"]):
            raise RosterError("repo must be owner/name, found %r" % row["repo"], n)
        if row.get("ready", "no") not in ("yes", "no"):
            raise RosterError("ready must be yes or no, found %r" % row["ready"], n)


def parse(text):
    rows = []
    lines = []  # (line number, kind, dict) for the cross-row checks
    seen_row = False
    seats, froms, prs = {}, {}, {}
    for n, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(_COMMENT):
            rows.append((None, raw))
            continue
        tokens = stripped.split()
        kind = tokens[0]
        if kind not in KINDS:
            raise RosterError("unknown row kind %r" % kind, n)
        row = _parse_row(kind, tokens[1:], n)
        _check_row(kind, row, n)
        if kind == "orchestrator":
            if seen_row:
                raise RosterError("orchestrator must be the first row" if not any(
                    k == "orchestrator" for k, _ in rows) else "a second orchestrator row", n)
        elif kind == "seat":
            if row["name"] in seats:
                raise RosterError("seat name %r is used twice (line %d)" % (row["name"], seats[row["name"]]), n)
            if row["from"] in froms:
                raise RosterError("seat from %r is used twice (line %d)" % (row["from"], froms[row["from"]]), n)
            seats[row["name"]] = n
            froms[row["from"]] = n
        elif kind == "pr":
            key = (row["repo"], row["number"])
            if key in prs:
                raise RosterError("pr %s#%s is listed twice (line %d)" % (key + (prs[key],)), n)
            prs[key] = n
        seen_row = True
        rows.append((kind, row))
        lines.append((n, kind, row))
    names = set(seats) | {row["name"] for _, kind, row in lines if kind == "retired"}
    for n, kind, row in lines:
        if kind == "pr" and row.get("seat", "-") not in names and row.get("seat", "-") != "-":
            raise RosterError("pr seat %r is not a seat or retired row" % row["seat"], n)
    return Roster(rows)


def read(records):
    """The parsed roster, or None when there is no file."""
    try:
        with open(path(records), encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        raise RosterError("the roster file is not valid UTF-8 (%s)" % exc.reason)
    return parse(text)


def render(r):
    out = []
    for kind, row in r.rows:
        if kind is None:
            out.append(row)
        else:
            out.append(" ".join([kind] + ["%s=%s" % (k, encode(v)) for k, v in row.items()]))
    return "\n".join(out) + "\n" if out else ""


def write_locked(records, r):
    """`write`'s body; the caller holds `address.locked(records)` (a second lock here would block on it)."""
    target = path(records)
    private.write_replace(target, render(r).encode("utf-8"))


def write(records, r):
    with address.locked(records):
        write_locked(records, r)


# --- edits (the CLI calls these under the records lock, then `check_edit` and `write_locked`) ---

def check_edit(r):
    """Re-validate a roster after an edit: a bad value is a RosterError, as it would be on the next read."""
    parse(render(r))


def refuse_workspace_on_closed(records, r, workspace):
    """`me` takes no token, so it must not be a way to make the `orchestrator` row name the caller's workspace once the
    effort is closed: the close guard binds a tokenless close to that row. Raises EditRefused when the address is
    `closed` and `workspace` would add or change the row's `workspace=`; the same value is no change. The caller holds
    the records lock, so the address it reads here is the one the write lands under."""
    if workspace is None:
        return
    addr = address.read(records)
    if addr is None or addr["state"] != "closed":
        return
    old = r.orchestrator
    if old is not None and old.get("workspace") == workspace:
        return
    raise EditRefused("the effort is closed: `me` does not add or change workspace= now, and this may be the wrong "
                      "records folder; tell your partner")


def address_handover(records):
    """The address's `(prev_terminal, handover_by)`, each None when absent, and both when there is no address or it
    cannot be read: `me` then writes the trail row unstamped (no hand-over proof) and never fails on the address
    file."""
    try:
        addr = address.read(records) or {}
    except (address.BadInput, OSError, ValueError):  # ValueError: an address that is not UTF-8
        return None, None
    return addr.get("prev_terminal"), addr.get("handover_by")


def now_iso():
    return address.stamp()


def _resolve_now(fields):
    return {k: (now_iso() if k in ("dispatched", "archived") and v == "now" else v) for k, v in fields.items()}


def _trail_at(r):
    """Where a seat-trail or launch row goes: directly after the `orchestrator` row (or after leading comments when
    there is none, where `me` would insert one), then after the earlier ones of these rows, so they stay in order and
    before the orchestrator's own `retired-terminal` rows."""
    at = 0
    if r.orchestrator is not None:
        at = _index(r, r.orchestrator) + 1
    else:
        while at < len(r.rows) and r.rows[at][0] is None:
            at += 1
    while at < len(r.rows) and r.rows[at][0] == "retired-terminal" and (
            "seat" in r.rows[at][1] or "launched" in r.rows[at][1]):
        at += 1
    return at


def _index(r, row):
    for i, (_, d) in enumerate(r.rows):
        if d is row:
            return i
    raise KeyError(row)


def me(r, name, terminal=None, workspace=None, pane=None, prev_terminal=None, handover_by=None):
    """Write the orchestrator row, merged over the previous one (unknown keys and fields not passed again stay, except
    that a changed terminal without a `--pane` drops the old pane, and an omitted `--terminal` equal to `prev_terminal`
    drops the terminal and the pane). The
    replaced terminal's trail row carries `handed=<now>` only when it equals `prev_terminal` (the address's, which the
    outgoing holder wrote at its own `reseating`) and the hand-over was not a `hand` one: `me` takes any `--terminal`,
    so `handed=` is the one mark that the row is a hand-over and not a guess later corrected, and after a successor
    started by hand (`handover_by: hand`) the address's `prev_terminal` was never shown to be replaced (a `/clear`
    leaves the successor in that same pane)."""
    old = r.orchestrator
    if old is None:
        new = {"name": name}
        for key, value in (("terminal", terminal), ("workspace", workspace), ("pane", pane)):
            if value is not None:
                new[key] = value
        at = 0
        while at < len(r.rows) and r.rows[at][0] is None:
            at += 1  # the orchestrator is the first row: after any leading comments
        r.rows.insert(at, ("orchestrator", new))
        return
    old_name, old_terminal = old["name"], old.get("terminal")
    old["name"] = name
    for key, value in (("terminal", terminal), ("workspace", workspace), ("pane", pane)):
        if value is not None:
            old[key] = value
    if old_terminal and terminal is None and prev_terminal == old_terminal and handover_by != "hand":
        # no --terminal, and the stored one is the address's prev_terminal: taken as the predecessor's, which a
        # re-seat closes before `me` runs. A same-terminal restart over a `reseating` address looks the same, so it
        # passes --terminal (the reseat skill's step 3). A pane given in this call is kept. After a hand-over started
        # by hand the human path recorded its own pane, which a /clear leaves the successor in: the row is kept.
        del old["terminal"]
        if pane is None:
            old.pop("pane", None)
    elif terminal not in (None, old_terminal) and pane is None:
        old.pop("pane", None)  # the kept pane belonged to the old terminal (or to none this session knows)
    if old_terminal and old.get("terminal") != old_terminal:
        # the orchestrator row stays first, so the retired-terminal row goes after it, after any earlier ones
        after = _index(r, old)
        for i, (k, _) in enumerate(r.rows):
            if k == "retired-terminal":
                after = max(after, i)
        row = {"terminal": old_terminal, "of": old_name}
        if prev_terminal and prev_terminal == old_terminal and handover_by != "hand":
            row["handed"] = now_iso()
        r.rows.insert(after + 1, ("retired-terminal", row))


def _clash(r, name, from_, ignore=None):
    for row in r.seats:
        if row is ignore:
            continue
        if name is not None and row["name"] == name:
            raise EditRefused("a seat named %r exists" % name)
        if from_ is not None and row["from"] == from_:
            raise EditRefused("seat %r already uses from=%s" % (row["name"], from_))


def _refuse_broad_worktree(fields):
    """An edit that names a worktree covering every project (`config.too_broad_worktree`) is bad input. Only an edit is
    refused: a hand-written row still reads, and the hooks skip it, so one bad row does not hide the effort's seats."""
    worktree = fields.get("worktree")
    if worktree and config.too_broad_worktree(worktree):
        raise RosterError("worktree %r is /, $HOME, the config dir or a folder above one: it would cover every "
                          "session below it" % worktree)


def add(r, name, fields):
    _refuse_broad_worktree(fields)
    fields = _resolve_now(fields)
    if "from" not in fields:
        raise RosterError("add needs from=<the --from name>")
    _clash(r, name, fields["from"])
    retired = r.retired_row(name)
    if retired is not None:
        raise RetiredName(name, retired)
    row = {"name": name}
    row.update((k, v) for k, v in fields.items() if k != "name")
    r.rows.append(("seat", row))


def set_seat(r, name, fields):
    row = r.seat(name)
    if row is None:
        raise EditRefused("no seat named %r" % name)
    _refuse_broad_worktree(fields)
    fields = _resolve_now(fields)
    _clash(r, fields.get("name"), fields.get("from"), ignore=row)
    if fields.get("name", name) != name and any(p.get("seat") == name for p in r.prs):
        raise EditRefused("a pr row still names %r: change it first" % name)
    old_terminal = row.get("terminal")
    row.update(fields)
    if old_terminal and row.get("terminal") != old_terminal:
        # the replaced terminal keeps a row, so the close guard can tell it was this seat's
        # `name` may have changed in this same set: the trail names the seat as it is now
        r.rows.insert(_trail_at(r), ("retired-terminal", {"terminal": old_terminal, "seat": row["name"]}))


LAUNCHED_FIELDS = ("of", "workspace")


def launched(r, terminal, fields):
    """Record a terminal a session started, so a close of it can be judged: `retired-terminal terminal= of=
    [workspace=] launched=<now>`. The time is stamped here, never given: `launched=`, `seat=` and `closed=` are bad
    input (RosterError), as is any key but `of=` and `workspace=`. A terminal any roster row already names (a seat's
    live one included) is refused (EditRefused) and never re-stamped, so the 30 minutes the judge allows cannot be restarted.
    A workspace these rows name and no other row does is a probe workspace, which the paradev archive guard's launch
    route judges."""
    if not terminal or "=" in terminal or any(c.isspace() for c in terminal):
        raise RosterError("launched needs one terminal id with no spaces or `=`, found %r" % terminal)
    for key in fields:
        if key not in LAUNCHED_FIELDS:
            raise RosterError("launched takes only of=<name> and workspace=<id>, not %s= (the time is stamped by "
                              "the verb)" % key)
    for key in LAUNCHED_FIELDS:
        if key in fields and not fields[key]:
            raise RosterError("launched: %s= is empty" % key)
    if "of" not in fields:
        raise RosterError("launched needs of=<seat-or-orchestrator name>")
    if terminal in _roster_ids(r):
        raise EditRefused("terminal %s already has a row in this roster: a launch is recorded once, and a live "
                          "seat's terminal is not a launch" % terminal)
    row = {"terminal": terminal, "of": fields["of"]}
    if "workspace" in fields:
        row["workspace"] = fields["workspace"]
    row["launched"] = now_iso()
    r.rows.insert(_trail_at(r), ("retired-terminal", row))


def _scan(root, readers, wanted, except_records=None):
    """`(matches, skipped)` over the folders under `root`: `readers` is `[(file name, reader)]`, each reader returns the
    list of ids (terminal or workspace) the file names. A file that cannot be read is a skip, never the end of the
    scan; an entry that differs from the file's name only in case is no file (`address.case_variant_only`); a folder
    whose realpath is `except_records`' is left out."""
    skip = os.path.realpath(except_records) if except_records else None
    matches, skipped = [], []
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        if not os.path.isdir(folder) or (skip is not None and os.path.realpath(folder) == skip):
            continue
        hit = False
        for file_name, reader in readers:
            target = os.path.join(folder, file_name)
            if not os.path.lexists(target):
                continue
            if not os.path.isfile(target):
                if not address.case_variant_only(folder, file_name):
                    skipped.append((folder, "%s is not a regular file" % file_name))
                continue
            try:
                ids = reader(folder)
            except (RosterError, address.BadInput) as exc:
                skipped.append((folder, "%s does not parse (%s)" % (file_name, exc)))
                continue
            except UnicodeDecodeError:
                skipped.append((folder, "%s is not valid UTF-8" % file_name))
                continue
            except OSError as exc:
                skipped.append((folder, "%s is unreadable (%s)" % (file_name, exc.strerror or exc)))
                continue
            hit = hit or wanted in ids
        if hit:
            matches.append(folder)
    return matches, skipped


def _roster_ids(r):
    """Every terminal id a parsed roster names: `terminal=` of an orchestrator, seat, retired or retired-terminal row,
    and a seat's `successor=` and a seat or retired row's `setup_terminal=`."""
    ids = []
    for kind, row in r.rows:
        if kind in ("orchestrator", "seat", "retired", "retired-terminal"):
            ids.extend(row[k] for k in ("terminal", "successor", "setup_terminal") if row.get(k))
    return ids


def _roster_terminals(folder):
    return _roster_ids(read(folder))


def _address_terminals(folder):
    addr = address.read(folder)
    return [addr["prev_terminal"]] if addr and addr["prev_terminal"] else []


def find_terminal(root, terminal, except_records=None):
    """The records folders under `root` that name `terminal`, as `(matches, skipped)`: on a roster row (`terminal=` of
    an orchestrator, seat, retired or retired-terminal row, a seat's `successor=`, a `setup_terminal=`) or as the address's
    `prev_terminal`. `except_records` is the caller's own folder, left out by realpath. A roster or address that
    cannot be read or parsed is a skip, so one broken folder neither ends the scan nor stands for an answer."""
    return _scan(root, [(ROSTER_NAME, _roster_terminals), (address.FILE_NAME, _address_terminals)], terminal,
                 except_records)


def _roster_workspaces(folder):
    """Every workspace id a roster names: `workspace=` of a row of any kind. A comment or blank line is `(None, text)`
    in `rows`, no row, so it is passed over."""
    return [row["workspace"] for kind, row in read(folder).rows if kind is not None and row.get("workspace")]


def find_workspace(root, workspace, except_records=None):
    """The records folders under `root` whose roster names `workspace` on a row of any kind, as `(matches, skipped)`,
    with `except_records` and the skips as in `find_terminal`."""
    return _scan(root, [(ROSTER_NAME, _roster_workspaces)], workspace, except_records)


def retire(r, name, archived=None):
    row = r.seat(name)
    if row is None:
        raise EditRefused("no seat named %r" % name)
    if r.retired_row(name) is not None:
        raise EditRefused(_retired_exists(name))
    off = row.get("mcp-off")
    if off and off != "-":
        raise EditRefused("seat %r still records MCP servers it switched off (mcp-off=%s): run `orch-seat-mcp clear` "
                          "first; when that cannot run (a settings file it refuses, a folder git no longer reads), "
                          "tell the partner, who may run `orch-roster set %s mcp-off=-` once the folder's "
                          "deniedMcpServers entries are dealt with" % (name, off, name))
    new = {"name": name}
    for key in ("workspace", "terminal", "setup_terminal"):
        if key in row:
            new[key] = row[key]
    if archived is not None:
        new["archived"] = _resolve_now({"archived": archived})["archived"]
    r.rows[_index(r, row)] = ("retired", new)


def purge(r, name):
    row = r.retired_row(name)
    if row is None:
        raise EditRefused("no retired row named %r" % name)
    if any(p.get("seat") == name for p in r.prs):
        raise EditRefused("a pr row still names %r: remove it first" % name)
    r.rows.remove(("retired", row))


def _known(r, name):
    return name == "-" or r.seat(name) is not None or r.retired_row(name) is not None


def pr_add(r, number, fields):
    if "repo" not in fields:
        raise RosterError("pr add needs repo=<owner/name>")
    if r.pr(fields["repo"], number) is not None:
        raise EditRefused("pr %s#%s is already listed" % (fields["repo"], number))
    if not _known(r, fields.get("seat", "-")):
        raise EditRefused("no seat or retired row named %r" % fields["seat"])
    row = {"number": str(number)}
    row.update((k, v) for k, v in fields.items() if k != "number")
    r.rows.append(("pr", row))


def _find_pr(r, number, repo):
    found = [p for p in r.prs if p["number"] == str(number) and (repo is None or p["repo"] == repo)]
    if not found:
        raise EditRefused("no pr row for %s%s" % (number, " in %s" % repo if repo else ""))
    if len(found) > 1:
        raise RosterError("pr %s is listed under more than one repo: pass repo=<owner/name>" % number)
    return found[0]


def pr_set(r, number, fields):
    row = _find_pr(r, number, fields.get("repo"))
    if "seat" in fields and not _known(r, fields["seat"]):
        raise EditRefused("no seat or retired row named %r" % fields["seat"])
    row.update((k, v) for k, v in fields.items() if k != "number")


def pr_remove(r, number, repo=None):
    row = _find_pr(r, number, repo)
    r.rows.remove(("pr", row))

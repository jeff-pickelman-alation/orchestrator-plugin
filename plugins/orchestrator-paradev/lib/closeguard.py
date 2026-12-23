"""The close guard: the judge `orch-close` runs before it ends a terminal, a pane or a workspace, and the closes
themselves. `closerun.py` gathers the facts and prints; this module holds no argument parsing and never exits.

The judge is pure. It takes the target, what the records say (`Owned`), what the host lists right now (`Live`) and what
the caller's own environment says (`Own`), and answers allowed or refused with the first failed condition. Facts the
agent writes (the records) are checked against facts it does not write (the live listings, `$SUPERSET_TERMINAL_ID`,
`$SUPERSET_WORKSPACE_ID`, the own workspace's tag), so a mistyped id or a wrong-looking session is refused. A roster row
written by hand is trusted: the judge cannot tell it from a row a command wrote. It is a guard against a mistaken id,
not against a hostile agent.
"""
import calendar
import json
import time
import urllib.parse

import closeverbs
import launcher
import orcname
import paradevws
import shellprocs
from paradevws import Stop

EXIT_FAILED = 1
EXIT_BAD = 2
EXIT_REFUSED = 3
EXIT_NOT_CLOSED = 6

CALL_TIMEOUT = 30
LAUNCH_WINDOW = 30 * 60   # a launch row makes its terminal closable for this long after `launched=`
CLOSABLE = ("exited", "finished", "gone")   # the predecessor classes `orch-own-workspace` closes
# A pane that shows no terminal: these kinds may be closed in the own workspace; a chat pane never (closing it may end
# the chat session, which no probe has shown otherwise), and any other kind is refused until it is named here.
OPEN_PANE_KINDS = ("diff", "file", "browser")
CHAT_PANE_KIND = "chat"
LAUNCHED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A `workspaces create --agent` writes the workspace and starts its agent's terminal in one call: the two host `createdAt`
# values were 110 to 206 ms apart over five creates (docs/platform-notes.md § Close guard facts). A create that reused an
# existing workspace, or an agent started by a later call in a workspace made without one, starts its terminal after a
# person or an agent acted again (12.4 s for a scripted `agents create` right after the create). So a launch terminal
# within this bound of its workspace's own `createdAt` shows the create that made the workspace started it. The bound is
# over 20 times the largest gap seen and well under a reuse; never widened to admit a later agent.
CREATE_GAP_MS = 5 * 1000
PENDING = object()   # a launch fact counted only once every cheaper condition allows (`LaunchFacts.only_copy`)
# `superset sessions list` (CLI 2.0.19): the host lists a workspace's chat sessions newest update first, closed ones
# included, cuts the list at the limit, then drops rows of an unknown harness. Read from the host's source in the app
# bundle, not seen on a populated listing; docs/platform-notes.md § Close guard hook.
CHATS_LIMIT = 200
NO_CHAT_RUNTIME = "chat sessions are not available on this host"  # the host's error when it has no chat runtime
# What stands in for an id that does not look like one (`closeverbs.ID`): a chat id is any non-empty string the host was
# given.
UNPRINTABLE_ID = "<unprintable id>"


def call_default(cmd, timeout=CALL_TIMEOUT):
    return launcher.run(cmd, timeout=timeout, failed=EXIT_FAILED)


# ---------------------------------------------------------------- the records

def parse_roster(text):
    """`orch-roster show` output as [(kind, {key: value})], values decoded."""
    rows = []
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        if not kind:
            continue
        fields = dict((k, urllib.parse.unquote(v)) for k, _, v in (tok.partition("=") for tok in rest.split()
                                                                     if "=" in tok))
        rows.append((kind, fields))
    return rows


class Owned(object):
    """What the records name: `workspaces` (a seat or retired row's `workspace=`), `seat_terminals` (a seat's
    `terminal=` or `successor=`, a retired row's `terminal=`, a retired-terminal row with `seat=`), `launches` (a
    retired-terminal row with `launched=`, by terminal: not seat-side, judged by the launch rule), the orchestrator
    row's workspace and the address state. A retired-terminal row with only `of=` is the orchestrator's own and is
    neither. `orch_terminals`: the orchestrator row's terminal and the address's `prev_terminal`; `seat_branches`: every
    seat row's `branch=`; `setup_terminals`: terminal id -> the `workspace=` (None when the row has none) of each seat
    or retired row that names it as `setup_terminal=`, one entry per row."""

    def __init__(self, workspaces, seat_terminals, launches, orch_workspace, state, orch_terminals=(),
                 seat_branches=(), setup_terminals=None):
        self.workspaces = workspaces
        self.seat_terminals = seat_terminals
        self.launches = launches
        self.orch_workspace = orch_workspace
        self.state = state
        self.orch_terminals = set(orch_terminals)
        self.seat_branches = set(seat_branches)
        self.setup_terminals = setup_terminals or {}


def owned(rows, address):
    workspaces, seat_terminals, launches, orch_workspace = set(), set(), {}, None
    orch_terminals = set(t for t in [(address or {}).get("prev_terminal")] if t)
    seat_branches, setup_terminals = set(), {}
    for kind, row in rows:
        if kind in ("seat", "retired") and row.get("setup_terminal") not in (None, "", "-"):
            setup_terminals.setdefault(row["setup_terminal"], []).append(row.get("workspace") or None)
        if kind == "orchestrator":
            orch_workspace = row.get("workspace") or orch_workspace
            if row.get("terminal"):
                orch_terminals.add(row["terminal"])
        elif kind == "seat":
            if row.get("branch") not in (None, "", "-"):
                seat_branches.add(row["branch"])
            for key in ("terminal", "successor"):
                if row.get(key) and row[key] != "-":
                    seat_terminals.add(row[key])
            if row.get("workspace"):
                workspaces.add(row["workspace"])
        elif kind == "retired":
            if row.get("terminal"):
                seat_terminals.add(row["terminal"])
            if row.get("workspace"):
                workspaces.add(row["workspace"])
        elif kind == "retired-terminal" and row.get("terminal"):
            if row.get("launched"):
                launches[row["terminal"]] = row
            elif row.get("seat"):
                seat_terminals.add(row["terminal"])
    return Owned(workspaces, seat_terminals, launches, orch_workspace, (address or {}).get("state"), orch_terminals,
                 seat_branches, setup_terminals)


def predecessors(rows, address, continuation_me):
    """The candidates for "my own predecessor's terminal", as [[terminal, [labels]]]: the address's `prev_terminal`,
    the roster's `orchestrator` row terminal and its newest `retired-terminal` row with neither `seat=` nor `launched=`
    (the orchestrator's own: the trail of a seat's replaced terminal and a launch are not), and the continuation's Me
    line terminal when the roster has no orchestrator terminal. `continuation_me` is that Me-line terminal or None. The one
    source for `orch-own-workspace` and `orch-close`."""
    candidates = []

    def add(tid, label):
        for cand in candidates:
            if cand[0] == tid:
                cand[1].append(label)
                return
        candidates.append([tid, [label]])

    if (address or {}).get("prev_terminal"):
        add(address["prev_terminal"], "address prev_terminal")
    orch, retired = None, None
    for kind, row in rows:
        if kind == "orchestrator" and row.get("terminal"):
            orch = row["terminal"]
        elif (kind == "retired-terminal" and row.get("terminal") and "seat" not in row
              and "launched" not in row):
            retired = row["terminal"]   # the newest one is written last
    if orch:
        add(orch, "roster orchestrator row")
    if retired:
        add(retired, "roster retired-terminal row")
    if not orch and continuation_me:
        add(continuation_me, "continuation Me line")
    return candidates


def older_predecessors(rows, address, own=None):
    """({terminal: of}, [(terminal, why)]): the terminals of earlier orchestrators of this effort that `orch-own-workspace`
    may judge beside the direct predecessor, and each terminal it left out with the reason. The proof is the roster's
    `retired-terminal` row with `handed=` (`orch-roster me` writes it only when the replaced terminal was the address's
    `prev_terminal`: a hand-over, not a guessed `--terminal`), no `seat=`/`launched=`, and an `of=`. A terminal is left out
    when it is the caller's own, the address's `prev_terminal` or the `orchestrator` row's (the direct predecessor, judged
    by its own paths), when any other row names it (a seat's, a retired seat's, a setup terminal, a trail or a launch
    row), or when its
    `of=` names a seat (by `name=`, `from=` or `session=`). The newest trail row is not special: before `me` runs at a
    boot it is the grandparent's."""
    address = address or {}
    direct = set(t for t in (own, address.get("prev_terminal")) if t)
    seat_names, taken, handed = set(), set(), []
    for kind, row in rows:
        if kind == "orchestrator" and row.get("terminal"):
            direct.add(row["terminal"])
        elif kind == "seat":
            seat_names.update(row[k] for k in ("name", "from", "session") if row.get(k))
            taken.update(row[k] for k in ("terminal", "successor", "setup_terminal") if row.get(k) and row[k] != "-")
        elif kind == "retired":
            taken.update(row[k] for k in ("terminal", "setup_terminal") if row.get(k) and row[k] != "-")
        elif kind == "retired-terminal" and row.get("terminal"):
            if "seat" in row or "launched" in row:
                taken.add(row["terminal"])
            elif row.get("handed") and row.get("of"):
                handed.append(row)
    older, left_out = {}, []
    for row in handed:
        tid, of = row["terminal"], row["of"]
        if tid in direct:
            continue  # judged as the direct predecessor, by its own paths
        if tid in taken:
            left_out.append((tid, "another roster row names this terminal (a seat's, a trail or a launch)"))
        elif of in seat_names:
            left_out.append((tid, "its of= names a seat, not an orchestrator"))
        else:
            older[tid] = of
    return older, left_out


# ---------------------------------------------------------------- what the host lists and the caller's own facts

class Live(object):
    """`terminals`: ids listed in the target workspace (an exited one is listed); `panes`: pane id ->
    {"terminalId", "kind"} for every pane of the listing; `workspaces`: id -> {"name", "tags", "path", "session"}
    (`session`: `paradevws.is_session`);
    `dirty`: workspace id -> "" (clean), one line naming the work its worktree holds (`worktreework.held_work`), or
    None (not readable); `elsewhere`: terminal id -> True when another records folder names it; `now`: epoch seconds;
    `live_terminals`: for an archive, terminal id -> title of every terminal the workspace lists that has not exited;
    `live_chats`: for an archive, chat session id -> {"title", "terminal"} of every chat session the workspace lists as
    live (`live_chats_of`); `chats_unread`: the Stop of a chat listing that failed on an online address, raised by the
    caller only once the judge allows, so every other refusal is still printed; `launch`: the `LaunchFacts` of an
    archive on the launch route, None when not gathered; `setup`: the `SetupFacts` of an online archive whose
    workspace lists a recorded setup terminal, None when not gathered."""

    def __init__(self, terminals=(), panes=None, workspaces=None, dirty=None, elsewhere=None, now=None,
                 live_terminals=None, live_chats=None, chats_unread=None, launch=None, setup=None):
        self.terminals = set(terminals)
        self.panes = panes or {}
        self.workspaces = workspaces or {}
        self.dirty = dirty or {}
        self.elsewhere = elsewhere or {}
        self.now = time.time() if now is None else now
        self.live_terminals = live_terminals or {}
        self.live_chats = live_chats or {}
        self.chats_unread = chats_unread
        self.launch = launch
        self.setup = setup


class LaunchFacts(object):
    """What the launch route of an archive (`_archive_launched`) reads beside `Live`, each None when it was not
    gathered, which refuses. `listing`: terminal id -> {"exited", "created" (epoch ms)} of every terminal the workspace
    lists (`listed_terminals_of`); `created`: the workspace's host `createdAt` in epoch ms; `others`: "" when no other
    records folder names the workspace or a listed terminal, else why; `branch`: "" when the worktree's branch may be
    counted, else why not; `only_copy`: "" when every commit of that branch is on a ref of its remote, else the count,
    and PENDING until the judge asks for it (the count fetches, so it runs last); `where`: the (git dir, branch, remote)
    that count runs on, set by the gatherer when `branch` is ""."""

    def __init__(self, listing=None, created=None, others=None, branch=None, only_copy=PENDING, where=None):
        self.listing = listing
        self.created = created
        self.others = others
        self.branch = branch
        self.only_copy = only_copy
        self.where = where


class SetupFacts(object):
    """What the setup route of an archive (`_setup_rule`) reads beside `Live`, each None when it was not gathered,
    which refuses. `listing`: `listed_terminals_of` the workspace's terminal listing; `attached`: terminal id -> the
    listing's raw `attached` value; `created`: the workspace's host `createdAt` in epoch ms; `worktree`: its folder
    from the host listing; `others`: "" when the strict search found this folder and no other naming the terminal,
    else why; `first` / `second`: the two `shellprocs.Sample`s, at least `SETUP_SAMPLE_GAP` apart, and `screen`: the
    terminal's screen text read after the second, all three PENDING until the judge asks for them (they are taken
    last, right before the close). `listing` and `attached` are read again after the screen, since that read can move the
    terminal's `createdAt`."""

    def __init__(self, listing=None, attached=None, created=None, worktree=None, others=None, first=PENDING,
                 second=PENDING, screen=PENDING):
        self.listing = listing
        self.attached = attached
        self.created = created
        self.worktree = worktree
        self.others = others
        self.first = first
        self.second = second
        self.screen = screen


class Own(object):
    """`terminal` / `workspace`: `$SUPERSET_TERMINAL_ID` and `$SUPERSET_WORKSPACE_ID` (None when unset); `classes`:
    terminal id -> the class `orch-own-workspace` gives a predecessor candidate."""

    def __init__(self, terminal=None, workspace=None, classes=None):
        self.terminal = terminal
        self.workspace = workspace
        self.classes = classes or {}


class Verdict(object):
    """`partner`: the raw commands a refusal offers your partner in place of the raw form of the target, or None.
    `closes`: the terminals an allowed archive closes before it runs, and `route` the route that named them (`launch`
    or `setup`), each with its own dry-run line, re-list and trailer. `pending`: the name of a fact the judge needs
    before it can answer (`LaunchFacts.only_copy`, `SetupFacts` samples); such a verdict is never an allow."""

    def __init__(self, allowed, reason, partner=None, closes=(), pending=None, route=None):
        self.allowed = allowed
        self.reason = reason
        self.partner = partner
        self.closes = list(closes)
        self.pending = pending
        self.route = route


def _yes(note):
    return Verdict(True, note)


def _no(reason):
    return Verdict(False, reason)


def listed_panes(listing):
    """Every pane of a `panes list` JSON as {id: {"terminalId", "kind"}}, panes with no terminal included (the kind is
    what tells a chat pane from a diff pane), main-area tabs then sidebar tabs."""
    out = {}
    tabs = list(listing.get("tabs") or []) + list((listing.get("sidebar") or {}).get("tabs") or [])
    for tab in tabs:
        for pane in tab.get("panes") or []:
            if isinstance(pane, dict) and pane.get("id"):
                out[pane["id"]] = {"terminalId": pane.get("terminalId") or None, "kind": pane.get("kind")}
    return out


def parse_launched(value):
    """Epoch seconds, or None when `value` is not a `YYYY-MM-DDThh:mm:ssZ` stamp."""
    try:
        return calendar.timegm(time.strptime(value or "", LAUNCHED_FORMAT))
    except ValueError:
        return None


def _launch_rule(tid, wid, row, live):
    """None when a launch row allows closing `tid` in `wid`, else why not: the row's workspace (when it has one) is
    `wid`, `launched=` is a past time within the window, and no other records folder names the terminal."""
    if row.get("workspace") and row["workspace"] != wid:
        return "the launch row for %s names workspace %s, not %s" % (tid, row["workspace"], wid)
    stamp = parse_launched(row.get("launched"))
    if stamp is None:
        return "the launch row for %s has an unreadable launched= (%r)" % (tid, row.get("launched"))
    if stamp > live.now:
        return "the launch row for %s has a launched= time in the future (%s)" % (tid, row["launched"])
    if live.now - stamp > LAUNCH_WINDOW:
        return "the launch row for %s is older than %d minutes (launched %s): a launch row is for a close right after it" % (
            tid, LAUNCH_WINDOW // 60, row["launched"])
    if live.elsewhere.get(tid):
        return "another records folder under the root names terminal %s" % tid
    return None


def _terminal(tid, wid, owned_, live, own):
    if own.terminal and tid == own.terminal:
        return _no("%s is your own terminal ($SUPERSET_TERMINAL_ID)" % tid)
    in_own = bool(own.workspace) and wid == own.workspace
    if in_own and not own.terminal:
        return _no("$SUPERSET_TERMINAL_ID is unset, so your own terminal cannot be told from another in your own "
                   "workspace")
    row = owned_.launches.get(tid)
    roster_ws = wid in owned_.workspaces
    launch_ws = any(r.get("workspace") == wid for r in owned_.launches.values())
    if not (roster_ws or in_own or launch_ws):
        return _no("workspace %s is on no roster row, is not your own workspace and no launch row names it" % wid)
    if tid not in live.terminals and not any(p.get("terminalId") == tid for p in live.panes.values()):
        return _no("terminal %s is not live in workspace %s (no terminal listing and no pane shows it)" % (tid, wid))
    why = []
    if roster_ws:
        if tid in owned_.seat_terminals:
            return _yes("terminal %s is on a seat-side roster row" % tid)
        why.append("terminal %s is on no seat-side roster row" % tid)
        if wid in owned_.setup_terminals.get(tid, ()):
            why.append("it is the setup terminal a create recorded for %s: orch-close --archive %s closes it once it "
                       "is the only live terminal there and idle" % (wid, wid))
    if in_own:
        cls = own.classes.get(tid)
        if cls in CLOSABLE:
            return _yes("terminal %s is your predecessor's (%s)" % (tid, cls))
        why.append("terminal %s is not a closable predecessor of yours (%s)" % (
            tid, "classed %s; only %s close" % (cls, "/".join(CLOSABLE)) if cls else "no predecessor source names it"))
    if row is not None:
        reason = _launch_rule(tid, wid, row, live)
        if reason is None:
            return _yes("terminal %s is the one launch row's terminal in workspace %s" % (tid, wid))
        why.append(reason)
    elif launch_ws:
        why.append("terminal %s is not the terminal a launch row names" % tid)
    return _no("; ".join(why))


def _pane(pid, wid, target, owned_, live, own):
    pane = live.panes.get(pid)
    if pane is None:
        return _no("pane %s is not listed in workspace %s" % (pid, wid))
    kind = pane.get("kind")
    in_own = bool(own.workspace) and wid == own.workspace
    if kind == CHAT_PANE_KIND:
        return _no("pane %s is a chat pane: closing it may end the chat session (no probe shows otherwise)" % pid)
    if pane.get("terminalId"):
        if target.get("keep_terminal") and in_own:
            return _yes("pane %s shows a terminal and --keep-terminal keeps it, in your own workspace" % pid)
        return _terminal(pane["terminalId"], wid, owned_, live, own)
    if kind in OPEN_PANE_KINDS and in_own:
        return _yes("pane %s is a %s pane in your own workspace" % (pid, kind))
    if kind in OPEN_PANE_KINDS:
        return _no("pane %s is a %s pane, closable only in your own workspace" % (pid, kind))
    return _no("pane %s shows no terminal and is of kind %s: only a %s pane in your own workspace closes" % (
        pid, kind or "unknown", "/".join(OPEN_PANE_KINDS)))


def domain_tag(live, own):
    """(tag, None) or (None, why not): the tag `T` of the own workspace whose name carries `T` (`[orc] T`, or the
    legacy `T-orchestrator`, either with a leading `? `), read from the live listing; other tags are ignored."""
    if not own.workspace:
        return None, "$SUPERSET_WORKSPACE_ID is unset, so your own workspace's tag cannot be read"
    entry = live.workspaces.get(own.workspace)
    if entry is None:
        return None, "your own workspace %s is not in the live workspace listing" % own.workspace
    name = entry.get("name") if isinstance(entry.get("name"), str) else ""
    parsed = orcname.parse(name)
    tags = entry.get("tags") or []
    found = sorted(set(t for t in tags if parsed and parsed[0] == t))
    if len(found) != 1:
        return None, ("your own workspace %s (name %r, tags %s) carries no single tag it is named for (%r or %r)" % (
            own.workspace, name, ", ".join(tags) or "none", orcname.workspace_name("<tag>"), orcname.legacy_name("<tag>")))
    return found[0], None


def _bound_to_caller(owned_, own):
    """None when the records folder is the caller's: the `orchestrator` row's workspace equals `$SUPERSET_WORKSPACE_ID`
    (the env only, never the row for both sides). A tokenless path rests on it."""
    if not own.workspace:
        return "$SUPERSET_WORKSPACE_ID is unset, so this records folder cannot be tied to your workspace"
    if not owned_.orch_workspace:
        return ("the roster has no orchestrator row with workspace=: a boot under the current text writes it "
                "(orch-roster me --workspace)")
    if owned_.orch_workspace != own.workspace:
        return "the records folder's orchestrator row names workspace %s, not yours (%s)" % (
            owned_.orch_workspace, own.workspace)
    return None


def _archive(wid, target, owned_, live, own):
    closed = owned_.state == "closed"
    entry = live.workspaces.get(wid)
    if entry is None:
        return _no("workspace %s is not in the live workspace listing" % wid)
    if target.get("own"):
        if not own.workspace or wid != own.workspace:
            return _no("--own names %s, not your own workspace ($SUPERSET_WORKSPACE_ID %s)" % (wid, own.workspace or "unset"))
        if not closed:
            return _no("--own needs a closed address (it is %s): the effort is not closed" % (owned_.state or "unknown"))
        why = _bound_to_caller(owned_, own)
        if why:
            return _no(why)
        if entry.get("session"):
            return _held(wid, entry, live) or _yes("your own session workspace, on a closed address, and its folder "
                                                   "holds nothing beyond the host's empty first commit")
        return _yes("your own workspace, on a closed address")
    tag, why = domain_tag(live, own)
    if why:
        return _no(why)
    if tag not in (entry.get("tags") or []):
        return _no("workspace %s does not carry the effort's tag %s" % (wid, tag))
    if own.workspace and wid == own.workspace:
        return _no("%s is your own workspace: use --own" % wid)
    if wid not in owned_.workspaces and not closed:
        if launch_rows_for(owned_, wid):
            return _archive_launched(wid, entry, owned_, live)
        return _no("workspace %s is on no roster row and the address is not closed" % wid)
    if closed:
        why = _bound_to_caller(owned_, own)
        if why:
            return _no(why)
    held = _held(wid, entry, live)
    if held:
        return held
    if (live.live_terminals or live.live_chats) and not closed:
        setup = setup_terminal_of(owned_, wid, live.live_terminals)
        if setup and set(live.live_terminals) == {setup} and not live.live_chats:
            return _archive_setup(wid, setup, tag, owned_, live)
        return _live_sessions(wid, owned_, live.live_terminals, live.live_chats, setup)
    return _yes("workspace %s carries tag %s, is %s, and %s" % (
        wid, tag, "on a roster row" if wid in owned_.workspaces else "swept on a closed address",
        "its session folder holds nothing beyond the host's empty first commit" if entry.get("session") else
        "its worktree is clean"))


def _held(wid, entry, live):
    """The refusal when the folder of `wid` holds work or could not be read (`Live.dirty`), else None. A session
    workspace's folder is named as one: what it holds is read by `worktreework.session_held`."""
    where = "session folder" if entry.get("session") else "worktree"
    dirty = live.dirty.get(wid)
    if dirty is None:
        return _no("the %s of %s could not be read as its own git checkout, so its work could not be checked" % (
            where, wid))
    if dirty:
        return _no("the %s of %s holds work the archive could lose: %s" % (where, wid, dirty))
    return None


def launch_rows_for(owned_, wid):
    """{terminal: row} of this folder's launch rows whose `workspace=` is `wid`."""
    return dict((tid, row) for tid, row in owned_.launches.items() if row.get("workspace") == wid)


def listed_terminals_of(data):
    """{terminal id: {"exited", "created"}} of a `terminals list` JSON, or None when it is not a `sessions` list of
    objects each with a non-empty string `terminalId`, a boolean `exited` and a numeric `createdAt` (epoch ms): on the
    launch route an empty listing is evidence, so a shape this reader does not know must not read as empty."""
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), list):
        return None
    out = {}
    for row in data["sessions"]:
        if not isinstance(row, dict) or not isinstance(row.get("terminalId"), str) or not row["terminalId"]:
            return None
        created = row.get("createdAt")
        if not isinstance(row.get("exited"), bool) or isinstance(created, bool) or not isinstance(created, (int, float)):
            return None
        out[row["terminalId"]] = {"exited": row["exited"], "created": int(created)}
    return out


def parse_created(value):
    """Epoch ms of a host `createdAt` stamp (`YYYY-MM-DDThh:mm:ss[.fff]Z`), else None."""
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    base, dot, frac = value[:-1].partition(".")
    if dot and not (frac.isdigit() and frac):
        return None
    try:
        secs = calendar.timegm(time.strptime(base, LAUNCHED_FORMAT[:-1]))
    except ValueError:
        return None
    return secs * 1000 + (int((frac + "000")[:3]) if dot else 0)


def _archive_launched(wid, entry, owned_, live):
    """The launch route of an online archive: `wid` is on no roster row, and launch rows of this folder name it. A
    launch row is also what an orchestrator writes for a terminal it started in a workspace that is NOT its own (a
    create that reused one), so the row alone never says the effort made the workspace: a host fact must. Allowed only
    while every terminal the workspace lists is one of those launch rows' terminals, the first of them was started
    within CREATE_GAP_MS of the workspace's own creation (the `create --agent` that made it), nothing names it or them
    in another folder, and neither the worktree nor its branch holds anything only there. The allow names the terminals
    the archive closes first: once closed, a terminal leaves the listing and the host link with it."""
    rows = launch_rows_for(owned_, wid)
    facts = live.launch
    if facts is None:
        return _no("workspace %s is on no roster row, and the facts its launch rows need were not gathered" % wid)
    if wid == owned_.orch_workspace:
        return _no("workspace %s is the roster's orchestrator row workspace" % wid)
    name = entry.get("name") if isinstance(entry.get("name"), str) else ""
    if orcname.parse(name):
        return _no("workspace %s is named like an orchestrator's workspace (%r)" % (wid, name))
    if facts.listing is None:
        return _no("the terminal listing of %s could not be read as terminals with an id, an exited flag and a "
                   "createdAt, so its terminals were not gathered" % wid)
    if not facts.listing:
        return _no("workspace %s lists no terminal, so nothing the host wrote ties it to the launch rows that name it: "
                   "a probe workspace is archived by orch-close --archive alone while its launch terminal is still "
                   "listed (a --terminal close first removes that link); the effort's close-out archives it once the "
                   "address is closed" % wid)
    for tid in sorted(facts.listing):
        if tid not in rows:
            return _no("terminal %s is listed in %s and no launch row of this folder names it there: not this "
                       "effort's to close" % (shown_id(tid), wid))
        if tid in owned_.seat_terminals:
            return _no("terminal %s of %s is also on a seat-side roster row" % (tid, wid))
        if tid in owned_.orch_terminals:
            return _no("terminal %s of %s is the orchestrator's (its row or the address's prev_terminal)" % (tid, wid))
        stamp = parse_launched(rows[tid].get("launched"))
        if stamp is None or stamp > live.now:
            return _no("the launch row for %s has an unreadable or future launched= (%r)" % (
                tid, rows[tid].get("launched")))
    if facts.created is None:
        return _no("the createdAt of workspace %s could not be read" % wid)
    first = min(sorted(facts.listing), key=lambda t: facts.listing[t]["created"])
    gap = facts.listing[first]["created"] - facts.created
    if abs(gap) > CREATE_GAP_MS:
        return _no("terminal %s was started %.1f s %s workspace %s was created (bound %d s): a workspace a create reused, "
                   "or one made without --agent and given an agent later, is not shown to be this effort's. Create a "
                   "probe workspace with --agent in one call and archive it with orch-close --archive" % (
                       first, abs(gap) / 1000.0, "after" if gap > 0 else "before", wid, CREATE_GAP_MS // 1000))
    ending = set(sid for tid in facts.listing for sid in chats_on(live.live_chats, tid))
    other_chats = sorted(sid for sid in live.live_chats if sid not in ending)
    if other_chats:
        return Verdict(False, "; ".join("%s is listed live in workspace %s on no launch terminal: your partner's to "
                                        "close" % (chat_label(sid, live.live_chats[sid]), wid) for sid in other_chats),
                       partner=[chat_close_cmd(wid, sid) for sid in other_chats if shown_id(sid) == sid])
    if facts.others is None:
        return _no("the other records folders were not searched for %s, so its facts were not gathered" % wid)
    if facts.others:
        return _no(facts.others)
    held = _held(wid, entry, live)
    if held:
        return held
    if facts.branch is None:
        return _no("the branch of %s could not be read, so its facts were not gathered" % wid)
    if facts.branch:
        return _no(facts.branch)
    if facts.only_copy is PENDING:
        return Verdict(False, "the commits of the branch of %s are not counted yet" % wid, pending="only_copy")
    if facts.only_copy is None:
        return _no("the commits of the branch of %s could not be counted, so its facts were not gathered" % wid)
    if facts.only_copy:
        return _no(facts.only_copy)
    closes = sorted(facts.listing)
    return Verdict(True, "workspace %s carries the effort's tag, is on no roster row and only this folder's launch rows "
                         "name it and its terminals (%s, started %.1f s after it was created); no other folder names "
                         "them, its worktree holds no work and every commit of its branch is on a remote ref: the "
                         "archive closes %s first" % (wid, ", ".join(closes), gap / 1000.0, ", ".join(closes)),
                   closes=closes, route="launch")


# The setup route of an online archive: a seat workspace's setup terminal, the shell a host types the project's setup
# command into at the create (`references/create.md` step 5 records its id). Two process samples this far apart, at
# least: a command run between them moves the shell's CPU time or its pid.
SETUP_SAMPLE_GAP = 1.0
KEEP_ROW = "nothing was archived, so leave the roster row as it is"  # a retire chained after a refusal marks it archived


def setup_terminal_of(owned_, wid, terminals):
    """The first of `terminals` (ids) a seat or retired row records as `wid`'s `setup_terminal=`, else None."""
    for tid in sorted(terminals):
        if wid in owned_.setup_terminals.get(tid, ()):
            return tid
    return None


def setup_screen_reason(text):
    """None when the screen ends at the prompt the setup command was typed after: its last non-blank line,
    right-stripped, is a non-empty proper prefix of its first (the host typed the command after that prompt). Text
    typed at the prompt and not sent, output still being written, or a screen the command line scrolled off: why not.
    A partial line that happens to be a prefix of the setup command passes; it is all that is lost."""
    if not isinstance(text, str):
        return "its screen could not be read"
    lines = [line.rstrip() for line in text.split("\n") if line.strip()]
    if len(lines) < 2 or not (lines[-1] and lines[0].startswith(lines[-1]) and len(lines[-1]) < len(lines[0])):
        return "its screen does not end at the prompt its setup command was typed after (last line: %s)" % (
            terminal_title(lines[-1] if lines else ""))
    return None


def attached_of(data):
    """{terminal id: the raw `attached` value} of a `terminals list` JSON."""
    rows = data.get("sessions") if isinstance(data, dict) else None
    return dict((s.get("terminalId"), s.get("attached")) for s in rows or [] if isinstance(s, dict))


def attached_reason(value):
    """None when a listing's `attached` value says nobody has the terminal on screen: only the literal false. Missing,
    null or any other value fails closed."""
    return None if value is False else "the listing shows it attached (%s): someone has it on screen" % json.dumps(value)


def stamp_moved(facts, listed):
    """True when the host lists the setup terminal as created (`listed`) after its workspace's create could have made it."""
    return listed - facts.created > CREATE_GAP_MS


def setup_shell_of(sample, facts, listed):
    """(the idle shell the create started, None) from one sample, else (None, why not). It is matched by its own start
    against the workspace's `createdAt`. Once the terminal's own stamp `listed` moved, the id may hold a newer shell, so
    the match must also be the child of the one pty daemon (`shellprocs.daemon_reason`)."""
    shell, why = shellprocs.idle_reason(sample, facts.created, CREATE_GAP_MS, facts.worktree, "its workspace's create")
    if not stamp_moved(facts, listed):
        return shell, why
    if shell is not None:
        why = shellprocs.daemon_reason(sample, shell)
        return (None, why) if why else (shell, None)
    if sample is not None and sample.procs and not shellprocs.pool(sample.procs, facts.created, CREATE_GAP_MS):
        why += ("; the host lists the terminal as created %.1f s after the workspace, so its shell was started again, or the "
                "create started it more than %d s after the workspace" % (
                    (listed - facts.created) / 1000.0, CREATE_GAP_MS // 1000))
    return None, why


def same_setup_shell(first, second, facts, listed):
    """None when two reads of `setup_shell_of` name the same idle shell, under the same daemon once the stamp moved."""
    if stamp_moved(facts, listed) and first.ppid != second.ppid:
        return "the pty daemon changed between the two samples (process %d then %d)" % (first.ppid, second.ppid)
    return shellprocs.same_idle(first, second)


def _setup_rule(tid, wid, owned_, live):
    """None when the archive of `wid` may close its setup terminal `tid`, PENDING when every fact but the samples and
    the screen allows (they are taken last, right before the close), else why not. Every fact is the host's or the
    records'; a fact not gathered refuses."""
    facts = live.setup
    if facts is None:
        return "its facts were not gathered"
    rows = owned_.setup_terminals.get(tid, [])
    if len(rows) != 1:
        return "%d roster rows name it as setup_terminal= (exactly one may)" % len(rows)
    if rows[0] != wid:
        return "the row naming it records workspace %s" % rows[0]
    if tid in owned_.seat_terminals or tid in owned_.orch_terminals or tid in owned_.launches:
        return "another roster row names it too (a seat's terminal, the orchestrator's or a launch row)"
    if facts.listing is None:
        return "the terminal listing could not be read as terminals with an id, an exited flag and a createdAt"
    others = sorted(t for t, v in facts.listing.items() if not v["exited"] and t != tid)
    if others:
        return "the workspace lists other live terminals (%s)" % ", ".join(shown_id(t) for t in others)
    entry = facts.listing.get(tid)
    if entry is None or entry["exited"]:
        return "the terminal listing does not show it live"
    if facts.created is None:
        return "the createdAt of workspace %s could not be read" % wid
    # A stamp later than the create decides nothing alone: a restarted host stamps a running terminal again
    # (`setup_shell_of`).
    early = facts.created - entry["created"]
    if early > CREATE_GAP_MS:
        return "the host lists it as created %.1f s before the workspace was created (bound %d s)" % (
            early / 1000.0, CREATE_GAP_MS // 1000)
    why = attached_reason((facts.attached or {}).get(tid))
    if why:
        return why
    if facts.others is None:
        return "the other records folders were not searched for it"
    if facts.others:
        return facts.others
    if not facts.worktree:
        return "the host listing gives no worktree for workspace %s" % wid
    if PENDING in (facts.first, facts.second, facts.screen):
        return PENDING
    shells = []
    for name, sample in (("first", facts.first), ("second", facts.second)):
        shell, why = setup_shell_of(sample, facts, entry["created"])
        if why:
            return "the %s process sample: %s" % (name, why)
        shells.append(shell)
    if facts.first.at is None or facts.second.at is None or facts.second.at - facts.first.at < SETUP_SAMPLE_GAP:
        return "the two process samples were not %.0f s apart" % SETUP_SAMPLE_GAP
    return same_setup_shell(shells[0], shells[1], facts, entry["created"]) or setup_screen_reason(facts.screen)


def _archive_setup(wid, tid, tag, owned_, live):
    """The setup route of an online archive of a roster workspace: its one live terminal is the setup terminal a create
    recorded on the seat's row. Allowed only when `_setup_rule` allows; the allow names the terminal the archive closes
    first. A refusal offers your partner the terminal's raw close."""
    why = _setup_rule(tid, wid, owned_, live)
    title = terminal_title(live.live_terminals.get(tid))
    if why is PENDING:
        return Verdict(False, "the setup terminal %s is not sampled yet" % tid, pending="setup_idle")
    if why:
        return Verdict(False, "terminal %s (%s) is live in workspace %s and is the setup terminal a create recorded, "
                              "but the archive does not close it: %s; your partner's to close; %s"
                       % (tid, title, wid, why, KEEP_ROW),
                       partner=[terminal_cmd(wid, tid)])
    return Verdict(True, "workspace %s carries tag %s, is on a roster row and its worktree is clean; its one live "
                         "terminal %s is the setup terminal a create recorded, idle at its prompt with nothing running: "
                         "the archive closes it first" % (wid, tag, tid), closes=[tid], route="setup")


TITLE_LIMIT = 60


def terminal_title(raw):
    """A terminal's title as one printable line of at most TITLE_LIMIT characters, or `untitled`. Whatever runs in the
    terminal sets its title, so a raw one could carry a newline that forges a `partner:` line in this command's output."""
    text = " ".join("".join(c if c.isprintable() else " " for c in (raw if isinstance(raw, str) else "")).split())
    if len(text) > TITLE_LIMIT:
        text = text[:TITLE_LIMIT - 3] + "..."
    return text or "untitled"


def shown_id(value):
    """`value` when it looks like an id (`closeverbs.ID`), else UNPRINTABLE_ID: a host id is printed in a verdict line and a
    `partner:` command, where a newline in it would start a forged line."""
    return closeverbs.literal(value, UNPRINTABLE_ID)


def live_chats_of(data):
    """{session id: {"title", "terminal"}} of every row a `sessions list` JSON shows as live, or None when the JSON is
    not a list of objects each with a string `sessionId` and a boolean `live`: a row missing `live` must not read as
    stopped. `live` is "in the host's live registry", which keeps a chat whose agent died until it is closed."""
    if not isinstance(data, list):
        return None
    chats = {}
    for row in data:
        if not isinstance(row, dict) or not isinstance(row.get("sessionId"), str) or not row["sessionId"]:
            return None
        if not isinstance(row.get("live"), bool):
            return None
        if row["live"]:
            terminal = row.get("terminalId")
            chats[row["sessionId"]] = {"title": row.get("title"),
                                       "terminal": terminal if isinstance(terminal, str) and terminal else None}
    return chats


def chat_label(sid, chat, lead="chat session "):
    """`chat session S (title)`, with ` on terminal T` when the host names the terminal it runs on."""
    terminal = chat.get("terminal")
    return "%s%s (%s)%s" % (lead, shown_id(sid), terminal_title(chat.get("title")),
                                       " on terminal %s" % shown_id(terminal) if terminal else "")


def chats_on(chats, tid):
    """The ids of the chats in `chats` the host ends with a close of terminal `tid`: those it lists on that terminal
    (the host's own test: `terminalId`, else the session id)."""
    return sorted(sid for sid, chat in chats.items() if (chat.get("terminal") or sid) == tid)


def _live_sessions(wid, owned_, terminals, chats, setup=None):
    """The refusal of an online archive while a terminal or a chat session in the workspace is live: the host archive
    leaves it running in a workspace no listing names any more, where no checked close reaches it. A closed address is
    not refused: `--terminal` needs an online address, so a refusal there would leave no checked way on. `orch-close`
    has no chat close: a chat on a terminal named here ends with that terminal's close (`chats_on`), so it gets no line
    of its own to close; any other chat is the partner's, and one whose id cannot be printed gets no `partner:` line.
    `setup`: the workspace's recorded setup terminal, named as the archive's to close later, with no `partner:` line,
    unless a chat runs on it: the archive waits for that chat and `--terminal` refuses the setup terminal, so its raw
    close is the partner's."""
    order = sorted(terminals, key=lambda t: (t in owned_.seat_terminals, t))  # the partner's terminals first
    waits = setup is not None and not chats_on(chats, setup)  # the archive can close it later, once nothing else is live
    named = []
    for tid in order:
        title = terminal_title(terminals[tid])
        if tid == setup and waits:
            named.append("terminal %s (%s) is live in workspace %s and is the setup terminal a create recorded: the "
                         "archive closes it once it is the only live terminal there, no chat session is live and it "
                         "is idle" % (tid, title, wid))
        elif tid == setup:
            named.append("terminal %s (%s) is live in workspace %s and is the setup terminal a create recorded, with a "
                         "chat session on it: your partner's to close" % (tid, title, wid))
        elif tid in owned_.seat_terminals:
            named.append("terminal %s (%s) is live in workspace %s: close it first with orch-close --workspace %s "
                         "--terminal %s" % (tid, title, wid, wid, tid))
        else:
            named.append("terminal %s (%s) is live in workspace %s and on no seat-side row: your partner's to close"
                         % (tid, title, wid))
    partner = [terminal_cmd(wid, tid) for tid in order if tid != setup or not waits]
    ending = dict((sid, tid) for tid in order for sid in chats_on(chats, tid))
    for sid in sorted(chats):
        if sid in ending:
            named.append("%s is listed live in workspace %s: the close of terminal %s ends it" % (
                chat_label(sid, chats[sid]), wid, ending[sid]))
            continue
        named.append("%s is listed live in workspace %s: your partner's to close" % (chat_label(sid, chats[sid]), wid))
        if shown_id(sid) == sid:
            partner.append(chat_close_cmd(wid, sid))
    return Verdict(False, "; ".join(named), partner=partner)


def judge(target, owned_, live, own):
    """Allowed or refused for `target`: {"kind": "terminal"|"pane"|"archive", "workspace", "id", "own",
    "keep_terminal"}. Verdict.reason names the first failed condition, or what allowed it."""
    kind = target["kind"]
    if kind == "terminal":
        return _terminal(target["id"], target["workspace"], owned_, live, own)
    if kind == "pane":
        return _pane(target["id"], target["workspace"], target, owned_, live, own)
    if kind == "archive":
        return _archive(target["id"], target, owned_, live, own)
    return _no("unknown target kind %r" % kind)


# ---------------------------------------------------------------- the address

def check_token(call, records, token, what="closes through the guard"):
    """The address holds `token` and is `online`; Stop 3 otherwise (`what` is the verb the message ends on: only the
    orchestrator <what>). Returns the address fields."""
    proc = call(["orch-inbox", "address", "get", "--dir", records, "--token", token])
    if proc.returncode != 0:
        raise Stop(EXIT_REFUSED, "cannot read the address: %s" % (proc.stderr.strip() or proc.returncode))
    addr = paradevws.address_fields(proc.stdout)
    if addr.get("legacy") == "true" or addr.get("holder") != "yes":
        raise Stop(EXIT_REFUSED, "the gate: --token does not hold the address (epoch %s): only the orchestrator "
                                 "%s" % (addr.get("epoch", "?"), what))
    if addr.get("state") != "online":
        raise Stop(EXIT_REFUSED, "the gate: the address is %s, not online" % addr.get("state"))
    return addr


# ---------------------------------------------------------------- the closes

def pane_cmd(workspace, pane, keep_terminal=False):
    cmd = ["superset", "panes", "close", "--workspace", workspace, "--pane", pane]
    if keep_terminal:
        cmd.append("--keep-terminal")
    return cmd + ["--json"]


def terminal_cmd(workspace, tid):
    return ["superset", "terminals", "close", "--workspace", workspace, "--local", "--terminal", tid, "--json"]


class CloseFailure(str):
    """Why a close did not end the terminal. `ran` is True when the close call ran and the re-list disagrees (exit 6),
    False when the call itself failed (exit 1)."""

    def __new__(cls, text, ran=False):
        obj = str.__new__(cls, text)
        obj.ran = ran
        return obj


def close_terminal(call, workspace, tid, pane):
    """Close `tid` through `pane` (the caller resolved it; None: no pane shows it), else `terminals close`; then
    re-list. Returns None when the terminal is gone, else a CloseFailure. Dead panes are `cleanup_panes`'s."""
    try:
        cmd = pane_cmd(workspace, pane) if pane else terminal_cmd(workspace, tid)
        proc = call(cmd)
        if proc.returncode != 0:
            return CloseFailure("%s failed: %s" % (" ".join(cmd[1:3]), (proc.stderr or "").strip() or proc.returncode))
        if not pane:
            try:
                status = json.loads(proc.stdout).get("status")
            except (ValueError, AttributeError):
                status = None
            if status != "disposed":
                return CloseFailure("terminals close said status %s, not disposed" % status, ran=True)
        left = paradevws.sessions(workspace).get(tid)
        if left is not None and not left.get("exited"):
            return CloseFailure("%s is still listed after the close" % tid, ran=True)
        return None
    except Stop as stop:
        return CloseFailure(str(stop))


def cleanup_panes(call, workspace, predecessor, closed_pane, say):
    """After a close: a second pane that showed `predecessor` is now dead and is closed too; any other dead pane is
    reported, never closed (it may be the owner's). `say(line)` prints a verdict line. Returns the pane listing."""
    listing = paradevws.panes_listing(workspace)
    sessions = paradevws.sessions(workspace)
    for tid, panes in sorted(paradevws.panes_of(listing).items()):
        live = sessions.get(tid)
        if live is not None and not live.get("exited"):
            continue
        for pane in panes:
            if pane == closed_pane:
                continue
            if tid == predecessor:
                proc = call(pane_cmd(workspace, pane))
                say("closed: dead pane %s -> %s%s" % (pane, tid, "" if proc.returncode == 0 else
                                                     " FAILED (%s): report it" % (proc.stderr or "").strip()))
            else:
                say("dead pane %s -> %s: report it" % (pane, tid))
    return listing


def chats_cmd(wid):
    """The read-only listing of `wid`'s chat sessions (it starts and messages nothing)."""
    return ["superset", "sessions", "list", "--workspace", wid, "--local", "--json", "--limit", str(CHATS_LIMIT)]


def chat_close_cmd(wid, sid):
    return ["superset", "sessions", "close", "--workspace", wid, "--local", "--session", sid, "--json"]


def archive_cmd(wid):
    return ["superset", "workspaces", "archive", wid, "--local", "--json"]


def clear_tags_cmd(wid):
    return ["superset", "workspaces", "update", wid, "--local", "--clear-tags"]


def archive_failure(proc, wid):
    """None when an archive's output shows `wid` deleted and nothing failed, else why not."""
    if proc.returncode != 0:
        return "workspaces archive failed: %s" % ((proc.stderr or "").strip() or proc.returncode)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        return "workspaces archive printed no JSON"
    if not isinstance(out, dict):
        return "workspaces archive printed JSON that is not an object"
    deleted = out.get("deleted") or []
    failed = out.get("failed") or []
    ids = [d.get("id") if isinstance(d, dict) else d for d in deleted]
    if failed:
        return "workspaces archive reported failed: %s" % json.dumps(failed)
    if wid not in ids:
        return "workspace %s is not in the archive's deleted list" % wid
    return None

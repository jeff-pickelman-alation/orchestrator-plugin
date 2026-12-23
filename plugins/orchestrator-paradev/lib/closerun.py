"""The logic of `orch-close`: gather the facts, judge the target (`closeguard.judge`), then close or archive. The command
(`bin/orch-close`) holds the argument parsing, the usage text and the exit; `run` takes the parsed options, prints the
verdict lines, and returns the exit code or raises `paradevws.Stop` with it.

Exits: 0 done and re-listed (or `--dry-run` and allowed); 1 a CLI call failed; 2 bad input; 3 refused; 6 the close ran
and the re-list disagrees.
"""
import os
import shlex
import time

import branchdelete
import closeguard
import ownworkspace
import paradevws
import shellprocs
import worktreework
from closeguard import EXIT_BAD, EXIT_FAILED, EXIT_NOT_CLOSED, EXIT_REFUSED
from paradevws import Stop


def say(line):
    """One output line. git's text is decoded with surrogateescape (`branchdelete.decoded`), so a byte that is not UTF-8
    (a Latin-1 branch or path) is printed as its escape: stdout's strict encoder would raise on it mid-close."""
    paradevws.out_line(line.encode("utf-8", "backslashreplace").decode("utf-8"))


def quoted(cmd):
    return " ".join(shlex.quote(part) for part in cmd)


class Refused(Exception):
    """`partner`: the raw commands offered to your partner in place of the target's raw form, or None (offer that
    form). An empty list offers nothing."""

    def __init__(self, reason, partner=None):
        Exception.__init__(self, reason)
        self.partner = partner


def clean_id(flag, value):
    if not value or not value.strip() or any(ch.isspace() for ch in value):
        raise Stop(EXIT_BAD, "%s takes one id with no spaces, found %r" % (flag, value))
    return value


def build_target(args):
    """The judge's target and the raw command the partner would type, from the parsed options (Stop 2 on a bad mix)."""
    if args.archive:
        if args.workspace:
            raise Stop(EXIT_BAD, "--archive takes the workspace id itself: --workspace is for --pane and --terminal")
        if args.keep_terminal:
            raise Stop(EXIT_BAD, "--keep-terminal is for --pane")
        wid = clean_id("--archive", args.archive)
        return {"kind": "archive", "id": wid, "workspace": wid, "own": bool(args.own),
                "keep_branch": bool(args.keep_branch)}, closeguard.archive_cmd(wid)
    if args.keep_branch:
        raise Stop(EXIT_BAD, "--keep-branch is for --archive")
    if args.own:
        raise Stop(EXIT_BAD, "--own is for --archive")
    if not args.workspace:
        raise Stop(EXIT_BAD, "--workspace is required with --pane and --terminal")
    wid = clean_id("--workspace", args.workspace)
    if args.pane:
        if args.keep_terminal is None:
            args.keep_terminal = False
        pid = clean_id("--pane", args.pane)
        return ({"kind": "pane", "id": pid, "workspace": wid, "keep_terminal": bool(args.keep_terminal)},
                closeguard.pane_cmd(wid, pid, bool(args.keep_terminal)))
    if args.keep_terminal:
        raise Stop(EXIT_BAD, "--keep-terminal is for --pane")
    tid = clean_id("--terminal", args.terminal)
    return {"kind": "terminal", "id": tid, "workspace": wid}, closeguard.terminal_cmd(wid, tid)


def read_address(call, records, token, target, own_flag):
    """The address fields, after the gate: `reseating` refuses; a close or an archive on an `online` address needs
    `--token` holding it; an archive on a `closed` address and `--own` need none. Raises Refused."""
    proc = call(["orch-inbox", "address", "get", "--dir", records] + (["--token", token] if token else []))
    if proc.returncode != 0:
        raise Refused("cannot read the address: %s" % ((proc.stderr or "").strip() or proc.returncode))
    addr = paradevws.address_fields(proc.stdout)
    state = addr.get("state")
    if state == "reseating":
        raise Refused("the address is reseating: a re-seat in flight owns the ids")
    tokenless = target["kind"] == "archive" and (own_flag or state == "closed")
    if not tokenless:
        if state != "online":
            raise Refused("the address is %s, not online" % (state or "unknown"))
        if not token:
            raise Refused("--token is required while the address is online (the orchestrator's own token)")
        if addr.get("legacy") == "true" or addr.get("holder") != "yes":
            raise Refused("--token does not hold the address (epoch %s): only the orchestrator closes through the guard"
                          % addr.get("epoch", "?"))
    return addr


def read_roster(call, records):
    """The roster rows ([] with no roster file); Refused when it cannot be read."""
    if not os.path.exists(os.path.join(records, "roster")):
        return []
    proc = call(["orch-roster", "--dir", records, "show"])
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise Refused("the roster file is not readable (%s)" % (why[-1] if why else proc.returncode))
    return closeguard.parse_roster(proc.stdout)


def elsewhere(call, records, tid):
    """True when another records folder under the root names `tid`. A folder that could not be read, or no root, is a
    printed note and does not refuse."""
    try:
        proc = call(["orch-roster", "find", "--terminal", tid, "--except", records])
    except Stop as stop:
        say("note: could not look for other records folders naming %s (%s)" % (tid, stop))
        return False
    found = False
    for line in (proc.stdout or "").splitlines():
        if line.startswith("match "):
            found = True
        elif line.startswith("skipped "):
            say("note: " + line)
    if proc.returncode not in (0, 1):
        say("note: could not look for other records folders naming %s (orch-roster find exited %s)" % (tid, proc.returncode))
    return found


def worktree_work(wid, path, read=worktreework.held_work):
    """`read` (`worktreework.held_work`, or `session_held` for a session folder) of `path` for the judge, with a note
    when an exclude rule outside the tree's `.gitignore` files hides untracked files: a note, not a refusal, since a
    global rule (`.DS_Store`) would refuse every archive."""
    held = read(path)
    if held == "":
        hidden = worktreework.excluded_untracked(path)
        if hidden:
            say("note: %d untracked path%s in the worktree of %s %s hidden by an exclude rule outside its .gitignore "
                "files (.git/info/exclude or core.excludesFile): nothing keeps them once the host deletes the folder" % (
                    hidden, "" if hidden == 1 else "s", wid, "is" if hidden == 1 else "are"))
    return held


def session_work(wid, workspaces):
    """What the session folder of `wid` holds (`worktreework.session_held`), or the refusal when another listed
    workspace names the same folder: the host suffixes a cut folder name that is taken, so two names on one folder are
    not expected, and an archive of one would delete what the other runs in."""
    path = workspaces[wid].get("path")
    shared = sorted(other for other, entry in workspaces.items()
                    if other != wid and path and entry.get("path") and paradevws.same_dir(entry["path"], path))
    if shared:
        return "the folder is also the folder of workspace %s, so an archive of one deletes the other's" % ", ".join(
            shared)
    return worktree_work(wid, path, read=worktreework.session_held)


def flat(stop):
    """A failure's text on one line: a host's stderr can span lines, and a line of it must not start one of ours."""
    return " ".join(str(stop).splitlines())


def live_chats(wid, closed):
    """The chat sessions `superset sessions list` shows live in `wid` (`closeguard.live_chats_of`). A host with no chat
    runtime has none. Any other failed or unreadable listing is a Stop 1 on an online address, which `run` raises once
    the judge allows (so a cheaper refusal is still printed), and a printed note on a closed one, where a live chat is only printed (the close-out has no other checked path)."""
    try:
        data = paradevws.json_of(closeguard.chats_cmd(wid), "superset sessions list")
        chats = closeguard.live_chats_of(data)
        if chats is None:
            raise Stop(EXIT_FAILED, "superset sessions list printed rows that are not objects with a string sessionId "
                                    "and a boolean live")
    except Stop as stop:
        if closeguard.NO_CHAT_RUNTIME in str(stop):
            say("note: the host has no chat runtime, so no chat session can be live in %s" % wid)
            return {}
        if not closed:
            raise
        say("note: the chat sessions of %s could not be read (%s); on a closed address they are not refused" % (
            wid, flat(stop)))
        return {}
    if len(data) >= closeguard.CHATS_LIMIT:
        say("note: the listing holds the %d most recently updated chat sessions of %s; older ones were not read" % (
            closeguard.CHATS_LIMIT, wid))
    return chats


def chats_ending(target, live):
    """For an allowed terminal or pane close, before it runs and in a dry run: a note for each chat session the host
    lists live on the terminal it ends (the host's pane close ends the chats on that terminal). A note, never a refusal;
    a failed read is a note too. A pane closed with `--keep-terminal` ends none."""
    wid = target["workspace"]
    if target["kind"] == "pane":
        tid = None if target.get("keep_terminal") else (live.panes.get(target["id"]) or {}).get("terminalId")
    else:
        tid = target["id"]
    if not tid:
        return
    try:
        chats = closeguard.live_chats_of(paradevws.json_of(closeguard.chats_cmd(wid), "superset sessions list"))
    except Stop as stop:
        say("note: the chat sessions of %s could not be read (%s), so none on terminal %s could be named" % (
            wid, flat(stop), tid))
        return
    if chats is None:
        say("note: superset sessions list printed rows of an unknown shape, so no chat on terminal %s could be named" % tid)
        return
    for sid in closeguard.chats_on(chats, tid):
        say("note: %s is listed live on terminal %s: this close may end it" % (closeguard.chat_label(sid, chats[sid]), tid))


def live_workspaces():
    out = {}
    for entry in paradevws.entries():
        if entry.get("id"):
            out[entry["id"]] = {"name": entry.get("name"), "tags": sorted(ownworkspace.tag_set(entry.get("tags"))),
                                "path": entry.get("worktreePath"), "session": paradevws.is_session(entry),
                                "created": entry.get("createdAt")}
    return out


def pane_showing(live, tid):
    for pid, pane in live.panes.items():
        if pane.get("terminalId") == tid and pane.get("kind") != closeguard.CHAT_PANE_KIND:
            return pid  # a chat pane is never closed: its close may end the chat session
    return None


def run(args):
    records = os.path.abspath(args.dir)
    if not os.path.isdir(records):
        raise Stop(EXIT_BAD, "--dir is not a directory: %s" % args.dir)
    if args.continuation is not None and not args.continuation:
        raise Stop(EXIT_BAD, "--continuation must not be empty")
    if args.token is not None and not args.token.strip():
        raise Stop(EXIT_BAD, "--token must not be empty")
    target, raw = build_target(args)
    call = closeguard.call_default
    env_terminal = args.own_terminal or os.environ.get("SUPERSET_TERMINAL_ID") or None
    env_workspace = os.environ.get("SUPERSET_WORKSPACE_ID") or None
    session_id = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    try:
        addr = read_address(call, records, args.token, target, bool(args.own))
        rows = read_roster(call, records)
        owned = closeguard.owned(rows, addr)
        live, own = gather(call, records, target, args, env_terminal, env_workspace, session_id, rows, owned)
        verdict = closeguard.judge(target, owned, live, own)
        if verdict.pending == "only_copy":  # the count fetches, so it runs only once every cheaper condition allows
            live.launch.only_copy = count_only_copies(live.launch.where)
            verdict = closeguard.judge(target, owned, live, own)
        if verdict.pending == "setup_idle":  # sampled last, so the close follows the second sample at once
            setup_samples(call, live.setup, verdict_terminal(live), target["id"])
            verdict = closeguard.judge(target, owned, live, own)
        if not verdict.allowed:
            raise Refused(verdict.reason, verdict.partner)
        if live.chats_unread is not None:  # a chat could be live: never an allow, but after every cheaper refusal
            raise live.chats_unread
    except Refused as why:
        say("refused: %s" % why)
        for cmd in [raw] if why.partner is None else why.partner:  # [] offers nothing: never the raw form in its place
            say("partner: ! %s" % quoted(cmd))
        return EXIT_REFUSED
    say("allowed: %s" % verdict.reason)
    if target["kind"] != "archive":
        chats_ending(target, live)
    if args.dry_run:
        if verdict.route == "launch":
            say("dry run: the archive would first close %s; the remote of branch %s was fetched to count its commits"
                % (", ".join(verdict.closes), live.launch.where[1]))
        elif verdict.route == "setup":
            say("dry run: the archive would first close the setup terminal %s (%s)" % (
                ", ".join(verdict.closes), setup_close_way(target["id"], verdict.closes[0])))
        say("dry run: nothing was closed. The command: %s" % quoted(raw))
        return 0
    if target["kind"] == "archive":
        return act_archive(call, target, owned, live, rows, verdict)
    return act_close(call, target, live)


def gather(call, records, target, args, env_terminal, env_workspace, session_id, rows, owned):
    """The live facts the judge needs for `target`, and the caller's own. A listing that cannot be read is a Stop 1,
    never a silent allow."""
    wid = target["workspace"]
    if target["kind"] == "archive":
        workspaces = live_workspaces()
        dirty, terminals, chats, unread = {}, {}, {}, None
        if wid in workspaces and workspaces[wid]["session"]:  # under --own too: nothing else reads a session's folder
            dirty[wid] = session_work(wid, workspaces)
        if not target.get("own") and wid in workspaces:
            if not workspaces[wid]["session"]:
                dirty[wid] = worktree_work(wid, workspaces[wid].get("path"))
            listed = paradevws.terminals_list(wid)
            terminals = dict((s.get("terminalId"), s.get("title")) for s in listed.get("sessions") or []
                             if isinstance(s, dict) and s.get("terminalId") and not s.get("exited"))
            try:
                chats = live_chats(wid, owned.state == "closed")
            except Stop as stop:
                unread = stop
        launch = setup = None
        if (not target.get("own") and owned.state != "closed" and wid in workspaces and wid not in owned.workspaces
                and closeguard.launch_rows_for(owned, wid)):
            launch = launch_facts(call, records, wid, workspaces[wid], owned)
        tid = None if target.get("own") or owned.state == "closed" else closeguard.setup_terminal_of(owned, wid, terminals)
        if tid and wid in owned.workspaces:
            setup = setup_facts(call, records, tid, workspaces[wid], listed)
        return (closeguard.Live(workspaces=workspaces, dirty=dirty, live_terminals=terminals, live_chats=chats,
                                chats_unread=unread, launch=launch, setup=setup),
                closeguard.Own(env_terminal, env_workspace))
    sessions = paradevws.sessions(wid)
    listing = paradevws.panes_listing(wid)
    live = closeguard.Live(sessions.keys(), closeguard.listed_panes(listing))
    tid = target["id"] if target["kind"] == "terminal" else (live.panes.get(target["id"]) or {}).get("terminalId")
    classes = {}
    if tid and env_workspace and wid == env_workspace and env_terminal:
        try:
            classes = ownworkspace.predecessor_classes(records, wid, env_terminal, args.continuation, session_id,
                                                       args.read_gap, only=set([tid]))
        except Stop as stop:
            say("note: the predecessor read failed (%s): no own-workspace close" % stop)
    if tid and tid in owned.launches:
        live.elsewhere[tid] = elsewhere(call, records, tid)
    return live, closeguard.Own(env_terminal, env_workspace, classes)


def relist_pane_gone(wid, pid):
    listing = paradevws.panes_listing(wid)
    return pid not in closeguard.listed_panes(listing)


def act_close(call, target, live):
    wid = target["workspace"]
    if target["kind"] == "pane":
        pid = target["id"]
        tid = live.panes[pid].get("terminalId")
        if target.get("keep_terminal") or not tid:
            proc = call(closeguard.pane_cmd(wid, pid, bool(target.get("keep_terminal"))))
            if proc.returncode != 0:
                raise Stop(EXIT_FAILED, "panes close failed: %s" % ((proc.stderr or "").strip() or proc.returncode))
            if not relist_pane_gone(wid, pid):
                raise Stop(EXIT_NOT_CLOSED, "pane %s is still listed after the close" % pid)
            say("closed: pane %s (%s)" % (pid, "terminal kept" if tid else "no terminal"))
            return 0
        pane = pid
    else:
        tid = target["id"]
        pane = pane_showing(live, tid)
    close_one(call, wid, tid, pane)
    return 0


def close_one(call, wid, tid, pane, after=""):
    """Close `tid` (through `pane` when one shows it), print the `closed:` line and tidy the dead panes; a failed close
    is a Stop whose text ends with `after`."""
    why = closeguard.close_terminal(call, wid, tid, pane)
    if why:
        raise Stop(EXIT_NOT_CLOSED if getattr(why, "ran", False) else EXIT_FAILED, str(why) + after)
    say("closed: %s (%s)" % (tid, "pane %s" % pane if pane else "terminal close"))
    try:
        closeguard.cleanup_panes(call, wid, tid, pane, say)
    except Stop as stop:
        say("note: the pane re-list after the close failed (%s); re-list by hand" % stop)


def branch_facts(target, live, rows):
    """(repo git dir, branch, worktree path, why to keep) for the workspace being archived, read before the archive
    (an older CLI's removed the worktree). The branch is the roster row's `branch=`; a worktree on another branch is
    kept with that reason (the row and the folder disagree, so neither is trusted); with no row it is the branch the
    worktree has checked out. None parts when unreadable."""
    wid = target["id"]
    path = (live.workspaces.get(wid) or {}).get("path")
    checked_out = branchdelete.current_branch(path)
    named = None
    for kind, row in rows:
        if kind == "seat" and row.get("workspace") == wid and row.get("branch") not in (None, "", "-"):
            named = row["branch"]
    why = None
    if named and checked_out and checked_out != named:
        why = "the worktree has %s checked out but the roster row names this branch" % checked_out
    return branchdelete.repo_of(path), named or checked_out, path, why


def assess(repo, branch, own_worktree):
    """branchdelete's verdict on `branch`, counting the head of its merged pull request as on a remote ref."""
    return branchdelete.assess(repo, branch, pr_numbers=lambda: branchdelete.merged_pr_numbers(repo, branch),
                               own_worktree=own_worktree)


def branch_step(facts, own):
    """Print the one `branch:` line for the workspace being archived, deleting the branch when it is safe. For `own`
    the worktree is detached first (git will not delete a checked-out branch), which is why this runs before the
    archive there."""
    repo, branch, path, why_keep = facts
    if not repo or not branch:
        say("branch: kept (unknown): the workspace's branch could not be read, so none was deleted")
        return
    if why_keep:
        say("branch: kept %s: %s" % (branch, why_keep))
        return
    verdict = assess(repo, branch, path if own else None)
    if not verdict.delete:
        say("branch: kept %s: %s" % (branch, verdict.reason))
        return
    why = branchdelete.delete(repo, branch, detach_in=path if own else None)
    say("branch: kept %s: %s" % (branch, why) if why else "branch: deleted %s" % branch)


def worktree_left(path):
    """Print the one `worktree:` line after an archive; True when the folder is still on disk. The host archive of CLI
    2.0.19 changes nothing on disk (`workspaces archive --help`); an older one removed the folder."""
    if not path:
        say("worktree: unknown: the workspace listing gave no worktree path")
        return False
    if not os.path.isdir(path):
        say("worktree: gone %s" % path)
        return False
    say("worktree: kept %s: the host archive leaves the folder on disk until the host deletes the workspace" % path)
    return True


def branch_step_left(facts):
    """The `branch:` line when the archive left the worktree. While it has the branch checked out: never a delete; the
    check runs with that worktree excused, so the line says whether the branch may go once the folder does. A folder
    on another branch or a detached head does not hold it, so the ordinary step runs."""
    repo, branch, path, why_keep = facts
    if not repo or not branch or why_keep or branchdelete.current_branch(path) != branch:
        branch_step(facts, own=False)  # each of these keeps the branch with its own reason, or deletes it when safe
        return
    verdict = assess(repo, branch, path)
    why = verdict.reason + (": safe to delete once the folder is gone" if verdict.delete else "")
    say("branch: kept %s: its worktree at %s remains (%s)" % (branch, path, why))


BRANCH_NONE = "branch: none: a session workspace has no project branch (its repository is its folder's own)"


def act_archive(call, target, owned, live, rows, verdict):
    wid = target["id"]
    if verdict.closes:
        close_route_terminals(call, wid, verdict.closes, (live.workspaces.get(wid) or {}).get("path"), verdict.route,
                              live.setup)
    closed = owned.state == "closed"
    clear = closeguard.clear_tags_cmd(wid)
    entry = live.workspaces.get(wid) or {}
    # A session folder's branches live in its own repository: the judge read them all, and no branch step runs there.
    session = bool(entry.get("session"))
    facts = None if session else branch_facts(target, live, rows)
    path = entry.get("path") if session else facts[2]
    keep = bool(target.get("keep_branch"))
    own = bool(target.get("own"))
    if own:  # the archive may end this session (an older CLI's did): the tags and the branch step come first
        proc = call(clear)
        if proc.returncode != 0:
            raise Stop(EXIT_FAILED, "clearing the tags failed: %s: the archive was not run" % (
                (proc.stderr or "").strip() or proc.returncode))
        say("tags cleared: %s" % wid)
        if session:
            say(BRANCH_NONE)
        elif keep:
            say("branch: kept %s: --keep-branch" % (facts[1] or "(unknown)"))
        else:
            branch_step(facts, own=True)
    proc = call(closeguard.archive_cmd(wid), timeout=600)
    why = closeguard.archive_failure(proc, wid)
    if why:
        raise Stop(EXIT_FAILED if proc.returncode != 0 else EXIT_NOT_CLOSED,
                   why + (AFTER_CLOSE[verdict.route].format(w=wid) if verdict.closes else ""))
    say("archived: %s" % wid)
    if not own:
        # Only on a closed address (an online one refuses them), or on the launch route, whose terminals were closed
        # above and the workspace re-listed empty: those and their chats are not live.
        ended = set(verdict.closes)
        ended_chats = set(sid for tid in ended for sid in closeguard.chats_on(live.live_chats, tid))
        for tid in sorted(set(live.live_terminals) - ended):
            say("terminal: live %s (%s) when archived" % (tid, closeguard.terminal_title(live.live_terminals[tid])))
        for sid in sorted(set(live.live_chats) - ended_chats):
            say("chat: live %s when archived" % closeguard.chat_label(sid, live.live_chats[sid], lead=""))
    left = worktree_left(path)
    if not own:
        if session:
            say(BRANCH_NONE)
        elif keep:
            say("branch: kept %s: --keep-branch" % (facts[1] or "(unknown)"))
        elif left:
            branch_step_left(facts)
        else:
            branch_step(facts, own=False)
    if closed and not own:
        proc = call(clear)
        if proc.returncode != 0:
            raise Stop(EXIT_FAILED, "archived %s, but clearing its tags failed: %s: run %s" % (
                wid, (proc.stderr or "").strip() or proc.returncode, quoted(clear)))
        say("tags cleared: %s" % wid)
    return 0


# ---------------------------------------------------------------- the launch route of an archive

def strict_find(call, flag, value, root, except_records=None):
    """(the answer's lines, "") of one `orch-roster find`, or (None, why it is no answer). An exit 1 is a none only with
    `none` as its first line: a finder that crashed exits 1 too, with nothing to read."""
    failed = "the %srecords folders could not be searched for %s" % ("other " if except_records else "", value)
    cmd = (["orch-roster", "find", flag, value] + (["--except", except_records] if except_records else [])
           + (["--root", root] if root else []))
    try:
        proc = call(cmd)
    except Stop as stop:
        return None, "%s (%s)" % (failed, flat(stop))
    if proc.returncode == 2 and flag == "--workspace":
        return None, "orch-roster find has no --workspace: update the orchestrator plugin"
    lines = (proc.stdout or "").splitlines()
    if proc.returncode not in (0, 1) or (proc.returncode == 1 and lines[:1] != ["none"]):
        return None, "%s (orch-roster find exited %s%s)" % (
            failed, proc.returncode, "" if proc.returncode != 1 else " without a none line")
    return lines, ""


def search_roots(records):
    """The two roots a strict search runs under: the policy's records root (None) and the folder that holds `records`."""
    return None, os.path.dirname(records)


def others_naming(call, records, wid, terminals):
    """"" when no records folder but `records` names `wid` or one of `terminals`, else why. Strict, unlike `elsewhere`:
    a skipped folder, a failed search or a core with no `find --workspace` is a reason, since this answer alone lets a
    workspace go."""
    for root in search_roots(records):
        for flag, value in [("--workspace", wid)] + [("--terminal", tid) for tid in sorted(terminals)]:
            lines, why = strict_find(call, flag, value, root, records)
            if why:
                return why
            for line in lines:
                if line.startswith("match ") or line.startswith("skipped "):
                    return "another records folder may name %s: %s" % (value, line)
    return ""


def launch_branch(path, owned):
    """("", (git dir, branch, remote)) when the branch the worktree at `path` has checked out may be counted for the
    launch route, else (why not, None). Not: a folder that is not a linked worktree, a detached head, an option-shaped
    name, the default branch, a branch a seat row names, or one checked out anywhere else."""
    repo = branchdelete.repo_of(path)
    if not repo:
        return "the worktree at %s is not a readable git checkout" % path, None
    branch = branchdelete.current_branch(path)
    if not branch:
        return "the worktree at %s has no branch checked out" % path, None
    own_dir = branchdelete.git(path, "rev-parse", "--absolute-git-dir")
    if own_dir.returncode != 0 or not own_dir.stdout.strip():
        return "the git dir of the worktree at %s could not be read" % path, None
    if os.path.realpath(own_dir.stdout.strip()) == repo:
        return "the folder at %s is its repository's main checkout, not a worktree" % path, None
    if branch.startswith("-"):
        return branchdelete.OPTION_SHAPED, None
    remote = branchdelete.remote_of(repo, branch)
    if remote.startswith("-"):
        return branchdelete.OPTION_SHAPED, None
    if branch in (branchdelete.default_branch(repo, remote), "main", "master"):
        return "branch %s is the default branch" % branch, None
    if branch in owned.seat_branches:
        return "branch %s is named by a seat row" % branch, None
    for other, _prunable in branchdelete.checkouts(repo, branch):
        if not paradevws.same_dir(other, path):  # by file identity: realpath keeps a letter-case difference
            return "branch %s is also checked out at %s" % (branch, other), None
    return "", (repo, branch, remote)


def launch_facts(call, records, wid, entry, owned):
    """The `closeguard.LaunchFacts` of an online archive of `wid`, a workspace on no roster row that launch rows of
    this folder name. A fact that cannot be read stays None, which the judge refuses; the facts after the listing are
    read only when it lists a terminal, since the judge refuses an empty or unread one first."""
    facts = closeguard.LaunchFacts(created=closeguard.parse_created(entry.get("created")))
    try:
        facts.listing = closeguard.listed_terminals_of(paradevws.terminals_list(wid))
    except Stop as stop:
        say("note: the terminals of %s could not be listed (%s)" % (wid, flat(stop)))
    if facts.listing:
        facts.others = others_naming(call, records, wid, facts.listing)
        facts.branch, facts.where = launch_branch(entry.get("path"), owned)
    return facts


def count_only_copies(where):
    """`LaunchFacts.only_copy`: "" when every commit of the branch is on a ref of its remote (the merged pull request
    heads counted, as for a branch delete), else why not."""
    if not where:
        return None
    repo, branch, remote = where
    count, why = branchdelete.only_copies(repo, branch, remote,
                                          pr_numbers=lambda: branchdelete.merged_pr_numbers(repo, branch))
    if why:
        return "the commits of branch %s could not be counted: %s" % (branch, why)
    return "branch %s has %s" % (branch, branchdelete.commits_phrase(count)) if count else ""


# A stop once a route's terminal is closed names the route left, per route. Launch: the listing no longer ties the
# workspace to its launch rows, so the launch route refuses it from then on, and the closed-address sweep
# (`closeguard._archive`) is the route left. Setup: the workspace stays on its roster row, so with nothing live a
# second run archives it.
AFTER_CLOSE = {
    "launch": ("; a launch terminal is closed, so --archive refuses {w} while the address is online: the effort's "
               "close-out archives it once the address is closed (copy out any work first)"),
    "setup": "; the setup terminal of {w} is closed: run orch-close --archive {w} again once nothing in it is live",
}


def close_route_terminals(call, wid, tids, path, route, setup=None):
    """Close each terminal the judge named for `route` before the archive runs, then read the workspace again (on the
    setup route also right before the close, `setup_changed` on the judged facts `setup`): the
    launch route must list no terminal, the setup route no live one, and the worktree must still hold no work (an
    agent can write as it ends). Anything else is a Stop, and the archive does not run; a Stop once a terminal is
    closed names the route left (AFTER_CLOSE)."""
    after = ": %s was not archived" % wid + AFTER_CLOSE[route].format(w=wid)
    panes = closeguard.Live(panes=closeguard.listed_panes(paradevws.panes_listing(wid)))
    if route == "setup":  # after the pane listing, so nothing but the close follows it
        why = setup_changed(call, wid, tids[0], setup)
        if why:
            raise Stop(EXIT_REFUSED, "the setup terminal %s was not closed: %s. %s was not archived: run orch-close "
                                     "--archive %s again once nothing in it is in use; %s"
                       % (tids[0], why, wid, wid, closeguard.KEEP_ROW))
    for n, tid in enumerate(tids):
        close_one(call, wid, tid, pane_showing(panes, tid), after if n else ": %s was not archived" % wid)
    try:
        left = closeguard.listed_terminals_of(paradevws.terminals_list(wid))
    except Stop as stop:
        raise Stop(stop.code, "closed %s, but the terminals of %s could not be listed again (%s)%s" % (
            ", ".join(tids), wid, flat(stop), after))
    if route == "setup" and left is not None:
        left = dict((t, v) for t, v in left.items() if not v["exited"])
    if left != {}:
        raise Stop(EXIT_REFUSED, "closed %s, but workspace %s %s%s" % (
            ", ".join(tids), wid, "lists %s" % ", ".join(sorted(left)) if left else "lists terminals of an unknown shape",
            after))
    held = worktree_work(wid, path)
    if held != "":
        raise Stop(EXIT_REFUSED, "closed %s, but the worktree of %s %s%s" % (
            ", ".join(tids), wid, "now holds work: %s" % held if held else "could not be read", after))


# ---------------------------------------------------------------- the setup route of an archive

def setup_others(call, records, tid):
    """"" when the strict search finds `tid` named by this records folder and by no other, else why. Run without
    `--except`, so this folder's own match is the positive control that the installed core reads `setup_terminal=`: a
    core that does not would find nothing anywhere and read as clear."""
    own, seen = os.path.realpath(records), False
    for root in search_roots(records):
        lines, why = strict_find(call, "--terminal", tid, root)
        if why:
            return why
        for line in lines:
            if line.startswith("skipped "):
                return "a records folder could not be read in the search for %s: %s" % (tid, line)
            if line.startswith("match "):
                if os.path.realpath(line[len("match "):]) != own:
                    return "another records folder names %s: %s" % (tid, line)
                seen = True
    if not seen:
        return ("the search for %s did not find this records folder, which records it: the installed orchestrator "
                "plugin does not read setup_terminal= (update it)" % tid)
    return ""


def setup_facts(call, records, tid, entry, listed):
    """The `closeguard.SetupFacts` of an online archive whose workspace lists `tid`, the setup terminal a row records.
    `listed` is the terminal listing the gather already read; the samples and the screen stay PENDING."""
    return closeguard.SetupFacts(listing=closeguard.listed_terminals_of(listed), attached=closeguard.attached_of(listed),
                                 created=closeguard.parse_created(entry.get("created")), worktree=entry.get("path"),
                                 others=setup_others(call, records, tid))


def verdict_terminal(live):
    """The setup terminal the facts were gathered for: the one live terminal of the workspace."""
    return sorted(live.live_terminals)[0]


def take_sample(call, created):
    try:
        return shellprocs.take(call, created, closeguard.CREATE_GAP_MS, daemons=True)
    except Stop as stop:
        return shellprocs.Sample(error=flat(stop), at=time.monotonic())


def screen_text(wid, tid):
    """The text of the screen of `tid`, or None when it cannot be read."""
    try:
        return paradevws.read_text(wid, tid)
    except Stop:
        return None


def setup_samples(call, facts, tid, wid, sleep=time.sleep):
    """Take the two process samples at least `SETUP_SAMPLE_GAP` apart, read the screen, then list the terminals again: on
    a host that restarted since the create, that read is the touch that stamps the terminal again, and `setup_changed`
    refuses any stamp but the judged one. A listing that fails is an unread one, which the judge refuses."""
    facts.first = take_sample(call, facts.created)
    sleep(max(0.0, closeguard.SETUP_SAMPLE_GAP - (time.monotonic() - facts.first.at)) + 0.05)
    facts.second = take_sample(call, facts.created)
    facts.screen = screen_text(wid, tid)
    try:
        listed = paradevws.terminals_list(wid)
    except Stop:
        listed = None
    facts.listing, facts.attached = closeguard.listed_terminals_of(listed), closeguard.attached_of(listed)


def setup_changed(call, wid, tid, facts):
    """None when the facts the judge allowed the close of the setup terminal `tid` on still hold right before it, else what
    changed: a chat live, the shell busy or another one, another terminal live, or the terminal on someone's screen. The
    terminal listing comes last, since `attached` turns with one click. A read that fails is a change, but for a host
    with no chat runtime, which has no chat (`live_chats`)."""
    created = facts.listing[tid]["created"]
    try:
        chats = live_chats(wid, False)
        if chats:
            return "%s is live now" % closeguard.chat_label(sorted(chats)[0], chats[sorted(chats)[0]])
        judged = closeguard.setup_shell_of(facts.second, facts, created)[0]
        shell, why = closeguard.setup_shell_of(take_sample(call, facts.created), facts, created)
        why = why or closeguard.same_setup_shell(judged, shell, facts, created)
        if why:
            return why
        listed = paradevws.terminals_list(wid)
    except Stop as stop:
        return flat(stop)
    now = closeguard.listed_terminals_of(listed)
    if now is None:
        return "the terminal listing could not be read"
    live = dict((t, v["created"]) for t, v in now.items() if not v["exited"])
    if live != {tid: created}:
        return "the workspace's live terminals changed (now: %s)" % (
            ", ".join(closeguard.shown_id(t) for t in sorted(live)) or "none")
    return closeguard.attached_reason(closeguard.attached_of(listed).get(tid))


def setup_close_way(wid, tid):
    """How the setup terminal's close would run: through the pane that shows it, else `terminals close`."""
    try:
        pane = pane_showing(closeguard.Live(panes=closeguard.listed_panes(paradevws.panes_listing(wid))), tid)
    except Stop as stop:
        return "the panes could not be listed: %s" % flat(stop)
    return "through pane %s" % pane if pane else "terminals close"

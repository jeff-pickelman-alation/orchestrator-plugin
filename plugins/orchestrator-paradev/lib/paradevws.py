"""Shared by the orchestrator-paradev commands: run a command, list the workspaces, find one, read a terminal, list
the terminals and panes, and parse the address. `Stop` carries the exit code.
"""
import json
import os
import subprocess
import sys

EXIT_FAILED = 1
EXIT_BAD = 2
EXIT_REFUSED = 3


def out_line(line):
    """A line on stdout, flushed at once, so a run cut off mid-way has said how far it got."""
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


class Stop(Exception):
    """`code` is the exit code. `transient` is True when the same call may succeed later unchanged (a command that
    failed, timed out or printed nothing usable), False when something must be fixed first (no such command, no such
    workspace)."""

    def __init__(self, code, message, transient=False):
        Exception.__init__(self, message)
        self.code = code
        self.transient = transient


def run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except OSError as exc:
        raise Stop(EXIT_FAILED, "could not run %s: %s" % (cmd[0], exc))
    except subprocess.TimeoutExpired:
        raise Stop(EXIT_FAILED, "%s timed out" % cmd[0], transient=True)


def entries(timeout=60):
    proc = run(["superset", "workspaces", "list", "--local", "--json"], timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_FAILED, "superset workspaces list failed: %s" % (proc.stderr.strip() or proc.returncode),
                   transient=True)
    try:
        listing = json.loads(proc.stdout)
    except ValueError:
        raise Stop(EXIT_FAILED, "superset workspaces list printed no JSON", transient=True)
    if not isinstance(listing, list):
        raise Stop(EXIT_FAILED, "superset workspaces list printed JSON that is not a list", transient=True)
    return [e for e in listing if isinstance(e, dict)]


def tag_set(value):
    """The tags of a workspace listing entry: a list, or a comma-separated string."""
    if isinstance(value, list):
        return set(str(v).strip() for v in value)
    return set(t.strip() for t in str(value or "").split(",") if t.strip())


def is_session(entry):
    """True when a `workspaces list` entry is a session workspace (a project-less folder that is its own repository):
    `type` reads `session`, or `projectId` is there and null. Either host field is enough, so a CLI that renames or
    drops one still reads a session as one: read as a project, a session folder's commits would pass for kept."""
    return entry.get("type") == "session" or ("projectId" in entry and entry["projectId"] is None)


def same_dir(path, here):
    try:
        return os.path.samefile(path, here)
    except OSError:
        return False


def find(listing, workspace):
    wanted = workspace or os.environ.get("SUPERSET_WORKSPACE_ID")
    if wanted:
        found = [e for e in listing if e.get("id") == wanted]
        if not found:
            raise Stop(EXIT_FAILED, "workspace %s is not in `superset workspaces list --local`" % wanted)
        return found[0]
    here = os.getcwd()
    found = [e for e in listing if e.get("worktreePath") and same_dir(e["worktreePath"], here)]
    if len(found) != 1:
        raise Stop(EXIT_FAILED, "%d workspaces match the current directory (set SUPERSET_WORKSPACE_ID or pass "
                                "--workspace)" % len(found))
    return found[0]


def json_of(cmd, what, timeout=60):
    proc = run(cmd, timeout=timeout)
    if proc.returncode != 0:
        # stderr first; a CLI that reports its error as JSON on stdout leaves stderr empty, and the reader still needs it
        raise Stop(EXIT_FAILED, "%s failed: %s" % (what, proc.stderr.strip() or proc.stdout.strip() or proc.returncode))
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise Stop(EXIT_FAILED, "%s printed no JSON" % what)


def panes_list_cmd(workspace):
    """The `superset panes list` command for `workspace`: `panes_listing` runs it and a dry run prints it."""
    return ["superset", "panes", "list", "--workspace", workspace, "--json"]


def panes_listing(workspace, timeout=60):
    """One `superset panes list` of `workspace`, parsed (Stop when it fails)."""
    return json_of(panes_list_cmd(workspace), "superset panes list", timeout=timeout)


def address_fields(text):
    """The `key: value` lines of ONE `orch-inbox address get` output, as a dict: the first value of a key wins and an
    empty value is no value, so every field a caller reads comes from the same read."""
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition(": ")
        if sep and value.strip():
            fields.setdefault(key.strip(), value.strip())
    return fields


def read_text(workspace, tid, timeout=60):
    """The `text` of one `superset terminals read` of `tid`."""
    return read_screen(workspace, tid, timeout)[0]


def read_screen(workspace, tid, timeout=60):
    """(text, rows, cols) of one `superset terminals read` of `tid`; a size the host did not give is None."""
    data = json_of(["superset", "terminals", "read", "--workspace", workspace, "--local", "--terminal", tid, "--json"],
                   "superset terminals read", timeout=timeout)
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str):
        raise Stop(EXIT_FAILED, "superset terminals read printed no text")
    return text, data.get("rows"), data.get("cols")


def terminals_list(workspace):
    """One `superset terminals list` of `workspace`, parsed (Stop when it fails)."""
    return json_of(["superset", "terminals", "list", "--workspace", workspace, "--local", "--json"],
                   "superset terminals list")


def sessions(workspace):
    """The workspace's terminals by id, from one `superset terminals list`."""
    data = terminals_list(workspace)
    return dict((s.get("terminalId"), s) for s in data.get("sessions") or [] if isinstance(s, dict))


def listed_panes(listing):
    """Every pane dict that shows a terminal, in `tabs[]` then `sidebar.tabs[]` order."""
    tabs = list(listing.get("tabs") or []) + list((listing.get("sidebar") or {}).get("tabs") or [])
    return [pane for tab in tabs for pane in tab.get("panes") or [] if pane.get("terminalId")]


def panes_of(listing):
    """Every pane id by the terminal it shows, in `tabs[]` then `sidebar.tabs[]` order."""
    by_terminal = {}
    for pane in listed_panes(listing):
        by_terminal.setdefault(pane["terminalId"], []).append(pane["id"])
    return by_terminal


def first_pane(listing, tid):
    """The first pane `listing` shows `tid` in (`panes_of` order), or None."""
    return (panes_of(listing).get(tid) or [None])[0]


def active_tab(listing):
    """The main-area tab `activeTabId` names, or None (null, absent, or naming no main-area tab). The one notion of the
    tab in view: the sidebar keeps its own `activeTabId` and is not judged here."""
    active = listing.get("activeTabId")
    for tab in listing.get("tabs") or []:
        if active and tab.get("id") == active:
            return tab
    return None


def focus_unknown(listing):
    """True when `listing` cannot say which pane is focused: no `activeTabId` key, or main-area panes none of which
    carries a boolean `active`. Focusing a pane changes nothing such a listing shows."""
    panes = [p for tab in listing.get("tabs") or [] for p in tab.get("panes") or []]
    return "activeTabId" not in listing or bool(panes) and not any(isinstance(p.get("active"), bool) for p in panes)


def main_pane(listing, tid):
    """The first pane showing `tid` in a main-area tab, or None (shown only in the sidebar, or not shown)."""
    for tab in listing.get("tabs") or []:
        for pane in tab.get("panes") or []:
            if pane.get("terminalId") == tid:
                return pane.get("id")
    return None


def focused_pane(listing, tid):
    """The pane showing `tid` that `listing` marks focused, or None: a pane whose `active` is true (the active pane of
    its own tab) in the main-area tab `active_tab` names, while the sidebar is not full screen over the main area. A
    sidebar pane never counts: no listing seen shows how the sidebar's own focus reads, so it fails closed. A field
    that is missing or not `true` is not active."""
    sidebar = listing.get("sidebar") or {}
    tab = active_tab(listing)
    if tab is None or sidebar.get("fullScreen") is True:
        return None
    for pane in tab.get("panes") or []:
        if pane.get("terminalId") == tid and pane.get("active") is True:
            return pane.get("id")
    return None


def agent_states(listing):
    """Every pane's Claude agent state by the terminal the pane shows: terminal id -> one entry per pane, the agent's
    `state` string, or None for a pane with no Claude agent (or no readable state)."""
    by_terminal = {}
    for pane in listed_panes(listing):
        agent = pane.get("agent")
        state = agent.get("state") if isinstance(agent, dict) and agent.get("id") == "claude" else None
        by_terminal.setdefault(pane["terminalId"], []).append(state if isinstance(state, str) else None)
    return by_terminal


def idle_reason(states):
    """None when `states` (the agent state of each pane showing one terminal, `agent_states`) says the agent is idle in
    every pane, else why not. No pane showing the terminal is not idle: its state is unknown."""
    if not states:
        return "no pane lists an agent for this terminal, so its state is unknown"
    if any(state != "idle" for state in states):
        return "the pane listing reports the agent %s, not idle" % ", ".join(
            sorted(set(st or "absent (no Claude agent on the pane)" for st in states)))
    return None


def new_tab_cmd(workspace, tid):
    """The `panes new-tab` call that opens a pane on `tid`; its output's `paneId` is the pane to focus."""
    return ["superset", "panes", "new-tab", "--workspace", workspace, "--terminal", tid, "--json"]


# The retry after `workspaces open`: the app may act after the command returns. The tries are a guess, not a measured
# app start time. Every call in it has a short timeout, and OPEN_ALLOWANCE sums them with the sleeps, so a run's
# timeout budget (`launcher.budget`) counts the whole fallback, the list after a `new-tab` that failed included.
OPEN_TRIES = 5  # new-tab tries after the open
OPEN_WAIT = 1  # seconds between tries
OPEN_CALL_TIMEOUT = 10  # seconds one call in the fallback may take
# the open, a list and a new-tab per try, the one list after the last new-tab (the check for a second pane, or the
# look after a new-tab that failed), and the sleeps between tries
OPEN_ALLOWANCE = OPEN_CALL_TIMEOUT * (2 + 2 * OPEN_TRIES) + OPEN_WAIT * (OPEN_TRIES - 1)


def open_cmd(workspace):
    """The `workspaces open` call that opens `workspace` in the desktop app, which gives a never-opened workspace its
    pane layout. It is a deep link, so it brings the app forward."""
    return ["superset", "workspaces", "open", workspace, "--local"]


def focus_cmd(workspace, pane):
    """The `panes focus` call that makes `pane` the active one."""
    return ["superset", "panes", "focus", "--workspace", workspace, "--pane", pane, "--json"]

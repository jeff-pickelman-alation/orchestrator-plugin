"""The logic of `orch-seat-reseat`: replace a roster seat's session with a fresh one in the seat's own workspace, in
one process that prints only verdict lines. The command (`bin/orch-seat-reseat`) holds the usage text, the argument
parsing and the exit; `run` takes the parsed options and raises `paradevws.Stop` with the exit code.

The order is the contract (the command's docstring has the exit table): the gate reads only, so a refusal leaves
nothing launched; the successor's id is on the roster row before anything waits on it, so a run cut off mid-way
leaves a record; and the predecessor is closed only after the successor read back and the gate's judgement holds on a
fresh read of the predecessor's screen.
"""
import datetime
import fcntl
import json
import os
import re
import shlex
import shutil
import sys
import time
import urllib.parse

import closeguard
import launcher
import paradevws
import privatefs
import screens
from paradevws import Stop

EXIT_BAD = 2
EXIT_REFUSED = 3
EXIT_READBACK = 4
EXIT_LAUNCH = 5
EXIT_NOT_CLOSED = 6
EXIT_FOLLOWUP = 7

COMMANDS = ("superset", "orch-inbox", "orch-roster", "orch-continuation-lint")
CALL_TIMEOUT = 30
LANDED_POLL = 3.0
ROW_TEXT_MAX = 200
BANNER_MAX = 120
SEAT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
# A message typed while a turn runs is queued: Claude Code draws `❯ <message>` with `⎿  Queued · ...` under it above the
# input box, and the prompt row reads `Press up to edit queued messages` (captured on Claude Code 2.1.339,
# `queued-message-real.txt`). Both are drawn only while a turn runs, which the running check refuses first; this is
# the second, independent refusal.
QUEUED = re.compile(r"^\s*⎿\s+Queued\b|^❯ Press up to edit queued messages\s*$")
# What `orch-roster set successor=` holds when no run is in flight.
NO_SUCCESSOR = "-"


def say(message):
    """A progress line: stderr, unbuffered, so a run cut off mid-way has said how far it got."""
    sys.stderr.write("orch-seat-reseat: %s\n" % " ".join(str(message).splitlines()))
    sys.stderr.flush()


verdict = paradevws.out_line  # a verdict line: stdout, flushed at once


def utc_now():
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def trimmed(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[:limit - 3] + "..."


def quoted(cmd):
    return " ".join(part if part == "<yours>" else shlex.quote(part) for part in cmd)


class Ctx(object):
    """What one run knows: the options, the seat's row, and what it has done so far (for the exit lines)."""

    def __init__(self, opts):
        self.opts = opts
        self.records = os.path.abspath(opts.dir)
        self.continuation = os.path.abspath(opts.continuation)
        self.paths = screens.continuation_paths(self.continuation)
        self.row = {}
        self.workspace = None
        self.predecessor = None
        self.successor = None
        self.old_dispatched = None
        self.pane = None  # the pane showing the predecessor, resolved right before the pre-close read
        self.closed = False  # the predecessor is closed: past that, a failure is a follow-up (exit 7)

    def call(self, cmd, timeout=CALL_TIMEOUT, failed=EXIT_REFUSED):
        return launcher.run(cmd, timeout=timeout, failed=failed)

    def roster_cmd(self, *fields):
        return ["orch-roster", "--dir", self.records, "set", self.opts.seat] + list(fields)

    def roster_set(self, *fields):
        """True when `orch-roster set` wrote the fields. A write that could not run is a False too: each caller's own
        exit line says what the row holds."""
        try:
            return self.call(self.roster_cmd(*fields)).returncode == 0
        except Stop:
            return False

    def close_cmd(self, tid, pane=None):
        """The `orch-close` line that closes `tid` (through `pane` when one shows it), the token left for the
        orchestrator to fill: both ids are on the seat's row (`terminal=`, `successor=`), which is what it judges by."""
        cmd = ["orch-close", "--dir", self.records, "--token", "<yours>", "--workspace", self.workspace]
        return cmd + (["--pane", pane] if pane else ["--terminal", tid])

    def close_pred_cmd(self):
        return self.close_cmd(self.predecessor, self.pane)

    def close_succ_cmd(self):
        return self.close_cmd(self.successor)


# ---------------------------------------------------------------- input and preflight (exit 2)

def preflight(ctx):
    opts = ctx.opts
    for flag, value in (("--dir", opts.dir), ("--seat", opts.seat), ("--model", opts.model),
                        ("--continuation", opts.continuation), ("--token", opts.token), ("--agent", opts.agent)):
        if not value or not value.strip():
            raise Stop(EXIT_BAD, "%s must be non-empty" % flag)
    if not SEAT_NAME.match(opts.seat):
        raise Stop(EXIT_BAD, "--seat %r is not a roster seat name" % opts.seat)
    if opts.accept_stopped_agents is not None and not opts.accept_stopped_agents.strip():
        raise Stop(EXIT_BAD, "--accept-stopped-agents takes a reason: what shows the seat's agents are stopped or done")
    if opts.accept_turn is not None and not opts.accept_turn.strip():
        raise Stop(EXIT_BAD, "--accept-turn takes a reason: why the last turn is safe to close on")
    if not os.path.isdir(ctx.records):
        raise Stop(EXIT_BAD, "--dir is not a directory: %s" % opts.dir)
    if not os.path.isfile(ctx.continuation):
        raise Stop(EXIT_BAD, "--continuation is not a file: %s" % opts.continuation)
    launcher.refuse_prefixed(opts.model)
    for name, value in (("--launch-timeout", opts.launch_timeout), ("--banner-timeout", opts.banner_timeout),
                        ("--landed-timeout", opts.landed_timeout)):
        if not 0 < value <= launcher.BUDGET_SECONDS:
            raise Stop(EXIT_BAD, "%s must be above 0 and at most %d seconds" % (name, launcher.BUDGET_SECONDS))
    if not 0 <= opts.read_gap <= 60:
        raise Stop(EXIT_BAD, "--read-gap must be 0 to 60 seconds")
    launcher.budget([("launch", opts.launch_timeout), ("banner", opts.banner_timeout),
                     (None, launcher.BANNER_ALLOWANCE), ("landed", opts.landed_timeout)])
    missing = [name for name in COMMANDS if shutil.which(name) is None]
    if missing:
        raise Stop(EXIT_BAD, "command not found on PATH: %s. Nothing was done" % ", ".join(missing))


def load_row(ctx):
    """The seat's row, read once the lock is held, so a run that waited on another sees the row that run left."""
    ctx.row = seat_row(ctx)
    ctx.workspace = ctx.row.get("workspace")
    ctx.predecessor = ctx.row.get("terminal")
    if not ctx.workspace or not ctx.predecessor:
        raise Stop(EXIT_BAD, "seat %s has no %s on its roster row: nothing to re-seat" % (
            ctx.opts.seat, "workspace=" if not ctx.workspace else "terminal="))


def seat_row(ctx):
    """The seat's row from `orch-roster show`, its values decoded; Stop 2 when there is none."""
    proc = ctx.call(["orch-roster", "--dir", ctx.records, "show"], failed=EXIT_BAD)
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise Stop(EXIT_BAD, "orch-roster show failed: %s" % (why[-1] if why else proc.returncode))
    for line in proc.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        if kind != "seat":
            continue
        fields = dict((k, urllib.parse.unquote(v)) for k, _, v in
                      (tok.partition("=") for tok in rest.split() if "=" in tok))
        if fields.get("name") == ctx.opts.seat:
            return fields
    raise Stop(EXIT_BAD, "no seat row named %s in the roster" % ctx.opts.seat)


# ---------------------------------------------------------------- the gate (exit 3, nothing launched)

def take_lock(ctx):
    """An exclusive lock on `<records>/.seat-reseat-<seat>.lock` for the whole run: a second run for the same seat (a
    doubled order, a retry after a cut-off call) refuses instead of launching a second successor. The kernel drops
    the lock when the process ends, so a killed run leaves none behind. Returns the open file (keep it open)."""
    path = os.path.join(ctx.records, ".seat-reseat-%s.lock" % ctx.opts.seat)
    try:
        fh = os.fdopen(privatefs.open_lock(path), "r+")
    except OSError as exc:
        raise Stop(EXIT_REFUSED, "cannot open the lock %s: %s. Nothing was launched" % (path, exc))
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.seek(0)
        holder = fh.read().strip() or "unknown"
        fh.close()
        raise Stop(EXIT_REFUSED, "another orch-seat-reseat for %s is running (pid %s, lock %s): wait for it and read "
                                 "its output; never start a second one" % (ctx.opts.seat, holder, path))
    fh.seek(0)
    fh.truncate()
    fh.write("%d\n" % os.getpid())
    fh.flush()
    return fh


def check_unfinished(ctx):
    """A row with `successor=` set is a run that launched and did not finish: refuse, with the commands that finish it."""
    succ = ctx.row.get("successor")
    if not succ or succ == NO_SUCCESSOR:
        return
    lst = quoted(["superset", "terminals", "list", "--workspace", ctx.workspace, "--local", "--json"])
    raise Stop(EXIT_REFUSED, "seat %s has successor=%s from a run started %s that did not finish (predecessor %s). "
                             "Look first: %s. If only %s is live: %s. If %s is gone: %s"
               % (ctx.opts.seat, succ, ctx.row.get("reseat_started", "at an unknown time"), ctx.predecessor, lst,
                  succ, quoted(ctx.roster_cmd("terminal=%s" % succ, "successor=-", "session=pending")), succ,
                  quoted(ctx.roster_cmd("successor=-"))))


def check_token(ctx):
    closeguard.check_token(ctx.call, ctx.records, ctx.opts.token, what="re-seats a seat")


def check_lint(ctx):
    """The continuation lints clean as a seat's. Returns the WARN lines of a passing lint, which the run prints."""
    proc = ctx.call(["orch-continuation-lint", "--kind", "seat", ctx.continuation])
    lines = [l for l in (proc.stdout or "").splitlines() if l.strip()]
    if proc.returncode != 0:
        problems = [l for l in lines[1:] if not l.startswith("WARN")] or [(proc.stderr or "").strip() or "no output"]
        raise Stop(EXIT_REFUSED, "the gate: the continuation does not lint clean (%d problem%s; the first: %s). Run "
                                 "orch-continuation-lint --kind seat %s for the rest"
                   % (len(problems), "" if len(problems) == 1 else "s", problems[0], ctx.continuation))
    return [l for l in lines if l.startswith("WARN")]


def created(session):
    stamp = session.get("createdAt")
    try:
        return datetime.datetime.utcfromtimestamp(float(stamp) / 1000).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError):
        return str(stamp)


def fence(sessions, own, ignored):
    """Refuse (Stop 3) when the workspace holds a live terminal other than the row's, unless the orchestrator named it
    with --ignore-terminal after looking: a successor an earlier run or a by-hand re-seat started looks exactly like
    an owner's shell (a pane's `agent` field does not tell them apart), so nothing is classified. The row's terminal
    gone or exited refuses too: there is nothing to re-seat."""
    mine = sessions.get(own)
    if mine is None or mine.get("exited"):
        raise Stop(EXIT_REFUSED, "the row's terminal %s is %s: nothing to re-seat. Fix the row (orch-roster) or start "
                                 "a fresh session as references/create.md says" % (own, "gone" if mine is None else "exited"))
    others = [(tid, s) for tid, s in sorted(sessions.items(), key=lambda kv: str(kv[0]))
              if tid != own and not s.get("exited") and tid not in ignored]
    if others:
        listed = "; ".join("%s title=%s createdAt=%s" % (tid, s.get("title"), created(s)) for tid, s in others)
        raise Stop(EXIT_REFUSED, "the gate: the workspace holds another live terminal (%s). A successor from an earlier "
                                 "run looks the same as an owner's shell: look, and pass --ignore-terminal <id> only "
                                 "for one you know is not a Claude session for this seat" % listed)


class Judged(object):
    """The gate's reading of one screen."""

    def __init__(self, lines, top, row, done, turn, last, agents=(), restored=False):
        self.lines = lines
        self.top = top        # the input box's top rule
        self.row = row        # the prompt row's text, stripped ('' when empty)
        self.done = done      # the index of the last turn's done line
        self.turn = turn      # "path" when the last turn ended on the continuation path, else "accepted"
        self.last = last      # the last `⏺` line above the box, or None
        self.agents = list(agents)  # the footer agents segments --accept-stopped-agents dropped
        self.restored = restored    # a restored-session line followed the turn: accepted, and said in the output


def judge(ctx, text, where):
    """Judge one read of the seat's screen as the gate does; Stop 3 with the reason otherwise. `where` names the read in
    the message."""
    lines = screens.lines_of(text)
    if screens.is_running_wide(lines):
        raise Stop(EXIT_REFUSED, "the gate (%s): a turn is running on the seat's screen" % where)
    if any(QUEUED.search(line) for line in lines):
        raise Stop(EXIT_REFUSED, "the gate (%s): a queued message waits on the seat's screen" % where)
    agents_ok = ctx.opts.accept_stopped_agents is not None
    top, row, why = screens.idle_tail(lines, hint_ok=True, agents_ok=agents_ok)
    if top is not None:
        why = screens.hint_reason(lines, ctx.paths, top, recap=True)
        top = top if why is None else None
    if top is None:
        if screens.rules_missing(lines):
            raise Stop(EXIT_REFUSED, "the gate (%s): %s" % (where, screens.RULES_MISSING))
        raise Stop(EXIT_REFUSED, "the gate (%s): the screen does not end idle at the input box (%s)" % (where, why))
    done, why = screens.done_tail(lines, top, recap=True)
    last = screens.last_bullet(lines, top)
    if done is None:
        raise Stop(EXIT_REFUSED, "the gate (%s): %s" % (where, why))
    if screens.done_line_reason(lines, ctx.paths, top, recap=True) is None:
        turn = "path"
    elif ctx.opts.accept_turn is not None:
        turn = "accepted"
    else:
        raise Stop(EXIT_REFUSED, "the gate (%s): the last turn did not end on the continuation path; it said last: %s. "
                                 "Read the screen; only if that turn is the seat's stop, pass --accept-turn \"<why>\""
                   % (where, trimmed(last or "(no ⏺ line on the screen)", ROW_TEXT_MAX)))
    agents = screens.agents_segments(lines[top + 3:]) if agents_ok else []
    return Judged(lines, top, "" if screens.is_blank(row) else row.strip(), done, turn, last, agents,
                  screens.restored_seen(lines, top, recap=True))


def same_turn(first, second):
    """True when the lines up to the last turn's done line are the same on both reads (as far as both show them: a line
    drawn below can scroll the top off) and the prompt rows match: no turn ran and nothing was typed in between."""
    n = min(first.done, second.done) + 1
    a = [l.rstrip() for l in first.lines[first.done + 1 - n:first.done + 1]]
    b = [l.rstrip() for l in second.lines[second.done + 1 - n:second.done + 1]]
    return a == b and first.row == second.row and first.agents == second.agents


def gate(ctx, read):
    """Lock, unfinished run, token, the no-seat-work declaration, lint, fence, first read, model check, second read.
    Returns (the second read's Judged, the lint's WARN lines, the model-check line). `read(tid)` reads a screen."""
    opts = ctx.opts
    check_unfinished(ctx)
    check_token(ctx)
    if not opts.no_seat_work:
        raise Stop(EXIT_REFUSED, "the gate needs --no-seat-work: declare that nothing the seat started (a gate, a test, "
                                 "a watcher) is in flight. If something is, wait for it")
    warns = check_lint(ctx)
    try:
        sessions = paradevws.sessions(ctx.workspace)
    except Stop as stop:
        raise Stop(EXIT_REFUSED, "the gate: %s" % stop)
    fence(sessions, ctx.predecessor, set(opts.ignore_terminal or []))
    started = time.monotonic()
    first = judge(ctx, read(ctx.predecessor), "first read")
    if opts.no_model_check:
        check_line = "model check: not run (--no-model-check)"
    else:
        def close_probe(tid):  # a session the check itself started: its id is `agents create`'s own output
            return closeguard.close_terminal(ctx.call, ctx.workspace, tid, None)

        state, detail = launcher.model_check(opts.agent, opts.model, launch_cmd(ctx), ctx.workspace, CALL_TIMEOUT,
                                             close=close_probe)
        if state == "rejected":
            raise Stop(EXIT_BAD, "model check: rejected: %s" % detail)
        if state == "cannot":
            raise Stop(EXIT_BAD, launcher.CANNOT % detail)
        check_line = "model check: accepted"
    left = opts.read_gap - (time.monotonic() - started)
    if left > 0:
        time.sleep(left)
    second = judge(ctx, read(ctx.predecessor), "second read")
    if not same_turn(first, second) or not screens.same_above(first.lines, first.top, second.lines, second.top):
        raise Stop(EXIT_REFUSED, "the gate: the seat's screen changed between two reads %ss apart" % opts.read_gap)
    return second, warns, check_line


def gate_line(ctx, judged):
    row = "prompt row empty" if not judged.row else "prompt row has text %s" % json.dumps(
        trimmed(judged.row, ROW_TEXT_MAX), ensure_ascii=False)
    if judged.turn == "path":
        turn = "the last turn ended on the continuation path"
    else:
        turn = "the last turn accepted (--accept-turn: %s); it said last: %s" % (
            ctx.opts.accept_turn.strip(), trimmed(judged.last or "(no ⏺ line on the screen)", ROW_TEXT_MAX))
    if judged.agents:  # said only when a segment was dropped: the flag with nothing to drop claims nothing
        turn += "; the footer's agents accepted as stopped (--accept-stopped-agents: %s; %s)" % (
            ctx.opts.accept_stopped_agents.strip(), " | ".join(judged.agents))
    return "gate: ok (%s; %s; two reads match)" % (row, turn)


def say_gate(ctx, judged):
    """The gate's verdict line, then a `restored:` line when the seat's session was resumed by a restart."""
    verdict(gate_line(ctx, judged))
    if judged.restored:
        verdict("restored: %s" % screens.RESTORED_NOTE)


# ---------------------------------------------------------------- launch and read back (exits 4, 5)

def launch_cmd(ctx):
    return ["superset", "agents", "create", "--workspace", ctx.workspace, "--local", "--agent", ctx.opts.agent,
            "--model", ctx.opts.model, "--prompt", "Read %s and follow it." % ctx.continuation, "--json"]


def restore_dispatched(ctx):
    if ctx.old_dispatched and not ctx.roster_set("dispatched=%s" % ctx.old_dispatched):
        say("could not write dispatched=%s back: %s" % (ctx.old_dispatched,
                                                       quoted(ctx.roster_cmd("dispatched=%s" % ctx.old_dispatched))))


def close_failed_launch(ctx, why):
    """Close the launch this run started (its id is `agents create`'s own) and exit 4; the predecessor is untouched."""
    try:
        pane = pane_of(ctx, ctx.successor)
    except Stop:
        pane = None  # no pane listing: `terminals close` still ends it
    closed = close_terminal(ctx, ctx.successor, pane, launched_here=True)
    restore_dispatched(ctx)
    if closed is None:
        ctx.roster_set("successor=-")
        raise Stop(EXIT_READBACK, "%s. Closed the failed launch %s; the seat's session %s is untouched, and the row "
                                  "still names it" % (why, ctx.successor, ctx.predecessor))
    ctx.roster_set("prev_terminal=%s" % ctx.predecessor)
    raise Stop(EXIT_READBACK, "%s. The failed launch %s could not be closed (%s): close it with %s, then %s. The seat's "
                              "session %s is untouched" % (why, ctx.successor, closed, quoted(ctx.close_succ_cmd()),
                                                          quoted(ctx.roster_cmd("successor=-")), ctx.predecessor))


def banner_text(lines):
    """The banner's version line and the model line under it, logo glyphs stripped, or None."""
    for i, line in enumerate(lines):
        if re.search(launcher.BANNER, line):
            parts = [re.sub(r"^[^A-Za-z0-9~/]+", "", l).strip() for l in lines[i:i + 2]]
            return trimmed(" / ".join(p for p in parts if p), BANNER_MAX)
    return None


def landed(ctx, lines):
    """'running' or 'path on screen' when the prompt landed, else None. The path counts only above the input box's top
    rule (the second-last rule line): a submitted prompt is drawn there, as `❯ Read <path> ...`, while an unsubmitted
    one sits between the two rules."""
    if screens.is_running_wide(lines):
        return "running"
    rules = [i for i in range(len(lines)) if screens.top_rule_at(lines, i)]
    if len(rules) >= 2 and screens.path_line(lines[:rules[-2]], ctx.paths, screens.screen_width(lines), echo_ok=True) is not None:
        return "path on screen"
    return None


def read_back(ctx):
    """The banner, then the prompt landing. A failure closes the launch and exits 4."""
    opts = ctx.opts
    wait = ["superset", "terminals", "wait", "--workspace", ctx.workspace, "--local", "--terminal", ctx.successor,
            "--match", launcher.BANNER, "--timeout", str(opts.banner_timeout), "--json"]
    try:
        proc = ctx.call(wait, timeout=opts.banner_timeout + launcher.BANNER_ALLOWANCE)
    except Stop as stop:
        close_failed_launch(ctx, "read-back failed: %s" % stop)
    if proc.returncode != 0:
        close_failed_launch(ctx, "read-back failed: no Claude Code banner on %s within %ss (%s)" % (
            ctx.successor, opts.banner_timeout, (proc.stderr or "").strip() or proc.returncode))
    deadline = time.monotonic() + opts.landed_timeout
    shown = None
    while True:
        try:
            lines = screens.lines_of(paradevws.read_text(ctx.workspace, ctx.successor))
        except Stop as stop:
            lines = []
            say("a read of the successor failed (%s); reading again" % stop)
        if shown is None and lines:
            shown = banner_text(lines)
            if shown:
                verdict("banner: %s" % shown)
        how = landed(ctx, lines)
        if how:
            verdict("landed: yes (%s)" % how)
            return
        if time.monotonic() >= deadline:
            close_failed_launch(ctx, "read-back failed: the successor %s showed neither a running turn nor the "
                                     "continuation path within %ss: the prompt did not land" % (
                                         ctx.successor, opts.landed_timeout))
        time.sleep(min(LANDED_POLL, max(deadline - time.monotonic(), 0.05)))


# ---------------------------------------------------------------- close (exit 6)

def pane_of(ctx, tid):
    """The first pane showing `tid`, from one `panes list`, or None."""
    listing = paradevws.json_of(["superset", "panes", "list", "--workspace", ctx.workspace, "--json"],
                                "superset panes list")
    return (paradevws.panes_of(listing).get(tid) or [None])[0]


def close_terminal(ctx, tid, pane, launched_here=False):
    """Close `tid` through `pane` (the caller resolved it; None: no pane shows it), else `terminals close`; then
    re-list. Returns None when the terminal is gone, else why not. The seat's own terminal passes the shared judge
    (one extra `orch-roster show`); a launch this run started (`launched_here`: its id is `agents create`'s own
    output) keeps only the live-listing check, and a listing that fails does not stop its close."""
    try:
        if launched_here:
            try:
                if tid not in paradevws.sessions(ctx.workspace) and pane is None:
                    return None  # not listed: nothing to close
            except Stop:
                pass  # no listing: `terminals close` still ends it
        else:
            refused = judged(ctx, tid)
            if refused:
                return refused
        return closeguard.close_terminal(ctx.call, ctx.workspace, tid, pane)
    except Stop as stop:
        return str(stop)


def judged(ctx, tid):
    """None when the shared judge allows closing `tid` in the seat's workspace, else the refusal."""
    proc = ctx.call(["orch-roster", "--dir", ctx.records, "show"])
    if proc.returncode != 0:
        return "the roster could not be read for the close guard: %s" % ((proc.stderr or "").strip() or proc.returncode)
    owned = closeguard.owned(closeguard.parse_roster(proc.stdout), {})
    listing = paradevws.json_of(["superset", "panes", "list", "--workspace", ctx.workspace, "--json"],
                                "superset panes list")
    live = closeguard.Live(paradevws.sessions(ctx.workspace).keys(), closeguard.listed_panes(listing))
    own = closeguard.Own(os.environ.get("SUPERSET_TERMINAL_ID") or None, os.environ.get("SUPERSET_WORKSPACE_ID") or None)
    verdict = closeguard.judge({"kind": "terminal", "id": tid, "workspace": ctx.workspace}, owned, live, own)
    return None if verdict.allowed else "the close guard refused: %s" % verdict.reason


def not_closed(ctx, what):
    """Exit 6: both sessions are live. Nothing is closed; the row keeps the predecessor and names the successor."""
    ctx.roster_set("prev_terminal=%s" % ctx.predecessor)
    raise Stop(EXIT_NOT_CLOSED, "both sessions are live in workspace %s: the seat's session %s (%s) and the successor "
                                "%s. Close neither until you have looked; keep the one that holds your partner's "
                                "input. Close the seat's session: %s. Close the successor: %s. The row keeps "
                                "terminal=%s and successor=%s; after a close, finish it with %s or %s"
               % (ctx.workspace, ctx.predecessor, what, ctx.successor, quoted(ctx.close_pred_cmd()),
                  quoted(ctx.close_succ_cmd()), ctx.predecessor, ctx.successor,
                  quoted(ctx.roster_cmd("terminal=%s" % ctx.successor, "successor=-", "session=pending")),
                  quoted(ctx.roster_cmd("successor=-"))))


def pre_close(ctx, gated, read):
    """Resolve the pane first, so the screen read is the last call before the close; then the gate's judgement on
    that read, and the same turn and prompt row as the gate saw. Anything else is exit 6."""
    try:
        ctx.pane = pane_of(ctx, ctx.predecessor)
        text = read(ctx.predecessor)
    except Stop as stop:
        not_closed(ctx, "its screen could not be read before the close: %s" % stop)
    try:
        now = judge(ctx, text, "before the close")
    except Stop as stop:
        not_closed(ctx, "its screen changed since the gate: %s" % str(stop).split(": ", 1)[-1])
    if now.row != gated.row:
        not_closed(ctx, "its prompt row changed since the gate, from %s to %s" % (
            json.dumps(trimmed(gated.row, ROW_TEXT_MAX), ensure_ascii=False),
            json.dumps(trimmed(now.row, ROW_TEXT_MAX), ensure_ascii=False)))
    if not same_turn(gated, now):
        not_closed(ctx, "a line other than the harness's own was drawn after the turn the gate saw")
    return now


def save_row(ctx, judged):
    """Before the close: the prompt row's text, the --accept-turn reason and the turn's last `⏺` line go to a file
    in the records folder, so a draft the close destroys can still be shown to the partner. Returns the path, or
    None when there is nothing to keep (an empty row on a turn that ended on the path)."""
    if not judged.row and judged.turn == "path" and not judged.agents:
        return None
    folder = os.path.join(ctx.records, "seat-reseat")
    privatefs.make_dirs(folder)
    path = os.path.join(folder, "%s-%s-prompt-row.txt" % (ctx.opts.seat, utc_now().replace(":", "")))
    privatefs.write_new(path, ("seat: %s\nterminal: %s\nprompt row: %s\nlast turn: %s\naccept-turn reason: %s\nlast ⏺ line: %s\n"
                                 "accept-stopped-agents reason: %s\nagents segments dropped: %s\n" % (
        ctx.opts.seat, ctx.predecessor, judged.row, judged.turn,
        ctx.opts.accept_turn.strip() if ctx.opts.accept_turn else "-", judged.last or "-",
        ctx.opts.accept_stopped_agents.strip() if judged.agents else "-", " | ".join(judged.agents) or "-")).encode("utf-8"))
    return path


def cleanup_panes(ctx, closed_pane):
    """After the close: `closeguard.cleanup_panes` with this run's predecessor."""
    return closeguard.cleanup_panes(ctx.call, ctx.workspace, ctx.predecessor, closed_pane, verdict)


# ---------------------------------------------------------------- show and roster (exit 7)

def show(ctx, listing):
    """Focus the successor's pane, opening one when none shows it. `listing` is the re-list after the close, or None
    when it failed: then this lists the panes itself, so a pane that already shows the successor is not doubled."""
    focus = None
    try:
        if listing is None:
            listing = paradevws.json_of(["superset", "panes", "list", "--workspace", ctx.workspace, "--json"],
                                        "superset panes list")
        pane = (paradevws.panes_of(listing).get(ctx.successor) or [None])[0]
        if pane is None:
            out = paradevws.json_of(["superset", "panes", "new-tab", "--workspace", ctx.workspace, "--terminal",
                                     ctx.successor, "--json"], "superset panes new-tab")
            pane = out.get("paneId") if isinstance(out, dict) else None
            if not pane:
                raise Stop(EXIT_FOLLOWUP, "panes new-tab returned no paneId")
        focus = ["superset", "panes", "focus", "--workspace", ctx.workspace, "--pane", pane, "--json"]
        proc = ctx.call(focus, failed=EXIT_FOLLOWUP)
        if proc.returncode != 0:
            raise Stop(EXIT_FOLLOWUP, "panes focus failed: %s" % ((proc.stderr or "").strip() or proc.returncode))
    except Stop as stop:
        return "showing it failed (%s): show it as references/create.md § Make a session visible says%s" % (
            stop, " (%s)" % quoted(focus) if focus else "")
    verdict("shown: pane %s focused" % pane)
    return None


def record(ctx):
    """Point the row at the successor; None, or what to run by hand. It runs before `show`: the row is the record
    every other command reads, and it does not depend on a pane."""
    fields = ("terminal=%s" % ctx.successor, "model=%s" % ctx.opts.model, "successor=-", "session=pending")
    if not ctx.roster_set(*fields):
        return "the roster write failed: run %s" % quoted(ctx.roster_cmd(*fields))
    return None


# ---------------------------------------------------------------- the run

def dry_run(ctx, gated, warns, check_line):
    say_gate(ctx, gated)
    for line in warns:
        verdict("lint: %s" % line)
    verdict(check_line)
    verdict("dry run: nothing was written or launched. The commands a run makes, in order:")
    for cmd in (ctx.roster_cmd("dispatched=now"), launch_cmd(ctx),
                ctx.roster_cmd("successor=<sessionId>", "reseat_started=<now>"),
                ["superset", "terminals", "wait", "--workspace", ctx.workspace, "--local", "--terminal", "<sessionId>",
                 "--match", launcher.BANNER, "--timeout", str(ctx.opts.banner_timeout), "--json"],
                ["superset", "terminals", "read", "--workspace", ctx.workspace, "--local", "--terminal", "<sessionId>",
                 "--json"],
                ["superset", "panes", "list", "--workspace", ctx.workspace, "--json"],
                ["superset", "terminals", "read", "--workspace", ctx.workspace, "--local", "--terminal",
                 ctx.predecessor, "--json"],
                ctx.close_pred_cmd(),
                ["superset", "panes", "focus", "--workspace", ctx.workspace, "--pane", "<the successor's pane>",
                 "--json"],
                ctx.roster_cmd("terminal=<sessionId>", "model=%s" % ctx.opts.model, "successor=-",
                               "session=pending")):
        verdict("  " + quoted(cmd))
    return 0


def run(opts, read=None):
    """Re-seat the seat; returns 0, or raises Stop with the exit code. `read(tid)` reads a screen (a test seam;
    default `superset terminals read`)."""
    ctx = Ctx(opts)
    preflight(ctx)
    if read is None:
        def read(tid):
            try:
                return paradevws.read_text(ctx.workspace, tid)
            except Stop as stop:
                raise Stop(EXIT_REFUSED, "reading %s: %s" % (tid, stop))
    lock = None if opts.dry_run else take_lock(ctx)
    try:
        load_row(ctx)
        gated, warns, check_line = gate(ctx, read)
        if opts.dry_run:
            return dry_run(ctx, gated, warns, check_line)
        return reseat(ctx, gated, warns, check_line, read)
    except Stop:
        raise
    except Exception as exc:  # the last resort: the exit code and its line must still say what is live
        unexpected(ctx, "%s: %s" % (type(exc).__name__, exc))
    finally:
        if lock is not None:
            lock.close()


def unexpected(ctx, what):
    """A failure no phase handled becomes the exit its phase leaves: nothing launched (3), both sessions live (6, with
    both close commands), or the predecessor already closed (7)."""
    if ctx.successor is None:
        raise Stop(EXIT_REFUSED, "an unexpected failure before the launch (%s); nothing was launched" % what)
    if not ctx.closed:
        not_closed(ctx, "an unexpected failure stopped the run (%s)" % what)
    raise Stop(EXIT_FOLLOWUP, "re-seated %s on %s, then an unexpected failure (%s): finish with %s and show it as "
                              "references/create.md § Make a session visible says" % (
                                  ctx.opts.seat, ctx.successor, what,
                                  quoted(ctx.roster_cmd("terminal=%s" % ctx.successor, "model=%s" % ctx.opts.model,
                                                        "successor=-", "session=pending"))))


def reseat(ctx, gated, warns, check_line, read):
    opts = ctx.opts
    say_gate(ctx, gated)
    for line in warns:
        verdict("lint: %s" % line)
    verdict(check_line)

    # Record the dispatch time; the old value is written back if the launch fails.
    ctx.old_dispatched = ctx.row.get("dispatched")
    if not ctx.roster_set("dispatched=now"):
        raise Stop(EXIT_REFUSED, "the gate: could not write dispatched= to the roster (%s); nothing was launched"
                   % quoted(ctx.roster_cmd("dispatched=now")))

    # Launch; the successor's id goes on the row before anything waits on it.
    try:
        proc = ctx.call(launch_cmd(ctx), timeout=opts.launch_timeout)
    except Stop as stop:
        restore_dispatched(ctx)
        raise Stop(EXIT_LAUNCH, "the launch failed: %s. The seat's session %s is untouched" % (stop, ctx.predecessor))
    try:
        out = json.loads(proc.stdout) if proc.returncode == 0 else {}
    except ValueError:
        out = {}
    ctx.successor = (out.get("sessionId") or out.get("terminalId")) if isinstance(out, dict) else None
    if not ctx.successor:
        restore_dispatched(ctx)
        raise Stop(EXIT_LAUNCH, "the launch failed (exit %d): %s. The seat's session %s is untouched. A launch that "
                                "timed out may still have started one: look with %s" % (
                                    proc.returncode, trimmed((proc.stderr or proc.stdout or "").strip(), 300),
                                    ctx.predecessor, quoted(["superset", "terminals", "list", "--workspace",
                                                             ctx.workspace, "--local", "--json"])))
    verdict("launched: %s" % ctx.successor)
    if not ctx.roster_set("successor=%s" % ctx.successor, "reseat_started=%s" % utc_now()):
        close_failed_launch(ctx, "the roster write of successor=%s failed" % ctx.successor)

    try:
        read_back(ctx)
    except Stop as stop:
        if stop.code == EXIT_READBACK:
            raise
        close_failed_launch(ctx, "read-back failed: %s" % stop)

    # Close the predecessor only when the gate's judgement still holds on a fresh read.
    now = pre_close(ctx, gated, read)
    if now.restored and not gated.restored:
        verdict("restored: %s" % screens.RESTORED_LATE_NOTE)
    try:
        saved = save_row(ctx, now)
    except OSError as exc:
        not_closed(ctx, "its prompt row could not be saved before the close (%s)" % exc)
    if saved:
        verdict("prompt row saved: %s" % saved)
    why = close_terminal(ctx, ctx.predecessor, ctx.pane)
    if why:
        not_closed(ctx, "the close failed: %s" % why)
    ctx.closed = True
    verdict("closed: %s (%s)%s" % (ctx.predecessor, "pane %s" % ctx.pane if ctx.pane else "terminal close",
                                   "; prompt row %s" % json.dumps(trimmed(now.row, ROW_TEXT_MAX), ensure_ascii=False)
                                   if now.row else ""))
    try:
        listing = cleanup_panes(ctx, ctx.pane)
    except Stop as stop:
        listing = None
        say("the pane re-list after the close failed (%s); re-list by hand" % stop)

    left = [why for why in (record(ctx), show(ctx, listing)) if why]
    if left:
        raise Stop(EXIT_FOLLOWUP, "re-seated %s on %s, but %s" % (opts.seat, ctx.successor, "; and ".join(left)))
    verdict("re-seated: %s on %s (%s), continuation %s; session name unknown until its first report" % (
        opts.seat, ctx.successor, opts.model, ctx.continuation))
    return 0

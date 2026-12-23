"""The process probe behind a setup terminal's close (`closeguard._setup_rule` rule 6) and its pass through the re-seat
fence (`seatreseat.setup_shell`): is the shell a workspace's setup script ran in sitting idle at its prompt, with nothing
it started still running? `agent_tty` finds the tty of the one Claude session in a worktree.

The terminal listing has no pid, and macOS shows no environment for a platform binary (`/bin/zsh`, `/bin/sh`), so the
shell is found by host facts, never by `$SUPERSET_TERMINAL_ID`: the pool is every process that leads its own session
(`s` in `stat`) on a real tty and started within the create gap of the stamp the caller passes, machine-wide, before any
cwd or name filter. Exactly one may be in it, and that one must run a shell whose cwd is inside the workspace's
worktree. A second pool member (the seat's shell still up, another create in the same seconds) refuses rather than
guesses.

Probe: ONE `ps -A -o pid=,ppid=,pgid=,tpgid=,stat=,tty=,time=,lstart=,comm=` under `LC_ALL=C TZ=UTC` (the zone and
locale `lstart` is read in), then for the one candidate its cwd (`/proc/<pid>/cwd` on Linux, else one `lsof`) and the
holders of its tty device (one `lsof -t`). A probe that fails, a `ps` that lacks the caller's own pid or leaves a row
unparsed, a cwd or a holder list that cannot be read: each is a refusal reason, never a healthy default. A copy across
plugins of the core's `procs.py` probe pattern, which a preset may not import.

The archive passes the WORKSPACE's `createdAt`, the re-seat the terminal's own. The host moves a terminal's: one that
restarted stamps a terminal again, its shell still running, at the first read, attach or tab that touches it. It also
starts another shell under the same id when it lost the first (docs/platform-notes.md § Close guard facts). So once the
stamp moved, the start alone does not prove the shell is the terminal's, and `daemon_reason` asks for more.
"""
import calendar
import os
import re
import time

PS_COLUMNS = "pid=,ppid=,pgid=,tpgid=,stat=,tty=,time=,lstart=,comm="
PS_CMD = ["env", "LC_ALL=C", "TZ=UTC", "ps", "-A", "-o", PS_COLUMNS]
ARGS_CMD = ["env", "LC_ALL=C", "ps", "-A", "-ww", "-o", "pid=,args="]  # -ww: a long path must not cut the script name off
DAEMON = re.compile(r"(?:^|[\s/])pty-daemon\.js(?:\s|$)")  # `comm` shows only the app's own binary
AGENT = "claude"
SHELLS = ("zsh", "bash", "sh", "fish")
NO_TTY = ("", "?", "??", "-")
_PS_ROW = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(-?\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+"
                     r"(\w{3} \w{3} +\d{1,2} \d\d:\d\d:\d\d \d{4})\s+(.+)$")
_LSTART = "%a %b %d %H:%M:%S %Y"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def clean(text):
    """`text` with control characters and bidi marks removed: a process name or a path is printed in a refusal line,
    where a newline in it would start a forged line."""
    return _CONTROL.sub("", text if isinstance(text, str) else "")


class Proc(object):
    """One `ps` row. `start` is epoch seconds (UTC); `time` the CPU time as `ps` printed it, compared as text."""

    def __init__(self, pid, ppid, pgid, tpgid, stat, tty, cpu, start, comm):
        self.pid, self.ppid, self.pgid, self.tpgid = pid, ppid, pgid, tpgid
        self.stat, self.tty, self.time, self.start, self.comm = stat, tty, cpu, start, comm


def parse_ps(text):
    """([Proc], unparsed count) of the probe's `ps` output; blank lines are not rows."""
    procs, bad = [], 0
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        match = _PS_ROW.match(line)
        if not match:
            bad += 1
            continue
        pid, ppid, pgid, tpgid, stat, tty, cpu, lstart, comm = match.groups()
        try:
            start = calendar.timegm(time.strptime(" ".join(lstart.split()), _LSTART))
        except ValueError:
            bad += 1
            continue
        procs.append(Proc(int(pid), int(ppid), int(pgid), int(tpgid), stat, tty, cpu, start, clean(comm.strip())))
    return procs, bad


def in_window(start, created_ms, gap_ms):
    """True when a process started in second `start` may have started within `gap_ms` of `created_ms`: `lstart` has
    whole seconds, so the second's whole span counts."""
    return start * 1000 <= created_ms + gap_ms and start * 1000 + 999 >= created_ms - gap_ms


def pool(procs, created_ms, gap_ms, skip_agents=False):
    """Every session leader on a real tty that started in the window, machine-wide, before any cwd or name filter.
    `skip_agents` leaves out one whose tty holds a Claude process: while a seat's session is live, its own shell started in
    the same second as the setup shell, in the same folder."""
    agents = set(p.tty for p in procs if is_agent(p.comm)) if skip_agents else ()
    return [p for p in procs if "s" in p.stat and p.tty not in NO_TTY and p.tty not in agents
            and in_window(p.start, created_ms, gap_ms)]


def command_name(comm):
    name = os.path.basename(comm or "")
    return name[1:] if name.startswith("-") else name


def is_shell(comm):
    return command_name(comm) in SHELLS


def is_agent(comm):
    return command_name(comm) == AGENT


def inside(path, root):
    """True when `path` is `root` or below it, by realpath and whole path components (`/a/bc` is not inside `/a/b`)."""
    if not path or not root:
        return False
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Sample(object):
    """One probe. `error`: why `ps` could not be read, else None; `procs`/`unparsed` its rows; `own_seen`: the caller's
    own pid was among them (a `ps` blind to other processes would show an empty pool); `cwd`/`holders`: the one
    candidate's cwd and the pids holding its tty device, None when unread or when there was not exactly one; `at`: the
    monotonic time the `ps` ran, so the judge can check two samples' spacing; `skip_agents`: the pool rule the candidate
    was chosen by, kept here so the judge applies the same one; `daemons`: the pids of the pty daemons (`daemon_pids`),
    None when not asked for or not readable."""

    def __init__(self, error=None, procs=(), unparsed=0, own_seen=False, cwd=None, holders=None, at=None,
                 skip_agents=False, daemons=None):
        self.at = at
        self.skip_agents = skip_agents
        self.error = error
        self.procs = list(procs)
        self.unparsed = unparsed
        self.own_seen = own_seen
        self.cwd = cwd
        self.holders = holders
        self.daemons = daemons


def daemon_reason(sample, shell):
    """None when `shell` is a child of the one pty daemon on the machine, else why it is not proven to be the shell of the
    terminal it was matched to. A daemon's records hold one live session per id, so an old idle shell beside a newer one
    under its id has another daemon still holding its pty: two daemons, or a parent that is not the one found. That is not
    quite so of its processes: a session it closes frees the id while the old shell is still being ended (about 6 s at
    most). Harmless here, since only an idle shell can be the match, and an idle shell ends as soon as its pty closes.
    A daemon under another script name is not counted."""
    if sample.daemons is None:
        return "the pty daemons could not be read, so the shell %d is not proven to be this terminal's" % shell.pid
    if len(sample.daemons) != 1:
        return "%d pty daemons run (%s), not one, so the shell %d is not proven to be this terminal's" % (
            len(sample.daemons), ", ".join(str(p) for p in sample.daemons) or "none", shell.pid)
    if shell.ppid != sample.daemons[0]:
        return ("the parent of the shell %d is process %d, not the pty daemon %d (an app update can hand its terminals to a "
                "new daemon), so it is not proven to be this terminal's" % (shell.pid, shell.ppid, sample.daemons[0]))
    return None


def idle_reason(sample, created_ms, gap_ms, worktree, anchor="the terminal"):
    """(the shell's Proc, None) when `sample` shows exactly one idle shell for a terminal created at `created_ms` in
    `worktree`, else (None, why not). `anchor` names what `created_ms` is the stamp of."""
    if sample is None:
        return None, "the process table was not read"
    if sample.error:
        return None, "the process table could not be read (%s)" % sample.error
    if not sample.own_seen:
        return None, "the process table does not list this command's own process, so it does not show every process"
    if sample.unparsed:
        return None, "%d row%s of the process table did not parse" % (sample.unparsed, "" if sample.unparsed == 1 else "s")
    found = pool(sample.procs, created_ms, gap_ms, sample.skip_agents)
    if len(found) != 1:
        return None, ("%d session-leading processes on a tty started within %d s of %s (%s): exactly one, "
                      "its shell, may be" % (len(found), gap_ms // 1000, anchor,
                                             ", ".join("%d %s" % (p.pid, p.comm) for p in found) or "none"))
    shell = found[0]
    if sample.cwd is None:
        return None, "the cwd of process %d could not be read" % shell.pid
    if not inside(sample.cwd, worktree):
        return None, "process %d runs in %s, not inside the worktree %s" % (shell.pid, clean(sample.cwd), worktree)
    if not is_shell(shell.comm):
        return None, "process %d runs %s, not a shell (%s)" % (shell.pid, shell.comm, "/".join(SHELLS))
    if shell.tpgid <= 0 or shell.tpgid != shell.pgid:
        return None, "the shell %d does not hold its tty's foreground (a job runs in it)" % shell.pid
    children = sorted(p.pid for p in sample.procs if p.ppid == shell.pid)
    if children:
        return None, "the shell %d has child processes (%s)" % (shell.pid, ", ".join(str(c) for c in children))
    on_tty = sorted(p.pid for p in sample.procs if p.tty == shell.tty and p.pid != shell.pid)
    if on_tty:
        return None, "other processes run on the shell's tty %s (%s)" % (shell.tty, ", ".join(str(p) for p in on_tty))
    if sample.holders is None:
        return None, "the holders of the tty %s could not be read" % shell.tty
    if sample.holders != {shell.pid}:
        others = sorted(sample.holders - {shell.pid})
        return None, ("the tty %s is held by %s" % (shell.tty, ", ".join(str(p) for p in others)) if others else
                      "the tty %s is not held by the shell %d" % (shell.tty, shell.pid))
    return shell, None


def same_idle(first, second):
    """None when two idle reads name the same shell (pid, start, tty) with unchanged CPU time, else why not: a
    builtin loop or a `read` in the shell changes neither the pool nor the tty, but a command between two samples
    moves the CPU time or the pid."""
    if (first.pid, first.start, first.tty) != (second.pid, second.start, second.tty):
        return "the shell changed between the two samples (pid %d then %d)" % (first.pid, second.pid)
    if first.time != second.time:
        return "the shell %d used CPU between the two samples (%s then %s)" % (first.pid, first.time, second.time)
    return None


# ---------------------------------------------------------------- the probe

def _cwds_of(call, pids, proc_dir):
    """{pid: cwd} of `pids`, a pid whose cwd could not be read left out."""
    found = {}
    if os.path.isdir(os.path.join(proc_dir, "self")):
        for pid in pids:
            try:
                found[pid] = clean(os.readlink(os.path.join(proc_dir, str(pid), "cwd")))
            except OSError:
                continue
        return found
    pid = None
    proc = call(["lsof", "-b", "-w", "-a", "-p", ",".join(str(p) for p in pids), "-d", "cwd", "-Fn"])
    for line in (proc.stdout or "").splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n/") and pid in pids:
            found.setdefault(pid, clean(line[1:]))
    return found


def _holders_of(call, tty):
    """The pids that have `/dev/<tty>` open, or None when that cannot be read. No `-b`: macOS lsof then cannot stat a
    device named on its command line ("status error on /dev/ttysNNN") and exits 1 with nothing on stdout, which reads
    as nobody. An exit 1 is "no process has it open" only when lsof wrote no error with it."""
    proc = call(["lsof", "-w", "-t", "/dev/" + tty])
    if proc.returncode not in (0, 1) or (proc.returncode == 1 and (proc.stderr or "").strip()):
        return None
    pids = set()
    for line in (proc.stdout or "").splitlines():
        if not line.strip().isdigit():
            return None
        pids.add(int(line.strip()))
    return pids


def read_table(call, cmd):
    """(procs, unparsed, None, at) for the `ps` run `cmd`, else (None, 0, why it could not be read, at). The one read
    `take` and `agent_tty` share, so a refusal added here judges both."""
    at = time.monotonic()
    proc = call(cmd)
    if proc.returncode != 0:
        return None, 0, clean((proc.stderr or "").strip()) or "ps exited %s" % proc.returncode, at
    procs, bad = parse_ps(proc.stdout)
    return procs, bad, None, at


def daemon_pids(call, own_pid, procs):
    """The sorted pids of every process whose arguments name the host's pty daemon script, or None when that table cannot be
    read whole (a failure, a row that does not parse, or the caller's own process missing). Only a process `procs` shows
    as a shell or Claude is left out, since a command or a prompt in its arguments can name the script: a match too many
    refuses, but a daemon missed could be the one that holds a newer shell."""
    proc = call(ARGS_CMD)
    if proc.returncode != 0:
        return None
    rows = [re.match(r"\s*(\d+)\s(.*)$", line) for line in (proc.stdout or "").splitlines() if line.strip()]
    if None in rows or str(own_pid) not in [row.group(1) for row in rows]:
        return None
    mention = set(p.pid for p in procs if is_shell(p.comm) or is_agent(p.comm))
    return sorted(set(int(row.group(1)) for row in rows if DAEMON.search(row.group(2))) - mention)


def take(call, created_ms, gap_ms, own_pid=None, proc_dir="/proc", skip_agents=False, daemons=False):
    """One Sample: the `ps` run, and for exactly one pool member its cwd and its tty's holders, with `daemons` the pty
    daemons too. `call(cmd)` runs a command and returns a CompletedProcess; `proc_dir` is where Linux keeps `/proc`;
    `skip_agents` as in `pool`."""
    own_pid = os.getpid() if own_pid is None else own_pid
    procs, bad, error, at = read_table(call, PS_CMD)
    if error:
        return Sample(error=error, at=at)
    sample = Sample(procs=procs, unparsed=bad, own_seen=any(p.pid == own_pid for p in procs), at=at,
                    skip_agents=skip_agents)
    found = pool(procs, created_ms, gap_ms, skip_agents)
    if len(found) == 1:
        sample.cwd = _cwds_of(call, [found[0].pid], proc_dir).get(found[0].pid)
        sample.holders = _holders_of(call, found[0].tty)
        if daemons:
            sample.daemons = daemon_pids(call, own_pid, procs)
    return sample


def agent_tty(call, worktree, own_pid=None, proc_dir="/proc"):
    """(tty, None) of the one Claude process of this user that holds a tty's foreground with its cwd inside `worktree`, else
    (None, why not). By folder and not by start time: a restarted host lists a session it registered again with a new
    `createdAt`, so the window `pool` uses finds nothing there. No environment is read, so the terminal id is not checked:
    the caller must check something else (`redraw.nudge` checks the size)."""
    own_pid = os.getpid() if own_pid is None else own_pid
    if not worktree:
        return None, "the host lists no worktree for the workspace"
    procs, bad, error, _ = read_table(call, ["env", "LC_ALL=C", "TZ=UTC", "ps", "-U", str(os.getuid()), "-o", PS_COLUMNS])
    if error:
        return None, "the process table could not be read (%s)" % error
    own = [p for p in procs if p.pid == own_pid]
    if bad or not own:
        return None, "the process table could not be read whole"
    agents = [p for p in procs if is_agent(p.comm) and p.tty not in NO_TTY and p.pgid == p.tpgid]
    cwds = _cwds_of(call, [p.pid for p in agents], proc_dir) if agents else {}
    unread = [p.pid for p in agents if p.pid not in cwds]
    if unread:
        return None, "the cwd of Claude process %d could not be read" % unread[0]
    found = [p for p in agents if inside(cwds[p.pid], worktree)]
    if len(found) != 1:
        return None, "%d Claude processes hold a terminal in the worktree: exactly one may" % len(found)
    if found[0].tty == own[0].tty:
        return None, "the one Claude process in the worktree holds this command's own terminal"
    return found[0].tty, None

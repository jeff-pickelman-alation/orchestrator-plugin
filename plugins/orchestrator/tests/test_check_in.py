"""Tests for orch-check-in (orchlib.checkin and bin/orch-check-in).

A `World` builds a temp records folder (roster, inbox), a temp data dir (session state files), and a fake runner that
stands in for every child process: `ps`, `lsof`, `git`, `orch-session-alive` and the unarmed head read (`gh api`) are
answered in process; the real `bin/orch-pr-watch` runs against `tests/fakegh.py` exactly as test_pr_watch.py does.
Every fake `ps` prints the caller's own pid row (the `ps_ok` control). Times are seconds BEFORE the world's `now`, and `advance` moves
the clock and re-writes every state file, transcript and process row so that ages stay as they were. Every pid, id,
path and name is invented. The state-file shapes follow tests/fixtures/hook/2.1.335 (the probed hook inputs); the
process rows follow tests/fixtures/procs (hand-built, shaped on a real capture).
"""
import calendar
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

H = chr(35)  # the line prefix `pr <hash><n>`, built here so no literal hash-digit sits in the file

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-check-in")
PRWATCH = os.path.join(PLUGIN, "bin", "orch-pr-watch")
HOOK_FIX = os.path.join(HERE, "fixtures", "hook", "2.1.335")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import activation, address, checkin, contextseam, inbox, prwatchstate, seatwait
import statefix
import prwatchfix as fx
from prwatchfix import core, check_run, core_lite
from test_pr_watch_runs import ruleset, script as runs_script

NOW = calendar.timegm((2026, 12, 3, 12, 0, 0))
START = "Thu Dec  3 06:00:00 2026"
START2 = "Thu Dec  3 06:00:09 2026"
WRAP = ("/bin/zsh -c source /w/cfg/shell-snapshots/snapshot-zsh-1700000000000-abc123.sh 2>/dev/null || true && "
        "\\builtin setopt NO_EXTENDED_GLOB NO_EQUALS 2>/dev/null || true && "
        "eval '%s' < /dev/null && pwd -P >| /tmp/claude-ab12-cwd")
MIN = 60
AUTO = object()


def iso(ts):
    return prwatchstate.iso(ts)


def ps_text(rows):
    lines = []
    for r in rows:
        age = r["etime_s"]
        lines.append("%5d %5d %02d:%02d:%02d %s %s" % (r["pid"], r["ppid"], age // 3600, age % 3600 // 60, age % 60,
                                                       r.get("start", START), r["argv"]))
    return "\n".join(lines) + "\n"


def flags_of(line):
    for token in line.split():
        if token.startswith("flags="):
            return set(token[len("flags="):].split(","))
    return set()


class Runner(object):
    """The `runner` seam: subprocess.run's signature, answered by the world."""

    def __init__(self, world):
        self.w = world
        self.lock = threading.Lock()
        self.calls = []

    def __call__(self, argv, **kw):
        w = self.w
        with self.lock:
            self.calls.append((list(argv), kw))
        name = os.path.basename(argv[0])
        if name == "ps":
            env = kw.get("env") or {}
            w.ps_env = {"LC_ALL": env.get("LC_ALL"), "TZ": env.get("TZ")}
            if w.ps_fail:
                return subprocess.CompletedProcess(argv, 1, "", "")
            return subprocess.CompletedProcess(argv, 0, ps_text(w.ps_rows()), "")
        if name == "lsof":
            if w.lsof_fail:
                return subprocess.CompletedProcess(argv, 1, "", "")
            out = "".join("p%d\nfcwd\nn%s\n" % (r["pid"], r["cwd"]) for r in w.ps_rows() if r.get("cwd"))
            return subprocess.CompletedProcess(argv, 0, out, "")
        if name == "git":
            path = argv[2]
            info = w.git.get(path, {})
            if not os.path.isdir(path) or info.get("fail"):
                return subprocess.CompletedProcess(argv, 128, "", "fatal")
            if argv[3] == "rev-parse":
                return subprocess.CompletedProcess(argv, 0, info.get("head", "abc1234") + "\n", "")
            return subprocess.CompletedProcess(argv, 1 if info.get("detached") else 0, "refs/heads/x\n", "")
        if name == "orch-session-alive":
            ws, term = argv[2], argv[4]
            with self.lock:
                w.liveness_calls.append((ws, term))
            value = w.alive.get((ws, term), w.alive.get("default", "alive agent=idle"))
            if isinstance(value, BaseException):
                raise value
            return subprocess.CompletedProcess(argv, 0, value + "\n", "")
        if name == "gh":
            if w.gh_raise is not None:
                raise w.gh_raise
            if w.gh_real is not None:  # the head read through a real child: `gh_real` is a folder holding a fake `gh`
                env = dict(kw.get("env") or os.environ)
                env["PATH"] = w.gh_real + os.pathsep + env["PATH"]
                return subprocess.run(argv, **dict(kw, env=env))
            if w.gh_head is None:
                return subprocess.CompletedProcess(argv, 1, "", "boom")
            return subprocess.CompletedProcess(argv, 0, w.gh_head + "\n", "")
        if argv[0] == sys.executable and "orch-pr-watch" in argv[1]:
            with self.lock:
                w.pr_calls.append(list(argv))
            fd = os.open(os.path.join(w.records, address.LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o644)
            try:
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    w.lock_probe.append(True)
                except OSError:
                    w.lock_probe.append(False)
            finally:
                os.close(fd)
            mode = w.pr_mode
            if mode == "timeout":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout", 0))
            if isinstance(mode, tuple):
                return subprocess.CompletedProcess(argv, mode[0], mode[1], "")
            return subprocess.run(argv, **kw)
        raise AssertionError("unexpected call %r" % (argv,))


class World(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.records = os.path.join(self.tmp, "rec")
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.records)
        os.makedirs(os.path.join(self.data, "sessions"))
        self.now = NOW
        self.roster_lines = []
        self.specs = {}
        self.pids = {}
        self.next_pid = 1000
        self.extra_rows = []
        self.alive = {}
        self.git = {}
        self.ps_fail = False
        self.ps_no_own = False
        self.lsof_fail = False
        self.ps_env = None
        self.liveness_calls = []
        self.pr_calls = []
        self.lock_probe = []
        self.pr_mode = None
        self.gh_head = fx.HEAD
        self.gh_raise = None
        self.gh_real = None
        self.report_seq = 0
        self.runner = Runner(self)
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        gh = os.path.join(bindir, "gh")
        with open(gh, "w") as fh:
            fh.write("#!%s\nimport sys\nsys.path.insert(0, %r)\nimport fakegh\nfakegh.main()\n" % (sys.executable, HERE))
        os.chmod(gh, 0o755)
        self.fake = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake)
        self.set_gh(None)
        env = {"PATH": bindir + os.pathsep + os.environ["PATH"], "HOME": os.path.join(self.tmp, "h"),
               "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"), "FAKE_GH_DIR": self.fake,
               "ORCH_PR_WATCH_TEST_SPACING": "0", "ORCH_PR_WATCH_TEST_QUEUE_WAIT": "0"}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        proc_root = mock.patch.object(checkin, "PROC_ROOT", "/nonexistent-proc")
        proc_root.start()
        self.addCleanup(proc_root.stop)

    # ---- the gh script for the real orch-pr-watch
    def set_gh(self, script):
        script = script or fx.default_script()
        if script is not None and "core" in script:
            pass
        for f in os.listdir(self.fake):
            os.unlink(os.path.join(self.fake, f))
        with open(os.path.join(self.fake, "script.json"), "w") as fh:
            json.dump(script, fh)

    def gh_core(self, **kw):
        script = fx.default_script()
        script["core"] = [core(**kw)]
        self.set_gh(script)

    # ---- the roster
    def seat(self, name, from_=None, terminal=AUTO, workspace=AUTO, dispatched=3600, report=50, worktree=True,
             extra=""):
        wt = os.path.join(self.tmp, "wt", name)
        os.makedirs(os.path.join(wt, ".git"), exist_ok=True)  # a row's worktree matches only a checkout root
        terminal = "T-" + name if terminal is AUTO else terminal
        workspace = "W-" + name if workspace is AUTO else workspace
        parts = ["seat", "name=" + name, "from=" + (from_ or name), "session=" + name]
        if workspace:
            parts.append("workspace=" + workspace)
        if terminal:
            parts.append("terminal=" + terminal)
        if worktree:
            parts.append("worktree=" + wt)
        if dispatched is not None:
            parts.append("dispatched=" + iso(self.now - dispatched))
        if extra:
            parts.append(extra)
        self.roster_lines.append(" ".join(parts))
        self.write_roster()
        if report is not None:
            self.report(from_ or name, report)
        return {"name": name, "terminal": terminal, "worktree": wt, "workspace": workspace}

    def row(self, text):
        self.roster_lines.append(text)
        self.write_roster()

    def write_roster(self):
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("\n".join(self.roster_lines) + "\n")

    def pr(self, number, seat="a", ready="no", repo=fx.REPO):
        self.row("pr number=%d repo=%s seat=%s ready=%s" % (number, repo, seat, ready))

    def arm(self, number=1, head=fx.HEAD, repo=fx.REPO):
        prwatchstate.Store(os.path.join(self.records, "watch"), self.records, repo, number).arm(
            head, [], 0, [], self.now)

    def report(self, from_, ago, where=""):
        self.report_seq += 1
        directory = os.path.join(self.records, "inbox", where) if where else os.path.join(self.records, "inbox")
        os.makedirs(directory, exist_ok=True)
        name = "%s-%s-%d-%08x.md" % (from_, inbox.format_stamp(self.now - ago), 100 + self.report_seq, self.report_seq)
        with open(os.path.join(directory, name), "w") as fh:
            fh.write("x\n")
        return name

    # ---- session state files
    def state(self, sid, **kw):
        self.specs[sid] = kw
        self.write_state(sid, kw)

    def write_state(self, sid, kw):
        kw = dict(kw)
        now = self.now
        event = kw.pop("event", "stop")
        at = kw.pop("at", 100)
        default_turn = "open" if event == "prompt" else "closed"
        turn = kw.pop("turn", default_turn)
        d = {"v": 1, "session": sid, "event": event, "at": iso(now - at), "turn": turn}
        turn_at = kw.pop("turn_at", at if event in ("prompt", "stop", "stop-failure", "end") else None)
        if turn_at is not None:
            d["turn_at"] = iso(now - turn_at)
        prompt_at = kw.pop("prompt_at", None)
        if prompt_at is not None:
            d["prompt_at"] = iso(now - prompt_at)
        terminal = kw.pop("terminal", "T-a")
        if terminal:
            d["terminal"] = terminal
        before = kw.pop("before", None)
        if before:
            d["terminals_before"] = [{"id": i, "until": iso(now - u)} for i, u in before]
        proc = kw.pop("proc", "alive")
        if proc != "none":
            d["pid"] = self.pids.setdefault(sid, self._alloc())
            d["pid_start"] = START
        self.proc_kind = getattr(self, "proc_kind", {})
        self.proc_kind[sid] = proc
        scratch = kw.pop("scratchpad", True)
        if scratch is not None:
            d["marker"] = {"scratchpad": scratch, "entrypoint": "cli"}
        for key, field in (("bg", "background_tasks"), ("crons", "session_crons")):
            value = kw.pop(key, None)
            if value is not None:
                d[field] = value
        for key in ("error", "reason", "last", "cwd"):
            value = kw.pop(key, None)
            if value is not None:
                d[key] = value
        tr = kw.pop("transcript", None)
        sub = kw.pop("sub", None)
        tr_missing = kw.pop("tr_missing", False)
        if tr is not None or tr_missing:
            path = os.path.join(self.tmp, "tr", sid + ".jsonl")
            d["transcript_path"] = path
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if not tr_missing:
                with open(path, "w") as fh:
                    fh.write("{}\n")
                os.utime(path, (now - tr, now - tr))
            if sub is not None:
                sdir = os.path.join(self.tmp, "tr", sid, "subagents")
                os.makedirs(sdir, exist_ok=True)
                spath = os.path.join(sdir, "agent-1.jsonl")
                with open(spath, "w") as fh:
                    fh.write("{}\n")
                os.utime(spath, (now - sub, now - sub))
        assert not kw, kw
        with open(os.path.join(self.data, "sessions", sid + ".json"), "w") as fh:
            json.dump(d, fh)

    def _alloc(self):
        self.next_pid += 1
        return self.next_pid

    def advance(self, secs):
        self.now += secs
        for sid, kw in self.specs.items():
            self.write_state(sid, kw)

    # ---- the process table
    def ps_rows(self):
        rows = []
        if not self.ps_no_own:
            rows.append({"pid": os.getpid(), "ppid": 1, "etime_s": 5, "argv": "python3 -I check-in.py", "cwd": None})
        for sid, pid in self.pids.items():
            kind = getattr(self, "proc_kind", {}).get(sid)
            if kind == "alive":
                rows.append({"pid": pid, "ppid": 1, "etime_s": 5 * 3600, "start": START, "cwd": None,
                             "argv": "/opt/bin/claude --permission-mode acceptEdits"})
            elif kind == "other-start":
                rows.append({"pid": pid, "ppid": 1, "etime_s": 9, "start": START2, "cwd": None,
                             "argv": "/opt/bin/claude --permission-mode acceptEdits"})
        return rows + self.extra_rows

    def child(self, sid, pid, argv, age, ppid=None, cwd=None, start=START):
        """A process under the seat of state `sid` (its `claude` pid unless `ppid` is given)."""
        self.extra_rows.append({"pid": pid, "ppid": ppid or self.pids[sid], "etime_s": age, "argv": argv, "cwd": cwd,
                                "start": start})

    def loose(self, pid, ppid, argv, age, cwd, start=START):
        self.extra_rows.append({"pid": pid, "ppid": ppid, "etime_s": age, "argv": argv, "cwd": cwd, "start": start})

    # ---- running it
    def run_check(self, full=True, long=60, idle=10, quiet=20):
        with mock.patch.dict(os.environ, {"ORCH_PR_WATCH_TEST_NOW": str(self.now)}):
            return checkin.run(self.records, self.data, self.now, full, long, idle, quiet, self.runner)

    def line(self, lines, name):
        found = [l for l in lines[1:] if l.startswith(name + " ") or l.startswith("! " + name + " ")]
        self.assertEqual(len(found), 1, "%r in %r" % (name, lines))
        return found[0]

    def basic(self, name="a", **state):
        """A seat and one idle state file on its terminal: unflagged by default."""
        info = self.seat(name)
        kw = {"terminal": info["terminal"], "worktree": info["worktree"]}
        kw.pop("worktree")
        kw.update(state)
        self.state("S-" + name, **kw)
        return info


# ----------------------------------------------------------------------------------------------------------------
class SaveLinkTests(unittest.TestCase):
    """`_save` writes `check-in/last.json` and `check-in/log` through an fd on the folder: a `check-in` that is a link,
    or a link at `log`, is one line back, and nothing is written where the link points."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.records = os.path.join(self.tmp, "rec")
        self.elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(self.records)
        os.makedirs(self.elsewhere)

    def save(self):
        return checkin._save(self.records, NOW, [], {}, ["one line"])

    def test_a_plain_folder_is_written(self):
        self.assertIsNone(self.save())
        folder = os.path.join(self.records, "check-in")
        self.assertEqual(sorted(os.listdir(folder)), ["last.json", "log"])
        for name in ("last.json", "log"):
            self.assertEqual(os.stat(os.path.join(folder, name)).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)

    def test_a_linked_check_in_folder_is_refused(self):
        os.symlink(self.elsewhere, os.path.join(self.records, "check-in"))
        error = self.save()
        self.assertTrue(error and error.startswith("check-in: could not save its state"), error)
        self.assertEqual(len(error.splitlines()), 1)
        self.assertEqual(os.listdir(self.elsewhere), [])

    def test_a_link_at_log_is_refused(self):
        target = os.path.join(self.elsewhere, "target")
        with open(target, "w") as fh:
            fh.write("untouched")
        os.makedirs(os.path.join(self.records, "check-in"), mode=0o700)
        os.symlink(target, os.path.join(self.records, "check-in", "log"))
        error = self.save()
        self.assertTrue(error and error.startswith("check-in: could not save its state"), error)
        with open(target) as fh:
            self.assertEqual(fh.read(), "untouched")


class SessionChoiceTests(World):
    def test_newest_interactive_file_wins_after_clear(self):
        self.seat("a")
        self.state("S-old", terminal="T-a", at=3000, last="old-last-line")
        self.state("S-new", terminal="T-a", at=100, last="new-last-line")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("new-last-line", line)
        self.assertNotIn("old-last-line", line)
        self.assertIn("idle 1m", line)

    def test_left_session_does_not_beat_holder(self):
        self.seat("a")
        self.state("S-old", terminal="T9", before=[("T-a", 500)], at=100, last="old-last")
        self.state("S-new", terminal="T-a", at=300, last="new-last")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("new-last", line)
        self.assertNotIn("moved", "\n".join(lines))
        self.assertNotIn("orch-roster", "\n".join(lines))

    def test_ended_holder_does_not_beat_moved_session(self):
        self.seat("a", dispatched=8 * 3600)
        self.state("S1", terminal="T-a", event="end", reason="exit", at=4 * 3600)
        self.state("S2", terminal="T9", before=[("T-a", 2 * 3600)], at=100, last="s2-last")
        lines, _ = self.run_check()
        text = "\n".join(lines)
        self.assertIn("s2-last", text)
        self.assertIn("moved T-a -> T9", text)
        self.assertIn("-> orch-roster set --dir %s a terminal=T9" % self.records, text)
        self.assertIn(("W-a", "T9"), self.liveness_calls)
        self.assertNotIn(("W-a", "T-a"), self.liveness_calls)
        self.assertNotIn("ended", text)

    def test_a_moved_terminal_is_named_as_stored(self):
        """The printed `orch-roster set` writes this id, and the row is matched against the stored one later."""
        self.seat("a")
        self.state("S1", terminal="T\u00ad9", before=[("T-a", 300)], at=100)
        text = "\n".join(self.run_check()[0])
        self.assertIn("a terminal='T\u00ad9'", text)
        self.assertIn("moved T-a -> T9", text)  # the shown text drops what a reader cannot see

    def test_dead_holder_ranks_left(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=1000, proc="gone", last="s1-last")
        self.state("S2", terminal="T9", before=[("T-a", 300)], at=100, last="s2-last")
        lines, _ = self.run_check()
        text = "\n".join(lines)
        self.assertIn("s2-last", text)
        self.assertNotIn("s1-last", text)
        self.assertIn("moved T-a -> T9", text)

    def test_only_ended_file_reads_ended(self):
        self.seat("a", dispatched=8 * 3600)
        self.state("S1", terminal="T-a", event="end", reason="exit", at=3 * 3600)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("ended exit 3h", line)
        self.assertNotIn("activity=working", line)
        self.assertNotIn("activity=idle", line)

    def test_cleared_then_exited_reads_ended(self):
        self.seat("a", dispatched=8 * 3600)
        self.state("S1", terminal="T-a", proc="gone", at=4 * 3600, last="stale-idle-line")
        self.state("S2", terminal="T-a", event="end", reason="exit", at=3600, proc="gone")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("ended exit 1h", line)
        self.assertNotIn("stale-idle-line", line)
        self.assertNotIn("activity=idle", line)

    def test_same_second_holders_tie_is_ambiguous(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=100)
        self.state("S2", terminal="T-a", at=100)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("activity=ambiguous(2)", line)

    def test_same_second_leavers_tie_is_ambiguous(self):
        self.seat("a")
        self.state("S1", terminal="T9", before=[("T-a", 300)], at=100)
        self.state("S2", terminal="T8", before=[("T-a", 300)], at=200)
        lines, _ = self.run_check()
        self.assertIn("activity=ambiguous(2)", self.line(lines, "a"))

    def test_headless_child_never_counts(self):
        """The marker inputs are the probed `has_scratchpad_dir` of the A1 (interactive) and B1 (headless) runs."""
        def first(case):
            with open(os.path.join(HOOK_FIX, case + ".json")) as fh:
                return json.load(fh)["events"][0]["has_scratchpad_dir"]
        self.assertTrue(first("A1"))
        self.assertFalse(first("B1"))
        self.seat("a")
        self.state("S-int", terminal="T-a", at=900, scratchpad=first("A1"), last="interactive-line")
        self.state("S-head", terminal="T-a", at=10, scratchpad=first("B1"), last="headless-line")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("interactive-line", line)
        self.assertNotIn("headless-line", line)

    def test_non_interactive_only_file_reads_unknown_and_flagged(self):
        self.seat("a")
        self.state("S-head", terminal="T-a", at=10, scratchpad=False)
        lines, code = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("activity=unknown", line)
        self.assertTrue(line.startswith("! "))
        self.assertIn("activity-unknown", flags_of(line))
        self.assertEqual(code, 1)

    def test_interactive_state_without_scratchpad_key_is_chosen(self):
        """Hook state written from a payload with no `scratchpad_dir` (interactive entrypoint) still names the seat."""
        self.seat("a")
        self.state("S1", terminal="T-a", at=100, scratchpad=None, last="unknown-line")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("unknown-line", line)
        self.assertNotIn("activity=unknown", line)

    def test_unknown_markers_ended_holder_yields_to_the_live_one(self):
        """With a terminal on the row, the rank separates the live holder from an ended earlier session, so an unknown
        marker (a Claude Code that sends no `scratchpad_dir`) does not make a cleared seat ambiguous."""
        self.seat("a")
        self.state("S1", terminal="T-a", at=300, event="end", reason="clear", proc="gone", scratchpad=None,
                   last="ended-line")
        self.state("S2", terminal="T-a", at=100, scratchpad=None, last="live-line")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("live-line", line)
        self.assertNotIn("ambiguous", line)

    def test_unknown_markers_two_live_holders_same_second_is_ambiguous(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=100, scratchpad=None)
        self.state("S2", terminal="T-a", at=100, scratchpad=None)
        lines, _ = self.run_check()
        self.assertIn("activity=ambiguous(2)", self.line(lines, "a"))

    def test_mixed_marker_with_a_terminal_is_ranked(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=200, scratchpad=True, last="true-line")
        self.state("S2", terminal="T-a", at=100, scratchpad=None, last="unknown-line")  # `at` is seconds ago
        lines, _ = self.run_check()
        self.assertIn("unknown-line", self.line(lines, "a"))
        self.state("S2", terminal="T-a", at=100, scratchpad=False)  # a headless child is skipped before ranking
        lines, _ = self.run_check()
        self.assertIn("true-line", self.line(lines, "a"))

    def test_unknown_marker_without_a_terminal_is_ambiguous(self):
        """Only a worktree match: nothing ranks holder against ended, so an unknown marker stays ambiguous."""
        info = self.seat("a", terminal=False)
        self.state("S1", terminal=None, cwd=info["worktree"], at=100, scratchpad=None)
        self.state("S2", terminal=None, cwd=info["worktree"], at=200, scratchpad=True)
        lines, _ = self.run_check()
        self.assertIn("activity=ambiguous(2)", self.line(lines, "a"))

    def test_a_broad_worktree_row_has_no_candidates(self):
        """A row `worktree=/` would make every live session a candidate, and `mark_seats` marks each candidate of an
        ambiguous row."""
        info = self.seat("a", terminal=False)
        sts = [{"session": "S1", "cwd": info["worktree"], "at": iso(self.now - 100), "turn": "closed"},
               {"session": "S2", "cwd": "/somewhere/else", "at": iso(self.now - 100), "turn": "closed"}]
        self.assertEqual(checkin.candidates(sts, {"name": "a", "worktree": "/"}), [])
        # control: the same states match a project worktree
        self.assertEqual([c["session"] for c in checkin.candidates(sts, {"name": "a", "worktree": info["worktree"]})],
                         ["S1"])
        marked = []
        with mock.patch.object(checkin.activation, "mark", lambda *a, **k: marked.append(a[1]) or None):
            checkin.mark_seats(self.data, sts, [{"name": "a", "worktree": "/"}], [(None, "ambiguous", 2)], self.now)
        self.assertEqual(marked, [])

    def test_no_terminal_cwd_fallback_two_files_ambiguous(self):
        info = self.seat("a", terminal=False)
        self.state("S1", terminal=None, cwd=info["worktree"] + "/sub", at=100)
        self.state("S2", terminal=None, cwd=info["worktree"], at=200)
        lines, _ = self.run_check()
        self.assertIn("activity=ambiguous(2)", self.line(lines, "a"))

    def test_no_terminal_cwd_fallback_single_file(self):
        info = self.seat("a", terminal=False)
        self.state("S1", terminal=None, cwd=info["worktree"] + "/sub", at=100, last="cwd-line")
        self.state("S2", terminal=None, cwd=info["worktree"] + "2", at=50, last="neighbour-line")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("cwd-line", line)
        self.assertNotIn("neighbour-line", line)

    def test_moved_terminal_reads_liveness_on_new_id(self):
        self.seat("a")
        self.state("S2", terminal="T9", before=[("T-a", 600)], at=100)
        lines, _ = self.run_check()
        self.assertEqual(self.liveness_calls, [("W-a", "T9")])
        text = "\n".join(lines)
        self.assertIn("  -> orch-roster set --dir %s a terminal=T9" % self.records, text)
        self.assertIn("moved", flags_of(self.line(lines, "a")))


class UnknownAndFirstTurnTests(World):
    def test_file_before_dispatch_is_unknown(self):
        self.seat("a", dispatched=3600)
        self.state("S1", terminal="T-a", at=2 * 3600)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("activity=unknown", line)
        self.assertTrue(line.startswith("! "))

    def test_unknown_within_grace_not_flagged(self):
        self.seat("a", dispatched=4 * MIN)
        lines, code = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("activity=unknown", line)
        self.assertFalse(line.startswith("! "), line)
        self.assertEqual(code, 0)
        self.now += 2 * MIN  # dispatched 6 minutes ago
        lines, code = self.run_check()
        self.assertTrue(self.line(lines, "a").startswith("! "))
        self.assertEqual(code, 1)

    def test_unknown_beside_alive_is_flagged(self):
        self.alive["default"] = "alive agent=idle"
        self.seat("a", dispatched=3600)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("session=alive agent=idle", line)
        self.assertTrue(line.startswith("! "))
        self.assertIn("activity-unknown", flags_of(line))

    def test_unknown_with_no_dispatched_has_no_grace(self):
        self.seat("a", dispatched=None)
        lines, _ = self.run_check()
        self.assertTrue(self.line(lines, "a").startswith("! "))

    def test_first_turn_before_roster_row_is_working(self):
        self.seat("a", dispatched=600)
        self.state("S1", terminal="T-a", event="prompt", at=599, turn="open", turn_at=599, transcript=5)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("activity=working", line)
        self.assertNotIn("unknown", line.replace("mode=unknown orchestrator=unknown", ""))

    def test_no_data_dir_exits_2(self):
        env = dict(os.environ)
        env.pop("CLAUDE_PLUGIN_DATA", None)
        proc = subprocess.run([sys.executable, CLI, "--dir", self.records], capture_output=True, text=True, env=env,
                              cwd=self.tmp, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr.count("\n"), 1)
        self.assertIn("pass --data-dir", proc.stderr)

    def test_a_dir_that_is_not_a_directory_exits_2_on_stderr(self):
        proc = subprocess.run([sys.executable, CLI, "--dir", os.path.join(self.tmp, "nope"), "--data-dir", self.data],
                              capture_output=True, text=True, cwd=self.tmp, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr.count("\n"), 1)
        self.assertIn("--dir is not a directory", proc.stderr)

    def test_line1_names_data_dir_and_count(self):
        self.basic("a")
        with open(os.path.join(self.data, "sessions", "bad.json"), "w") as fh:
            fh.write("{not json")
        lines, _ = self.run_check()
        self.assertTrue(lines[0].startswith("CHECK-IN 12:00Z data=%s files=1 unreadable=1 seats=1 " % self.data), lines[0])
        self.assertIn("log %s" % os.path.join(self.records, "check-in", "log"), lines[0])
        os.unlink(os.path.join(self.data, "sessions", "bad.json"))
        lines, _ = self.run_check()
        self.assertIn(" files=1 seats=1 ", lines[0])
        self.assertNotIn("unreadable", lines[0])


class OpenTurnTests(World):
    def test_open_turn_quiet_flags(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=40 * MIN, transcript=30 * MIN)
        lines, code = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("quiet=30m", line)
        self.assertTrue(line.startswith("! "))
        self.assertIn("quiet", flags_of(line))
        self.assertEqual(code, 1)

    def test_subagent_dir_mtime_counts(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=40 * MIN, transcript=30 * MIN, sub=60)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("quiet=1m", line)
        self.assertFalse(line.startswith("! "), line)

    def test_working_q_renders(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=600, transcript=600 - 130)  # transcript 130 s newer than `at`
        lines, _ = self.run_check()
        self.assertIn("working? quiet=", self.line(lines, "a"))

    def test_transcript_10s_after_stop_is_idle(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=600, transcript=590)  # a slow Stop hook
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("idle", line)
        self.assertNotIn("working?", line)

    def test_compact_after_stop_transcript_just_after_is_idle(self):
        self.seat("a")
        # a stop at -630, then SessionStart `compact` 30 s later: `at` moves, `turn_at` does not
        self.state("S1", terminal="T-a", event="compact", at=600, turn_at=630, transcript=600 - 0.1)
        lines, _ = self.run_check()
        self.assertNotIn("working?", self.line(lines, "a"))
        self.state("S1", terminal="T-a", event="resume", at=600, turn_at=630, transcript=600 - 0.1)
        lines, _ = self.run_check()
        self.assertNotIn("working?", self.line(lines, "a"))

    def test_start_only_file_working_uses_at(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="start", at=600, turn_at=None, transcript=600 - 130)
        lines, _ = self.run_check()
        self.assertIn("working? quiet=", self.line(lines, "a"))
        self.state("S1", terminal="T-a", event="start", at=600, turn_at=None, transcript=600 - 10)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertNotIn("working?", line)
        self.assertIn("idle", line)

    def test_working_q_quiet_flags(self):
        self.seat("a")
        self.state("S1", terminal="T-a", at=40 * MIN, transcript=30 * MIN)  # 10 minutes newer than `at`
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("working? quiet=30m", line)
        self.assertIn("quiet", flags_of(line))

    def test_working_q_quiet_counts_as_idle(self):
        self.seat("a", report=None)
        self.state("S1", terminal="T-a", at=40 * MIN, transcript=30 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertIn("idle-no-report", flags_of(self.line(lines, "a")))
        self.state("S1", terminal="T-a", at=40 * MIN, transcript=2 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertNotIn("idle-no-report", flags_of(self.line(lines, "a")))
        # timed from the transcript's mtime, not from `at`: quiet 25 m is past --quiet-minutes 20 but not --idle-minutes 28
        self.state("S1", terminal="T-a", at=40 * MIN, transcript=25 * MIN, bg=0, crons=0)
        lines, _ = self.run_check(idle=28)
        self.assertNotIn("idle-no-report", flags_of(self.line(lines, "a")))

    def test_open_turn_agent_idle_flags_only_when_transcript_quiet(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=10 * MIN, transcript=30)
        lines, _ = self.run_check()
        self.assertFalse(self.line(lines, "a").startswith("! "))
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=10 * MIN, transcript=3 * MIN)
        lines, _ = self.run_check()
        self.assertTrue(self.line(lines, "a").startswith("! "))

    def test_quiet_unknown_open_turn_flags(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=5 * MIN)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("quiet=unknown", line)
        self.assertFalse(line.startswith("! "), line)
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=25 * MIN)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("quiet=unknown", line)
        self.assertTrue(line.startswith("! "))

    def test_unreadable_transcript_is_quiet_unknown(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="prompt", turn="open", at=25 * MIN, tr_missing=True)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("quiet=unknown", line)
        self.assertTrue(line.startswith("! "))


class IdleNoReportTests(World):
    def test_idle_after_report_before_prompt_flags(self):
        self.seat("a", report=120 * MIN)
        self.state("S1", terminal="T-a", at=40 * MIN, turn_at=40 * MIN, prompt_at=60 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertIn("idle-no-report", flags_of(self.line(lines, "a")))

    def test_idle_flags_when_no_prompt_event_fired(self):
        self.seat("a", report=100 * MIN)
        self.state("S1", terminal="T-a", event="stop", at=30 * MIN, prompt_at=50 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertIn("idle-no-report", flags_of(self.line(lines, "a")))

    def test_idle_with_report_after_prompt_not_flagged(self):
        self.seat("a", report=20 * MIN)
        self.state("S1", terminal="T-a", at=40 * MIN, prompt_at=60 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertNotIn("idle-no-report", flags_of(self.line(lines, "a")))

    def test_idle_no_prompt_at_uses_dispatched(self):
        self.seat("a", report=100 * MIN, dispatched=90 * MIN)
        self.state("S1", terminal="T-a", at=40 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("idle-no-report", flags_of(line))
        self.assertIn("before-dispatch", line)
        self.report("a", 30 * MIN)
        lines, _ = self.run_check()
        self.assertNotIn("idle-no-report", flags_of(self.line(lines, "a")))

    def test_idle_no_report_flags_only_without_background(self):
        self.seat("a", report=None)
        self.state("S1", terminal="T-a", at=40 * MIN, prompt_at=60 * MIN, bg=1, crons=0)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertNotIn("idle-no-report", flags_of(line))
        self.assertIn("bg=1", line)
        self.state("S1", terminal="T-a", at=40 * MIN, prompt_at=60 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertIn("idle-no-report", flags_of(self.line(lines, "a")))

    def test_idle_within_idle_minutes_not_flagged(self):
        self.seat("a", report=None)
        self.state("S1", terminal="T-a", at=5 * MIN, prompt_at=60 * MIN, bg=0, crons=0)
        lines, _ = self.run_check()
        self.assertNotIn("idle-no-report", flags_of(self.line(lines, "a")))


class SeatWaitingTests(World):
    def wait(self, from_, session, ago, state="waiting"):
        seatwait.register(self.records, from_, session, "ask", now=self.now - ago)
        if state == "waiting":
            seatwait.move(self.records, from_, "waiting", now=self.now - ago)

    def test_a_waiting_seat_says_so_outside_the_key(self):
        self.basic("a")
        self.wait("a", "S-a", 5 * MIN)
        lines, code = self.run_check(full=False)
        line = self.line(lines, "a")
        self.assertIn(" partner=waiting 5m", line)
        self.assertNotIn("partner", " ".join(flags_of(line)))
        self.assertEqual(code, 0)  # a text field, not a flag
        self.advance(MIN)
        lines, _ = self.run_check(full=False)
        self.assertEqual(len(lines), 1, lines)  # the age moved, the key did not: a quiet run prints only its head

    def test_an_idle_entry_prints_nothing(self):
        self.basic("a")
        self.wait("a", "S-a", 5 * MIN, state="idle")
        self.assertNotIn("partner=", self.line(self.run_check()[0], "a"))

    def test_a_dead_session_moves_to_idle_and_a_cleared_one_stays(self):
        for name, sid, kw in (("a", "S-a", {"event": "end", "reason": "logout"}), ("b", "S-b", {"proc": "gone"}),
                              ("c", "S-c", {"event": "end", "reason": "clear"}), ("d", "S-d", {})):
            self.seat(name)
            self.state(sid, terminal="T-" + name, **kw)
            self.wait(name, sid, 5 * MIN)
        self.wait("e", "S-none", 5 * MIN)  # no live seat row: deleted
        self.seat("f")
        self.wait("f", "S-nostate", 5 * MIN)  # no state file: kept
        self.run_check()
        got = {e[0]: e[1] for e in seatwait.entries(self.records)}
        self.assertEqual(got, {"a": "idle", "b": "idle", "c": "waiting", "d": "waiting", "f": "waiting"})

    def test_a_broken_waiting_folder_never_changes_the_result(self):
        self.basic("a")
        os.makedirs(os.path.join(self.records, "waiting"))
        os.chmod(os.path.join(self.records, "waiting"), 0)
        self.addCleanup(os.chmod, os.path.join(self.records, "waiting"), 0o700)
        lines, code = self.run_check()
        self.assertEqual(code, 0, lines)
        self.assertNotIn("partner=", self.line(lines, "a"))


class PermissionModeTests(World):
    """The seat's last recorded permission mode against the orchestrator's: it reports, and an unread side is unknown."""

    def record(self, mode):
        return json.dumps({"type": "permission-mode", "permissionMode": mode, "sessionId": "x"})

    def transcript(self, sid, *lines):
        path = os.path.join(self.tmp, "tr", sid + ".jsonl")
        with open(path, "w") as fh:
            fh.write("".join(line + "\n" for line in lines))
        os.utime(path, (self.now - 100, self.now - 100))

    def pair(self, seat, own, **state):
        """One seat and its orchestrator, each with a transcript holding `seat` and `own` (lists of lines)."""
        self.basic("a", transcript=100, **state)
        self.state("S-orc", terminal="T-orc", transcript=100)
        self.transcript("S-a", *seat)
        self.transcript("S-orc", *own)
        address.set_state(self.records, address.new_token(), 0, "online", name="orc", session="S-orc")

    def read(self, full=True):
        lines, code = self.run_check(full=full)
        return self.line(lines, "a"), code

    def assert_unknown_seat(self):
        line, code = self.read()
        self.assertIn(" mode=unknown orchestrator=plan ", line)
        self.assertNotIn("mode-differs", line)
        self.assertEqual(code, 0, line)

    def test_a_mode_that_differs_is_flagged_with_both(self):
        self.pair([self.record("plan"), self.record("auto")], [self.record("bypassPermissions")])
        line, code = self.read()
        self.assertIn(" mode=auto orchestrator=bypassPermissions ", line)
        self.assertEqual(flags_of(line), {"mode-differs"})
        self.assertEqual(code, 1)

    def test_the_last_record_counts_and_the_same_mode_prints_nothing(self):
        self.pair([self.record("plan"), self.record("auto"), "{}"], [self.record("auto")])
        line, code = self.read()
        self.assertNotIn("mode", line)
        self.assertEqual(code, 0, line)

    def test_a_seat_with_no_record_is_unknown_and_never_flagged(self):
        self.pair(["{}"], [self.record("plan")])
        self.assert_unknown_seat()

    def test_a_missing_transcript_is_unknown(self):
        self.pair([], [self.record("plan")])
        os.unlink(os.path.join(self.tmp, "tr", "S-a.jsonl"))
        self.assert_unknown_seat()

    def test_an_orchestrator_that_cannot_be_read_is_unknown_and_never_flagged(self):
        self.pair([self.record("auto")], ["{}"])
        path = address.address_path(self.records)
        for case in ("no record", "no state file", "broken address", "no address"):
            with self.subTest(case):
                if case == "no state file":
                    os.unlink(os.path.join(self.data, "sessions", "S-orc.json"))
                elif case == "broken address":
                    with open(path, "w") as fh:
                        fh.write("orc\nnot a field\n")
                elif case == "no address":
                    os.unlink(path)
                line, code = self.read()
                self.assertIn(" mode=auto orchestrator=unknown ", line)
                self.assertEqual(code, 0, line)

    def test_text_that_quotes_a_record_never_counts(self):
        quoted = self.record("auto")
        self.pair([self.record("plan"),
                   json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": quoted}]}}),
                   json.dumps({"type": "user", "toolUseResult": json.loads(quoted)}), quoted[:-4], "[" * 200000 + quoted],
                  [self.record("plan")])
        line, code = self.read()
        self.assertNotIn("mode", line)
        self.assertEqual(code, 0, line)

    def test_a_record_before_the_first_tail_is_found_in_the_wider_one(self):
        self.pair([self.record("auto"), json.dumps({"pad": "x" * contextseam.TAIL_BYTES})], [self.record("plan")])
        line, code = self.read()
        self.assertIn(" mode=auto orchestrator=plan ", line)
        self.assertEqual(flags_of(line), {"mode-differs"})

    def test_a_record_before_the_wider_tail_is_unknown(self):
        self.pair([self.record("auto"), json.dumps({"pad": "x" * checkin.WIDE_TAIL_BYTES})], [self.record("plan")])
        self.assert_unknown_seat()

    def test_a_transcript_that_is_not_a_regular_file_is_unknown_and_never_opened(self):
        self.pair([], [self.record("plan")])
        path = os.path.join(self.tmp, "tr", "S-a.jsonl")
        os.unlink(path)
        os.mkfifo(path)  # an open of a FIFO with no writer blocks: the read must not reach it
        self.assert_unknown_seat()

    def test_a_value_that_is_not_one_short_word_is_unknown_and_never_printed(self):
        self.pair([], [self.record("plan")])
        for value in ("auto flags=none", "a" * 31, "auto\n", "", 7, None, ["auto"]):
            with self.subTest(value=value):
                self.transcript("S-a", self.record("plan"), self.record(value))
                self.assert_unknown_seat()

    def test_a_changed_mode_prints_again_and_a_change_on_both_sides_stays_quiet(self):
        self.pair([self.record("auto")], [self.record("auto")])
        self.run_check()
        self.transcript("S-a", self.record("plan"))
        self.transcript("S-orc", self.record("plan"))
        self.assertEqual(len(self.run_check(full=False)[0]), 1)
        self.transcript("S-a", self.record("auto"))
        self.assertIn(" mode=auto orchestrator=plan ", self.read(full=False)[0])
        self.assertEqual(len(self.run_check(full=False)[0]), 1)
        self.transcript("S-a", self.record("acceptEdits"))
        self.assertIn(" mode=acceptEdits orchestrator=plan ", self.read(full=False)[0])

    def test_an_ended_session_has_no_mode_to_compare(self):
        self.pair([self.record("auto")], [self.record("plan")], event="end", reason="logout")
        line, _ = self.read()
        self.assertNotIn("mode", line)
        self.assertEqual(flags_of(line) - {"ended"}, set())


class LivenessTests(World):
    def test_proc_alive_gone_unknown(self):
        self.seat("a")
        self.seat("b")
        self.seat("c")
        self.state("Sa", terminal="T-a")
        self.state("Sb", terminal="T-b", proc="other-start")
        self.state("Sc", terminal="T-c", proc="none")
        lines, _ = self.run_check()
        a, b, c = (self.line(lines, n) for n in "abc")
        self.assertIn("proc=alive", a)
        self.assertFalse(a.startswith("! "))
        self.assertIn("proc=gone", b)
        self.assertIn("proc-gone", flags_of(b))
        self.assertIn("proc=unknown no pid", c)

    def test_proc_start_uses_c_utc_env(self):
        self.basic("a")
        self.run_check()
        self.assertEqual(self.ps_env, {"LC_ALL": "C", "TZ": "UTC"})

    def test_failed_ps_is_proc_unknown_not_gone(self):
        self.basic("a")
        self.ps_fail = True
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("proc=unknown ps failed", line)
        self.assertNotIn("proc=gone", line)
        self.ps_fail = False
        self.ps_no_own = True
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("proc=unknown ps failed", line)
        self.assertNotIn("proc=gone", line)

    def test_proc_unknown_flags_unless_session_alive_agent(self):
        self.seat("a")
        self.state("S1", terminal="T-a", proc="none")  # proc=unknown through "no pid" (N2)
        self.alive["default"] = "alive-unshown terminal present, not exited (no pane shows it)"
        lines, _ = self.run_check()
        self.assertIn("proc-unknown", flags_of(self.line(lines, "a")))
        self.alive["default"] = FileNotFoundError("no such command")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("session=n/a", line)
        self.assertIn("proc-unknown", flags_of(line))
        self.alive["default"] = "alive agent=idle"
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("proc=unknown no pid", line)
        self.assertNotIn("proc-unknown", flags_of(line))
        self.assertFalse(line.startswith("! "))

    def test_session_unknown_unflagged_when_proc_alive(self):
        self.basic("a")
        self.alive["default"] = "unknown superset failed"
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("session=unknown superset failed", line)
        self.assertFalse(line.startswith("! "), line)

    def test_session_unknown_flags_when_proc_not_alive(self):
        self.seat("a")
        self.state("S1", terminal="T-a", proc="none")
        self.alive["default"] = "unknown superset failed"
        lines, _ = self.run_check()
        self.assertIn("session-unknown", flags_of(self.line(lines, "a")))

    def test_no_session_flags(self):
        self.basic("a")
        self.alive["default"] = "no-session terminal gone"
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("no-session", flags_of(line))
        self.assertIn("session=no-session terminal gone", line)

    def test_alive_unshown_never_flags(self):
        self.basic("a")
        self.alive["default"] = "alive-unshown terminal present, not exited (no pane shows it)"
        lines, code = self.run_check()
        self.assertFalse(self.line(lines, "a").startswith("! "))
        self.assertEqual(code, 0)

    def test_ended_flags(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="end", reason="exit", at=300)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("ended exit", line)
        self.assertIn("ended", flags_of(line))

    def test_grace_does_not_cover_proc_unknown_without_backend(self):
        """Pins the plan's flag 5 as written: the 5 min grace covers only `activity=unknown`. A seat dispatched a minute
        ago with no state file and no backend reads `proc=unknown no pid` beside `session=n/a`, and that is flagged."""
        self.seat("a", dispatched=60)
        self.alive["default"] = FileNotFoundError("no such command")
        lines, code = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("activity=unknown", line)
        self.assertNotIn("activity-unknown", flags_of(line))
        self.assertIn("proc-unknown", flags_of(line))
        self.assertEqual(code, 1)

    def test_internal_error_exits_2_not_1(self):
        """A crashed run must not read as exit 1 (flagged)."""
        import importlib.machinery, importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "orch-check-in")
        loader = importlib.machinery.SourceFileLoader("orch_check_in_under_test", path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        with mock.patch.object(mod.checkin, "run", side_effect=KeyError("x")):
            with mock.patch("builtins.print") as shown:
                code = mod.main(["--dir", self.tmp, "--data-dir", self.tmp])
        self.assertEqual(code, 2)
        self.assertIn("internal error", shown.call_args[0][0])

    def test_no_backend_is_na_and_unknown_activity_flags(self):
        self.seat("a", dispatched=3600)
        self.alive["default"] = FileNotFoundError("no such command")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("session=n/a", line)
        self.assertIn("activity-unknown", flags_of(line))
        self.seat("b", workspace=False, terminal="T-b", dispatched=3600)
        lines, _ = self.run_check()
        self.assertIn("session=n/a", self.line(lines, "b"))
        self.assertNotIn("W-b", [c[0] for c in self.liveness_calls])

    def test_liveness_timeout_prints_unknown_timeout(self):
        self.basic("a")
        self.alive["default"] = subprocess.TimeoutExpired("orch-session-alive", 40)
        lines, _ = self.run_check()
        self.assertIn("session=unknown timeout", self.line(lines, "a"))
        timeouts = [kw.get("timeout") for argv, kw in self.runner.calls if argv[0] == "orch-session-alive"]
        self.assertEqual(timeouts, [40])

    def test_local_unknown_flags(self):
        info = self.basic("a")
        shutil.rmtree(info["worktree"])
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("local=unknown", line)
        self.assertIn("local-unknown", flags_of(line))

    def test_unlistable_inbox_prints_report_unknown_and_flags(self):
        self.seat("a", report=None)
        self.state("S1", terminal="T-a")
        with open(os.path.join(self.records, "inbox"), "w") as fh:  # a file where the folder should be
            fh.write("x")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("report=unknown", line)
        self.assertIn("report-unknown", flags_of(line))


class ReportAndFailureTests(World):
    def test_report_matches_from_by_equality(self):
        self.seat("a", from_="pr-b", report=None)
        self.state("S1", terminal="T-a")
        self.report("pr-b-ui", 50)
        self.report("pr-b", 200, where="claimed/3")
        self.report("pr-b", 900, where="done")
        lines, _ = self.run_check()
        self.assertIn("report=3m", self.line(lines, "a"))
        self.seat("c", from_="pr-b-ui", report=None)
        self.state("S2", terminal="T-c")
        lines, _ = self.run_check()
        self.assertIn("report=50s", self.line(lines, "c"))

    def test_report_none(self):
        self.seat("a", report=None)
        self.state("S1", terminal="T-a")
        lines, _ = self.run_check()
        self.assertIn("report=none", self.line(lines, "a"))

    def test_failed_flags(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="stop-failure", error="rate_limit", at=180)
        lines, code = self.run_check()
        line = self.line(lines, "a")
        self.assertIn('failed:"rate_limit" 3m', line)
        self.assertIn("failed", flags_of(line))
        self.assertEqual(code, 1)

    def test_detached_head_flags(self):
        info = self.basic("a")
        lines, _ = self.run_check()
        self.assertIn("local=abc1234", self.line(lines, "a"))
        self.git[info["worktree"]] = {"detached": True}
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("local=abc1234 detached", line)
        self.assertIn("local-detached", flags_of(line))


class RunningTests(World):
    def seat_with_state(self):
        self.seat("a")
        self.state("S1", terminal="T-a")
        return self.pids["S1"]

    def test_mcp_children_never_flag(self):
        self.seat_with_state()
        self.child("S1", 2001, "node /opt/bin/pnpm dlx @example/mcp-one", 5 * 3600)
        self.child("S1", 2002, "node /w/cfg/dlx/aa11/server.js", 5 * 3600, ppid=2001)
        self.child("S1", 2003, "mcp-one serve", 5 * 3600, ppid=2002)
        lines, code = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("running=none", line)
        self.assertFalse(line.startswith("! "), line)
        self.assertEqual(code, 0)

    def test_long_tool_call_flags(self):
        self.seat_with_state()
        self.child("S1", 2001, WRAP % "while true; do sleep 60; done", 2 * 3600)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn('running=2h "while true; do sleep 60; done"', line)
        self.assertIn("long-tool", flags_of(line))

    def test_short_tool_call_not_flagged(self):
        self.seat_with_state()
        self.child("S1", 2001, WRAP % "git status", 20)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn('running=20s "git status"', line)
        self.assertFalse(line.startswith("! "))

    def test_tool_call_with_cwd_outside_tree_flags_when_long(self):
        self.seat_with_state()
        self.child("S1", 2001, WRAP % "make all", 90 * MIN, cwd="/elsewhere/else")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn('"make all"', line)
        self.assertIn("long-tool", flags_of(line))

    def test_detached_daemon_flags_once_across_runs(self):
        info = self.seat("a")
        self.state("S1", terminal="T-a")
        daemon = lambda pid, age, start=START: self.extra_rows.__setitem__(
            slice(None), [{"pid": pid, "ppid": 1, "etime_s": age, "argv": "node devserver.js",
                           "cwd": info["worktree"], "start": start}])
        daemon(400, 30 * MIN)
        lines, _ = self.run_check(full=True)
        line = self.line(lines, "a")
        self.assertFalse(line.startswith("! "), line)
        self.assertIn("devserver.js", line)
        self.advance(50 * MIN)
        daemon(400, 80 * MIN)
        lines, _ = self.run_check(full=True)
        line = self.line(lines, "a")
        self.assertIn("long-detached", flags_of(line))
        self.advance(MIN)
        daemon(400, 81 * MIN)
        lines, _ = self.run_check(full=True)
        line = self.line(lines, "a")
        self.assertIn("(listed)", line)
        self.assertFalse(line.startswith("! "), line)
        self.advance(MIN)
        daemon(401, 82 * MIN, start=START2)
        lines, _ = self.run_check(full=True)
        self.assertIn("long-detached", flags_of(self.line(lines, "a")))

    def test_detached_identity_kept_across_failed_snapshot(self):
        info = self.seat("a")
        self.state("S1", terminal="T-a")
        self.loose(400, 1, "node devserver.js", 80 * MIN, info["worktree"])
        lines, _ = self.run_check(full=True)
        self.assertIn("long-detached", flags_of(self.line(lines, "a")))
        self.ps_fail = True
        lines, _ = self.run_check(full=True)
        self.assertIn("running=unknown ps failed", self.line(lines, "a"))
        self.ps_fail = False
        lines, _ = self.run_check(full=True)
        line = self.line(lines, "a")
        self.assertNotIn("long-detached", flags_of(line))
        self.assertIn("(listed)", line)

    def test_detached_identity_dropped_when_process_leaves(self):
        info = self.seat("a")
        self.state("S1", terminal="T-a")
        self.loose(400, 1, "node devserver.js", 80 * MIN, info["worktree"])
        self.run_check(full=True)
        self.extra_rows = []
        self.run_check(full=True)  # gone, snapshot fine: identity forgotten
        self.loose(400, 1, "node devserver.js", 85 * MIN, info["worktree"])
        lines, _ = self.run_check(full=True)
        self.assertIn("long-detached", flags_of(self.line(lines, "a")))

    def test_detached_young_not_in_key(self):
        info = self.seat("a")
        self.state("S1", terminal="T-a")
        self.loose(400, 1, "node devserver.js", 10 * MIN, info["worktree"])
        lines, _ = self.run_check(full=False)
        self.assertEqual(len(lines), 2)
        self.extra_rows[0]["etime_s"] = 20 * MIN
        lines, _ = self.run_check(full=False)
        self.assertEqual(len(lines), 1, lines)

    def test_failed_ps_prints_running_unknown_flags(self):
        self.seat_with_state()
        self.alive["default"] = "alive agent=idle"
        self.ps_fail = True
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("running=unknown ps failed", line)
        self.assertNotIn("running=none", line)
        self.assertIn("running-unknown", flags_of(line))

    def test_no_pid_running_unclassified_no_flag(self):
        self.seat("a")
        self.state("S1", terminal="T-a", proc="none")
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("running=unclassified (no pid)", line)
        self.assertNotIn("running-unknown", flags_of(line))

    def test_lsof_failure_prints_running_unknown_and_flags(self):
        self.seat_with_state()
        self.lsof_fail = True
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertIn("running=unknown", line)
        self.assertNotIn("ps failed", line)
        self.assertIn("running-unknown", flags_of(line))

    def test_other_session_count_in_line_not_key(self):
        info = self.seat("a")
        self.state("S1", terminal="T-a")
        self.loose(600, 1, "/opt/bin/claude --model other", 3 * 3600, "/elsewhere")
        self.loose(601, 600, "node tool.js", 100, info["worktree"])
        lines, _ = self.run_check()
        self.assertIn("other=1", self.line(lines, "a"))
        self.loose(602, 600, "node tool2.js", 100, info["worktree"])
        lines, _ = self.run_check(full=True)
        self.assertIn("other=2", self.line(lines, "a"))
        lines, _ = self.run_check(full=False)
        self.assertEqual(len(lines), 1, lines)

    def test_watcher_shows_and_wrapped_watcher_counts_once(self):
        """Addendum 5 (1): a `<shell> -c` wrapper is never a watcher, its child watcher counts exactly once."""
        self.seat_with_state()
        self.child("S1", 2001, WRAP % "orch-pr-watch 7 --watch --head abc", 3 * MIN)
        self.child("S1", 2002, "python3 /opt/bin/orch-pr-watch 7 --watch --head abc", 3 * MIN, ppid=2001)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        self.assertEqual(line.count("watch="), 1, line)
        self.assertIn("watch=3m", line)
        self.assertIn('running=3m "orch-pr-watch 7 --watch --head abc"', line)  # the wrapper, a tool call
        self.assertNotIn("(+", line)


class DeltaTests(World):
    def run_check(self, full=False, **kw):
        return World.run_check(self, full=full, **kw)

    def three_seats(self):
        self.seat("a")
        self.seat("b")
        self.seat("w")
        self.state("Sa", terminal="T-a", prompt_at=3000, at=100)
        self.state("Sb", terminal="T-b", prompt_at=3000, at=200)
        self.state("Sw", terminal="T-w", event="prompt", turn="open", at=5 * MIN, transcript=10)
        self.alive[("W-w", "T-w")] = "alive agent=working"
        self.pr(1, seat="a")
        self.gh_core(contexts=[check_run("ok")])
        self.arm()

    def test_quiet_run_is_one_line(self):
        self.three_seats()
        self.child("Sw", 2001, WRAP % "ls one", 5)
        lines, code = self.run_check()
        self.assertGreater(len(lines), 1)
        self.assertEqual(code, 0, lines)
        self.advance(20 * MIN)
        self.extra_rows = []
        self.child("Sw", 2002, WRAP % "git log two", 7)
        lines, code = self.run_check()
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(code, 0)
        self.assertIn("flagged=0", lines[0])
        self.assertIn("calm=4", lines[0])

    def test_silent_watcher_across_clock_advance_is_quiet(self):
        self.seat("a")
        self.state("S1", terminal="T-a")
        self.pr(1, seat="a")
        self.gh_core(contexts=[check_run("ok")])
        self.arm()
        store = prwatchstate.Store(os.path.join(self.records, "watch"), self.records, fx.REPO, 1)
        store.watch_started(os.getpid(), fx.HEAD, self.now - 3600, self.now - 1800)  # next_due long past: silent
        lines, code = self.run_check()
        pr = [l for l in lines if "pr " + H + "1" in l][0]
        self.assertTrue(pr.startswith("! "))
        self.assertIn("watch=silent", pr)
        self.assertEqual(code, 1)
        self.advance(10 * MIN)
        lines, code = self.run_check()
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(code, 1)
        self.assertIn("still=1", lines[0])

    def test_key_change_prints(self):
        self.seat("a")
        self.seat("b")
        self.state("Sa", terminal="T-a")
        self.state("Sb", terminal="T-b")
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 3)
        self.report("a", 5)
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("a "))

    def test_long_tool_identity_in_key(self):
        self.seat("a")
        self.state("S1", terminal="T-a")
        self.child("S1", 2001, WRAP % "make slow", 2 * 3600)
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 2)
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 1)
        self.extra_rows = []
        self.child("S1", 2001, WRAP % "make other", 2 * 3600)
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 2)
        self.assertIn("make other", lines[1])

    def test_short_tool_not_in_key(self):
        self.seat("a")
        self.state("S1", terminal="T-a")
        self.child("S1", 2001, WRAP % "ls", 3)
        self.run_check()
        self.extra_rows = []
        self.child("S1", 2002, WRAP % "pwd", 4)
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 1)

    def test_still_flagged_counts(self):
        self.seat("a")
        self.state("S1", terminal="T-a", event="stop-failure", error="boom")
        lines, code = self.run_check()
        self.assertEqual(len(lines), 2)
        self.assertIn("flagged=1 new=1 still=0 calm=0", lines[0])
        lines, code = self.run_check()
        self.assertEqual(len(lines), 1)
        self.assertIn("flagged=1 new=0 still=1 calm=0", lines[0])
        self.assertEqual(code, 1)

    def test_full_prints_all(self):
        self.seat("a")
        self.seat("b")
        self.state("Sa", terminal="T-a")
        self.state("Sb", terminal="T-b")
        self.run_check()
        lines, _ = self.run_check()
        self.assertEqual(len(lines), 1)
        lines, _ = self.run_check(full=True)
        self.assertEqual(len(lines), 3)

    def test_log_rotates_past_its_cap(self):
        """The log keeps one older generation and starts again past the cap (it holds session text and argv)."""
        self.basic("a")
        self.run_check()
        log = os.path.join(self.records, "check-in", "log")
        with open(log, "a") as fh:
            fh.write("x" * (checkin.LOG_MAX_BYTES + 1))
        self.advance(60)
        self.run_check()
        self.assertTrue(os.path.exists(log + ".1"))
        self.assertLess(os.path.getsize(log), checkin.LOG_MAX_BYTES)

    def test_full_rewrites_last_json(self):
        self.basic("a")
        self.run_check()
        path = os.path.join(self.records, "check-in", "last.json")
        with open(path) as fh:
            first = json.load(fh)
        self.advance(300)
        self.run_check(full=True)
        with open(path) as fh:
            second = json.load(fh)
        self.assertEqual(first["at"], iso(NOW))
        self.assertEqual(second["at"], iso(NOW + 300))
        self.assertIn("a", second["rows"])
        log = os.path.join(self.records, "check-in", "log")
        with open(log) as fh:
            text = fh.read()
        self.assertEqual(text.count("CHECK-IN"), 0)
        self.assertGreaterEqual(text.count("idle 1m"), 2)
        self.assertEqual(os.listdir(os.path.join(self.records, "check-in")).count("last.json"), 1)

    def test_exit_codes(self):
        self.basic("a")
        self.assertEqual(self.run_check()[1], 0)
        self.state("S-a", terminal="T-a", event="stop-failure", error="x")
        self.assertEqual(self.run_check()[1], 1)


class PrTests(World):
    def setUp(self):
        World.setUp(self)
        self.seat("a")
        self.state("S1", terminal="T-a")
        self.gh_core(contexts=[check_run("ok")])

    def pr_line(self, lines):
        found = [l for l in lines if l.startswith("pr #") or l.startswith("! pr #")]
        self.assertEqual(len(found), 1, lines)
        return found[0]

    def test_pr_ok_line(self):
        self.pr(1)
        self.arm()
        lines, code = self.run_check()
        line = self.pr_line(lines)
        self.assertTrue(line.startswith("pr " + H + "1 armed=aaaaaaa ok watch=unrecorded"), line)
        self.assertEqual(code, 0)

    def store1(self):
        return prwatchstate.Store(os.path.join(self.records, "watch"), self.records, fx.REPO, 1)

    def test_green_unreported_flags_a_settled_green_pr_with_no_watcher(self):
        self.pr(1)
        lines, code = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("green-unreported", flags_of(line))
        self.assertIn("[green-unreported]", line)
        self.assertEqual(code, 1)

    def test_green_unreported_not_when_armed_on_the_head(self):  # arming is the ready report
        self.pr(1)
        self.arm()
        self.assertNotIn("green-unreported", flags_of(self.pr_line(self.run_check()[0])))

    def test_green_unreported_not_when_armed_on_another_head(self):  # the head moved: the HEAD trigger flags it instead
        self.pr(1)
        self.arm(head=fx.OLD)
        line = self.pr_line(self.run_check()[0])
        self.assertNotIn("green-unreported", flags_of(line))
        self.assertIn("trigger", flags_of(line))

    def test_green_unreported_not_when_ready_or_pending_or_red(self):
        self.pr(1, ready="yes")
        self.assertNotIn("green-unreported", flags_of(self.pr_line(self.run_check()[0])))
        for contexts in ([check_run("req", required=True), check_run("acceptance", status="IN_PROGRESS", conclusion=None)],
                         [check_run("a", conclusion="FAILURE")], []):
            self.roster_lines = [l for l in self.roster_lines if not l.startswith("pr ")]
            self.pr(1)
            self.gh_core(contexts=contexts)
            self.assertNotIn("green-unreported", flags_of(self.pr_line(self.run_check()[0])), contexts)

    def test_green_unreported_not_while_a_watcher_of_any_mode_runs(self):
        self.pr(1)
        for mode in ("green", "review", "any"):
            self.store1().watch_started(os.getpid(), fx.HEAD, self.now - 60, self.now + 600, mode)
            self.assertNotIn("green-unreported", flags_of(self.pr_line(self.run_check()[0])), mode)

    def test_green_unreported_not_from_a_stale_read_after_a_failed_one(self):
        self.pr(1)
        self.run_check()  # a good read: the fields are stored
        script = fx.default_script()
        script["core"] = [{"_fail": {"rc": 1, "stdout": "", "stderr": "gh: boom"}}]
        self.set_gh(script)
        line = self.pr_line(self.run_check()[0])
        self.assertNotIn("green-unreported", flags_of(line))
        self.assertIn("pr-fail", flags_of(line))

    def test_ready_pr_is_unwatched_under_a_green_or_review_wait(self):
        self.pr(1, ready="yes")
        self.arm()
        self.store1().watch_started(os.getpid(), fx.HEAD, self.now - 60, self.now + 600, "green")
        self.assertIn("ready-unwatched", flags_of(self.pr_line(self.run_check()[0])))
        self.store1().watch_started(os.getpid(), fx.HEAD, self.now - 60, self.now + 600, "any")
        self.assertNotIn("ready-unwatched", flags_of(self.pr_line(self.run_check()[0])))

    def test_pr_unarmed_ready_flags(self):
        self.pr(1, ready="yes")
        lines, code = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("unarmed", line)
        self.assertTrue(line.startswith("! "))
        self.assertIn("ready-unwatched", flags_of(line))
        self.assertEqual(code, 1)
        gh = [argv for argv, _ in self.runner.calls if argv[0] == "gh"]
        self.assertEqual(len(gh), 1)
        self.assertEqual(gh[0][:2], ["gh", "api"])

    def test_pr_unarmed_gh_argv(self):
        self.pr(1, ready="yes")
        self.run_check()
        (argv, kw), = [call for call in self.runner.calls if call[0][0] == "gh"]
        # `gh api repos/<o>/<r>/...` goes to the configured host, never one the row's text names
        self.assertEqual(argv, ["gh", "api", "repos/%s/pulls/1" % fx.REPO, "--jq", ".head.sha"])
        self.assertEqual(kw["timeout"], 30)
        # the head read starts gh through orchlib.ghrun, like orch-pr-watch: no prompt, no colour
        env = kw.get("env") or {}
        self.assertEqual(env.get("GH_PROMPT_DISABLED"), "1")
        self.assertEqual(env.get("NO_COLOR"), "1")

    def test_a_planted_row_naming_another_host_sends_no_gh(self):
        """A roster row whose repo names another host (`git@h:o/r`, which `gh --repo` would aim at h) is a roster
        error: check-in says so and starts no gh. Control: the plain repo reads the head through gh."""
        self.pr(1, ready="yes", repo="git@h:x/r")
        lines, code = self.run_check()
        self.assertEqual(code, 2, lines)
        self.assertEqual([argv for argv, _ in self.runner.calls if argv[0] == "gh"], [])

    def test_pr_unarmed_gh_raising_prints_unknown(self):
        self.pr(1)
        for exc in (subprocess.TimeoutExpired("gh", 30), OSError()):
            with self.subTest(exc=type(exc).__name__):
                self.gh_raise = exc
                line = self.pr_line(self.run_check()[0])
                self.assertIn("pr " + H + "1 unknown gh failed", line)

    def test_pr_unarmed_head_read_under_forced_colour(self):
        """The parsed head is the plain value under GH_FORCE_TTY and CLICOLOR_FORCE: a real child prints the plain head
        whatever the environment, as gh does for a scalar `-q` read, and the call sets NO_COLOR itself."""
        fake = os.path.join(self.tmp, "headbin")
        os.makedirs(fake)
        with open(os.path.join(fake, "gh"), "w") as fh:
            fh.write("#!/bin/sh\nprintf '%%s\\n' %s\n" % fx.HEAD)
        os.chmod(os.path.join(fake, "gh"), 0o755)
        self.gh_real = fake
        self.pr(1)
        with mock.patch.dict(os.environ, {"GH_FORCE_TTY": "1", "CLICOLOR_FORCE": "1"}):
            self.run_check()
        argv = self.pr_calls[0]
        self.assertEqual(argv[argv.index("--head") + 1], fx.HEAD)

    def test_pr_trigger_flags(self):
        self.gh_core(contexts=[check_run("ok")], reviewDecision="CHANGES_REQUESTED")
        self.pr(1)
        self.arm()
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("REVIEW", line)
        self.assertIn("trigger", flags_of(line))

    # ---- a token that may not read check runs: the read is from Actions (`src=runs`)
    def runs_gh(self, count=2, **kw):
        self.set_gh(runs_script(lite=[core_lite(count, "SUCCESS" if count == 2 else "FAILURE")], **kw))

    def ready(self, value):
        self.roster_lines = [l for l in self.roster_lines if not l.startswith("pr ")]
        self.pr(1, ready=value)

    def test_check_in_src_runs_label_never_bangs(self):
        self.runs_gh()
        self.arm()
        for ready in ("no", "yes"):
            self.ready(ready)
            line = self.pr_line(self.run_check()[0])
            self.assertIn("[src=runs check runs not read", line)
            self.assertNotIn("bang", flags_of(line), ready)

    def test_check_in_incompleteness_flag_bangs_when_ready(self):
        self.runs_gh(count=3)
        self.arm()
        self.ready("no")
        line = self.pr_line(self.run_check()[0])
        self.assertIn("[src=runs/unseen=1", line)
        self.assertNotIn("bang", flags_of(line))
        self.ready("yes")
        self.assertIn("bang", flags_of(self.pr_line(self.run_check()[0])))

    def test_check_in_flag_change_changes_key(self):
        self.arm()
        row = {"number": "1", "repo": fx.REPO, "ready": "no"}
        keys = []
        for names in (["a"], ["a", "ext"]):
            self.runs_gh(rules=[ruleset(*[{"context": x, "integration_id": 99} for x in names])])
            keys.append(checkin.read_pr(self.records, row, self.now, self.runner)["key"]["b"])
        self.assertIn("src=runs/required-unseen=a", keys[0])
        self.assertIn("src=runs/required-unseen=a,ext", keys[1])
        self.assertNotEqual(keys[0], keys[1])

    def test_check_in_src_runs_unseen_is_not_green_unreported(self):
        self.pr(1)
        self.runs_gh()  # every context visible: a settled green is reported as one
        self.assertIn("green-unreported", flags_of(self.pr_line(self.run_check()[0])))
        for kw in ({"count": 3}, {"rules": [ruleset({"context": "ext", "integration_id": 99})]}):
            self.runs_gh(**kw)
            self.assertNotIn("green-unreported", flags_of(self.pr_line(self.run_check()[0])), kw)

    def test_pr_bang_line_flags(self):
        self.gh_core(contexts=None)  # `! checks=none`
        self.pr(1)
        self.arm()
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("checks=none", line)
        self.assertIn("bang", flags_of(line))

    def test_pr_baseline_none_flags_only_when_ready(self):
        self.gh_core(contexts=[check_run("slow", status="IN_PROGRESS", conclusion=None)])  # green would flag green-unreported
        self.pr(1, ready="no")
        lines, code = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("unarmed", line)
        self.assertIn("baseline=none", line)
        self.assertFalse(line.startswith("! "), line)
        self.assertEqual(code, 0)
        self.roster_lines[-1] = self.roster_lines[-1].replace("ready=no", "ready=yes")
        self.write_roster()
        lines, code = self.run_check()
        self.assertTrue(self.pr_line(lines).startswith("! "))
        self.assertIn("bang", flags_of(self.pr_line(lines)))

    def test_pr_baseline_other_head_flags(self):
        self.pr(1)
        self.arm(head=fx.OLD)
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("baseline=other-head", line)
        self.assertIn("armed=bbbbbbb", line)
        self.assertIn("HEAD", line)
        self.assertTrue(line.startswith("! "))

    def test_pr_timeout_prints_unknown(self):
        self.pr(1)
        self.arm()
        self.pr_mode = "timeout"
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("pr " + H + "1 unknown timeout", line)
        self.assertTrue(line.startswith("! "))
        self.assertIn("pr-unknown", flags_of(line))
        timeouts = [kw.get("timeout") for argv, kw in self.runner.calls if "orch-pr-watch" in " ".join(argv)]
        self.assertEqual(timeouts, [100])

    def test_pr_other_exit_prints_unknown(self):
        self.pr(1)
        self.arm()
        for code in (2, 3):
            self.pr_mode = (code, "something\n")
            lines, _ = self.run_check()
            self.assertIn("pr " + H + "1 unknown exit %d" % code, self.pr_line(lines))

    def test_pr_empty_stdout_prints_unknown(self):
        self.pr(1)
        self.arm()
        self.pr_mode = (0, "")
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("pr " + H + "1 unknown empty", line)
        self.assertIn("pr-unknown", flags_of(line))

    def test_pr_state_unreadable_prints_unknown(self):
        self.pr(1)
        folder = os.path.join(self.records, "watch", "example-org", "example-repo")
        os.makedirs(folder)
        with open(os.path.join(folder, "pr-1.json"), "w") as fh:
            fh.write("{not json")
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("pr " + H + "1 unknown state unreadable", line)
        self.assertTrue(line.startswith("! "))

    def test_pr_unarmed_gh_failure_prints_unknown(self):
        self.pr(1)
        self.gh_head = None
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("pr " + H + "1 unknown gh failed", line)
        self.assertTrue(line.startswith("! "))

    def test_pr_gh_fail_carried(self):
        script = fx.default_script()
        script["core"] = [{"_fail": {"rc": 1, "stderr": "boom"}}]
        self.set_gh(script)
        self.pr(1)
        self.arm()
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("GH-FAIL", line)
        self.assertTrue(line.startswith("! "))
        self.assertIn("pr-fail", flags_of(line))

    def test_pr_uses_state_home_tuple(self):
        self.pr(1)
        self.arm()
        with mock.patch.object(prwatchstate, "state_home", wraps=prwatchstate.state_home) as home, \
                mock.patch.object(prwatchstate, "Store", wraps=prwatchstate.Store) as store:
            lines, _ = self.run_check()
        args = home.call_args[0]
        self.assertEqual(args[:3], (self.records, None, None))
        self.assertTrue(args[4].endswith("orch-pr-watch") or args[4].endswith("checkin.py"), args[4])
        build = store.call_args_list[0][0]
        self.assertEqual(build, (os.path.join(self.records, "watch"), self.records, fx.REPO, 1))
        line = self.pr_line(lines)
        self.assertNotIn("head=", line)
        argv = self.pr_calls[0]
        self.assertEqual(argv[argv.index("--head") + 1], fx.HEAD)  # the armed head, from the baseline
        self.assertEqual(argv[argv.index("--reader") + 1], "check-in")
        self.assertEqual(argv[argv.index("--dir") + 1], self.records)
        self.assertEqual(argv[argv.index("--repo") + 1], fx.REPO)

    def test_pr_watch_view_arguments(self):
        self.pr(1)
        self.arm()
        store = prwatchstate.Store(os.path.join(self.records, "watch"), self.records, fx.REPO, 1)
        store.watch_started(os.getpid(), fx.HEAD, self.now - 60, self.now + 600)
        with mock.patch.object(prwatchstate, "watch_view", return_value=("running 1m", None)) as view:
            lines, _ = self.run_check()
        record = store.load()["watch"]
        view.assert_called_once_with(record, self.now, True)
        self.assertIn("watch=running 1m", self.pr_line(lines))

    def test_pr_read_writes_state_file(self):
        self.pr(1)
        self.arm()
        self.run_check()
        store = prwatchstate.Store(os.path.join(self.records, "watch"), self.records, fx.REPO, 1)
        self.assertIn("check-in", store.load()["readers"])
        self.assertTrue(os.path.exists(store.log_path))

    def test_check_in_holds_no_lock_during_child(self):
        self.pr(1)
        self.arm()
        self.run_check()
        self.assertTrue(self.lock_probe)
        self.assertTrue(all(self.lock_probe), self.lock_probe)

    def test_behind_never_flags(self):
        self.gh_core(contexts=[check_run("ok")], mergeStateStatus="BEHIND")
        self.pr(1)
        self.arm()
        lines, code = self.run_check()
        line = self.pr_line(lines)
        self.assertFalse(line.startswith("! "), line)
        self.assertEqual(code, 0)

    def test_retired_seat_pr_prints_under_it(self):
        self.row("retired name=old workspace=W-old terminal=T-old")
        self.pr(2, seat="old")
        self.arm(2)
        lines, _ = self.run_check()
        line = self.pr_line(lines)
        self.assertIn("pr " + H + "2", line)
        self.assertIn("seat=old", line)

    def test_pr_without_seat_prints_alone(self):
        self.row("pr number=3 repo=%s seat=- ready=no" % fx.REPO)
        self.arm(3)
        lines, _ = self.run_check()
        self.assertIn("pr " + H + "3 armed=aaaaaaa ok", self.pr_line(lines))

    def test_pr_number_text_is_int(self):
        self.pr(7)
        self.arm(7)
        lines, _ = self.run_check()
        self.assertIn("pr " + H + "7 ", self.pr_line(lines))


class ErrorAndTextTests(World):
    def test_bad_roster_exits_2(self):
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("sea name=x\n")
        lines, code = self.run_check()
        self.assertEqual(code, 2)
        self.assertIn("roster line 1", "\n".join(lines))

    def test_no_roster_file_exits_2_with_commands(self):
        lines, code = self.run_check()
        self.assertEqual(code, 2)
        text = "\n".join(lines)
        self.assertIn("orch-roster me --dir %s" % self.records, text)
        self.assertIn("orch-roster add --dir %s" % self.records, text)

    def test_cli_runs_end_to_end(self):
        self.basic("a")
        env = dict(os.environ)
        env["CLAUDE_PLUGIN_DATA"] = self.data
        proc = subprocess.run([sys.executable, CLI, "--dir", self.records, "--data-dir", self.data],
                              capture_output=True, text=True, env=env, cwd=self.tmp, timeout=120)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertTrue(proc.stdout.startswith("CHECK-IN "), proc.stdout)
        self.assertTrue(os.access(CLI, os.X_OK))

    def test_a_character_with_no_glyph_is_not_shown_in_last(self):
        """A state file an older version wrote may still hold one, so the line is cleaned when it is printed too."""
        self.seat("a")
        self.state("S1", terminal="T-a", last="all\u00ad\u061c\ufe0f\U000e0041 done")
        self.assertIn('last="all done"', self.line(self.run_check()[0], "a"))

    def test_a_hinted_terminal_id_is_the_one_stored(self):
        """It goes into a printed `terminal=` and is compared with the stored id later."""
        row = {"name": "a", "terminal": "T\u00ad1"}
        state = {"terminal": "T\u00ad1", "event": "stop", "at": iso(self.now)}
        self.assertEqual(checkin.terminals_of([state], row), ["T\u00ad1"])

    def test_sanitised_fields(self):
        self.seat("a")
        raw_last = "first \x1b[31mred\x1b[0m line " + "y" * 200 + "\nsecond"
        raw_error = "\x1b[31mbad\nerror " + "z" * 100
        self.state("S1", terminal="T-a", event="stop-failure", error=raw_error, last=raw_last, at=120)
        self.child("S1", 2001, WRAP % ("echo \x1b[31mred\x1b[0m " + "q" * 200), 90 * MIN)
        lines, _ = self.run_check()
        line = self.line(lines, "a")
        for l in lines:
            self.assertNotIn("\x1b", l)
            self.assertNotIn("\n", l)
        import re
        last = re.search(r'last="([^"]*)"', line).group(1)
        self.assertLessEqual(len(last), 80)
        self.assertTrue(last.endswith("…"))
        error = re.search(r'failed:"([^"]*)"', line).group(1)
        self.assertLessEqual(len(error), 30)
        argv = re.search(r'running=\S+ "([^"]*)"', line).group(1)
        self.assertLessEqual(len(argv), 60)
        self.assertTrue(argv.startswith("echo red"))


# ----------------------------------------------------------------------------------------------------------------
class MarkingTests(World):
    """`orch-check-in` marks the seat sessions it matches, flags the ones it cannot, and releases the watches of
    sessions its rows no longer claim."""

    def marked(self, sid):
        return activation.is_marked(self.data, sid)

    def origin(self, path=None, row="a", criterion="c4", ago=3600):
        return activation.Origin(path or os.path.realpath(self.records), row, criterion, self.now - ago)

    def state_path(self, sid):
        return os.path.join(self.data, "sessions", sid + ".json")

    def test_check_in_marks_each_matched_seat_session(self):
        self.basic("a")
        self.basic("b")
        lines, _ = self.run_check()
        self.assertTrue(self.marked("S-a") and self.marked("S-b"))
        self.assertNotIn("marker=no", "\n".join(lines))

    def test_check_in_does_not_mark_headless(self):
        info = self.seat("a")
        self.state("S-a", terminal=info["terminal"], scratchpad=False)
        lines, _ = self.run_check()
        self.assertFalse(self.marked("S-a"))
        self.assertIn("marker=no", self.line(lines, "a"))

    def two_worktree_states(self, second_event):
        info = self.seat("a", terminal="")
        self.state("S-live", terminal=None, cwd=info["worktree"], scratchpad=None)
        self.state("S-other", terminal=None, cwd=info["worktree"], scratchpad=None, event=second_event, at=500)

    def test_one_ended_and_one_live_session_marks_the_live_one(self):
        self.two_worktree_states("end")
        lines, _ = self.run_check()
        self.assertTrue(self.marked("S-live"))
        self.assertFalse(self.marked("S-other"))  # the ended one after a clear is not marked
        self.assertNotIn("ambiguous", self.line(lines, "a"))
        self.assertNotIn("marker=no", self.line(lines, "a"))

    def test_two_live_sessions_mark_nothing_and_a_plain_worktree_gets_no_terminal_hint(self):
        self.two_worktree_states("stop")
        lines, _ = self.run_check()
        self.assertFalse(self.marked("S-live") or self.marked("S-other"))
        self.assertIn("ambiguous(2)", self.line(lines, "a"))
        self.assertIn("marker=no", self.line(lines, "a"))
        text = "\n".join(lines)
        self.assertNotIn("terminal=<id>", text)
        self.assertIn("orch-mark", text)

    def test_two_live_sessions_with_terminals_get_the_terminal_hint(self):
        info = self.seat("a", terminal="")
        self.state("S-1", terminal="TT1", cwd=info["worktree"], scratchpad=None)
        self.state("S-2", terminal="TT2", cwd=info["worktree"], scratchpad=None)
        lines, _ = self.run_check()
        self.assertFalse(self.marked("S-1") or self.marked("S-2"))
        self.assertIn("terminal=<id> (one of: TT1, TT2)", "\n".join(lines))

    def test_a_folder_of_worktrees_row_has_no_candidates_and_marks_nothing(self):
        """A row naming a folder with no `.git` that holds two checkouts claims no state file."""
        folder = os.path.join(self.tmp, "folder")
        for name in ("one", "two"):
            os.makedirs(os.path.join(folder, name, ".git"))
        sts = [{"session": n, "cwd": os.path.join(folder, n), "at": iso(self.now - 100), "turn": "closed"}
               for n in ("one", "two")]
        row = {"name": "a", "worktree": folder}
        self.assertEqual(checkin.candidates(sts, row), [])
        os.makedirs(os.path.join(folder, ".git"))  # a checkout root still claims no checkout nested inside it
        self.assertEqual(checkin.candidates(sts, row), [])
        own = {"session": "own", "cwd": os.path.join(folder, "lib"), "at": iso(self.now - 100), "turn": "closed"}
        os.makedirs(own["cwd"])
        self.assertEqual([c["session"] for c in checkin.candidates(sts + [own], row)], ["own"])  # control

    def test_none_row_prints_marker_no(self):
        self.seat("a")
        lines, _ = self.run_check()
        self.assertIn("marker=no", self.line(lines, "a"))

    def test_mark_failure_prints_marker_no(self):
        self.basic("a")
        open(os.path.join(self.data, "active"), "w").close()  # a file where the directory must be
        lines, code = self.run_check()
        self.assertIn("marker=no", self.line(lines, "a"))
        self.assertIn(code, (0, 1))

    def test_release_failure_keeps_the_marks_made(self):
        self.basic("a")
        with mock.patch.object(checkin, "release_watches", side_effect=OSError("boom")):
            lines, code = self.run_check()
        self.assertNotIn("marker=no", self.line(lines, "a"))
        self.assertTrue(self.marked("S-a"))

    def test_watched_and_chosen_becomes_marked(self):
        self.basic("a")
        activation.watch(self.data, "S-a", [self.origin()])
        self.run_check()
        self.assertTrue(self.marked("S-a"))
        self.assertFalse(os.path.exists(os.path.join(self.data, "watch", "S-a")))

    def test_watch_with_other_origin_but_this_efforts_seat(self):
        self.basic("a")
        activation.watch(self.data, "S-a", [self.origin("/elsewhere/records")])
        self.run_check()
        self.assertTrue(self.marked("S-a"))
        self.assertFalse(os.path.exists(os.path.join(self.data, "watch", "S-a")))

    def stranger(self, sid="S-x"):
        self.seat("a")
        self.state(sid, terminal="T-other", at=50)

    def test_watched_unmatched_sole_origin_released_with_state(self):
        self.stranger()
        activation.watch(self.data, "S-x", [self.origin()])
        self.run_check()
        self.assertFalse(os.path.exists(os.path.join(self.data, "watch", "S-x")))
        self.assertFalse(os.path.exists(self.state_path("S-x")))
        self.assertFalse(self.marked("S-x"))

    def test_release_leaves_other_origin_and_state(self):
        self.stranger()
        activation.watch(self.data, "S-x", [self.origin(), self.origin("/elsewhere/records", "b")])
        self.run_check()
        left = [o.path for o in activation.watched(self.data, "S-x")]
        self.assertEqual(left, ["/elsewhere/records"])
        self.assertTrue(os.path.exists(self.state_path("S-x")))

    def test_drop_never_removes_state_of_marked_session(self):
        self.stranger()
        activation.watch(self.data, "S-x", [self.origin()])
        activation.mark(self.data, "S-x", self.now)  # `orch-mark` ran meanwhile
        self.run_check()
        self.assertTrue(os.path.exists(self.state_path("S-x")))

    def test_watched_still_launching_is_kept(self):
        self.seat("a", terminal="", dispatched=60)
        self.state("S-x", terminal="T-other", at=30)
        activation.watch(self.data, "S-x", [self.origin(ago=60)])
        self.run_check()
        self.assertEqual(len(activation.watched(self.data, "S-x")), 1)
        self.assertTrue(os.path.exists(self.state_path("S-x")))

    def test_c4_release_ignores_a_later_fresh_row(self):
        self.seat("a", terminal="", dispatched=30)  # a fresh row, but the entry was recorded 20 minutes ago
        self.state("S-x", terminal="T-other", at=50)
        activation.watch(self.data, "S-x", [self.origin(ago=1200)])
        self.run_check()
        self.assertFalse(os.path.exists(os.path.join(self.data, "watch", "S-x")))

    def test_other_efforts_watch_untouched(self):
        self.stranger()
        activation.watch(self.data, "S-x", [self.origin("/elsewhere/records", "z")])
        self.run_check()
        self.assertEqual([o.path for o in activation.watched(self.data, "S-x")], ["/elsewhere/records"])
        self.assertTrue(os.path.exists(self.state_path("S-x")))

    def test_seeded_seat_reads_working(self):
        info = self.seat("a")
        transcript = os.path.join(self.tmp, "tr", "S-a.jsonl")
        os.makedirs(os.path.dirname(transcript))
        with open(transcript, "w") as fh:
            fh.write("{}\n")
        os.utime(transcript, (self.now - 10, self.now - 10))
        me = os.getpid()
        ps = lambda env: "%d 1 %s claude\n%d %d %s python3 x\n" % (me, START, me + 1, me, START)
        self.assertIsNone(activation.seed(self.data, "S-a", self.tmp, {"SUPERSET_TERMINAL_ID": info["terminal"]},
                                          self.now, ps=ps, ppid=me + 1, transcript=transcript))
        self.pids["S-a"] = me
        self.proc_kind = {"S-a": "alive"}
        lines, _ = self.run_check()
        row = self.line(lines, "a")
        self.assertIn("activity=working", row)
        self.assertFalse({"idle-no-report", "activity-unknown", "proc-gone"} & flags_of(row), row)

    def test_check_in_prunes_markers_keeping_named(self):
        self.basic("a")
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg)
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.tmp)
        with open(os.path.join(self.records, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch\nstate: online\nepoch: 1\nsession: S-keep\nsince: 2026-12-03T00:00:00Z\n")
        old = self.now - activation.sessionstate.PRUNE_AFTER - 100
        for sid in ("S-keep", "S-old"):
            activation.mark(self.data, sid, old)
        with mock.patch.dict(os.environ, {"HOME": self.tmp, "CLAUDE_CONFIG_DIR": cfg}):
            self.run_check()
        self.assertTrue(self.marked("S-keep"))
        self.assertFalse(self.marked("S-old"))


# ----------------------------------------------------------------------------------------------------------------
class OwnDataDirTests(World):
    """`orch-check-in` removes state only in the plugin's own data dir: a `--data-dir` naming another folder is
    refused, and one taken as given (no own dir found) has nothing removed and moves no waiting entry."""

    def waiting(self, sid):
        self.state(sid, terminal="T-a", event="end", at=60)
        seatwait.register(self.records, "a", sid, "ask", self.now)
        seatwait.move(self.records, "a", "waiting", self.now)

    def check(self, own):
        with mock.patch.dict(os.environ, {"ORCH_PR_WATCH_TEST_NOW": str(self.now)}):
            return checkin.run(self.records, self.data, self.now, True, 60, 10, 20, self.runner, own=own)

    def test_a_data_dir_it_cannot_vouch_for_loses_nothing_and_moves_no_waiting_entry(self):
        self.seat("a")
        self.waiting("S-end")
        planted = statefix.plant(self.data, "S-end", self.now)
        self.state("S-x", terminal="T-other", at=50)  # unmarked, and no row claims it: its watch entry is releasable
        activation.watch(self.data, "S-x", [activation.Origin(os.path.realpath(self.records), "a", "c4",
                                                              self.now - 3600)])
        lines, _ = self.check(own=False)
        self.assertLessEqual(planted, statefix.tree(self.data))
        self.assertTrue(os.path.exists(os.path.join(self.data, "watch", "S-x")))
        self.assertEqual(seatwait.read(self.records, "a")[0], "waiting")
        self.assertEqual(lines[-1], checkin.NOT_OWN % self.data)
        lines, _ = self.check(own=True)  # control: the own dir is pruned and released, the ended seat's entry goes idle
        self.assertNotIn(checkin.NOT_OWN % self.data, lines)
        for rel in ("active/S-old", "held/S-old", "watch/S-old/", "watch/S-x/"):
            self.assertNotIn(rel, statefix.tree(self.data))
        self.assertEqual(seatwait.read(self.records, "a")[0], "idle")

    def cli(self, *args, own_env):
        env = dict(os.environ)
        env.pop("CLAUDE_PLUGIN_DATA", None)
        if own_env:
            env["CLAUDE_PLUGIN_DATA"] = own_env
        return subprocess.run([sys.executable, CLI, "--dir", self.records] + list(args), capture_output=True,
                              text=True, env=env, cwd=self.tmp, timeout=120)

    def test_cli_refuses_another_data_dir_and_removes_nothing_there(self):
        self.basic("a")
        own = os.path.join(self.tmp, "own")
        os.makedirs(own)
        planted = statefix.plant(self.data, "S-a", self.now)
        proc = self.cli("--data-dir", self.data, own_env=own)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr.count("\n"), 1, proc.stderr)
        self.assertIn("hooks' own data dir", proc.stderr)
        self.assertEqual(statefix.tree(self.data), planted)
        proc = self.cli("--data-dir", self.data, own_env=self.data)  # control: the own dir, named, is pruned
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertNotIn("active/S-old", statefix.tree(self.data))

    def test_cli_with_no_own_data_dir_removes_nothing_and_says_so(self):
        self.basic("a")
        planted = statefix.plant(self.data, "S-a", self.now)
        proc = self.cli("--data-dir", self.data, own_env=None)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertLessEqual(planted, statefix.tree(self.data))
        self.assertIn(checkin.NOT_OWN % self.data, proc.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()

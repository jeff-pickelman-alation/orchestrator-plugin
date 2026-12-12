"""Tests for the activation lib: the session marker, the watch, the prune and the seed."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import activation, banner, seatwait, sessionstate

SID = "11111111-2222-3333-4444-555555555555"
OTHER = "aaaaaaaa-2222-3333-4444-555555555555"
NOW = time.time()


def origin(path, row="seat-a", criterion="c4", dispatched=NOW):
    return activation.Origin(path, row, criterion, dispatched)


class ActivationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)

    def state(self, sid=SID, **fields):
        directory = sessionstate.sessions_dir(self.data)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        path = os.path.join(directory, sid + ".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(dict({"v": 1, "session": sid, "event": "start", "turn": "closed"}, **fields), fh)
        return path

    def age(self, path, seconds):
        os.utime(path, (NOW - seconds, NOW - seconds))


class MarkerTests(ActivationCase):
    def test_mark_creates_0600_file_named_by_session(self):
        self.assertIsNone(activation.mark(self.data, SID))
        path = activation.marker_path(self.data, SID)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        self.assertEqual(os.path.basename(path), SID)

    def test_bad_session_id_refused_with_reason(self):
        for bad in ("../x", "", "a" * 65, "abc_1", None):
            reason = activation.mark(self.data, bad)
            self.assertIsInstance(reason, str, bad)
            self.assertTrue(reason)
        self.assertFalse(os.path.exists(os.path.join(self.data, "active")))

    def test_unmark_and_is_marked(self):
        self.assertFalse(activation.is_marked(self.data, SID))
        activation.mark(self.data, SID)
        self.assertTrue(activation.is_marked(self.data, SID))
        self.assertTrue(activation.unmark(self.data, SID))
        self.assertFalse(activation.is_marked(self.data, SID))
        self.assertFalse(activation.unmark(self.data, SID))

    def test_mark_refreshes_mtime(self):
        activation.mark(self.data, SID)
        path = activation.marker_path(self.data, SID)
        self.age(path, 5000)
        activation.mark(self.data, SID, now=NOW)
        self.assertEqual(int(os.path.getmtime(path)), int(NOW))

    def test_touch_refreshes_marker_only(self):
        activation.mark(self.data, SID)
        path = activation.marker_path(self.data, SID)
        self.age(path, 5000)
        activation.touch(self.data, SID, now=NOW)
        self.assertEqual(int(os.path.getmtime(path)), int(NOW))

    def test_mark_on_unwritable_dir_returns_reason(self):
        open(os.path.join(self.data, "active"), "w").close()  # a file where the directory must be
        reason = activation.mark(self.data, SID)
        self.assertIsInstance(reason, str)
        self.assertTrue(reason)

    def test_mark_removes_watch(self):
        activation.watch(self.data, SID, [origin("/r/a"), origin("/r/b", "seat-b")])
        self.assertTrue(activation.watched(self.data, SID))
        activation.mark(self.data, SID)
        self.assertEqual(activation.watched(self.data, SID), [])
        self.assertFalse(os.path.exists(os.path.join(self.data, "watch", SID)))

    def test_prune_keeps_named_markers(self):
        activation.mark(self.data, SID)
        activation.mark(self.data, OTHER)
        for s in (SID, OTHER):
            self.age(activation.marker_path(self.data, s), sessionstate.PRUNE_AFTER + 10)
        activation.prune(self.data, NOW, {SID}, lambda o: "online")
        self.assertTrue(activation.is_marked(self.data, SID))
        self.assertFalse(activation.is_marked(self.data, OTHER))

    def test_prune_removes_only_old_markers(self):
        activation.mark(self.data, SID, now=NOW)
        activation.mark(self.data, OTHER)
        self.age(activation.marker_path(self.data, OTHER), sessionstate.PRUNE_AFTER + 10)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertTrue(activation.is_marked(self.data, SID))
        self.assertFalse(activation.is_marked(self.data, OTHER))

    def test_prune_removes_old_seam_files(self):
        seam = os.path.join(self.data, "seam")
        os.makedirs(seam)
        old, new = os.path.join(seam, "old.soft"), os.path.join(seam, "new.soft")
        for p in (old, new):
            open(p, "w").close()
        self.age(old, sessionstate.PRUNE_AFTER + 10)
        self.age(new, 10)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))

    def test_prune_removes_old_banner_flags(self):
        banner.arm(self.data, SID, "s")
        banner.arm(self.data, OTHER, "s")
        self.age(os.path.join(self.data, banner.DIR, OTHER), sessionstate.PRUNE_AFTER + 10)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertTrue(os.path.exists(os.path.join(self.data, banner.DIR, SID)))
        self.assertFalse(os.path.exists(os.path.join(self.data, banner.DIR, OTHER)))


class BroadWorktreeTests(ActivationCase):
    """A roster row whose worktree is `/` (or home, or the config dir) is text any session could write; it must not
    claim every session's cwd."""

    def ident(self, cwd):
        return activation.identity({}, {"cwd": cwd}, None)

    def test_a_broad_worktree_row_matches_no_session(self):
        for path in ("/", os.path.dirname(os.path.expanduser("~")), os.path.expanduser("~")):
            row = {"name": "s", "worktree": path}
            self.assertIsNone(activation._match(self.ident(self.tmp), row, NOW), path)

    def test_a_broad_row_hides_no_other_seat_of_the_effort(self):
        """Through `candidate` over a roster file on disk: the broad row is skipped, the good seat is still found."""
        records = os.path.join(self.tmp, "records")
        os.makedirs(records)
        project = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(project, ".git"))
        with open(os.path.join(records, "roster"), "w") as fh:
            fh.write("seat name=bad from=bad worktree=/\nseat name=good from=good worktree=%s\n" % project)
        found = activation.candidate(self.ident(project), [(records, "online")], NOW)
        self.assertEqual([(o.row, o.criterion) for o in found], [("good", "c3")])
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        self.assertEqual(activation.candidate(self.ident(elsewhere), [(records, "online")], NOW), [])

    def test_a_folder_of_worktrees_matches_no_session(self):
        """A folder with no `.git` that holds two checkouts is not a checkout root: a row naming it would claim every
        session below it."""
        folder = os.path.join(self.tmp, "worktrees")
        for name in ("one", "two"):
            os.makedirs(os.path.join(folder, name, ".git"))
        row = {"name": "s", "worktree": folder}
        for name in ("one", "two"):
            self.assertIsNone(activation._match(self.ident(os.path.join(folder, name)), row, NOW), name)
        records = os.path.join(self.tmp, "records")
        os.makedirs(records)
        with open(os.path.join(records, "roster"), "w") as fh:
            fh.write("seat name=s from=s worktree=%s\n" % folder)
        self.assertEqual(activation.candidate(self.ident(os.path.join(folder, "one")), [(records, "online")], NOW), [])

    def test_a_checkout_root_with_a_git_file_matches(self):
        """A linked worktree's `.git` is a file, not a directory."""
        root = os.path.join(self.tmp, "linked")
        os.makedirs(root)
        with open(os.path.join(root, ".git"), "w") as fh:
            fh.write("gitdir: /elsewhere\n")
        self.assertEqual(activation._match(self.ident(root), {"name": "s", "worktree": root}, NOW), ("c3", None))

    def test_control_a_project_worktree_still_matches_by_cwd(self):
        os.makedirs(os.path.join(self.tmp, ".git"), exist_ok=True)
        row = {"name": "s", "worktree": self.tmp}
        self.assertEqual(activation._match(self.ident(os.path.join(self.tmp, "sub")), row, NOW), ("c3", None))


class WatchTests(ActivationCase):
    def watch_dir(self, sid=SID):
        return os.path.join(self.data, "watch", sid)

    def test_watch_records_every_origin(self):
        activation.watch(self.data, SID, [origin("/r/a"), origin("/r/b", "seat-b", "c1")])
        got = activation.watched(self.data, SID)
        self.assertEqual(sorted(o.path for o in got), ["/r/a", "/r/b"])
        by = {o.path: o for o in got}
        self.assertEqual(by["/r/b"].criterion, "c1")
        self.assertEqual(by["/r/a"].dispatched, NOW)
        self.assertEqual(stat.S_IMODE(os.stat(self.watch_dir()).st_mode), 0o700)

    def test_release_last_origin_removes_dir_once(self):
        self.state()
        activation.watch(self.data, SID, [origin("/r/a"), origin("/r/b", "seat-b")])
        self.assertFalse(activation.release(self.data, SID, "/r/a"))
        self.assertTrue(os.path.isdir(self.watch_dir()))
        self.assertTrue(activation.release(self.data, SID, "/r/b"))
        self.assertFalse(os.path.exists(self.watch_dir()))
        self.assertFalse(activation.release(self.data, SID, "/r/b"))

    def test_release_last_removes_state_of_unmarked_session(self):
        path = self.state()
        activation.watch(self.data, SID, [origin("/r/a")])
        self.assertTrue(activation.release(self.data, SID, "/r/a"))
        self.assertFalse(os.path.exists(path))

    def test_release_keeps_watch_without_state_file(self):
        activation.watch(self.data, SID, [origin("/r/a")])
        self.assertFalse(activation.release(self.data, SID, "/r/a"))
        self.assertEqual([o.path for o in activation.watched(self.data, SID)], ["/r/a"])

    def test_release_state_removal_rechecks_marker_under_lock(self):
        path = self.state()
        activation.watch(self.data, SID, [origin("/r/a")])
        real = os.rmdir

        def rmdir_then_mark(p):
            real(p)
            activation.mark(self.data, SID)  # the marker appears between the rmdir and the removal

        orig = os.rmdir
        os.rmdir = rmdir_then_mark
        try:
            self.assertTrue(activation.release(self.data, SID, "/r/a"))
        finally:
            os.rmdir = orig
        self.assertTrue(os.path.exists(path))

    def test_watch_dir_is_never_observable_partial(self):
        seen = []
        real = os.rename

        def spy(src, dst):
            seen.append(sorted(os.listdir(src)))
            return real(src, dst)

        os.rename = spy
        try:
            activation.watch(self.data, SID, [origin("/r/a"), origin("/r/b", "seat-b")])
        finally:
            os.rename = real
        self.assertEqual(len(seen[0]), 2)  # both entries exist before the directory appears under its name
        self.assertFalse([n for n in os.listdir(self.watch_dir()) if n.startswith(".")])

    def test_watch_adds_to_an_existing_directory_one_entry_at_a_time(self):
        activation.watch(self.data, SID, [origin("/r/a")])
        activation.watch(self.data, SID, [origin("/r/a"), origin("/r/b", "seat-b")])
        self.assertEqual(sorted(o.path for o in activation.watched(self.data, SID)), ["/r/a", "/r/b"])

    def test_stray_file_in_watch_dir_does_not_block_age_prune(self):
        activation.watch(self.data, SID, [origin("/r/a")])
        entry = os.path.join(self.watch_dir(), os.listdir(self.watch_dir())[0])
        stray = os.path.join(self.watch_dir(), "stray.tmp")
        open(stray, "w").close()
        self.age(entry, activation.WATCH_MAX_AGE + 10)
        os.utime(stray, (NOW, NOW))
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(self.watch_dir()))

    def test_watch_ages_out_while_session_in_use(self):
        self.state()
        activation.watch(self.data, SID, [origin("/r/a")])
        entry = os.path.join(self.watch_dir(), os.listdir(self.watch_dir())[0])
        self.age(entry, activation.WATCH_MAX_AGE + 10)
        activation.touch(self.data, SID, now=NOW)  # an event in use refreshes the marker only
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(self.watch_dir()))

    def test_prune_watch_by_age_and_origin(self):
        self.state()
        activation.watch(self.data, SID, [origin("/r/closed"), origin("/r/gone", "g"), origin("/r/live", "l"),
                                          origin("/r/unread", "u"), origin("/r/none", "n")])
        states = {"/r/closed": "closed", "/r/gone": "gone", "/r/live": "online", "/r/unread": "unreadable",
                  "/r/none": None}
        activation.prune(self.data, NOW, set(), states.get)
        self.assertEqual(sorted(o.path for o in activation.watched(self.data, SID)),
                         ["/r/live", "/r/none", "/r/unread"])
        self.assertTrue(os.path.exists(os.path.join(self.data, "sessions", SID + ".json")))

    def test_prune_last_entry_removal_acts_as_last_releaser(self):
        path = self.state()
        activation.watch(self.data, SID, [origin("/r/closed")])
        activation.prune(self.data, NOW, set(), lambda o: "closed")
        self.assertFalse(os.path.exists(self.watch_dir()))
        self.assertFalse(os.path.exists(path))  # P6: the unmarked session's record goes with its last origin

    def test_prune_last_entry_removal_keeps_state_of_marked_session(self):
        path = self.state()
        activation.watch(self.data, SID, [origin("/r/closed")])
        os.makedirs(os.path.join(self.data, "active"), exist_ok=True)
        open(os.path.join(self.data, "active", SID), "w").close()
        activation.prune(self.data, NOW, set(), lambda o: "closed")
        self.assertTrue(os.path.exists(path))

    def test_prune_removes_entryless_watch_dir_older_than_a_minute(self):
        old, new = self.watch_dir(), self.watch_dir(OTHER)
        os.makedirs(old)
        os.makedirs(new)
        self.age(old, 120)
        os.utime(new, (NOW - 10, NOW - 10))
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))

    def test_prune_removes_old_temp_watch_dirs(self):
        tmp = os.path.join(self.data, "watch", ".%s.tmp.1" % SID)
        os.makedirs(tmp)
        self.age(tmp, 120)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(tmp))


class SeedTests(ActivationCase):
    def ps(self, env):
        me = os.getpid()
        return "%d 1 Mon Jan  1 00:00:00 2024 claude\n%d %d Mon Jan  1 00:00:01 2024 python3 x\n" % (me, me + 1, me)

    def seed(self, **kw):
        kw.setdefault("ps", self.ps)
        kw.setdefault("ppid", os.getpid() + 1)
        return activation.seed(self.data, SID, self.tmp, {}, NOW, **kw)

    def load(self):
        with open(os.path.join(self.data, "sessions", SID + ".json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_seed_when_absent_opens_turn(self):
        self.assertIsNone(self.seed())
        st = self.load()
        self.assertEqual(st["turn"], "open")
        self.assertIn("pid", st)
        self.assertIn("prompt_at", st)

    def test_seed_when_no_pid(self):
        self.state(turn="closed")
        self.assertIsNone(self.seed())
        self.assertIn("pid", self.load())

    def test_seed_skips_state_with_pid(self):
        self.state(pid=77, pid_start="x", turn="closed")
        self.assertIsNone(self.seed())
        self.assertEqual(self.load()["pid"], 77)
        self.assertEqual(self.load()["turn"], "closed")

    def test_seed_keeps_an_open_turn(self):
        self.state(turn="open", prompt_at="2020-01-01T00:00:00Z", turn_at="2020-01-01T00:00:00Z")
        self.assertIsNone(self.seed())
        self.assertEqual(self.load()["prompt_at"], "2020-01-01T00:00:00Z")

    def test_seed_finds_transcript_by_glob(self):
        cfg = os.path.join(self.tmp, "cfg")
        for proj in ("p1",):
            os.makedirs(os.path.join(cfg, "projects", proj))
            open(os.path.join(cfg, "projects", proj, SID + ".jsonl"), "w").close()
        env = {"CLAUDE_CONFIG_DIR": cfg}
        activation.seed(self.data, SID, self.tmp, env, NOW, ps=self.ps, ppid=os.getpid() + 1)
        self.assertTrue(self.load()["transcript_path"].endswith(SID + ".jsonl"))
        shutil.rmtree(os.path.join(self.data, "sessions"))
        os.makedirs(os.path.join(cfg, "projects", "p2"))
        open(os.path.join(cfg, "projects", "p2", SID + ".jsonl"), "w").close()
        activation.seed(self.data, SID, self.tmp, env, NOW, ps=self.ps, ppid=os.getpid() + 1)
        self.assertNotIn("transcript_path", self.load())

    def test_seed_transcript_argument_wins(self):
        activation.seed(self.data, SID, self.tmp, {}, NOW, ps=self.ps, ppid=os.getpid() + 1, transcript="/t/x.jsonl")
        self.assertEqual(self.load()["transcript_path"], "/t/x.jsonl")


class OrchMarkTests(ActivationCase):
    BIN = os.path.join(PLUGIN, "bin", "orch-mark")

    def setUp(self):
        super().setUp()
        shim = os.path.join(self.tmp, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "ps"), "w") as fh:  # the test process stands in for `claude`
            fh.write("#!/bin/sh\necho '%d 1 Mon Jan  1 00:00:00 2024 claude'\n" % os.getpid())
        os.chmod(os.path.join(shim, "ps"), 0o755)
        self.shim = shim

    def run_mark(self, *args, env=None, expect=0):
        full = {"PATH": self.shim + os.pathsep + os.environ["PATH"], "HOME": self.tmp,
                "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}
        full.update(env or {})
        proc = subprocess.run([sys.executable, self.BIN] + list(args), capture_output=True, text=True, env=full,
                              timeout=30, cwd=self.tmp)
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def state(self):
        with open(os.path.join(self.data, "sessions", SID + ".json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_orch_mark_marks_env_session(self):
        proc = self.run_mark("--data-dir", self.data, env={"CLAUDE_CODE_SESSION_ID": SID})
        self.assertTrue(proc.stdout.startswith("marked: " + SID))
        self.assertTrue(activation.is_marked(self.data, SID))

    def test_orch_mark_never_arms_the_banner(self):
        # A seat marks itself with orch-mark; the banner is the orchestrator's alone (orch-boot arms it).
        self.run_mark("--data-dir", self.data, env={"CLAUDE_CODE_SESSION_ID": SID})
        self.assertTrue(activation.is_marked(self.data, SID))
        self.assertFalse(os.path.exists(os.path.join(self.data, banner.DIR)))

    def test_orch_mark_seeds_state_when_absent(self):
        proc = self.run_mark("--data-dir", self.data, "--session", SID)
        self.assertIn("seeded: sessions/%s.json" % SID, proc.stdout)
        st = self.state()
        self.assertEqual((st["pid"], st["turn"]), (os.getpid(), "open"))
        self.assertIn("prompt_at", st)

    def test_orch_mark_seeds_state_without_pid(self):
        sessionstate.record(self.data, {"hook_event_name": "Stop", "session_id": SID, "cwd": self.tmp}, {}, NOW)
        self.assertNotIn("pid", self.state())
        self.run_mark("--data-dir", self.data, "--session", SID)
        self.assertEqual(self.state()["pid"], os.getpid())

    def test_orch_mark_does_not_reseed_state_with_pid(self):
        self.state_file = self.state_with_pid()
        proc = self.run_mark("--data-dir", self.data, "--session", SID)
        self.assertNotIn("seeded", proc.stdout)
        self.assertEqual(self.state()["pid"], 77)

    def state_with_pid(self):
        sessionstate.safe_dir(sessionstate.sessions_dir(self.data))
        with open(os.path.join(self.data, "sessions", SID + ".json"), "w") as fh:
            json.dump({"v": 1, "session": SID, "event": "start", "turn": "closed", "pid": 77, "pid_start": "x"}, fh)

    def test_orch_mark_removes_watch(self):
        activation.watch(self.data, SID, [origin("/r/a"), origin("/r/b", "seat-b")])
        self.run_mark("--data-dir", self.data, "--session", SID)
        self.assertFalse(os.path.exists(os.path.join(self.data, "watch", SID)))

    def test_orch_mark_transcript_flag(self):
        self.run_mark("--data-dir", self.data, "--session", SID, "--transcript", "/t/x.jsonl")
        self.assertEqual(self.state()["transcript_path"], "/t/x.jsonl")

    def records(self, roster="seat name=slice-a from=seat-a\n", session="orch-sess"):
        rec = os.path.join(self.tmp, "orch-records", "effort")
        os.makedirs(rec)
        with open(os.path.join(rec, "ORCHESTRATOR"), "w") as fh:
            fh.write("orch-name\nstate: online\nsession: %s\n" % session)
        with open(os.path.join(rec, "roster"), "w") as fh:
            fh.write(roster)
        return rec

    def test_orch_mark_registers_a_seat(self):
        rec = self.records()
        proc = self.run_mark("--data-dir", self.data, "--session", SID, "--dir", rec, "--from", "seat-a",
                             "--every-turn")
        self.assertIn("marked: " + SID, proc.stdout)
        self.assertIn("registered: seat-a (every-turn)", proc.stdout)
        state, fields, _ = seatwait.read(rec, "seat-a")
        self.assertEqual((state, fields["session"], fields["mode"]), ("idle", SID, "every-turn"))

    def test_orch_mark_registration_refused_is_exit_3_after_the_mark(self):
        rec = self.records(session=SID)
        proc = self.run_mark("--data-dir", self.data, "--session", SID, "--dir", rec, "--from", "seat-a", expect=3)
        self.assertIn("marked: " + SID, proc.stdout)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("orchestrator's", proc.stderr)
        self.assertTrue(activation.is_marked(self.data, SID))
        self.assertIsNone(seatwait.read(rec, "seat-a"))

    def test_orch_mark_registration_flags_go_together(self):
        rec = self.records()
        for args in (("--dir", rec), ("--from", "seat-a"), ("--every-turn",), ("--remove", "--dir", rec, "--from",
                     "seat-a"), ("--dir", rec, "--from", "../x")):
            proc = self.run_mark("--data-dir", self.data, "--session", SID, *args, expect=2)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertEqual(seatwait.entries(rec), [])

    def test_orch_mark_remove(self):
        activation.mark(self.data, SID)
        self.assertEqual(self.run_mark("--remove", "--data-dir", self.data, "--session", SID).stdout.strip(),
                         "removed: " + SID)
        self.assertEqual(self.run_mark("--remove", "--data-dir", self.data, "--session", SID).stdout.strip(),
                         "not marked: " + SID)

    def test_orch_mark_status(self):
        out = lambda: self.run_mark("--status", "--data-dir", self.data, "--session", SID).stdout.strip()
        self.assertEqual(out(), "status: unmarked " + SID)
        activation.watch(self.data, SID, [origin("/r/a")])
        self.assertEqual(out(), "status: watched " + SID)
        activation.mark(self.data, SID)
        self.assertEqual(out(), "status: marked " + SID)

    def test_orch_mark_bad_session_exit_2(self):
        for bad in ("../x", "a_b", "a" * 65):
            proc = self.run_mark("--data-dir", self.data, "--session", bad, expect=2)
            self.assertEqual(len(proc.stderr.splitlines()), 1)
            self.assertNotIn("Traceback", proc.stderr)
        self.run_mark("--data-dir", self.data, expect=2)  # no session at all

    def test_orch_mark_refuses_another_sessions_id(self):
        """Inside a session, `--session` naming another one is exit 2 and writes nothing: a pre-allowed rule must
        not mark, unmark, register or read a session the command does not run in (no caller reads another session's
        status). Control: the same flags naming this session work."""
        rec = self.records()
        env = {"CLAUDE_CODE_SESSION_ID": "this-sess"}
        activation.mark(self.data, SID)
        for args in ((), ("--remove",), ("--dir", rec, "--from", "seat-a"), ("--status",)):
            proc = self.run_mark("--data-dir", self.data, "--session", SID, *args, env=env, expect=2)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
            self.assertIn("not this session", proc.stderr)
            self.assertEqual(proc.stdout, "", args)
        self.assertTrue(activation.is_marked(self.data, SID))
        self.assertFalse(activation.is_marked(self.data, "this-sess"))
        self.assertEqual(seatwait.entries(rec), [])
        # control: this session, by flag or by the variable
        self.run_mark("--data-dir", self.data, "--session", "this-sess", "--dir", rec, "--from", "seat-a", env=env)
        self.assertTrue(activation.is_marked(self.data, "this-sess"))
        self.assertEqual(self.run_mark("--status", "--data-dir", self.data, "--session", "this-sess",
                                       env=env).stdout.strip(), "status: marked this-sess")
        # outside a session the flag is the only source, so --status may still name any session
        self.assertEqual(self.run_mark("--status", "--data-dir", self.data, "--session", SID,
                                       env={"CLAUDE_CODE_SESSION_ID": ""}).stdout.strip(), "status: marked " + SID)

    def test_orch_mark_no_data_dir_exit_2(self):
        proc = self.run_mark("--session", SID, expect=2)
        self.assertIn("cannot find the plugin data dir; pass --data-dir <dir>", proc.stderr)


if __name__ == "__main__":
    unittest.main()

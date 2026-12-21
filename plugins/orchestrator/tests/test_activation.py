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

from orchlib import activation, banner, pointer, seatwait, sessionstate

import gitfix
import statefix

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

    def test_prune_removes_old_titled_records_and_keeps_new_ones(self):
        titled = os.path.join(self.data, "titled")
        os.makedirs(titled)
        old, new = os.path.join(titled, "old"), os.path.join(titled, "new")
        for p in (old, new):
            open(p, "w").close()
        self.age(old, sessionstate.PRUNE_AFTER + 10)
        self.age(new, 10)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))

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

    def test_hand_over_writes_the_hold_record_then_unmarks(self):
        activation.mark(self.data, SID)
        before = time.time()
        self.assertTrue(activation.hand_over(self.data, SID))
        self.assertFalse(activation.is_marked(self.data, SID))
        held = os.path.join(self.data, activation.HELD, SID)
        self.assertEqual(stat.S_IMODE(os.stat(held).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(held)).st_mode), 0o700)
        self.assertGreaterEqual(os.path.getmtime(held), before - 1)

    def test_hand_over_refreshes_an_old_record(self):
        activation.mark(self.data, SID)
        held = os.path.join(self.data, activation.HELD, SID)
        os.makedirs(os.path.dirname(held), mode=0o700)
        open(held, "w").close()  # left over beside the marker: the hold must start at this hand-over, not that one
        self.age(held, 3 * 3600)
        activation.hand_over(self.data, SID)
        self.assertGreater(os.path.getmtime(held), time.time() - 60)

    def test_mark_and_unmark_remove_the_hold_record(self):
        held = os.path.join(self.data, activation.HELD, SID)
        activation.mark(self.data, SID)
        activation.hand_over(self.data, SID)
        self.assertTrue(os.path.exists(held))
        self.assertIsNone(activation.mark(self.data, SID))  # marked wins
        self.assertFalse(os.path.exists(held))
        activation.hand_over(self.data, SID)
        self.assertTrue(activation.unmark(self.data, SID))  # the record alone counts as removed
        self.assertFalse(os.path.exists(held))
        self.assertFalse(activation.unmark(self.data, SID))

    def test_hand_over_of_an_unmarked_session_writes_nothing(self):
        self.assertFalse(activation.hand_over(self.data, SID))
        self.assertFalse(os.path.exists(os.path.join(self.data, activation.HELD)))
        for bad in ("../x", "", "a" * 65, None):
            self.assertFalse(activation.hand_over(self.data, bad), bad)
        self.assertFalse(os.path.exists(os.path.join(self.data, activation.HELD)))

    def test_hand_over_still_unmarks_when_the_record_cannot_be_written(self):
        activation.mark(self.data, SID)
        open(os.path.join(self.data, activation.HELD), "w").close()  # a file where the directory goes
        self.assertTrue(activation.hand_over(self.data, SID))
        self.assertFalse(activation.is_marked(self.data, SID))

    def test_hand_over_never_writes_through_a_symlinked_held_dir(self):
        activation.mark(self.data, SID)
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.data, activation.HELD))
        self.assertTrue(activation.hand_over(self.data, SID))
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertFalse(activation.is_marked(self.data, SID))

    def hold_record(self, sid=SID, seconds=60):
        held = os.path.join(self.data, activation.HELD, sid)
        os.makedirs(os.path.dirname(held), mode=0o700, exist_ok=True)
        open(held, "w").close()
        self.age(held, seconds)
        return held

    def soft(self, sid=SID):
        os.makedirs(os.path.join(self.data, activation.SEAM), exist_ok=True)
        open(os.path.join(self.data, activation.SEAM, activation.soft_name(sid)), "w").close()

    def test_held_live_is_a_regular_record_under_the_bound(self):
        bound = activation.HOLD_MINUTES * 60
        self.assertFalse(activation.held_live(self.data, SID, now=NOW))  # no record
        self.hold_record(seconds=bound - 60)
        self.assertTrue(activation.held_live(self.data, SID, now=NOW))
        self.hold_record(seconds=bound + 1)
        self.assertFalse(activation.held_live(self.data, SID, now=NOW))
        for bad in ("../x", "", "a" * 65, None):
            self.assertFalse(activation.held_live(self.data, bad, now=NOW), bad)

    def test_held_live_never_counts_a_symlink_or_a_directory(self):
        target = os.path.join(self.tmp, "fresh")
        open(target, "w").close()
        os.makedirs(os.path.join(self.data, activation.HELD), mode=0o700)
        os.symlink(target, os.path.join(self.data, activation.HELD, SID))
        self.assertFalse(activation.held_live(self.data, SID))
        os.makedirs(os.path.join(self.data, activation.HELD, OTHER))
        self.assertFalse(activation.held_live(self.data, OTHER))

    def test_under_hold_is_marked_or_a_live_record_with_its_soft_record(self):
        self.assertFalse(activation.under_hold(self.data, SID))
        self.hold_record()
        self.assertFalse(activation.under_hold(self.data, SID))  # never told while marked: no hold
        self.soft()
        self.assertTrue(activation.under_hold(self.data, SID))
        self.hold_record(seconds=activation.HOLD_MINUTES * 60 + 1)
        self.assertFalse(activation.under_hold(self.data, SID))  # past the bound
        activation.mark(self.data, OTHER)
        self.assertTrue(activation.under_hold(self.data, OTHER))  # marked: the notice claims the soft record
        self.assertFalse(activation.under_hold(self.data, "../x"))

    def test_prune_removes_old_hold_records(self):
        for sid in (SID, OTHER):
            activation.mark(self.data, sid)
            activation.hand_over(self.data, sid)
        self.age(os.path.join(self.data, activation.HELD, OTHER), sessionstate.PRUNE_AFTER + 10)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertTrue(os.path.exists(os.path.join(self.data, activation.HELD, SID)))
        self.assertFalse(os.path.exists(os.path.join(self.data, activation.HELD, OTHER)))

    def outside_victim(self, name="outside"):
        """A folder outside the data dir holding one old file, as a symlinked state folder would point at."""
        outside = os.path.join(self.tmp, name)
        os.makedirs(outside)
        victim = os.path.join(outside, OTHER)
        open(victim, "w").close()
        self.age(victim, sessionstate.PRUNE_AFTER + 10)
        return outside, victim

    def test_prune_never_ages_files_through_a_symlinked_state_folder(self):
        for name in (activation.ACTIVE, activation.SEAM, activation.HELD, banner.DIR, activation.CLAIM):
            with self.subTest(folder=name):
                outside, victim = self.outside_victim("outside-" + name)
                os.symlink(outside, os.path.join(self.data, name))
                activation.prune(self.data, NOW, set(), lambda o: "online")
                self.assertTrue(os.path.exists(victim), name)

    def test_prune_ages_regular_files_only_and_never_follows_a_link_entry(self):
        held = os.path.join(self.data, activation.HELD)
        os.makedirs(held)
        outside, victim = self.outside_victim()
        link = os.path.join(held, "linked")
        os.symlink(victim, link)
        old = os.path.join(held, OTHER)
        open(old, "w").close()
        self.age(old, sessionstate.PRUNE_AFTER + 10)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(old))  # control: an old regular file in a real folder still goes
        self.assertTrue(os.path.lexists(link))
        self.assertTrue(os.path.exists(victim))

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

    def test_a_checkout_nested_inside_the_rows_checkout_is_not_claimed(self):
        """A main checkout often holds other worktrees (`<repo>/.claude/worktrees/x`): a row naming the main checkout
        claims a session whose own checkout root it is, never one standing in a checkout nested inside it."""
        main = os.path.join(self.tmp, "main")
        os.makedirs(os.path.join(main, ".git"))
        nested = os.path.join(main, ".claude", "worktrees", "x")
        os.makedirs(os.path.join(nested, "src"))
        with open(os.path.join(nested, ".git"), "w") as fh:
            fh.write("gitdir: %s\n" % os.path.join(main, ".git", "worktrees", "x"))
        row = {"name": "s", "worktree": main}
        for cwd in (nested, os.path.join(nested, "src")):
            self.assertIsNone(activation._match(self.ident(cwd), row, NOW), cwd)
            self.assertIsNone(activation.binds(self.ident(cwd), row), cwd)
        os.makedirs(os.path.join(main, "lib"))
        self.assertEqual(activation._match(self.ident(os.path.join(main, "lib")), row, NOW), ("c3", None))  # control
        self.assertEqual(activation._match(self.ident(nested), {"name": "s", "worktree": nested}, NOW), ("c3", None))

    def test_a_submodule_inside_the_rows_checkout_is_still_claimed(self):
        """A submodule is part of its superproject's work: the climb passes its checkout, never a linked worktree's."""
        main = os.path.join(self.tmp, "main")
        os.makedirs(os.path.join(main, ".git", "modules", "sub"))
        sub = os.path.join(main, "vendor", "sub")
        os.makedirs(os.path.join(sub, "src"))
        with open(os.path.join(sub, ".git"), "w") as fh:
            fh.write("gitdir: ../../.git/modules/sub\n")
        row = {"name": "s", "worktree": main}
        for cwd in (sub, os.path.join(sub, "src")):
            self.assertEqual(activation._match(self.ident(cwd), row, NOW), ("c3", None), cwd)
            self.assertEqual(activation.binds(self.ident(cwd), row), "worktree", cwd)


class BranchAndBindingTests(gitfix.GitCase):
    """`branch_of` reads the checked-out branch from files (no git process in a hook); `binds` says how a row names a
    session, the one identity test shared by the launch-window claim and a seat's registration."""

    def test_branch_of_a_main_checkout_a_linked_worktree_and_a_subfolder(self):
        main = self.repo()
        gitfix.git(main, "worktree", "add", "-q", "-b", "feat/x", os.path.join(self.tmp, "wt"))
        os.makedirs(os.path.join(self.tmp, "wt", "sub"))
        self.assertEqual(activation.branch_of(main), "main")
        self.assertEqual(activation.branch_of(os.path.join(self.tmp, "wt")), "feat/x")
        self.assertEqual(activation.branch_of(os.path.join(self.tmp, "wt", "sub")), "feat/x")

    def test_branch_of_a_relative_gitdir(self):
        main = self.repo()
        gitfix.git(main, "worktree", "add", "-q", "-b", "rel", os.path.join(self.tmp, "wt"))
        dot = os.path.join(self.tmp, "wt", ".git")
        with open(dot) as fh:
            absolute = fh.read().split(":", 1)[1].strip()
        with open(dot, "w") as fh:
            fh.write("gitdir: %s\n" % os.path.relpath(absolute, os.path.join(self.tmp, "wt")))
        self.assertEqual(activation.branch_of(os.path.join(self.tmp, "wt")), "rel")

    def test_no_branch_for_a_detached_head_no_checkout_or_junk(self):
        main = self.repo()
        gitfix.git(main, "checkout", "-q", "--detach")
        self.assertIsNone(activation.branch_of(main))
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.assertIsNone(activation.branch_of(plain))
        junk = os.path.join(self.tmp, "junk")
        os.makedirs(junk)
        with open(os.path.join(junk, ".git"), "w") as fh:
            fh.write("not a gitdir line\n")
        self.assertIsNone(activation.branch_of(junk))
        self.assertIsNone(activation.branch_of(os.path.join(self.tmp, "missing")))
        self.assertIsNone(activation.branch_of(None))

    def ident(self, cwd=None, terminal=None, workspace=None):
        env = {}
        if terminal:
            env["SUPERSET_TERMINAL_ID"] = terminal
        if workspace:
            env["SUPERSET_WORKSPACE_ID"] = workspace
        return activation.identity(env, {"cwd": cwd} if cwd else {}, None)

    def test_binds_by_terminal_successor_workspace_worktree_and_branch(self):
        main = self.repo()
        row = {"name": "s", "terminal": "T1", "successor": "T2", "workspace": "W1", "branch": "main"}
        self.assertEqual(activation.binds(self.ident(terminal="T1"), row), "terminal")
        self.assertEqual(activation.binds(self.ident(terminal="T2"), row), "terminal")
        self.assertEqual(activation.binds(self.ident(terminal="T3", workspace="W1"), row), "workspace")
        self.assertEqual(activation.binds(self.ident(cwd=main), row), "branch")
        self.assertEqual(activation.binds(self.ident(cwd=main), {"name": "s", "worktree": main}), "worktree")
        self.assertIsNone(activation.binds(self.ident(terminal="T3", workspace="W2"), row))

    def test_a_successor_dash_names_no_terminal(self):
        self.assertIsNone(activation.binds(self.ident(terminal="-"), {"name": "s", "successor": "-"}))
        self.assertFalse(activation.bound({"name": "s", "from": "s", "successor": "-", "dispatched": "x"}))
        self.assertTrue(activation.bound({"name": "s", "branch": "b"}))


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

    def test_prune_never_walks_a_symlinked_watch_root(self):
        outside = os.path.join(self.tmp, "outside")
        stale = os.path.join(outside, SID)  # an old entry-less folder: in a real root it goes (the control below)
        os.makedirs(stale)
        self.age(stale, 120)
        os.symlink(outside, os.path.join(self.data, activation.WATCH))
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertTrue(os.path.exists(stale))
        os.unlink(os.path.join(self.data, activation.WATCH))
        os.makedirs(self.watch_dir())
        self.age(self.watch_dir(), 120)
        activation.prune(self.data, NOW, set(), lambda o: "online")
        self.assertFalse(os.path.exists(self.watch_dir()))

    def test_prune_never_removes_an_entry_through_a_symlinked_watch_folder(self):
        activation.watch(self.data, OTHER, [origin("/r/closed")])  # a real root, and the entry's real shape
        outside = os.path.join(self.tmp, "outside")
        shutil.copytree(self.watch_dir(OTHER), outside)
        entry = os.path.join(outside, os.listdir(outside)[0])
        os.symlink(outside, self.watch_dir())
        activation.prune(self.data, NOW, set(), lambda o: "closed")
        self.assertTrue(os.path.exists(entry))
        self.assertFalse(os.path.exists(self.watch_dir(OTHER)))  # control: the real folder's closed entry went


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


class OwnDataDirTests(ActivationCase):
    """A pre-allowed command that takes `--data-dir` removes state only in the plugin's own data dir
    (`pointer.own_data_dir`): a flag naming another folder is refused, and with no own dir found it is taken as given
    and the caller removes nothing there."""

    def setUp(self):
        super().setUp()
        self.other = os.path.join(self.tmp, "other")
        os.makedirs(self.other)
        self.env = {"CLAUDE_PLUGIN_DATA": self.data}
        self.script = os.path.join(PLUGIN, "bin", "orch-mark")  # a checkout: no install layout to derive from

    def test_the_own_dir_by_any_spelling_returns_the_found_path(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.data, link)
        for flag in (None, self.data, link, self.data + "/"):
            self.assertEqual(pointer.own_data_dir(flag, self.env, self.script), (self.data, True), flag)

    def test_another_folder_is_refused_when_the_own_dir_is_known(self):
        with self.assertRaises(ValueError) as caught:
            pointer.own_data_dir(self.other, self.env, self.script)
        self.assertIn("hooks' own data dir", str(caught.exception))

    def test_with_no_own_dir_the_flag_is_taken_as_given_and_not_vouched_for(self):
        self.assertEqual(pointer.own_data_dir(self.other, {}, self.script), (self.other, False))
        self.assertEqual(pointer.own_data_dir(None, {}, self.script), (None, False))

    def test_a_mark_that_cannot_vouch_for_its_folder_removes_nothing(self):
        planted = statefix.plant(self.other, SID, NOW)
        self.assertIsNone(activation.mark(self.other, SID, NOW, tidy=False))
        self.assertTrue(activation.is_marked(self.other, SID))
        self.assertLessEqual(planted, statefix.tree(self.other))
        activation.mark(self.other, SID, NOW)  # control: the own dir's mark removes the hold record and the watch
        self.assertFalse(os.path.exists(os.path.join(self.other, "held", SID)))
        self.assertFalse(os.path.exists(os.path.join(self.other, "watch", SID)))

    def test_a_seed_that_cannot_vouch_for_its_folder_prunes_no_old_state(self):
        planted = statefix.plant(self.other, SID, NOW)
        me = os.getpid()
        ps = lambda env: "%d 1 Mon Jan  1 00:00:00 2024 claude\n%d %d Mon Jan  1 00:00:01 2024 python3 x\n" % (
            me, me + 1, me)
        self.assertIsNone(activation.seed(self.other, SID, self.tmp, {}, NOW, ps=ps, ppid=me + 1, tidy=False))
        self.assertLessEqual(planted, statefix.tree(self.other))
        activation.seed(self.other, OTHER, self.tmp, {}, NOW, ps=ps, ppid=me + 1)  # control
        self.assertFalse(os.path.exists(os.path.join(self.other, "sessions", "old.json")))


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
        full["CLAUDE_PLUGIN_DATA"] = self.data  # the hooks' own data dir, which a checkout implies only by this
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

    def test_orch_mark_refuses_another_data_dir_and_removes_nothing_there(self):
        other = os.path.join(self.tmp, "other")
        planted = statefix.plant(other, SID, NOW)
        proc = self.run_mark("--data-dir", other, "--session", SID, expect=2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("hooks' own data dir", proc.stderr)
        self.assertEqual(statefix.tree(other), planted)  # nothing removed, nothing written
        self.run_mark("--data-dir", self.data, "--session", SID)  # control: the own dir, named, marks

    def test_orch_mark_with_no_own_data_dir_removes_nothing_in_the_flags_folder(self):
        other = os.path.join(self.tmp, "other")
        planted = statefix.plant(other, SID, NOW)
        proc = self.run_mark("--data-dir", other, "--session", SID, env={"CLAUDE_PLUGIN_DATA": ""})
        self.assertIn("marked: " + SID, proc.stdout)
        self.assertLessEqual(planted, statefix.tree(other))
        statefix.plant(self.data, SID, NOW)  # control: the own dir loses the hold record, the watch and old state
        self.run_mark("--session", SID)
        for rel in ("held/" + SID, "watch/" + SID, "sessions/old.json"):
            self.assertFalse(os.path.exists(os.path.join(self.data, rel)), rel)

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

    def test_orch_mark_registration_in_another_data_dir_is_bad_input(self):
        """A registration reads the holder's state where the hooks keep it: a `--data-dir` of the caller's choosing
        would hold none, and a running holder would read as ended."""
        rec = self.records()
        other = os.path.join(self.tmp, "other-data")
        os.makedirs(other)
        proc = self.run_mark("--data-dir", other, "--session", SID, "--dir", rec, "--from", "seat-a", expect=2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("hooks' own data dir", proc.stderr)
        self.assertIsNone(seatwait.read(rec, "seat-a"))
        self.assertFalse(activation.is_marked(other, SID))
        self.run_mark("--data-dir", self.data, "--session", SID, "--dir", rec, "--from", "seat-a")  # control

    def test_orch_mark_registration_with_no_derivable_data_dir_takes_the_flag_and_trusts_no_holder(self):
        """A plugin loaded in place has no cached-install layout and the Bash tool no $CLAUDE_PLUGIN_DATA: the
        registration takes `--data-dir` as given, and since a holder's state there cannot be trusted, a seat another
        session holds counts as running."""
        unset = {"CLAUDE_PLUGIN_DATA": ""}
        rec = self.records(roster="seat name=slice-a from=seat-a\nseat name=slice-b from=seat-b\n")
        self.run_mark("--data-dir", self.data, "--session", SID, "--dir", rec, "--from", "seat-a", env=unset)
        self.assertEqual(seatwait.read(rec, "seat-a")[1]["session"], SID)
        seatwait.register(rec, "seat-b", OTHER, "ask")  # no state for OTHER here: in the hooks' own dir, not live
        proc = self.run_mark("--data-dir", self.data, "--session", SID, "--dir", rec, "--from", "seat-b", env=unset,
                             expect=3)
        self.assertIn("still running", proc.stderr)
        self.assertEqual(seatwait.read(rec, "seat-b")[1]["session"], OTHER)
        self.run_mark("--data-dir", self.data, "--session", SID, "--dir", rec, "--from", "seat-b")  # control: trusted

    def test_orch_mark_registration_for_a_row_placed_elsewhere_is_exit_3(self):
        rec = self.records(roster="seat name=slice-a from=seat-a terminal=T1\n")
        proc = self.run_mark("--session", SID, "--dir", rec, "--from", "seat-a", expect=3,
                             env={"SUPERSET_TERMINAL_ID": "T9"})
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("none of them", proc.stderr)
        self.assertIsNone(seatwait.read(rec, "seat-a"))
        self.run_mark("--session", SID, "--dir", rec, "--from", "seat-a", env={"SUPERSET_TERMINAL_ID": "T1"})

    def test_orch_mark_registration_flags_go_together(self):
        rec = self.records()
        for args in (("--dir", rec), ("--from", "seat-a"), ("--every-turn",), ("--remove", "--dir", rec, "--from",
                     "seat-a"), ("--dir", rec, "--from", "../x")):
            proc = self.run_mark("--data-dir", self.data, "--session", SID, *args, expect=2)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertEqual(seatwait.entries(rec), [])

    UNMARK = os.path.join(PLUGIN, "bin", "orch-unmark")

    def run_unmark(self, *args, env=None, expect=0):
        full = {"PATH": os.environ["PATH"], "HOME": self.tmp, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}
        full.update(env or {})
        proc = subprocess.run([sys.executable, self.UNMARK] + list(args), capture_output=True, text=True, env=full,
                              timeout=30, cwd=self.tmp)
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def test_orch_unmark_removes_the_mark(self):
        activation.mark(self.data, SID)
        self.assertEqual(self.run_unmark("--data-dir", self.data, "--session", SID).stdout.strip(), "removed: " + SID)
        self.assertFalse(activation.is_marked(self.data, SID))
        self.assertEqual(self.run_unmark("--data-dir", self.data, "--session", SID).stdout.strip(),
                         "not marked: " + SID)

    def test_orch_unmark_refuses_another_data_dir(self):
        other = os.path.join(self.tmp, "other")
        activation.mark(other, SID)
        proc = self.run_unmark("--data-dir", other, "--session", SID, env={"CLAUDE_PLUGIN_DATA": self.data},
                               expect=2)
        self.assertIn("hooks' own data dir", proc.stderr)
        self.assertTrue(activation.is_marked(other, SID))

    def test_orch_mark_remove_is_bad_input_naming_orch_unmark(self):
        """The pre-allowed `orch-mark` never switches the hooks off, however the flag is spelled to the shell."""
        activation.mark(self.data, SID)
        proc = self.run_mark("--remove", "--data-dir", self.data, "--session", SID, expect=2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("orch-unmark", proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertTrue(activation.is_marked(self.data, SID))

    def test_orch_unmark_refuses_another_sessions_id(self):
        activation.mark(self.data, SID)
        proc = self.run_unmark("--data-dir", self.data, "--session", SID, env={"CLAUDE_CODE_SESSION_ID": "this-sess"},
                               expect=2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("not this session", proc.stderr)
        self.assertTrue(activation.is_marked(self.data, SID))
        self.run_unmark("--data-dir", self.data, expect=2)  # no session at all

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
        for args in ((), ("--dir", rec, "--from", "seat-a"), ("--status",)):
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
        proc = self.run_mark("--session", SID, env={"CLAUDE_PLUGIN_DATA": ""}, expect=2)
        self.assertIn("cannot find the plugin data dir; pass --data-dir <dir>", proc.stderr)


if __name__ == "__main__":
    unittest.main()

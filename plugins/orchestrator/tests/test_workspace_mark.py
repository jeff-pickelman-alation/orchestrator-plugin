"""Tests for orch-workspace-mark (the orchestrator-paradev plugin's `?` on the orchestrator's own sidebar row).

`superset` is a stub on PATH that logs every call, serves `workspaces list` from a JSON file and answers `workspaces
update` the way the real CLI does (the entry's new name as JSON). `orch-inbox` and `orch-questions` are the real core
commands. Nothing here touches a real workspace.
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
CORE_BIN = os.path.join(CORE, "bin")
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
MARK = os.environ.get("ORCH_WORKSPACE_MARK_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-workspace-mark")
HOOK = os.path.join(PARADEV, "hooks", "question_mark.py")
sys.path.insert(0, os.path.join(PARADEV, "lib"))
sys.path.insert(0, os.path.join(CORE, "lib"))

import workspacemark
from orchlib import address, seatreg, seatwait

SESSION = "sess-1"

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.environ["STUB_LOG"], "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    args = sys.argv[1:]
    mode = os.environ.get("STUB_MODE", "")
    if args[:2] == ["workspaces", "list"]:
        if mode == "list-fails":
            sys.stderr.write("error: not signed in\n")
            sys.exit(1)
        with open(os.environ["STUB_WORKSPACES"]) as fh:
            sys.stdout.write(fh.read())
        sys.exit(0)
    if args[:2] == ["workspaces", "update"]:
        if mode == "update-fails":
            sys.stderr.write("error: update refused\n")
            sys.exit(1)
        name = args[args.index("--name") + 1]
        if mode != "readback-mismatch":  # the list serves the new name from now on, as the real CLI does
            with open(os.environ["STUB_WORKSPACES"]) as fh:
                rows = json.load(fh)
            for row in rows:
                if row.get("id") == args[2]:
                    row["name"] = name
            with open(os.environ["STUB_WORKSPACES"], "w") as fh:
                json.dump(rows, fh)
        print(json.dumps({"id": args[2], "name": "stale" if mode == "readback-mismatch" else name}))
        sys.exit(0)
    sys.stderr.write("stub: unexpected call %r\n" % args)
    sys.exit(99)
''').lstrip()


class MarkCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "dom")
        os.makedirs(self.records)
        self.stubdir = os.path.join(self.tmp, "stub")
        os.makedirs(self.stubdir)
        stub = os.path.join(self.stubdir, "superset")
        with open(stub, "w") as fh:
            fh.write(STUB.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(stub, 0o755)
        self.log = os.path.join(self.tmp, "calls.jsonl")
        self.workspaces = os.path.join(self.tmp, "workspaces.json")
        self.wt = os.path.join(self.tmp, "wt")
        os.makedirs(self.wt)
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt}])
        self.inbox("address", "set", "--token", "tok", "--epoch", "0", "--state", "online", "--name", "orch-a")
        self.counter = 0

    def set_workspaces(self, entries):
        with open(self.workspaces, "w") as fh:
            json.dump(entries, fh)

    def set_name(self, name):
        self.set_workspaces([{"id": "ws1", "name": name, "worktreePath": self.wt}])

    def inbox(self, *args):
        n = 2 if args[0] == "address" else 1
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, "orch-inbox")] + list(args[:n])
                              + ["--dir", self.records] + list(args[n:]), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def ask(self, folder="open", n=1):
        d = os.path.join(self.records, "questions", folder)
        os.makedirs(d, exist_ok=True)
        for _ in range(n):
            self.counter += 1
            with open(os.path.join(d, "q-20261122T0000%02d.000001Z-1-%08x.json" % (self.counter, self.counter)),
                      "w") as fh:
                fh.write("{}")

    def env(self, **extra):
        env = dict(os.environ)
        for key in list(env):
            if key.startswith(("CLAUDE_PLUGIN_", "CLAUDE_CODE_SESSION_ID", "SUPERSET_", "STUB_", "ORCH_MARK_")):
                del env[key]
        env.update({
            "PATH": os.pathsep.join([self.stubdir, CORE_BIN] + [
                d for d in env.get("PATH", "").split(os.pathsep)
                if d and not os.path.exists(os.path.join(d, "superset"))]),
            "STUB_LOG": self.log, "STUB_WORKSPACES": self.workspaces, "HOME": self.tmp,
            "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"),
        })
        env.update(extra)
        return env

    def mark(self, *extra, token="tok", cwd=None, ws="ws1", **env):
        cmd = [sys.executable, MARK, "--dir", self.records]
        if token is not None:
            cmd += ["--token", token]
        cmd += list(extra)
        if ws is not None:
            env.setdefault("SUPERSET_WORKSPACE_ID", ws)
        return subprocess.run(cmd, capture_output=True, text=True, env=self.env(**env), cwd=cwd or self.wt,
                              timeout=60)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def updates(self):
        return [c for c in self.calls() if c[:2] == ["workspaces", "update"]]

    def assertRan(self, proc, code, out=None):
        self.assertEqual(proc.returncode, code, "stdout:%s\nstderr:%s" % (proc.stdout, proc.stderr))
        if out is not None:
            self.assertEqual(proc.stdout.strip(), out)


class MarkTests(MarkCase):
    def test_marks_when_questions_open(self):
        self.ask()
        proc = self.mark()
        self.assertRan(proc, 0, "marked: ? dom-orchestrator")
        self.assertEqual(self.updates(), [["workspaces", "update", "ws1", "--local", "--name",
                                           "? dom-orchestrator", "--json"]])
        self.assertNotIn("--tag", self.updates()[0])

    def test_marks_the_label_name(self):
        self.set_name("[orc] dom")
        self.ask()
        self.assertRan(self.mark(), 0, "marked: ? [orc] dom")
        self.assertEqual(self.updates()[-1][4:6], ["--name", "? [orc] dom"])
        self.assertEqual(len(self.updates()[-1]), 7)  # workspaces update <id> --local --name <n> --json

    def test_unmarks_the_label_name_and_leaves_the_unmarked_one(self):
        self.set_name("? [orc] dom")
        self.assertRan(self.mark(), 0, "unmarked: [orc] dom")
        self.assertEqual(self.updates()[-1][4:6], ["--name", "[orc] dom"])
        self.set_name("[orc] dom")
        self.assertRan(self.mark(), 0, "unchanged: [orc] dom")

    def test_a_legacy_name_is_marked_as_it_is_and_not_renamed(self):
        self.set_name("dom-orchestrator")
        self.ask()
        self.assertRan(self.mark(), 0, "marked: ? dom-orchestrator")
        self.assertEqual(self.updates()[-1][4:6], ["--name", "? dom-orchestrator"])

    def test_unmarks_when_none_open(self):
        self.set_name("? dom-orchestrator")
        proc = self.mark()
        self.assertRan(proc, 0, "unmarked: dom-orchestrator")
        self.assertEqual(self.updates()[0][4:6], ["--name", "dom-orchestrator"])

    def test_unchanged_when_already_marked(self):
        self.ask()
        self.set_name("? dom-orchestrator")
        self.assertRan(self.mark(), 0, "unchanged: ? dom-orchestrator")
        self.assertEqual(self.updates(), [])

    def test_unchanged_when_unmarked_and_none_open(self):
        self.assertRan(self.mark(), 0, "unchanged: dom-orchestrator")
        self.assertEqual(self.updates(), [])

    def test_answered_and_withdrawn_do_not_count(self):
        self.ask("answered")
        self.ask("withdrawn")
        self.ask("acted")
        self.set_name("? dom-orchestrator")
        self.assertRan(self.mark(), 0, "unmarked: dom-orchestrator")
        self.set_name("dom-orchestrator")
        self.assertRan(self.mark(), 0, "unchanged: dom-orchestrator")

    def test_an_open_question_marks_where_the_answered_one_did_not(self):  # control for the test above
        self.ask("answered")
        self.ask("open")
        self.assertRan(self.mark(), 0, "marked: ? dom-orchestrator")

    def test_unreadable_question_file_counts_as_open(self):
        d = os.path.join(self.records, "questions", "open")
        os.makedirs(d)
        with open(os.path.join(d, "q-20261122T000001.000001Z-1-00000001.json"), "w") as fh:
            fh.write("{not json")
        self.assertRan(self.mark(), 0, "marked: ? dom-orchestrator")

    def test_only_strips_the_exact_prefix(self):
        for name, want in (("?? x", "unchanged: ?? x"), ("?x", "unchanged: ?x"), ("?  x", "unmarked:  x"),
                           ("? ? x", "unmarked: ? x")):
            with self.subTest(name):
                self.set_name(name)
                self.assertRan(self.mark(), 0, want)
        self.assertEqual([u[5] for u in self.updates()], [" x", "? x"])

    def test_only_adds_one_prefix_to_a_name_that_is_not_the_usual_shape(self):
        self.ask()
        self.set_name("my own name")
        self.assertRan(self.mark(), 0, "marked: ? my own name")


class OptionShapedNameTests(MarkCase):
    def test_unmarking_to_a_name_that_starts_with_a_dash_is_refused_and_superset_is_not_called(self):
        self.set_name("? -x")
        proc = self.mark()
        self.assertRan(proc, 3)
        self.assertIn("starting with '-'", proc.stderr)
        self.assertEqual(self.updates(), [])
        self.set_name("? dom-orchestrator")  # control: the same row with an ordinary name unmarks
        self.assertRan(self.mark(), 0, "unmarked: dom-orchestrator")

    def test_marking_a_name_that_starts_with_a_dash_is_refused_so_it_is_never_stranded(self):
        self.ask()
        self.set_name("-x")
        proc = self.mark()
        self.assertRan(proc, 3)
        self.assertIn("not marked", proc.stderr)
        self.assertEqual(self.updates(), [])


class FindTests(MarkCase):
    def other(self, ws_id="ws2", name="seat-1", path=None):
        return {"id": ws_id, "name": name, "worktreePath": path or os.path.join(self.tmp, "seatwt")}

    def test_cwd_in_another_workspace_marks_only_the_env_workspace(self):
        seat = os.path.join(self.tmp, "seatwt")
        os.makedirs(seat)
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt}, self.other()])
        self.ask()
        self.assertRan(self.mark(cwd=seat), 0, "marked: ? dom-orchestrator")
        self.assertEqual([u[2] for u in self.updates()], ["ws1"])

    def roster(self, text):
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write(text)

    def bind_session(self, session=SESSION):
        """The policy's records root holds these records, and their address names `session` as the holder's."""
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg, exist_ok=True)
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        addr = address.read(self.records)
        address.set_state(self.records, "tok", addr["epoch"], "online", session=session)

    def test_with_the_environment_set_a_flag_naming_the_rosters_orchestrator_row_is_refused(self):
        """$SUPERSET_WORKSPACE_ID is the session's own row: with it set, no other id is marked, the roster's
        `orchestrator` row included (a roster row is text a session can write)."""
        self.roster("orchestrator name=o workspace=ws2\nseat name=s from=s workspace=ws1\n")
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other("ws2", "b")])
        self.bind_session()
        self.ask()
        self.assertRan(self.mark("--workspace", "ws2", CLAUDE_CODE_SESSION_ID=SESSION), 3)
        self.assertEqual(self.calls(), [])

    def test_with_the_environment_unset_the_rosters_orchestrator_row_is_marked_when_the_address_names_this_session(
            self):
        self.roster("orchestrator name=o workspace=ws2\nseat name=s from=s workspace=ws1\n")
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other("ws2", "b")])
        self.bind_session()
        self.ask()
        self.assertRan(self.mark(ws=None, CLAUDE_CODE_SESSION_ID=SESSION), 0, "marked: ? b")
        self.assertRan(self.mark("--workspace", "ws2", ws=None, CLAUDE_CODE_SESSION_ID=SESSION), 0, "unchanged: ? b")
        self.assertEqual([u[2] for u in self.updates()], ["ws2"])

    def test_with_the_environment_unset_a_records_folder_this_session_does_not_hold_is_refused(self):
        """The `orchestrator` row is read only from a records folder under the policy's root whose address names
        this session: a folder the session wrote itself, or another session's, names no row it may mark."""
        self.roster("orchestrator name=o workspace=ws2\n")
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other("ws2", "b")])
        self.bind_session("someone-else")
        self.ask()
        for env in ({"CLAUDE_CODE_SESSION_ID": SESSION}, {}):
            proc = self.mark(ws=None, **env)
            self.assertRan(proc, 3)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertEqual(self.calls(), [])
        self.assertRan(self.mark(ws=None, CLAUDE_CODE_SESSION_ID="someone-else"), 0)  # control: the bound session

    def test_with_the_environment_unset_the_cwd_is_never_the_row(self):
        """Standing in a seat's worktree names no row: the bin never falls back to the current directory."""
        seat = os.path.join(self.tmp, "seatwt")
        os.makedirs(seat)
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other()])
        self.bind_session()
        self.ask()
        proc = self.mark(ws=None, cwd=seat, CLAUDE_CODE_SESSION_ID=SESSION)
        self.assertRan(proc, 3)
        self.assertIn("orchestrator row", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_workspace_flag_naming_the_own_workspace_marks_it(self):
        self.ask()
        self.assertRan(self.mark("--workspace", "ws1"), 0, "marked: ? dom-orchestrator")
        self.assertEqual([u[2] for u in self.updates()], ["ws1"])

    def test_workspace_flag_naming_any_other_row_is_refused_before_any_call(self):
        """The token holder marks only its own row: a seat's row, another effort's or an unlisted one is refused
        (exit 3, one line), nothing is listed or renamed, and no retrier starts."""
        self.roster("orchestrator name=o workspace=ws1\nseat name=s from=s workspace=ws2\n")
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other("ws2", "b"),
                             self.other("ws3", "c")])
        self.ask()
        for ws in ("ws2", "ws3"):
            proc = self.mark("--workspace", ws)
            self.assertRan(proc, 3)
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
            self.assertIn("not this session's own", proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_workspace_flag_with_no_roster_and_no_env_is_refused(self):
        self.set_workspaces([{"id": "ws1", "name": "a", "worktreePath": self.wt}, self.other("ws2", "b")])
        self.ask()
        self.assertRan(self.mark("--workspace", "ws2", ws=None), 3)
        self.assertEqual(self.calls(), [])

    def test_env_workspace_missing_from_the_list_exits_1(self):
        self.ask()
        self.assertRan(self.mark(ws="nope"), 1)
        self.assertEqual(self.updates(), [])

    def test_non_holder_is_refused_and_renames_nothing(self):
        self.ask()
        proc = self.mark(token="not-the-token")
        self.assertRan(proc, 3)
        self.assertEqual(self.updates(), [])
        self.assertRan(self.mark(token="tok"), 0)  # control: the holder passes the same gate

    def test_a_smuggled_holder_line_does_not_pass_the_gate(self):
        with open(os.path.join(self.records, "ORCHESTRATOR"), "a") as fh:
            fh.write("holder: yes\n")
        self.ask()
        self.assertRan(self.mark(token="not-the-token"), 3)
        self.assertEqual(self.updates(), [])
        self.assertRan(self.mark(token="tok"), 0)  # control: the real holder still passes

    def test_a_reseating_holder_is_refused(self):
        self.ask()
        self.inbox("address", "set", "--token", "tok", "--epoch", "1", "--state", "reseating", "--bound-minutes", "5",
                   "--prev-terminal", "t1")
        self.assertRan(self.mark(), 3)
        self.assertEqual(self.updates(), [])

    def test_a_closed_address_is_refused(self):
        self.ask()
        self.inbox("address", "set", "--token", "tok", "--epoch", "1", "--state", "closed")
        self.assertRan(self.mark(), 3)
        self.assertEqual(self.updates(), [])

    def test_no_address_refuses(self):
        os.unlink(os.path.join(self.records, "ORCHESTRATOR"))
        self.ask()
        self.assertRan(self.mark(), 3)
        self.assertEqual(self.updates(), [])

    def test_token_is_required(self):
        self.assertRan(self.mark(token=None), 2)


class CwdFindTests(unittest.TestCase):
    """`paradevws.find`'s current-directory fallback, which the holder's hook still uses when the environment names
    no workspace (the bin never does)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.wt = os.path.join(self.tmp, "wt")
        os.makedirs(self.wt)
        self.addCleanup(os.chdir, os.getcwd())
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("SUPERSET_WORKSPACE_ID", None)

    def find(self, listing, cwd=None):
        os.chdir(cwd or self.wt)
        return workspacemark.find(listing, None)

    def test_entry_without_worktreePath_is_skipped(self):
        got = self.find([{"id": "wsx", "name": "no path"}, {"id": "ws1", "worktreePath": self.wt}])
        self.assertEqual(got["id"], "ws1")

    def test_symlinked_cwd_matches(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.wt, link)
        # getcwd() resolves symlinks, so the entry holds the link and the process stands in the real directory
        self.assertEqual(self.find([{"id": "ws1", "worktreePath": link}])["id"], "ws1")

    def test_no_matching_workspace_fails(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        with self.assertRaises(workspacemark.Stop) as caught:
            self.find([{"id": "ws1", "worktreePath": self.wt}], cwd=elsewhere)
        self.assertEqual(caught.exception.code, 1)

    def test_two_matching_workspaces_fail(self):
        with self.assertRaises(workspacemark.Stop) as caught:
            self.find([{"id": "ws1", "worktreePath": self.wt}, {"id": "ws2", "worktreePath": self.wt}])
        self.assertEqual(caught.exception.code, 1)


class TargetTests(unittest.TestCase):
    """`workspacemark.target`, the bin's own-row check: any failure inside it refuses (exit 3), so no retrier starts
    for a row nothing checked."""

    def test_a_check_that_times_out_refuses(self):
        def call(cmd, timeout=60):
            raise workspacemark.Stop(1, "%s timed out" % cmd[0], transient=True)
        with self.assertRaises(workspacemark.Stop) as caught:
            workspacemark.target("/r", None, {"CLAUDE_CODE_SESSION_ID": SESSION}, call=call)
        self.assertEqual(caught.exception.code, 3)
        self.assertFalse(caught.exception.transient)

    def test_the_environment_row_needs_no_call(self):
        def call(*_a, **_k):
            raise AssertionError("no call when $SUPERSET_WORKSPACE_ID names the row")
        self.assertEqual(workspacemark.target("/r", None, {"SUPERSET_WORKSPACE_ID": "ws1"}, call=call), "ws1")
        self.assertEqual(workspacemark.target("/r", "ws1", {"SUPERSET_WORKSPACE_ID": "ws1"}, call=call), "ws1")


class FailureTests(MarkCase):
    def test_superset_missing_exits_1(self):
        os.unlink(os.path.join(self.stubdir, "superset"))
        self.ask()
        self.assertRan(self.mark(), 1)

    def test_superset_fails_exits_1(self):
        self.ask()
        proc = self.mark(STUB_MODE="list-fails")
        self.assertRan(proc, 1)
        self.assertNotIn("marked", proc.stdout)
        self.assertEqual(self.updates(), [])

    def test_update_failing_after_good_list_exits_1(self):
        self.ask()
        proc = self.mark(STUB_MODE="update-fails")
        self.assertRan(proc, 1)
        self.assertIn("name was not changed", proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(self.updates()), 1)  # control: the update was attempted

    def test_a_name_that_is_only_the_prefix_is_not_emptied(self):
        self.set_name("? ")
        proc = self.mark()
        self.assertRan(proc, 1)
        self.assertEqual(self.updates(), [])

    def test_non_list_json_exits_1(self):
        with open(self.workspaces, "w") as fh:
            fh.write('{"id": "ws1"}')
        self.ask()
        proc = self.mark()
        self.assertRan(proc, 1)
        self.assertIn("not a list", proc.stderr)
        self.assertEqual(self.updates(), [])

    def test_unparseable_json_exits_1(self):
        with open(self.workspaces, "w") as fh:
            fh.write("not json")
        self.ask()
        self.assertRan(self.mark(), 1)

    def test_readback_mismatch_exits_1(self):
        self.ask()
        proc = self.mark(STUB_MODE="readback-mismatch")
        self.assertRan(proc, 1)
        self.assertEqual(proc.stdout, "")

    def test_count_failure_exits_1_and_renames_nothing(self):
        os.makedirs(os.path.join(self.records, "questions"))
        with open(os.path.join(self.records, "questions", "open"), "w") as fh:  # a file where the folder belongs
            fh.write("x")
        self.set_name("? dom-orchestrator")
        self.assertRan(self.mark(), 1)
        self.assertEqual(self.updates(), [])


class HookCase(MarkCase):
    """The preset's hook and the bin's retrier lines. The records live under a records root the policy names, and
    the address records SESSION, so the core's `hook-sync` finds this session "here". The hook runs with a PATH that
    holds only the `superset` stub and python3's own directory: a hook's PATH has no plugin `bin/`."""

    def setUp(self):
        MarkCase.setUp(self)
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg, exist_ok=True)
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        addr = address.read(self.records)
        address.set_state(self.records, "tok", addr["epoch"], "online", session=SESSION)
        self.data = os.path.join(self.tmp, "plugin-data")

    def hook_env(self, **extra):
        extra.setdefault("SUPERSET_WORKSPACE_ID", "ws1")
        env = self.env(CLAUDE_PLUGIN_DATA=self.data, **extra)
        env["PATH"] = os.pathsep.join([self.stubdir, os.path.dirname(sys.executable)])
        return env

    def hook(self, data, **extra):
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps(data), capture_output=True, text=True,
                              env=self.hook_env(**extra), cwd=self.wt, timeout=120)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        return proc.stdout

    def lock_path(self):
        return workspacemark.retry_lock_path(HOOK, {"CLAUDE_PLUGIN_DATA": self.data}, self.records, SESSION)

    def hold_retry_lock(self, session=SESSION, workspace=None):
        extra = (workspace,) if workspace else ()
        fh = workspacemark.take_lock(workspacemark.retry_lock_path(HOOK, {"CLAUDE_PLUGIN_DATA": self.data},
                                                                    self.records, session, *extra))
        self.assertIsNotNone(fh)
        self.addCleanup(fh.close)

    def patched(self, **fakes):
        for name, fake in fakes.items():
            real = getattr(workspacemark, name)
            setattr(workspacemark, name, fake)
            self.addCleanup(setattr, workspacemark, name, real)

    @staticmethod
    def form(event, answers=None, session=SESSION):
        item = {"question": "Which way?", "header": "Pick", "multiSelect": False,
                "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}]}
        data = {"session_id": session, "hook_event_name": event, "tool_name": "AskUserQuestion",
                "tool_use_id": "toolu_1", "tool_input": {"questions": [item]}}
        if answers is not None:
            data["tool_response"] = {"answers": answers}
        return data

    @staticmethod
    def bash(command, session=SESSION):
        return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                "tool_input": {"command": command}}


class QuestionMarkHookTests(HookCase):
    def test_pre_files_and_marks_then_post_unmarks(self):
        said = json.loads(self.hook(self.form("PreToolUse")))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("on disk before the form showed", said)  # the preset says it when the core's hook is not loaded
        self.assertEqual(len(os.listdir(os.path.join(self.records, "questions", "open"))), 1)  # filed by hook-sync
        self.assertEqual(self.updates()[-1][5], "? dom-orchestrator")
        self.set_name("? dom-orchestrator")
        self.hook(self.form("PostToolUse", {"Which way?": "A"}))
        self.assertEqual(self.updates()[-1][5], "dom-orchestrator")

    def test_bash_without_orch_questions_runs_nothing(self):
        self.ask()
        self.hook(self.bash("git status"))
        self.assertEqual(self.calls(), [])
        self.hook(self.bash("orch-questions add --dir x"))  # control: the filter lets this one through
        self.assertEqual(self.updates()[-1][5], "? dom-orchestrator")

    def test_orc_questions_call_counts_as_a_questions_call(self):
        self.ask()
        self.hook(self.bash("orc-questions add --dir x"))
        self.assertEqual(self.updates()[-1][5], "? dom-orchestrator")

    def test_turn_end_and_stop_failure_mark(self):
        for event in ("Stop", "StopFailure"):
            self.ask()
            self.set_name("dom-orchestrator")
            self.hook({"session_id": SESSION, "hook_event_name": event})
            self.assertEqual(self.updates()[-1][5], "? dom-orchestrator", event)

    def test_not_the_holder_runs_no_superset(self):
        self.ask()
        self.assertEqual(self.hook({"session_id": "other", "hook_event_name": "Stop"}), "")
        self.assertEqual(self.calls(), [])

    def test_subagent_form_is_ignored(self):
        self.hook(dict(self.form("PreToolUse"), agent_id="a1"))
        self.assertEqual(self.calls(), [])

    def test_marks_while_a_retrier_holds_the_lock(self):  # the lock serialises retriers, never a hook's mark
        self.hold_retry_lock()
        self.ask()
        self.hook({"session_id": SESSION, "hook_event_name": "Stop"})
        self.assertEqual(self.updates()[-1][5], "? dom-orchestrator")

    def test_transient_failure_prints_nothing(self):
        self.hold_retry_lock()  # a retrier "runs", so the hook starts none (no process outlives the test)
        self.ask()
        self.assertEqual(self.hook({"session_id": SESSION, "hook_event_name": "Stop"}, STUB_MODE="list-fails"), "")

    def test_deterministic_failure_said_once_per_channel(self):
        pre = self.hook(self.form("PreToolUse"), SUPERSET_WORKSPACE_ID="nope")
        line = json.loads(pre)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("the sidebar mark failed", line)
        self.assertIn("orch-workspace-mark --dir %s" % self.records, line)
        self.assertEqual(self.hook(self.form("PreToolUse"), SUPERSET_WORKSPACE_ID="nope"), "")
        stop = self.hook({"session_id": SESSION, "hook_event_name": "Stop"}, SUPERSET_WORKSPACE_ID="nope")
        self.assertIn("the sidebar mark failed", json.loads(stop)["systemMessage"])

    def test_old_core_without_hook_sync_is_said_once(self):
        old = os.path.join(self.tmp, "oldcore")
        os.makedirs(os.path.join(old, "bin"))
        with open(os.path.join(old, "bin", "orch-questions"), "w") as fh:
            fh.write("import sys\nsys.stderr.write(\"usage: invalid choice: 'hook-sync'\\n\")\nsys.exit(2)\n")
        os.makedirs(os.path.join(self.tmp, "cfg", "plugins"), exist_ok=True)
        with open(os.path.join(self.tmp, "cfg", "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"plugins": {"orchestrator@m": [{"scope": "user", "installPath": old}]}}, fh)
        out = self.hook({"session_id": SESSION, "hook_event_name": "Stop"})
        self.assertIn("gave no hook-sync answer", json.loads(out)["systemMessage"])
        self.assertEqual(self.hook({"session_id": SESSION, "hook_event_name": "Stop"}), "")

    def test_failing_hook_sync_is_not_called_old(self):
        bad = os.path.join(self.tmp, "badcore")
        os.makedirs(os.path.join(bad, "bin"))
        with open(os.path.join(bad, "bin", "orch-questions"), "w") as fh:
            fh.write("import sys\nsys.stderr.write('orch-questions: hook-sync failed: OSError: [Errno 20] x\\n')\n"
                     "sys.exit(1)\n")
        os.makedirs(os.path.join(self.tmp, "cfg", "plugins"), exist_ok=True)
        with open(os.path.join(self.tmp, "cfg", "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"plugins": {"orchestrator@m": [{"scope": "user", "installPath": bad}]}}, fh)
        message = json.loads(self.hook({"session_id": SESSION, "hook_event_name": "Stop"}))["systemMessage"]
        self.assertIn("hook-sync failed: OSError", message)
        self.assertNotIn("update it", message)

    def test_retrier_with_an_unwritable_lock_is_not_started(self):
        blocker = os.path.join(self.tmp, "data-is-a-file")
        open(blocker, "w").close()
        got = workspacemark.start_retrier(os.path.join(self.tmp, "nowhere", "hooks", "question_mark.py"), self.records,
                                          SESSION, {"CLAUDE_PLUGIN_DATA": blocker})
        self.assertTrue(got.startswith("unavailable"), got)

    def test_temp_fallback_is_per_user(self):
        path = workspacemark.data_dir(os.path.join(self.tmp, "hooks", "question_mark.py"), {})
        self.assertTrue(path.endswith("orchestrator-paradev-%d" % os.getuid()), path)

    def test_a_symlinked_temp_fallback_is_refused_not_read_as_another_holder(self):
        shared = os.path.join(self.tmp, "shared-tmp")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(shared)
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(shared, "orchestrator-paradev-%d" % os.getuid()))
        script = os.path.join(self.tmp, "hooks", "question_mark.py")
        with mock.patch("tempfile.gettempdir", return_value=shared):
            with self.assertRaises(OSError):
                workspacemark.data_dir(script, {})
            got = workspacemark.start_retrier(script, self.records, SESSION, {})
        self.assertTrue(got.startswith("unavailable"), got)  # not "running": no retrier exists
        self.assertEqual(os.listdir(elsewhere), [])

    def test_a_missing_temp_fallback_is_made_0700_and_a_group_writable_one_is_tightened(self):
        shared = os.path.join(self.tmp, "shared-tmp")
        os.makedirs(shared)
        script = os.path.join(self.tmp, "hooks", "question_mark.py")
        with mock.patch("tempfile.gettempdir", return_value=shared):
            path = workspacemark.data_dir(script, {})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)
            os.chmod(path, 0o775)
            self.assertEqual(workspacemark.data_dir(script, {}), path)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)

    def test_retry_entry_exits_at_once_when_the_lock_is_held(self):
        self.hold_retry_lock()
        self.ask()
        proc = subprocess.run([sys.executable, HOOK, "--retry", self.records], capture_output=True, text=True,
                              env=self.hook_env(ORCH_MARK_SESSION=SESSION), timeout=30)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_retry_entry_marks_and_exits(self):
        self.ask()
        proc = subprocess.run([sys.executable, HOOK, "--retry", self.records], capture_output=True, text=True,
                              env=self.hook_env(ORCH_MARK_SESSION=SESSION), timeout=30)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.updates()[-1][5], "? dom-orchestrator")


class CopilotRoundTests(HookCase):
    """The first Copilot review's findings on the mark side (numbers follow addendum 3), each red before its fix."""

    def fake_popen(self):
        started = []
        real = workspacemark.subprocess.Popen
        workspacemark.subprocess.Popen = lambda *a, **k: started.append(a)
        self.addCleanup(setattr, workspacemark.subprocess, "Popen", real)
        return started

    def test_3_a_lock_held_for_another_session_is_no_coverage(self):
        started = self.fake_popen()
        self.hold_retry_lock("predecessor")
        env = {"CLAUDE_PLUGIN_DATA": self.data}
        self.assertEqual(workspacemark.start_retrier(HOOK, self.records, SESSION, env), "started")
        self.assertEqual(len(started), 1)

    def test_3_a_lock_held_for_this_session_is_coverage(self):  # control
        started = self.fake_popen()
        self.hold_retry_lock(SESSION)
        self.assertEqual(workspacemark.start_retrier(HOOK, self.records, SESSION, {"CLAUDE_PLUGIN_DATA": self.data}),
                         "running")
        self.assertEqual(started, [])

    def raw(self, data):
        return json.dumps(data)

    def failing_mark(self, count, line=None):
        def mark(*_a, **_k):
            raise workspacemark.Stop(1, "the rename failed", transient=True)
        self.patched(core_bin=lambda *_: "core", hook_sync=lambda *_a, **_k: (self.records, count, line, None),
                     mark=mark, entries=lambda **_k: [])

    def test_4_a_retrier_that_cannot_start_is_said_even_without_the_report_store(self):
        self.failing_mark(1)

        def no_store(*_a, **_k):
            raise OSError("read-only")
        self.patched(start_retrier=lambda *_: "unavailable: no lock dir", report_once=no_store)
        out = workspacemark.run_hook(self.raw({"session_id": SESSION, "hook_event_name": "Stop"}), HOOK, PARADEV, {})
        self.assertIn("no retrier", out["systemMessage"])
        self.assertIn("no lock dir", out["systemMessage"])

    def test_4_a_started_retrier_says_nothing(self):  # control
        self.failing_mark(1)
        self.patched(start_retrier=lambda *_: "started")
        self.assertIsNone(workspacemark.run_hook(self.raw({"session_id": SESSION, "hook_event_name": "Stop"}), HOOK,
                                                 PARADEV, {}))

    def test_5_a_count_that_moves_before_the_write_does_not_end_the_retrier_wrong(self):
        state = {"name": "dom"}
        counts = iter([0, 1, 1, 1, 1, 1])
        marked = []

        def sync(*_a, **_k):
            return self.records, next(counts), None

        def mark(count, *_a, **_k):
            marked.append(count)
            state["name"] = ("? dom" if count > 0 else "dom")
            return "x", state["name"]
        self.patched(core_bin=lambda *_: "core", hook_sync=sync, mark=mark, entries=lambda **_k: [state],
                     find=lambda es, _w: es[0])
        attempt = workspacemark.retry_attempt("core", json.dumps({"session_id": SESSION}), self.records)
        self.assertEqual(attempt(), "done")
        self.assertEqual(state["name"], "? dom")  # the count that moved is on the row before `done`
        self.assertEqual(marked[0], 0)
        self.assertEqual(marked[-1], 1)

    def test_5_a_row_that_never_matches_loops_instead_of_done(self):
        self.patched(hook_sync=lambda *_a, **_k: (self.records, 1, None), mark=lambda *a, **k: ("x", "dom"),
                     entries=lambda **_k: [{"name": "dom"}], find=lambda es, _w: es[0])
        self.assertEqual(workspacemark.retry_attempt("core", "{}", self.records)(), "again")

    def test_8_the_preset_emits_the_line_it_was_handed_even_when_the_mark_fails(self):
        self.failing_mark(1, line="LINE FOR THE MODEL")
        self.patched(start_retrier=lambda *_: "started")
        out = workspacemark.run_hook(self.raw(self.form("PreToolUse")), HOOK, PARADEV, {})
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"], "LINE FOR THE MODEL")

    def test_8_hook_sync_reads_two_lines_three_or_four(self):
        calls = []

        class Proc:
            returncode = 0
            stderr = ""

            def __init__(self, out):
                self.stdout = out
        seats = json.dumps({"ws2": True, "ws3": False, "bad": "yes"})
        for out, want in (("r\n2\n", ("r", 2, None, None)), ("r\n2\n" + json.dumps("said") + "\n", ("r", 2, "said", None)),
                          ("r\n2\n" + seats + "\n", ("r", 2, None, {"ws2": True, "ws3": False})),
                          ("r\n2\n" + json.dumps("said") + "\n" + seats + "\n",
                           ("r", 2, "said", {"ws2": True, "ws3": False}))):
            real = workspacemark.subprocess.run
            workspacemark.subprocess.run = lambda *a, _out=out, **k: calls.append(k) or Proc(_out)
            self.addCleanup(setattr, workspacemark.subprocess, "run", real)
            self.assertEqual(workspacemark.hook_sync("core", "{}", {}), want)
        self.assertNotIn("ORCH_HOOK_SYNC_CONTEXT", calls[0]["env"])
        self.assertNotIn("ORCH_HOOK_SYNC_SEATS", calls[0]["env"])
        workspacemark.hook_sync("core", "{}", {}, context=True, seats=True)
        self.assertEqual(calls[-1]["env"].get("ORCH_HOOK_SYNC_CONTEXT"), "1")
        self.assertEqual(calls[-1]["env"].get("ORCH_HOOK_SYNC_SEATS"), "1")


class BinRetrierLineTests(HookCase):
    def steps(self, proc):
        return [l for l in proc.stderr.splitlines() if l.startswith("-> ")]

    def test_transient_without_session_id(self):
        self.ask()
        proc = self.mark(STUB_MODE="list-fails")
        self.assertRan(proc, 1)
        self.assertEqual(self.steps(proc), [workspacemark.NO_SESSION])

    def test_transient_not_here(self):
        self.ask()
        proc = self.mark(STUB_MODE="list-fails", CLAUDE_CODE_SESSION_ID="other")
        self.assertEqual(self.steps(proc), [workspacemark.NOT_HERE])

    def test_transient_here_with_a_retrier_running(self):
        self.hold_retry_lock()
        self.ask()
        proc = self.mark(STUB_MODE="list-fails", CLAUDE_CODE_SESSION_ID=SESSION, CLAUDE_PLUGIN_DATA=self.data)
        self.assertEqual(self.steps(proc), [workspacemark.RETRIER_RUNNING])

    def test_deterministic_needs_a_fix(self):
        self.ask()
        proc = self.mark(ws="nope", CLAUDE_CODE_SESSION_ID=SESSION)
        self.assertRan(proc, 1)
        self.assertEqual(self.steps(proc), [workspacemark.NEEDS_FIX])

    def test_refused_prints_no_step(self):
        proc = self.mark(token="nobody")
        self.assertRan(proc, 3)
        self.assertEqual(self.steps(proc), [])

    def test_started_line_says_it_is_not_a_task(self):
        self.assertIn("never holds a turn end or a re-seat", workspacemark.RETRIER_STARTED)


class WorkspaceOverrideTests(HookCase):
    """A by-hand `--workspace` run's retrier marks that row, not the env/cwd one, and has its own lock."""

    def setUp(self):
        HookCase.setUp(self)
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt},
                             {"id": "ws2", "name": "b", "worktreePath": os.path.join(self.tmp, "otherwt")}])

    def capture_popen(self):
        started = []
        real = workspacemark.subprocess.Popen
        workspacemark.subprocess.Popen = lambda *a, **k: started.append(k)
        self.addCleanup(setattr, workspacemark.subprocess, "Popen", real)
        return started

    def retry_entry(self, **extra):
        self.ask()
        proc = subprocess.run([sys.executable, HOOK, "--retry", self.records], capture_output=True, text=True,
                              env=self.hook_env(ORCH_MARK_SESSION=SESSION, **extra), cwd=self.wt, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_retry_entry_marks_the_override_row(self):
        self.retry_entry(ORCH_MARK_WORKSPACE="ws2")
        self.assertEqual([u[2] for u in self.updates()], ["ws2"])
        self.assertEqual(self.updates()[-1][5], "? b")

    def test_retry_entry_without_the_override_marks_the_env_row(self):  # control
        self.retry_entry()
        self.assertEqual([u[2] for u in self.updates()], ["ws1"])
        self.assertEqual(self.updates()[-1][5], "? dom-orchestrator")

    def test_after_failure_hands_the_override_to_the_retrier(self):
        self.patched(core_bin=lambda *_: "core", hook_sync=lambda *_a, **_k: (self.records, 1, None))
        started = self.capture_popen()
        stop = workspacemark.Stop(1, "x", transient=True)
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CODE_SESSION_ID": SESSION}
        self.assertEqual(workspacemark.after_failure(stop, HOOK, PARADEV, self.records, env, "ws2"),
                         workspacemark.RETRIER_STARTED)
        self.assertEqual(started[0]["env"]["ORCH_MARK_WORKSPACE"], "ws2")
        self.assertEqual(started[0]["env"]["ORCH_MARK_SESSION"], SESSION)

    def test_no_override_clears_an_inherited_one(self):
        started = self.capture_popen()
        env = {"CLAUDE_PLUGIN_DATA": self.data, "ORCH_MARK_WORKSPACE": "stale"}
        self.assertEqual(workspacemark.start_retrier(HOOK, self.records, SESSION, env), "started")
        self.assertNotIn("ORCH_MARK_WORKSPACE", started[0]["env"])

    def test_an_env_row_retrier_is_no_coverage_for_the_override_row(self):
        started = self.capture_popen()
        self.hold_retry_lock()
        env = {"CLAUDE_PLUGIN_DATA": self.data}
        self.assertEqual(workspacemark.start_retrier(HOOK, self.records, SESSION, env, "ws2"), "started")
        self.assertEqual(len(started), 1)

    def test_an_override_retrier_is_coverage_for_its_row(self):  # control
        started = self.capture_popen()
        self.hold_retry_lock(workspace="ws2")
        env = {"CLAUDE_PLUGIN_DATA": self.data}
        self.assertEqual(workspacemark.start_retrier(HOOK, self.records, SESSION, env, "ws2"), "running")
        self.assertEqual(started, [])

    def test_the_hooks_lock_key_is_unchanged(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data}
        key = "%s\0%s" % (os.path.realpath(self.records), SESSION)
        want = hashlib.sha1(key.encode("utf-8")).hexdigest() + ".lock"
        self.assertTrue(workspacemark.retry_lock_path(HOOK, env, self.records, SESSION).endswith(want))
        self.assertTrue(workspacemark.retry_lock_path(HOOK, env, self.records, SESSION, None).endswith(want))
        self.assertNotEqual(workspacemark.retry_lock_path(HOOK, env, self.records, SESSION, "ws2"),
                            workspacemark.retry_lock_path(HOOK, env, self.records, SESSION))

    def bin_failure(self, resolved, env, holds=lambda *_a, **_k: True, stderr=None):
        """What the bin hands `after_failure` when `target` resolved `resolved` and the mark failed transiently."""
        seen = []

        def after_failure(stop, hook_script, plugin_root, records, env, *extra):
            seen.append(extra)
            return "-> x"
        def failing_mark(*_a, **_k):
            raise workspacemark.Stop(1, "x", transient=True)
        self.patched(holds=holds, count_by_hand=lambda *_a, **_k: 1, mark=failing_mark,
                     after_failure=after_failure, target=lambda *_a, **_k: resolved)
        loader = importlib.machinery.SourceFileLoader("orch_workspace_mark_under_test", MARK)
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop("SUPERSET_WORKSPACE_ID", None)
            os.environ.update(env)
            with contextlib.redirect_stderr(stderr or io.StringIO()):
                code = module.main(["--dir", self.records, "--token", "tok"])
        self.assertEqual(code, 1)
        return seen

    def test_the_bin_hands_a_row_the_environment_does_not_name_to_the_retrier(self):
        self.assertEqual(self.bin_failure("ws2", {}), [("ws2",)])

    def test_the_environment_row_keeps_the_hooks_retrier(self):  # control: the retrier inherits the env row
        self.assertEqual(self.bin_failure("ws1", {"SUPERSET_WORKSPACE_ID": "ws1"}), [(None,)])

    def test_a_gate_that_fails_before_the_row_is_resolved_starts_no_retrier(self):
        # a transient failure of the holder check comes before `target`: no row has been checked, so none is retried
        def timed_out(*_a, **_k):
            raise workspacemark.Stop(1, "timed out", transient=True)
        self.assertEqual(self.bin_failure("ws2", {}, holds=timed_out), [])

    def test_an_exit_1_before_the_row_is_resolved_still_prints_one_arrow_line(self):
        def timed_out(*_a, **_k):
            raise workspacemark.Stop(1, "timed out", transient=True)
        err = io.StringIO()
        self.bin_failure("ws2", {}, holds=timed_out, stderr=err)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertEqual(lines[1], workspacemark.NOT_CHECKED)


class RetryLoopTests(unittest.TestCase):
    def run_retry(self, results, attempts=5):
        calls, sleeps = [], []

        def attempt():
            calls.append(1)
            return results[len(calls) - 1]

        out = workspacemark.retry(attempt, sleeps.append, interval=60, attempts=attempts)
        return out, len(calls), sleeps

    def test_success_on_the_third_attempt(self):
        self.assertEqual(self.run_retry(["again", "again", "done"]), ("done", 3, [60, 60]))

    def test_counted_bound(self):
        self.assertEqual(self.run_retry(["again"] * 5), ("again", 5, [60] * 4))

    def test_refused_and_failed_stop_at_once(self):
        self.assertEqual(self.run_retry(["refused"])[:2], ("refused", 1))
        self.assertEqual(self.run_retry(["failed"])[:2], ("failed", 1))

    def test_bad_bounds(self):
        for kwargs in ({"interval": 0}, {"attempts": 0}):
            with self.assertRaises(ValueError):
                workspacemark.retry(lambda: "done", lambda s: None, **kwargs)

    def test_bin_and_hook_resolve_one_lock(self):  # a cached install: the bin's environment has no plugin data dir
        base = os.path.join(os.sep, "x", "cfg", "plugins", "cache", "m", "orchestrator-paradev", "1.0")
        hook = os.path.join(base, "hooks", "question_mark.py")
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        records = os.path.join(tmp, "rec")
        os.makedirs(records)
        os.symlink(records, os.path.join(tmp, "link"))
        from_hook = workspacemark.retry_lock_path(hook, {"CLAUDE_PLUGIN_DATA": "/elsewhere"}, records, "s")
        from_bin = workspacemark.retry_lock_path(hook, {}, os.path.join(tmp, "link"), "s")
        self.assertEqual(from_hook, from_bin)
        self.assertTrue(from_hook.startswith(os.path.join(os.sep, "x", "cfg", "plugins", "data")))


SEAT_SESSION = "seat-sess"
SEAT = "\U0001F4AC "


class SeatCase(HookCase):
    """A seat registered in the records under the root: roster row `slice-a` (from `seat-a`) on workspace ws2, its
    entry written for SEAT_SESSION. The orchestrator's row is ws1; the hook runs as the seat, in ws2."""

    def setUp(self):
        HookCase.setUp(self)
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("seat name=slice-a from=seat-a workspace=ws2\nretired name=old workspace=ws3\n")
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt, "tags": ["dom"]},
                             {"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]},
                             {"id": "ws3", "name": "old-seat", "worktreePath": self.wt + "3", "tags": ["dom"]}])
        seatwait.register(self.records, "seat-a", SEAT_SESSION, "ask")

    def rows(self):
        with open(self.workspaces) as fh:
            return {row["id"]: row["name"] for row in json.load(fh)}

    def seat_hook(self, data, ws="ws2"):
        return self.hook(data, SUPERSET_WORKSPACE_ID=ws)

    def seat_event(self, name, **extra):
        data = {"session_id": SEAT_SESSION, "hook_event_name": name}
        data.update(extra)
        return data

    def seat_form(self, event):
        return dict(self.form(event, session=SEAT_SESSION), **({"tool_response": {"answers": {}}}
                                                               if event == "PostToolUse" else {}))


class SeatPathTests(SeatCase):
    def test_a_form_marks_the_seats_own_row_and_its_answer_strips_it(self):
        self.assertEqual(self.seat_hook(self.seat_form("PreToolUse")), "")
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")
        self.assertEqual(seatwait.read(self.records, "seat-a")[0], "waiting")  # the hook applied the event itself
        self.seat_hook(self.seat_form("PostToolUse"))
        self.assertEqual(self.rows(), {"ws1": "dom-orchestrator", "ws2": "slice-a", "ws3": "old-seat"})

    def test_a_prompt_strips_the_mark(self):
        self.seat_hook(self.seat_form("PreToolUse"))
        self.seat_hook(self.seat_event("UserPromptSubmit", prompt="the answer"))
        self.assertEqual(self.rows()["ws2"], "slice-a")
        self.assertEqual(seatwait.read(self.records, "seat-a")[0], "idle")

    def test_a_notification_prompt_leaves_the_mark(self):
        self.seat_hook(self.seat_form("PreToolUse"))
        self.seat_hook(self.seat_event("UserPromptSubmit", prompt="<task-notification>x</task-notification>"))
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")

    def test_an_explicit_waiting_on_is_mirrored_after_the_bash_call(self):
        seatwait.move(self.records, "seat-a", "waiting")  # what `orch-inbox waiting on` did
        self.seat_hook(self.bash("orch-inbox waiting on --dir x --from seat-a", session=SEAT_SESSION))
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")
        seatwait.move(self.records, "seat-a", "idle")
        self.seat_hook(self.bash("orc-inbox waiting off --dir x --from seat-a", session=SEAT_SESSION))
        self.assertEqual(self.rows()["ws2"], "slice-a")

    def test_a_bash_call_without_orch_inbox_waiting_runs_nothing(self):
        seatwait.move(self.records, "seat-a", "waiting")
        self.seat_hook(self.bash("orch-inbox list --dir x", session=SEAT_SESSION))
        self.assertEqual(self.calls(), [])

    def test_the_mirror_cache_saves_the_superset_call_when_nothing_changed(self):
        self.seat_hook(self.seat_form("PreToolUse"))
        before = len(self.calls())
        self.seat_hook(self.seat_event("Stop"))  # an ask-mode seat stays waiting at its turn end
        self.assertEqual(len(self.calls()), before)
        shutil.rmtree(os.path.join(self.data, "seat-mark"))  # control: without the cache the same Stop lists
        self.seat_hook(self.seat_event("Stop"))
        self.assertGreater(len(self.calls()), before)

    def test_a_prompt_with_idle_cached_asks_nothing(self):
        calls = []
        self.patched(waiting_sync=lambda *a, **k: calls.append(a) or None)
        data = self.seat_event("UserPromptSubmit", prompt="hi")
        env = self.hook_env(SUPERSET_WORKSPACE_ID="ws2")
        cache = workspacemark.seat_cache_path(HOOK, env, "ws2", SEAT_SESSION)
        workspacemark.write_cache(cache, "idle")
        workspacemark.run_hook(json.dumps(data), HOOK, PARADEV, env)
        self.assertEqual(calls, [])
        workspacemark.write_cache(cache, "waiting")  # control: a marked row asks
        workspacemark.run_hook(json.dumps(data), HOOK, PARADEV, env)
        self.assertEqual(len(calls), 1)
        self.assertFalse(os.path.exists(cache))  # the failed ask dropped the cache: unknown, so the next prompt asks
        workspacemark.run_hook(json.dumps(data), HOOK, PARADEV, env)
        self.assertEqual(len(calls), 2)

    def test_a_mark_the_reconcile_put_on_is_stripped_at_the_seats_prompt(self):
        self.seat_hook(self.seat_event("Stop"))  # an idle turn end: the cache says idle
        cache = workspacemark.seat_cache_path(HOOK, self.hook_env(SUPERSET_WORKSPACE_ID="ws2"), "ws2", SEAT_SESSION)
        self.assertEqual(workspacemark.read_cache(cache), "idle")
        self.hook(self.seat_form("PreToolUse"), SUPERSET_WORKSPACE_ID="ws2", STUB_MODE="update-fails")
        self.assertEqual(self.rows()["ws2"], "slice-a")  # the seat's own rename failed
        self.hook({"session_id": SESSION, "hook_event_name": "Stop"})  # the orchestrator's turn end
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")
        self.seat_hook(self.seat_event("UserPromptSubmit", prompt="the answer"))
        self.assertEqual(self.rows()["ws2"], "slice-a")

    def test_a_session_that_is_not_a_seat_asks_once_then_not_at_its_prompts(self):
        asked = []
        real = workspacemark.waiting_sync
        self.patched(waiting_sync=lambda *a, **k: asked.append(1) or real(*a, **k))
        plain = {"session_id": "plain", "hook_event_name": "Stop"}
        self.hook(plain, SUPERSET_WORKSPACE_ID="ws2")  # a child process: what it learnt is read from the cache
        cache = workspacemark.seat_cache_path(HOOK, self.hook_env(SUPERSET_WORKSPACE_ID="ws2"), "ws2", "plain")
        self.assertEqual(workspacemark.read_cache(cache), "idle")
        self.assertIsNone(workspacemark.read_cache(
            workspacemark.seat_cache_path(HOOK, self.hook_env(SUPERSET_WORKSPACE_ID="ws2"), "ws2", SEAT_SESSION)))
        env = self.hook_env(SUPERSET_WORKSPACE_ID="ws2")
        workspacemark.run_hook(json.dumps(dict(plain, hook_event_name="UserPromptSubmit", prompt="x")), HOOK,
                               PARADEV, env)
        self.assertEqual(asked, [])
        os.unlink(cache)  # control: without the cache the same prompt asks
        workspacemark.run_hook(json.dumps(dict(plain, hook_event_name="UserPromptSubmit", prompt="x")), HOOK,
                               PARADEV, env)
        self.assertEqual(len(asked), 1)

    def test_a_session_in_another_row_marks_nothing(self):
        # ws4 is a seat-shaped row the seat mark could land on: only the roster's row matching the session's is marked
        self.set_workspaces([{"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]},
                             {"id": "ws4", "name": "slice-b", "worktreePath": self.wt + "4", "tags": ["dom"]}])
        self.seat_hook(self.seat_form("PreToolUse"), ws="ws4")
        self.assertEqual(self.updates(), [])
        self.assertEqual(self.rows(), {"ws2": "slice-a", "ws4": "slice-b"})
        self.seat_hook(self.seat_form("PreToolUse"), ws="ws2")  # control: the seat's own row takes the mark
        self.assertEqual(self.rows(), {"ws2": SEAT + "slice-a", "ws4": "slice-b"})

    def test_an_orchestrator_row_is_refused(self):
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("seat name=slice-a from=seat-a workspace=ws1\n")
        self.seat_hook(self.seat_form("PreToolUse"), ws="ws1")
        self.assertEqual(self.updates(), [])
        listed = len(self.calls())
        self.assertEqual(listed, 1)
        self.seat_hook(self.seat_event("Stop"), ws="ws1")  # still waiting: the refusal is cached, no second listing
        self.assertEqual(len(self.calls()), listed)

    def test_a_seats_own_mark_on_a_row_it_no_longer_holds_is_taken_off(self):
        self.seat_hook(self.seat_form("PreToolUse"))
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")
        self.hook({"session_id": "plain", "hook_event_name": "Stop"}, SUPERSET_WORKSPACE_ID="ws2")
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")  # control: another session there never strips it
        with open(os.path.join(self.records, "roster"), "w") as fh:
            fh.write("seat name=slice-a from=seat-a workspace=ws4\n")  # the seat's row moved
        self.seat_hook(self.seat_event("Stop"))
        self.assertEqual(self.rows()["ws2"], "slice-a")

    def test_a_session_that_is_not_a_seat_marks_nothing(self):
        self.hook({"session_id": "plain", "hook_event_name": "Stop"}, SUPERSET_WORKSPACE_ID="ws2")
        self.assertEqual(self.calls(), [])

    def test_an_archived_rows_cache_is_dropped_not_retried(self):
        env = self.hook_env(SUPERSET_WORKSPACE_ID="ws2")
        cache = workspacemark.seat_cache_path(HOOK, env, "ws2", SEAT_SESSION)
        workspacemark.write_cache(cache, "idle")
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt, "tags": ["dom"]}])
        self.seat_hook(self.seat_form("PreToolUse"))
        self.assertEqual(self.updates(), [])
        self.assertFalse(os.path.exists(cache))

    def test_dropping_row_caches_never_raises_on_an_unsafe_data_dir(self):
        # It runs in a `finally`: an OSError there would replace the holder's own Stop and lose its report.
        env = self.hook_env(SUPERSET_WORKSPACE_ID="ws2")
        cache = workspacemark.seat_cache_path(HOOK, env, "ws2", SEAT_SESSION)
        workspacemark.write_cache(cache, "idle")
        workspacemark.drop_row_caches(HOOK, env, "ws2")  # control: the same call drops a cache it can reach
        self.assertFalse(os.path.exists(cache))
        with mock.patch.object(workspacemark, "data_dir", side_effect=OSError("unsafe")):
            self.assertIsNone(workspacemark.drop_row_caches(HOOK, env, "ws2"))

    def test_both_hook_orders_on_one_prompt_end_idle_and_unmarked(self):
        for core_first in (True, False):
            self.seat_hook(self.seat_form("PreToolUse"))
            self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")
            prompt = self.seat_event("UserPromptSubmit", prompt="the answer")
            if core_first:
                seatreg.sync({"HOME": self.tmp, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}, prompt)
            self.seat_hook(prompt)
            if not core_first:
                seatreg.sync({"HOME": self.tmp, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}, prompt)
            self.assertEqual((seatwait.read(self.records, "seat-a")[0], self.rows()["ws2"]), ("idle", "slice-a"),
                             core_first)

    def test_an_older_core_without_the_subcommand_is_silent(self):
        class Proc:
            returncode, stdout, stderr = 2, "", "orch-inbox: invalid choice: 'hook-sync'\n"
        real = workspacemark.subprocess.run
        workspacemark.subprocess.run = lambda *a, **k: Proc()
        self.addCleanup(setattr, workspacemark.subprocess, "run", real)
        self.assertEqual(workspacemark.waiting_sync("core", "{}", {}), workspacemark.NOT_SEAT)
        Proc.returncode = 1  # a failure is not "not a seat": the state is unknown
        self.assertIsNone(workspacemark.waiting_sync("core", "{}", {}))
        Proc.returncode, Proc.stdout = 0, "waiting ws2\n"  # control: the same reader takes a good answer
        self.assertEqual(workspacemark.waiting_sync("core", "{}", {}), ("waiting", "ws2"))
        Proc.stdout = "waiting -\n"
        self.assertEqual(workspacemark.waiting_sync("core", "{}", {}), ("waiting", None))

    def test_a_missing_core_and_an_unwritable_cache_exit_0_silently(self):
        self.patched(core_bin=lambda *_: None)
        env = self.hook_env(SUPERSET_WORKSPACE_ID="ws2")
        for event in ("UserPromptSubmit", "Stop"):
            self.assertIsNone(workspacemark.run_hook(json.dumps(self.seat_event(event, prompt="x")), HOOK, PARADEV,
                                                     env), event)
        self.assertEqual(self.calls(), [])
        os.makedirs(self.data, exist_ok=True)
        with open(os.path.join(self.data, "seat-mark"), "w") as fh:
            fh.write("a file where the cache folder goes")
        self.assertEqual(self.seat_hook(self.seat_form("PreToolUse")), "")
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")  # the mark still lands; only the cache is lost

    def test_the_core_data_dir_follows_the_gate_rule(self):
        base = os.path.join(os.sep, "c", "plugins", "data")
        cases = ((os.path.join(base, "orchestrator-paradev-mkt"), os.path.join(base, "orchestrator-mkt")),
                 (os.path.join(base, "orchestrator-paradev-inline"), os.path.join(base, "orchestrator-inline")),
                 (os.path.join(base, "other-plugin"), None), ("", None))
        for given, want in cases:
            self.assertEqual(workspacemark.core_data_dir({"CLAUDE_PLUGIN_DATA": given}), want, given)

    def test_the_core_is_asked_in_its_own_data_dir(self):  # where a prompt's pending cron digests are
        seen = []

        class Proc:
            returncode, stdout, stderr = 3, "", ""
        real = workspacemark.subprocess.run
        workspacemark.subprocess.run = lambda *a, **k: seen.append(k["env"]) or Proc()
        self.addCleanup(setattr, workspacemark.subprocess, "run", real)
        base = os.path.join(os.sep, "c", "plugins", "data")
        workspacemark.waiting_sync("core", "{}", {"CLAUDE_PLUGIN_DATA": os.path.join(base, "orchestrator-paradev-m")})
        workspacemark.waiting_sync("core", "{}", {"CLAUDE_PLUGIN_DATA": os.path.join(base, "other")})
        self.assertEqual(seen[0].get("CLAUDE_PLUGIN_DATA"), os.path.join(base, "orchestrator-m"))
        self.assertNotIn("CLAUDE_PLUGIN_DATA", seen[1])  # never this plugin's own data dir


class SeatMarkRuleTests(unittest.TestCase):
    def test_marks_strips_and_leaves(self):
        renamed = []
        real = workspacemark.rename
        workspacemark.rename = lambda entry, name, timeout=60: renamed.append(name)
        self.addCleanup(setattr, workspacemark, "rename", real)
        self.assertEqual(workspacemark.seat_mark({"name": "slice-a"}, True), "marked")
        self.assertEqual(workspacemark.seat_mark({"name": SEAT + "slice-a"}, False), "unmarked")
        self.assertEqual(workspacemark.seat_mark({"name": SEAT + "slice-a"}, True), "unchanged")
        self.assertEqual(workspacemark.seat_mark({"name": "slice-a"}, False), "unchanged")
        self.assertEqual(renamed, [SEAT + "slice-a", "slice-a"])

    def test_refuses_a_row_that_is_not_a_seats(self):
        for name in ("[orc] dom", "dom-orchestrator", "? [orc] dom", "? slice", "-x", SEAT + "? slice",
                     SEAT + "[orc] dom", SEAT, None):
            for waiting in (True, False):
                with self.assertRaises(workspacemark.Stop, msg=repr(name)):
                    workspacemark.seat_mark({"name": name}, waiting)

    def test_the_seat_mark_is_the_speech_balloon(self):
        self.assertEqual(workspacemark.SEAT_MARK.encode("utf-8"), b"\xf0\x9f\x92\xac ")


class ReconcileTests(SeatCase):
    """The orchestrator's turn end puts every seat row right from the core's `seats` line."""

    def holder_stop(self):
        return self.hook({"session_id": SESSION, "hook_event_name": "Stop"})

    def test_a_waiting_seat_is_marked_and_a_dead_seats_mark_is_stripped(self):
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt, "tags": ["dom"]},
                             {"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]},
                             {"id": "ws3", "name": SEAT + "old-seat", "worktreePath": self.wt + "3", "tags": ["dom"]}])
        seatwait.move(self.records, "seat-a", "waiting")
        self.holder_stop()
        self.assertEqual(self.rows(), {"ws1": "dom-orchestrator", "ws2": SEAT + "slice-a", "ws3": "old-seat"})
        seatwait.move(self.records, "seat-a", "idle")  # the check-in moved a dead seat's entry
        self.holder_stop()
        self.assertEqual(self.rows()["ws2"], "slice-a")

    def test_a_row_naming_an_untagged_workspace_is_left_alone(self):
        """`workspace=` of a roster row is text any session can write: the turn end renames only workspaces carrying
        this effort's tag (the tag its own workspace is named for)."""
        with open(os.path.join(self.records, "roster"), "a") as fh:
            fh.write("seat name=victim from=seat-v workspace=ws5\nretired name=gone workspace=ws6\n")
        seatwait.register(self.records, "seat-v", "victim-sess", "ask")
        seatwait.move(self.records, "seat-v", "waiting")
        seatwait.move(self.records, "seat-a", "waiting")
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt, "tags": ["dom"]},
                             {"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]},
                             {"id": "ws5", "name": "unrelated-work", "worktreePath": self.wt + "5"},
                             {"id": "ws6", "name": SEAT + "other-effort", "worktreePath": self.wt + "6",
                              "tags": ["other"]}])
        self.holder_stop()
        self.assertEqual(self.rows(), {"ws1": "dom-orchestrator", "ws2": SEAT + "slice-a", "ws5": "unrelated-work",
                                       "ws6": SEAT + "other-effort"})  # the tagged seat is marked; the others are not
        self.assertEqual([u[2] for u in self.updates()], ["ws2"])

    def test_an_own_workspace_with_no_tag_it_is_named_for_reconciles_nothing_and_says_so_once(self):
        seatwait.move(self.records, "seat-a", "waiting")
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt},
                             {"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]}])
        first = self.holder_stop()
        self.assertEqual(self.rows()["ws2"], "slice-a")
        self.assertIn("not kept in step", first)
        self.assertEqual(self.holder_stop(), "")  # once per session, reason and channel
        # control: a tagged own workspace says nothing about it
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt, "tags": ["dom"]},
                             {"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]}])
        self.assertNotIn("not kept in step", self.hook({"session_id": "other-session", "hook_event_name": "Stop"}))

    def test_the_note_is_not_used_up_when_the_mark_fails(self):
        """A transient Stop in the mark drops the note; the next turn end that completes still says it."""
        seatwait.move(self.records, "seat-a", "waiting")
        self.set_workspaces([{"id": "ws1", "name": "dom-orchestrator", "worktreePath": self.wt},
                             {"id": "ws2", "name": "slice-a", "worktreePath": self.wt + "2", "tags": ["dom"]}])
        real = workspacemark.mark
        data = json.dumps({"session_id": SESSION, "hook_event_name": "Stop"})

        def failing(*_a, **_k):
            raise workspacemark.Stop(1, "the rename failed", transient=True)
        self.patched(mark=failing, start_retrier=lambda *_: "started")
        workspacemark.run_holder(data, json.loads(data), workspacemark.core_bin(PARADEV, self.hook_env()) or "core",
                                 HOOK, self.hook_env())
        self.patched(mark=real)
        self.assertIn("not kept in step", self.holder_stop())

    def test_effort_rows_reads_the_tag_from_the_own_workspace_entry(self):
        listing = [{"id": "o", "name": "? [orc] dom", "tags": ["x", "dom"]}, {"id": "a", "name": "n", "tags": "dom, y"},
                   {"id": "b", "name": "n", "tags": ["dom2"]}, {"id": "c", "name": "n"}]
        self.assertEqual([e["id"] for e in workspacemark.effort_rows(listing, listing[0])], ["o", "a"])
        self.assertEqual(workspacemark.effort_rows(listing, listing[1]), [])  # not named for a tag
        self.assertEqual(workspacemark.effort_rows(listing, None), [])

    def test_the_orchestrators_own_mark_is_untouched(self):
        self.ask()
        self.holder_stop()
        self.assertEqual(self.rows()["ws1"], "? dom-orchestrator")
        self.holder_stop()
        self.assertEqual([u for u in self.updates() if u[2] == "ws1"], [["workspaces", "update", "ws1", "--local",
                                                                        "--name", "? dom-orchestrator", "--json"]])

    def test_one_list_serves_the_mark_and_the_reconcile(self):
        seatwait.move(self.records, "seat-a", "waiting")
        self.holder_stop()
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["workspaces", "list"]]), 1)

    def test_a_failing_row_never_stops_the_rest(self):
        seen = []

        def seat_mark(entry, waiting, timeout=60):
            seen.append(entry["id"])
            raise workspacemark.Stop(1, "the rename failed", transient=True)
        self.patched(seat_mark=seat_mark)
        listing = [{"id": "a", "name": "x"}, {"id": "b", "name": "y"}, {"id": "c", "name": "z"}]
        self.assertEqual(workspacemark.reconcile_seats({"a": True, "b": False}, listing), [])
        self.assertEqual(seen, ["a", "b"])

    def test_the_question_tools_hooks_do_not_reconcile(self):
        seatwait.move(self.records, "seat-a", "waiting")
        self.hook(self.form("PreToolUse"))
        self.assertEqual(self.rows()["ws2"], "slice-a")
        self.holder_stop()  # control: the turn end does
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")

    def test_a_reconcile_rename_makes_the_seat_look_again(self):
        self.seat_hook(self.seat_event("UserPromptSubmit", prompt="x"))
        seatwait.move(self.records, "seat-a", "waiting")  # what `orch-inbox waiting on` did
        self.seat_hook(self.bash("orch-inbox waiting on --dir x --from seat-a", session=SEAT_SESSION))
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")
        seatwait.move(self.records, "seat-a", "idle")  # the orchestrator's snapshot, read before the seat's ask
        self.holder_stop()
        self.assertEqual(self.rows()["ws2"], "slice-a")  # the stale snapshot stripped a waiting seat's mark
        seatwait.move(self.records, "seat-a", "waiting")
        self.seat_hook(self.seat_event("Stop"))  # the seat's own turn end puts it back
        self.assertEqual(self.rows()["ws2"], SEAT + "slice-a")

    def test_the_reconcile_gets_what_is_left_of_the_deadline(self):
        budgets = []
        self.patched(hook_sync=lambda *a, **k: (self.records, 0, None, {"ws2": True}),
                     entries=lambda **k: [{"id": "ws1", "name": "dom-orchestrator"}],
                     find=lambda listing, workspace: listing[0],
                     mark=lambda *a, **k: ("unchanged", "dom-orchestrator"),
                     reconcile_seats=lambda seats, listing, budget: budgets.append(budget) or [])
        data = json.dumps({"session_id": SESSION, "hook_event_name": "Stop"})
        for elapsed in (20, 1):
            ticks = iter([100, 100 + elapsed])
            self.patched(monotonic=lambda ticks=ticks: next(ticks))
            workspacemark.run_holder(data, json.loads(data), "core", HOOK, self.hook_env())
        self.assertEqual(budgets, [workspacemark.HOLDER_DEADLINE - 20, workspacemark.RECONCILE_BUDGET])

    def test_the_renames_share_one_budget(self):
        seen = []

        def seat_mark(entry, waiting, timeout=60):
            seen.append((entry["id"], timeout))
            return "marked"
        self.patched(seat_mark=seat_mark)
        ticks = iter([100, 100, 105, 107.5])
        listing = [{"id": "a", "name": "x"}, {"id": "b", "name": "y"}, {"id": "c", "name": "z"}]
        done = workspacemark.reconcile_seats({"a": True, "b": True, "c": True}, listing, budget=8,
                                             clock=lambda: next(ticks))
        self.assertEqual(seen, [("a", 8), ("b", 3)])  # c had half a second left: the next turn end takes it
        self.assertEqual(done, [("a", "marked"), ("b", "marked")])

    def test_no_seats_line_reconciles_nothing(self):
        self.assertEqual(workspacemark.reconcile_seats(None, [{"id": "ws2", "name": SEAT + "x"}]), [])


if __name__ == "__main__":
    unittest.main()

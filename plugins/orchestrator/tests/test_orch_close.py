"""Tests for `orch-close` (the orchestrator-paradev plugin's checked close and archive), as a subprocess.

`superset` is a stateful stub on PATH (the `test_reseat.py` pattern): it logs every call as a JSON line and keeps the
workspaces, terminals and panes in `state.json`; `panes close` ends the pane's terminal unless `--keep-terminal`,
`terminals close` disposes one, `workspaces archive` reports `deleted`/`failed`, `workspaces update --clear-tags` clears
the tags. `STUB_FAIL=<op>` makes an operation exit 1; `STUB_DISPOSE=<status>` changes what `terminals close` reports;
`STUB_ARCHIVE=failed` makes the archive report a failure; `STUB_BAD_JSON=<op>` prints garbage for an operation.
`STUB_TOUCH_ON_CLOSE=<path>` makes a pane or terminal close write that file; `STUB_SPAWN_ON_CLOSE=<tid>@<wid>` makes it
start a terminal there. A workspace or terminal row carries the
host's `createdAt` only when the state gives it one.
`sessions list` prints the state's `chats` rows of the workspace; `STUB_NO_CHAT_RUNTIME=1` makes it fail the way a host
with no chat runtime does, and `STUB_CHATS_RAW=<json>` prints that text instead. The state's `late` keys replace its own
once a terminal's screen was read (what changes after the archive's judgement), and its `fail` lists operations that fail.
`orch-roster` and `orch-inbox` are the real core commands, run against a temp records folder. Nothing here touches a
real workspace. A terminal with a `workspace` is listed only in that workspace; an archived workspace leaves `workspaces
list`. The stub's archive leaves the worktree folder on disk, as the host archive of CLI 2.0.19 does; `STUB_REMOVE_TREE=1`
makes it remove the folder (and the git entry) the way an older CLI did. The branch tests put a fake `gh` on PATH and
run against temp git repos (a bare repo is their remote), so no real branch is touched.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gitfix  # the path insert above comes first
CORE = os.path.dirname(HERE)
CORE_BIN = os.path.join(CORE, "bin")
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
ORCH_CLOSE = os.environ.get("ORCH_CLOSE_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-close")

WS_OWN, WS_SEAT, WS_OTHER, WS_SWEPT = "ws-own", "ws-seat", "ws-other", "ws-swept"
T_OWN, T_SEAT, T_UNSHOWN, T_OTHER = "t-own", "t-seat", "t-unshown", "t-other"
TOKEN = "t" * 32

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, subprocess, sys
    d = os.environ["STUB_DIR"]
    args = sys.argv[1:]
    with open(os.path.join(d, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    def opt(name):
        return args[args.index(name) + 1] if name in args else None
    def load():
        with open(os.path.join(d, "state.json")) as fh:
            return json.load(fh)
    def save(state):
        with open(os.path.join(d, "state.json"), "w") as fh:
            json.dump(state, fh)
    op = " ".join(args[:2])
    if os.environ.get("STUB_FAIL") == op:
        sys.stderr.write(os.environ.get("STUB_FAIL_TEXT", "error: %s failed\n" % op))
        sys.exit(1)
    if os.environ.get("STUB_BAD_JSON") == op:
        sys.stdout.write("not json{")
        sys.exit(0)
    st = load()
    if op in st.get("fail", []):
        sys.stderr.write("error: %s failed\n" % op)
        sys.exit(1)
    if op in ("panes close", "terminals close") and os.environ.get("STUB_TOUCH_ON_CLOSE"):
        with open(os.environ["STUB_TOUCH_ON_CLOSE"], "w") as fh:  # an agent writing as its terminal closes
            fh.write("late")
    if op in ("panes close", "terminals close") and os.environ.get("STUB_SPAWN_ON_CLOSE"):
        tid, wid = os.environ["STUB_SPAWN_ON_CLOSE"].split("@")  # a terminal started in the workspace meanwhile
        st["terminals"][tid] = {"exited": False, "workspace": wid, "createdAt": 1}
    if op == "workspaces list":
        print(json.dumps([w for w in st["workspaces"] if w["id"] not in st["archived"]]))
    elif op == "terminals list":
        wid = opt("--workspace")
        print(json.dumps({"sessions": [dict(v, terminalId=k) for k, v in st["terminals"].items()
                                       if v.get("workspace", wid) == wid]}))
        if st.get("read") and "late" in st:  # the archive's listing after its screen read is the last fact it judges
            st.update(st.pop("late"))
            save(st)
    elif op == "panes list":
        panes = [{"id": p["id"], "kind": p.get("kind", "terminal"), "terminalId": p.get("terminalId")} for p in st["panes"]]
        print(json.dumps({"activeTabId": None, "tabs": [{"id": "tab-1", "panes": panes}], "sidebar": {"tabs": []}}))
    elif op == "panes close":
        pid = opt("--pane")
        pane = [p for p in st["panes"] if p["id"] == pid]
        st["panes"] = [p for p in st["panes"] if p["id"] != pid]
        if pane and pane[0].get("terminalId") and "--keep-terminal" not in args:
            st["terminals"].pop(pane[0]["terminalId"], None)
        save(st)
        print(json.dumps({"closed": pid}))
    elif op == "terminals close":
        st["terminals"].pop(opt("--terminal"), None)
        save(st)
        print(json.dumps({"status": os.environ.get("STUB_DISPOSE", "disposed")}))
    elif op == "workspaces archive":
        wid = args[2]
        if os.environ.get("STUB_ARCHIVE") == "failed":
            print(json.dumps({"deleted": [], "failed": [{"id": wid, "error": "busy"}]}))
        else:
            st["archived"].append(wid)
            save(st)
            if os.environ.get("STUB_REMOVE_TREE"):  # an older CLI's archive removed the worktree folder and its entry
                path = [w for w in st["workspaces"] if w["id"] == wid][0]["worktreePath"]
                common = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                        capture_output=True, text=True).stdout.strip()
                subprocess.run(["git", "-C", common, "worktree", "remove", "--force", path], capture_output=True)
            print(json.dumps({"deleted": [{"id": wid}], "failed": []}))
    elif op == "workspaces update":
        for w in st["workspaces"]:
            if w["id"] == args[2] and "--clear-tags" in args:
                w["tags"] = []
        save(st)
        print(json.dumps({"ok": True}))
    elif op == "sessions list":
        if os.environ.get("STUB_NO_CHAT_RUNTIME"):
            sys.stderr.write("Error: ACP chat sessions are not available on this host. Update host-service.\n")
            sys.exit(1)
        if os.environ.get("STUB_CHATS_RAW"):
            print(os.environ["STUB_CHATS_RAW"])
        else:
            wid = opt("--workspace")
            print(json.dumps([c for c in st.get("chats", []) if c.get("workspace", wid) == wid]))
    elif op == "terminals read":
        print(json.dumps({"text": st.get("screens", {}).get(opt("--terminal"), "")}))
        stamp = st.pop("restarted", None)  # the first touch after a host restart stamps the terminal again
        if stamp:
            st["terminals"][opt("--terminal")]["createdAt"] = stamp
        st["read"] = True
        save(st)
    else:
        sys.stderr.write("stub: unexpected call %r\n" % args)
        sys.exit(99)
''').lstrip()


class CloseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # every git here, the CLI under test's too (self.env copies os.environ below), runs with maintenance off
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": gitfix.no_maintenance_config()})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stub = os.path.join(self.tmp, "stub")
        os.mkdir(self.stub)
        path = os.path.join(self.stub, "superset")
        with open(path, "w") as fh:
            fh.write(STUB)
        os.chmod(path, 0o755)
        self.dir = os.path.join(self.tmp, "records")
        os.mkdir(self.dir)
        self.env = dict(os.environ, HOME=self.tmp, CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "cfg"), STUB_DIR=self.stub,
                        PATH=os.pathsep.join([self.stub, CORE_BIN, os.environ.get("PATH", "")]),
                        SUPERSET_WORKSPACE_ID=WS_OWN, SUPERSET_TERMINAL_ID=T_OWN)
        for key in ("CLAUDE_CODE_SESSION_ID", "STUB_FAIL", "STUB_DISPOSE", "STUB_ARCHIVE", "STUB_BAD_JSON",
                    "STUB_NO_CHAT_RUNTIME", "STUB_CHATS_RAW", "STUB_FAIL_TEXT", "STUB_TOUCH_ON_CLOSE",
                    "STUB_SPAWN_ON_CLOSE"):
            self.env.pop(key, None)
        self.trees = {}
        for name in (WS_SEAT, WS_SWEPT, WS_OTHER, WS_OWN):
            tree = os.path.join(self.tmp, "tree-" + name)
            os.mkdir(tree)
            subprocess.run(["git", "init", "-q", tree], check=True, capture_output=True)
            self.trees[name] = tree
        self.state = {
            "workspaces": [
                {"id": WS_OWN, "name": "dom-orchestrator", "tags": ["dom"], "worktreePath": self.trees[WS_OWN]},
                {"id": WS_SEAT, "name": "dom-seat", "tags": ["dom"], "worktreePath": self.trees[WS_SEAT]},
                {"id": WS_SWEPT, "name": "dom-swept", "tags": ["dom"], "worktreePath": self.trees[WS_SWEPT]},
                {"id": WS_OTHER, "name": "else-seat", "tags": ["else"], "worktreePath": self.trees[WS_OTHER]}],
            "terminals": {T_OWN: {"exited": False, "workspace": WS_OWN},
                          T_SEAT: {"exited": False, "workspace": WS_SEAT, "title": "seat"},
                          T_UNSHOWN: {"exited": False, "workspace": WS_SEAT},
                          T_OTHER: {"exited": False, "workspace": WS_OTHER}},
            "panes": [{"id": "pane-seat", "terminalId": T_SEAT, "kind": "terminal"}],
            "archived": []}
        self.save_state()
        self.core("orch-inbox", "address", "set", "--dir", self.dir, "--token", TOKEN, "--epoch", "0", "--state",
                  "online", "--name", "orch")
        self.core("orch-roster", "--dir", self.dir, "me", "--name", "orch", "--terminal", T_OWN, "--workspace", WS_OWN)
        self.core("orch-roster", "--dir", self.dir, "add", "seat-x", "from=orch", "workspace=" + WS_SEAT,
                  "terminal=" + T_SEAT)

    def core(self, name, *args):
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, name)] + list(args), capture_output=True,
                              text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, "%s %s: %s" % (name, args, proc.stderr))
        return proc

    def save_state(self):
        with open(os.path.join(self.stub, "state.json"), "w") as fh:
            json.dump(self.state, fh)

    def load_state(self):
        with open(os.path.join(self.stub, "state.json")) as fh:
            return json.load(fh)

    def close_address(self):
        self.core("orch-inbox", "address", "set", "--dir", self.dir, "--token", TOKEN, "--epoch", "1", "--state",
                  "closed")

    def close(self, *args, token=True, env=None):
        argv = [sys.executable, ORCH_CLOSE, "--dir", self.dir] + (["--token", TOKEN] if token else []) + list(args)
        return subprocess.run(argv, capture_output=True, text=True, env=env or self.env, timeout=120)

    def calls(self):
        path = os.path.join(self.stub, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def mutating(self):
        """The calls that close, archive or update, in order."""
        return [c for c in self.calls() if c[:2] in (["panes", "close"], ["terminals", "close"],
                                                     ["workspaces", "archive"], ["workspaces", "update"])]

    def seat_terminals_exited(self):
        """The order the close-out documents: the seat's terminals are closed before its workspace is archived."""
        for tid in (T_SEAT, T_UNSHOWN):
            self.state["terminals"][tid]["exited"] = True
        self.save_state()

    def assertNoTraceback(self, proc):
        self.assertNotIn("Traceback", proc.stderr + proc.stdout)


class TerminalCloseTests(CloseCase):
    def test_a_seat_terminal_shown_in_a_pane_closes_by_the_pane_and_is_re_listed(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("closed: %s (pane pane-seat)" % T_SEAT, proc.stdout)
        self.assertEqual([c[:2] for c in self.mutating()], [["panes", "close"]])
        self.assertNotIn(T_SEAT, self.load_state()["terminals"])
        self.assertIn(["terminals", "list", "--workspace", WS_SEAT, "--local", "--json"], self.calls())

    def test_a_terminal_shown_only_by_a_chat_pane_is_closed_by_terminals_close_never_the_chat_pane(self):
        self.state["panes"] = [{"id": "pane-chat", "terminalId": T_SEAT, "kind": "chat"}]
        self.save_state()
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # the terminal is ended first; only the pane its close left dead is cleaned up after
        self.assertEqual([c[:2] for c in self.mutating()][0], ["terminals", "close"])

    def test_the_pane_form_closes_the_pane_and_its_terminal(self):
        proc = self.close("--workspace", WS_SEAT, "--pane", "pane-seat")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["panes", "close"]])

    def test_a_terminal_no_pane_shows_closes_with_terminals_close_and_disposed_is_checked(self):
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "terminal=" + T_UNSHOWN)
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_UNSHOWN)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["terminals", "close"]])
        self.assertIn("closed: %s (terminal close)" % T_UNSHOWN, proc.stdout)

    def test_a_status_that_is_not_disposed_is_exit_6(self):
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "terminal=" + T_UNSHOWN)
        env = dict(self.env, STUB_DISPOSE="pending")
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_UNSHOWN, env=env)
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertIn("not disposed", proc.stderr)

    def test_a_close_that_fails_is_exit_1_in_one_line(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, env=dict(self.env, STUB_FAIL="panes close"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)
        self.assertNoTraceback(proc)

    def test_malformed_json_from_a_listing_is_exit_1_with_no_traceback(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, env=dict(self.env, STUB_BAD_JSON="panes list"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)
        self.assertEqual(self.mutating(), [])

    def test_another_efforts_terminal_with_a_valid_token_is_refused_and_nothing_runs(self):
        proc = self.close("--workspace", WS_OTHER, "--terminal", T_OTHER)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("refused: ", proc.stdout)
        self.assertIn("partner: ! superset terminals close --workspace %s --local --terminal %s --json" % (
            WS_OTHER, T_OTHER), proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_the_own_terminal_is_refused(self):
        proc = self.close("--workspace", WS_OWN, "--terminal", T_OWN)
        self.assertEqual(proc.returncode, 3, proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_a_missing_or_wrong_token_is_refused(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, token=False)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        argv = [sys.executable, ORCH_CLOSE, "--dir", self.dir, "--token", "w" * 32, "--workspace", WS_SEAT,
                "--terminal", T_SEAT]
        proc = subprocess.run(argv, capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_a_reseating_address_refuses(self):
        self.core("orch-inbox", "address", "set", "--dir", self.dir, "--token", TOKEN, "--epoch", "1", "--state",
                  "reseating", "--bound-minutes", "20")
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_dry_run_prints_the_verdict_and_closes_nothing(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("allowed: ", proc.stdout)
        self.assertEqual(self.mutating(), [])
        proc = self.close("--workspace", WS_OTHER, "--terminal", T_OTHER, "--dry-run")
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(self.mutating(), [])

    def test_a_launch_row_makes_its_one_terminal_closable_in_the_workspace_it_names(self):
        self.state["terminals"]["t-launched"] = {"exited": False}
        self.state["terminals"]["t-launched-2"] = {"exited": False}
        self.save_state()
        self.core("orch-roster", "--dir", self.dir, "launched", "t-launched", "of=orch", "workspace=" + WS_OTHER)
        proc = self.close("--workspace", WS_OTHER, "--terminal", "t-launched")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc = self.close("--workspace", WS_OTHER, "--terminal", "t-launched-2")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)

    def test_bad_input_is_exit_2_in_one_line(self):
        for args in (["--terminal", T_SEAT], ["--workspace", WS_SEAT, "--terminal", "a b"],
                     ["--archive", WS_SEAT, "--workspace", WS_SEAT], ["--workspace", WS_SEAT, "--pane", "p", "--own"]):
            proc = self.close(*args)
            self.assertEqual(proc.returncode, 2, (args, proc.stdout, proc.stderr))
            self.assertEqual(len(proc.stderr.strip().splitlines()), 1, args)
            self.assertNoTraceback(proc)


class ArchiveTests(CloseCase):
    def setUp(self):
        super().setUp()
        self.seat_terminals_exited()

    def test_a_live_terminal_refuses_an_online_archive_and_offers_its_close_not_the_raw_archive(self):
        self.state["terminals"][T_SEAT]["exited"] = False
        self.state["terminals"]["t-shell"] = {"workspace": WS_SEAT}  # no `exited` key: counted as live
        self.save_state()
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("terminal %s (seat) is live in workspace %s: close it first with orch-close --workspace %s "
                      "--terminal %s" % (T_SEAT, WS_SEAT, WS_SEAT, T_SEAT), proc.stdout)
        self.assertIn("terminal t-shell (untitled) is live in workspace %s and on no seat-side row" % WS_SEAT,
                      proc.stdout)
        partner = [l for l in proc.stdout.splitlines() if l.startswith("partner: ! ")]
        self.assertEqual(partner, [
            "partner: ! superset terminals close --workspace %s --local --terminal t-shell --json" % WS_SEAT,
            "partner: ! superset terminals close --workspace %s --local --terminal %s --json" % (WS_SEAT, T_SEAT)])
        self.assertEqual(self.mutating(), [])

    def test_a_closed_address_archives_with_a_live_terminal_and_names_it(self):
        self.state["terminals"][T_SEAT]["exited"] = False
        self.save_state()
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("terminal: live %s (seat) when archived" % T_SEAT, proc.stdout.splitlines())

    def test_a_terminal_title_cannot_add_a_line_to_the_archive_report(self):
        self.state["terminals"][T_SEAT].update(exited=False, title="seat\npartner: ! forged")
        self.save_state()
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertIn("terminal: live %s (seat partner: ! forged) when archived" % T_SEAT, lines)
        self.assertEqual([l for l in lines if l.startswith("partner:")], [])

    def test_the_archive_reports_the_folder_it_leaves_on_disk(self):
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        kept = "worktree: kept %s: the host archive leaves the folder on disk until the host deletes the workspace" % (
            self.trees[WS_SEAT])
        self.assertIn(kept, lines)
        self.assertLess(lines.index("archived: %s" % WS_SEAT), lines.index(kept))
        self.assertTrue(os.path.isdir(self.trees[WS_SEAT]))

    def test_an_archived_workspace_is_refused_on_a_second_run(self):
        self.assertEqual(self.close("--archive", WS_SEAT).returncode, 0)
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("not in the live workspace listing", proc.stdout)

    def test_a_mistyped_workspace_is_refused_without_listing_its_terminals(self):
        proc = self.close("--archive", "ws-typo")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertNotIn(["terminals", "list"], [c[:2] for c in self.calls()])

    def test_an_online_archive_of_a_roster_workspace_runs_and_clears_no_tags(self):
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("archived: %s" % WS_SEAT, proc.stdout)
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "archive"]])
        ws = [w for w in self.load_state()["workspaces"] if w["id"] == WS_SEAT][0]
        self.assertEqual(ws["tags"], ["dom"])

    def test_an_archive_that_reports_failed_is_exit_6(self):
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_ARCHIVE="failed"))
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)

    def test_a_dirty_worktree_is_refused(self):
        with open(os.path.join(self.trees[WS_SEAT], "unsaved.txt"), "w") as fh:
            fh.write("work")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("uncommitted", proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_another_efforts_workspace_is_refused(self):
        proc = self.close("--archive", WS_OTHER)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_a_swept_workspace_on_no_row_is_refused_online_and_allowed_closed_with_no_token_and_tags_cleared_after(self):
        proc = self.close("--archive", WS_SWEPT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.close_address()
        proc = self.close("--archive", WS_SWEPT, token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "archive"], ["workspaces", "update"]])
        self.assertIn("--clear-tags", self.mutating()[1])

    def test_a_closed_folder_that_is_not_the_callers_refuses_the_tokenless_paths(self):
        self.close_address()
        env = dict(self.env, SUPERSET_WORKSPACE_ID="ws-someone-else")
        proc = self.close("--archive", WS_SWEPT, token=False, env=env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        env = dict(self.env)
        env.pop("SUPERSET_WORKSPACE_ID")
        proc = self.close("--archive", WS_SWEPT, token=False, env=env)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_own_clears_the_tags_before_the_archive_and_a_retry_after_cleared_tags_works(self):
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "update"], ["workspaces", "archive"]])
        # the retry: tags already cleared, the workspace still listed
        self.state = self.load_state()
        self.state["archived"] = []
        self.save_state()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_own_on_an_online_address_is_refused(self):
        proc = self.close("--archive", WS_OWN, "--own")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])


class ChatArchiveTests(CloseCase):
    """A chat session the host lists live in the workspace: refused online, printed on a closed address. Every read
    rule of `closerun.live_chats` has its case."""

    CHAT = {"sessionId": "c-1", "harness": "claude", "status": "idle", "live": True, "title": "a chat",
            "terminalId": "t-chat", "workspace": WS_SEAT}

    def setUp(self):
        super().setUp()
        self.seat_terminals_exited()

    def chats(self, *rows):
        self.state["chats"] = list(rows)
        self.save_state()

    def partner_lines(self, proc):
        return [l for l in proc.stdout.splitlines() if l.startswith("partner: ")]

    def test_a_live_chat_refuses_an_online_archive_and_offers_the_partner_its_close(self):
        self.chats(self.CHAT, dict(self.CHAT, sessionId="c-old", live=False), dict(self.CHAT, workspace=WS_OTHER,
                                                                                    sessionId="c-else"))
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("chat session c-1 (a chat) on terminal t-chat is listed live in workspace %s: your partner's to "
                      "close" % WS_SEAT, proc.stdout)
        self.assertNotIn("c-old", proc.stdout)
        self.assertEqual(self.partner_lines(proc), [
            "partner: ! superset sessions close --workspace %s --local --session c-1 --json" % WS_SEAT])
        self.assertIn(["sessions", "list", "--workspace", WS_SEAT, "--local", "--json", "--limit", "200"], self.calls())
        self.assertEqual(self.mutating(), [])

    def test_a_closed_address_archives_with_a_live_chat_and_names_it(self):
        self.chats(self.CHAT)
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("chat: live c-1 (a chat) on terminal t-chat when archived", proc.stdout.splitlines())

    def test_a_failed_chat_read_stops_an_online_archive_in_one_line(self):
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_FAIL="sessions list"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)
        self.assertIn("superset sessions list failed", proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_a_failed_chat_read_online_still_prints_a_cheaper_refusal_first(self):
        """The chat read's failure is raised only once the judge would allow, so a worktree holding work is named."""
        with open(os.path.join(self.trees[WS_SEAT], "unsaved.txt"), "w") as fh:
            fh.write("work")
        proc = self.close("--archive", WS_SEAT, "--dry-run", env=dict(self.env, STUB_FAIL="sessions list"))
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("the worktree of %s holds work the archive could lose" % WS_SEAT, proc.stdout)

    def test_a_failed_chat_read_on_a_closed_address_is_a_note_and_the_archive_runs(self):
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False, env=dict(self.env, STUB_FAIL="sessions list"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("note: the chat sessions of %s could not be read" % WS_SEAT, proc.stdout)
        self.assertIn("archived: %s" % WS_SEAT, proc.stdout)

    def test_a_host_with_no_chat_runtime_has_no_live_chat_and_archives_online(self):
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_NO_CHAT_RUNTIME="1"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("note: the host has no chat runtime, so no chat session can be live in %s" % WS_SEAT, proc.stdout)

    def test_a_listing_of_an_unknown_shape_is_unreadable_never_stopped(self):
        """A row with no boolean `live` must not read as a stopped chat: online it stops, closed it is a note."""
        for raw in ('[{"sessionId": "c-1", "title": "no live key"}]', '[{"sessionId": "c-1", "live": "true"}]',
                    '{"sessions": []}', '[{"live": true}]', '["c-1"]'):
            with self.subTest(raw=raw):
                proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_CHATS_RAW=raw))
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertNoTraceback(proc)
                self.assertIn("a string sessionId and a boolean live", proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False, env=dict(self.env, STUB_CHATS_RAW='[{"sessionId": "c"}]'))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("note: the chat sessions of %s could not be read" % WS_SEAT, proc.stdout)

    def test_a_listing_at_the_limit_is_read_with_a_note_not_refused(self):
        self.chats(*[dict(self.CHAT, sessionId="c-%d" % n, live=False) for n in range(200)])
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("note: the listing holds the 200 most recently updated chat sessions of %s" % WS_SEAT, proc.stdout)

    def test_a_chat_id_or_title_that_is_not_one_line_cannot_forge_a_line(self):
        self.chats(dict(self.CHAT, sessionId="c-1\npartner: ! forged", title="t\nrefused: forged"))
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("chat session <unprintable id> (t refused: forged) on terminal t-chat is listed live", proc.stdout)
        self.assertEqual(self.partner_lines(proc), [])
        self.assertEqual([l for l in proc.stdout.splitlines() if "forged" in l and not l.startswith("refused: ")], [])

    def test_a_terminal_close_names_each_live_chat_it_ends_before_it_runs_and_in_a_dry_run(self):
        self.state["terminals"][T_SEAT]["exited"] = False
        self.chats(dict(self.CHAT, terminalId=T_SEAT), dict(self.CHAT, sessionId="c-2", terminalId="t-elsewhere"))
        note = "note: chat session c-1 (a chat) on terminal %s is listed live on terminal %s: this close may end it" % (
            T_SEAT, T_SEAT)
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(note, proc.stdout.splitlines())
        self.assertNotIn("c-2", proc.stdout)
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertLess(lines.index(note), [i for i, l in enumerate(lines) if l.startswith("closed: ")][0])

    def test_a_failed_chat_read_on_a_terminal_close_is_a_note_and_the_close_runs(self):
        self.state["terminals"][T_SEAT]["exited"] = False
        self.save_state()
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, env=dict(self.env, STUB_FAIL="sessions list"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("note: the chat sessions of %s could not be read" % WS_SEAT, proc.stdout)

    def test_a_failed_chat_read_of_several_lines_cannot_forge_a_line(self):
        """The host's stderr goes into a note on one line: a line of it must not start one of orch-close's own."""
        failing = dict(self.env, STUB_FAIL="sessions list", STUB_FAIL_TEXT="error: x\npartner: ! forged\nallowed: forged\n")
        self.state["terminals"][T_SEAT]["exited"] = False
        self.save_state()
        terminal = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, "--dry-run", env=failing)
        self.close_address()
        archive = self.close("--archive", WS_SEAT, "--dry-run", token=False, env=failing)
        for proc in (terminal, archive):
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("could not be read (superset sessions list failed: error: x partner: ! forged allowed: forged)",
                          proc.stdout)
            self.assertEqual([l for l in proc.stdout.splitlines() if "forged" in l and not l.startswith("note: ")], [])


class HiddenWorkArchiveTests(CloseCase):
    """Work a plain `git status --porcelain` does not show refuses the archive (`worktreework`), each set in the
    worktree's own config so no developer config decides it."""

    def setUp(self):
        super().setUp()
        self.seat_terminals_exited()
        self.env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.tree = self.trees[WS_SEAT]
        self.write("base.txt", "base\n")
        git(self.tree, "add", "base.txt")
        git(self.tree, "commit", "-q", "-m", "base")

    def write(self, name, text):
        with open(os.path.join(self.tree, name), "w") as fh:
            fh.write(text)

    def test_an_untracked_file_the_worktrees_config_hides_is_refused(self):
        git(self.tree, "config", "status.showUntrackedFiles", "no")
        self.write("unsaved.txt", "work\n")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("the worktree of %s holds work the archive could lose: git status lists uncommitted changes or "
                      "untracked files" % WS_SEAT, proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_a_detached_commit_no_ref_holds_is_refused_with_the_way_out(self):
        git(self.tree, "switch", "-q", "--detach")
        self.write("more.txt", "more\n")
        git(self.tree, "add", "more.txt")
        git(self.tree, "commit", "-q", "-m", "more")
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("a detached HEAD holds 1 commit no branch or other ref holds: create a branch on it (git -C %s "
                      "branch <name>), then run again; switching away first leaves them on no ref, lost with the folder"
                      % self.tree, proc.stdout)

    def test_untracked_files_an_exclude_outside_the_tree_hides_are_a_note(self):
        with open(os.path.join(self.tree, ".git", "info", "exclude"), "a") as fh:
            fh.write("*.scratch\n")
        self.write("notes.scratch", "work\n")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("note: 1 untracked path in the worktree of %s is hidden by an exclude rule outside its .gitignore "
                      "files" % WS_SEAT, proc.stdout)


GH = textwrap.dedent(r"""
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.path.join(os.environ["STUB_DIR"], "gh.log"), "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    if os.environ.get("GH_FAIL"):
        sys.stderr.write("gh: no\n")
        sys.exit(1)
    print(json.dumps([{"number": int(n)} for n in os.environ.get("GH_PRS", "").split()]))
""").lstrip()


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@localhost", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@localhost", GIT_CONFIG_GLOBAL=gitfix.no_maintenance_config(), GIT_CONFIG_SYSTEM=os.devnull)
    proc = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise AssertionError("git %s: %s" % (args, proc.stderr))
    return proc.stdout.strip()


class BranchTests(CloseCase):
    """The branch step of an archive: a real repo with a bare remote, the seat's and the own workspace's worktrees
    linked to it, the archive stub removing the worktree, a fake `gh` for the pull request lookup."""

    SEAT_BRANCH, OWN_BRANCH = "feat/seat-work", "feat/own-work"

    def setUp(self):
        super().setUp()
        path = os.path.join(self.stub, "gh")
        with open(path, "w") as fh:
            fh.write(GH)
        os.chmod(path, 0o755)
        self.env["STUB_REMOVE_TREE"] = "1"
        self.remote = os.path.join(self.tmp, "remote.git")
        self.main = os.path.join(self.tmp, "main")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.main], check=True)
        git(self.main, "remote", "add", "origin", self.remote)
        self.commit(self.main, "base")
        git(self.main, "push", "-q", "origin", "main")
        git(self.main, "fetch", "-q", "origin")
        for ws, branch in ((WS_SEAT, self.SEAT_BRANCH), (WS_OWN, self.OWN_BRANCH)):
            shutil.rmtree(self.trees[ws])
            git(self.main, "worktree", "add", "-q", "-b", branch, self.trees[ws])
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "branch=" + self.SEAT_BRANCH)
        self.seat_terminals_exited()

    def commit(self, tree, name):
        with open(os.path.join(tree, name), "w") as fh:
            fh.write(name)
        git(tree, "add", name)
        git(tree, "commit", "-q", "-m", name)

    def push(self, ws, branch):
        git(self.trees[ws], "push", "-q", "origin", branch)

    def exists(self, branch):
        proc = subprocess.run(["git", "-C", self.main, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch],
                              capture_output=True, text=True)
        return proc.returncode == 0

    def gh_calls(self):
        path = os.path.join(self.stub, "gh.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def lines(self, proc):
        return proc.stdout.splitlines()

    def test_a_seat_archive_deletes_the_branch_after_the_archive_when_every_commit_is_on_a_remote(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = self.lines(proc)
        self.assertIn("branch: deleted %s" % self.SEAT_BRANCH, lines)
        self.assertLess(lines.index("archived: %s" % WS_SEAT), lines.index("branch: deleted %s" % self.SEAT_BRANCH))
        self.assertFalse(self.exists(self.SEAT_BRANCH))
        self.assertEqual(self.gh_calls(), [])  # the plain check was enough

    def test_a_seat_branch_with_a_unique_commit_is_kept_and_the_line_says_why(self):
        self.commit(self.trees[WS_SEAT], "only-here")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        kept = [l for l in self.lines(proc) if l.startswith("branch: kept ")]
        self.assertEqual(len(kept), 1, proc.stdout)
        self.assertTrue(kept[0].startswith("branch: kept %s: 1 commit" % self.SEAT_BRANCH), kept[0])
        self.assertTrue(self.exists(self.SEAT_BRANCH))
        self.assertIn(["workspaces", "archive", WS_SEAT, "--local", "--json"], self.calls())

    def squash_merged(self, pr="7"):
        self.commit(self.trees[WS_SEAT], "pr-work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        tip = git(self.trees[WS_SEAT], "rev-parse", "HEAD")
        git(self.remote, "update-ref", "refs/pull/%s/head" % pr, tip)
        self.commit(self.main, "squashed")
        git(self.main, "push", "-q", "origin", "main")
        git(self.remote, "update-ref", "-d", "refs/heads/" + self.SEAT_BRANCH)

    def test_a_squash_merged_branch_is_deleted_when_the_pr_is_found_by_branch_name(self):
        self.squash_merged()
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, GH_PRS="7"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: deleted %s" % self.SEAT_BRANCH, self.lines(proc))
        self.assertFalse(self.exists(self.SEAT_BRANCH))
        call = self.gh_calls()[0]
        self.assertEqual(call[:2], ["pr", "list"])
        self.assertEqual(call[call.index("--head") + 1], self.SEAT_BRANCH)

    def test_a_squash_merged_branch_is_kept_when_the_pr_lookup_fails_or_finds_nothing(self):
        self.squash_merged()
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, GH_FAIL="1"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: kept %s: 1 commit on no remote ref" % self.SEAT_BRANCH, self.lines(proc))
        self.assertTrue(self.exists(self.SEAT_BRANCH))

    def test_keep_branch_opts_out_and_says_so(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT, "--keep-branch")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: kept %s: --keep-branch" % self.SEAT_BRANCH, self.lines(proc))
        self.assertTrue(self.exists(self.SEAT_BRANCH))

    def test_keep_branch_without_archive_is_bad_input(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SEAT, "--keep-branch")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)

    def test_the_branch_is_read_from_the_worktree_when_the_row_names_none(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "branch=")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: deleted %s" % self.SEAT_BRANCH, self.lines(proc))

    def test_a_branch_a_second_worktree_still_has_checked_out_is_kept(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        second = os.path.join(self.tmp, "second")
        git(self.main, "worktree", "add", "-q", "--detach", second)
        git(second, "switch", "-q", "--ignore-other-worktrees", self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        kept = [l for l in self.lines(proc) if l.startswith("branch: kept ")]
        self.assertEqual(len(kept), 1, proc.stdout)
        self.assertIn(second, kept[0])
        self.assertTrue(self.exists(self.SEAT_BRANCH))

    def test_a_failed_archive_deletes_no_branch(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_ARCHIVE="failed"))
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertNotIn("branch:", proc.stdout)
        self.assertTrue(self.exists(self.SEAT_BRANCH))

    def test_a_dry_run_assesses_and_deletes_nothing(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("branch:", proc.stdout)
        self.assertTrue(self.exists(self.SEAT_BRANCH))

    def test_own_deletes_the_branch_after_the_tags_and_before_the_archive_when_safe(self):
        self.commit(self.trees[WS_OWN], "work")
        self.push(WS_OWN, self.OWN_BRANCH)
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = self.lines(proc)
        at = lines.index("branch: deleted %s" % self.OWN_BRANCH)
        self.assertLess(lines.index("tags cleared: %s" % WS_OWN), at)
        self.assertLess(at, lines.index("archived: %s" % WS_OWN))
        self.assertFalse(self.exists(self.OWN_BRANCH))
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "update"], ["workspaces", "archive"]])

    def test_own_with_a_unique_commit_prints_the_kept_line_first_and_archives_anyway(self):
        self.commit(self.trees[WS_OWN], "only-here")
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = self.lines(proc)
        kept = [i for i, l in enumerate(lines) if l.startswith("branch: kept %s: 1 commit" % self.OWN_BRANCH)]
        self.assertEqual(len(kept), 1, proc.stdout)
        self.assertLess(kept[0], lines.index("archived: %s" % WS_OWN))
        self.assertTrue(self.exists(self.OWN_BRANCH))

    def test_own_keeps_the_worktree_on_its_commit_when_the_branch_is_deleted(self):
        self.commit(self.trees[WS_OWN], "work")
        self.push(WS_OWN, self.OWN_BRANCH)
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False, env=dict(self.env, STUB_REMOVE_TREE=""))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(git(self.trees[WS_OWN], "branch", "--show-current"), "")

    def test_own_with_the_tag_clear_failing_deletes_no_branch_and_detaches_nothing(self):
        self.commit(self.trees[WS_OWN], "work")
        self.push(WS_OWN, self.OWN_BRANCH)
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False, env=dict(self.env, STUB_FAIL="workspaces update"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertTrue(self.exists(self.OWN_BRANCH))
        self.assertEqual(git(self.trees[WS_OWN], "branch", "--show-current"), self.OWN_BRANCH)

    def test_a_worktree_on_another_branch_than_the_row_names_keeps_the_row_s_branch(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        git(self.trees[WS_SEAT], "switch", "-q", "-c", "feat/other")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        kept = [l for l in self.lines(proc) if l.startswith("branch: kept ")]
        self.assertEqual(len(kept), 1, proc.stdout)
        self.assertIn("feat/other checked out", kept[0])
        self.assertTrue(self.exists(self.SEAT_BRANCH))

    def test_a_folder_the_archive_leaves_keeps_the_branch_and_says_whether_it_is_safe_to_delete(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_REMOVE_TREE=""))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: kept %s: its worktree at %s remains (every commit is on a remote ref: safe to delete "
                      "once the folder is gone)" % (self.SEAT_BRANCH, self.trees[WS_SEAT]), self.lines(proc))
        self.assertTrue(self.exists(self.SEAT_BRANCH))
        self.assertEqual(git(self.trees[WS_SEAT], "branch", "--show-current"), self.SEAT_BRANCH)

    def test_a_folder_the_archive_leaves_on_a_detached_head_does_not_hold_the_branch_so_it_is_deleted(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        git(self.trees[WS_SEAT], "switch", "-q", "--detach")
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_REMOVE_TREE=""))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("worktree: kept %s: the host archive leaves the folder on disk until the host deletes the "
                      "workspace" % self.trees[WS_SEAT], self.lines(proc))
        self.assertIn("branch: deleted %s" % self.SEAT_BRANCH, self.lines(proc))
        self.assertFalse(self.exists(self.SEAT_BRANCH))

    def test_a_folder_the_archive_leaves_with_a_unique_commit_keeps_the_branch_with_the_count(self):
        self.commit(self.trees[WS_SEAT], "only-here")
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_REMOVE_TREE=""))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: kept %s: its worktree at %s remains (1 commit on no remote ref)" % (
            self.SEAT_BRANCH, self.trees[WS_SEAT]), self.lines(proc))

    def test_a_folder_the_archive_removed_is_reported_gone(self):
        self.commit(self.trees[WS_SEAT], "work")
        self.push(WS_SEAT, self.SEAT_BRANCH)
        proc = self.close("--archive", WS_SEAT)
        self.assertIn("worktree: gone %s" % self.trees[WS_SEAT], self.lines(proc))

    def test_the_default_branch_is_never_deleted_even_with_every_commit_pushed(self):
        git(self.trees[WS_OWN], "switch", "-q", "--detach")
        git(self.main, "switch", "-q", "-c", "elsewhere")
        git(self.trees[WS_OWN], "switch", "-q", "main")
        self.close_address()
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("branch: kept main: the default branch is never deleted", self.lines(proc))
        self.assertTrue(self.exists("main"))


ROSTER_LOGGER = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.path.join(os.environ["STUB_DIR"], "roster.log"), "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
    os.execv(sys.executable, [sys.executable, os.path.join(os.environ["CORE_BIN_UNDER_TEST"], "orch-roster")]
             + sys.argv[1:])
''').lstrip()

WS_PROBE, T_PROBE, PROBE_BRANCH = "ws-probe", "t-probe", "probe/one"
PROBE_CREATED, PROBE_CREATED_MS = "2026-12-18T10:00:00.000Z", 1797588000000


class LaunchArchiveTests(CloseCase):
    """The launch route: a workspace on no roster row that this folder's launch rows name, made by one
    `workspaces create --agent` (its terminal started 110 ms after it), is archived on an online address once its launch
    terminals are closed, its worktree is clean and its branch holds no commit only there. `orch-roster` is wrapped so
    its calls are logged, then runs the real core command."""

    def setUp(self):
        super().setUp()
        self.seat_terminals_exited()
        path = os.path.join(self.stub, "orch-roster")
        with open(path, "w") as fh:
            fh.write(ROSTER_LOGGER)
        os.chmod(path, 0o755)
        self.env["CORE_BIN_UNDER_TEST"] = CORE_BIN
        self.remote = os.path.join(self.tmp, "remote.git")
        self.main = os.path.join(self.tmp, "main")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.main], check=True)
        git(self.main, "remote", "add", "origin", self.remote)
        self.add_file(self.main, "base")
        git(self.main, "push", "-q", "origin", "main")
        git(self.main, "fetch", "-q", "origin")
        self.tree = os.path.join(self.tmp, "tree-" + WS_PROBE)
        git(self.main, "worktree", "add", "-q", "-b", PROBE_BRANCH, self.tree)
        self.add_file(self.tree, "probe-work")
        git(self.tree, "push", "-q", "origin", PROBE_BRANCH)
        self.state["workspaces"].append({"id": WS_PROBE, "name": "dom-probe", "tags": ["dom"],
                                         "worktreePath": self.tree, "createdAt": PROBE_CREATED})
        self.state["terminals"][T_PROBE] = {"exited": False, "workspace": WS_PROBE, "title": "probe",
                                            "createdAt": PROBE_CREATED_MS + 110}
        self.state["panes"].append({"id": "pane-probe", "terminalId": T_PROBE, "kind": "terminal"})
        self.save_state()
        self.core("orch-roster", "--dir", self.dir, "launched", T_PROBE, "of=orch", "workspace=" + WS_PROBE)

    def add_file(self, tree, name):
        with open(os.path.join(tree, name), "w") as fh:
            fh.write(name)
        git(tree, "add", name)
        git(tree, "commit", "-q", "-m", name)

    def roster_calls(self):
        path = os.path.join(self.stub, "roster.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def assertRefused(self, proc, text):
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn(text, proc.stdout)
        self.assertEqual(self.mutating(), [])
        self.assertNoTraceback(proc)

    def test_the_launch_terminal_is_closed_then_the_workspace_archived(self):
        proc = self.close("--archive", WS_PROBE)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[0].startswith("allowed: workspace %s" % WS_PROBE), lines)
        self.assertIn("closed: %s (pane pane-probe)" % T_PROBE, lines)
        self.assertIn("archived: %s" % WS_PROBE, lines)
        self.assertEqual([l for l in lines if l.startswith("terminal: live")], [])  # it closed them before the archive
        self.assertEqual(self.mutating(), [["panes", "close", "--workspace", WS_PROBE, "--pane", "pane-probe", "--json"],
                                           ["workspaces", "archive", WS_PROBE, "--local", "--json"]])
        finds = [c for c in self.roster_calls() if c[:1] == ["find"]]
        self.assertIn(["find", "--workspace", WS_PROBE, "--except", self.dir], finds)
        self.assertIn(["find", "--terminal", T_PROBE, "--except", self.dir, "--root", self.tmp], finds)

    def test_a_dry_run_names_the_terminals_it_would_close_and_changes_nothing(self):
        proc = self.close("--archive", WS_PROBE, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("dry run: the archive would first close %s" % T_PROBE, proc.stdout)
        self.assertEqual(self.mutating(), [])
        self.assertEqual(self.load_state()["archived"], [])

    def test_the_planted_dirty_worktree_is_refused(self):
        with open(os.path.join(self.tree, "untracked"), "w") as fh:
            fh.write("x")
        self.assertRefused(self.close("--archive", WS_PROBE), "holds work the archive could lose")

    def test_the_planted_commit_only_on_the_probe_branch_is_refused(self):
        self.add_file(self.tree, "only-here")
        self.assertRefused(self.close("--archive", WS_PROBE), "branch %s has 1 commit on no remote ref" % PROBE_BRANCH)

    def test_a_reused_workspace_is_refused(self):
        self.state["terminals"][T_PROBE]["createdAt"] = PROBE_CREATED_MS + 60000
        self.save_state()
        self.assertRefused(self.close("--archive", WS_PROBE), "was started 60.0 s after workspace %s" % WS_PROBE)

    def test_a_terminal_close_first_leaves_the_archive_refused(self):
        proc = self.close("--workspace", WS_PROBE, "--terminal", T_PROBE)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc = self.close("--archive", WS_PROBE)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("lists no terminal", proc.stdout)
        self.assertNotIn(["workspaces", "archive", WS_PROBE, "--local", "--json"], self.calls())

    def test_the_planted_other_folder_naming_the_workspace_is_refused(self):
        other = os.path.join(self.tmp, "other-records")
        os.mkdir(other)
        with open(os.path.join(other, "roster"), "w") as fh:
            fh.write("seat name=a from=a terminal=t-x workspace=%s\n" % WS_PROBE)
        self.assertRefused(self.close("--archive", WS_PROBE), "match %s" % other)

    def test_a_listing_without_createdat_is_refused(self):
        del self.state["terminals"][T_PROBE]["createdAt"]
        self.save_state()
        self.assertRefused(self.close("--archive", WS_PROBE), "could not be read as terminals")

    def test_a_terminal_that_will_not_close_stops_before_the_archive(self):
        self.state["panes"] = [p for p in self.state["panes"] if p["id"] != "pane-probe"]
        self.save_state()
        proc = self.close("--archive", WS_PROBE, env=dict(self.env, STUB_DISPOSE="busy"))
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn(["workspaces", "archive", WS_PROBE, "--local", "--json"], self.calls())
        self.assertNoTraceback(proc)
        # nothing was closed, so a rerun can still take the launch route: no close-out pointer yet
        self.assertNotIn("close-out", proc.stdout + proc.stderr)

    def test_an_archive_that_fails_after_the_close_names_the_close_out_and_a_rerun_says_it_too(self):
        proc = self.close("--archive", WS_PROBE, env=dict(self.env, STUB_ARCHIVE="failed"))
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)
        self.assertIn("closed: %s" % T_PROBE, proc.stdout)
        self.assertIn("the effort's close-out archives it once the address is closed", proc.stdout + proc.stderr)
        again = self.close("--archive", WS_PROBE)
        self.assertEqual(again.returncode, 3, again.stdout + again.stderr)
        self.assertIn("lists no terminal", again.stdout)
        self.assertIn("the effort's close-out archives it once the address is closed", again.stdout)
        self.close_address()  # the route both messages name
        swept = self.close("--archive", WS_PROBE, token=False)
        self.assertEqual(swept.returncode, 0, swept.stdout + swept.stderr)
        self.assertIn("archived: %s" % WS_PROBE, swept.stdout)

    def test_work_written_as_the_terminal_closes_stops_before_the_archive(self):
        proc = self.close("--archive", WS_PROBE, env=dict(self.env, STUB_TOUCH_ON_CLOSE=os.path.join(self.tree, "late")))
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("not archived", proc.stderr + proc.stdout)
        self.assertIn("close-out archives it once the address is closed (copy out any work first)",
                      proc.stderr + proc.stdout)
        self.assertNotIn(["workspaces", "archive", WS_PROBE, "--local", "--json"], self.calls())

    def test_a_terminal_started_as_the_launch_terminal_closes_stops_before_the_archive(self):
        proc = self.close("--archive", WS_PROBE, env=dict(self.env, STUB_SPAWN_ON_CLOSE="t-new@" + WS_PROBE))
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("lists t-new", proc.stderr + proc.stdout)
        self.assertNotIn(["workspaces", "archive", WS_PROBE, "--local", "--json"], self.calls())

    def test_a_seat_row_archive_never_asks_for_a_workspace_search(self):
        for tid in (T_SEAT, T_UNSHOWN):  # a listing the strict reader accepts, so a wrongly taken route would search
            self.state["terminals"][tid]["createdAt"] = PROBE_CREATED_MS
        self.save_state()
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([c for c in self.roster_calls() if "--workspace" in c and c[:1] == ["find"]], [])


# The setup route: stubs for the process probe. `ps` prints the state's `ps` rows and a row for its caller (orch-close
# itself, the own-pid control), and for `args=` the pids of the state's `daemons` as pty daemons; `lsof` answers the cwd
# and tty-holder questions from the state's `lsof` map.
PS_STUB = textwrap.dedent(r"""
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.path.join(os.environ["STUB_DIR"], "state.json")) as fh:
        st = json.load(fh)
    own = os.getppid()
    if sys.argv[-1] == "pid=,args=":
        print("%5d python3 orch-close" % own)
        for pid in st.get("daemons", []):
            print("%5d /App/MacOS/App /App/dist/main/pty-daemon.js --socket=/tmp/s" % pid)
        sys.exit(0)
    print("%5d     1 %5d %5d S+   ttys001    0:00.30 Mon Dec 21 21:00:00 2026     /usr/bin/python3" % (own, own, own))
    for row in st.get("ps", []):
        print(row)
""").lstrip()
LSOF_STUB = textwrap.dedent(r"""
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.path.join(os.environ["STUB_DIR"], "state.json")) as fh:
        st = json.load(fh)
    key = " ".join(sys.argv[1:])
    if key not in st.get("lsof", {}):
        sys.exit(1)
    sys.stdout.write(st["lsof"][key])
""").lstrip()
T_SETUP = "t-setup"
SETUP_WS_CREATED = "2026-12-21T20:09:26.015Z"
SETUP_CREATED_MS = 1797883766015 + 334
SETUP_SCREEN = "[u@h probe]$ sh ./setup.sh\nsetup-done\n[u@h probe]$ "


class SetupArchiveTests(CloseCase):
    """The setup route of an online archive: the seat's terminal is closed and the one live terminal left is the setup
    terminal the create recorded as the row's `setup_terminal=`. A real `sleep` stands in for the shell (its pid and
    cwd are real, so Linux reads its cwd from /proc); `ps` and `lsof` are stubs."""

    def setUp(self):
        super().setUp()
        self.seat_terminals_exited()
        for name, text in (("ps", PS_STUB), ("lsof", LSOF_STUB)):
            path = os.path.join(self.stub, name)
            with open(path, "w") as fh:
                fh.write(text)
            os.chmod(path, 0o755)
        self.shell = subprocess.Popen(["sleep", "300"], cwd=self.trees[WS_SEAT])
        self.addCleanup(self.shell.wait)
        self.addCleanup(self.shell.kill)
        pid = self.shell.pid
        for w in self.state["workspaces"]:
            if w["id"] == WS_SEAT:
                w["createdAt"] = SETUP_WS_CREATED
        self.state["terminals"][T_SETUP] = {"exited": False, "workspace": WS_SEAT, "createdAt": SETUP_CREATED_MS,
                                            "attached": False}
        for tid in (T_SEAT, T_UNSHOWN):  # the host gives every terminal a createdAt
            self.state["terminals"][tid]["createdAt"] = SETUP_CREATED_MS - 48
        self.state["ps"] = ["%5d   900 %5d %5d Ss+  ttys045    0:00.12 Mon Dec 21 20:09:26 2026     /bin/zsh"
                            % (pid, pid, pid)]
        self.state["lsof"] = {"-b -w -a -p %d -d cwd -Fn" % pid: "p%d\nfcwd\nn%s\n" % (pid, self.trees[WS_SEAT]),
                              "-w -t /dev/ttys045": "%d\n" % pid}
        self.state["screens"] = {T_SETUP: SETUP_SCREEN}
        self.state["daemons"] = [900]
        self.save_state()
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "setup_terminal=" + T_SETUP)

    def test_the_idle_setup_terminal_is_closed_then_the_workspace_archived(self):
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNoTraceback(proc)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[0].startswith("allowed: workspace %s" % WS_SEAT), lines)
        self.assertIn("closed: %s (terminal close)" % T_SETUP, lines)
        self.assertIn("archived: %s" % WS_SEAT, lines)
        self.assertEqual(self.mutating(), [
            ["terminals", "close", "--workspace", WS_SEAT, "--local", "--terminal", T_SETUP, "--json"],
            ["workspaces", "archive", WS_SEAT, "--local", "--json"]])

    def test_a_pane_showing_the_idle_setup_terminal_is_closed_through_the_pane(self):
        self.state["panes"].append({"id": "pane-setup", "terminalId": T_SETUP, "kind": "terminal"})
        self.save_state()
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("closed: %s (pane pane-setup)" % T_SETUP, proc.stdout.splitlines())
        self.assertEqual(self.mutating()[0], ["panes", "close", "--workspace", WS_SEAT, "--pane", "pane-setup", "--json"])
        self.assertEqual(self.mutating()[-1], ["workspaces", "archive", WS_SEAT, "--local", "--json"])

    def test_a_dry_run_names_the_close_and_changes_nothing(self):
        self.state["panes"].append({"id": "pane-setup", "terminalId": T_SETUP, "kind": "terminal"})
        self.save_state()
        proc = self.close("--archive", WS_SEAT, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("dry run: the archive would first close the setup terminal %s (through pane pane-setup)" % T_SETUP,
                      proc.stdout)
        self.assertEqual(self.mutating(), [])

    def assertRefused(self, proc, text):
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn(text, proc.stdout)
        self.assertIn("partner: ! superset terminals close --workspace %s --local --terminal %s --json"
                      % (WS_SEAT, T_SETUP), proc.stdout)
        self.assertEqual(self.mutating(), [])
        self.assertNoTraceback(proc)

    def late(self, word, **changes):
        """The archive with `changes` to the host once every fact it is judged on was read: refused right before the
        close, with nothing closed."""
        self.state["late"] = changes
        self.save_state()
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith("allowed: "), proc.stdout)  # judged on the facts as they were
        self.assertIn("the setup terminal %s was not closed: " % T_SETUP, proc.stderr)
        self.assertIn(word, proc.stderr)
        self.assertIn("run orch-close --archive %s again" % WS_SEAT, proc.stderr)
        self.assertIn("leave the roster row as it is", proc.stderr)
        self.assertEqual(self.mutating(), [])
        self.assertNoTraceback(proc)

    def terminals(self, **more):
        return dict(self.state["terminals"], **more)

    def test_a_host_restarted_since_the_create_moves_the_stamp_and_the_archive_still_runs(self):
        """The dry run's own screen read moves `createdAt`; the real run then reads the moved value."""
        self.state["restarted"] = SETUP_CREATED_MS + 4429166
        self.save_state()
        dry = self.close("--archive", WS_SEAT, "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertEqual(self.load_state()["terminals"][T_SETUP]["createdAt"], SETUP_CREATED_MS + 4429166)
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("archived: %s" % WS_SEAT, proc.stdout.splitlines())

    def test_the_real_runs_own_read_may_move_the_stamp(self):
        self.state["restarted"] = SETUP_CREATED_MS + 4429166
        self.save_state()
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("closed: %s (terminal close)" % T_SETUP, proc.stdout.splitlines())

    def test_a_shell_started_again_under_the_id_is_refused(self):
        self.state["terminals"][T_SETUP]["createdAt"] = SETUP_CREATED_MS + 4429166
        self.state["ps"] = [self.state["ps"][0].replace("20:09:26", "21:23:15")]
        self.save_state()
        self.assertRefused(self.close("--archive", WS_SEAT), "so its shell was started again, or the create started it")

    def test_the_creates_shell_beside_a_newer_one_under_a_second_daemon_is_refused(self):
        self.state["terminals"][T_SETUP]["createdAt"] = SETUP_CREATED_MS + 4429166
        self.state["ps"].append("99999   901 99999 99999 Ss+  ttys046    0:00.12 Mon Dec 21 20:40:00 2026     /bin/zsh")
        self.state["daemons"] = [900, 901]
        self.save_state()
        self.assertRefused(self.close("--archive", WS_SEAT), "2 pty daemons run (900, 901)")

    def test_the_last_look_checks_the_daemon_once_the_stamp_moved(self):
        self.state["terminals"][T_SETUP]["createdAt"] = SETUP_CREATED_MS + 4429166
        self.late("2 pty daemons run (900, 901)", daemons=[900, 901])

    def test_a_daemon_replaced_before_the_last_look_stops_the_close(self):
        self.state["terminals"][T_SETUP]["createdAt"] = SETUP_CREATED_MS + 4429166
        self.late("the pty daemon changed", daemons=[901],
                  ps=[self.state["ps"][0].replace("   900 ", "   901 ")])

    def test_a_setup_terminal_someone_opened_after_the_judgement_is_not_closed(self):
        shown = dict(self.state["terminals"][T_SETUP], attached=True)
        self.late("attached (true)", terminals=self.terminals(**{T_SETUP: shown}))

    def test_a_chat_started_after_the_judgement_stops_the_close(self):
        self.late("chat session chat-1", chats=[{"sessionId": "chat-1", "live": True, "title": "new"}])

    def test_a_terminal_started_after_the_judgement_stops_the_close(self):
        new = {"exited": False, "workspace": WS_SEAT, "createdAt": SETUP_CREATED_MS, "attached": False}
        self.late("live terminals changed", terminals=self.terminals(**{"t-new": new}))

    def test_a_setup_terminal_replaced_after_the_judgement_is_not_closed(self):
        other = dict(self.state["terminals"][T_SETUP], createdAt=SETUP_CREATED_MS + 1)
        self.late("live terminals changed", terminals=self.terminals(**{T_SETUP: other}))

    def test_a_command_run_in_it_after_the_judgement_stops_the_close(self):
        self.late("used CPU", ps=[self.state["ps"][0].replace("0:00.12", "0:00.13")])

    def test_a_listing_that_fails_after_the_judgement_stops_the_close(self):
        for op in ("terminals list", "sessions list"):
            with self.subTest(op):
                self.late("superset %s failed" % op, fail=[op])

    def test_a_host_with_no_chat_runtime_still_archives(self):
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_NO_CHAT_RUNTIME="1"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("archived: %s" % WS_SEAT, proc.stdout.splitlines())

    def test_an_attached_setup_terminal_is_refused(self):
        self.state["terminals"][T_SETUP]["attached"] = True
        self.save_state()
        self.assertRefused(self.close("--archive", WS_SEAT), "attached (true)")

    def test_a_listing_without_attached_is_refused(self):
        del self.state["terminals"][T_SETUP]["attached"]
        self.save_state()
        self.assertRefused(self.close("--archive", WS_SEAT), "attached (null)")

    def test_a_running_setup_script_is_refused(self):
        pid = self.shell.pid
        self.state["ps"] = ["%5d   900 %5d %5d Ss   ttys045    0:00.12 Mon Dec 21 20:09:26 2026     /bin/zsh"
                            % (pid, pid, pid + 1),
                            "%5d %5d %5d %5d S+   ttys045    0:00.01 Mon Dec 21 20:09:27 2026     /bin/sh"
                            % (pid + 1, pid, pid + 1, pid + 1)]
        self.save_state()
        self.assertRefused(self.close("--archive", WS_SEAT), "does not hold its tty's foreground")

    def test_unsent_text_at_the_prompt_is_refused(self):
        self.state["screens"] = {T_SETUP: SETUP_SCREEN + "rm -rf build"}
        self.save_state()
        self.assertRefused(self.close("--archive", WS_SEAT), "does not end at the prompt")

    def test_another_records_folder_naming_it_is_refused(self):
        other = os.path.join(self.tmp, "other-records")
        os.mkdir(other)
        with open(os.path.join(other, "roster"), "w") as fh:
            fh.write("seat name=a from=a terminal=%s\n" % T_SETUP)
        self.assertRefused(self.close("--archive", WS_SEAT), "another records folder names %s" % T_SETUP)

    def test_a_terminal_close_of_it_is_refused_and_names_the_archive(self):
        proc = self.close("--workspace", WS_SEAT, "--terminal", T_SETUP)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("orch-close --archive %s closes it" % WS_SEAT, proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_a_closed_address_closes_nothing_and_names_it_live(self):
        self.close_address()
        proc = self.close("--archive", WS_SEAT, token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("terminal: live %s (untitled) when archived" % T_SETUP, proc.stdout.splitlines())
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "archive"], ["workspaces", "update"]])

    def test_a_terminal_started_as_it_closes_stops_before_the_archive_and_names_the_rerun(self):
        proc = self.close("--archive", WS_SEAT, env=dict(self.env, STUB_SPAWN_ON_CLOSE="t-new@" + WS_SEAT))
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("lists t-new", proc.stderr + proc.stdout)
        self.assertIn("run orch-close --archive %s again" % WS_SEAT, proc.stderr + proc.stdout)
        self.assertNotIn(["workspaces", "archive", WS_SEAT, "--local", "--json"], self.calls())

    def test_a_row_without_setup_terminal_keeps_todays_refusal(self):
        self.core("orch-roster", "--dir", self.dir, "set", "seat-x", "setup_terminal=-")
        proc = self.close("--archive", WS_SEAT)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("terminal %s (untitled) is live in workspace %s and on no seat-side row: your partner's to close"
                      % (T_SETUP, WS_SEAT), proc.stdout)


WS_SESSION = "ws-session"
BRANCH_NONE = "branch: none: a session workspace has no project branch (its repository is its folder's own)"


class SessionArchiveTests(CloseCase):
    """The archive of a session workspace (`type: session`, `projectId: null` in the listing): its folder is a repository
    of its own, made like the host makes one (`main`, one empty-tree commit, no remote), so a commit there goes with the
    folder. The same commit in a project-shaped entry archives as it always has: the project path is the control."""

    def setUp(self):
        super().setUp()
        self.seat_terminals_exited()
        self.folder = os.path.join(self.tmp, "sessions", "dom-watch")
        os.makedirs(self.folder)
        git(self.folder, "init", "-q", "-b", "main")
        git(self.folder, "commit", "-q", "--allow-empty", "-m", "Initial commit")
        self.entry = {"id": WS_SESSION, "name": "dom-watch", "tags": ["dom"], "worktreePath": self.folder,
                      "type": "session", "projectId": None, "branch": "main"}
        self.state["workspaces"].append(self.entry)
        self.save_state()
        self.core("orch-roster", "--dir", self.dir, "add", "watch", "from=watch", "workspace=" + WS_SESSION,
                  "worktree=" + self.folder)

    def plant_commit(self, folder=None):
        folder = folder or self.folder
        with open(os.path.join(folder, "notes.md"), "w") as fh:
            fh.write("the only copy\n")
        git(folder, "add", "notes.md")
        git(folder, "commit", "-q", "-m", "notes")

    def reshape(self, **fields):
        """Replace the session entry's listing fields (a key given as None is removed)."""
        for key, value in fields.items():
            if value is None:
                self.entry.pop(key, None)
            else:
                self.entry[key] = value
        self.state["workspaces"] = [w for w in self.state["workspaces"] if w["id"] != WS_SESSION] + [self.entry]
        self.save_state()

    def branch_lines(self, proc):
        return [l for l in proc.stdout.splitlines() if l.startswith("branch:")]

    def test_a_folder_as_the_host_made_it_archives_with_no_branch_step(self):
        proc = self.close("--archive", WS_SESSION)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertIn("allowed: workspace %s carries tag dom, is on a roster row, and its session folder holds nothing "
                      "beyond the host's empty first commit" % WS_SESSION, lines)
        self.assertIn("archived: %s" % WS_SESSION, lines)
        self.assertIn("worktree: kept %s: the host archive leaves the folder on disk until the host deletes the "
                      "workspace" % self.folder, lines)
        self.assertEqual(self.branch_lines(proc), [BRANCH_NONE])
        self.assertEqual(git(self.folder, "branch", "--list", "main"), "* main")

    def test_a_commit_in_the_folder_refuses_the_archive_and_nothing_runs(self):
        self.plant_commit()
        proc = self.close("--archive", WS_SESSION, "--dry-run")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("refused: the session folder of %s holds work the archive could lose: the session folder's own "
                      "repository holds 2 commits" % WS_SESSION, proc.stdout)
        proc = self.close("--archive", WS_SESSION)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.mutating(), [])

    def test_the_same_commit_in_a_project_shaped_entry_archives_as_before(self):
        self.plant_commit()
        self.reshape(type="worktree", projectId="project-1")
        proc = self.close("--archive", WS_SESSION)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("and its worktree is clean", proc.stdout)
        self.assertNotIn(BRANCH_NONE, proc.stdout)

    def test_an_entry_with_no_type_but_a_null_project_is_read_as_a_session(self):
        self.plant_commit()
        self.reshape(type=None)
        proc = self.close("--archive", WS_SESSION)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("session folder", proc.stdout)

    def test_a_session_type_with_no_project_key_is_read_as_a_session(self):
        self.plant_commit()
        self.reshape(projectId=None)
        self.assertEqual(self.close("--archive", WS_SESSION).returncode, 3)

    def test_an_entry_with_neither_key_takes_the_project_path(self):
        self.plant_commit()
        self.reshape(type=None, projectId=None)
        self.assertEqual(self.close("--archive", WS_SESSION).returncode, 0)

    def test_a_folder_another_listed_workspace_also_names_is_refused(self):
        for w in self.state["workspaces"]:
            if w["id"] == WS_SWEPT:
                w["worktreePath"] = self.folder
        self.save_state()
        proc = self.close("--archive", WS_SESSION)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("is also the folder of workspace %s" % WS_SWEPT, proc.stdout)
        self.assertEqual(self.mutating(), [])

    def test_the_branch_step_is_skipped_even_where_it_would_delete(self):
        """A pushed branch at the first commit that the row names and the folder does not have checked out: the
        project branch step would delete it from the folder's repository; the session path never runs it."""
        remote = os.path.join(self.tmp, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
        git(self.folder, "remote", "add", "origin", remote)
        git(self.folder, "branch", "side")
        git(self.folder, "push", "-q", "origin", "main", "side")
        self.core("orch-roster", "--dir", self.dir, "set", "watch", "branch=side")
        path = os.path.join(self.stub, "gh")
        with open(path, "w") as fh:
            fh.write(GH)
        os.chmod(path, 0o755)
        proc = self.close("--archive", WS_SESSION)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.branch_lines(proc), [BRANCH_NONE])
        self.assertEqual(git(self.folder, "branch", "--list", "side"), "side")

    def test_own_on_a_session_workspace_reads_its_folder(self):
        own = [w for w in self.state["workspaces"] if w["id"] == WS_OWN][0]
        own.update(type="session", projectId=None)
        self.save_state()
        git(self.trees[WS_OWN], "commit", "-q", "--allow-empty", "-m", "Initial commit")
        self.close_address()
        self.plant_commit(self.trees[WS_OWN])
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("refused: the session folder of %s holds work" % WS_OWN, proc.stdout)
        self.assertEqual(self.mutating(), [])
        git(self.trees[WS_OWN], "reset", "-q", "--hard", "HEAD~1")
        proc = self.close("--archive", WS_OWN, "--own", token=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.branch_lines(proc), [BRANCH_NONE])
        self.assertEqual([c[:2] for c in self.mutating()], [["workspaces", "update"], ["workspaces", "archive"]])


if __name__ == "__main__":
    unittest.main()

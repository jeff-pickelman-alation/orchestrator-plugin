"""Tests for `orch-close` (the orchestrator-paradev plugin's checked close and archive), as a subprocess.

`superset` is a stateful stub on PATH (the `test_reseat.py` pattern): it logs every call as a JSON line and keeps the
workspaces, terminals and panes in `state.json`; `panes close` ends the pane's terminal unless `--keep-terminal`,
`terminals close` disposes one, `workspaces archive` reports `deleted`/`failed`, `workspaces update --clear-tags` clears
the tags. `STUB_FAIL=<op>` makes an operation exit 1; `STUB_DISPOSE=<status>` changes what `terminals close` reports;
`STUB_ARCHIVE=failed` makes the archive report a failure; `STUB_BAD_JSON=<op>` prints garbage for an operation.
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

HERE = os.path.dirname(os.path.abspath(__file__))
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
        sys.stderr.write("error: %s failed\n" % op)
        sys.exit(1)
    if os.environ.get("STUB_BAD_JSON") == op:
        sys.stdout.write("not json{")
        sys.exit(0)
    st = load()
    if op == "workspaces list":
        print(json.dumps([w for w in st["workspaces"] if w["id"] not in st["archived"]]))
    elif op == "terminals list":
        wid = opt("--workspace")
        print(json.dumps({"sessions": [dict(v, terminalId=k) for k, v in st["terminals"].items()
                                       if v.get("workspace", wid) == wid]}))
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
    elif op == "terminals read":
        print(json.dumps({"text": ""}))
    else:
        sys.stderr.write("stub: unexpected call %r\n" % args)
        sys.exit(99)
''').lstrip()


class CloseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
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
        for key in ("CLAUDE_CODE_SESSION_ID", "STUB_FAIL", "STUB_DISPOSE", "STUB_ARCHIVE", "STUB_BAD_JSON"):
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
               GIT_COMMITTER_EMAIL="t@localhost", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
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


if __name__ == "__main__":
    unittest.main()

"""Tests for orch-seat-reseat (the orchestrator-paradev plugin's command that replaces a roster seat's session) and the
`screens` helpers its gate adds.

`superset` is a stateful stub on PATH. It logs every call as a JSON line and keeps the workspace in files: the live
terminals (`terminals list`), the panes (`panes list`), and per terminal a sequence of screens (`terminals read`
serves the next one and the last one repeats). `agents create` with the model check's sentinel model is rejected with
an accepted-model list, as the real launcher does; with a real model it adds a successor terminal. `panes close` ends
the pane's terminal and `terminals close` disposes one, as `docs/platform-notes.md` records. `STUB_FAIL` makes chosen
operations fail (`<op>` from the first call, `<op>@<n>` from the n-th); `panes-<n>.json`, when present, is the n-th
`panes list`'s layout. `orch-roster`, `orch-inbox` and `orch-continuation-lint` are the real core commands;
`orch-roster` sits behind a wrapper that fails a write naming a field in `STUB_ROSTER_FAIL` (an entry holding `=`: a
field that starts with it).

`ps` and `lsof` are stubs too, so no test can find, or resize, a real terminal: `ps` fails unless the test wrote
`ps.txt` (`ps-<n>.txt`: the n-th call only; `@@OWN@@` is the command's pid), `lsof` answers from `cwds.json` and
`holders.json`. A test of the redraw names a pty it owns (`ptyfix`), and `terminals read` serves `whole.json` once the
session on that pty has seen its size change.

Screens come from `fixtures/screens/` (see `test_own_workspace.py` for their provenance), with `@@CONTINUATION@@`
replaced by the test's continuation path. The successor's screens (`booting`, `landed`, `not landed`) are synthetic:
the banner and the input box as the A0 captures draw them, with the prompt above the box or in it.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
CORE_BIN = os.path.join(CORE, "bin")
PARADEV = os.path.join(os.path.dirname(CORE), "orchestrator-paradev")
SEAT_RESEAT = os.environ.get("ORCH_SEAT_RESEAT_UNDER_TEST") or os.path.join(PARADEV, "bin", "orch-seat-reseat")
SCREENS = os.path.join(HERE, "fixtures", "screens")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(PARADEV, "lib"))

import ptyfix
import paradevws
import screens
import seatreseat

WS = "11111111-aaaa-4aaa-8aaa-000000000001"
PRED = "bbbbbbbb-0000-4000-8000-000000000001"
SUCC = "bbbbbbbb-0000-4000-8000-000000000009"
OTHER = "bbbbbbbb-0000-4000-8000-000000000004"
PANE_PRED, PANE_PRED2, PANE_OTHER, PANE_DEAD = "pane-pred", "pane-pred-2", "pane-other", "pane-dead"
SEAT = "seat-x"
TOKEN = "t" * 32
MODEL = "claude-test-model-1"
SENTINEL = "__orch_probe_invalid__"
RULE = "─" * 120

EXIT_BAD, EXIT_REFUSED, EXIT_READBACK, EXIT_LAUNCH, EXIT_NOT_CLOSED, EXIT_FOLLOWUP = 2, 3, 4, 5, 6, 7

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys, time
    d = os.environ["STUB_DIR"]
    args = sys.argv[1:]
    with open(os.path.join(d, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    def opt(name):
        return args[args.index(name) + 1] if name in args else None
    def load(name):
        with open(os.path.join(d, name)) as fh:
            return json.load(fh)
    def save(name, data):
        with open(os.path.join(d, name), "w") as fh:
            json.dump(data, fh)
    def count(op):
        path = os.path.join(d, "count-" + op.replace(" ", "-"))
        n = int(open(path).read()) + 1 if os.path.exists(path) else 1
        open(path, "w").write(str(n))
        return n
    def fails(op):
        n = count(op)
        for spec in filter(None, os.environ.get("STUB_FAIL", "").split(",")):
            name, _, start = spec.partition("@")
            if name == op and n >= int(start or 1):
                return True
        return False
    def fail(op):
        sys.stderr.write("error: %s failed\n" % op)
        sys.exit(1)
    def panes_in(layout):
        for tab in layout["tabs"] + layout["sidebar"]["tabs"]:
            for pane in tab["panes"]:
                yield tab, pane
    def end_terminal(tid):
        state = load("terminals.json")
        if os.environ.get("STUB_CLOSE_KEEPS") != "1":
            state["sessions"] = [s for s in state["sessions"] if s["terminalId"] != tid]
        save("terminals.json", state)
    op = " ".join(args[:2])
    if args == ["--version"]:
        print(os.environ.get("STUB_VERSION", "2.0.13"))
        sys.exit(0)
    if op == "agents create":
        model = opt("--model")
        if model == "__orch_probe_invalid__" and os.environ.get("STUB_VERSION") == "2.0.20":
            os.environ["STUB_CHECK"] = "creates"  # CLI 2.0.20 validates nothing: the sentinel starts a session
        if model == "__orch_probe_invalid__":
            mode = os.environ.get("STUB_CHECK", "reject")
            if mode == "creates":
                print(json.dumps({"kind": "terminal", "sessionId": "term-probe", "label": "Claude"}))
                sys.exit(0)
            sys.stderr.write('Error: Unsupported model "%s" for Claude. Choose one of: haiku, claude-opus-5-5, '
                             'claude-test-model-1.\n' % model)
            sys.exit(1)
        time.sleep(float(os.environ.get("STUB_CREATE_SLEEP", "0")))
        if fails(op):
            fail(op)
        state = load("terminals.json")
        state["sessions"].append({"terminalId": os.environ["STUB_SUCC"], "workspaceId": opt("--workspace"),
                                  "createdAt": 1765000000000, "exited": False, "title": "Claude Code"})
        save("terminals.json", state)
        print(json.dumps({"kind": "terminal", "sessionId": os.environ["STUB_SUCC"], "label": "Claude"}))
        sys.exit(0)
    if op == "terminals wait":
        if os.environ.get("STUB_BANNER") == "hang":
            time.sleep(60)
        if fails(op):
            sys.stderr.write("timed out waiting for match\n")
            sys.exit(1)
        print(json.dumps({"terminalId": opt("--terminal"), "matched": "Claude Code v2"}))
        sys.exit(0)
    if op == "terminals list":
        if fails(op):
            fail(op)
        print(json.dumps(load("terminals.json")))
        sys.exit(0)
    if op == "workspaces list":
        if fails(op):
            fail(op)
        print(json.dumps([{"id": os.environ["STUB_WS"], "worktreePath": os.environ["STUB_WORKTREE"]}]))
        sys.exit(0)
    if op == "terminals read":
        tid = opt("--terminal")
        whole = os.path.exists(os.path.join(d, "resized")) and os.path.exists(os.path.join(d, "whole.json"))
        reads = load("whole.json" if whole else "reads.json")
        n = count(("whole-" if whole else "read-") + tid)
        if tid not in reads or fails(op):
            fail(op)
        screen = reads[tid][min(n, len(reads[tid])) - 1]
        print(json.dumps({"terminalId": tid, "cols": 120, "rows": 32, "text": screen}))
        sys.exit(0)
    if op == "terminals close":
        if fails(op):
            fail(op)
        end_terminal(opt("--terminal"))
        print(json.dumps({"terminalId": opt("--terminal"), "status": "disposed"}))
        sys.exit(0)
    if op == "panes list":
        if "--local" in args:
            sys.stderr.write("error: unknown option --local\n")
            sys.exit(2)
        if fails(op):
            fail(op)
        nth = "panes-%s.json" % open(os.path.join(d, "count-panes-list")).read()  # a layout for the n-th listing only
        print(json.dumps(load(nth if os.path.exists(os.path.join(d, nth)) else "panes.json")))
        sys.exit(0)
    if op == "panes close":
        if fails(op):
            fail(op)
        watch = os.environ.get("STUB_WATCH_DIR")
        if watch:  # what a test needs to have been written before the close
            with open(os.path.join(d, "close-saw.json"), "w") as fh:
                json.dump(sorted(os.listdir(watch)) if os.path.isdir(watch) else None, fh)
        layout = load("panes.json")
        gone = None
        for tab, pane in list(panes_in(layout)):
            if pane["id"] == opt("--pane"):
                gone = pane["terminalId"]
                tab["panes"].remove(pane)
        if gone is None:
            fail(op)
        save("panes.json", layout)
        end_terminal(gone)
        print(json.dumps({"paneId": opt("--pane"), "terminalId": gone}))
        sys.exit(0)
    if op == "workspaces open":
        if fails(op):
            fail(op)
        # STUB_NOLAYOUT: a workspace the app never opened. Opening it gives it a layout, and STUB_OPEN_SHOWS (a
        # terminal id) puts a pane on that terminal, as the app did when it opened a seat's workspace.
        open(os.path.join(d, "opened"), "w").write("1")
        shows = os.environ.get("STUB_OPEN_SHOWS")
        if shows:
            layout = load("panes.json")
            layout["tabs"].append({"id": "tab-open", "title": None, "active": False, "activePaneId": "pane-opened",
                                   "layout": {"type": "pane", "paneId": "pane-opened"},
                                   "panes": [{"id": "pane-opened", "kind": "terminal", "title": None,
                                              "terminalId": shows, "active": True, "terminalTitle": None,
                                              "agent": None}]})
            save("panes.json", layout)
        print(json.dumps({"workspaceId": opt("--workspace") or args[2]}))
        sys.exit(0)
    if op == "panes new-tab":
        late = int(os.environ.get("STUB_OPEN_LATE", "0"))  # the open takes effect only after this many more new-tabs
        if late and os.path.exists(os.path.join(d, "opened")) and count("late-new-tab") <= late:
            sys.stderr.write("This workspace has no pane layout in the desktop app yet. Open it there once, then "
                             "retry.\n")
            sys.exit(1)
        if os.environ.get("STUB_NOLAYOUT") in ("1", "stdout") and not os.path.exists(os.path.join(d, "opened")):
            message = "This workspace has no pane layout in the desktop app yet. Open it there once, then retry."
            if os.environ["STUB_NOLAYOUT"] == "stdout":  # a CLI that reports the error as JSON on stdout
                print(json.dumps({"error": message}))
            else:
                sys.stderr.write(message + "\n")
            sys.exit(1)
        if fails(op):
            fail(op)
        layout = load("panes.json")
        pid = "pane-new-" + opt("--terminal")[-4:]
        layout["tabs"].append({"id": "tab-new", "title": None, "active": False, "activePaneId": pid,
                               "layout": {"type": "pane", "paneId": pid},
                               "panes": [{"id": pid, "kind": "terminal", "title": None,
                                          "terminalId": opt("--terminal"), "active": True, "terminalTitle": None,
                                          "agent": {"id": "claude", "state": "starting"}}]})
        save("panes.json", layout)
        print(json.dumps({"paneId": pid, "tabId": "tab-new", "terminalId": opt("--terminal")}))
        sys.exit(0)
    if op == "panes focus":
        if fails(op):
            fail(op)
        print(json.dumps({"paneId": opt("--pane")}))
        sys.exit(0)
    sys.stderr.write("stub: unexpected call %r\n" % args)
    sys.exit(99)
''').lstrip()

PS_STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import os, sys
    d = os.environ["STUB_DIR"]
    count = os.path.join(d, "count-ps")
    n = int(open(count).read()) + 1 if os.path.exists(count) else 1
    open(count, "w").write(str(n))
    for name in ("ps-%d.txt" % n, "ps.txt"):
        if os.path.exists(os.path.join(d, name)):
            sys.stdout.write(open(os.path.join(d, name)).read().replace("@@OWN@@", str(os.getppid())))
            sys.exit(0)
    sys.stderr.write("ps: refused (test)\n")
    sys.exit(1)
''').lstrip()

LSOF_STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    args = sys.argv[1:]
    def load(name):
        path = os.path.join(os.environ["STUB_DIR"], name)
        return json.load(open(path)) if os.path.exists(path) else {}
    if "-p" in args:
        for pid in args[args.index("-p") + 1].split(","):
            if pid in load("cwds.json"):
                print("p%s\nfcwd\nn%s" % (pid, load("cwds.json")[pid]))
    else:
        print("\n".join(str(pid) for pid in load("holders.json").get(args[-1], [])))
''').lstrip()

# A wrapper in front of the real `orch-roster`: a `set` naming a field in STUB_ROSTER_FAIL fails, and every call is
# logged beside the superset calls so a test can read the order of both.
ROSTER_WRAPPER = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    args = sys.argv[1:]
    with open(os.path.join(os.environ["STUB_DIR"], "calls.log"), "a") as fh:
        fh.write(json.dumps(["orch-roster"] + args) + "\n")
    bad = [f for f in os.environ.get("STUB_ROSTER_FAIL", "").split(",") if f]
    if "set" in args and any(a.startswith(f if "=" in f else f + "=") for f in bad for a in args):
        sys.stderr.write("orch-roster: refused (test)\n")
        sys.exit(3)
    os.execv(sys.executable, [sys.executable, os.environ["REAL_ROSTER"]] + args)
''').lstrip()


def screen_text(name, path):
    with open(os.path.join(SCREENS, name), encoding="utf-8") as fh:
        text = fh.read().rstrip("\n")
    return text.replace("@@CONTINUATION@@", path)


BANNER = (" ▐▛███▛█   Claude Code v2.1.339\n▝▜██████▀  Opus 5.5 · Claude Max\n ▝▝   ▝▝   ~/worktrees/demo/feat/demo\n\n")
FOOTER = "  ⎇ feat/demo · 45k/1M (4%) · Opus 5.5\n  ⏵⏵ bypass permissions on (shift+tab to cycle)"


def successor_screen(path, where):
    """A successor's screen (synthetic, shaped as the A0 captures): `booting` (the banner and an empty box), `landed`
    (the prompt drawn above the box with its `❯ `, the session idle after it) or `in row` (the prompt typed into the
    input row, not submitted)."""
    prompt = "❯ Read %s and follow it." % path
    if where == "booting":
        return BANNER + RULE + "\n❯ \n" + RULE + "\n" + FOOTER
    if where == "landed":
        return BANNER + prompt + "\n\n⏺ Reading it.\n\n✻ Worked for 3s · done 9:00 AM\n\n" + RULE + "\n❯ \n" + RULE + \
            "\n" + FOOTER
    if where == "in row":
        return BANNER + RULE + "\n" + prompt + "\n" + RULE + "\n" + FOOTER
    raise ValueError(where)


def pane(pid, tid, agent=None):
    return {"id": pid, "kind": "terminal", "title": None, "terminalId": tid, "active": False, "terminalTitle": None,
            "agent": agent}


def layout(tabs):
    def tab(n, panes):
        return {"id": "tab-%d" % n, "title": None, "active": False, "activePaneId": None,
                "layout": {"type": "pane", "paneId": panes[0][0]} if panes else None,
                "panes": [pane(*p) for p in panes]}
    return {"activeTabId": None, "tabs": [tab(i, p) for i, p in enumerate(tabs)],
            "sidebar": {"open": False, "fullScreen": False, "activeTabId": None, "tabs": []}}


def focused(listing, pid):
    """`listing` with pane `pid` focused: the pane and its tab `active`, as `panes focus` leaves them."""
    for tab in listing["tabs"] + listing["sidebar"]["tabs"]:
        for p in tab["panes"]:
            if p["id"] == pid:
                tab["active"] = p["active"] = True
                tab["activePaneId"] = pid
                if tab in listing["tabs"]:
                    listing["activeTabId"] = tab["id"]
    return listing


def session(tid, exited=False, title="Claude Code"):
    return {"terminalId": tid, "workspaceId": WS, "createdAt": 1765000000000, "exited": exited, "exitCode": 0,
            "attached": False, "title": title, "customTitle": None}


class SeatReseatCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub = os.path.join(self.tmp, "stub")
        os.mkdir(self.stub)
        for name, text in (("superset", STUB), ("orch-roster", ROSTER_WRAPPER), ("ps", PS_STUB), ("lsof", LSOF_STUB)):
            path = os.path.join(self.stub, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace("/usr/bin/env python3", sys.executable, 1))
            os.chmod(path, 0o755)
        self.records = os.path.join(self.tmp, "records")
        os.mkdir(self.records)
        self.cont = os.path.join(self.tmp, "seat-x-CONTINUATION.md")
        self.write_continuation(valid=True)
        self.env = dict((k, v) for k, v in os.environ.items()
                        if not k.startswith(("STUB_", "SUPERSET_", "CLAUDE_PLUGIN_OPTION_")))
        self.env.update({
            # Any real `superset` stays off PATH, so a test can never reach it.
            "PATH": os.pathsep.join([self.stub, CORE_BIN] + [
                d for d in os.environ.get("PATH", "").split(os.pathsep)
                if d and not os.path.exists(os.path.join(d, "superset"))]),
            "STUB_DIR": self.stub, "STUB_SUCC": SUCC, "STUB_WS": WS, "STUB_WORKTREE": self.tmp, "REAL_ROSTER": os.path.join(CORE_BIN, "orch-roster"),
            "HOME": self.tmp, "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"),
        })
        self.cli("orch-inbox", "address", "set", "--dir", self.records, "--token", TOKEN, "--epoch", "0", "--state",
                 "online", "--name", "orch-example", "--ref", "a1a1a1")
        self.cli("orch-roster", "--dir", self.records, "add", SEAT, "from=%s" % SEAT, "workspace=%s" % WS,
                 "terminal=%s" % PRED, "model=claude-opus-5-5", "dispatched=2026-12-01T10:00:00Z")
        self.world()

    # --- setup helpers ---

    def cli(self, name, *args):
        proc = subprocess.run([sys.executable, os.path.join(CORE_BIN, name)] + list(args), capture_output=True,
                              text=True, env=getattr(self, "env", None))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def put(self, name, data):
        with open(os.path.join(self.stub, name), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def write_continuation(self, valid):
        template = subprocess.run(
            [sys.executable, os.path.join(CORE_BIN, "orch-continuation-lint"), "--print-template", "--kind", "seat"],
            capture_output=True, text=True, check=True).stdout
        lines = [("None." if valid else "") if line.startswith("<!--") else line for line in template.splitlines()]
        with open(self.cont, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def screen(self, name):
        return screen_text(name, self.cont)

    def dry(self, text, *extra):
        """The gate alone, repeatable inside one test: a full run replaces the row's terminal."""
        self.world(pred=[text, text])
        return self.run_cmd("--dry-run", *extra)

    def after_done(self, *extra):
        return self.screen("finished.txt").replace(DONE, DONE + "\n\n" + "\n".join(extra))

    screen_raw = screen  # a fixture with no continuation path in it; the name says the test does not rely on one

    def world(self, pred=None, succ=None, sessions=None, panes=None):
        """`pred`: the predecessor's screens in read order (default finished.txt); `succ`: the successor's."""
        self.put("terminals.json", {"sessions": sessions if sessions is not None else [session(PRED)]})
        self.put("panes.json", panes if panes is not None else layout([[(PANE_PRED, PRED)]]))
        self.put("reads.json", {PRED: pred or [self.screen("finished.txt")],
                                SUCC: succ or [successor_screen(self.cont, "landed")]})

    def run_cmd(self, *extra, base=True, env=None, timeout=60):
        args = [sys.executable, SEAT_RESEAT]
        if base:
            args += ["--dir", self.records, "--seat", SEAT, "--model", MODEL, "--continuation", self.cont, "--token",
                     TOKEN, "--no-seat-work", "--read-gap", "0", "--banner-timeout", "5", "--landed-timeout", "2"]
        e = dict(self.env)
        e.update(env or {})
        return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=timeout, env=e)

    def calls(self):
        path = os.path.join(self.stub, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh]

    def launches(self):
        return [c for c in self.calls() if c[:2] == ["agents", "create"] and c[c.index("--model") + 1] != SENTINEL]

    def ops(self):
        """The calls as short names, the model check and the roster's `show` left out."""
        out = []
        for c in self.calls():
            if c[:2] == ["agents", "create"] and c[c.index("--model") + 1] == SENTINEL or c == ["--version"]:
                continue
            if c[0] == "orch-roster":
                if c[3] == "set":
                    out.append("roster " + " ".join(f.split("=")[0] for f in c[5:]))
                continue
            tid = c[c.index("--terminal") + 1] if "--terminal" in c else None
            out.append(" ".join(c[:2]) + ({PRED: " pred", SUCC: " succ"}.get(tid, "") if tid else ""))
        return out

    def row(self):
        out = self.cli("orch-roster", "--dir", self.records, "show")
        for line in out.splitlines():
            if line.startswith("seat ") and " name=%s " % SEAT in line + " ":
                return dict(tok.split("=", 1) for tok in line.split()[1:])
        self.fail("no seat row")

    def assert_refused(self, proc, code, *words):
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        lines = [l for l in proc.stderr.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("orch-seat-reseat: "), lines[0])
        for word in words:
            self.assertIn(word, lines[0])
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.launches(), [], "a refusal launched a session")


class InputTests(SeatReseatCase):
    def test_unknown_seat_is_bad_input(self):
        proc = self.run_cmd("--seat", "nobody")
        self.assert_refused(proc, EXIT_BAD, "no seat row named nobody")

    def test_row_without_terminal_is_bad_input(self):
        self.cli("orch-roster", "--dir", self.records, "add", "seat-y", "from=seat-y", "workspace=%s" % WS)
        proc = self.run_cmd("--seat", "seat-y")
        self.assert_refused(proc, EXIT_BAD, "terminal=")

    def test_prefixed_model_bad_input(self):
        proc = self.run_cmd("--model", "us.anthropic.claude-opus-5-5-v1:0")
        self.assert_refused(proc, EXIT_BAD, "claude-opus-5-5")
        self.assertEqual(self.calls(), [])

    def test_model_rejected_bad_input(self):
        proc = self.run_cmd("--model", "claude-nope-1")
        self.assert_refused(proc, EXIT_BAD, "rejected", "claude-nope-1")

    def test_budget_over_cap_bad_input(self):
        proc = self.run_cmd("--launch-timeout", "300", "--banner-timeout", "200", "--landed-timeout", "60")
        self.assert_refused(proc, EXIT_BAD, "570")

    def test_budget_counts_the_retry_after_the_open(self):
        # 300 + 200 + 30 (the banner allowance) + 36 = 566, under the cap; the fallback's calls and sleeps push it over
        proc = self.run_cmd("--launch-timeout", "300", "--banner-timeout", "200", "--landed-timeout", "36")
        self.assert_refused(proc, EXIT_BAD, str(566 + paradevws.OPEN_ALLOWANCE), "open fallback %d" % paradevws.OPEN_ALLOWANCE)

    def test_accept_turn_needs_a_reason(self):
        proc = self.run_cmd("--accept-turn", "  ")
        self.assert_refused(proc, EXIT_BAD, "--accept-turn takes a reason")

    def test_missing_command_bad_input(self):
        env = {"PATH": os.pathsep.join([self.stub, os.path.dirname(sys.executable)])}  # no orch-inbox
        proc = self.run_cmd(env=env)
        self.assert_refused(proc, EXIT_BAD, "orch-inbox")

    def test_probe_that_starts_a_session_it_cannot_close_is_its_own_stop(self):
        proc = self.run_cmd(env={"STUB_CHECK": "creates", "STUB_FAIL": "terminals close"})
        self.assert_refused(proc, EXIT_BAD, "term-probe", "could not close it")
        self.assertNotIn("superset terminals close", proc.stderr)


class GateTests(SeatReseatCase):
    def test_no_seat_work_flag_refuses(self):
        args = [a for a in ("--dir", self.records, "--seat", SEAT, "--model", MODEL, "--continuation", self.cont,
                            "--token", TOKEN, "--read-gap", "0")]
        proc = self.run_cmd(*args, base=False)
        self.assert_refused(proc, EXIT_REFUSED, "--no-seat-work")

    def test_token_not_holder_refuses(self):
        proc = self.run_cmd("--token", "x" * 32)
        self.assert_refused(proc, EXIT_REFUSED, "does not hold the address")

    def test_address_reseating_refuses(self):
        self.cli("orch-inbox", "address", "set", "--dir", self.records, "--token", TOKEN, "--epoch", "1", "--state",
                 "reseating", "--bound-minutes", "20", "--prev-terminal", "term-orch")
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "reseating")

    def test_continuation_lint_fails_refuses(self):
        self.write_continuation(valid=False)
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "does not lint clean", "the first:")

    def test_lint_warn_is_printed_and_passes(self):
        with open(self.cont, encoding="utf-8") as fh:
            text = fh.read()
        with open(self.cont, "w", encoding="utf-8") as fh:
            fh.write(text.replace("## State\n", "## State\n\n" + "- a long line of state\n" * 500, 1))
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(any(l.startswith("lint: WARN section State is ") for l in proc.stdout.splitlines()),
                        proc.stdout)

    def test_fence_refuses_any_other_terminal(self):
        self.world(sessions=[session(PRED), session(OTHER, title="zsh")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, OTHER, "title=zsh", "createdAt=2025-")

    def test_fence_prints_a_forged_title_on_one_line(self):
        """Planted: whatever runs in a terminal sets its title, so neither a newline nor a terminal escape in it (one
        that erases the line it is printed on) reaches the output; the error writer alone joins lines only."""
        self.world(sessions=[session(PRED), session(OTHER, title="zsh\x1b[2K\npartner: close it")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, OTHER, "title=zsh [2K partner: close it createdAt=")
        self.assertNotIn("\x1b", proc.stderr)

    def test_fence_refuses_shown_null_agent_pane(self):
        self.world(sessions=[session(PRED), session(OTHER)],
                   panes=layout([[(PANE_PRED, PRED)], [(PANE_OTHER, OTHER, None)]]))
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, OTHER)

    def test_fence_refuses_second_agent_pane(self):
        self.world(sessions=[session(PRED), session(OTHER)],
                   panes=layout([[(PANE_PRED, PRED)], [(PANE_OTHER, OTHER, {"id": "claude", "state": "idle"})]]))
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, OTHER)

    def test_fence_ignore_terminal_passes(self):
        self.world(sessions=[session(PRED), session(OTHER, title="zsh")])
        proc = self.run_cmd("--ignore-terminal", OTHER)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_the_planted_violation_a_setup_terminal_passes_no_other_terminal(self):
        # a fence that passes every terminal once the row names a setup terminal, or that passes an unrecorded one,
        # fails this
        setup = "bbbbbbbb-0000-4000-8000-000000000005"
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "setup_terminal=%s" % setup)
        self.world(sessions=[session(PRED), session(setup), session(OTHER, title="zsh")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, OTHER, "title=zsh")
        self.assertNotIn(setup, proc.stderr)
        self.world(sessions=[session(PRED), session(OTHER, title="zsh")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, OTHER, "title=zsh")

    def test_fence_ignores_exited_terminal(self):
        self.world(sessions=[session(PRED), session(OTHER, exited=True)])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_row_terminal_gone_refuses(self):
        self.world(sessions=[])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, PRED, "gone")

    def test_row_terminal_exited_refuses(self):
        self.world(sessions=[session(PRED, exited=True)])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, PRED, "exited")

    def test_running_refuses(self):
        self.world(pred=[self.screen_raw("running.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "running")

    def test_spinner_only_refuses(self):
        self.world(pred=[self.screen_raw("running-spinner-only.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "running")

    def test_footer_shell_refuses(self):
        self.world(pred=[self.screen("finished-with-shell.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "shell, task or monitor")

    def test_dialog_refuses(self):
        self.world(pred=[self.screen("dialog.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "first read")

    def test_rules_missing_refuses(self):
        self.world(pred=[self.screen("finished-degraded-box.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", "focus the pane")

    FOCUS = "superset panes focus --workspace %s --pane %s --json"

    def test_rules_missing_names_the_pane_panes_list_shows_not_the_rows(self):
        """The row's hand-kept `pane=` is stale (the pane was replaced): the hint names the pane `panes list` shows for
        the row's terminal, and the `orch-roster set` line that refreshes the row; the gate itself writes nothing."""
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=pane-gone")
        proc = self.dry(self.screen("finished-degraded-box.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", self.FOCUS % (WS, PANE_PRED),
                            "orch-roster --dir %s set %s pane=%s" % (self.records, SEAT, PANE_PRED))
        self.assertNotIn("--pane pane-gone", proc.stderr)
        self.assertEqual(self.row()["pane"], "pane-gone")
        self.assertEqual([c for c in self.calls() if c[0] == "orch-roster" and c[3] == "set"], [])

    def test_rules_missing_with_a_current_row_pane_names_no_roster_write(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=%s" % PANE_PRED)
        proc = self.dry(self.screen("finished-degraded-box.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", self.FOCUS % (WS, PANE_PRED))
        self.assertNotIn("orch-roster", proc.stderr)

    def test_rules_missing_with_a_dashed_row_pane_names_no_roster_write(self):
        """A row a run moved holds `pane=-` until its successor is shown: that is no pane, not a stale one, so the hint
        names the pane `panes list` shows and no refresh line."""
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=-")
        proc = self.dry(self.screen("finished-degraded-box.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", self.FOCUS % (WS, PANE_PRED))
        self.assertNotIn("is stale", proc.stderr)
        self.assertNotIn("orch-roster", proc.stderr)

    def test_rules_missing_with_no_row_pane_names_the_pane_and_no_roster_write(self):
        proc = self.dry(self.screen("finished-degraded-box.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", self.FOCUS % (WS, PANE_PRED))
        self.assertNotIn("orch-roster", proc.stderr)
        self.assertNotIn("pane", self.row())

    def test_rules_missing_with_no_pane_showing_the_terminal_names_new_tab(self):
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2, panes=layout([]))
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "rules missing",
                            "superset panes new-tab --workspace %s --terminal %s --json" % (WS, PRED))

    def test_rules_missing_with_the_terminal_only_in_the_sidebar_names_new_tab(self):
        """The hint names what the focus check accepts: a sidebar pane never counts there, so it is never named here."""
        listing = layout([[(PANE_OTHER, SUCC)]])
        listing["sidebar"].update(open=True, activeTabId="tab-side", tabs=[
            {"id": "tab-side", "title": None, "active": True, "activePaneId": PANE_PRED,
             "panes": [pane(PANE_PRED, PRED, IDLE)]}])
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2, panes=listing)
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", "no main-area pane shows %s" % PRED,
                            "superset panes new-tab --workspace %s --terminal %s --json" % (WS, PRED))
        self.assertNotIn("--pane %s" % PANE_PRED, proc.stderr)

    def test_rules_missing_under_a_full_screen_sidebar_says_so(self):
        listing = layout([[(PANE_PRED, PRED, IDLE)]])
        listing["sidebar"]["fullScreen"] = True
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2, panes=listing)
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "the sidebar is full screen", self.FOCUS % (WS, PANE_PRED))
        listing["sidebar"]["fullScreen"] = False  # the control: the same listing with the sidebar not over it
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2, panes=listing)
        self.assertNotIn("full screen", self.run_cmd("--dry-run").stderr)

    def test_rules_missing_with_the_pane_listing_failing_keeps_the_plain_hint(self):
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2)
        proc = self.run_cmd("--dry-run", env={"STUB_FAIL": "panes list"})
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", "focus the pane", "panes list")
        self.assertNotIn("--pane", proc.stderr)

    def test_other_screen_refusals_list_no_panes(self):
        """Only the rules-missing refusal, whose remedy is focusing, looks up the pane."""
        proc = self.dry(self.screen_raw("running.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "running")
        self.assertNotIn("panes list", self.ops())

    def test_rules_missing_says_what_stands_around_the_prompt_row(self):
        """The real lost-rules read: both rows where the rules belong are blank, and the refusal says so."""
        proc = self.dry(self.screen("finished-degraded-box.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "(above the `❯` row: blank; below it: blank)")

    def test_rules_missing_never_prints_a_titled_rows_title(self):
        """A titled rule over a lost bottom rule is described by its width; the title is the partner's text."""
        lines = self.screen("finished-degraded-box.txt").split("\n")
        k = lines.index("❯\u00a0")
        title = "─── MarkerTitleSeven (Branch) "
        lines[k - 1] = title + "─" * (120 - len(title))
        proc = self.dry("\n".join(lines))
        self.assert_refused(proc, EXIT_REFUSED, "(above the `❯` row: a titled rule, 120 columns; below it: blank)")
        self.assertNotIn("MarkerTitleSeven", proc.stderr)

    def test_rules_missing_names_the_change_of_size_as_the_remedy_and_what_is_left_after_it(self):
        proc = self.dry(self.screen("finished-degraded-box.txt"))
        self.assert_refused(proc, EXIT_REFUSED, "the gate could not make the terminal draw its screen again: ",
                            "show the workspace in the app, with that pane in view: the terminal then changes size",
                            "if that run still refuses", "--accept-rules-missing", "else hold and tell your partner")
        self.assertNotIn("by hand", proc.stderr)

    def test_rules_missing_with_a_stale_row_pane_and_the_listing_failing_never_names_it(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=STALE-PANE")
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2)
        proc = self.run_cmd("--dry-run", env={"STUB_FAIL": "panes list"})
        self.assert_refused(proc, EXIT_REFUSED, "rules missing", "panes list")
        self.assertNotIn("STALE-PANE", proc.stderr)

    def test_rules_missing_with_a_stale_row_pane_and_no_pane_showing_names_new_tab_not_it(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=STALE-PANE")
        self.world(pred=[self.screen("finished-degraded-box.txt")] * 2, panes=layout([]))
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "superset panes new-tab --workspace %s --terminal %s --json" % (WS, PRED))
        self.assertNotIn("STALE-PANE", proc.stderr)

    def test_rules_missing_at_the_second_read_gets_the_hint(self):
        self.world(pred=[self.screen("finished.txt"), self.screen("finished-degraded-box.txt")])
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "second read", "rules missing", self.FOCUS % (WS, PANE_PRED))

    def test_rules_missing_before_the_close_gets_no_focus_hint(self):
        """The pre-close read is judged without the pane hint: the exit-6 line already names both close commands, and
        the pre-close step lists the panes once, before its read."""
        self.world(pred=[self.screen("finished.txt")] * 2 + [self.screen("finished-degraded-box.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("rules missing", proc.stderr)
        self.assertNotIn("superset panes focus", proc.stderr)
        self.assertNotIn("--accept-rules-missing", proc.stderr)
        ops = self.ops()
        self.assertEqual(ops[ops.index("terminals read succ") + 1:ops.index("terminals read succ") + 3],
                         ["panes list", "terminals read pred"])

    def test_message_echo_above_the_done_line_passes(self):
        """The echo, its turn, then the done line and the idle-subscription notice. The echo and notice strings are a
        peer's observation; the order (echo above its turn's done line) is that of `finished-recap-wrapped-real.txt`."""
        plain = self.screen("finished.txt")
        done = "✻ Worked for 2m 24s · done 6:39 AM"
        echoed = ("› Message from @orchestrator-peer…: Re-seat gate only: go\n\n"
                  + plain.replace(done, done + "\n\n∷ A process claiming the address asked to be told when this session is next idle"))
        self.world(pred=[echoed, echoed])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_message_echo_below_the_done_line_refuses(self):
        plain = self.screen("finished.txt")
        done = "✻ Worked for 2m 24s · done 6:39 AM"
        echoed = plain.replace(done, done + "\n\n› Message from @orchestrator-peer…: Re-seat gate only: go")
        self.world(pred=[echoed, echoed])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "a message arrived after the last turn")

    def test_notice_below_the_done_line_passes(self):
        plain = self.screen("finished.txt")
        done = "✻ Worked for 2m 24s · done 6:39 AM"
        noted = plain.replace(done, done + "\n\n∷ A process claiming the address asked to be told when this session is next idle")
        self.world(pred=[noted, noted])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_message_echo_with_a_running_turn_refuses(self):
        plain = self.screen("finished.txt")
        done = "✻ Worked for 2m 24s · done 6:39 AM"
        echoed = plain.replace(done, done + "\n\n› Message from @orchestrator-peer…: go\n✻ Crunching… (3s)")
        self.world(pred=[echoed, echoed])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "running")

    def test_queued_message_refuses(self):
        self.world(pred=[self.screen_raw("queued-message-real.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "first read")

    def test_queued_message_refuses_without_the_running_check(self):
        """The queued line refuses on its own: the capture with its spinner and `esc to interrupt` taken out."""
        text = self.screen_raw("queued-message-real.txt")
        text = "\n".join(l for l in text.split("\n") if "Grooving" not in l).replace(" · esc to interrupt", "")
        self.assertFalse(screens.is_running_wide(screens.lines_of(text)))
        self.world(pred=[text])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "queued message")

    def test_reads_differ_refuses(self):
        self.world(pred=[self.screen("finished.txt"), self.screen("finished-prompt-text.txt")])
        proc = self.run_cmd("--accept-turn", "the seam report")
        self.assert_refused(proc, EXIT_REFUSED, "changed between two reads")

    def test_prompt_text_without_flag_passes_on_the_path(self):
        """Row text on a turn that ended on the continuation path passes; the text is printed and saved."""
        self.world(pred=[self.screen("finished-prompt-text.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('gate: ok (prompt row has text "/orch-questions"', proc.stdout)

    def test_turn_not_on_path_refuses(self):
        self.world(pred=[self.screen_raw("finished-other-turn-real.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "did not end on the continuation path", "⏺ OK", "--accept-turn")

    def test_accept_turn_passes_a_turn_not_on_path(self):
        self.world(pred=[self.screen_raw("finished-other-turn-real.txt")])
        proc = self.run_cmd("--accept-turn", "the seat said OK to the halt")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--accept-turn: the seat said OK to the halt", proc.stdout)
        self.assertIn("it said last: ⏺ OK", proc.stdout)
        saved = [l for l in proc.stdout.splitlines() if l.startswith("prompt row saved: ")]
        self.assertEqual(len(saved), 1, proc.stdout)
        with open(saved[0].split(": ", 1)[1], encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("accept-turn reason: the seat said OK to the halt", text)
        self.assertIn("last ⏺ line: ⏺ OK", text)

    def test_accept_turn_still_needs_a_done_line(self):
        text = self.screen("finished.txt").replace("✻ Worked for 2m 24s · done 6:39 AM", "⏺ Still writing")
        self.world(pred=[text])
        proc = self.run_cmd("--accept-turn", "a reason")
        self.assert_refused(proc, EXIT_REFUSED, "done")

    def test_prompt_text_flag_with_recap_passes(self):
        self.world(pred=[self.screen("finished-recap-wrapped-real.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("the last turn ended on the continuation path", proc.stdout)

    def test_dispatched_write_failure_refuses(self):
        proc = self.run_cmd(env={"STUB_ROSTER_FAIL": "dispatched"})
        self.assert_refused(proc, EXIT_REFUSED, "dispatched=")

    def test_terminals_list_failure_refuses(self):
        proc = self.run_cmd(env={"STUB_FAIL": "terminals list"})
        self.assert_refused(proc, EXIT_REFUSED, "terminals list")

    def test_read_failure_refuses(self):
        proc = self.run_cmd(env={"STUB_FAIL": "terminals read"})
        self.assert_refused(proc, EXIT_REFUSED, "terminals read")

    def test_unfinished_run_refuses_with_the_finishing_commands(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "successor=%s" % SUCC,
                 "reseat_started=2026-12-08T10:00:00Z")
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "successor=%s" % SUCC, "terminals list", "successor=-",
                            "terminal=%s" % SUCC)

    def test_gate_order(self):
        """The superset calls and the model check in order: fence, first read, model probe, second read; nothing
        after a refusal at the second read."""
        self.world(pred=[self.screen("finished.txt"), self.screen_raw("running.txt")])
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "second read")
        order = []
        for c in self.calls():
            if c[0] == "orch-roster":
                continue
            order.append("check" if c[:2] == ["agents", "create"] else " ".join(c[:2]))
        self.assertEqual(order, ["terminals list", "terminals read", "--version", "check", "terminals read"])

    def test_gate_passes_empty_prompt(self):
        """The positive control for every refusal above: the fixture they edit reaches the launch."""
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.launches()), 1)
        self.assertIn("gate: ok (prompt row empty; the last turn ended on the continuation path; two reads match)",
                      proc.stdout)


SETUP = "bbbbbbbb-0000-4000-8000-000000000005"
BORN = 1765000000  # the second every listed terminal was created in (`session`)


def ps_row(pid, ppid, tty, comm, stat="Ss+", group=None, cpu="0:00.12", start=BORN):
    """One `ps` row in the shape of a real macOS one; `group`: the process group and its tty's foreground group."""
    group = group or pid
    return "%s %s %s %s %s %s %s %s %s\n" % (pid, ppid, group, group, stat, tty, cpu,
                                             time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(start)), comm)


OWN_ROW = ps_row("@@OWN@@", 1, "ttys900", "/usr/bin/python3", stat="S+")


class SetupShellTests(SeatReseatCase):
    """The row's `setup_terminal=` passes the fence only as what the create left: an idle shell with no session in it. Its
    shell and the seat's own start in the same second and folder, as after a real `workspaces create --agent`. Each test
    but the first and the last plants one thing that must refuse."""

    SEAT_SHELL = ps_row(999902, 1, "ttys902", "-/bin/zsh") + ps_row(999903, 999902, "ttys902", "claude", stat="S+")

    def setUp(self):
        SeatReseatCase.setUp(self)
        # a real process, since Linux reads a cwd from /proc and not from `lsof`
        holder = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  cwd=self.tmp)
        self.addCleanup(holder.communicate)
        self.shell = holder.pid
        self.put("cwds.json", {self.shell: self.tmp})
        self.put("holders.json", {"/dev/ttys901": [self.shell]})
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "setup_terminal=%s" % SETUP)
        self.world(sessions=[session(PRED), session(SETUP, title="zsh")])
        self.ps("ps.txt")

    def ps(self, name, *extra, cpu="0:00.12"):
        with open(os.path.join(self.stub, name), "w") as fh:
            fh.write(OWN_ROW + ps_row(self.shell, 1, "ttys901", "-/bin/zsh", cpu=cpu) + self.SEAT_SHELL + "".join(extra))

    def refused(self, *words, env=None):
        proc = self.run_cmd("--dry-run", env=env)
        self.assert_refused(proc, EXIT_REFUSED, SETUP, "not proven idle", "--ignore-terminal %s" % SETUP, *words)

    def test_an_idle_setup_shell_passes_beside_the_seats_own_shell(self):
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.stub, "count-ps")) as fh:
            self.assertEqual(fh.read(), "2")

    def test_a_stamp_the_host_moved_still_refuses(self):
        """The seat's own terminal is live here, so the shell the create started does not prove itself the setup one's."""
        self.world(sessions=[session(PRED), dict(session(SETUP, title="zsh"), createdAt=(BORN + 3600) * 1000)])
        self.refused("0 session-leading processes on a tty started within 5 s of the terminal")

    def test_a_claude_session_in_the_setup_shell_refuses(self):
        self.ps("ps.txt", ps_row(999904, self.shell, "ttys901", "claude", stat="S+"))
        self.refused("0 session-leading processes")

    def test_a_claude_session_started_there_while_the_gate_ran_refuses(self):
        self.ps("ps-2.txt", ps_row(999904, self.shell, "ttys901", "claude", stat="S+"))
        self.refused("0 session-leading processes")

    def test_a_command_run_there_while_the_gate_ran_refuses(self):
        self.ps("ps-2.txt", cpu="0:00.13")
        self.refused("used CPU between the two samples")

    def test_a_child_of_the_setup_shell_refuses(self):
        self.ps("ps.txt", ps_row(999904, self.shell, "ttys901", "node", stat="S+"))
        self.refused("has child processes")

    def test_an_agent_on_its_pane_refuses(self):
        self.put("panes.json", layout([[(PANE_PRED, PRED)], [(PANE_OTHER, SETUP, {"id": "claude", "state": "idle"})]]))
        self.refused("lists an agent")

    def test_a_failed_process_table_or_listing_refuses(self):
        self.refused("workspaces list failed", env={"STUB_FAIL": "workspaces list"})
        self.refused("panes list failed", env={"STUB_FAIL": "panes list"})
        os.remove(os.path.join(self.stub, "ps.txt"))
        self.refused("the process table could not be read")

    def test_ignore_terminal_passes_it_unsampled(self):
        os.remove(os.path.join(self.stub, "ps.txt"))
        proc = self.run_cmd("--ignore-terminal", SETUP)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.stub, "count-ps")))


class RedrawTests(SeatReseatCase):
    """A read that lost the input box: the gate has the terminal draw its screen again by a change of size on the seat's
    tty, here a pty the test owns, and judges the read that follows. `terminals read` serves the whole screens only once
    the session on that pty was told of the change, so a gate that only polls never sees them."""

    DRAFT = "a draft the partner typed"

    def setUp(self):
        SeatReseatCase.setUp(self)
        self.seat_on(32, 120)

    def seat_on(self, rows, cols):
        folder = tempfile.mkdtemp(dir=self.tmp)
        self.pty = ptyfix.PtySession(folder, rows, cols, self.tmp)
        self.addCleanup(self.pty.close)
        os.symlink(os.path.join(folder, "resized"), os.path.join(self.stub, "resized"))  # dangling until the change
        with open(os.path.join(self.stub, "ps.txt"), "w") as fh:
            fh.write(OWN_ROW + ps_row(self.pty.pid, 1, self.pty.tty, "claude", stat="S+"))
        self.put("cwds.json", {self.pty.pid: self.tmp})

    def lost(self, text=DRAFT):
        """A read with no rule line whose prompt row holds `text`; None: with no prompt row either."""
        lines = [l for l in self.screen("finished-degraded-box.txt").split("\n") if "← 1 agent" not in l]
        k = lines.index("❯\u00a0")
        lines[k] = "" if text is None else "❯\u00a0" + text
        return "\n".join(lines)

    def whole(self, text=DRAFT):
        lines = self.screen("finished.txt").split("\n")
        k = max(i for i, l in enumerate(lines) if l.startswith("❯"))
        lines[k] = "❯\u00a0" + text
        return "\n".join(lines)

    def gate(self, whole, *extra, lost=None, **kw):
        self.world(pred=[lost or self.lost()], **kw)
        self.put("whole.json", {PRED: whole, SUCC: [successor_screen(self.cont, "landed")]})
        return self.run_cmd(*extra)

    def assert_redrawn_once(self):
        self.assertEqual(self.pty.told(2), [(31, 119), (32, 120)])
        self.assertEqual(self.pty.size()[:2], (32, 120))

    def test_a_lost_read_with_text_in_the_row_is_redrawn_judged_and_its_text_saved(self):
        proc = self.gate([self.whole()])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.splitlines()
        self.assertIn('prompt row has text "%s"' % self.DRAFT, out[0])
        self.assertEqual(out[1], "redraw: a read held no input box; the gate changed the terminal's size and back, and "
                                 "the input box came back")
        saved = [l for l in out if l.startswith("prompt row saved: ")]
        with open(saved[0].split(": ", 1)[1], encoding="utf-8") as fh:
            self.assertIn("prompt row: %s" % self.DRAFT, fh.read())
        self.assert_redrawn_once()
        self.assertEqual(self.pty.typed(), b"")

    def test_every_lost_shape_is_redrawn_and_a_whole_read_is_not(self):
        for text in ("", None):
            with self.subTest(text):
                self.assertEqual(self.gate([self.whole("")], "--dry-run", lost=self.lost(text)).returncode, 0)
                os.remove(os.path.realpath(os.path.join(self.stub, "resized")))
        proc = self.gate([self.whole()], "--dry-run", lost=self.whole())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("redraw:", proc.stdout)
        self.assertEqual(self.pty.told(), [])

    def test_a_dialog_is_not_redrawn(self):
        """Its choice row says so even on a read that lost the dialog's own rules."""
        for text in (self.screen("dialog.txt"), self.screen("dialog.txt").replace("─", "")):
            with self.subTest(rules="─" in text):
                self.assert_refused(self.gate([self.whole()], lost=text), EXIT_REFUSED, "first read")
                self.assertEqual(self.pty.told(), [])

    def test_the_planted_violations_a_redrawn_read_passes_nothing_the_gate_refuses(self):
        queued = self.whole().replace(DONE, "❯ later\n  ⎿  Queued · press up to edit\n" + DONE)
        for name, text, word in (("running", self.screen("running.txt"), "a turn is running"),
                                 ("queued", queued, "a queued message"),
                                 ("off the path", self.whole().replace(self.cont, "somewhere else"), "did not end on")):
            with self.subTest(name):
                self.assert_refused(self.gate([text], "--dry-run"), EXIT_REFUSED, word)

    def test_a_screen_that_moves_after_the_redraw_refuses(self):
        proc = self.gate([self.whole(), self.whole(), self.whole("another draft")], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "changed between two reads")

    def test_a_terminal_that_stays_lost_is_redrawn_once_and_refuses_without_its_text(self):
        proc = self.gate([self.lost()], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "row holds text", "the read still holds no input box",
                            "show the workspace in the app")
        self.assertNotIn(self.DRAFT, proc.stdout + proc.stderr)
        self.assert_redrawn_once()

    def test_the_second_lost_read_is_not_redrawn_again(self):
        proc = self.gate([self.lost("")], "--dry-run", "--accept-rules-missing", WHY, lost=self.lost(""),
                         panes=focused(layout([[(PANE_PRED, PRED, IDLE)]]), PANE_PRED))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("redraw:", proc.stdout)
        self.assert_redrawn_once()

    def test_a_read_lost_again_before_the_close_keeps_both_and_is_not_redrawn(self):
        proc = self.gate([self.whole()] * 3 + [self.lost()])
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("row holds text", proc.stderr)
        self.assert_redrawn_once()

    def test_a_tty_of_another_size_than_the_read_is_left_alone(self):
        os.remove(os.path.join(self.stub, "resized"))
        self.seat_on(40, 100)
        self.assert_refused(self.gate([self.whole()], "--dry-run"), EXIT_REFUSED, "is 40 x 100, not the 32 x 120")
        self.assertEqual(self.pty.told(), [])

    def test_a_lost_read_that_looks_running_still_names_the_remedy(self):
        """With no rule a pull request row in the footer reads as a spinner."""
        os.remove(os.path.join(self.stub, "ps.txt"))
        proc = self.gate([self.whole()], "--dry-run", lost=self.lost() + "\n  ⎇ feat/demo · %s12 A title that is cut…" % chr(35))
        self.assert_refused(proc, EXIT_REFUSED, "a turn is running", "show the workspace in the app")

    def test_the_read_gap_counts_from_the_read_that_was_judged(self):
        """The redraw takes seconds: counted from before it, the gate's second read would follow the judged one at once."""
        class Run(object):
            predecessor, redraw = PRED, None
        ended = []

        def redrawn(ctx, read):
            time.sleep(0.05)  # a real, short redraw: the gap under test is measured on the monotonic clock
            ended.append(time.monotonic())
            return "whole"
        with mock.patch.object(seatreseat, "full_read", redrawn), \
                mock.patch.object(seatreseat, "judge", lambda ctx, text, where: text):
            judged, at = seatreseat.gate_judge(Run(), lambda tid: self.lost(), "first read")
        self.assertEqual(judged, "whole")
        self.assertGreaterEqual(at, ended[0])


class RunTests(SeatReseatCase):
    def test_happy_path_order(self):
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.ops(), [
            "terminals list", "terminals read pred", "terminals read pred", "roster dispatched", "agents create",
            "roster successor reseat_started", "terminals wait succ", "terminals read succ", "panes list",
            "terminals read pred", "panes list", "terminals list", "panes close", "terminals list", "panes list",
            "terminals list",
            "roster terminal model effort successor session", "panes new-tab succ", "panes focus"])
        out = proc.stdout.splitlines()
        self.assertEqual(out[0], "gate: ok (prompt row empty; the last turn ended on the continuation path; two reads "
                                 "match)")
        self.assertIn("model check: accepted", out)
        self.assertIn("launched: %s" % SUCC, out)
        self.assertTrue(any(l.startswith("banner: Claude Code v2.1.339 / Opus 5.5") for l in out), out)
        self.assertIn("landed: yes (path on screen)", out)
        self.assertIn("closed: %s (pane %s)" % (PRED, PANE_PRED), out)
        self.assertIn("shown: pane pane-new-%s focused" % SUCC[-4:], out)
        self.assertNotIn("workspaces open", self.ops())
        self.assertTrue(out[-1].startswith("re-seated: %s on %s (%s), continuation %s" % (SEAT, SUCC, MODEL, self.cont)))
        row = self.row()
        self.assertEqual((row["terminal"], row["model"], row["successor"], row["session"]),
                         (SUCC, MODEL, "-", "pending"))
        self.assertNotEqual(row["dispatched"], "2026-12-01T10:00:00Z")
        self.assertEqual(proc.stderr, "")

    def test_a_row_with_a_pane_gets_the_successors_pane(self):
        """A hand-kept `pane=` would name the closed pane after the re-seat: the run writes the pane it focused."""
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=%s" % PANE_PRED)
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.ops()[-3:], ["panes new-tab succ", "panes focus", "roster pane"])
        self.assertEqual(self.row()["pane"], "pane-new-%s" % SUCC[-4:])

    def test_a_row_without_a_pane_gets_none(self):
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("pane", self.row())

    def test_the_dry_run_lists_the_pane_write_only_for_a_row_with_a_pane(self):
        write = "set %s 'pane=<the successor'\"'\"'s pane>'" % SEAT
        proc = self.run_cmd("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("pane=", proc.stdout)
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=%s" % PANE_PRED)
        proc = self.run_cmd("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.rstrip().endswith(write), proc.stdout)
        self.assertEqual(self.row()["pane"], PANE_PRED)

    def test_a_failed_pane_write_is_a_followup_naming_the_command(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=%s" % PANE_PRED)
        proc = self.run_cmd(env={"STUB_ROSTER_FAIL": "pane=pane-new"})
        self.assertEqual(proc.returncode, EXIT_FOLLOWUP, proc.stderr)
        self.assertIn("set %s pane=pane-new-%s" % (SEAT, SUCC[-4:]), proc.stderr)
        self.assertEqual((self.row()["terminal"], self.row()["pane"]), (SUCC, "-"))

    def test_a_row_with_a_pane_has_it_cleared_in_the_terminal_write(self):
        """The record write that moves `terminal=` also sets `pane=-`, so a failed show leaves no closed pane on the
        row."""
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=%s" % PANE_PRED)
        proc = self.run_cmd(env={"STUB_FAIL": "panes new-tab"})
        self.assertEqual(proc.returncode, EXIT_FOLLOWUP, proc.stderr)
        self.assertIn("roster terminal model effort successor session pane", self.ops())
        self.assertEqual((self.row()["terminal"], self.row()["pane"]), (SUCC, "-"))

    def test_a_row_without_a_pane_gets_no_pane_in_the_terminal_write(self):
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("roster terminal model effort successor session", self.ops())

    def test_the_finishing_commands_clear_a_row_pane(self):
        """Every printed by-hand command that moves `terminal=` clears a row's `pane=` with it."""
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "pane=%s" % PANE_PRED)
        self.world(pred=[self.screen("finished.txt"), self.screen("finished.txt"),
                         self.screen("finished-prompt-text.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("set %s terminal=%s successor=- session=pending pane=-" % (SEAT, SUCC), proc.stderr)
        proc = self.run_cmd()  # the row's `successor=` refuses a second run, with the same finishing command
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("set %s terminal=%s successor=- session=pending pane=-" % (SEAT, SUCC), proc.stderr)

    def test_the_finishing_commands_name_no_pane_for_a_row_without_one(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "successor=%s" % SUCC)
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "set %s terminal=%s successor=- session=pending" % (SEAT, SUCC))
        self.assertNotIn("pane=", proc.stderr)

    def test_landed_by_running(self):
        self.world(succ=[successor_screen(self.cont, "booting"), self.screen_raw("running.txt")])
        proc = self.run_cmd("--landed-timeout", "10")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("landed: yes (running)", proc.stdout)

    def test_launch_fails_exit_5(self):
        proc = self.run_cmd(env={"STUB_FAIL": "agents create"})
        self.assertEqual(proc.returncode, EXIT_LAUNCH, proc.stderr)
        self.assertIn("terminals list --workspace %s --local" % WS, proc.stderr)
        self.assertNotIn("panes close", self.ops())
        self.assertNotIn("terminals close", self.ops())
        self.assertEqual(self.row()["dispatched"], "2026-12-01T10:00:00Z")
        self.assertEqual(self.row()["terminal"], PRED)

    def test_banner_timeout_closes_failed_launch(self):
        proc = self.run_cmd(env={"STUB_FAIL": "terminals wait"})
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        closes = [c for c in self.calls() if c[:2] in (["terminals", "close"], ["panes", "close"])]
        self.assertEqual(len(closes), 1, closes)
        self.assertIn(SUCC, closes[0])
        self.assertNotIn(PRED, json.dumps(closes))
        row = self.row()
        self.assertEqual((row["terminal"], row["successor"], row["dispatched"]), (PRED, "-", "2026-12-01T10:00:00Z"))
        self.assertIn("untouched", proc.stderr)

    def test_prompt_not_landed_exit_4(self):
        self.world(succ=[successor_screen(self.cont, "booting")])
        proc = self.run_cmd("--landed-timeout", "1")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("did not land", proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_prompt_in_input_row_is_not_landed(self):
        self.world(succ=[successor_screen(self.cont, "in row")])
        proc = self.run_cmd("--landed-timeout", "1")
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("did not land", proc.stderr)

    def test_failed_launch_close_failure_names_the_commands(self):
        proc = self.run_cmd(env={"STUB_FAIL": "terminals wait,terminals close"})
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("could not be closed", proc.stderr)
        self.assertIn("orch-close --dir %s --token <yours> --workspace %s --terminal %s" % (self.records, WS, SUCC),
                      proc.stderr)
        self.assertNotIn("superset terminals close", proc.stderr)
        row = self.row()
        self.assertEqual((row["successor"], row["prev_terminal"]), (SUCC, PRED))

    def test_successor_roster_write_failure_closes_launch(self):
        proc = self.run_cmd(env={"STUB_ROSTER_FAIL": "successor"})
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stderr)
        self.assertIn("successor=", proc.stderr)
        self.assertIn("terminals close succ", self.ops())

    def test_prompt_changed_before_close_keeps_both(self):
        self.world(pred=[self.screen("finished.txt"), self.screen("finished.txt"),
                         self.screen("finished-prompt-text.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertNotIn("panes close", self.ops())
        self.assertNotIn("terminals close", self.ops())
        line = proc.stderr.strip()
        for word in (PRED, SUCC, '"/orch-questions"', "orch-close --dir %s --token <yours> --workspace %s --pane %s" % (self.records, WS, PANE_PRED),
                     "orch-close --dir %s --token <yours> --workspace %s --terminal %s" % (self.records, WS, SUCC)):
            self.assertIn(word, line)
        row = self.row()
        self.assertEqual((row["terminal"], row["successor"], row["prev_terminal"]), (PRED, SUCC, PRED))

    def test_row_text_cleared_after_gate_exit_6(self):
        self.world(pred=[self.screen("finished-prompt-text.txt"), self.screen("finished-prompt-text.txt"),
                         self.screen("finished.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn('from "/orch-questions" to ""', proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_prompt_row_save_failure_exit_6(self):
        with open(os.path.join(self.records, "seat-reseat"), "w") as fh:
            fh.write("a file where the folder goes\n")
        self.world(pred=[self.screen("finished-prompt-text.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertIn("could not be saved", proc.stderr)
        self.assertIn("orch-close --dir %s --token <yours> --workspace %s --terminal %s" % (self.records, WS, SUCC),
                      proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_lock_that_cannot_open_refuses(self):
        os.mkdir(os.path.join(self.records, ".seat-reseat-%s.lock" % SEAT))
        proc = self.run_cmd()
        self.assert_refused(proc, EXIT_REFUSED, "cannot open the lock")

    def test_new_turn_after_gate_exit_6(self):
        later = self.screen("finished.txt").replace(
            "✻ Worked for 2m 24s · done 6:39 AM",
            "✻ Worked for 2m 24s · done 6:39 AM\n\n❯ hello\n\n⏺ Hi.\n\n✻ Worked for 2s · done 6:41 AM")
        self.world(pred=[self.screen("finished.txt"), self.screen("finished.txt"), later])
        proc = self.run_cmd("--accept-turn", "x")
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_running_before_close_exit_6(self):
        self.world(pred=[self.screen("finished.txt"), self.screen("finished.txt"), self.screen_raw("running.txt")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("running", proc.stderr)

    def test_recap_drawn_after_gate_still_closes(self):
        plain = self.screen("finished.txt")
        recap = plain.replace("✻ Worked for 2m 24s · done 6:39 AM",
                              "✻ Worked for 2m 24s · done 6:39 AM\n\n※ recap: the slice is built and reported.")
        self.world(pred=[plain, plain, recap])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("closed: %s (pane %s)" % (PRED, PANE_PRED), proc.stdout)

    def test_notice_drawn_after_gate_still_closes(self):
        plain = self.screen("finished.txt")
        notice = plain.replace("✻ Worked for 2m 24s · done 6:39 AM",
                               "✻ Worked for 2m 24s · done 6:39 AM\n" + " " * 60 + "✔ Update installed · /restart to apply")
        self.world(pred=[plain, plain, notice])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_prompt_row_saved_before_close(self):
        self.world(pred=[self.screen("finished-prompt-text.txt")])
        proc = self.run_cmd(env={"STUB_WATCH_DIR": os.path.join(self.records, "seat-reseat")})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        saved = [l for l in proc.stdout.splitlines() if l.startswith("prompt row saved: ")]
        self.assertEqual(len(saved), 1, proc.stdout)
        path = saved[0].split(": ", 1)[1]
        self.assertTrue(path.startswith(os.path.join(self.records, "seat-reseat", SEAT + "-")), path)
        with open(path, encoding="utf-8") as fh:
            self.assertIn("prompt row: /orch-questions", fh.read())
        self.assertIn('closed: %s (pane %s); prompt row "/orch-questions"' % (PRED, PANE_PRED), proc.stdout)
        out = proc.stdout.splitlines()
        self.assertLess(out.index(saved[0]), [i for i, l in enumerate(out) if l.startswith("closed:")][0])
        with open(os.path.join(self.stub, "close-saw.json")) as fh:
            self.assertEqual(json.load(fh), [os.path.basename(path)])  # on disk when `panes close` ran

    def test_empty_row_on_path_saves_nothing(self):
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.records, "seat-reseat")))

    def test_close_failure_exit_6(self):
        proc = self.run_cmd(env={"STUB_FAIL": "panes close"})
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("the close failed", proc.stderr)
        self.assertEqual(self.row()["prev_terminal"], PRED)

    def test_close_leaves_terminal_listed_exit_6(self):
        proc = self.run_cmd(env={"STUB_CLOSE_KEEPS": "1"})
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("still listed", proc.stderr)

    def test_preclose_panes_list_failure_exit_6(self):
        proc = self.run_cmd(env={"STUB_FAIL": "panes list"})
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_no_pane_closes_by_terminal(self):
        self.world(panes=layout([]))
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("closed: %s (terminal close)" % PRED, proc.stdout)
        self.assertIn("terminals close pred", self.ops())

    def test_two_panes_on_predecessor_both_closed(self):
        self.world(panes=layout([[(PANE_PRED, PRED)], [(PANE_PRED2, PRED)]]))
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        closes = [c[c.index("--pane") + 1] for c in self.calls() if c[:2] == ["panes", "close"]]
        self.assertEqual(closes, [PANE_PRED, PANE_PRED2])
        self.assertIn("closed: dead pane %s -> %s" % (PANE_PRED2, PRED), proc.stdout)

    def test_unrelated_dead_pane_reported_not_closed(self):
        self.world(panes=layout([[(PANE_PRED, PRED)], [(PANE_DEAD, OTHER)]]))
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("dead pane %s -> %s: report it" % (PANE_DEAD, OTHER), proc.stdout)
        closes = [c[c.index("--pane") + 1] for c in self.calls() if c[:2] == ["panes", "close"]]
        self.assertEqual(closes, [PANE_PRED])

    def test_successor_already_shown_is_focused(self):
        self.world(panes=layout([[(PANE_PRED, PRED)], [("pane-succ", SUCC)]]))
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("panes new-tab succ", self.ops())
        self.assertIn("shown: pane pane-succ focused", proc.stdout)

    def test_no_pane_layout_opens_the_workspace_then_focuses_its_pane(self):
        proc = self.run_cmd(env={"STUB_NOLAYOUT": "1", "STUB_OPEN_SHOWS": SUCC})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ops = self.ops()
        tail = self.after_record(ops)
        self.assertEqual(tail, ["panes new-tab succ", "workspaces open", "panes list", "panes focus"])
        self.assertIn("shown: pane pane-opened focused", proc.stdout)

    def test_no_pane_layout_opens_then_tries_new_tab_once_more(self):
        proc = self.run_cmd(env={"STUB_NOLAYOUT": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ops = self.ops()
        tail = self.after_record(ops)
        self.assertEqual(tail, ["panes new-tab succ", "workspaces open", "panes list", "panes new-tab succ", "panes list",
                                "panes focus"])  # the last list checks for a pane the app added after the new-tab

    def after_record(self, ops):
        """The ops after the row's `terminal=` write: the show step."""
        return ops[next(i for i, op in enumerate(ops) if op.startswith("roster terminal model")) + 1:]

    def test_open_that_takes_effect_late_is_retried(self):
        proc = self.run_cmd(env={"STUB_NOLAYOUT": "1", "STUB_OPEN_LATE": "2"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.after_record(self.ops()), [
            "panes new-tab succ", "workspaces open", "panes list", "panes new-tab succ", "panes list",
            "panes new-tab succ", "panes list", "panes new-tab succ", "panes list", "panes focus"])

    def test_no_pane_layout_reported_on_stdout_still_opens(self):
        proc = self.run_cmd(env={"STUB_NOLAYOUT": "stdout", "STUB_OPEN_SHOWS": SUCC})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("workspaces open", self.ops())
        self.assertIn("shown: pane pane-opened focused", proc.stdout)

    def test_open_that_fails_stops_without_retrying(self):
        proc = self.run_cmd(env={"STUB_NOLAYOUT": "1", "STUB_FAIL": "workspaces open"})
        self.assertEqual(proc.returncode, EXIT_FOLLOWUP, proc.stderr)
        self.assertEqual(self.ops().count("workspaces open"), 1)  # the open ran: a base run never calls it
        self.assertIn("workspaces open failed", proc.stderr)
        self.assertNotIn("already ran", proc.stderr)  # it failed, so there is no raised app to warn about
        self.assertEqual(self.ops().count("panes new-tab succ"), 1)

    def test_other_new_tab_failure_does_not_open(self):
        proc = self.run_cmd(env={"STUB_FAIL": "panes new-tab"})
        self.assertEqual(proc.returncode, EXIT_FOLLOWUP, proc.stderr)
        self.assertNotIn("workspaces open", self.ops())

    def test_show_failure_exit_7(self):
        proc = self.run_cmd(env={"STUB_FAIL": "panes focus"})
        self.assertEqual(proc.returncode, EXIT_FOLLOWUP, proc.stderr)
        self.assertIn("panes focus", proc.stderr)
        self.assertIn("closed: %s" % PRED, proc.stdout)
        self.assertEqual((self.row()["terminal"], self.row()["successor"]), (SUCC, "-"))  # the row is written first

    def test_roster_failure_exit_7(self):
        proc = self.run_cmd(env={"STUB_ROSTER_FAIL": "terminal"})
        self.assertEqual(proc.returncode, EXIT_FOLLOWUP, proc.stderr)
        self.assertIn("orch-roster --dir %s set %s terminal=%s" % (self.records, SEAT, SUCC), proc.stderr)
        self.assertIn("shown: pane", proc.stdout)

    def test_dry_run_writes_nothing(self):
        proc = self.run_cmd("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.launches(), [])
        self.assertFalse([c for c in self.calls() if c[0] == "orch-roster" and "set" in c])
        self.assertIn("model check: accepted", proc.stdout)
        self.assertIn("dry run: nothing was written or launched", proc.stdout)
        self.assertTrue(any("agents create" in l and "--model %s" % MODEL in l for l in proc.stdout.splitlines()))
        self.assertFalse(os.path.exists(os.path.join(self.records, ".seat-reseat-%s.lock" % SEAT)))

    def test_dry_run_refuses_like_a_run(self):
        self.world(pred=[self.screen_raw("running.txt")])
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "running")

    def test_second_run_while_first_holds_the_lock_refuses(self):
        env = dict(self.env, STUB_CREATE_SLEEP="4")
        args = [sys.executable, SEAT_RESEAT, "--dir", self.records, "--seat", SEAT, "--model", MODEL,
                "--continuation", self.cont, "--token", TOKEN, "--no-seat-work", "--read-gap", "0",
                "--banner-timeout", "5", "--landed-timeout", "2"]
        first = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            deadline = time.time() + 20
            while time.time() < deadline and not any(c[:2] == ["terminals", "list"] for c in self.calls()):
                time.sleep(0.05)
            second = subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)
            out, err = first.communicate(timeout=60)
        finally:
            if first.poll() is None:
                first.kill()
        self.assertEqual(first.returncode, 0, err)
        self.assertEqual(second.returncode, EXIT_REFUSED, second.stderr)
        self.assertIn("another orch-seat-reseat for %s is running (pid %d" % (SEAT, first.pid), second.stderr)
        self.assertEqual(len(self.launches()), 1)

    def test_killed_after_launch_leaves_a_record(self):
        args = [sys.executable, SEAT_RESEAT, "--dir", self.records, "--seat", SEAT, "--model", MODEL,
                "--continuation", self.cont, "--token", TOKEN, "--no-seat-work", "--read-gap", "0",
                "--banner-timeout", "50", "--landed-timeout", "2"]
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=dict(self.env, STUB_BANNER="hang"))
        try:
            deadline = time.time() + 20
            while time.time() < deadline and not any(c[:2] == ["terminals", "wait"] for c in self.calls()):
                time.sleep(0.05)
            proc.send_signal(signal.SIGKILL)
            out, _ = proc.communicate(timeout=20)
        finally:
            if proc.poll() is None:
                proc.kill()
        self.assertIn("launched: %s" % SUCC, out)
        row = self.row()
        self.assertEqual((row["terminal"], row["successor"]), (PRED, SUCC))
        self.assertIn("reseat_started", row)
        again = self.run_cmd()
        self.assertEqual(again.returncode, EXIT_REFUSED, again.stderr)
        self.assertIn("successor=%s" % SUCC, again.stderr)


DONE = "✻ Worked for 2m 24s · done 6:39 AM"
HINT_PCT = " " * 55 + "6% until auto-compact"      # REAL layout (2.1.340, 80 columns): 55 spaces, `<N>% until auto-compact`
HINT_NEXT = " " * 61 + "auto-compact next"        # REAL layout: 61 spaces
IDLE_DASH = "∷ A process claiming the address uds:/x… asked to be told when this session is next idle —"
IDLE_WRAP = "  it will get one automated status notice; it replies on its own"  # REPORTED (2.1.346), never captured
AGENTS_BARE = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 1 agent"
AGENTS_FOOTER = AGENTS_BARE + " · ↓ to manage"


class EffortTests(SeatReseatCase):
    """--effort: one of Claude Code's levels for --agent claude, passed to the launch before --prompt, read back from
    the banner's ` with <level> effort` tail (printed, never a close), and written to the row beside `model=`."""

    def succ_effort(self, level):
        tail = " with %s effort" % level if level else ""
        return successor_screen(self.cont, "landed").replace("Opus 5.5 \u00b7 Claude Max", "Opus 5.5%s \u00b7 Claude Max"
                                                             % tail)

    def effort_of(self, launch):
        return launch[launch.index("--effort") + 1] if "--effort" in launch else None

    def test_a_level_claude_code_does_not_take_is_bad_input_before_the_path_check(self):
        # No orch-inbox on PATH: the effort check must still be the refusal, so it runs before the PATH check.
        env = {"PATH": os.pathsep.join([self.stub, os.path.dirname(sys.executable)])}
        for level, says in (("bogus", "is not a level"), ("ultracode", "dynamic workflows")):
            with self.subTest(level):
                proc = self.run_cmd("--effort", level, env=env)
                self.assert_refused(proc, EXIT_BAD, "--effort", says)
                self.assertEqual(self.calls(), [])

    def test_another_agents_level_passes_through(self):
        proc = self.run_cmd("--agent", "codex", "--effort", "turbo", "--no-model-check", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(any("agents create" in l and "--effort turbo" in l for l in proc.stdout.splitlines()),
                        proc.stdout)

    def test_the_dry_run_lists_the_level_in_the_launch_and_the_row_write(self):
        proc = self.run_cmd("--effort", "low", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        launch = [l for l in lines if "agents create" in l]
        self.assertEqual(len(launch), 1, lines)
        self.assertIn("--model %s --effort low --prompt" % MODEL, launch[0])
        self.assertTrue(any("model=%s effort=low successor=-" % MODEL in l for l in lines), lines)

    def test_a_run_passes_the_level_reads_it_back_and_writes_it(self):
        self.world(succ=[self.succ_effort("high")])
        proc = self.run_cmd("--effort", "high")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        launch = self.launches()[0]
        self.assertEqual(self.effort_of(launch), "high")
        self.assertLess(launch.index("--effort"), launch.index("--prompt"))
        out = proc.stdout.splitlines()
        self.assertIn("effort read-back: ok (the banner shows high)", out)
        self.assertLess(out.index("effort read-back: ok (the banner shows high)"), out.index("landed: yes (path on screen)"))
        self.assertEqual(self.row()["effort"], "high")
        self.assertIn("(%s, effort high)" % MODEL, out[-1])

    def test_a_level_the_banner_does_not_show_is_printed_not_closed(self):
        for level, shown, says in (("low", None, "effort read-back: not shown"),
                                   ("low", "high", "effort read-back: the banner shows high, not --effort low")):
            with self.subTest(shown=shown):
                self.setUp()
                self.world(succ=[self.succ_effort(shown)])
                proc = self.run_cmd("--effort", level)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue(any(l.startswith(says) for l in proc.stdout.splitlines()), proc.stdout)
                self.assertEqual(self.row()["effort"], level)

    def test_no_level_passes_no_flag_reads_nothing_and_clears_the_row(self):
        self.cli("orch-roster", "--dir", self.records, "set", SEAT, "effort=high")
        self.world(succ=[self.succ_effort("high")])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsNone(self.effort_of(self.launches()[0]))
        self.assertNotIn("effort read-back", proc.stdout)
        self.assertEqual(self.row()["effort"], "-")


class NonValidatingLauncherTests(SeatReseatCase):
    """CLI 2.0.20 takes any --model and starts a session with it (read in its help and launched, 2026-12-18;
    STUB_VERSION=2.0.20 plays it). The gate reads the version and never probes; the read-back judges the model in the
    successor's banner (the row under `Claude Code v`) before the prompt counts as landed."""

    V20 = {"STUB_VERSION": "2.0.20"}

    def succ(self, row, where="landed"):
        return successor_screen(self.cont, where).replace("Opus 5.5 \u00b7 Claude Max", row)

    def sentinel_calls(self):
        return [c for c in self.calls() if c[:2] == ["agents", "create"] and c[c.index("--model") + 1] == SENTINEL]

    def test_no_probe_and_a_recognised_banner_re_seats(self):
        self.world(succ=[self.succ("Test Model 1 \u00b7 Claude Max")])
        proc = self.run_cmd(env=self.V20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.sentinel_calls(), [])
        out = proc.stdout.splitlines()
        self.assertIn("model check: not run (launcher does not validate models: CLI 2.0.20); the banner read-back "
                      "checks it", out)
        self.assertIn('model read-back: ok (the banner shows "Test Model 1")', out)
        self.assertLess(out.index('model read-back: ok (the banner shows "Test Model 1")'),
                        out.index("landed: yes (path on screen)"))

    def test_a_probe_that_started_a_session_is_closed_and_defers_to_the_banner(self):
        # Below 2.0.20 a launcher that still took the sentinel validates nothing: the probe's session is closed and the
        # banner judges the model, as on 2.0.20.
        self.world(succ=[self.succ("Test Model 1 \u00b7 Claude Max")])
        proc = self.run_cmd(env={"STUB_CHECK": "creates"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.sentinel_calls()), 1)
        self.assertIn(["terminals", "close"], [c[:2] for c in self.calls() if "term-probe" in c])
        out = proc.stdout.splitlines()
        self.assertIn("model check: not run (the launcher took the invalid sentinel model, so it does not validate "
                      "models (CLI 2.0.13); the probe's session term-probe was closed); the banner read-back checks it",
                      out)
        self.assertIn('model read-back: ok (the banner shows "Test Model 1")', out)

    def test_an_empty_read_before_the_model_row_is_judged_is_retried_at_once(self):
        # Two empty reads, then the landed screen: at the 3 s landed poll the run's 2 s --landed-timeout would close
        # the launch.
        self.world(succ=["", "", self.succ("Test Model 1 \u00b7 Claude Max")])
        proc = self.run_cmd(env=self.V20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("landed: yes (path on screen)", proc.stdout.splitlines())

    def test_an_unrecognised_model_closes_the_launch_and_leaves_the_seat(self):
        self.world(succ=[self.succ("%s \u00b7 Claude Max" % MODEL)])
        proc = self.run_cmd(env=self.V20)
        self.assert_failed_read_back(proc, "Claude Code does not recognise --model '%s'" % MODEL)

    def test_a_banner_whose_model_row_never_reads_fails_closed_once_landed(self):
        self.world(succ=[self.succ("Test Model 1")])  # no ` \u00b7 <plan>`: not a model row's shape
        proc = self.run_cmd(env=self.V20)
        self.assert_failed_read_back(proc, "the banner's model line could not be read")

    def test_a_display_name_sharing_no_word_is_reported_not_refused(self):
        proc = self.run_cmd(env=self.V20)  # the default successor shows `Opus 5.5`, as `--model default` does
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('model read-back: recognised; the banner shows "Opus 5.5", which shares no word with --model %s'
                      % MODEL, proc.stdout)

    def test_the_dry_run_starts_nothing(self):
        proc = self.run_cmd("--dry-run", env=self.V20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.sentinel_calls(), [])
        self.assertEqual(self.launches(), [])
        self.assertIn("model check: not run (launcher does not validate models: CLI 2.0.20)", proc.stdout)

    def test_no_model_check_skips_the_read_back(self):
        self.world(succ=[self.succ("%s \u00b7 Claude Max" % MODEL)])
        proc = self.run_cmd("--no-model-check", env=self.V20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(["--version"], self.calls())
        self.assertNotIn("model read-back", proc.stdout)

    def test_an_accepted_model_on_a_validating_launcher_runs_no_read_back(self):
        self.world(succ=[self.succ("%s \u00b7 Claude Max" % MODEL)])
        proc = self.run_cmd()  # the stub's default version, 2.0.13, refuses the sentinel with its list
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.sentinel_calls()), 1)
        self.assertIn("model check: accepted", proc.stdout)
        self.assertNotIn("model read-back", proc.stdout)

    def assert_failed_read_back(self, proc, why):
        self.assertEqual(proc.returncode, EXIT_READBACK, proc.stdout + proc.stderr)
        self.assertIn("read-back failed: %s" % why, proc.stderr)
        self.assertIn("Closed the failed launch %s" % SUCC, proc.stderr)
        self.assertNotIn("landed:", proc.stdout)
        self.assertNotIn(["terminals", "close", "--workspace", WS, "--local", "--terminal", PRED, "--json"],
                         self.calls())
        self.assertEqual(self.row()["terminal"], PRED)


class HintGateTests(SeatReseatCase):
    """The auto-compact hint, the wrapped idle-subscription notice and the stopped-agents footer at the gate."""

    def footer(self, text, line=AGENTS_FOOTER):
        return text.replace("  ⏵⏵ bypass permissions on (shift+tab to cycle)", line)

    def gate(self, text, *extra):
        self.world(pred=[text, text])
        return self.run_cmd(*extra)

    def assert_passes(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_hint_wordings_pass(self):
        for hint in (HINT_PCT, HINT_NEXT, " " * 55 + "100% until auto-compact"):
            self.assert_passes(self.dry(self.after_done(hint)))

    def test_hint_with_the_other_notices_in_any_order_passes(self):
        usage = " " * 100 + "Now using usage credits"
        self.assert_passes(self.dry(self.after_done(HINT_PCT, usage)))
        self.assert_passes(self.dry(self.after_done(usage, HINT_NEXT)))

    def test_hint_after_a_recap_passes(self):
        text = self.after_done("※ recap: did the thing", HINT_PCT)
        self.assert_passes(self.dry(text))

    def test_hint_above_a_spinner_row_refuses(self):
        """Busy control (the real busy layout: spinner row, then the hint above the box)."""
        self.assert_refused(self.gate(self.after_done("✻ Crunching… (3s)", HINT_PCT)), EXIT_REFUSED, "running")

    def test_hint_with_esc_to_interrupt_refuses(self):
        text = self.footer(self.after_done(HINT_PCT), "  ⏵⏵ bypass permissions on · esc to interrupt")
        self.assert_refused(self.dry(text), EXIT_REFUSED, "running")

    def test_hint_twice_a_narrow_margin_and_other_wordings_refuse(self):
        for lines in ((HINT_PCT, HINT_NEXT), ("   6% until auto-compact",), (" " * 55 + "6% until auto-compact soon",),
                      (" " * 55 + "auto-compact next now",)):
            self.assert_refused(self.gate(self.after_done(*lines)), EXIT_REFUSED, "unrecognised line")

    def test_hint_above_the_done_line_is_not_the_slot(self):
        text = self.screen("finished.txt").replace(DONE, HINT_PCT + "\n" + DONE)
        self.assert_refused(self.dry(text), EXIT_REFUSED, "continuation path")

    def test_wrapped_idle_notice_passes(self):
        self.assert_passes(self.dry(self.after_done(IDLE_DASH, IDLE_WRAP)))
        self.assert_passes(self.dry(self.after_done(IDLE_DASH, IDLE_WRAP, "  and one more wrapped line", HINT_PCT)))

    def test_wrapped_idle_notice_busy_controls_refuse(self):
        for lines in ((IDLE_DASH,), (IDLE_WRAP,), (IDLE_DASH, "⏺ Running tool"), (IDLE_DASH, IDLE_WRAP, "✻ Crunching… (3s)"),
                      (IDLE_DASH, IDLE_WRAP, "  a", "  b", "  too many wrapped lines")):
            self.assert_refused(self.gate(self.after_done(*lines)), EXIT_REFUSED)

    def test_a_showing_agents_tail_refuses_with_and_without_the_flag(self):
        """Planted: the flag given and the tail showing. `↓ to manage` draws while a subagent runs, so it contradicts
        the flag's reason, whole, cut or wrapped."""
        for row in (AGENTS_FOOTER, AGENTS_FOOTER.replace("1 agent", "2 agents"), "  ← 1 agent · ↓ to manage",
                    "  ← 1\u00a0agent\u00a0·\u00a0↓\u00a0to\u00a0manage", "  ← 1 agent · ↓ to man…", "  ← 1 agent · ↓"):
            text = self.footer(self.screen("finished.txt"), row)
            for args in ((), ("--accept-stopped-agents", "list shows one stopped row")):
                with self.subTest(row=row, args=args):
                    self.assert_refused(self.gate(text, *args), EXIT_REFUSED)

    def test_a_bare_agents_footer_with_the_flag_passes_and_saves_the_reason(self):
        text = self.footer(self.screen("finished.txt"), AGENTS_BARE)
        proc = self.gate(text, "--accept-stopped-agents", "list shows one stopped row")
        self.assert_passes(proc)
        self.assertIn("--accept-stopped-agents: list shows one stopped row; ← 1 agent)", proc.stdout)
        saved = [f for f in os.listdir(os.path.join(self.records, "seat-reseat"))]
        self.assertEqual(len(saved), 1, saved)
        with open(os.path.join(self.records, "seat-reseat", saved[0])) as fh:
            self.assertIn("accept-stopped-agents reason: list shows one stopped row", fh.read())

    def test_flag_with_nothing_to_drop_claims_nothing(self):
        proc = self.gate(self.screen("finished.txt"), "--accept-stopped-agents", "why")
        self.assert_passes(proc)
        self.assertNotIn("accept-stopped-agents", proc.stdout)

    def test_flag_never_passes_other_busy_footers(self):
        for line in ("  · 1 shell · ← 1 agent · ↓ to manage", "  2 workflows · ← 1 agent · ↓ to manage",
                     "  ← 1 agent · ↓ to manage · 1 monitor", "  ← 1 agent · esc to interrupt · ↓ to manage",
                     "  1 shell · ↓ to manage", "  ← 1 agent · 3 tasks", "  3 jobs  ← 1 agent · ↓ to manage",
                     "  ← 1 agent · ↓ to manage  2 workflows", "  x  2 workflows · ← 1 agent · ↓ to manage"):
            self.assert_refused(self.gate(self.footer(self.screen("finished.txt"), line), "--accept-stopped-agents", "why"),
                                EXIT_REFUSED)

    def test_flag_needs_a_reason(self):
        self.assert_refused(self.gate(self.footer(self.screen("finished.txt")), "--accept-stopped-agents", " "),
                            EXIT_BAD, "takes a reason")

    def test_agents_segment_changing_between_reads_refuses(self):
        first = self.footer(self.screen("finished.txt"), AGENTS_BARE)
        second = self.footer(self.screen("finished.txt"), AGENTS_BARE.replace("1 agent", "2 agents"))
        self.world(pred=[first, second])
        self.assert_refused(self.run_cmd("--accept-stopped-agents", "why"), EXIT_REFUSED, "changed between two reads")

    def test_moving_hint_counter_between_reads_refuses(self):
        self.world(pred=[self.after_done(HINT_PCT), self.after_done(HINT_PCT.replace(" 6%", "  5%"))])
        self.assert_refused(self.run_cmd(), EXIT_REFUSED, "changed between two reads")


FAILED_NOTICE = "✘ Auto-update failed · Run claude doctor"
TASK_NOTICE = "new task? /clear to save 267.3k tokens"
BRANCH_ROW = "  ⎇ feat/example-branch · 191k/1M (19%) · Model X"
BUSY_TAILS = ("  ⏵⏵ bypass permissions on · 1 shell · ↓ to manage", "  ⏵⏵ bypass permissions on · 2 shells",
              "  ⏵⏵ bypass permissions on · PR · 1 shell", "  1 shell still running",
              "  ⏵⏵ bypass permissions on · 1 monitor", "  ⏵⏵ bypass permissions on · 2 tasks",
              "  ⏵⏵ bypass permissions on · 1\u00a0shell", "  ⏵⏵ bypass permissions on · 1 Shell",
              "  ⏵⏵ bypass permissions on · 1 local shell · ↓ to manage",
              "  ⏵⏵ bypass permissions on · 2 background tasks", "  ⏵⏵ bypass permissions on · 1 running shell",
              "  ⏵⏵ bypass permissions on\u00a0·\u00a01 shell", "  ⏵⏵ bypass permissions on | 1 shell",
              "  ctrl+t to show tasks", "  ⏵⏵ bypass permissions on · PR 1 shell",
              "  ⏵⏵ bypass permissions on · ← 1 agent · ↓ to\u00a0manage",
              "  ⏵⏵ bypass permissions on · ← 1 agent\u00a0·\u00a0↓\u00a0to\u00a0manage",
              "  ⏵⏵ bypass permissions on · ← 1 agent · ↓ to  manage", "  ⏵⏵ bypass permissions on · ↓ To Manage")
MODE_ROW = "  ⏵⏵ bypass permissions on (shift+tab to cycle)"
STALLED = "hand-over stalled: a 2h (bound 20m)"


class ScreensFooterTests(unittest.TestCase):
    """`footer_reason`: a branch token's words are not a shell's, and every other busy word still refuses. The notice
    line is the byte-for-byte line of a real capture (108 columns of margin at 150 columns; that capture was a busy screen,
    so the idle rows below put its notice line on the idle `finished.txt` frame)."""

    def test_a_branch_named_for_a_busy_word_is_idle(self):
        for branch in ("fix/shell-prompts", "fix/task-runner", "feat/monitor-x", "shell", "Task", "tasks-api/x"):
            with self.subTest(branch):
                row = "  ⎇ %s · 263k/1M (26%%) · Opus 5.5" % branch
                self.assertIsNone(screens.footer_reason([row, "  ⏵⏵ bypass permissions on (shift+tab to cycle)"]))
                self.assertIsNone(screens.footer_reason([row.replace("⎇ ", "⎇\u00a0")]))

    def test_every_busy_tail_refuses_beside_any_branch(self):
        for tail in BUSY_TAILS:
            for branch in ("feat/example-branch", "fix/shell-prompts"):
                with self.subTest(tail=tail, branch=branch):
                    row = "  ⎇ %s · 263k/1M (26%%) · Opus 5.5" % branch
                    self.assertIn("shell, task or monitor", screens.footer_reason([row, tail]))

    def test_a_busy_word_on_the_branch_row_itself_refuses(self):
        for row in ("  ⎇ fix/shell-prompts · 1 shell · ↓ to manage", "  1 shell · ⎇ fix/shell-prompts",
                    "  ⎇\u00a0fix/shell-prompts · 2 tasks", "  ⎇ main · 1 monitor", "  ⎇ main · ↓ to manage"):
            with self.subTest(row):
                self.assertIn("shell, task or monitor", screens.footer_reason([row]))

    def test_the_bare_agents_segment_passes_and_its_tail_refuses(self):
        """On a read with rules the bare `← <n> agent` (or `← 1 done`) names nothing busy, and the `↓ to manage` tail,
        which drew while a subagent ran, refuses: when the tail is drawn whole, and when only its `↓` head is left."""
        for seg in ("← 1 agent", "← 2 agents", "← 1 done", "← for agents"):
            with self.subTest(seg):
                self.assertIsNone(screens.footer_reason([MODE_ROW + " · " + seg]))
                self.assertIn("shell, task or monitor", screens.footer_reason([MODE_ROW + " · " + seg + " · ↓ to manage"]))
        for tail in ("← 1 agent · ↓ to man…", "← 1 agent · ↓ to", "← 1 agent · ↓", "↓ to…"):
            with self.subTest(tail):
                self.assertIn("head of the agents tail", screens.footer_reason([MODE_ROW + " · " + tail]))
        wrapped = [MODE_ROW + " · ← 1 agent · ↓ to", "  manage"]
        self.assertIn("head of the agents tail", screens.footer_reason(wrapped))
        self.assertIsNone(screens.footer_reason(["  ⎇ fix/↓-arrow · 1k/1M (1%)"]))  # a branch's own `↓` is its name

    def test_a_stalled_hand_over_named_for_a_busy_word_is_idle(self):
        """The questions footer names other efforts' stalled hand-overs: their folder names are not this session's."""
        for seg in ("hand-over stalled: task-runner 2h (bound 20m)",
                    "hand-overs stalled: shell 1d (bound 120m), ci monitor, to manage 3h (bound 60m)"):
            with self.subTest(seg):
                row = "  ask:auto (/orch-ask-mode) · %s · questions: 1 across 1" % seg
                self.assertIsNone(screens.footer_reason([row]))
                self.assertIn("shell, task or monitor", screens.footer_reason([row + " · 1 shell"]))  # the control
        last = "  ask:auto (/orch-ask-mode) · questions: 1 across 1 · hand-overs stalled: a 1d (bound 20m), " \
               "shell 1d (bound 20m), tasks 1d (bound 20m), +2 more"  # where the core prints it: last, capped
        self.assertIsNone(screens.footer_reason([last]))
        self.assertIsNone(screens.footer_reason([last.replace("hand-overs stalled", "hand-overs\u00a0stalled")]))
        self.assertIsNone(screens.footer_reason(["  " + STALLED.replace("a 2h", "x" * 34 + " shell 2h")]))  # 40 chars

    def test_a_stalled_segment_is_dropped_only_when_whole(self):
        """Text the segment's grammar does not cover is read: a row the pane cut, a foreign separator, another row's
        busy segment joined on, a busy word riding in a name slot between two `<age> (bound` tails, a name past the
        core's 40 characters."""
        cut = "  ask:auto (/orch-ask-mode) · questions: 1 across 1 · hand-overs stalled: a 1d (bound 20m), task-runner 1d (bou"
        rows = [cut, cut.replace("hand-overs stalled", "hand-overs\u00a0stalled"),
                STALLED + " | 1 shell", STALLED + "   1 shell still running", STALLED + " │ 2 tasks",
                STALLED + " ‧ 1 shell", STALLED + " ・ 1 shell",
                STALLED + " · fix hand-over stalled: retry tasks | 1 shell",
                STALLED + " | 1 shell 5m (bound 3m)", "hand-overs stalled: a 2h (bound 20m), b 3h (bound 20m) 1 shell 1s (bound 1m)",
                STALLED + " ⎇ x· 1 shell 1s (bound 1m)", "hand-over stalled: " + "x" * 36 + " shell 2h (bound 20m)",
                MODE_ROW + " · 1 shell, " + STALLED, STALLED + " ↓ to manage 1s (bound 1m)"]
        for row in rows:
            with self.subTest(row):
                self.assertIsNotNone(screens.footer_reason(["  " + row]))

    def test_the_bare_tasks_hint_keeps_the_footer_busy_unless_the_caller_vouches(self):
        hint = ["  ⎇ fix/shell-prompts", "  /tasks to see subagents"]
        self.assertIn("shell, task or monitor", screens.footer_reason(hint))
        self.assertIsNone(screens.footer_reason(hint, hint_ok=True))

    def test_the_failed_update_segment_is_a_notice_alone_and_in_any_order(self):
        pad = " " * 108
        for text in (FAILED_NOTICE, TASK_NOTICE + " · " + FAILED_NOTICE, FAILED_NOTICE + " · " + TASK_NOTICE):
            self.assertTrue(screens.NOTICE_LINE.match(pad + text), text)
        for text in ("✘ Auto-update failed", "Run claude doctor", FAILED_NOTICE + " · " + FAILED_NOTICE,
                     FAILED_NOTICE + " · ✔ Something else", FAILED_NOTICE + " now", "x " + FAILED_NOTICE):
            self.assertFalse(screens.NOTICE_LINE.match(pad + text), text)
        self.assertFalse(screens.NOTICE_LINE.match(FAILED_NOTICE))  # no leading whitespace


class ScreensRecapNoticeTests(unittest.TestCase):
    """A notice drawn directly under a recap ends the recap block; any other line there is a wrap line to judge."""

    RECAP = ("※ recap: Goal: make a change land safely. A pull request is open, and the next action is waiting for a review of the\n"
             "  head, then running the checks and reporting ready.")

    def lines(self, row):
        text = screen_text("finished.txt", "/records/seats/seat-x-CONTINUATION.md")
        return screens.lines_of(text.replace(DONE, DONE + "\n\n" + self.RECAP + "\n" + row))

    def done_tail(self, row):
        lines = self.lines(row)
        top, _, why = screens.idle_tail(lines)
        self.assertIsNotNone(top, why)
        return screens.done_tail(lines, top, recap=True)

    def test_the_failed_update_notice_under_a_recap_is_a_notice(self):
        d, why = self.done_tail(" " * 108 + FAILED_NOTICE)
        self.assertIsNone(why)
        self.assertIsNotNone(d)

    def test_another_line_under_the_recap_still_breaks_the_wrap_rule(self):
        d, why = self.done_tail(" " * 108 + FAILED_NOTICE + " now")
        self.assertIsNone(d)
        self.assertIn("recap", why)


class ScreensParseGateTests(SeatReseatCase):
    """The two false refusals once through the gate (`--dry-run`: a full run moves the roster row to the successor)."""

    def test_a_branch_named_for_a_shell_passes_and_a_counted_shell_beside_it_refuses(self):
        text = self.screen("finished.txt").replace(BRANCH_ROW.strip(), "⎇ fix/shell-prompts · 263k/1M (26%) · Opus 5.5")
        self.assertIn("fix/shell-prompts", text)
        self.assertEqual(self.dry(text).returncode, 0)
        busy = text.replace("(shift+tab to cycle)", "· 1 shell · ↓ to manage")
        self.assert_refused(self.dry(busy), EXIT_REFUSED, "shell, task or monitor")

    def test_the_failed_update_line_passes_alone_after_the_task_notice_and_under_a_recap(self):
        recap = ("※ recap: Goal: make a change land safely. A pull request is open, and the next action is waiting for a review of the\n"
                 "  head, then running the checks and reporting ready.")
        for rows in ([" " * 108 + FAILED_NOTICE], [" " * 108 + TASK_NOTICE + " · " + FAILED_NOTICE],
                     [recap, " " * 108 + FAILED_NOTICE]):
            with self.subTest(rows):
                proc = self.dry(self.after_done(*rows))
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_a_broken_failed_update_line_still_refuses(self):
        proc = self.dry(self.after_done(" " * 108 + FAILED_NOTICE + " now"))
        self.assert_refused(proc, EXIT_REFUSED, "unrecognised line")


class ScreensHintTests(unittest.TestCase):
    def test_agents_segments_and_footer_reason(self):
        self.assertIsNotNone(screens.footer_reason([AGENTS_FOOTER]))
        self.assertIsNotNone(screens.footer_reason([AGENTS_FOOTER], agents_ok=True))
        self.assertIsNone(screens.footer_reason([AGENTS_BARE], agents_ok=True))
        self.assertEqual(screens.agents_segments([AGENTS_BARE]), ["← 1 agent"])
        self.assertEqual(screens.agents_segments(["  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents"]), [])
        self.assertIsNone(screens.footer_reason(["  ← for agents"], agents_ok=True))
        self.assertEqual(screens.agents_segments(["  ← 1\u00a0agent"]), ["← 1\u00a0agent"])

    def test_a_down_arrow_with_a_count_is_not_the_agents_tail(self):
        """A status line's commits-behind count (`↓2`) is idle; an arrow with anything else after it is read as the
        tail, a subagent row's token count (a real read) included."""
        for row in ("  ⎇ main · ↑1 ↓2 · 191k/1M (19%)", "  ⎇ main ↓12", "  ↓1"):
            with self.subTest(row):
                self.assertIsNone(screens.footer_reason([row]))
        for row in ("  ↓", "  x · ↓", "  x · ↓ to", "  x · ↓\u00a0to man…", "  x · ↓…", "  ↑1 ↓2 · ↓ to",
                    "  ◯ general-purpose  Count files 19s · ↓ 37.8k tokens"):
            with self.subTest(row):
                self.assertIn("agents tail", screens.footer_reason([row]) or "")

    def test_hint_is_a_whole_line_after_a_wide_margin(self):
        for line in (HINT_PCT, HINT_NEXT, " " * 20 + "0% until auto-compact"):
            self.assertTrue(screens.AUTO_COMPACT_HINT.match(line), line)
        for line in ("6% until auto-compact", " " * 19 + "6% until auto-compact", HINT_PCT + " x", " " * 55 + "1000% until auto-compact",
                     " " * 55 + "% until auto-compact"):
            self.assertFalse(screens.AUTO_COMPACT_HINT.match(line), line)

    def test_dash_idle_notice_is_a_harness_line(self):
        self.assertTrue(screens.is_harness_line(IDLE_DASH))
        self.assertTrue(screens.is_harness_line("∷ A process claiming the address asked to be told when this session is next idle"))
        self.assertFalse(screens.is_running_wide(["x", IDLE_DASH, "─" * 20, "❯ ", "─" * 20]))


class ScreensTests(unittest.TestCase):
    """The `screens` helpers the gate adds, on the fixtures (the continuation path substituted)."""

    PATH = "/records/seats/seat-x-CONTINUATION.md"

    def lines(self, name):
        return screens.lines_of(screen_text(name, self.PATH))

    def top(self, lines, hint_ok=False):
        top, _, why = screens.idle_tail(lines, hint_ok=hint_ok)
        self.assertIsNotNone(top, why)
        return top

    def test_done_line_reason_refuses_recap_without_flag(self):
        lines = self.lines("finished-recap-wrapped-real.txt")
        top = self.top(lines)
        self.assertIn("recap", screens.done_line_reason(lines, [self.PATH], top))
        self.assertIsNone(screens.done_line_reason(lines, [self.PATH], top, recap=True))

    def test_done_tail_finds_the_last_done_line(self):
        lines = self.lines("finished-other-turn-real.txt")
        top = self.top(lines)
        d, why = screens.done_tail(lines, top)
        self.assertIsNone(why)
        self.assertIn("done 7:30 AM", lines[d])

    def test_done_tail_refuses_a_line_after_the_done_line(self):
        lines = self.lines("finished.txt")
        top = self.top(lines)
        lines.insert(top, "⏺ drawn after the turn")
        d, why = screens.done_tail(lines, top + 1)
        self.assertIsNone(d)
        self.assertIn("drawn after the turn", why)

    def test_done_tail_without_a_done_line(self):
        lines = [l for l in self.lines("finished.txt") if "done 6:39" not in l]
        d, why = screens.done_tail(lines, self.top(lines))
        self.assertIsNone(d)
        self.assertIn("not on the screen", why)

    def test_last_bullet(self):
        lines = self.lines("finished-other-turn-real.txt")
        self.assertEqual(screens.last_bullet(lines, self.top(lines)), "⏺ OK")
        self.assertIsNone(screens.last_bullet(["x", "y"], 2))

    def test_hint_reason_recap(self):
        lines = self.lines("finished-recap-wrapped-real.txt")
        lines.append("  /tasks to see subagents")
        top = self.top(lines, hint_ok=True)
        self.assertIsNotNone(screens.hint_reason(lines, [self.PATH], top))
        self.assertIsNone(screens.hint_reason(lines, [self.PATH], top, recap=True))


    # Harness notices. The two strings below are a peer's observation (a report of what an idle seat's screen showed,
    # with the middle of the second elided by the reporter), not a capture held here: the prefix `› Message from @` and
    # the notice's closing words are what the patterns rely on.
    ECHO = "› Message from @orchestrator-peer…: Re-seat gate only: the orchestrator sent this into an idle seat"
    NOTICE = "∷ A process claiming the address asked to be told when this session is next idle"

    def with_line(self, line, name="finished.txt", after="✻ Worked for 2m 24s · done 6:39 AM"):
        """The fixture with `line` drawn right after the done line."""
        text = screen_text(name, self.PATH)
        return screens.lines_of(text.replace(after, after + "\n\n" + line))

    def test_echo_is_not_a_spinner(self):
        lines = self.with_line(self.ECHO)
        self.assertTrue(screens.SPINNER_WIDE.match(self.ECHO), "control: the old wide test read the echo as a spinner")
        self.assertFalse(screens.is_running_wide(lines))

    def test_echo_beside_a_real_spinner_still_reads_running(self):
        lines = self.with_line(self.ECHO) + ["✻ Crunching… (3s)"]
        self.assertTrue(screens.is_running_wide(lines))

    def test_echo_beside_a_wide_only_spinner_still_reads_running(self):
        """A spinner with no timer is caught only by the wide test, so this fails if the echo exempts the whole screen."""
        for spinner in ("✻ Crunching…", "✻ Reading a few files…"):
            lines = self.with_line(self.ECHO + "\n\n" + spinner)
            self.assertFalse(screens.is_running([l for l in lines]), "control: the strict test misses %r" % spinner)
            self.assertTrue(screens.is_running_wide(lines), spinner)

    def test_echo_beside_esc_to_interrupt_still_reads_running(self):
        lines = [l + " · esc to interrupt" if "bypass permissions" in l else l for l in self.with_line(self.ECHO)]
        self.assertTrue(screens.is_running_wide(lines))

    def test_other_glyph_line_with_an_ellipsis_still_reads_running(self):
        """Only the harness's fixed prefix is skipped, never a glyph rule."""
        for line in ("› Messages pending…", "› Message from the planner…", "› Something else entirely…",
                     "∷ Working on it…"):
            self.assertTrue(screens.is_running_wide(self.with_line(line)), line)

    # The status line's PR row under the input box: a glyph, a label and a title cut with `…`, which the wide test's
    # shape also describes. It is the footer's, never a turn's spinner.
    PR_ROW = "  ⇄ open ✗3 ✎ +257/-21 feat(api): expose some words_…"

    def test_pr_row_in_the_footer_is_not_a_spinner(self):
        lines = self.lines("finished.txt") + [self.PR_ROW]
        self.assertTrue(screens.SPINNER_WIDE.match(self.PR_ROW), "control: the shape matches the wide test")
        self.assertFalse(screens.is_running_wide(lines))

    def test_pr_row_in_the_footer_beside_a_spinner_above_the_box_reads_running(self):
        lines = self.with_line("✻ Crunching…") + [self.PR_ROW]
        self.assertFalse(screens.is_running(lines), "control: only the wide test catches a timerless spinner")
        self.assertTrue(screens.is_running_wide(lines))

    def test_pr_row_on_a_screen_that_lost_its_rules_is_not_a_spinner(self):
        lines = self.lines("finished-degraded-box.txt")
        self.assertIsNone(screens.last_rule(lines), "control: the fixture has no rule line")
        self.assertFalse(screens.is_running_wide(lines + [self.PR_ROW]))

    def test_rule_less_screen_with_no_prompt_row_keeps_the_whole_tail(self):
        """No rule and no `❯` row: nothing says where the box is, so a spinner-shaped last line reads running."""
        self.assertTrue(screens.is_running_wide(["some output", "✻ Crunching…"]))

    def test_wide_test_reaches_no_further_above_the_box_than_the_last_15_lines(self):
        pad = ["plain"] * 20
        box = self.lines("finished.txt")
        far = pad + ["✻ Crunching…"] + ["plain"] * 3 + box
        self.assertFalse(screens.is_running_wide(far))

    def test_stray_rule_with_a_spinner_below_it_and_no_box_reads_running(self):
        """The last rule is not the input box's: nothing confirms a box, so the whole tail counts."""
        lines = ["output", "─" * 40, "✻ Crunching…"]
        self.assertFalse(screens.is_running(lines), "control: only the wide test catches a timerless spinner")
        self.assertTrue(screens.is_running_wide(lines))

    def test_wrapped_draft_in_the_box_is_not_a_spinner(self):
        """A multi-row draft: the cut still lands on the box's top rule, so the `❯` row is not read."""
        lines = self.lines("finished.txt")
        r = screens.last_rule(lines)
        lines[r - 1:r] = ["❯ please check the foo…", "  and then the bar"]
        self.assertTrue(screens.SPINNER_WIDE.match(lines[r - 1]), "control: the draft row has the spinner shape")
        self.assertFalse(screens.is_running_wide(lines))

    def with_echo_above(self, name="finished.txt"):
        """The fixture with the echo drawn above the turn that answered it (the shape of `finished-recap-wrapped-real.txt`)."""
        return screens.lines_of(self.ECHO + "\n\n" + screen_text(name, self.PATH))

    def test_after_done_accepts_the_notice(self):
        lines = self.with_line(self.NOTICE)
        top = self.top(lines)
        self.assertIsNone(screens.after_done(lines, screens.done_tail(lines, top)[0], top))

    def test_notice_beside_an_update_notice_is_accepted(self):
        lines = self.with_line(self.NOTICE + "\n" + " " * 60 + "✔ Update installed · /restart to apply")
        self.assertIsNone(screens.done_tail(lines, self.top(lines))[1])

    def test_echo_below_the_done_line_refuses_with_its_own_reason(self):
        """A message newer than the last finished turn: its turn is pending or about to start."""
        for tail in (self.ECHO, self.ECHO + "\n" + self.NOTICE, self.NOTICE + "\n" + self.ECHO):
            lines = self.with_line(tail)
            top = self.top(lines)
            d, why = screens.done_tail(lines, top)
            self.assertIsNone(d, tail)
            self.assertIn("a message arrived after the last turn", why)
            self.assertIn("a message arrived after the last turn", screens.done_line_reason(lines, [self.PATH], top))

    def test_message_after_last_turn_anchors_on_the_done_line_done_tail_uses(self):
        """A time-less `✻ ... for` line below the done line is not the anchor (as in `done_tail`), and with no done line
        visible an echo counts as pending."""
        base = self.with_line(self.ECHO + "\n✻ Baked for 5s")
        top = self.top(base)
        self.assertTrue(screens.message_after_last_turn(base, top))
        self.assertIsNone(screens.done_tail(base, top)[0])
        above = self.with_echo_above()
        self.assertFalse(screens.message_after_last_turn(above, self.top(above)))
        no_done = [l for l in self.with_line(self.ECHO) if "done 6:39" not in l]
        self.assertTrue(screens.message_after_last_turn(no_done, self.top(no_done)))
        plain = [l for l in self.lines("finished.txt") if "done 6:39" not in l]
        self.assertFalse(screens.message_after_last_turn(plain, self.top(plain)))

    def test_echo_above_the_done_line_is_tolerated(self):
        """Its turn already ran and finished: the echo is above the last done line (the shape of a real capture)."""
        lines = self.with_echo_above()
        top = self.top(lines)
        self.assertFalse(screens.is_running_wide(lines))
        self.assertIsNone(screens.done_tail(lines, top)[1])
        self.assertIsNone(screens.done_line_reason(lines, [self.PATH], top))

    NB = "\u00a0"
    COMPACTED = ('∷ Compacted while idle, before the prompt cache expired · turn off with "idleCompaction": false in '
                 'settings.json')

    def compaction(self, *bullets, closing=True):
        return "\n".join(list(bullets) + ([""] + [self.COMPACTED] if closing else []))

    def test_idle_compaction_block_is_accepted(self):
        """The shapes of an idle-compacted seat: a non-breaking or a plain space after `⎿`, wrapped paths, the skills
        line, with and without the update notice after it (the fixture holds the notice)."""
        lines = self.lines("finished-idle-compaction.txt")
        self.assertTrue(any(self.NB in l for l in lines), "control: the fixture holds a non-breaking space")
        top = self.top(lines)
        self.assertIsNone(screens.done_tail(lines, top, recap=True)[1])
        self.assertIsNone(screens.done_line_reason(lines, [self.PATH], top, recap=True))
        for block in (
                self.compaction("  ⎿ " + self.NB + "Referenced file docs/notes.md"),
                self.compaction("  ⎿  Referenced file docs/notes.md", "  ⎿  Skills restored (a:b)"),
                self.compaction("  ⎿ " + self.NB + "Referenced file /a/very/long/path/that/wraps/onto/",
                                "     the/next/line.md", "  ⎿ " + self.NB + "Referenced file docs/two.md")):
            lines = self.with_line(block)
            top = self.top(lines)
            self.assertIsNone(screens.done_tail(lines, top)[1], block)
            self.assertIsNone(screens.done_line_reason(lines, [self.PATH], top), block)

    def test_idle_compaction_with_the_path_wrapped_whole_below_the_done_line(self):
        """The continuation is listed as a referenced file, its path alone on a wrap line: the anchor is the line above
        the done line, so the screen still reads as the turn that named it (`done_line_reason` and `classify`)."""
        lines = self.with_line(self.compaction("  ⎿ " + self.NB + "Referenced file", "     " + self.PATH))
        top = self.top(lines)
        self.assertIsNone(screens.done_line_reason(lines, [self.PATH], top))
        text = "\n".join(lines)
        self.assertEqual(screens.classify(text, self.PATH, None)[2], "no hand-over time on the address")

    def test_idle_compaction_after_a_recap_and_with_a_long_skills_line(self):
        recap = "※ recap: Finished the slice; the report is on disk."
        skills = ["  ⎿  Skills restored (a:b, c:d,"] + ["     e:f, g:h, i:j,"] * 12 + ["     k:l)"]
        for lead in (recap + "\n\n", recap + "\n"):
            lines = self.with_line(lead + self.compaction("  ⎿  Referenced file docs/a.md", *skills))
            top = self.top(lines)
            self.assertIsNone(screens.done_line_reason(lines, [self.PATH], top, recap=True), lead)
            self.assertFalse(screens.is_running_wide(lines))

    def test_the_path_only_in_the_compaction_listing_is_not_the_turns_mention(self):
        """With the continuation named only as a referenced file below the done line, no turn named it: `other`."""
        text = screen_text("finished.txt", self.PATH).replace(self.PATH, "docs/other.md")
        lines = screens.lines_of(text.replace(
            "done 6:39 AM", "done 6:39 AM\n\n" + self.compaction("  ⎿ " + self.NB + "Referenced file " + self.PATH)))
        self.assertIn("no continuation path line", screens.done_line_reason(lines, [self.PATH], self.top(lines)))

    def test_a_later_finished_turn_after_an_earlier_compaction_is_finished(self):
        """Turn one, a compaction block, then turn two that names the path and finishes: the anchor is turn two's."""
        done = "✻ Worked for 2m 24s · done 6:39 AM"
        first = "✻ Baked for 1m 1s · done 6:10 AM\n\n" + self.compaction("  ⎿  Referenced file docs/a.md") + "\n\n"
        text = screen_text("finished.txt", self.PATH)
        lines = screens.lines_of(text.replace(done, first + "⏺ The next turn: " + self.PATH + "\n\n" + done))
        self.assertIsNone(screens.done_line_reason(lines, [self.PATH], self.top(lines)))

    def test_idle_compaction_bullet_with_an_ellipsis_is_not_a_spinner(self):
        lines = self.with_line(self.compaction("  ⎿  Referenced file /a/b/…/c.md", "  ⎿  Skills restored (a:b, …)"))
        self.assertTrue(screens.SPINNER_WIDE.match("  ⎿  Skills restored (a:b, …)"), "control: spinner-shaped")
        self.assertFalse(screens.is_running_wide(lines))

    def test_idle_compaction_near_misses_refuse(self):
        bullet = "  ⎿ " + self.NB + "Referenced file docs/notes.md"
        for what, tail in (
                ("a bullet alone", bullet),
                ("a stray other bullet", "  ⎿ " + self.NB + "Something else"),
                ("bullets then an unrecognised line", self.compaction(bullet) + "\nsome typed text"),
                ("bullets not closed by the compaction line", self.compaction(bullet, closing=False)),
                ("bullets, then an unrecognised line before the closing line",
                 bullet + "\nplain text\n\n" + self.COMPACTED),
                ("the closing line alone", self.COMPACTED),
                ("a skills line without a file bullet", self.compaction("  ⎿  Skills restored (a:b)")),
                ("a skills line before a file bullet", self.compaction("  ⎿  Skills restored (a:b)", bullet)),
                ("typed text indented four columns", self.compaction(bullet, "    please start the next slice")),
                ("a wrap line that is an agent bullet", self.compaction(bullet, "     ⏺ text")),
                ("a wrap line that is a message echo", self.compaction(bullet, "     › Message from @x: go")),
                ("seven wrap lines", self.compaction(bullet, *["     more"] * 7)),
                ("a notice line under a bullet", self.compaction(bullet, "     ✔ Update installed · /restart to apply")),
                ("bullets closed by another notice", bullet + "\n\n∷ some other notice"),
                ("a bullet at the left margin", self.compaction("⎿ Referenced file docs/notes.md"))):
            lines = self.with_line(tail)
            d, why = screens.done_tail(lines, self.top(lines))
            self.assertIsNone(d, what)
            self.assertIn("unrecognised line", why, what)

    def test_after_done_still_refuses_an_unknown_line(self):
        for line in ("› Messages pending", "› Message", "∷ some other notice", "⏺ drawn after the turn",
                     "› Message from", "plain text"):
            lines = self.with_line(line)
            top = self.top(lines)
            d, why = screens.done_tail(lines, top)
            self.assertIsNone(d, line)
            self.assertIn("unrecognised line", why)


    def test_landed_does_not_read_an_echo_as_the_prompt_landing(self):
        """`landed` (the successor's read-back) takes the shared reading: an echo is neither a spinner nor the path."""
        import types
        import seatreseat
        ctx = types.SimpleNamespace(paths=[self.PATH])
        self.assertIsNone(seatreseat.landed(ctx, (screens.lines_of(self.ECHO + "\n" + RULE + "\n❯ \n" + RULE))))
        self.assertEqual(seatreseat.landed(ctx, screens.lines_of(self.ECHO + "\n✻ Crunching…\n" + RULE + "\n❯ \n" + RULE)), "running")


# A titled input-box rule, from a real capture: 39 `─`, the session's title and its `(Branch)` tag, one closing `─`, 150
# columns, as wide as the bottom rule. The title here is neutral text of the same length.
TITLE_SHORT = "Review the draft (Branch)"
TITLE_FULL = "Review the draft and list what is left to do now before the next step of the plan, then start on it (Branch)"
PLAIN = "─" * 150
RESTORED = "⏺ Background shell command didn't finish before the previous session ended"
RESTORED_HINT = " " * 100 + "new task? /clear to save 280.2k tokens"


def titled_rule(title, width=150, left=39):
    return "─" * left + " " + title + " " + "─" * max(1, width - left - len(title) - 2)


class ScreensTitledRuleTests(SeatReseatCase):
    """A titled top rule (a named or branched session) is a rule; a text line is not; the restored-session line is a
    harness notice, once, in its own slot."""

    def titled(self, text, title=TITLE_SHORT, top=True, bottom=False, width=150):
        """`text` (a fixture whose box rules are `RULE`) with its top and/or bottom rule titled."""
        text = text.replace(RULE, PLAIN)  # the fixtures' rules are 120 wide; the capture's are 150
        head, _, tail = text.rpartition(PLAIN + "\n❯")
        box = text[len(head):]
        if top:
            box = box.replace(PLAIN, titled_rule(title, width), 1)
        if bottom:
            box = box[:box.rindex(PLAIN)] + titled_rule(title, width) + box[box.rindex(PLAIN) + len(PLAIN):]
        return head + box

    def test_the_capture_shape_is_150_columns_with_a_one_dash_closing_run(self):
        line = titled_rule(TITLE_FULL)
        self.assertEqual(len(line), 150)
        self.assertTrue(line.endswith(" ─") and not line.endswith("──"))

    def test_a_titled_top_rule_is_a_rule(self):
        for title in (TITLE_SHORT, TITLE_FULL, "x"):
            self.assertTrue(screens.is_top_rule(titled_rule(title), PLAIN), title)
            self.assertFalse(screens.is_rule(titled_rule(title)), title)

    def test_an_idle_seat_with_a_titled_top_rule_passes_the_gate(self):
        for title in (TITLE_SHORT, TITLE_FULL):
            with self.subTest(title):
                proc = self.dry(self.titled(self.screen("finished.txt"), title))
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_an_untitled_box_still_passes(self):
        self.assertEqual(self.dry(self.screen("finished.txt")).returncode, 0)

    def test_a_titled_bottom_rule_is_not_one(self):
        """Only the top rule is seen titled (a capture); a titled line under the prompt row is not the box's bottom."""
        self.assertFalse(screens.is_rule(titled_rule(TITLE_SHORT)))
        text = self.titled(self.screen("finished.txt"), top=False, bottom=True)
        self.assertIn(TITLE_SHORT, text)
        self.assert_refused(self.dry(text), EXIT_REFUSED, "input box")
        both = self.titled(self.screen("finished.txt"), bottom=True)
        self.assert_refused(self.dry(both), EXIT_REFUSED, "input box")

    def test_a_titled_line_of_another_width_is_text(self):
        """A short titled line over a full-width bottom rule is not the top rule (a prose line could be shaped so)."""
        for width in (60, 149, 151):
            with self.subTest(width):
                text = self.titled(self.screen("finished.txt"), width=width)
                self.assertNotIn(TITLE_SHORT + " " + "─" * 200, text)
                self.assert_refused(self.dry(text), EXIT_REFUSED, "no input box")

    def test_a_title_naming_a_structure_glyph_or_a_spinner_is_not_a_rule(self):
        for title in ("⏺ Working… (3s · esc to interrupt)", "step 2 · esc to interrupt", "❯ typed", "✻ Crunching", "a ⎿ b", "note ※ x"):
            with self.subTest(title):
                text = self.titled(self.screen("finished.txt"), title)
                self.assert_refused(self.dry(text), EXIT_REFUSED, "no input box")

    def test_the_update_notice_directly_above_a_titled_rule_passes(self):
        """The capture's layout: the right-aligned notice on the row above the titled rule, no blank line between."""
        notice = " " * 110 + "✔ Update installed · /restart to apply"
        text = self.titled(self.after_done(notice).replace(notice + "\n\n", notice + "\n"))
        self.assertIn(notice + "\n─", text)
        self.assertEqual(self.dry(text).returncode, 0)

    @staticmethod
    def fit(head, middle="", tail=""):
        """`head + middle + tail`, the middle repeated or cut so the line is 150 columns: only the line's shape, never its
        width, can make `is_top_rule` refuse it."""
        room = 150 - len(head) - len(tail)
        return head + (middle * room)[:room] + tail

    def not_rules(self):
        return (self.fit("a ─── b ", "x"), self.fit("── heading ── ", "x"), self.fit("─" * 2 + " ", "x", " ─"),
                self.fit("─" * 12 + " ", "x"), self.fit("─" * 12 + " ", "x", "─"), self.fit(" " + "─" * 39 + " ", "x", " ─"),
                self.fit("x " + "─" * 39 + " ", "x", " ─"), self.fit("─" * 39 + "  ", "x", " ─"),
                self.fit("see the table ─ and then ", "─", ""), self.fit("─" * 39 + " ", "x", " ─ more words"),
                self.fit("─" * 39 + " ", "x", " ─ "[:2] + "x"), "")

    def test_text_that_is_not_a_rule_is_not_one(self):
        for line in self.not_rules():
            with self.subTest(line):
                if line:
                    self.assertEqual(len(line), 150)
                self.assertFalse(screens.is_rule(line))
                self.assertFalse(screens.is_top_rule(line, PLAIN))

    def test_the_planted_shape_that_is_a_rule_passes_at_the_same_width(self):
        self.assertTrue(screens.is_top_rule(self.fit("─" * 39 + " ", "x", " ─"), PLAIN))
        self.assertTrue(screens.is_top_rule(self.fit("─" * 3 + " ", "x", " ─" * 1), PLAIN) is False)  # 3 + a closing run: under ten in all

    def test_a_text_line_in_the_rule_position_is_no_box(self):
        for line in self.not_rules()[:-1]:
            with self.subTest(line):
                text = self.titled(self.screen("finished.txt")).replace(titled_rule(TITLE_SHORT), line)
                self.assertIn(line, text)
                self.assert_refused(self.dry(text), EXIT_REFUSED, "no input box")

    def test_a_working_seat_with_a_titled_rule_still_refuses(self):
        text = self.titled(self.screen("finished.txt"))
        busy = text.replace("(shift+tab to cycle)", "· esc to interrupt")
        self.assert_refused(self.dry(busy), EXIT_REFUSED, "running")
        shell = text.replace("(shift+tab to cycle)", "· 1 shell · ↓ to manage")
        self.assert_refused(self.dry(shell), EXIT_REFUSED, "shell, task or monitor")
        spinner = self.titled(self.after_done("✻ Crunching… (3s)"))
        self.assert_refused(self.dry(spinner), EXIT_REFUSED, "running")

    def test_a_titled_rule_is_the_top_rule_for_landed(self):
        import seatreseat
        import types
        ctx = types.SimpleNamespace(paths=[self.cont])
        top, bottom = titled_rule(TITLE_SHORT), "─" * 150
        submitted = "❯ Read %s and follow it.\n\n⏺ Reading it.\n\n" % self.cont + top + "\n❯ \n" + bottom
        self.assertEqual(seatreseat.landed(ctx, screens.lines_of(submitted)), "path on screen")
        draft = top + "\n❯ Read %s and follow it.\n" % self.cont + bottom
        self.assertIsNone(seatreseat.landed(ctx, screens.lines_of(draft)))

    def test_a_spinner_above_a_titled_box_reads_running(self):
        text = self.titled(self.after_done("✻ Crunching… (3s)"))
        self.assertTrue(screens.is_running_wide(screens.lines_of(text)))

    def test_wide_and_combining_characters_in_a_title_are_measured_by_columns(self):
        """Emoji and joiners are NOT covered: how the harness pads such a title is not captured, so they read as no box."""
        for title in ("Cafe\u0301 review (Branch)", "\u0e01\u0e31 review (Branch)", "审查草稿 (Branch)"):
            with self.subTest(title):
                wide = sum(2 if c in "审查草稿" else 0 if c in "\u0301\u0e31" else 1 for c in title)
                line = "─" * 39 + " " + title + " " + "─" * (150 - 39 - wide - 2)
                self.assertTrue(screens.is_top_rule(line, PLAIN), title)
        family = "Fix login 👨\u200d👩\u200d👧 (Branch)"
        self.assertFalse(screens.is_top_rule("─" * 39 + " " + family + " " + "─" * 80, PLAIN))

    def test_a_spinner_shaped_footer_row_under_a_titled_box_is_not_a_spinner(self):
        """The footer row cut by `…` sits under the box: `above_box` cuts at the titled top rule, so it is not read."""
        text = self.titled(self.screen("finished.txt")).replace("(shift+tab to cycle)", "(shift+tab to cycle)\n  ⏵ PR 12: Review the draft title is cut…")
        self.assertFalse(screens.is_running_wide(screens.lines_of(text)))

    def test_a_wrapped_recap_under_a_titled_rule_is_judged_by_the_gate(self):
        wrap = ("※ recap: Goal: make a change land safely. A pull request is open, and the next action is waiting for a review of the "
                "head, then running the checks and reporting ready.")
        unwrapped_ok = self.after_done("※ recap: " + "word " * 5)
        self.assertEqual(self.dry(self.titled(unwrapped_ok), "--accept-turn", "why").returncode, 0)
        bad = self.titled(self.after_done(wrap[:60], "  " + wrap[60:]))  # a wrap far short of the width: breaks rule (e)
        self.assert_refused(self.dry(bad), EXIT_REFUSED)

    def test_a_wrapped_recap_under_a_titled_rule_is_judged_by_the_plain_rule_width(self):
        """Rule (e) of the recap wrap reads the box's width; a titled top rule gives the bottom rule's, not its own."""
        lines = screens.lines_of(self.titled(self.after_done("※ recap: x"), width=150))
        top = next(i for i, l in enumerate(lines) if TITLE_SHORT in l)
        self.assertEqual(screens.box_width(lines, top), 150)
        self.assertEqual(screens.box_width(lines, top + 1), 0)

    def test_the_restored_session_line_passes_with_and_without_the_hint(self):
        for rows in ((RESTORED,), (RESTORED, RESTORED_HINT), (RESTORED, "", RESTORED_HINT)):
            with self.subTest(rows):
                proc = self.dry(self.after_done(*rows))
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_the_restored_session_line_passes_under_a_titled_rule_and_with_accept_turn(self):
        text = self.titled(self.after_done(RESTORED, RESTORED_HINT))
        self.assertEqual(self.dry(text).returncode, 0)
        self.assertEqual(self.dry(self.after_done(RESTORED), "--accept-turn", "why").returncode, 0)

    def test_the_restored_session_line_is_for_that_sentence_only(self):
        for rows in ((RESTORED + " now",), (RESTORED, RESTORED), ("⏺ Background shell command didn't finish",),
                     ("⏺ Background workflow didn't finish before the previous session ended",),
                     ("⏺ I ran the build and it passed",), ("  " + RESTORED,), (RESTORED[2:],),
                     (RESTORED, RESTORED_HINT, RESTORED), (RESTORED_HINT, RESTORED),
                     (RESTORED.replace("didn't", "didn\u2019t"),)):
            with self.subTest(rows):
                self.assert_refused(self.dry(self.after_done(*rows)), EXIT_REFUSED, "unrecognised line")

    def test_the_restored_session_line_after_a_recap_or_before_a_survey_passes(self):
        recap = "※ recap: did the thing"
        survey = "⏺ How is Claude doing this session? (optional)\n  1: Bad    2: Fine    3: Good    0: Dismiss"
        for rows in ((recap, RESTORED), (recap, "", RESTORED, RESTORED_HINT), (RESTORED, survey)):
            with self.subTest(rows):
                self.assertEqual(self.dry(self.after_done(*rows)).returncode, 0)

    def test_a_screen_that_starts_drawing_after_the_restored_line_refuses_on_the_second_read(self):
        idle = self.after_done(RESTORED, RESTORED_HINT)
        busy = self.after_done(RESTORED, "✻ Crunching… (3s)")
        self.world(pred=[idle, busy])
        self.assert_refused(self.run_cmd("--dry-run"), EXIT_REFUSED)

    def test_the_restored_session_line_is_not_what_the_turn_said_last(self):
        lines = screens.lines_of(self.after_done("⏺ the real last words", RESTORED))
        self.assertEqual(screens.last_bullet(lines, len(lines) - 4), "⏺ the real last words")

    def test_the_restored_session_line_is_first_after_the_done_line(self):
        bullet = "  ⎿  Referenced file /x/y.md"
        notice = "∷ Compacted while idle"
        self.assertEqual(self.dry(self.after_done(RESTORED, bullet, "", notice)).returncode, 0)
        self.assert_refused(self.dry(self.after_done(bullet, "", notice, RESTORED)), EXIT_REFUSED, "unrecognised line")

    def test_the_restored_session_line_above_the_done_line_is_not_the_slot(self):
        text = self.screen("finished.txt").replace(DONE, RESTORED + "\n" + DONE)
        self.assert_refused(self.dry(text), EXIT_REFUSED, "continuation path")


class ScreensWrappedPathTests(SeatReseatCase):
    """A continuation path longer than the terminal is drawn over two or more rows; the gate joins them only when each
    row but the last fills the terminal, and only into the continuation's own path. Screens are synthetic (neutral
    text): there is no capture of one."""

    WIDTH = 120
    TARGET = 140  # the continuation path's length

    def setUp(self):
        super().setUp()
        name = "seat-x-CONTINUATION.md"
        pad = max(1, self.TARGET - len(os.path.join(self.tmp, "", name)) - 1)
        deep = os.path.join(self.tmp, "d" * pad)
        os.makedirs(deep)
        self.cont = os.path.join(deep, name)
        self.write_continuation(valid=True)
        self.assertEqual(len(self.cont), self.TARGET)

    def rows(self, indent="", width=None):
        """The path as the terminal draws it: every row but the last exactly `width` columns, the rest after `indent`."""
        width = width or self.WIDTH
        out, rest = [], "  " + self.cont
        while len(rest) > width:
            out.append(rest[:width])
            rest = indent + rest[width:]
        return out + [rest]

    def screen_with(self, rows):
        return self.screen("finished.txt").replace("  " + self.cont, "\n".join(rows))

    def test_a_path_wrapped_over_two_rows_passes_the_gate(self):
        for indent in ("", "  "):
            with self.subTest(indent=indent):
                rows = self.rows(indent)
                self.assertEqual(len(rows), 2)
                self.assertEqual(self.dry(self.screen_with(rows)).returncode, 0)

    def test_a_path_wrapped_over_three_rows_passes_the_gate(self):
        rows = self.rows("", width=50)
        self.assertGreaterEqual(len(rows), 3)
        text = self.screen("finished.txt").replace("─" * 120, "─" * 50)
        self.assertEqual(self.dry(text.replace("  " + self.cont, "\n".join(rows))).returncode, 0)

    def test_an_unwrapped_path_still_passes(self):
        self.assertEqual(self.dry(self.screen("finished.txt")).returncode, 0)

    def test_a_first_row_short_of_the_width_is_not_joined(self):
        rows = self.rows()
        short = [rows[0][:-5], rows[0][-5:] + rows[1]]  # the break falls early: not a terminal wrap
        self.assert_refused(self.dry(self.screen_with(short)), EXIT_REFUSED, "continuation path")

    def test_a_wrap_that_misses_the_path_by_a_character_is_refused(self):
        rows = self.rows()
        near = [rows[0], rows[1].strip()[:-1] + "Z"]
        self.assert_refused(self.dry(self.screen_with(near)), EXIT_REFUSED, "continuation path")

    def test_a_longer_path_that_ends_in_the_continuation_path_is_not_joined(self):
        """Planted violation: the rows above fill the terminal and end in a path character, so the continuation's rows
        are the tail of a longer path, not the turn's mention."""
        rows = self.rows()
        longer = ["  /" + "p" * (self.WIDTH - 3)] + rows
        self.assert_refused(self.dry(self.screen_with(longer)), EXIT_REFUSED, "continuation path")
        spaced = ["  some words then a path /" + "p" * (self.WIDTH - 26)] + rows  # ends in a path character too
        self.assert_refused(self.dry(self.screen_with(spaced)), EXIT_REFUSED, "continuation path")

    def test_a_prose_row_above_the_wrapped_path_is_still_the_turns_mention(self):
        self.assertEqual(self.dry(self.screen_with(["  see the path below:"] + self.rows())).returncode, 0)

    def test_a_multi_row_echo_of_the_prompt_is_not_the_turns_path(self):
        """Planted violation: the echoed prompt's own first row sits above the full rows the path starts on."""
        rows = self.rows()
        echo = ["❯ Read " + "x" * (self.WIDTH - 7)] + rows
        self.assert_refused(self.dry(self.screen_with(echo)), EXIT_REFUSED, "continuation path")

    def test_a_prompt_row_that_is_the_paths_first_row_or_sits_just_above_it_is_not_the_turns_path(self):
        """Planted violations: the `❯` row is the path's first row under a full row, or a short `❯ Read` row precedes the path."""
        rows = self.rows()
        first = ["  " + "y" * (self.WIDTH - 2), "❯ Read " + self.cont[:self.WIDTH - 7], self.cont[self.WIDTH - 7:]]
        self.assert_refused(self.dry(self.screen_with(first)), EXIT_REFUSED, "continuation path")
        short = ["❯ Read"] + [r.strip() for r in rows]
        self.assert_refused(self.dry(self.screen_with(short)), EXIT_REFUSED, "continuation path")

    def test_the_successor_landing_joins_a_wrapped_echo_of_its_prompt(self):
        import types
        import seatreseat
        echo = ["❯ Read " + self.cont[:self.WIDTH - 7], self.cont[self.WIDTH - 7:] + " and follow it."]
        ctx = types.SimpleNamespace(paths=[self.cont])
        lines = screens.lines_of("\n".join(echo) + "\n\n" + DONE + "\n" + RULE + "\n❯ \n" + RULE)
        self.assertEqual(seatreseat.landed(ctx, lines), "path on screen")

    def test_a_short_wrapped_prompt_above_the_path_is_still_a_prompt_block(self):
        """Planted violation: short rows between the `❯` row and the path hide the prompt from a one-row look."""
        rows = self.rows()
        text = ["❯ Please finish and then read", "  the continuation file at"] + rows
        self.assert_refused(self.dry(self.screen_with(text)), EXIT_REFUSED, "continuation path")

    def test_the_landing_check_still_refuses_what_is_not_the_echo(self):
        """Planted violations for `echo_ok`: a draft inside the input box, and a wrapped path that is the tail of a longer one."""
        import types
        import seatreseat
        ctx = types.SimpleNamespace(paths=[self.cont])
        echo = ["❯ Read " + self.cont[:self.WIDTH - 7], self.cont[self.WIDTH - 7:] + " and follow it."]
        drafted = screens.lines_of("\n".join(["", RULE, *echo, RULE, "  footer"]))
        self.assertIsNone(seatreseat.landed(ctx, drafted))
        longer = screens.lines_of("\n".join(["  /" + "p" * (self.WIDTH - 3)] + [r for r in self.rows()] + ["", DONE, RULE, "❯ ", RULE]))
        self.assertIsNone(seatreseat.landed(ctx, longer))

    def test_a_five_row_path_is_not_joined(self):
        rows = self.rows("", width=30)
        self.assertGreaterEqual(len(rows), 5)
        text = self.screen("finished.txt").replace("─" * 120, "─" * 30)
        self.assert_refused(self.dry(text.replace("  " + self.cont, "\n".join(rows))), EXIT_REFUSED, "continuation path")

    def test_the_full_row_bounds(self):
        rows = self.rows()
        for cut, ok in ((0, True), (1, False), (4, False)):
            with self.subTest(cut=cut):
                first = rows[0][:self.WIDTH - cut]
                shifted = [first, rows[0][self.WIDTH - cut:] + rows[1]]
                proc = self.dry(self.screen_with(shifted))
                self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        wide = [rows[0] + " ", rows[1]]  # one column past the rule
        self.assertEqual(self.dry(self.screen_with(wide)).returncode, 0)  # the space is trailing: cut, still full
        over = [rows[0] + "Z", rows[1]]  # a row wider than the terminal is not a wrap
        self.assert_refused(self.dry(self.screen_with(over)), EXIT_REFUSED, "continuation path")

    def test_a_screen_with_no_rule_joins_nothing(self):
        rows = self.rows()
        lines = screens.lines_of("\n".join(rows) + "\n\n" + DONE)
        self.assertIsNone(screens.path_line(lines, [self.cont], screens.screen_width(lines)))

    def test_the_shared_reading_finds_the_last_row(self):
        """`turn_path_line` is the reading `orch-own-workspace` and the hand-over hint check share: it returns the row
        the done line follows."""
        lines = screens.lines_of(self.screen_with(self.rows()))
        found = screens.turn_path_line(lines, [self.cont], len(lines))
        self.assertEqual(lines[found].strip(), self.rows()[-1].strip())


class CaptureShapeWrappedPathTests(ScreensWrappedPathTests):
    """The shape of a real capture (Claude Code 2.1.348, 120 columns): a 196-character path as a reply's last line is
    drawn as one row of exactly 120 columns (the two-space indent and the path's first 118 characters) and a second
    row of the two-space indent and the rest (80 columns). The path here is neutral text of the same length."""

    TARGET = 196

    def test_the_captured_shape_passes_the_gate(self):
        rows = self.rows("  ")
        self.assertEqual([len(r) for r in rows], [120, 80])
        self.assertEqual(self.dry(self.screen_with(rows)).returncode, 0)


class ScreensOneRowPathTests(SeatReseatCase):
    """The continuation path drawn on one row gets the same two refusals the wrapped match has: not inside an echoed
    prompt block, not the tail of a longer path. Screens are synthetic (neutral text)."""

    def screen_with(self, rows):
        return self.screen("finished.txt").replace("  " + self.cont, "\n".join(rows))

    def test_a_plain_one_row_path_still_passes(self):
        self.assertEqual(self.dry(self.screen("finished.txt")).returncode, 0)
        self.assertEqual(self.dry(self.screen_with(["  see the path below:", "  " + self.cont])).returncode, 0)

    def test_a_prompt_row_directly_above_the_one_row_path_is_not_the_turns_path(self):
        """Planted violation: the echoed prompt's own row sits directly above the path."""
        text = self.screen_with(["❯ Please read", "  " + self.cont])
        self.assert_refused(self.dry(text), EXIT_REFUSED, "continuation path")

    def test_a_short_wrapped_prompt_row_between_the_prompt_and_the_one_row_path_is_refused(self):
        text = self.screen_with(["❯ Please finish and then read", "  the continuation file at", "  " + self.cont])
        self.assert_refused(self.dry(text), EXIT_REFUSED, "continuation path")

    def test_a_prompt_row_above_a_blank_row_does_not_reach_the_path(self):
        """KNOWN GAP: the block ends at a blank row (no capture shows a paragraph break inside an echoed prompt, so none
        is stepped over). This pins the unchanged reading, not a wanted one."""
        text = self.screen_with(["❯ Please read the file below", "", "  " + self.cont])
        self.assertEqual(self.dry(text).returncode, 0)

    def test_the_one_row_path_as_the_tail_of_a_longer_path_is_refused(self):
        """Planted violation: the row above fills the terminal and ends in a path character."""
        for above in ("  /" + "p" * 117, "  some words then a path /" + "p" * 94):
            with self.subTest(above=above[:20]):
                self.assertEqual(len(above), 120)
                self.assert_refused(self.dry(self.screen_with([above, "  " + self.cont])), EXIT_REFUSED,
                                    "continuation path")

    def test_a_full_prose_row_above_the_one_row_path_is_not_a_tail(self):
        """A full row of prose ending in a letter (or `:`) is how a long paragraph runs into a path on the next row."""
        for last in ("o", ":"):
            above = ("  " + "word " * 40)[:119] + last
            with self.subTest(last=last):
                self.assertEqual(len(above), 120)
                self.assertEqual(self.dry(self.screen_with([above, "  " + self.cont])).returncode, 0)

    def test_a_row_with_a_mention_of_its_own_beside_a_tail_is_still_a_mention(self):
        above = "  /" + "p" * 117
        text = self.screen_with([above, "  %s (again: %s)" % (self.cont, self.cont)])
        self.assertEqual(self.dry(text).returncode, 0)

    def test_a_one_row_echo_under_a_full_row_still_lands(self):
        import types
        import seatreseat
        ctx = types.SimpleNamespace(paths=[self.cont])
        lines = screens.lines_of("\n".join(["  " + "w" * 118, "❯ Read " + self.cont, "", DONE, RULE, "❯ ", RULE]))
        self.assertEqual(seatreseat.landed(ctx, lines), "path on screen")

    def test_the_tail_helper(self):
        full = "  /" + "p" * 117
        self.assertTrue(screens.tail_of_longer_path([full, "  /x"], 1, 2, 120, strict=True))
        self.assertFalse(screens.tail_of_longer_path([full, "  see /x"], 1, 6, 120, strict=True))
        self.assertFalse(screens.tail_of_longer_path([full, "  /x"], 1, 2, 0, strict=True))
        prose = "  " + "w" * 118
        self.assertTrue(screens.tail_of_longer_path([prose, "  /x"], 1, 2, 120))  # the wrapped match's wider test
        self.assertFalse(screens.tail_of_longer_path([prose, "  /x"], 1, 2, 120, strict=True))

    def test_a_full_row_that_does_not_end_in_a_path_character_is_not_a_tail(self):
        above = "  " + "words " * 19 + "end."
        self.assertEqual(len(above), 120)
        self.assertEqual(self.dry(self.screen_with([above, "  " + self.cont])).returncode, 0)

    def test_the_landing_check_keeps_a_one_row_echo_and_refuses_a_one_row_tail(self):
        import types
        import seatreseat
        ctx = types.SimpleNamespace(paths=[self.cont])
        tail = ["  /" + "p" * 117, "  " + self.cont, "", DONE, RULE, "❯ ", RULE]
        echo = ["❯ Read " + self.cont, "", DONE, RULE, "❯ ", RULE]
        self.assertEqual(seatreseat.landed(ctx, screens.lines_of("\n".join(echo))), "path on screen")
        self.assertIsNone(seatreseat.landed(ctx, screens.lines_of("\n".join(tail))))

    def test_the_shared_reading_refuses_both_for_orch_own_workspace_too(self):
        """`classify` (`orch-own-workspace`'s `by: screen`) takes both refusals; a plain screen gets past the path test."""
        for rows in (["❯ Please read", "  " + self.cont], ["  /" + "p" * 117, "  " + self.cont]):
            _, _, why = screens.classify(self.screen_with(rows), self.cont, None)
            self.assertEqual(why, "no continuation path line")
        _, _, why = screens.classify(self.screen("finished.txt"), self.cont, None)
        self.assertNotEqual(why, "no continuation path line")

    def test_the_prompt_block_helper(self):
        lines = ["❯ one", "  two", "  three", "", "  four", "⏺ five"]
        self.assertTrue(screens.in_prompt_block(lines, 2))
        self.assertFalse(screens.in_prompt_block(lines, 4))
        self.assertFalse(screens.in_prompt_block(lines, 5))


class RestoredLineNamedTests(SeatReseatCase):
    """The restored-session line is accepted, and the gate says so."""

    def test_the_restored_line_is_accepted_and_named(self):
        for extra in ((), ("--accept-turn", "why")):
            with self.subTest(extra):
                proc = self.dry(self.after_done(RESTORED, RESTORED_HINT), *extra)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(len([l for l in proc.stdout.splitlines() if l.startswith("restored: ")]), 1, proc.stdout)

    def test_the_restored_line_is_named_on_a_real_run_too(self):
        self.world(pred=[self.after_done(RESTORED)] * 3)
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len([l for l in proc.stdout.splitlines() if l.startswith("restored: ")]), 1, proc.stdout)

    def test_a_restored_line_that_appears_between_the_gate_and_the_close_is_named(self):
        plain, restored = self.screen("finished.txt"), self.after_done(RESTORED)
        self.world(pred=[plain, plain, restored])
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = proc.stdout.splitlines()
        named = [i for i, l in enumerate(out) if l.startswith("restored: ")]
        self.assertEqual(len(named), 1, proc.stdout)
        self.assertLess(named[0], [i for i, l in enumerate(out) if l.startswith("closed: ")][0])
        self.assertTrue(out[0].startswith("gate: ok"))
        self.assertIn("restarted during the re-seat", out[named[0]])

    def test_a_restored_line_at_the_gate_prints_the_gates_line_once(self):
        restored = self.after_done(RESTORED)
        self.world(pred=[restored] * 3)
        proc = self.run_cmd()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        named = [l for l in proc.stdout.splitlines() if l.startswith("restored: ")]
        self.assertEqual(len(named), 1, proc.stdout)
        self.assertNotIn("during the re-seat", named[0])

    def test_a_restored_line_between_the_gates_own_reads_still_refuses(self):
        self.world(pred=[self.screen("finished.txt"), self.after_done(RESTORED)])
        self.assert_refused(self.run_cmd("--dry-run"), EXIT_REFUSED, "changed between two reads")

    def test_no_restored_line_prints_none(self):
        proc = self.dry(self.screen("finished.txt"))
        self.assertNotIn("restored:", proc.stdout)

    def test_other_bullet_text_in_that_position_still_refuses(self):
        self.assert_refused(self.dry(self.after_done("⏺ I ran the build and it passed")), EXIT_REFUSED, "unrecognised line")

    def test_the_gate_line_itself_is_unchanged(self):
        proc = self.dry(self.after_done(RESTORED))
        self.assertIn("gate: ok (prompt row empty; the last turn ended on the continuation path; two reads match)",
                      proc.stdout)


IDLE = {"id": "claude", "state": "idle"}
WHY = "focused read: stopped on its continuation, prompt row empty"


class AcceptRulesMissingTests(SeatReseatCase):
    """`--accept-rules-missing "<why>"`: the orchestrator's assertion, from its own focused read of the pane, that a read which lost
    the input box's rules shows a seat stopped on its continuation with an empty prompt row. Every other gate check
    still runs; each test below but the first two plants one thing the flag must not pass."""

    def degraded(self, agents=False):
        """`finished-degraded-box.txt` (a real capture of a read that lost the rules), by default without its `← 1 agent` row."""
        text = self.screen("finished-degraded-box.txt")
        return text if agents else "\n".join(l for l in text.split("\n") if "← 1 agent" not in l)

    def flagged(self, pred, *extra, panes=None, env=None):
        """A run with the flag; by default the seat's pane is focused and idle, as the orchestrator leaves it."""
        self.world(pred=pred, panes=panes or focused(layout([[(PANE_PRED, PRED, IDLE)]]), PANE_PRED))
        return self.run_cmd("--accept-rules-missing", WHY, *extra, env=env)

    def later_panes(self, n, state):
        """The n-th `panes list` reports the agent in `state`, its pane focused."""
        self.put("panes-%d.json" % n, focused(layout([[(PANE_PRED, PRED, {"id": "claude", "state": state})]]), PANE_PRED))

    def test_the_flag_passes_a_rules_missing_screen_and_says_so(self):
        proc = self.flagged([self.degraded()], "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("gate: ok (prompt row not readable: input box rules missing from the read, accepted "
                      "(--accept-rules-missing: %s); the last turn ended on the continuation path; two reads match)"
                      % WHY, proc.stdout)

    def test_a_run_with_the_flag_closes_and_saves_the_reason(self):
        proc = self.flagged([self.degraded()])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("closed: %s (pane %s)" % (PRED, PANE_PRED), proc.stdout)
        saved = [l for l in proc.stdout.splitlines() if l.startswith("prompt row saved: ")]
        self.assertEqual(len(saved), 1, proc.stdout)
        with open(saved[0].split(": ", 1)[1], encoding="utf-8") as fh:
            self.assertIn("accept-rules-missing reason: %s" % WHY, fh.read())

    def test_without_the_flag_the_same_screen_refuses(self):
        self.world(pred=[self.degraded()], panes=layout([[(PANE_PRED, PRED, IDLE)]]))
        proc = self.run_cmd("--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "rules missing")

    def test_the_flag_needs_a_reason_and_stands_alone(self):
        for extra in ((" ",), ("--accept-turn", "x")):
            with self.subTest(extra):
                args = ("--accept-rules-missing",) + extra if extra == (" ",) else ("--accept-rules-missing", WHY) + extra
                proc = self.run_cmd("--dry-run", *args)
                self.assert_refused(proc, EXIT_BAD, "--accept-rules-missing")

    def test_a_running_turn_refuses(self):
        text = self.degraded().replace("\u273b Crunched", "\u2722 Pondering\u2026 (12s \u00b7 esc to interrupt)\n\u273b Crunched")
        self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "running")

    def test_a_queued_message_refuses(self):
        text = self.degraded().replace("\u273b Crunched", "  \u23bf  Queued \u00b7 press up to edit\n\u273b Crunched")
        self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "queued")

    def test_a_draft_in_the_prompt_row_refuses(self):
        text = self.degraded().replace("\u276f\u00a0", "\u276f\u00a0a draft the partner typed")
        proc = self.flagged([text], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "row holds text", "--accept-rules-missing does not pass such a read")
        self.assertNotIn("a draft the partner typed", proc.stderr)

    def test_no_blank_row_around_the_prompt_row_refuses(self):
        lines = self.degraded().split("\n")
        k = lines.index("\u276f\u00a0")
        lines[k + 1] = "   12"
        self.assert_refused(self.flagged(["\n".join(lines)], "--dry-run"), EXIT_REFUSED, "--accept-rules-missing",
                            "no blank line directly above and below")

    def test_an_agents_row_refuses_bare_or_with_its_tail(self):
        for text in (self.degraded(agents=True), self.degraded(agents=True).replace("\u2190 1 agent", "\u2190 1 agent \u00b7 \u2193 to manage")):
            with self.subTest(text[-40:]):
                self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "--accept-rules-missing")

    def test_a_bare_agents_row_refuses_by_the_agents_check(self):
        """Planted: `footer_reason` passes a bare `← 1 agent` row, so only the agents check refuses it."""
        self.assert_refused(self.flagged([self.degraded(agents=True)], "--dry-run"), EXIT_REFUSED, "agents row",
                            "a bare `\u2190 <n> agent` is refused too", "with its tail blanked")

    def test_a_shell_in_the_footer_refuses(self):
        text = self.degraded().replace("questions: 5 acro s 4", "questions: 5 \u00b7 1 shell")
        self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "shell, task or monitor")

    def test_a_message_after_the_turn_refuses(self):
        text = self.degraded().replace("\u276f\u00a0", "\u203a Message from @orch-example: one more thing\n\n\u276f\u00a0")
        self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "message arrived after the last turn")

    def test_a_one_line_recap_passes(self):
        text = self.degraded().replace("done 7:14 AM\n", "done 7:14 AM\n\u203b recap: short text.\n")
        proc = self.flagged([text], "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_a_line_under_a_recap_refuses(self):
        """Planted: with no rule there is no width to tell a recap's wrap from a line drawn under it, so the recap
        must be one line; a message (or a turn's line whose `⏺` cell the read lost) under it is not swallowed."""
        for under in ("\u203a Message from @orch-example: one more thing", "  I ran the build and it passed"):
            with self.subTest(under):
                text = self.degraded().replace("done 7:14 AM\n", "done 7:14 AM\n\u203b recap: short text.\n%s\n" % under)
                self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "--accept-rules-missing", "recap")

    def test_a_path_that_may_be_a_longer_paths_tail_refuses(self):
        """Planted: with no rule there is no width to tell whether the row above wrapped into the path, so a path that
        starts its row under a row ending in a path is not taken as the turn's mention."""
        text = self.degraded().replace("  at the path below.\n\n", "  copied to /srv/backup\n")
        self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "--accept-rules-missing", "longer path")

    def test_a_branch_named_agent_is_not_an_agents_row(self):
        text = self.degraded().replace("questions: 5 acro s 4", "questions: 5 acro s 4 \u00b7 \u2387 fix/agent-idle")
        proc = self.flagged([text], "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_a_turn_not_on_the_path_refuses_and_accept_turn_cannot_help(self):
        text = self.degraded().replace(self.cont, "/elsewhere/other-CONTINUATION.md")
        self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "continuation path")

    def test_an_agent_not_idle_refuses(self):
        for agent in ({"id": "claude", "state": "working"}, None):
            with self.subTest(agent):
                proc = self.flagged([self.degraded()], "--dry-run", panes=layout([[(PANE_PRED, PRED, agent)]]))
                self.assert_refused(proc, EXIT_REFUSED, "--accept-rules-missing", "not idle")
                self.assertNotIn("needs the seat's pane focused", proc.stderr)  # refused for its own cause, not focus

    def test_no_pane_showing_the_terminal_refuses(self):
        proc = self.flagged([self.degraded()], "--dry-run", panes=layout([]))
        self.assert_refused(proc, EXIT_REFUSED, "--accept-rules-missing", "state is unknown")
        self.assertNotIn("needs the seat's pane focused", proc.stderr)  # refused for its own cause, not focus

    def test_the_pane_listing_failing_refuses(self):
        proc = self.flagged([self.degraded()], "--dry-run", env={"STUB_FAIL": "panes list"})
        self.assert_refused(proc, EXIT_REFUSED, "--accept-rules-missing", "panes list")

    def test_the_pane_listing_failing_after_the_second_read_refuses(self):
        """Planted: only the listing taken after the second read fails (the first one passed); the gate fails closed."""
        proc = self.flagged([self.degraded()], "--dry-run", env={"STUB_FAIL": "panes list@2"})
        self.assert_refused(proc, EXIT_REFUSED, "(after the second read)", "--accept-rules-missing", "panes list")

    def test_an_agent_not_idle_before_the_first_read_refuses(self):
        """Planted: only the listing taken before the first read shows the agent working."""
        self.later_panes(1, "working")
        proc = self.flagged([self.degraded()], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "(first read)", "not idle")
        self.assertNotIn("needs the seat's pane focused", proc.stderr)  # refused for its own cause, not focus

    def test_the_agent_leaving_idle_by_the_second_read_refuses(self):
        self.later_panes(2, "working")
        proc = self.flagged([self.degraded()], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "after the second read", "not idle")

    def test_a_pane_not_focused_refuses(self):
        """Planted: the seat's pane is idle but not focused (no focus after the refusal that named it)."""
        proc = self.flagged([self.degraded()], "--dry-run", panes=layout([[(PANE_PRED, PRED, IDLE)]]))
        self.assert_refused(proc, EXIT_REFUSED, "(first read)", "--accept-rules-missing needs the seat's pane focused",
                            "superset panes focus --workspace %s --pane %s --json" % (WS, PANE_PRED))
        self.assertEqual(self.launches(), [])  # refused before anything was launched

    def test_focus_needs_the_pane_and_its_tab(self):
        tab_only = layout([[(PANE_PRED, PRED, IDLE)]])
        tab_only["tabs"][0]["active"] = True  # the tab is in view, another pane of it is the focused one
        tab_only["activeTabId"] = "tab-0"
        pane_only = layout([[(PANE_OTHER, SUCC)], [(PANE_PRED, PRED, IDLE)]])
        pane_only["tabs"][1]["panes"][0]["active"] = True  # the tab's own active pane, behind the active tab
        pane_only["tabs"][0]["active"] = True
        pane_only["activeTabId"] = "tab-0"
        for name, listing in (("tab only", tab_only), ("pane only", pane_only)):
            with self.subTest(name):
                proc = self.flagged([self.degraded()], "--dry-run", panes=listing)
                self.assert_refused(proc, EXIT_REFUSED, "needs the seat's pane focused")

    def test_a_sidebar_pane_never_counts(self):
        """Fail closed: no listing seen shows how the sidebar's own focus reads, so an open sidebar's active pane does
        not pass, and the remedy is a main-area tab."""
        listing = focused(layout([[(PANE_OTHER, SUCC)]]), PANE_OTHER)
        listing["sidebar"].update(open=True, activeTabId="tab-side", tabs=[
            {"id": "tab-side", "title": None, "active": True, "activePaneId": PANE_PRED,
             "panes": [dict(pane(PANE_PRED, PRED, IDLE), active=True)]}])
        proc = self.flagged([self.degraded()], "--dry-run", panes=listing)
        self.assert_refused(proc, EXIT_REFUSED, "needs the seat's pane focused", "a sidebar pane never counts",
                            "superset panes new-tab --workspace %s --terminal %s" % (WS, PRED))

    def test_a_full_screen_sidebar_hides_a_focused_main_pane(self):
        listing = focused(layout([[(PANE_PRED, PRED, IDLE)]]), PANE_PRED)
        listing["sidebar"]["fullScreen"] = True
        proc = self.flagged([self.degraded()], "--dry-run", panes=listing)
        self.assert_refused(proc, EXIT_REFUSED, "needs the seat's pane focused", "the sidebar is full screen",
                            "superset panes focus --workspace %s --pane %s" % (WS, PANE_PRED))
        listing["sidebar"]["fullScreen"] = False  # the control: the same listing with the sidebar not over it
        self.assertEqual(self.flagged([self.degraded()], "--dry-run", panes=listing).returncode, 0)

    def test_a_listing_that_cannot_say_which_pane_is_focused_holds(self):
        no_tab_id = focused(layout([[(PANE_PRED, PRED, IDLE)]]), PANE_PRED)
        del no_tab_id["activeTabId"]
        no_pane_field = focused(layout([[(PANE_PRED, PRED, IDLE)]]), PANE_PRED)
        del no_pane_field["tabs"][0]["panes"][0]["active"]
        for name, listing in (("no activeTabId", no_tab_id), ("no pane active", no_pane_field)):
            with self.subTest(name):
                proc = self.flagged([self.degraded()], "--dry-run", panes=listing)
                self.assert_refused(proc, EXIT_REFUSED, "does not say which pane is focused",
                                    "hold, and tell your partner")
                self.assertNotIn("panes focus", proc.stderr)  # a remedy that cannot help is not offered

    def test_the_remedy_names_the_first_main_area_pane_of_several(self):
        listing = layout([[(PANE_PRED, PRED, IDLE), (PANE_PRED2, PRED, IDLE)]])
        proc = self.flagged([self.degraded()], "--dry-run", panes=listing)
        self.assert_refused(proc, EXIT_REFUSED, "--pane %s" % PANE_PRED)
        proc = self.flagged([self.degraded()], "--dry-run", panes=focused(listing, PANE_PRED2))
        self.assertEqual(proc.returncode, 0, proc.stderr)  # the control: one of the two focused passes

    def test_focus_is_judged_on_the_listing_before_the_first_read_only(self):
        """The model check's probe and the successor's launch may move focus later: a later unfocused listing passes."""
        self.put("panes-2.json", layout([[(PANE_PRED, PRED, IDLE)]]))
        self.put("panes-3.json", layout([[(PANE_PRED, PRED, IDLE)]]))
        proc = self.flagged([self.degraded()])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("closed: %s (pane %s)" % (PRED, PANE_PRED), proc.stdout)

    def test_a_strict_read_needs_no_focus(self):
        """The check guards the flag's vouch only: a read with its rules needs no focused pane."""
        self.world(pred=[self.screen("finished.txt")], panes=layout([[(PANE_PRED, PRED, IDLE)]]))
        proc = self.run_cmd("--dry-run", "--accept-rules-missing", WHY)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_reads_that_differ_only_below_the_prompt_row_refuse(self):
        later = self.degraded().replace("20                        21", "20                        22")
        self.assertNotEqual(later, self.degraded())
        proc = self.flagged([self.degraded(), later], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "changed between two reads")

    def test_a_read_that_loses_the_rules_after_a_strict_one_refuses(self):
        proc = self.flagged([self.screen("finished.txt"), self.degraded()], "--dry-run")
        self.assert_refused(proc, EXIT_REFUSED, "changed between two reads")

    def test_the_agent_leaving_idle_before_the_close_keeps_both(self):
        self.later_panes(3, "working")
        proc = self.flagged([self.degraded()])
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertIn("not idle", proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_a_screen_that_changes_before_the_close_keeps_both(self):
        later = self.degraded().replace("20                        21", "20                        22")
        proc = self.flagged([self.degraded(), self.degraded(), later])
        self.assertEqual(proc.returncode, EXIT_NOT_CLOSED, proc.stderr)
        self.assertNotIn("panes close", self.ops())

    def test_a_strict_screen_with_the_flag_claims_nothing(self):
        self.world(pred=[self.screen("finished.txt")])
        proc = self.run_cmd("--dry-run", "--accept-rules-missing", WHY)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("gate: ok (prompt row empty;", proc.stdout)
        self.assertNotIn("--accept-rules-missing", proc.stdout)


AGENTS_WHY = "the seat says its one agent is done"


class AcceptRulesMissingAndStoppedAgentsTests(AcceptRulesMissingTests):
    """`--accept-rules-missing` with `--accept-stopped-agents`: the two assertions together pass the real capture with
    its `← 1 agent` row. Every keep-list refusal inherited from `AcceptRulesMissingTests` runs again here with both
    flags and that row on the screen, so a combination that skips a check fails the named test."""

    def degraded(self, agents=True):
        return super().degraded(agents)

    def flagged(self, pred, *extra, panes=None, env=None):
        return super().flagged(pred, "--accept-stopped-agents", AGENTS_WHY, *extra, panes=panes, env=env)

    def test_the_flag_passes_a_rules_missing_screen_and_says_so(self):
        proc = self.flagged([self.degraded()], "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("gate: ok (prompt row not readable: input box rules missing from the read, accepted "
                      "(--accept-rules-missing: %s); the last turn ended on the continuation path; the footer's agents "
                      "accepted as stopped (--accept-stopped-agents: %s; \u2190 1 agent); two reads match)"
                      % (WHY, AGENTS_WHY), proc.stdout)

    def test_a_run_with_the_flag_closes_and_saves_the_reason(self):
        super().test_a_run_with_the_flag_closes_and_saves_the_reason()
        saved = sorted(os.listdir(os.path.join(self.records, "seat-reseat")))
        with open(os.path.join(self.records, "seat-reseat", saved[-1]), encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("accept-stopped-agents reason: %s\nagents segments dropped: \u2190 1 agent\n" % AGENTS_WHY, body)

    def test_without_the_flag_the_same_screen_refuses(self):
        """Either flag alone refuses the capture: `--accept-rules-missing` alone is the parent's agents-row test."""
        self.world(pred=[self.degraded()], panes=layout([[(PANE_PRED, PRED, IDLE)]]))
        proc = self.run_cmd("--dry-run", "--accept-stopped-agents", AGENTS_WHY)
        self.assert_refused(proc, EXIT_REFUSED, "rules missing")

    def test_the_flag_needs_a_reason_and_stands_alone(self):
        for args in (("--accept-rules-missing", WHY, "--accept-stopped-agents", " "),
                     ("--accept-rules-missing", " ", "--accept-stopped-agents", AGENTS_WHY),
                     ("--accept-rules-missing", WHY, "--accept-stopped-agents", AGENTS_WHY, "--accept-turn", "x")):
            with self.subTest(args):
                self.world(pred=[self.degraded()], panes=layout([[(PANE_PRED, PRED, IDLE)]]))
                self.assert_refused(self.run_cmd("--dry-run", *args), EXIT_BAD)

    def test_an_agents_row_refuses_bare_or_with_its_tail(self):
        """Here only the bare form passes. Planted: both flags given and the tail showing, whole or cut, refuses."""
        proc = self.flagged([self.degraded()], "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for tail in ("\u2193 to manage", "\u2193 to man", "\u2193", "to manage"):
            with self.subTest(tail):
                text = self.degraded().replace("\u2190 1 agent", "\u2190 1 agent \u00b7 " + tail)
                self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "--accept-rules-missing")

    def test_a_bare_agents_row_refuses_by_the_agents_check(self):
        """Planted: a trace that is not a whole agents segment (its noun cut, or beside another counted segment) is
        not dropped by the flag, so the agents check still refuses it."""
        for row in ("\u2190 1 agen", "2 workflows \u00b7 \u2190 1 agent"):
            with self.subTest(row):
                text = self.degraded().replace("\u2190 1 agent", row)
                self.assert_refused(self.flagged([text], "--dry-run"), EXIT_REFUSED, "agents row")

    def test_an_agents_row_that_changes_between_reads_refuses(self):
        later = self.degraded().replace("\u2190 1 agent", "\u2190 2 agents")
        self.assert_refused(self.flagged([self.degraded(), later], "--dry-run"), EXIT_REFUSED, "changed between two reads")


class ScreensBoxRowsTests(unittest.TestCase):
    """`box_rows_seen`: what stands directly above and below the last `❯` row, named without its text."""

    def seen(self, above, below):
        return screens.box_rows_seen(["\u23fa done", above, "\u276f\u00a0", below, "  footer"])

    def test_blank_rows(self):
        self.assertEqual(self.seen("", "\u00a0 "), "above the `\u276f` row: blank; below it: blank")

    def test_a_rule_overdrawn_with_digits_shows_its_count_and_the_digits(self):
        self.assertEqual(self.seen("\u2500" * 60 + "20" + "\u2500" * 58, ""),
                         "above the `\u276f` row: 118 `\u2500` in 120 columns, with digits; below it: blank")

    def test_a_rule_with_a_carriage_return_names_it(self):
        self.assertIn("120 `\u2500` in 121 columns, with \\r", self.seen("\u2500" * 120 + "\r", ""))

    def test_another_box_glyph_and_text_name_classes_not_text(self):
        got = self.seen("\u2501" * 120, "  secret words 42")
        self.assertEqual(got, "above the `\u276f` row: text in 120 columns (box-drawing characters); below it: text in "
                              "17 columns (digits, letters, spaces)")

    def test_the_screen_edges(self):
        self.assertEqual(screens.box_rows_seen(["\u276f\u00a0"]),
                         "above the `\u276f` row: nothing (the top of the read); below it: nothing (the end of the read)")


# The notice a resumed session shows after its owner moved it to another Claude account (REAL capture, the turn's text
# replaced at its widths): between the done line and the input box. The fixture holds `@@ADDRESS@@` where the capture
# had the account's address, and ADDRESS is written in two parts so no address-shaped literal sits in a tracked file
# (the leak check's rule).
ADDRESS = "owner" "@example.com"
COPIED = "∷ Copied to %s. The original stays with the account that started it." % ADDRESS
COPIED_REAL = "finished-copied-notice-real.txt"


class CopiedNoticeGateTests(SeatReseatCase):
    """The copied-to-another-account notice is a harness line the gate accepts by its fixed wording with any address;
    any other text on the line, or the line anywhere but the harness slots, still refuses."""

    def screen(self, name):
        return super().screen(name).replace("@@ADDRESS@@", ADDRESS)

    def test_the_real_capture_passes(self):
        text = self.screen(COPIED_REAL)
        self.assertIn("\n\n" + COPIED + "\n   \n─", text)  # the capture's layout, not an edit of finished.txt
        proc = self.dry(text)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_any_address_passes(self):
        for address in ("a" "@b.co", "first.last+tag" "@mail.example.org"):
            with self.subTest(address):
                proc = self.dry(self.screen(COPIED_REAL).replace(ADDRESS, address))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_the_notice_in_the_other_harness_slots_passes(self):
        for rows in ((COPIED,), (RESTORED, COPIED), (COPIED, "", RESTORED_HINT)):
            with self.subTest(rows):
                proc = self.dry(self.after_done(*rows))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_a_near_miss_refuses(self):
        """Planted: the same line with text after it, and every other edit of its wording, is an unrecognised line."""
        for line in (COPIED + " Run /login to switch back.",
                     COPIED + " ⏺ I ran the build",
                     COPIED[:-1],
                     "∷ Copied to %s." % ADDRESS,
                     "∷ Copied to the clipboard. The original stays with the account that started it.",
                     COPIED.replace("@", " @"),
                     COPIED.replace(ADDRESS, ADDRESS + " and more"),
                     COPIED.replace(ADDRESS, ADDRESS[5:]),
                     "  " + COPIED,
                     "⏺" + COPIED[1:]):
            with self.subTest(line):
                self.assert_refused(self.dry(self.screen(COPIED_REAL).replace(COPIED, line)), EXIT_REFUSED,
                                    "unrecognised line")

    def test_the_notice_beside_a_spinner_still_reads_running(self):
        text = self.screen(COPIED_REAL).replace(COPIED, COPIED + "\n✻ Crunching… (3s)")
        self.assert_refused(self.dry(text), EXIT_REFUSED, "running")


class PaneHelperTests(unittest.TestCase):
    """`paradevws.first_pane` and `panes_list_cmd`: the one home for choosing a terminal's pane from a listing and for
    the `panes list` command every caller (and the dry run's command list) uses."""

    def test_first_pane_is_the_first_in_listing_order(self):
        listing = layout([[(PANE_OTHER, SUCC)], [(PANE_PRED, PRED), (PANE_PRED2, PRED)]])
        self.assertEqual(paradevws.first_pane(listing, PRED), PANE_PRED)
        self.assertEqual(paradevws.first_pane(listing, SUCC), PANE_OTHER)

    def test_first_pane_of_an_unshown_terminal_is_none(self):
        self.assertIsNone(paradevws.first_pane(layout([[(PANE_OTHER, SUCC)]]), PRED))
        self.assertIsNone(paradevws.first_pane(layout([]), PRED))

    def test_focused_pane(self):
        self.assertIsNone(paradevws.focused_pane(layout([[(PANE_PRED, PRED)]]), PRED))  # nothing active
        listing = focused(layout([[(PANE_OTHER, SUCC)], [(PANE_PRED, PRED), (PANE_PRED2, PRED)]]), PANE_PRED2)
        self.assertEqual(paradevws.focused_pane(listing, PRED), PANE_PRED2)  # the focused one, not the first
        self.assertIsNone(paradevws.focused_pane(listing, SUCC))
        listing["tabs"][1]["panes"][1]["active"] = "true"  # not the boolean: not active
        self.assertIsNone(paradevws.focused_pane(listing, PRED))
        self.assertIsNone(paradevws.focused_pane({}, PRED))

    def test_the_active_tab_is_the_one_active_tab_id_names(self):
        listing = focused(layout([[(PANE_OTHER, SUCC)], [(PANE_PRED, PRED)]]), PANE_PRED)
        self.assertEqual(paradevws.active_tab(listing)["id"], "tab-1")
        listing["tabs"][1]["active"] = False  # the tab's own flag is not read: `activeTabId` is the one notion
        self.assertEqual(paradevws.focused_pane(listing, PRED), PANE_PRED)
        listing["activeTabId"] = "tab-0"
        self.assertIsNone(paradevws.focused_pane(listing, PRED))
        for missing in (None, "tab-9"):
            listing["activeTabId"] = missing
            self.assertIsNone(paradevws.active_tab(listing))

    def test_focus_unknown(self):
        listing = layout([[(PANE_PRED, PRED)]])
        self.assertFalse(paradevws.focus_unknown(listing))  # `activeTabId` null and panes carry `active`: known
        self.assertFalse(paradevws.focus_unknown(layout([])))
        del listing["tabs"][0]["panes"][0]["active"]
        self.assertTrue(paradevws.focus_unknown(listing))
        self.assertTrue(paradevws.focus_unknown({"tabs": []}))

    def test_main_pane_skips_the_sidebar(self):
        listing = layout([[(PANE_OTHER, SUCC)]])
        listing["sidebar"]["tabs"] = [{"id": "s", "panes": [pane(PANE_PRED, PRED)]}]
        self.assertIsNone(paradevws.main_pane(listing, PRED))
        self.assertEqual(paradevws.first_pane(listing, PRED), PANE_PRED)  # the control: the pane is listed

    def test_the_dry_run_lists_the_panes_command_the_run_uses(self):
        self.assertEqual(paradevws.panes_list_cmd(WS), ["superset", "panes", "list", "--workspace", WS, "--json"])


if __name__ == "__main__":
    unittest.main()

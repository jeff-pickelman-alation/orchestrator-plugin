"""Tests for the opt-in Nx wait hook (plugins/orchestrator-nx/hooks/nx_wait.py) and `orch-nx-lane names-nx`.

The hook runs against a temporary copy of the nx plugin whose bin/orch-nx-lane is a stub: `names-nx` execs the real
script (one match definition, exercised for real), and `wait` logs the call and then behaves as the test says (free at
once, free after a delay, or held until its --timeout). Every behaviour test has a control: the same input with the
switch or the condition flipped, which must produce the opposite result.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)
NX = os.path.join(os.path.dirname(CORE), "orchestrator-nx")
REAL_LANE = os.path.join(NX, "bin", "orch-nx-lane")
sys.path.insert(0, os.path.join(CORE, "lib"))
sys.path.insert(0, os.path.join(NX, "hooks"))
sys.path.insert(0, os.path.join(NX, "lib"))
sys.dont_write_bytecode = True
import nxmatch  # (the pure functions: analyse, pieces)

# The lane's own settings. A session that sets one (a machine's settings.json `env` does) would change what every test
# in a module that runs the lane decides, so each such module strips them for its run and puts them back after; a test
# that wants one sets it for its own call.
LANE_VARS = ("ORCH_NX_LANE_TARGETS", "ORCH_NX_LANE_SLOTS")


def setUpModule():
    saved = {k: os.environ.pop(k) for k in LANE_VARS if k in os.environ}
    unittest.addModuleCleanup(os.environ.update, saved)


with open(os.path.join(NX, ".claude-plugin", "plugin.json"), encoding="utf-8") as _fh:
    CFG = json.load(_fh)["userConfig"]
with open(os.path.join(NX, "hooks", "hooks.json"), encoding="utf-8") as _fh:
    HOOK_TIMEOUT = json.load(_fh)["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"]

STUB = """#!/bin/sh
echo "$@" >> "$STUB_LOG"
case $1 in
    names-nx) [ -z "${STUB_NAMES_FAIL:-}" ] || { printf 'bad \\377 byte\\n' >&2; exit 3; }; exec "$REAL_LANE" "$@" ;;
    wait)
        case ${STUB_WAIT:-free} in
            free) exit 0 ;;
            slow) sleep 1; exit 0 ;;
            held) echo "orch-lane: waiting for the lane; held by:" >&2; echo "4242 node /x/node_modules/.bin/nx build" >&2
                  echo "orch-lane: timed out; the lane is still held by:" >&2; echo "4242 node /x/node_modules/.bin/nx build" >&2
                  echo "    cwd /work/tree-a" >&2; exit 124 ;;
            checkfail) echo "orch-lane: the --filter check failed (\\`orch-nx-lane filter\\` exited above 1)" >&2; exit 124 ;;
            heldthenfail) echo "orch-lane: waiting for the lane; held by:" >&2; echo "4242 node /x/node_modules/.bin/nx build" >&2
                  echo "orch-lane: the --filter check failed (\\`orch-nx-lane filter\\` exited above 1)" >&2; exit 124 ;;
            broken) echo "boom" >&2; exit 7 ;;
            usage) echo "orch-lane: unknown option" >&2; exit 2 ;;
            noexclude) case " $* " in *" --exclude-regex "*) echo "orch-lane: --exclude-regex is not a valid regular expression" >&2; exit 2 ;; esac; exit 0 ;;
        esac ;;
esac
exit 2
"""


class HookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "orchestrator-nx")
        shutil.copytree(NX, self.root, ignore=shutil.ignore_patterns("skills"))
        stub = os.path.join(self.root, "bin", "orch-nx-lane")
        with open(stub, "w") as fh:
            fh.write(STUB)
        os.chmod(stub, os.stat(stub).st_mode | stat.S_IXUSR)
        self.log = os.path.join(self.tmp, "stub.log")
        open(self.log, "w").close()
        self.env = {}

    def run_hook(self, command, background=False, tool="Bash", **opts):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_OPTION_")}
        env.update({"CLAUDE_PLUGIN_ROOT": self.root, "STUB_LOG": self.log, "REAL_LANE": REAL_LANE,
                    "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")})
        env.update(self.env)
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool,
                   "tool_input": {"command": command, "run_in_background": background}}
        if opts.get("cwd"):
            payload["cwd"] = opts["cwd"]
        res = subprocess.run([sys.executable, "-B", os.path.join(self.root, "hooks", "nx_wait.py")],
                             input=json.dumps(payload) if opts.get("raw") is None else opts["raw"],
                             capture_output=True, text=True, env=env, timeout=60)
        return res

    def on(self, **extra):
        self.env["CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED"] = "true"
        for k, v in extra.items():
            self.env["CLAUDE_PLUGIN_OPTION_" + k.upper()] = v

    def calls(self):
        with open(self.log) as fh:
            return fh.read().splitlines()

    def log_reset(self):
        open(self.log, "w").close()

    def waited(self):
        return [c for c in self.calls() if c.startswith("wait")]


class ManifestShape(unittest.TestCase):
    def test_keys_and_defaults(self):
        self.assertEqual(sorted(CFG), ["nx_wait_enabled", "nx_wait_extra_match", "nx_wait_ignore", "nx_wait_seconds"])
        self.assertEqual((CFG["nx_wait_ignore"]["type"], CFG["nx_wait_ignore"]["default"]), ("string", ""))
        # the warning that an ignored command bypasses the lane is part of the option, where /plugin configure shows it
        self.assertIn("bypass", CFG["nx_wait_ignore"]["description"])
        self.assertEqual((CFG["nx_wait_enabled"]["type"], CFG["nx_wait_enabled"]["default"]), ("boolean", False))
        self.assertEqual((CFG["nx_wait_extra_match"]["type"], CFG["nx_wait_extra_match"]["default"]), ("string", ""))
        self.assertEqual(CFG["nx_wait_seconds"]["type"], "number")
        for key, opt in CFG.items():
            self.assertTrue(opt.get("title") and opt.get("description"), key)

    def test_wait_seconds_default_below_hook_timeout(self):
        self.assertLess(CFG["nx_wait_seconds"]["default"], HOOK_TIMEOUT)


class NamesNx(unittest.TestCase):
    def names(self, text):
        return subprocess.run([REAL_LANE, "names-nx"], input=text, capture_output=True, text=True,
                              env=dict(os.environ, PATH=os.path.join(CORE, "bin") + os.pathsep + os.environ["PATH"])).returncode

    def test_matches_and_controls(self):
        for text in ("pnpm nx build web", "pnpm exec nx test api", "npx nx@21.4.1 lint", "./node_modules/.bin/nx run-many -t test"):
            self.assertEqual(self.names(text), 0, text)
        for text in ("ls -la", "git status", "pnpm nx serve web", "pnpm nx mcp", "echo hello"):
            self.assertEqual(self.names(text), 1, text)

    def test_each_exclude_is_live(self):
        # EX2 (`<project>:serve`) and EX3 (`-t serve`) drop a dev server; a build next to them is still a lane user
        for text in ("pnpm nx run web:serve", "pnpm nx run-many -t serve"):
            self.assertEqual(self.names(text), 1, text)
        for text in ("pnpm nx run web:build", "pnpm nx run-many -t build", "pnpm nx run-many -t serve,lint"):
            self.assertEqual(self.names(text), 0, text)

    READ_ONLY = ("nx show projects", "nx show projects --affected", "nx show project web --json", "pnpm exec nx show projects --affected",
                 "pnpm nx show projects", "npx nx show projects", "yarn nx show projects", "npx nx@20.3.0 show projects",
                 "pnpm dlx nx@20.3.0 show projects", "node /w/node_modules/.bin/nx show projects",
                 "node /w/node_modules/nx/bin/nx.js show projects", "nx graph", "nx graph --file=out.json",
                 "pnpm exec nx graph --file=out.json", "node /w/node_modules/nx/bin/nx.js graph --file=g.json", "nx report",
                 "pnpm exec nx report", "nx --version", "pnpm exec nx --version", "node /w/node_modules/.bin/nx --version", "nx dep-graph",
                 "pnpm exec nx@20.3.0 report", "nx show projects && nx graph --file=g.json", "pnpm test --list=$( nx show projects)",
                 "nx show projects > out.txt", "nx show projects 2>&1", "nx graph --file=nx/g.json")

    def test_read_only_commands_are_not_lane_users(self):
        # they build the project graph but start no task workers, so a holder or a waiter on them is never a lane user
        for text in self.READ_ONLY:
            self.assertEqual(self.names(text), 1, text)

    def test_a_task_run_holds_wherever_it_sits_on_the_line(self):
        # a listed target holds beside a free command in either order, glued to a shell boundary, inside a substitution or
        # a `-c` string, escaped, or named with a word a free command also uses (show, graph, report)
        for text in ("pnpm nx show projects; pnpm nx build web", "pnpm nx show projects | xargs -I{} pnpm nx build {}",
                     "pnpm nx build web; pnpm nx show projects",
                     "pnpm nx run-many -t build --projects=$(pnpm nx show projects -t serve)",
                     "nx show projects;nx build web", "nx show projects&&nx build web", "nx show projects|nx build web",
                     "nx show projects;(nx build web)", "nx show projects $(nx build web)", "nx show projects `nx build web`",
                     "nx show projects >(nx build web)", 'nx show projects; sh -c "nx build web"',
                     "nx show projects; sh -c 'nx build web'", "pnpm nx show projects && x=$(nx build web)",
                     "pnpm test --list=$( nx show projects) $(nx build web)",
                     "nx show projects; \\nx build web", "nx show projects; n\\x build web",
                     "pnpm nx run show:build", "pnpm nx run graph:build", "pnpm nx run report:build",
                     "pnpm nx build show", "pnpm nx build graph", "pnpm nx build report", "pnpm nx build --version",
                     "pnpm nx test app --testPathPattern show", "pnpm nx run-many -t show,build",
                     "pnpm nx build show-utils", "pnpm nx build graph-utils", "pnpm nx test nx show",
                     "pnpm nx affected -t build", "pnpm nx run-many -t build"):
            self.assertEqual(self.names(text), 0, text)

    def test_a_line_whose_runs_are_all_off_the_list_is_free(self):
        # no listed target anywhere: a free command, a trailing bare nx, an off-list target, a Windows shim (never run on
        # macOS or Linux), or no command at all
        for text in ("pnpm nx show projects nx", "pnpm nx --version --foo", "pnpm nx show projects && pnpm nx --verbose graph",
                     "nx show projects; nx.cmd build web", "nx show projects; nx.exe build web",
                     "nx show projects; nx.cjs build web", "pnpm nx run web:show", "pnpm nx affected -t show",
                     "pnpm nx affected -t graph", "pnpm nx run-many -t show", "pnpm nx run-many -t graph",
                     "pnpm nx run-many --targets=graph", "pnpm nx show-more app", "pnpm nx graphql app", "pnpm nx reporter",
                     "pnpm nx --verbose show projects", "pnpm nx -v"):
            self.assertEqual(self.names(text), 1, text)

    def test_every_nx_word_starts_a_run_that_is_judged(self):
        # a word the reader sees as nx starts an invocation of its own: after a free command and a separator, `<word> build`
        # still holds, so no spelling of the program can hide a build behind a free run before it
        words = ("nx", "nx.js", "nx@1.2.3", "/w/nx", "./nx", "x/nx.js", "x/nx@2", "nx@", "n", "nxx", "nx-x", "nx.", "nx.j",
                 "nx.jsx", "nx.cjs", "nx/", "x=nx", "a/n", "nx.js/x", "--file=nx", "--out=dist/nx", "NX", "Nx", "xnx",
                 "\\nx", "n\\x")
        seen_any = 0
        for word in words:
            seen = self.names(word + " build") == 0   # the reader sees an nx word
            seen_any += seen
            kept = self.names("nx show projects; " + word + " build") == 0
            self.assertTrue(kept or not seen, word)
        self.assertGreaterEqual(seen_any, 8, "control: the probe sees the program's spellings")
        for word in ("a", "projects", "--json", "x/y", "nx-x", "nxx", "--file=nx", "nx"):  # a trailing word runs nothing
            self.assertEqual(self.names("nx show projects " + word), 1, word)

    def test_a_read_only_command_beside_a_task_run_still_counts(self):
        self.assertEqual(self.names("pnpm nx show projects\npnpm nx build web\n"), 0)
        self.assertEqual(self.names("pnpm nx show projects\npnpm nx graph\n"), 1)

    def test_any_line_counts(self):
        self.assertEqual(self.names("ls\npnpm nx build\n"), 0)
        self.assertEqual(self.names("ls\ngit log\n"), 1)

    def test_a_module_in_the_call_directory_is_never_imported(self):
        # the call runs in whatever directory the session is in; a planted `re.py` there must not run in the reader
        with tempfile.TemporaryDirectory() as cwd:
            with open(os.path.join(cwd, "re.py"), "w") as fh:
                fh.write("raise SystemExit(9)\n")
            planted = subprocess.run([sys.executable, "-c", "import re"], cwd=cwd, capture_output=True)
            self.assertEqual(planted.returncode, 9, "control: a plain interpreter in that directory imports it")
            env = dict(os.environ, PATH=os.path.join(CORE, "bin") + os.pathsep + os.environ["PATH"])
            for text, want in (("pnpm nx build web", 0), ("pnpm nx serve web", 1)):
                res = subprocess.run([REAL_LANE, "names-nx"], input=text, capture_output=True, text=True, env=env, cwd=cwd)
                self.assertEqual((res.returncode, res.stderr), (want, ""), text)


class Gate(HookCase):
    def test_off_by_default_never_calls_lane(self):
        r = self.run_hook("pnpm nx build web")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.calls(), [])

    def test_switch_false_never_calls_lane(self):
        self.env["CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED"] = "false"
        self.run_hook("pnpm nx build web")
        self.assertEqual(self.calls(), [])

    def test_control_switch_true_calls_lane(self):
        self.on()
        self.run_hook("pnpm nx build web")
        self.assertEqual(len(self.waited()), 1)

    def test_unparseable_switch_is_off(self):
        self.env["CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED"] = "yes"
        self.run_hook("pnpm nx build web")
        self.assertEqual(self.calls(), [])


class Behaviour(HookCase):
    def setUp(self):
        super().setUp()
        self.on()

    def test_non_nx_returns_at_once(self):
        self.env["STUB_WAIT"] = "held"
        r = self.run_hook("git status && ls")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.waited(), [])

    def test_non_bash_tool_ignored(self):
        self.run_hook("pnpm nx build", tool="Read")
        self.assertEqual(self.calls(), [])

    def test_nx_lane_clear_allows(self):
        r = self.run_hook("pnpm nx build web")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(len(self.waited()), 1)

    def test_nx_lane_clearing_after_a_delay_allows(self):
        self.env["STUB_WAIT"] = "slow"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(self.waited()), 1)

    def test_wait_timeout_blocks_with_holders_and_advice(self):
        self.env["STUB_WAIT"] = "held"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 2)
        self.assertIn("4242 node /x/node_modules/.bin/nx build", r.stderr)
        self.assertIn("cwd /work/tree-a", r.stderr)
        self.assertIn("orch-nx-lane run --", r.stderr)  # the retry advice
        self.assertIn("it holds the lane: target build", r.stderr)  # why this call waits

    def test_a_check_that_failed_for_the_whole_wait_allows_with_a_note(self):
        self.env["STUB_WAIT"] = "checkfail"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 0)
        self.assertIn("check failed for the whole wait", json.loads(r.stdout)["systemMessage"])

    def test_a_holder_then_a_failed_check_still_blocks(self):
        self.env["STUB_WAIT"] = "heldthenfail"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 2)
        self.assertIn("4242 node /x/node_modules/.bin/nx build", r.stderr)

    def test_a_dev_server_does_not_wait(self):
        self.env["STUB_WAIT"] = "held"
        for cmd in ("pnpm nx serve web", "pnpm nx dev web", "pnpm nx preview web", "pnpm nx storybook ui"):
            r = self.run_hook(cmd)
            self.assertEqual((r.returncode, r.stderr), (0, ""), cmd)
        self.assertEqual(self.waited(), [])

    def test_wrapped_in_lane_run_passes_through(self):
        self.env["STUB_WAIT"] = "held"
        for cmd in ("orch-nx-lane run -- pnpm nx test", "orch-lane run nx --match node -- pnpm nx test",
                    "cd /x && orch-nx-lane run --timeout 600 -- pnpm nx build"):
            r = self.run_hook(cmd)
            self.assertEqual(r.returncode, 0, cmd)
        self.assertEqual(self.waited(), [])
        # control: the same text unwrapped is held
        self.assertEqual(self.run_hook("pnpm nx test").returncode, 2)

    def test_the_orc_alias_of_a_lane_run_passes_through_like_orch(self):
        self.env["STUB_WAIT"] = "held"
        for cmd in ("orc-nx-lane run -- pnpm nx test", "orc-lane run nx --match node -- pnpm nx test",
                    "/abs/bin/orc-nx-lane run -- nx test"):
            self.assertEqual(self.run_hook(cmd).returncode, 0, cmd)
        self.assertEqual(self.waited(), [])
        self.assertEqual(self.run_hook("pnpm nx test").returncode, 2)  # control: unwrapped waits

    def test_path_qualified_and_quoted_wrapper_passes_through(self):
        self.env["STUB_WAIT"] = "held"
        for cmd in ('/abs/bin/orch-nx-lane run -- nx test', '"$CLAUDE_PLUGIN_ROOT"/bin/orch-nx-lane run -- pnpm nx build',
                    "orch-nx-lane run -- sh -c 'pnpm nx lint && pnpm nx build'"):
            self.assertEqual(self.run_hook(cmd).returncode, 0, cmd)
        self.assertEqual(self.waited(), [])
        # control: a quoted separator does not hide a bare nx call after the real one
        self.assertEqual(self.run_hook("echo 'a && b' && pnpm nx build").returncode, 2)

    def test_wrapper_text_that_is_not_at_command_position_does_not_pass(self):
        self.env["STUB_WAIT"] = "held"
        for cmd in ("pnpm nx build # orch-nx-lane run -- x", "echo $(orch-lane run x -- y) nx build",
                    'pnpm nx build --note "orch-lane run"'):
            self.assertEqual(self.run_hook(cmd).returncode, 2, cmd)
        self.assertEqual(self.run_hook("CI=1 orch-nx-lane run -- pnpm nx build").returncode, 0)  # control: env words allowed

    def test_block_message_names_holders_once(self):
        self.env["STUB_WAIT"] = "held"
        self.assertEqual(self.run_hook("pnpm nx build").stderr.count("4242 node"), 1)

    def test_infinite_seconds_falls_back_to_default(self):
        self.on(nx_wait_seconds="inf")
        self.run_hook("pnpm nx build")
        self.assertEqual(self.waited(), ["wait --timeout %d" % CFG["nx_wait_seconds"]["default"]])

    def test_wrapped_segment_does_not_hide_a_bare_one(self):
        self.env["STUB_WAIT"] = "held"
        r = self.run_hook("orch-nx-lane run -- pnpm nx lint && pnpm nx build")
        self.assertEqual(r.returncode, 2)

    def test_read_only_command_is_not_held_but_a_build_beside_it_is(self):
        self.env["STUB_WAIT"] = "held"
        for cmd in ("pnpm exec nx show projects --affected", "pnpm exec nx graph --file=g.json", "pnpm nx report", "pnpm nx --version"):
            self.assertEqual(self.run_hook(cmd).returncode, 0, cmd)
        self.assertEqual(self.run_hook("pnpm test --list=$(nx show projects)").returncode, 0)  # its only nx use is read-only
        self.assertEqual(self.run_hook("pnpm nx show projects && pnpm nx build web").returncode, 2)
        self.assertEqual(self.run_hook("pnpm nx run-many -t build --projects=$(pnpm nx show projects)").returncode, 2)
        self.assertEqual(self.run_hook("pnpm nx run show:build").returncode, 2)  # control: a task named show is a lane user

    def test_dev_server_then_build_is_held(self):
        self.env["STUB_WAIT"] = "held"
        self.assertEqual(self.run_hook("pnpm nx serve web & pnpm nx build").returncode, 2)
        self.assertEqual(self.run_hook("pnpm nx serve web").returncode, 0)  # control: a lone dev server is no lane user

    def test_extra_match_only_when_configured(self):
        self.env["STUB_WAIT"] = "held"
        self.assertEqual(self.run_hook("git commit -m x").returncode, 0)
        self.assertEqual(self.waited(), [])
        self.on(nx_wait_extra_match="^git (commit|push)")
        self.assertEqual(self.run_hook("git commit -m x").returncode, 2)
        self.assertEqual(self.run_hook("git status").returncode, 0)  # control: the regex does not match everything

    def test_bad_extra_regex_fails_open_with_note(self):
        self.on(nx_wait_extra_match="(")
        r = self.run_hook("git commit -m x")
        self.assertEqual(r.returncode, 0)
        self.assertIn("nx wait hook", json.loads(r.stdout)["systemMessage"])

    def test_background_flag_changes_nothing_one_wait_per_start(self):
        self.env["STUB_WAIT"] = "held"
        self.assertEqual(self.run_hook("pnpm nx build", background=True).returncode, 2)
        self.env["STUB_WAIT"] = "free"
        self.assertEqual(self.run_hook("pnpm nx build", background=True).returncode, 0)
        self.assertEqual(len(self.waited()), 2)  # one wait per start, never one per later poll

    def test_wait_gets_configured_seconds(self):
        self.on(nx_wait_seconds="20")
        self.run_hook("pnpm nx build")
        self.assertEqual(self.waited(), ["wait --timeout 20"])

    def test_wait_seconds_clamped_below_hook_timeout(self):
        self.on(nx_wait_seconds=str(HOOK_TIMEOUT * 10))
        self.run_hook("pnpm nx build")
        secs = int(self.waited()[0].split()[-1])
        self.assertLess(secs, HOOK_TIMEOUT)
        self.on(nx_wait_seconds="5")  # control: a small value is passed as given
        self.run_hook("pnpm nx build")
        self.assertEqual(self.waited()[-1], "wait --timeout 5")

    def test_default_seconds_come_from_manifest(self):
        self.run_hook("pnpm nx build")
        self.assertEqual(self.waited(), ["wait --timeout %d" % CFG["nx_wait_seconds"]["default"]])

    def test_lane_error_fails_open_with_visible_note(self):
        self.env["STUB_WAIT"] = "broken"
        r = self.run_hook("pnpm nx build")
        self.assertEqual(r.returncode, 0)
        self.assertIn("nx wait hook", json.loads(r.stdout)["systemMessage"])

    def test_names_nx_error_fails_open_with_visible_note(self):
        self.env["STUB_NAMES_FAIL"] = "1"
        self.env["STUB_WAIT"] = "held"
        r = self.run_hook("pnpm nx build")
        self.assertEqual(r.returncode, 0)
        self.assertIn("names-nx failed", json.loads(r.stdout)["systemMessage"])
        self.assertEqual(self.waited(), [])

    def test_lane_stderr_that_is_not_utf8_still_fails_open_with_the_note(self):
        # The lane's stderr is data of any bytes; a strict decode of it would crash the hook instead of failing open.
        self.env["STUB_NAMES_FAIL"] = "1"
        r = self.run_hook("pnpm nx build")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("names-nx failed", json.loads(r.stdout)["systemMessage"])

    def test_missing_lane_tool_fails_open_with_visible_note(self):
        os.remove(os.path.join(self.root, "bin", "orch-nx-lane"))
        r = self.run_hook("pnpm nx build")
        self.assertEqual(r.returncode, 0)
        self.assertIn("nx wait hook", json.loads(r.stdout)["systemMessage"])

    def test_bad_stdin_fails_open(self):
        r = self.run_hook("", raw="not json")
        self.assertEqual(r.returncode, 0)


class SlotsEndToEnd(HookCase):
    """The hook with the REAL orch-nx-lane and orch-lane over a fake process table: ORCH_NX_LANE_SLOTS in the hook's
    environment (set through settings.json `env`) decides whether one running job holds the lane."""

    LAUNCHER = "9001 1 /usr/local/bin/node /w/.pnpm/bin/pnpm nx build a"
    CHILD = "9002 9001 /usr/local/bin/node /w/node_modules/.bin/nx build a"  # the launcher's child: one job together
    OTHER = "9003 1 /usr/local/bin/node /w/node_modules/.bin/nx test b"

    def setUp(self):
        super().setUp()
        self.on(nx_wait_seconds="1")
        shutil.copy(REAL_LANE, os.path.join(self.root, "bin", "orch-nx-lane"))
        core_bin = os.path.join(self.tmp, "orchestrator", "bin")
        os.makedirs(core_bin)
        shutil.copy(os.path.join(CORE, "bin", "orch-lane"), core_bin)
        self.table = os.path.join(self.tmp, "ps-table")
        psbin = os.path.join(self.tmp, "psbin")
        os.makedirs(psbin)
        real_ps = shutil.which("ps")
        with open(os.path.join(psbin, "ps"), "w") as fh:
            fh.write('#!/bin/sh\ncase "$*" in *-A*) cat "%s" ;; *) exec "%s" "$@" ;; esac\n' % (self.table, real_ps))
        os.chmod(os.path.join(psbin, "ps"), 0o755)
        self.env["PATH"] = psbin + os.pathsep + os.environ["PATH"]
        self.env["ORCH_LANE_DIR"] = os.path.join(self.tmp, "locks")

    def table_of(self, *lines):
        with open(self.table, "w") as fh:
            fh.write("\n".join(lines) + "\n")

    def test_slots_two_allows_with_one_job(self):
        self.table_of(self.LAUNCHER, self.CHILD)
        self.env["ORCH_NX_LANE_SLOTS"] = "2"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_control_unset_waits_and_times_out(self):
        self.table_of(self.LAUNCHER, self.CHILD)
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 2)
        self.assertIn("9002 /usr/local/bin/node", r.stderr)

    def test_control_empty_means_one(self):
        self.table_of(self.LAUNCHER, self.CHILD)
        self.env["ORCH_NX_LANE_SLOTS"] = ""
        self.assertEqual(self.run_hook("pnpm nx build web").returncode, 2)

    def test_control_two_jobs_at_two_slots_still_blocks(self):
        self.table_of(self.LAUNCHER, self.CHILD, self.OTHER)
        self.env["ORCH_NX_LANE_SLOTS"] = "2"
        self.assertEqual(self.run_hook("pnpm nx build web").returncode, 2)

    def test_bad_value_fails_open_with_a_note_naming_the_variable(self):
        self.table_of(self.LAUNCHER, self.CHILD, self.OTHER)  # held: only a failed lane call lets the call through
        for bad in ("0", "65", "two", "1.5", " 2"):
            self.env["ORCH_NX_LANE_SLOTS"] = bad
            r = self.run_hook("pnpm nx build web")
            self.assertEqual(r.returncode, 0, bad)
            self.assertIn("ORCH_NX_LANE_SLOTS", json.loads(r.stdout)["systemMessage"], bad)


class CoreLocation(HookCase):
    def test_core_bin_found_as_sibling_directory(self):
        self.on()
        sib = os.path.join(self.tmp, "orchestrator", "bin")
        os.makedirs(sib)
        shutil.copy(os.path.join(CORE, "bin", "orch-lane"), sib)
        stub = os.path.join(self.root, "bin", "orch-nx-lane")
        with open(stub, "w") as fh:
            fh.write("#!/bin/sh\nif [ \"$1\" = names-nx ]; then exec \"$REAL_LANE\" \"$@\"; fi\ncommand -v orch-lane >> \"$STUB_LOG\"\n")
        os.chmod(stub, 0o755)
        self.run_hook("pnpm nx build")
        self.assertIn(os.path.join(sib, "orch-lane"), self.calls())

    def test_core_bin_found_via_installed_plugins_when_not_on_path(self):
        self.on()
        cfg = os.path.join(self.tmp, "cfg", "plugins")
        core = os.path.join(self.tmp, "somewhere", "orchestrator")
        os.makedirs(cfg)
        os.makedirs(os.path.join(core, "bin"))
        shutil.copy(os.path.join(CORE, "bin", "orch-lane"), os.path.join(core, "bin", "orch-lane"))
        with open(os.path.join(cfg, "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": {"orchestrator@mp": [{"installPath": core}]}}, fh)
        # the stub records PATH so the test can see the core's bin was put on it
        stub = os.path.join(self.root, "bin", "orch-nx-lane")
        with open(stub, "w") as fh:
            fh.write("#!/bin/sh\nif [ \"$1\" = names-nx ]; then exec \"$REAL_LANE\" \"$@\"; fi\ncommand -v orch-lane >> \"$STUB_LOG\"\n")
        os.chmod(stub, 0o755)
        self.run_hook("pnpm nx build")
        self.assertIn(os.path.join(core, "bin", "orch-lane"), self.calls())


BT = chr(96)
RUN = "pnpm nx build web"  # a real Nx run: the control for every text that only mentions it


def doc(owner, *body, end="EOF"):
    """A command line `owner` followed by a heredoc body and its terminator line."""
    return "\n".join([owner] + list(body) + [end])


def decides(cmd, cwd=None):
    """True when the hook would wait for `cmd` run in `cwd`: `analyse_why`, then the real `names-nx` over
    `name_lines(kept, cwd)`. The hook's decision without the hook process and the lane stub (no `nx_wait_extra_match`)."""
    kept, _every, _why = nxmatch.analyse_why(cmd, cwd)
    if not kept:
        return False
    env = dict(os.environ, PATH=os.path.join(CORE, "bin") + os.pathsep + os.environ["PATH"])
    return subprocess.run([REAL_LANE, "names-nx"], input="\n".join(nxmatch.name_lines(kept, cwd)), capture_output=True,
                          text=True, env=env).returncode == 0


class DataSkip(HookCase):
    """A call whose Nx mentions are all data is not waited for; every call that runs Nx still waits. The lane is held
    throughout, so a wait shows as exit 2. Every test pairs its pass case with a control that waits (or the reverse)."""

    def setUp(self):
        super().setUp()
        self.on()
        self.env["STUB_WAIT"] = "held"

    def waits(self, cmd):
        return self.run_hook(cmd).returncode == 2

    def kept(self, cmd):
        return nxmatch.analyse(cmd)[0]

    def passes(self, cmd, control, kept=()):
        self.assertFalse(self.waits(cmd), "should pass: %r" % cmd)
        self.assertEqual(self.kept(cmd), list(kept), cmd)
        self.assertTrue(self.waits(control), "control should wait: %r" % control)

    def holds(self, cmd, control):
        self.assertTrue(self.waits(cmd), "should wait: %r" % cmd)
        self.assertTrue(self.kept(cmd), cmd)
        self.assertFalse(self.waits(control), "control should pass: %r" % control)

    # --- data commands and data heredocs -------------------------------------------------------------------------
    def test_plain_data_commands_pass(self):
        # each names a listed target after nx, so only the data rule lets it pass (a bare nx reads free on its own)
        for cmd in ('git commit -m "fix nx build"', "printf '%s\\n' 'pnpm nx build web'", "grep -rn 'nx build' docs/",
                    "ls packages/nx", "command -v nx", "echo nx build", "(grep -rn 'nx build' docs/)", "gh pr comment 1 --body 'ran %spnpm nx test web%s green'" % (BT, BT)):
            self.assertFalse(self.waits(cmd), cmd)
            self.assertEqual(self.kept(cmd), [], cmd)
        self.assertFalse(self.waits("{ echo nx build; }"))  # a lone `}` piece is kept but names nothing
        for text in ("fix nx build", "pnpm nx test web"):
            self.assertTrue(self.waits(text), text)  # control: the same words as the command

    def test_records_commands_are_data_even_when_the_records_path_names_nx(self):
        path = "/p/nx/records"
        for cmd in ("orch-workspace-mark --dir %s --token t" % path, "orch-questions list --dir %s --count" % path):
            self.assertEqual(self.kept(cmd), [], cmd)  # dropped as data before the match
        control = "orch-other --dir %s --token t" % path  # control: a command off the data list is kept for the match
        self.assertEqual(self.kept(control), [control])

    def test_heredoc_file_write_then_handover_passes(self):
        body = "ran pnpm nx affected -t test"
        write = doc("cat > f <<'EOF'", body) + "\norch-inbox write --dir /x --from me --file f"
        self.passes(write, doc("bash <<'EOF'", body))
        same_line = doc("cat > f <<'EOF' && orch-inbox write --file f && git add f", body)
        self.passes(same_line, doc("bash <<'EOF' && git add f", body))

    def test_heredoc_delimiter_forms_pass(self):
        for owner in ("cat > f << 'EOF'", "cat > f <<\\EOF", 'cat > f <<"EOF"', "cat > f <<EOF"):
            self.passes(doc(owner, "ran " + RUN), doc(owner.replace("cat > f", "bash"), "ran " + RUN))
        self.passes(doc("cat > f <<-EOF", "\t" + RUN, end="\tEOF"), doc("bash <<-EOF", "\t" + RUN, end="\tEOF"))
        two = "cat > a <<'A' && cat > b <<'B'\n" + RUN + "\nA\nsecond " + RUN + "\nB"
        self.passes(two, two.replace("cat > b", "bash"))

    def test_commit_and_pr_body_idiom_passes(self):
        commit = 'tools/leak-check.sh && git commit -m "$(cat <<\'EOF\'\nfix: cache\n\nran pnpm nx test web\nEOF\n)"'
        self.passes(commit, "tools/leak-check.sh && pnpm nx test web", kept=["tools/leak-check.sh"])
        spaced = 'git commit -m "$(cat <<\'EOF\'\nran pnpm nx test web\nEOF\n\n  )"'  # blank lines before the paren
        self.passes(spaced, "ran pnpm nx test web")
        pr = 'gh pr create --title t --body "$(cat <<\'EOF\'\n## Test plan\npnpm nx affected -t test\nEOF\n)"'
        self.passes(pr, "pnpm nx affected -t test")
        # control: with the close paren on the terminator's line it is not the idiom, the heredoc never ends
        self.assertTrue(self.waits(commit.replace("EOF\n)", "EOF)")))

    def test_multiline_dash_m_naming_nx_passes(self):
        self.passes('git commit -m "fix: cache\n\nran pnpm nx test web"', "ran pnpm nx test web")

    def test_commit_dash_F_stdin_heredoc_passes(self):
        self.passes(doc("git commit -F - <<'EOF'", "ran pnpm nx test web"), doc("bash - <<'EOF'", "ran pnpm nx test web"))

    def test_git_dash_C_commit_idiom_passes(self):
        cmd = 'git -C /repo commit -m "$(cat <<\'EOF\'\nran pnpm nx test web\nEOF\n)"'
        self.passes(cmd, cmd + "\n" + RUN)

    def test_idiom_text_handed_to_a_non_data_program_waits(self):
        idiom = '"$(cat <<\'EOF\'\n%s\nEOF\n)"' % RUN
        for cmd in ("$(cat <<'EOF'\n%s\nEOF\n)" % RUN, "ssh host " + idiom, "sudo " + idiom, "pnpm exec " + idiom,
                    "echo %s | ssh host" % idiom):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("git commit -m " + idiom))  # control: a data program receives it

    def test_unquoted_idiom_delimiter_still_waits(self):
        # an unquoted delimiter expands the body, so a substitution in it can run Nx; the quoted form is plain data
        body = "ran $(pnpm nx build web)"
        self.holds('git commit -m "$(cat <<EOF\n%s\nEOF\n)"' % body, 'git commit -m "$(cat <<\'EOF\'\n%s\nEOF\n)"' % body)
        # an unquoted delimiter over a substitution-free body is data too (the spec's data-body test)
        plain = 'git commit -m "$(cat <<EOF\nran pnpm nx test web\nEOF\n)"'
        self.passes(plain, "pnpm nx test web")

    def test_heredoc_operator_without_a_body_matches_raw(self):
        self.holds("cat > f <<'EOF' && echo fix nx build", "cat > f && echo fix nx build")  # nothing to read: raw
        self.assertFalse(self.waits("cat > f <<'EOF' && echo fix build"))

    def test_here_string_is_not_a_heredoc(self):
        self.passes("grep x <<< 'pnpm nx build web'", "pnpm nx build web")
        self.holds("cat <<< hello\n" + RUN, "cat <<< hello")

    def test_nx_after_data_heredoc_waits(self):
        data = doc("cat > f <<'EOF'", "it's a \"note\"", "more")
        self.holds(data + "\n" + RUN, data)
        self.assertTrue(self.waits(RUN))  # control C0: the Nx line alone

    # --- the owner and executor rules ----------------------------------------------------------------------------
    def test_heredoc_owned_by_executor_waits(self):
        data_owner = doc("cat <<'EOF'", RUN)
        self.assertFalse(self.waits(data_owner))
        for owner, body in (("sudo bash <<'EOF'", [RUN]), ("/bin/bash <<'EOF'", [RUN]), ("env CI=1 bash <<'EOF'", [RUN]),
                            ("python3.11 <<'EOF'", ["import os", "os.system('%s')" % RUN]), ("time sh <<'EOF'", [RUN]),
                            ("docker exec -i c sh <<'EOF'", [RUN]), ("parallel <<'EOF'", [RUN, "pnpm nx build api"])):
            self.assertTrue(self.waits(doc(owner, *body)), owner)

    def test_heredoc_read_by_a_non_executor_owner_waits(self):
        # ssh and the like read the body as commands but are not executor words: the owner rule keeps the body
        self.holds(doc("ssh host <<'EOF'", RUN), doc("cat <<'EOF'", RUN))
        self.holds(doc("kubectl exec -i pod -- cat <<'EOF' | ssh host", RUN), doc("cat <<'EOF' | tee f", RUN))

    def test_data_piped_into_a_program_off_the_list_waits(self):
        for sink in ("ssh host", "$SHELL", "${SHELL}", "while read c; do $c; done", "make -f -", "bun run -", "su root"):
            self.assertTrue(self.waits("echo '%s' | %s" % (RUN, sink)), sink)
        self.assertTrue(self.waits("cat <<'EOF' | ssh host\n%s\nEOF" % RUN))
        self.assertTrue(self.waits("echo '%s' |& ssh host" % RUN))
        for ok in ("echo '%s' | tee f" % RUN, "grep -rn 'nx build' docs/ | wc -l", "echo '%s' || echo failed" % RUN):  # control: data sinks
            self.assertFalse(self.waits(ok), ok)

    def test_leading_assignment_makes_a_piece_raw(self):
        for cmd in ("GIT_EDITOR='%s' git commit" % RUN, "PAGER='%s' git log" % RUN, "CI=1 grep -rn 'nx build' docs/"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("git commit -m x"))  # control: the same program without the variable
        self.assertFalse(self.waits("grep -rn 'nx build' docs/"))  # control: the same piece without the assignment

    def test_command_is_data_only_with_v(self):
        self.holds("command pnpm nx build web", "command -v pnpm")

    def test_data_piped_to_python_waits(self):
        self.holds("echo 'import os; os.system(\"%s\")' | python3" % RUN, "echo 'import os' | tee f")

    def test_echo_piped_to_prefixed_shell_waits(self):
        for shell in ("sudo sh", "/bin/sh", "bash"):
            self.assertTrue(self.waits("echo '%s' | %s" % (RUN, shell)), shell)
        self.assertFalse(self.waits("echo '%s' | tee f" % RUN))  # control

    def test_executor_word_outside_first_position(self):
        self.holds("cat <<'EOF' | bash\n%s\nEOF" % RUN, "cat <<'EOF' > f\n%s\nEOF" % RUN)
        # `.` counts only as a first word: `git add .` is routine
        self.passes(doc("cat > f <<'EOF'", RUN) + "\ngit add .", doc("cat > f <<'EOF'", RUN) + "\n. ./env.sh")

    def test_executor_scan_reads_shell_words(self):
        for cmd in ('git commit -m "bump node for nx cache"', "echo 'run python3 and nx'", 'git commit -m "use bash and nx"'):
            self.assertFalse(self.waits(cmd), cmd)  # a quoted multi-word argument is one word
        for cmd in ('echo "bash" nx build', "echo bash nx build", "echo python3 nx build", "echo --shell=bash nx build",
                    "echo /usr/bin/node nx build", "cat <<'EOF' | \"bash\"\n%s\nEOF" % RUN):
            self.assertTrue(self.waits(cmd), cmd)  # a quoted single word is still a word
        self.assertFalse(self.waits("echo nx build"))  # control: no executor word, so the piece is data

    # --- a file the call writes and then uses ---------------------------------------------------------------------
    def test_written_file_run_waits(self):
        body = RUN
        for cmd in (doc("cat > /tmp/g.sh <<'EOF'", body) + "\ntime bash /tmp/g.sh",
                    doc("cat > g.sh <<'EOF'", body) + "\nchmod +x g.sh && ./g.sh",
                    doc("tee /tmp/g.sh <<'EOF' >/dev/null", body) + "\n/tmp/g.sh",
                    doc("cat > /tmp/g.mjs <<'EOF'", body) + "\npnpm tsx /tmp/g.mjs",
                    "echo '%s' > g.sh\n./g.sh" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertTrue(self.waits(doc("cat > ./g.sh <<'EOF'", RUN) + "\n./g.sh"))  # ./ on both sides is the same file
        for use in ("orch-inbox write --file f", "git add f"):  # control: the data-list hand-over passes
            self.assertFalse(self.waits(doc("cat > f <<'EOF'", body) + "\n" + use), use)

    def test_orc_alias_names_are_data_like_their_orch_names(self):
        body = RUN
        for use in ("orc-inbox write --file f", "orc-questions list"):
            self.assertFalse(self.waits(doc("cat > f <<'EOF'", body) + "\n" + use), use)
        self.assertEqual(self.kept("orc-skill-diff --from /x/orchestrator-nx/abc"), [])
        # control: a name that merely ends like one is not data
        self.assertTrue(self.waits(doc("cat > f <<'EOF'", body) + "\nxorc-inbox write --file f"))

    def test_skill_diff_on_the_nx_presets_cache_folder_is_data(self):
        # The command's arguments name the nx preset's version folder; it only prints, so nothing of it is kept.
        path = "~/.claude/plugins/cache/orchestrator-marketplace/orchestrator-nx/abc123"
        self.assertEqual(self.kept("orch-skill-diff --from %s" % path), [])
        self.assertEqual(self.kept("orch-skill-diff %s %s2" % (path, path)), [])
        # control: a command not on the data list keeps the same text
        self.assertEqual(len(self.kept("orch-skill-differ --from %s" % path)), 1)
        self.assertEqual(self.kept("orch-boot --dir %s" % path), [])
        self.assertEqual(len(self.kept("orch-booty --dir %s" % path)), 1)
        self.assertEqual(self.kept("orch-own-workspace --dir %s --continuation x" % path), [])
        self.assertEqual(len(self.kept("orch-own-workspaces --dir %s" % path)), 1)

    def test_write_without_a_space_and_reached_by_another_path_waits(self):
        for cmd in ('echo "%s">run.sh; chmod +x run.sh; ./run.sh' % RUN, 'echo "%s" > scripts/run.sh; cd scripts && ./run.sh' % RUN,
                    'echo "%s" > a; mv a b; ./b' % RUN, 'echo "%s" > a; cp a b; ./b' % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        for cmd in ('echo "%s">run.sh' % RUN, 'echo "%s" > a; mv a b' % RUN):  # control: written, never run
            self.assertFalse(self.waits(cmd), cmd)

    def test_git_config_is_not_data(self):
        self.holds('git config alias.b "!%s"; git b' % RUN, 'git status; git log')
        self.assertFalse(self.waits("git config user.name Someone"))

    # --- a file a tool runs by naming convention ------------------------------------------------------------------
    def test_write_to_a_convention_file_waits(self):
        for target in ("Makefile", "GNUmakefile", "rules.mk", "./sub/justfile", "package.json", "apps/web/project.json",
                       "nx.json", "makefile"):
            cmd = doc("cat > %s <<'EOF'" % target, "build:", "\t" + RUN) + "\nmake build"
            self.assertTrue(self.waits(cmd), cmd)
            self.assertTrue(self.waits(doc("cat > %s <<'EOF'" % target, "build:", "\t" + RUN)), target)  # never run in the call
        for target in ("notes.md", "/tmp/msg", "Makefile.md"):  # control: any other file is data
            self.assertFalse(self.waits(doc("cat > %s <<'EOF'" % target, "build:", "\t" + RUN) + "\nmake build"), target)

    def test_more_convention_files_written_then_run_wait(self):
        for target, run in (("Rakefile", "rake"), ("Taskfile.yml", "task build"), ("setup.py", "pip install ."),
                            ("conftest.py", "pytest"), ("lefthook.yml", "lefthook run pre-commit"),
                            (".pre-commit-config.yaml", "pre-commit run"), ("tox.ini", "tox"), ("Procfile", "foreman start"),
                            ("build.gradle", "gradle build"), (".envrc", "direnv allow"), ("vite.config.ts", "vite build")):
            cmd = "echo '%s' > %s && %s" % (RUN, target, run)
            self.assertTrue(self.waits(cmd), cmd)
            control = "echo '%s' > notes-%s.txt && %s" % (RUN, target.lstrip("."), run)  # the same call, an ordinary file
            self.assertFalse(self.waits(control), control)

    def test_every_listed_convention_name_matches_and_only_by_name(self):
        for name in sorted(nxmatch.CONVENTION):
            for target in (name, "sub/dir/" + name.upper() if name.isalpha() else "sub/" + name):
                self.assertTrue(nxmatch.runs_by_convention(target, ""), target)
            self.assertFalse(nxmatch.runs_by_convention(name + ".bak", ""), name)  # a different file
        for target in ("a.mk", "vite.config.ts", "x.config.mjs"):
            self.assertTrue(nxmatch.runs_by_convention(target, ""), target)
        self.assertFalse(nxmatch.runs_by_convention("config.ts", ""))
        self.assertGreaterEqual(len(nxmatch.CONVENTION), 50)

    def test_routine_write_then_run_passes(self):
        cmd = doc("cat > /tmp/msg <<'EOF'", "ran " + RUN) + "\ntools/leak-check.sh && git commit -F /tmp/msg"
        self.assertFalse(self.waits(cmd))
        self.assertEqual(self.kept(cmd), ["tools/leak-check.sh"])
        self.assertTrue(self.waits(cmd.replace("tools/leak-check.sh", "/tmp/msg")))  # control: the piece names the file

    def test_write_into_a_hooks_folder_waits(self):
        for dest in (".husky/pre-commit", "./.husky/_/h", ".git/hooks/pre-push", "/repo/.git/hooks/pre-commit"):
            self.assertTrue(self.waits(doc("cat > %s <<'EOF'" % dest, RUN)), dest)
            self.assertTrue(self.waits("echo '%s' | tee %s" % (RUN, dest)), dest)
        for dest in ("docs/hooks/pre-commit", ".github/hooks.md"):  # control: a folder that only looks like one
            self.assertFalse(self.waits(doc("cat > %s <<'EOF'" % dest, RUN)), dest)

    def test_write_into_the_configured_hooks_path_waits(self):
        repo = os.path.join(self.tmp, "repo")
        os.mkdir(repo)
        self.env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        git = lambda *a: subprocess.run(["git", "-C", repo] + list(a), check=True, capture_output=True,
                                        env=dict(os.environ, **self.env))
        git("init", "-q", "-b", "main")
        cmd = doc("cat > .githooks/pre-commit <<'EOF'", RUN)
        self.assertFalse(self.run_hook(cmd, cwd=repo).returncode == 2)  # control: hooksPath not set, an ordinary file
        git("config", "core.hooksPath", ".githooks")
        self.assertEqual(self.run_hook(cmd, cwd=repo).returncode, 2)
        self.assertEqual(self.run_hook(doc("cat > sub/.githooks/x <<'EOF'", RUN), cwd=repo).returncode, 2)
        self.assertEqual(self.run_hook(doc("cat > githooks/x <<'EOF'", RUN), cwd=repo).returncode, 0)  # control
        git("config", "core.hooksPath", os.path.join(self.tmp, "abs-hooks"))
        self.assertEqual(self.run_hook(doc("cat > %s/abs-hooks/pre-push <<'EOF'" % self.tmp, RUN), cwd=repo).returncode, 2)
        self.assertEqual(self.run_hook(doc("cat > %s/other/pre-push <<'EOF'" % self.tmp, RUN), cwd=repo).returncode, 0)  # control

    def test_write_to_a_glob_waits(self):
        for cmd in ("echo '%s' > scripts/*.sh" % RUN, "echo '%s' | tee run-?.sh" % RUN, "echo '%s' > a; cp a rules*" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("echo '%s' > scripts/run.sh" % RUN))  # control

    def test_dd_output_file_waits(self):
        self.assertTrue(self.waits("echo '%s' > a; dd if=a of=hook" % RUN))
        self.assertFalse(self.waits("echo '%s' > a; cp a hook" % RUN))  # control: cp to an ordinary name

    def test_copy_or_move_destination_by_convention_waits(self):
        for cmd in ("echo '%s' > a; cp a Makefile", "echo '%s' > a; mv a .husky/pre-commit", "echo '%s' > a; cp a .git/hooks/",
                    "echo '%s' > a; mv a build.mk", "echo '%s' > a; cp -f a ./package.json"):
            self.assertTrue(self.waits(cmd % RUN), cmd)
        self.assertFalse(self.waits("echo '%s' > a; cp Makefile backup.txt" % RUN))  # control: a Makefile only read

    def test_arrow_in_a_quoted_message_is_not_a_write(self):
        for cmd in ('git commit -m "a -> [b] nx cache"', 'git commit -m "x => package.json nx cache"'):
            self.assertFalse(self.waits(cmd), cmd)
        for cmd in ("echo '%s' > [b]" % RUN, "echo '%s' > package.json" % RUN, "echo '%s' > 'package.json'" % RUN):
            self.assertTrue(self.waits(cmd), cmd)  # control: the same targets as real redirects

    def test_trailing_true_or_exit_is_data(self):
        for tail in ("|| true", "|| :", "|| exit 1", "|| false"):
            self.assertFalse(self.waits('git commit -m "fix nx cache" ' + tail), tail)
        self.assertTrue(self.waits('git commit -m "fix nx cache" || pnpm nx build web'))  # control

    def test_written_file_run_through_a_glob_waits(self):
        self.assertTrue(self.waits("echo '%s' > run.sh && ./r*" % RUN))
        self.assertTrue(self.waits("printf '%s\\n' > build.sh && sh ./b?ild.sh" % RUN))
        self.assertFalse(self.waits("echo '%s' > run.sh && ./q*" % RUN))  # control: the glob cannot match the file

    def test_hooks_path_absolute_and_target_relative_waits(self):
        repo = os.path.join(self.tmp, "repo2")
        os.mkdir(repo)
        self.env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        for args in (("init", "-q", "-b", "main"), ("config", "core.hooksPath", os.path.join(repo, ".githooks"))):
            subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True, env=dict(os.environ, **self.env))
        self.assertEqual(self.run_hook(doc("cat > .githooks/pre-commit <<'EOF'", RUN), cwd=repo).returncode, 2)
        self.assertEqual(self.run_hook(doc("cat > docs/notes <<'EOF'", RUN), cwd=repo).returncode, 0)  # control

    def test_escaped_space_before_hash_is_not_a_comment(self):
        self.assertTrue(self.waits("echo a\\ #b; pnpm nx build web"))
        self.assertFalse(self.waits("echo a #b; pnpm nx build web"))  # control: a real comment

    def test_eleven_data_heredocs_still_pass(self):
        cmd = "\n".join(doc("cat > f%d <<'EOF'" % i, RUN) for i in range(12))
        self.assertFalse(self.waits(cmd))
        self.assertTrue(self.waits(cmd.replace("cat > f11", "bash > f11")))  # control: one owner that is not data

    def test_a_write_after_a_directory_change_waits(self):
        w = "echo '%s' > pre-commit" % RUN
        for cmd in ("cd .githooks && %s && cd .. && git commit -m x" % w, "pushd .githooks && %s" % w,
                    "popd; %s" % w, "(cd .githooks && %s)" % w, "git -C sub status; %s" % w, "git --git-dir=g status; %s" % w,
                    "git --work-tree=t status; %s" % w, "env -C .githooks true; %s" % w, "env --chdir=.githooks true; %s" % w,
                    "x=$(cd d && pwd); %s" % w, "%s; cd .." % w):
            self.assertTrue(self.waits(cmd), cmd)
        for cmd in ("cd .githooks && git commit -m 'fix nx cache'", "git -C sub commit -m 'fix nx cache'",  # control: no write
                    "cd d && git commit -m 'fix nx cache' 2>/dev/null", "%s && git commit -m x" % w):  # nor a mover
            self.assertFalse(self.waits(cmd), cmd)

    def test_the_directory_change_repro_in_a_configured_repo_waits(self):
        repo = os.path.join(self.tmp, "repo3")
        os.mkdir(repo)
        self.env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        for args in (("init", "-q", "-b", "main"), ("config", "core.hooksPath", ".githooks")):
            subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True, env=dict(os.environ, **self.env))
        write = "echo '%s' > .githooks/pre-commit && git commit -m x" % RUN
        self.assertEqual(self.run_hook(write, cwd=repo).returncode, 2)  # control: resolvable, matched by the hooks rule
        moved = "cd .githooks && echo '%s' > pre-commit && cd .. && git commit -m x" % RUN
        self.assertEqual(self.run_hook(moved, cwd=repo).returncode, 2)
        self.assertEqual(self.run_hook("git commit -m 'fix nx cache'", cwd=repo).returncode, 0)

    def test_a_write_to_an_unresolvable_target_waits(self):
        for cmd in ("echo '%s' > ~/.githooks/pre-commit" % RUN, "echo '%s' > $HOOKS/pre-commit" % RUN,
                    "echo '%s' | tee \"$D/pre-commit\"" % RUN, "echo '%s' > a; cp a ~/x" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("echo '%s' > pre-commit" % RUN))  # control: a plain relative target

    def test_data_pieces_that_set_a_variable_a_later_piece_runs_wait(self):
        for cmd in (": ${c:=pnpm nx build}; $c web", "echo ${t:=pnpm nx build} >/dev/null; $t web", "printf -v c 'pnpm nx build'; $c"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertTrue(self.waits('echo "${t:=pnpm nx build}" >/dev/null; $t web'))  # quoted: only the keep-raw rule sees it
        for cmd in ("echo \"${HOME:-x} nx cache\"", "printf '%s' 'nx cache'"):  # control: no assignment
            self.assertFalse(self.waits(cmd), cmd)

    def test_ansi_c_quote_or_parameter_expansion_before_a_hash_goes_raw(self):
        for cmd in ("echo ${x:- #}; %s" % RUN, "echo $'a\\' #'; %s" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("echo a #b; %s" % RUN))  # control: a real comment

    def test_escaped_backslash_before_closing_quote_leaves_the_redirect_real(self):
        cmd = 'echo "all:\\tbuild\\\\" > Makefile; echo ' + RUN
        self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits('echo "say \\"hi\\"" > notes.md; echo done nx'))  # control: an escaped quote stays quoted

    def test_hooks_path_set_in_the_same_call_waits(self):
        cmd = "git config core.hooksPath .githooks && printf '%s' > .githooks/pre-commit && git commit -m x" % RUN
        self.assertTrue(self.waits(cmd))
        self.assertTrue(self.waits("printf '%s' > .githooks/pre-commit && git -c core.hooksPath=.githooks commit -m x" % RUN))
        self.assertFalse(self.waits("printf '%s' > .githooks/pre-commit && git -c user.name=x commit -m x" % RUN))  # control

    def test_written_file_reached_through_its_folder_waits(self):
        for cmd in ("echo '%s' > scripts/x.sh && find scripts -type f -exec {} \\;" % RUN, "echo '%s' > d/t && run-parts d" % RUN,
                    "echo '%s' > d/t && make -C d" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("echo '%s' > d/t && git add d" % RUN))  # control: a data piece names the folder

    def test_abbreviated_option_executors_wait(self):
        for cmd in ("git fetch --upl='%s' origin" % RUN, "git push --rec='%s' origin" % RUN, "git push --ex='%s' origin" % RUN,
                    "sort --compr='%s' f" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        for cmd in ("git log --grep='%s'" % RUN, "git commit --edit -m '%s'" % RUN, "sort --reverse '%s'" % RUN):  # control
            self.assertFalse(self.waits(cmd), cmd)

    def test_gh_extension_or_alias_is_not_data(self):
        for cmd in ("gh extension exec %s" % RUN, "gh nx build web", "gh myalias %s" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("gh pr comment 1 --body '%s'" % RUN))  # control: a built-in command group

    # --- an option that names a program to run ----------------------------------------------------------------------
    def test_option_value_executors_on_listed_programs_wait(self):
        for cmd in ("rg --pre '%s' foo" % RUN, "rg --pre='%s' foo" % RUN, "rg --hostname-bin='%s' foo" % RUN, "git fetch --upload-pack='%s' origin" % RUN,
                    "git push --receive-pack='%s' origin" % RUN, "git push --exec='%s' origin" % RUN,
                    "git -c core.pager='%s' log" % RUN, "git -c core.sshCommand='%s' fetch" % RUN,
                    "gh alias set b --shell '%s'" % RUN, "gh alias set b '!%s'" % RUN, "gh alias set -s b '%s'" % RUN,
                    "sort --compress-program='%s' f" % RUN):
            self.assertTrue(self.waits(cmd), cmd)
        for cmd in ("rg '%s' docs/" % RUN, "git fetch origin '%s'" % RUN, "git push origin '%s'" % RUN,
                    "git log --grep='%s'" % RUN, "gh alias set b 'pr list' --clobber", "gh alias list",
                    "sort -u '%s'" % RUN):  # control: the same programs with the text as plain data
            self.assertFalse(self.waits(cmd), cmd)

    # --- keep raw -------------------------------------------------------------------------------------------------
    def test_process_substitution_in_data_piece_waits(self):
        for cmd in ("diff <(pnpm nx build web) expected.txt", "jq . <(pnpm nx build web)",
                    "echo go | tee >(xargs pnpm nx build)", "cat =(pnpm nx build web)",
                    "echo go | tee >(pnpm nx build web)"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("diff a b"))  # control

    def test_comment_apostrophes_do_not_glue_pieces(self):
        self.assertTrue(self.waits("echo start # don't skip\npnpm nx build web # it's slow"))
        self.assertTrue(self.waits("echo start # dont skip\npnpm nx build web # its slow"))  # control
        # a raw fallback keeps the ORIGINAL text, comment and all
        raw = "echo '%s' | bash # run it" % RUN
        self.assertEqual(self.kept(raw), nxmatch.pieces(raw))
        self.assertIn("# run it", self.kept(raw)[-1])

    def test_continuation_before_quoted_terminator(self):
        cmd = doc("cat > /tmp/a <<'EOF'", "path\\", end="EOF") + "\n" + RUN + "\n" + doc("cat > /tmp/b <<'EOF'", "x")
        self.assertTrue(self.waits(cmd))
        self.assertTrue(self.waits(cmd.replace("path\\", "path")))  # control

    def test_continuation_joins_words_so_a_split_nx_still_waits(self):
        self.assertTrue(self.waits("pnpm \\\nnx build web"))
        self.assertTrue(self.waits("pnpm n\\\nx build web"))  # the shell joins n and x into nx
        self.assertFalse(self.waits("pnpm n\\\ny build web"))  # control
        self.assertFalse(self.waits("echo \\\nhello"))

    def test_assignment_substitution_and_rebase_exec_wait(self):
        for cmd in ("NXBIN=./node_modules/.bin/nx; $NXBIN build web", 'echo "n: $(pnpm nx build web | wc -l)"',
                    "git rebase -x 'pnpm nx test web' main"):
            self.assertTrue(self.waits(cmd), cmd)
            self.assertTrue(self.waits(RUN))
        self.assertFalse(self.waits("git rebase main"))

    def test_keep_raw_rule_on_a_data_piece(self):
        # each sits on a data-list piece, so only the keep-raw rule stops the drop
        for cmd in ("echo don't run nx build", "echo $'a\\'b nx build'", "echo %spnpm nx build web%s" % (BT, BT),
                    "cat <<'EOF'\nfix nx build"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("echo it is fine"))  # control

    def test_still_waits(self):
        for cmd in ("nx build", "npx nx affected", "pnpm nx build", "pnpm exec nx test", "pnpm -F web exec nx build",
                    "npm run nx -- affected", "yarn workspace web nx build", "./node_modules/.bin/nx build",
                    "node node_modules/nx/bin/nx.js affected", "cross-env CI=1 nx build", "dotenv -e .env -- pnpm nx build",
                    "corepack pnpm nx build", "find apps -exec nx build {} +", "watch -n 30 nx build",
                    "git bisect run pnpm nx test", "$PM nx build", "FOO=1 nx build", "cd x && nx build",
                    "(pnpm nx build web)", "for p in a b; do pnpm nx build $p; done", "if pnpm nx test; then echo ok; fi",
                    "while ! nx test; do sleep 1; done", "! nx build", "pnpm \\\nnx build", "bash -lc 'pnpm nx build'",
                    "docker exec c nx build", "ssh host nx build"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("git status && ls"))  # control

    def test_executor_rule_first_cases(self):
        for cmd in (doc("cat > /tmp/g.sh <<'EOF'", RUN) + "\nbash /tmp/g.sh", "cat <<'EOF' | bash\n%s\nEOF" % RUN,
                    "echo 'pnpm nx build' | bash", "cat > /tmp/r.md <<EOF\nprojects: $(pnpm nx build web)\nEOF"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits(doc("cat > /tmp/r.md <<'EOF'", "projects: $(pnpm nx build web)")))  # control: quoted

    def test_script_file_limit_is_unchanged(self):
        for cmd in ("cat x | bash", "bash x.sh", "source x.sh"):
            self.assertFalse(self.waits(cmd), cmd)

    def test_redirect_operators_leave_no_stray_piece(self):
        self.assertFalse(self.waits("cat f 2>&1 | grep x &> /dev/null |& wc"))
        self.assertTrue(self.waits("pnpm nx build web 2>&1 | grep x"))

    def test_dev_server_excludes_still_apply(self):
        self.assertFalse(self.waits("pnpm nx serve web"))
        self.assertTrue(self.waits("pnpm nx serve web & pnpm nx build"))

    # --- the extra match, applied before the drop ---------------------------------------------------------------
    def test_extra_match_sees_commits_but_not_heredoc_bodies(self):
        self.on(nx_wait_extra_match="^git (commit|push)")
        self.assertTrue(self.waits('git commit -m "fix nx cache"'))
        self.assertTrue(self.waits('git commit -m "$(cat <<\'EOF\'\nfix\nEOF\n)"'))
        self.assertFalse(self.waits(doc("cat > f <<'EOF'", "git commit -m x")))
        self.assertTrue(self.waits("git commit -m x"))  # control: the same line as a command
        self.assertFalse(self.waits("orch-nx-lane run -- git commit -m x"))  # lane-wrapped does not start waiting
        self.assertFalse(self.waits("FOO=1 git commit -m x"))  # pinned: `^git` does not match after an assignment

    # --- the exception fallback -----------------------------------------------------------------------------------
    def inprocess(self, command, scan=None):
        import importlib.util
        import contextlib
        import io
        from unittest import mock
        spec = importlib.util.spec_from_file_location("nx_wait_copy", os.path.join(self.root, "hooks", "nx_wait.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        env = {"CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED": "true", "STUB_LOG": self.log, "REAL_LANE": REAL_LANE, "STUB_WAIT": "held",
               "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg")}
        with mock.patch.dict(os.environ, env), mock.patch("sys.stdin", io.StringIO(payload)), \
                contextlib.redirect_stderr(io.StringIO()):
            if scan:
                with mock.patch.object(mod.nxmatch, "scan", scan):
                    return mod.main()
            return mod.main()

    def test_prepass_exception_falls_back_to_raw(self):
        def boom(_command):
            raise RuntimeError("scanner bug")
        data = doc("cat > f <<'EOF'", RUN)
        self.assertEqual(self.inprocess(data), 0)  # control: unpatched, the data heredoc passes
        self.assertEqual(self.inprocess(data, scan=boom), 2)  # patched: the match over the original text, which waits on the body line
        self.assertEqual(self.inprocess(RUN, scan=boom), 2)
        self.assertEqual(self.inprocess("git status", scan=boom), 0)


class RawReason(HookCase):
    """Every route to a raw match says why, and the exit-2 refusal repeats it."""

    ROUTES = (
        ("echo ${X}", "an expansion the scanner does not model"),
        ("cat <<EOF\n$(date)\nEOF", "an unquoted heredoc whose body has a substitution"),
        ("cat <<EOF", "a heredoc with no body"),
        ("cat <<'EOF'\nbody", "a heredoc with no terminator line"),
        ("sometool <<'EOF'\nx\nEOF", "a heredoc fed to a program that is not on the data list"),
        ("bash t.sh", "a word that runs a program: bash"),
        ("echo hi | sometool", "a piece fed by | or || that is not on the data list: sometool"),
        ("git status || sometool", "a piece fed by | or || that is not on the data list: sometool"),
        ("echo x | API_KEY=sk-123 /usr/bin/sometool arg", "a piece fed by | or || that is not on the data list: sometool"),
        ("sometool \"$(cat <<'EOF'\nx\nEOF\n)\"", "a commit-message idiom fed to a program that is not on the data list"),
        ("echo x > ~/f", "a write to a target with ~ or an expansion"),
        ("cd d && echo x > f", "a write in a call that changes directory"),
        ("echo core.hooksPath > f", "the call mentions core.hooksPath"),
        ("echo x > Makefile", "a write to a file a tool runs by convention: Makefile"),
        ("echo x > d/f\nsometool d", "a later piece names a file or folder the call writes: d"),
        ("cat x | 'oops", "a piece fed by | or || that is not on the data list: 'oops"),
        ("echo x > t.sh\necho $(./t.sh)", "a substitution runs a file the call writes: t.sh"),
    )

    def test_each_route_names_its_reason(self):
        for cmd, why in self.ROUTES:
            kept, every, reason = nxmatch.analyse_why(cmd)
            self.assertEqual(reason, why, cmd)
            parts = nxmatch.pieces(cmd)
            self.assertTrue(parts, cmd)
            self.assertEqual((kept, every), (parts, parts), cmd)  # raw: the pieces of the original text, never an empty allow
            self.assertEqual(nxmatch.analyse(cmd), (parts, parts), cmd)

    def test_a_pruned_call_has_no_reason(self):
        self.assertIsNone(nxmatch.analyse_why("git status")[2])
        self.assertIsNone(nxmatch.analyse_why(RUN)[2])  # control: a plain run is judged on its text, not matched raw

    def test_exception_in_the_pass_says_so(self):
        from unittest import mock

        def boom(_command):
            raise RuntimeError("scanner bug")
        with mock.patch.object(nxmatch, "scan", boom):
            kept, every, reason = nxmatch.analyse_why("git status")
        self.assertEqual(reason, "an error in the match pass (RuntimeError)")
        self.assertEqual(kept, ["git status"])

    def test_shape_b_names_the_first_route(self):
        cmd = ("R=/abs/dir; T=tok\ncat > $R/x.md <<'EOF'\nnote on the cloud cache\nEOF\npython3 - <<'EOF'\nprint(1)\nEOF\n"
               "grep -n tok $R/x.md\norch-notify scope --dir $R --check")
        self.assertEqual(nxmatch.analyse_why(cmd)[2], "a heredoc fed to a program that is not on the data list")

    def test_refusal_says_matched_raw_because(self):
        self.on()
        self.env["STUB_WAIT"] = "held"
        res = self.run_hook(RUN + "\nbash t.sh")
        self.assertEqual(res.returncode, 2)
        self.assertIn("matched raw because: a word that runs a program: bash.", res.stderr)
        self.assertLess(res.stderr.index("4242 node"), res.stderr.index("matched raw because"))
        plain = self.run_hook(RUN)  # control: judged on its own text, so there is no raw reason to give
        self.assertEqual(plain.returncode, 2)
        self.assertNotIn("matched raw", plain.stderr)


class OpenLeadIn(HookCase):
    """`nx` directly after `$(`, a backtick or `(` is a real run: the lane's lead-in wants a blank before the word, so the
    hook puts one there. The lane is held throughout, so a wait shows as exit 2."""

    def setUp(self):
        super().setUp()
        self.on()
        self.env["STUB_WAIT"] = "held"

    def waits(self, cmd):
        return self.run_hook(cmd).returncode == 2

    def test_bare_nx_after_an_opener_waits(self):
        for cmd in ("echo $(nx build web)", "x=%snx build web%s" % (BT, BT), "(nx build web)", 'echo "$(nx build web)"',
                    "cat > o <<EOF\n$(nx build web)\nEOF", "echo hi\n(nx build web) && true", "pnpm test --tag=$(nx build web)"):
            self.assertTrue(self.waits(cmd), cmd)

    def test_bare_nx_after_a_quote_or_backslash_waits(self):
        for cmd in ('bash -c "nx build web"', "sh -c 'nx build web'", "\\nx build web", 'echo $(bash -c "nx build web")',
                    "echo $(sh -c 'nx build web')", 'x="$(nx build web)"', "env bash -c 'nx test web'"):
            self.assertTrue(self.waits(cmd), cmd)

    def test_a_quoted_mention_in_a_data_position_does_not_wait(self):
        # a data program's piece is dropped before the match, so the quoted word is never looked at
        for cmd in ('git commit -m "nx build web"', "echo 'nx build web'", 'grep -rn "nx build" docs/',
                    "sometool 'nxfoo'", 'echo "nxt build"'):
            self.assertFalse(self.waits(cmd), cmd)

    def test_launcher_forms_wait_already(self):
        # a blank precedes nx here, so these never needed the blank: controls that the bare forms are the gap
        for cmd in ("echo $(pnpm nx build web)", "x=%spnpm nx build web%s" % (BT, BT), "(pnpm nx build web)",
                    'echo "$(pnpm nx build web)"', "cat > o <<EOF\n$(pnpm nx build web)\nEOF"):
            self.assertTrue(self.waits(cmd), cmd)

    def test_a_word_that_only_starts_with_nx_does_not_wait(self):
        for cmd in ("echo $(nxt build)", "sometool '(nxfoo)'", "echo $(ls nxdir)", "x=%snxrc%s" % (BT, BT)):
            self.assertFalse(self.waits(cmd), cmd)

    def test_the_blank_never_hides_a_run_behind_an_exclude(self):
        # kills the mutation `name_lines` returns only the blanked copies; `test_bare_nx_after_an_opener_waits` kills the one that returns only the originals
        # `(nx serve` has no lead-in today, so it does not exclude its line; with a blank it would, so both copies go to names-nx
        for cmd in ('bash -c "pnpm nx build web && (nx serve web &)"', "pnpm nx build web --tag=$(nx mcp --version)",
                    "pnpm nx build web --note %snx serve web --help%s" % (BT, BT),
                    "python3 - <<'EOF'\nrun('pnpm nx build web') # (nx serve is separate)\nEOF"):
            self.assertTrue(self.waits(cmd), cmd)
        self.assertFalse(self.waits("echo $(pnpm nx serve web)"))  # control: a lone dev server is still excluded

    def test_lead_in_failure_keeps_todays_match(self):
        from unittest import mock

        def boom(_text):
            raise RuntimeError("lead-in bug")
        with mock.patch.object(nxmatch, "open_lead_in", boom):
            self.assertEqual(nxmatch.name_lines([RUN]), [RUN])
        self.assertEqual(nxmatch.name_lines([RUN]), [RUN, RUN])  # control: unpatched, the copy is there
        self.assertEqual(nxmatch.name_lines(["echo $(nx x)"])[1], "echo $( nx x)")


class CutCopies(HookCase):
    """A dev server and a build in one quoted string or substitution share a line, and the lane's excludes drop a whole
    line. The hook also hands `names-nx` the parts of each kept line cut at `;`, `&` and `|`. One case goes through the
    hook; the rest through `decides`, which is the hook's decision without the process."""

    def setUp(self):
        super().setUp()
        self.on()
        self.env["STUB_WAIT"] = "held"

    def test_the_hook_waits_for_a_build_beside_a_dev_server_in_one_string(self):
        self.assertEqual(self.run_hook('bash -c "pnpm nx serve web && pnpm nx build web"').returncode, 2)
        self.assertEqual(self.run_hook('bash -c "pnpm nx serve web && sleep 5"').returncode, 0)  # control: a lone dev server

    def test_a_build_beside_a_dev_server_in_one_string_waits(self):
        for cmd in ('bash -c "pnpm nx serve web && pnpm nx build web"', "sh -c 'pnpm nx serve web; pnpm nx build web'",
                    'ssh host "pnpm nx serve web && pnpm nx build web"', "bash -c 'cd x && nx serve web && nx build'",
                    "bash -c 'nx build && nx serve web'", 'bash -c "nx build web; nx serve web"',
                    "sh -c 'nx run-many -t build && nx serve web'", 'ssh host "nx build web && nx serve web"',
                    'bash -c "(cd a; nx build web) && nx serve web"', "bash -c '(nx serve web && nx build)'",
                    'bash -c "(nx build web; cd a) && nx serve web"'):
            self.assertTrue(decides(cmd), cmd)

    def test_a_lone_dev_server_still_passes(self):
        for cmd in ('bash -c "pnpm nx serve web"', 'bash -c "pnpm nx serve web && sleep 5"', 'ssh host "pnpm nx serve web"',
                    "(pnpm nx serve web)", 'bash -c "nx serve web; echo done"', "bash -c 'nx serve web & sleep 2'"):
            self.assertFalse(decides(cmd), cmd)

    def test_a_part_that_splits_a_substitution_is_not_a_part(self):
        # `pnpm nx run-many --projects="$(cat .projects` would name nx without the `-t serve` that excludes the line
        for cmd in ("pnpm nx run-many --projects=\"$(cat .projects | tr '\\n' ,)\" -t serve",
                    'pnpm nx run-many --projects="$(jq -r .[] p.json | paste -sd, -)" -t serve',
                    "pnpm nx run-many --projects=$(cat .projects) -t serve", "pnpm nx run $(cat .proj):serve"):
            self.assertFalse(decides(cmd), cmd)
        self.assertTrue(decides('pnpm nx run-many --projects="$(cat .projects | tr a b)" -t build'))  # control: a build

    def test_a_scope_or_a_mention_in_brackets_passes(self):
        # no bracket or backtick is a cut point, so a commit scope or a quoted mention is not read as a run
        for cmd in ('gh pr create --title "fix(nx): cache inputs" --body "$(cat /tmp/body.md)"',
                    'git commit -m "chore(nx): bump to $(cat .nx-version)"',
                    'git commit -m "see %sgit log%s for the (nx) change"' % (BT, BT),
                    'git commit -m "fix(nx): x" && node -v', 'git commit -m "fix(nx): cache inputs" > ~/commit.log 2>&1',
                    """git log --oneline | grep "(nx)" | awk '{print $1}'""",
                    'git log --oneline --grep="(nx)" | xargs -n1 echo',
                    doc("python3 - <<'EOF'", "# the build tool (nx) is not run here", "print(1)"),
                    doc("sometool <<'EOF'", "use the task runner (pnpm nx) for builds"), 'sometool "(nx)"', 'echo "(nx)"',
                    "NX=$(which nx)", "echo $(command -v nx)",
                    "git commit -m 'docs: mention %snx%s in the README' && node -v" % (BT, BT),
                    doc("python3 - <<'EOF'", "(nx) is the build tool", "print(1)")):
            self.assertFalse(decides(cmd), cmd)

    def test_quotes_are_not_cut_points(self):
        for cmd in ('git commit -m "fix (nx) cache"', "echo $(nxt)", "sometool '(nxfoo)'",
                    doc("cat > package.json <<'EOF'", '{"devDependencies": {"nx": "21.0.0"}}'),
                    doc("python3 - <<'EOF'", 'print("nx")')):
            self.assertFalse(decides(cmd), cmd)
        # a bare nx closed by a quote or a bracket is not seen: it prints help, and a cut there waits on a quoted "nx"
        for cmd in ('bash -c "nx"', "sh -c 'pnpm nx'", "(nx)", "echo $(nx)"):
            self.assertFalse(decides(cmd), cmd)

    def test_a_part_that_ends_in_a_bare_nx_is_not_a_part(self):
        # a regex or a sentence with `nx` before a separator is not a run: a bare nx prints help
        for cmd in ("sed -n '/nx|turbo/p' README.md", 'bash -c "echo starting nx; pnpm nx serve web"', 'pkill -f "nx.js|vite"',
                    'sometool --repo "nrwl/nx; echo"', 'sometool "node_modules/.bin/nx|cat"', 'tool --label "nx|x"',
                    'ssh host "ls nx; pwd"'):
            self.assertFalse(decides(cmd), cmd)
        for cmd in ('bash -c "nx build; nx serve web"', 'bash -c "echo nx; nx build web"', "sed -n '/nx build|turbo/p' f"):
            self.assertTrue(decides(cmd), cmd)  # controls: a part with arguments after nx is a run

    def test_cut_lines(self):
        lines = nxmatch.name_lines(['x "nx build web; nx serve web"'])  # not a wrapper: a wrapper line is unwrapped first
        self.assertIn('x " nx build web', lines)  # only the lead-in copy has this part: the copy is cut too
        self.assertIn('nx serve web"', lines)
        self.assertEqual(nxmatch.name_lines([RUN]), [RUN, RUN])  # nothing to cut: no part added
        split = 'pnpm nx run --p="$(cat a | tr b c)" -t serve'
        self.assertEqual(nxmatch.name_lines([split])[:1], [split])
        self.assertFalse([x for x in nxmatch.name_lines([split]) if x.endswith("$(cat a")])  # a part that opens a substitution is dropped

    def test_a_failed_cut_keeps_the_other_lines(self):
        from unittest import mock

        class Boom:
            def search(self, _text):
                raise RuntimeError("cut bug")
            split = search
        with mock.patch.object(nxmatch, "CUT", Boom()):
            self.assertEqual(nxmatch.name_lines(["a; b"]), ["a; b", "a; b"])
        with mock.patch.object(nxmatch, "open_lead_in", Boom.search):
            self.assertEqual(nxmatch.name_lines(["a; b"]), ["a; b", "a", "b"])  # no copies: the parts of the originals stay
        self.assertEqual(nxmatch.name_lines(["a; b"])[2:], ["a", "b", "a", "b"])  # control: unpatched, the parts are there


class SubstitutionRun(HookCase):
    """A substitution runs its first word, even in the arguments of a program on the data list. The match reads that
    first word of each `$(`, `<(`, `>(` and backtick pair, outside single quotes: an executor makes the call raw, and so
    does a file the call writes. One case goes through the hook; the rest through `decides`."""

    W = doc("cat > t.sh <<'EOF'", RUN) + "\n"  # a script that runs Nx
    B = doc("cat > /tmp/body.md <<'EOF'", "ran " + RUN + " green") + "\n"  # a message body that reports an Nx run

    def setUp(self):
        super().setUp()
        self.on()
        self.env["STUB_WAIT"] = "held"

    def test_the_hook_waits_for_a_script_run_in_a_substitution(self):
        self.assertEqual(self.run_hook(self.W + "echo $( ./t.sh )").returncode, 2)
        self.assertEqual(self.run_hook(doc("cat > t.sh <<'EOF'", "echo hi") + "\necho $( ./t.sh )").returncode, 0)  # control

    def test_a_written_script_run_in_a_substitution_waits(self):
        for tail in ("echo $(bash t.sh)", 'echo "$(sh t.sh)"', "echo %sbash t.sh%s" % (BT, BT), "echo $( ./t.sh )",
                     "echo %s./t.sh%s" % (BT, BT), "orch-notify scope --dir $(bash t.sh) --check", "diff <(./t.sh) a",
                     'echo "$(./t.sh)"', """git commit -m "don't run %st.sh%s" """ % (BT, BT)):  # a real run in double quotes
            self.assertTrue(decides(self.W + tail), tail)

    def test_controls_pass(self):
        for cmd in (doc("cat > t.sh <<'EOF'", "echo hi") + "\necho $(bash t.sh)",  # raw, and no Nx text
                    "echo $(bash --version)",
                    self.B + 'gh pr comment 5 --body "$(cat /tmp/body.md)"',  # names the written file but runs cat
                    doc("cat > f <<'EOF'", RUN) + '\ngit commit -m "use bash" -F f',
                    'echo "$(git log -1 --format=%s)" > /tmp/s.txt',
                    self.B + "gh pr comment 5 --body 'see %sbody.md%s'" % (BT, BT),
                    self.W + "git add t.sh && git commit -m 'add %st.sh%s'" % (BT, BT),
                    self.W + "echo %sdate%s t.sh" % (BT, BT),
                    self.W + """git commit -m "don't forget" -m 'add %st.sh%s'""" % (BT, BT)):
            self.assertFalse(decides(cmd), cmd)

    def test_a_quoted_message_naming_a_program_in_backticks_passes(self):
        # a backticked word in single quotes is text, so a program's name beside it does not make the call raw
        for cmd in ("git commit -m 'ci: run %snx affected%s in parallel'" % (BT, BT),
                    "git commit -m 'docs: run %snx build%s with node 22'" % (BT, BT),
                    "gh pr create --title docs --body 'Run %spnpm nx build web%s under bash to reproduce'" % (BT, BT),
                    self.B + "gh pr comment 5 --body 'see %sbody.md%s, tested on node 22'" % (BT, BT),
                    self.B + "git commit -m 'fix %sparallel%s flag'" % (BT, BT),
                    self.B + 'git commit -m "docs: node notes $(date +%F)"', self.B + 'echo "path is $(which node)"'):
            self.assertFalse(decides(cmd), cmd)

    def test_text_that_looks_like_a_substitution_passes(self):
        # an escaped opener, an arrow before a bracket and a folder named like the head are not a run
        for cmd in (self.B + 'git commit -m "docs: run \\%snode x\\%s in CI" -F /tmp/body.md' % (BT, BT),
                    self.B + 'git commit -m "map a=>(node) result" -F /tmp/body.md',
                    self.B + 'git commit -m "feat: a <(bash) b" -F /tmp/body.md',
                    doc("cat > a/git/b.md <<'EOF'", "ran " + RUN) + '\ngit commit -m "$(git log -1)" -F a/git/b.md'):
            self.assertFalse(decides(cmd), cmd)
        self.assertTrue(decides(self.B + "echo <(node -v)"))  # control: a real process substitution

    def test_an_executor_substitution_beside_data_naming_nx_waits(self):
        # the intended widening: a data heredoc that names Nx, and a substitution that starts an executor
        self.assertTrue(decides(self.B + 'echo "node $(node -v)"'))
        self.assertTrue(decides(self.B + 'git commit -m "ran %sbash%s ok" -F /tmp/body.md' % (BT, BT)))  # a backtick pair too
        self.assertFalse(decides(doc("cat > /tmp/notes.md <<'EOF'", "ran nothing") + '\necho "node $(node -v)"'))

    def test_forms_not_seen(self):
        # known misses: the head is not the program, or the written file comes after a separator in a quoted substitution
        for tail in ("echo $(env ./t.sh)", "echo $(FOO=1 ./t.sh)", "echo $(time ./t.sh)", 'echo "$(true && ./t.sh)"',
                     "echo $(. ./t.sh)", 'echo "$(env bash t.sh)"'):
            self.assertFalse(decides(self.W + tail), tail)

    def test_a_backslash_newline_in_the_run_is_not_seen_by_a_raw_match(self):
        # a raw match reads the original text, where a backslash-newline splits `nx` in two; the scanned text joins it
        cmd = "pnpm n\\\nx build web\nV=$(node -v)"
        self.assertTrue(decides("pnpm n\\\nx build web"))  # control: without the executor substitution it waits
        self.assertFalse(decides(cmd))

    def test_reasons(self):
        self.assertEqual(nxmatch.analyse_why(self.W + "echo $(bash t.sh)")[2], "a word that runs a program: bash")
        self.assertEqual(nxmatch.analyse_why(self.W + "echo $( ./t.sh )")[2],
                         "a substitution runs a file the call writes: t.sh")
        self.assertIsNone(nxmatch.analyse_why("git commit -m 'run %snode x%s'" % (BT, BT))[2])  # control: single quotes


class ScopeCheckAfterWrite(HookCase):
    """A records-file write followed by `orch-notify scope|match --dir <the folder>`: the only route was the written-file
    link (the later piece names the folder the file went into). `orch-notify` reads there, so those two subcommands are
    data; `send` copies a file the call wrote and stays linked, and every other program naming the folder still waits."""

    # the body names a listed target after nx, so a kept body line holds the lane (a bare `nx cloud` would read free)
    A_BODY = "# Scope of the effort. Generic text only,\nkeywords: nx, cache, remote cache, nx build\nnow: the Nx Cloud remote cache"

    def setUp(self):
        super().setUp()
        self.on()
        self.env["STUB_WAIT"] = "held"

    def waits(self, cmd):
        return self.run_hook(cmd).returncode == 2

    def a(self, tail="orch-notify scope --dir /abs/records/some-effort --check; echo EXIT=$?", body=None, target="/abs/records/some-effort/SCOPE.md"):
        return doc("cat > %s <<'EOF'" % target, body or self.A_BODY) + "\n" + tail

    def test_shape_a_passes_and_names_no_route(self):
        cmd = self.a()
        self.assertFalse(self.waits(cmd))
        self.assertEqual(nxmatch.analyse_why(cmd), ([], ["cat > /abs/records/some-effort/SCOPE.md <<HD0",
                                                          "orch-notify scope --dir /abs/records/some-effort --check", "echo EXIT=$?"], None))

    def test_match_is_read_only_too(self):
        self.assertFalse(self.waits(self.a("orch-notify match --dir /abs/records/some-effort --words cache")))
        self.assertFalse(self.waits(self.a("orc-notify match --dir /abs/records/some-effort --words cache")))

    def test_the_same_shape_with_another_program_still_waits(self):
        cmd = self.a("sometool --dir /abs/records/some-effort --check")  # control: only orch-notify's reading is data
        self.assertTrue(self.waits(cmd))
        self.assertEqual(nxmatch.analyse_why(cmd)[2], "a later piece names a file or folder the call writes: some-effort")
        self.assertTrue(self.waits(self.a("orch-notify --dir /abs/records/some-effort")))  # no subcommand: not data

    def test_send_copies_the_written_file_so_it_stays_linked(self):
        cmd = self.a("orch-notify send --dir /abs/records/some-effort --token T --about /abs/records/some-effort/SCOPE.md --root /abs --to d")
        self.assertTrue(self.waits(cmd))
        self.assertEqual(nxmatch.analyse_why(cmd)[2], "a later piece names a file or folder the call writes: SCOPE.md")

    def test_a_written_script_run_afterwards_still_waits(self):
        run_body = "pnpm nx build web"
        self.assertTrue(self.waits(self.a("orch-notify scope --dir . --check; ./t.sh", run_body, "t.sh")))
        self.assertFalse(self.waits(self.a("orch-notify scope --dir . --check", run_body, "t.sh")))  # control: not run
        self.assertTrue(self.waits(self.a("orch-notify scope --dir d --check; bash d/x", run_body, "d/x")))
        self.assertTrue(self.waits(self.a("orch-notify scope --dir d --check; sometool d", run_body, "d/x")))

    def test_a_write_into_a_hooks_folder_still_waits(self):
        self.assertTrue(self.waits(self.a("orch-notify scope --dir .husky --check", "pnpm nx build web", ".husky/pre-commit")))
        self.assertEqual(nxmatch.analyse_why(self.a("orch-notify scope --dir .husky --check", "x", ".husky/pre-commit"))[2],
                         "a write to a file a tool runs by convention: .husky/pre-commit")

    def test_a_substitution_in_its_arguments_is_still_judged(self):
        self.assertTrue(self.waits(self.a("orch-notify scope --dir $(pnpm nx build web) --check")))
        self.assertFalse(self.waits(self.a("orch-notify scope --dir $(pwd) --check")))  # control: a harmless substitution


class BrokenInstall(HookCase):
    """A plugin copy without lib/ is a broken install: the hook's own failure never blocks, so the call runs and a note says why."""

    def test_missing_lib_allows_with_a_note(self):
        self.on()
        self.env["STUB_WAIT"] = "held"
        control = self.run_hook(RUN)  # control: with lib/ present the same call waits and is refused
        self.assertEqual(control.returncode, 2)
        shutil.rmtree(os.path.join(self.root, "lib"))
        res = self.run_hook(RUN)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("nxmatch", json.loads(res.stdout)["systemMessage"])
        self.assertNotIn("Traceback", res.stderr)

    def test_missing_lib_with_the_switch_off_is_silent(self):
        shutil.rmtree(os.path.join(self.root, "lib"))
        res = self.run_hook(RUN)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))


class Ignore(HookCase):
    """`nx_wait_ignore`: a call whose every nx-naming piece matches it does not wait; the lane is told not to count it."""
    IGN = "nx([.]js)? run tools:check( |$)"

    def setUp(self):
        super().setUp()
        self.on(nx_wait_ignore=self.IGN)
        self.env["STUB_WAIT"] = "held"
        # `check` is off the default list: listing it makes `run tools:check` a run that would wait, so a pass is the ignore's
        self.env["ORCH_NX_LANE_TARGETS"] = "check"

    def test_the_ignored_run_holds_without_the_ignore(self):
        def names(**extra):
            env = dict(os.environ, PATH=os.path.join(CORE, "bin") + os.pathsep + os.environ["PATH"])
            env.pop("ORCH_NX_LANE_TARGETS", None)
            env.update(extra)
            return subprocess.run([REAL_LANE, "names-nx"], input="pnpm exec nx run tools:check -- 7", capture_output=True,
                                  text=True, env=env).returncode
        self.assertEqual(names(ORCH_NX_LANE_TARGETS=self.env["ORCH_NX_LANE_TARGETS"]), 0)
        self.assertEqual(names(), 1, "control: off the list it reads free")

    def test_matcher_drops_matching_pieces_only(self):
        parts = ["pnpm exec nx run tools:check -- 7", "pnpm nx build", "ls"]
        self.assertEqual(nxmatch.drop_ignored(parts, self.IGN), ["pnpm nx build", "ls"])
        self.assertEqual(nxmatch.drop_ignored(parts, ""), parts)  # control: empty ignores nothing
        self.assertEqual(nxmatch.drop_ignored(["pnpm nx run tools:checkall"], self.IGN), ["pnpm nx run tools:checkall"])
        with self.assertRaises(ValueError):
            nxmatch.drop_ignored(parts, "nx run (")

    def test_ignored_call_does_not_wait_while_the_lane_is_held(self):
        r = self.run_hook("pnpm exec nx run tools:check -- 7")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.waited(), [])

    def test_control_without_the_setting_the_same_call_is_refused(self):
        del self.env["CLAUDE_PLUGIN_OPTION_NX_WAIT_IGNORE"]
        self.assertEqual(self.run_hook("pnpm exec nx run tools:check -- 7").returncode, 2)

    def test_one_unmatched_nx_piece_still_waits(self):
        r = self.run_hook("pnpm exec nx run tools:check && pnpm nx build web")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.run_hook("pnpm nx run tools:check; pnpm nx run tools:check 2").returncode, 0)

    def test_a_wrapper_holding_an_ignored_and_a_heavy_run_still_waits(self):
        # the ignore matches the wrapper's whole text, but the parts are judged apart
        self.assertEqual(self.run_hook("ssh host 'pnpm nx run tools:check; pnpm nx build web'").returncode, 2)
        self.assertEqual(self.run_hook("ssh host 'pnpm nx run tools:check; pnpm nx run tools:check 2'").returncode, 0)

    def test_an_ignored_run_in_a_line_with_no_cut_does_not_hide_a_heavy_one(self):
        for cmd in ('echo $(pnpm nx run tools:check ) $(pnpm nx build web)',
                    'pnpm nx build web --opt "nx run tools:check "',
                    'cat <(pnpm nx run tools:check ) <(pnpm nx build web)',
                    'pnpm nx run tools:check $(pnpm nx build web)'):
            self.assertEqual(self.run_hook(cmd).returncode, 2, cmd)
        self.assertEqual(self.run_hook('pnpm nx run tools:check -- "7" > out.txt').returncode, 0)  # control: only the ignored run

    def test_matcher_judges_the_parts_of_a_matching_line(self):
        self.assertEqual(nxmatch.drop_ignored(["echo $(pnpm nx run tools:check ) $(pnpm nx build web)"], self.IGN),
                         ["echo", "pnpm nx build web"])
        self.assertEqual(nxmatch.drop_ignored(["a\x00b nx run tools:check", "pnpm nx build"], self.IGN), ["pnpm nx build"])

    def test_a_regex_that_matches_everything_is_not_applied(self):
        for everything in ("tools:check|", ".*", "^"):
            self.on(nx_wait_ignore=everything)
            r = self.run_hook("pnpm nx build web")
            self.assertEqual(r.returncode, 2, everything)
            self.assertIn("nx_wait_ignore", r.stderr)

    def test_one_json_object_when_a_note_and_a_broken_lane_meet(self):
        self.on(nx_wait_ignore="nx run (")
        self.env["STUB_NAMES_FAIL"] = "1"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 0)
        self.assertIn("names-nx", json.loads(r.stdout)["systemMessage"])  # one object, so it parses

    def test_a_usage_error_that_is_not_the_regex_is_not_blamed_on_it(self):
        self.env["STUB_WAIT"] = "usage"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(len(self.waited()), 1)  # no retry
        self.assertNotIn("nx_wait_ignore", r.stdout + r.stderr)

    def test_ignore_beats_the_extra_match(self):
        self.on(nx_wait_extra_match="tools:check")
        self.assertEqual(self.run_hook("pnpm nx run tools:check").returncode, 0)
        self.assertEqual(self.waited(), [])

    def test_wait_is_told_to_exclude_ignored_holders(self):
        self.env["STUB_WAIT"] = "free"
        self.run_hook("pnpm nx build web")
        self.assertEqual(self.waited(), ["wait --timeout 60 --exclude-regex " + self.IGN])
        # control: unset, the lane gets no exclude
        self.log_reset()
        del self.env["CLAUDE_PLUGIN_OPTION_NX_WAIT_IGNORE"]
        self.run_hook("pnpm nx build web")
        self.assertEqual(self.waited(), ["wait --timeout 60"])

    def test_bad_regex_is_a_noop_with_a_note_never_a_block_or_traceback(self):
        self.on(nx_wait_ignore="nx run (")
        r = self.run_hook("pnpm nx run tools:check")
        self.assertEqual(r.returncode, 2)  # not ignored: the lane is held, so it waits
        self.assertIn("nx_wait_ignore", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.env["STUB_WAIT"] = "free"
        r = self.run_hook("pnpm nx run tools:check")
        self.assertEqual(r.returncode, 0)
        self.assertIn("nx_wait_ignore", json.loads(r.stdout)["systemMessage"])
        self.assertEqual([c for c in self.waited() if "--exclude-regex" in c], [])

    def test_a_regex_only_the_lane_refuses_is_retried_without_it(self):
        self.env["STUB_WAIT"] = "noexclude"
        r = self.run_hook("pnpm nx build web")
        self.assertEqual(r.returncode, 0)
        self.assertIn("nx_wait_ignore", json.loads(r.stdout)["systemMessage"])
        self.assertEqual(len(self.waited()), 2)

    def test_empty_or_blank_setting_changes_nothing(self):
        for blank in ("", "  "):
            self.on(nx_wait_ignore=blank)
            self.log_reset()
            self.assertEqual(self.run_hook("pnpm nx build web").returncode, 2)
            self.assertEqual(self.waited(), ["wait --timeout 60"])


class RefusalSecret(unittest.TestCase):
    def test_a_name_value_word_never_reaches_the_reason(self):
        reason = nxmatch.analyse_why("echo x | API_KEY=sk-123 sometool arg")[2]
        self.assertNotIn("sk-123", reason)
        self.assertNotIn("API_KEY", reason)


class RefusalText(HookCase):
    def test_misread_sentence_before_the_run_advice(self):
        self.on()
        self.env["STUB_WAIT"] = "held"
        err = self.run_hook(RUN).stderr
        self.assertTrue(err.startswith("nx wait hook: the Nx lane stayed busy for"))
        sentence = "the hook misread it: put the text in a file with the Write tool, or move the line that names Nx out of this call."
        self.assertIn(sentence, err)
        self.assertLess(err.index("4242 node"), err.index(sentence))
        self.assertLess(err.index(sentence), err.index("orch-nx-lane run --"))


class ManifestGate(HookCase):
    """The manifest's own command and args, run as Claude Code runs them: the gate starts python only when the
    option is true."""

    def manifest_argv(self, nx_dir=None):
        with open(os.path.join(nx_dir or NX, "hooks", "hooks.json"), encoding="utf-8") as fh:
            hook = json.load(fh)["hooks"]["PreToolUse"][0]["hooks"][0]
        return [a.replace("${CLAUDE_PLUGIN_ROOT}", self.root) for a in [hook["command"]] + hook["args"]]

    def run_manifest(self, option):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_OPTION_")}
        env.update({"CLAUDE_PLUGIN_ROOT": self.root, "STUB_LOG": self.log, "REAL_LANE": REAL_LANE,
                    "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cfg"), "STUB_WAIT": "held"})
        if option is not None:
            env["CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED"] = option
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": RUN, "run_in_background": False}}
        return subprocess.run(self.manifest_argv(), input=json.dumps(payload), capture_output=True, text=True,
                              env=env, timeout=60)

    def test_manifest_command_skips_python_when_option_unset(self):
        res = self.run_manifest(None)
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        self.assertEqual(self.calls(), [])

    def test_manifest_command_runs_when_true(self):
        for value in ("true", "True", "TRUE", " true ", "\ttrue\n"):
            self.log_reset()
            res = self.run_manifest(value)
            self.assertEqual(res.returncode, 2, repr(value))
            self.assertTrue(self.waited(), repr(value))

    def test_manifest_command_skips_python_for_other_values(self):
        for value in ("false", "", "yes", "1", "untrue"):
            self.log_reset()
            self.assertEqual(self.run_manifest(value).returncode, 0, repr(value))
            self.assertEqual(self.calls(), [], repr(value))

    def default_problem(self, cfg):
        """The pre-check is correct only while the option's default is false (an unset option exports nothing)."""
        if cfg["nx_wait_enabled"]["default"] is not False:
            return "the gate treats an unset nx_wait_enabled as off, so its manifest default must stay false"
        return None

    def test_manifest_default_is_false(self):
        self.assertIsNone(self.default_problem(CFG))

    def test_default_guard_catches_true_default(self):
        planted = json.loads(json.dumps(CFG))
        planted["nx_wait_enabled"]["default"] = True
        self.assertIn("default must stay false", self.default_problem(planted))


if __name__ == "__main__":
    unittest.main()

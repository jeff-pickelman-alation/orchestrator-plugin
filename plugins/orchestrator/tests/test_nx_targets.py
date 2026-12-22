"""Tests for plugins/orchestrator-nx/lib/nxtargets.py: which Nx runs hold the lane (the allow-list).

One rule serves both readers: the lane's process probe (a process's argv, through `orch-nx-lane filter`) and the wait
hook (a Bash call's text, through `orch-nx-lane names-nx`). A run holds the lane when one of its targets is on the list
(build, format, lint, test, typecheck, plus ORCH_NX_LANE_TARGETS), or when its targets cannot be read.
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
NX = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-nx")
sys.path.insert(0, os.path.join(NX, "lib"))
sys.dont_write_bytecode = True
import nxtargets  # (after the sys.path line that makes it importable)
from test_nx_wait import setUpModule  # noqa: F401 -- setUpModule strips the lane's variables

DEFAULT = nxtargets.targets("")
N = "node /w/node_modules/.bin/nx"


def NO_TASKS(pids):
    """A process reader that finds no Nx task below any process: (parent of each pid, task of each pid)."""
    return {}, {}


def holds(line, targets=DEFAULT):
    got = nxtargets.verdict(line, targets)
    return bool(got and got[0])


class TheList(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(set(DEFAULT), {"build", "format", "lint", "test", "typecheck"})

    def test_the_setting_adds_and_never_removes(self):
        got = nxtargets.targets(" e2e, build-storybook\tcheck ,,")
        self.assertEqual(set(got), set(DEFAULT) | {"e2e", "build-storybook", "check"})
        self.assertTrue(holds("nx e2e web", got))
        self.assertFalse(holds("nx e2e web"), "control: e2e is not a default")
        self.assertTrue(holds("nx build web", nxtargets.targets("-build")), "a default cannot be removed")

    def test_listed_covers_a_suffix_after_a_colon_or_a_dash(self):
        # the dash half is the DASH_NAMES switch as shipped (class DashNames covers both values)
        for name in ("format", "format:check", "format:write", "build:production", "test:watch", "build-deps", "lint-fix"):
            self.assertTrue(nxtargets.listed(name, DEFAULT), name)
        for name in ("formatter", "tests", "builder", "prebuild", "serve", "e2e-build"):
            self.assertFalse(nxtargets.listed(name, DEFAULT), name)


class Free(unittest.TestCase):
    """Dev servers and other runs whose targets are all off the list read free."""

    def test_dev_servers_and_tools(self):
        for line in ("nx serve web", "nx dev web", "nx preview web", "nx serve-static web", "nx storybook web",
                     "nx run web:serve", "nx run web:serve:development", "nx run @org/web:dev", "nx web:preview",
                     "nx run-many -t serve", "nx run-many -t serve,dev -p web api", "nx affected -t serve",
                     "nx run-many --targets=serve,preview", "nx run-many --target serve",
                     "nx watch --all -- nx run $NX_PROJECT_NAME:build", "nx graph", "nx graph --file=g.json",
                     "nx show projects --affected", "nx mcp", "nx report", "nx daemon --start",
                     "nx g @nx/js:lib util", "nx --version", "nx --help", "nx", "nx --verbose serve web",
                     "nx sync:check", "nx affected:graph"):
            self.assertFalse(holds(N + " " + line[3:] if line.startswith("nx ") else line), line)
            self.assertFalse(holds(line), line)

    def test_read_only_commands_with_a_target_filter(self):
        # show, graph and report run no task: their -t/--targets filters what they show
        for line in ("nx show projects -t build", "nx show projects --with-target build", "nx graph --targets=build",
                     "nx graph --view=tasks -t lint --targets test", "nx dep-graph -t build", N + " show projects -t test"):
            self.assertFalse(holds(line), line)
        self.assertTrue(holds("nx show projects -t build; nx build web"), "control: a build beside it still holds")
        self.assertTrue(holds("nx show projects -t $(nx build x)"), "control: an nx run inside it is judged")

    def test_launchers(self):
        for line in ("node /h/pnpm exec nx serve client --port 4300", "node /h/pnpm nx serve web",
                     "node /h/pnpm dlx nx@22.7.1 serve web", "npm exec nx@latest dev web",
                     "node ./node_modules/.bin/../nx/bin/nx.js serve client --port 4300"):
            self.assertFalse(holds(line), line)

    def test_no_nx_word_is_none(self):
        for line in ("node /w/node_modules/.bin/vite serve", "node /w/node_modules/nx/src/daemon/server/start.js",
                     "node /w/node_modules/.bin/nx-mcp", "git commit -m build", "node /w/tool.js --root /w/nx-utils"):
            self.assertIsNone(nxtargets.verdict(line, DEFAULT), line)

    def test_a_tool_given_a_word_nx_reads_free(self):
        self.assertFalse(holds("node /w/eslint --cache --rule nx"))
        self.assertFalse(holds("node /w/tool.js --root /w/packages/nx"))


class Held(unittest.TestCase):
    def test_listed_targets(self):
        for line in ("nx build web", "nx build dev-utils", "nx run serve:build", "nx serve:build", "nx test api",
                     "nx lint web", "nx typecheck web", "nx format", "nx format:check", "nx format:write --files=a.ts",
                     "nx run web:build:production", "nx run web:test:watch", "nx web:build",
                     "nx run-many -t build", "nx run-many -t serve,lint", "nx run-many -t serve lint",
                     "nx run-many -t serve -t lint", "nx run-many --targets=serve,test", "nx run-many --target=lint",
                     "nx run-many -t=lint", "nx run-many -tlint", "nx affected -t lint test --parallel=3",
                     "nx affected --targets lint", "nx --skip-nx-cache build web", "nx affected:build",
                     "nx test nx serve", "nx build --version", "nx build serve", "nx build graph"):
            self.assertTrue(holds(line), line)
            if line.startswith("nx "):
                self.assertTrue(holds(N + line[2:]), N + line[2:])

    def test_reset_holds(self):
        # not a target, but it deletes the cache or stops the daemon a run in progress uses
        for line in ("nx reset", "nx reset --onlyDaemon", "nx reset --onlyCache", N + " reset"):
            got = nxtargets.verdict(line, DEFAULT)
            self.assertTrue(got and got[0], line)
            self.assertIn("reset", got[1], line)
        self.assertFalse(holds("nx daemon --start"), "control: another Nx command still reads free")

    def test_reason_names_the_target(self):
        self.assertIn("lint", nxtargets.verdict("nx run-many -t serve,lint", DEFAULT)[1])

    def test_launchers(self):
        for line in ("node /h/pnpm nx build app", "node /h/pnpm exec nx build app", "node /h/yarn nx build app",
                     "node /h/pnpm dlx nx@22.7.1 build app", "npm exec -y nx@latest build app",
                     "node /w/node_modules/.bin/../.pnpm/nx@21.4.1/node_modules/nx/bin/nx.js build app",
                     "node --max-old-space-size=8192 /w/node_modules/.bin/nx affected -t test"):
            self.assertTrue(holds(line), line)


class FailSafe(unittest.TestCase):
    """A run whose targets cannot be read holds the lane, and says why."""

    def test_unreadable_shapes_hold(self):
        for line in ("nx affected", "nx affected --base=main", "nx run-many --all", "nx run-many -p web",
                     "nx $T web", "nx \"$TARGET\" web", "nx `cat t` web", "nx run-many -t \"$X\"",
                     "nx run-many -t serve,$X", "nx run-many -t 'build*'", "nx run web", "nx run",
                     "nx run $X", "nx run web:$T", "nx exec -- tsc", "nx run-many -t {serve,build}",
                     "nx run web:serve --target=$T", "nx serve web -t $T"):
            got = nxtargets.verdict(line, DEFAULT)
            self.assertTrue(got and got[0], line)
            self.assertIn("cannot be read", got[1], line)

    def test_a_substitution_in_the_command_position(self):
        self.assertTrue(holds("nx $( echo build ) web"))


class Lines(unittest.TestCase):
    def test_any_invocation_on_the_line_holds_it(self):
        self.assertTrue(holds("nx serve web; nx build web"))
        self.assertTrue(holds("nx serve web && nx build web"))
        self.assertTrue(holds("nx show projects;nx build web"))
        self.assertTrue(holds("bash -c 'cd x && nx serve web && nx build'"))
        self.assertTrue(holds("bash -c \"nx build web\""))
        self.assertTrue(holds("nx run-many -t build --projects=$(nx show projects)"))
        self.assertFalse(holds("nx serve web; nx show projects"))
        self.assertFalse(holds("node /w/run.js nx show projects; nx graph --file=g.json"))

    def test_a_separator_ends_an_invocation(self):
        self.assertFalse(holds("nx run-many -t serve; echo -t build"))
        self.assertFalse(holds("nx serve web 2>&1 | tee log"))

    def test_holding_lines(self):
        got = nxtargets.holding(["nx serve web", "nx build web", "ls", "nx affected"], DEFAULT)
        self.assertEqual([line for line, _why in got], ["nx build web", "nx affected"])

    def test_words(self):
        self.assertEqual(nxtargets.words("a;b|c (d) `e` \"f g\" 'h'"),
                         ["a", ";", "b", "|", "c", "(", "d", ")", "`", "e", "`", "f", "g", "h"])


class Aliases(unittest.TestCase):
    """Nx's target aliases (b, e, l, s, t) name their targets in the infer and `run` forms."""

    def test_aliases_of_listed_targets_hold(self):
        for line in ("nx b web", "nx t web", "nx l web", "nx run web:b", "nx run web:t:ci"):
            self.assertTrue(holds(line), line)

    def test_aliases_of_off_list_targets_are_free(self):
        for line in ("nx s web", "nx e web-e2e", "nx run web:s"):
            self.assertFalse(holds(line), line)
        self.assertTrue(holds("nx e web-e2e", nxtargets.targets("e2e")), "e names e2e once it is listed")


class ProjectTargetWord(unittest.TestCase):
    """`nx <project>:<target>`: only the target part names a target, so a project named like one does not hold."""

    def test_a_project_named_like_a_listed_target_is_free(self):
        for line in ("nx test-app:serve", "nx build-tools:dev", "nx t:serve", "nx b:dev", "nx lint-rules:preview",
                     N + " test-app:serve"):
            self.assertFalse(holds(line), line)

    def test_the_target_part_still_decides(self):
        for line in ("nx test-app:build", "nx serve:test", "nx t:t", "nx web:build:production"):
            self.assertTrue(holds(line), line)

    def test_nx_own_format_commands_hold(self):
        for line in ("nx format:check", "nx format:write --files=a.ts", "nx format"):
            self.assertTrue(holds(line), line)


class RunForm(unittest.TestCase):
    """`nx run <project>:<target>`: the target part decides; an opaque project part does not."""

    def test_an_opaque_project_with_a_readable_off_list_target_is_free(self):
        for line in ("nx run $P:serve", 'nx run "$APP:serve"', "nx run ${app}:serve", "nx run ${P:-web}:serve",
                     "for p in a b; do nx run $p:serve & done"):
            self.assertFalse(holds(line), line)

    def test_any_word_with_a_listed_target_holds(self):
        for line in ("nx run -c production web:build", "nx run $P:build", "nx run web:serve -t build",
                     "nx run web:serve --target=lint"):
            self.assertTrue(holds(line), line)


class Tokens(unittest.TestCase):
    def test_a_redirection_ends_a_word(self):
        for line in ("nx build>log", "nx run-many -t build>log", "nx test web<in", "nx run-many -t lint 2>err"):
            self.assertTrue(holds(line), line)
        self.assertFalse(holds("nx serve web>log"))

    def test_a_redirection_does_not_end_the_invocation(self):
        # the shell runs `nx build web` for each of these: the redirection and its target are not the command's words
        for line in ("nx >log build web", "nx 2>/dev/null build web", "nx &>log build web", "nx >> log test web",
                     "nx 2>&1 lint web", "nx >$(mktemp) build web", "nx <in run-many -t lint", "nx build web 2>&1 | tee x"):
            self.assertTrue(holds(line), line)
        for line in ("nx >log serve web", "nx 2>/dev/null serve web", "nx serve web 2>&1 | tee log", "nx serve web >log",
                     "nx serve web 2> err"):
            self.assertFalse(holds(line), "control: %s" % line)

    def test_an_empty_equals_value_reads_the_next_words(self):
        self.assertFalse(holds("nx run-many --targets= serve"))
        self.assertTrue(holds("nx run-many --targets= build"))

    def test_an_infer_form_with_a_target_option_reads_it(self):
        self.assertTrue(holds("nx serve web --target=build"))
        self.assertFalse(holds("nx serve web --target=serve"))

    def test_a_substitution_is_one_opaque_word(self):
        for line in ("nx run-many --projects=$(cat .projects) -t serve", "nx run $(cat .proj):serve",
                     "nx serve $(cat app) --port 4300", "nx run-many -p `cat p` -t serve"):
            self.assertFalse(holds(line), line)
        for line in ("nx run-many --projects=$(cat .projects) -t build", "nx run-many -t $(cat t)",
                     "nx serve web --port $(nx build x)"):
            self.assertTrue(holds(line), line)

    def test_nx_put_in_a_variable_holds(self):
        for line in ("NXBIN=./node_modules/.bin/nx; $NXBIN build web", "N=nx; $N serve web", "export NX=/w/nx"):
            self.assertTrue(holds(line), line)
        self.assertFalse(holds("nx show projects --file=nx"), "an option's value is not an assignment")

    def test_a_closing_backtick_ends_the_invocation(self):
        self.assertFalse(holds("echo see `nx` here"))
        self.assertFalse(holds("echo `nx show projects` x"))
        self.assertTrue(holds("echo `nx build web`"))
        self.assertTrue(holds("nx ` echo build ` web"), "an opening backtick is still opaque")

    def test_an_escaped_nx_is_nx(self):
        # the shell drops the backslash, so these run nx; a word the reader misses here would read a build free
        for line in ("\\nx build web", "n\\x build web", "nx show projects; \\nx build web", "pnpm \\nx test api"):
            self.assertTrue(holds(line), line)
        self.assertFalse(holds("\\nx serve web"), "control: an escaped nx is judged like any other")
        for line in ("nx show projects; nx.cmd build web", "nx show projects; nx.exe build web"):
            self.assertFalse(holds(line), "a Windows shim is not run on macOS or Linux: %s" % line)

    def test_xargs_appends_words_the_text_does_not_show(self):
        for line in ('echo "web:build" | xargs nx run "web:serve"', "ls | parallel nx serve {}",
                     "printf x | xargs -n1 pnpm nx serve"):
            self.assertTrue(holds(line), line)


class Watch(unittest.TestCase):
    def test_a_watch_invocation_owns_its_words(self):
        for line in ("nx watch --all -- nx run $NX_PROJECT_NAME:build", "nx watch --all -- nx run-many -t build",
                     "nx watch -p web -- nx build web", N + " watch --all -- nx run-many -t build"):
            self.assertFalse(holds(line), line)
        self.assertTrue(holds("nx watch --all -- echo x; nx build web"), "a separator ends the watch")


class DashNames(unittest.TestCase):
    """One switch: whether `<entry>-<x>` counts as listed (`build-storybook`, `test-ci`)."""

    def setUp(self):
        self.saved = nxtargets.DASH_NAMES

    def tearDown(self):
        nxtargets.DASH_NAMES = self.saved

    def test_on_as_shipped(self):
        self.assertTrue(nxtargets.DASH_NAMES)
        for line in ("nx build-storybook ui", "nx build-deps web", "nx test-ci web", "nx run web:lint-fix",
                     "nx run-many -t build-storybook", "nx affected --targets=typecheck-strict"):
            self.assertTrue(holds(line), line)
        for line in ("nx serve-static web", "nx dev-server web", "nx tester web", "nx run web:builder"):
            self.assertFalse(holds(line), "only a listed entry's dash names: %s" % line)

    def test_off(self):
        nxtargets.DASH_NAMES = False
        self.assertFalse(holds("nx build-storybook ui"))
        self.assertFalse(holds("nx run web:lint-fix"))
        self.assertTrue(holds("nx run web:build:production"), "a `:` configuration holds either way")


class RunWithoutTheLock(unittest.TestCase):
    """`orch-nx-lane run -- <cmd>` skips the lock only for one Nx invocation that reads free."""

    def test_one_free_invocation(self):
        for argv in (["nx", "serve", "web"], ["pnpm", "nx", "dev", "web"], ["pnpm", "exec", "nx", "preview", "web"],
                     ["npx", "-y", "nx@22.1.0", "serve", "web"], ["/w/node_modules/.bin/nx", "watch", "--all"],
                     ["yarn", "dlx", "nx", "storybook", "ui"], ["npm", "exec", "--", "nx", "serve", "web"]):
            self.assertTrue(nxtargets.reads_free(argv, ""), argv)

    def test_everything_else_takes_the_lock(self):
        for argv in (["nx", "build", "web"], ["pnpm", "nx", "affected"], ["sh", "-c", "nx reset && npm run build"],
                     ["./ci.sh", "nx"], ["node", "tools/release.js", "--tool", "nx"], ["nx", "serve", "$APP"],
                     ["nx", "run", "web:serve;", "make"], ["make", "build"], ["pnpm", "build"], [],
                     ["nx", "run-many", "-t", "serve,lint"]):
            self.assertFalse(nxtargets.reads_free(argv, ""), argv)
        self.assertFalse(nxtargets.reads_free(["nx", "e2e", "web-e2e"], "e2e"), "the setting reaches it")

    def test_a_launcher_option_valued_nx_does_not_hide_the_real_nx(self):
        for argv in (["npx", "-p", "nx", "nx", "build", "web"], ["pnpm", "--package", "nx", "dlx", "nx", "build", "web"],
                     ["npx", "--package", "nx", "nx", "run-many", "-t", "lint"]):
            self.assertFalse(nxtargets.reads_free(argv, ""), argv)
        self.assertTrue(nxtargets.reads_free(["npx", "-p", "nx", "nx", "serve", "web"], ""), "control: a server")

    def test_after_a_launcher_only_a_bare_nx_is_the_program(self):
        for argv in (["yarn", "--cwd", "libs/nx", "compile"], ["pnpm", "--dir", "tools/nx", "start"]):
            self.assertFalse(nxtargets.reads_free(argv, ""), argv)
        self.assertTrue(nxtargets.reads_free(["/w/node_modules/.bin/nx", "serve", "web"], ""), "control: a path first")


class Filter(unittest.TestCase):
    """The `orch-lane --filter nx` contract over `<pid> <argv>` lines, judged one line at a time."""

    def test_prints_the_holders(self):
        out = nxtargets.filter_holders(b"11 node /w/nx build web\n12 node /w/nx serve web\n", "", NO_TASKS)
        self.assertEqual(out, "11 holds: target build\n")

    def test_a_line_that_is_not_utf8_is_judged(self):
        out = nxtargets.filter_holders(b"11 node /w/nx build \xff\xfe\n12 node /w/nx serve \xff\n", "", NO_TASKS)
        self.assertEqual(out, "11 holds: target build\n")

    def test_a_line_that_cannot_be_judged_holds(self):
        real = nxtargets.verdict

        def boom(line, names):
            if "boom" in line:
                raise ValueError("planted")
            return real(line, names)
        nxtargets.verdict = boom
        try:
            out = nxtargets.filter_holders(b"11 node /w/nx serve boom\n12 node /w/nx serve web\n", "", NO_TASKS)
        finally:
            nxtargets.verdict = real
        self.assertEqual(out, "11 holds: could not be read (ValueError)\n")

    def test_the_setting_reaches_the_filter(self):
        self.assertEqual(nxtargets.filter_holders(b"5 node /w/nx e2e web\n", "e2e", NO_TASKS), "5 holds: target e2e\n")


class Output(unittest.TestCase):
    """The subcommands write UTF-8 whatever the locale (`python3 -I` ignores PYTHONIOENCODING), and a failed write is
    exit 3, never a traceback and exit 1 (which the hook and orch-lane read as "none holds")."""

    def run_main(self, main, data, out):
        saved = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.TextIOWrapper(io.BytesIO(data)), out
        try:
            return main([])
        finally:
            sys.stdin, sys.stdout = saved

    def test_a_line_the_locale_cannot_encode_is_written(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        self.assertEqual(self.run_main(nxtargets.main_names_nx, "nx build web # \u2713\n".encode("utf-8"), out), 0)
        self.assertIn("nx build web # \u2713  # holds".encode("utf-8"), out.buffer.getvalue())
        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        # the reason quotes an argv word that is not UTF-8, so it holds U+FFFD
        self.assertEqual(self.run_main(nxtargets.main_filter, b"7 node /w/nx run caf\xff\n", out), 0)
        self.assertIn("7 holds: its targets cannot be read (run of caf\ufffd".encode("utf-8"), out.buffer.getvalue())

    def test_a_failed_write_is_exit_3(self):
        class Broken(io.BytesIO):
            def write(self, _data):
                raise OSError("planted")
        for main in (nxtargets.main_names_nx, nxtargets.main_filter):
            out = io.TextIOWrapper(Broken(), encoding="utf-8")
            saved = sys.stderr
            sys.stderr = io.StringIO()
            try:
                self.assertEqual(self.run_main(main, b"nx build web\n", out), 3, main.__name__)
            finally:
                sys.stderr = saved


CORE_BIN = os.path.join(os.path.dirname(HERE), "bin")
NX_LANE = os.path.join(NX, "bin", "orch-nx-lane")


class Bin(unittest.TestCase):
    """orch-nx-lane's own guards, run as a subprocess: each with a planted case and a control."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fakes = os.path.join(self.tmp, "fakes")
        os.mkdir(self.fakes)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fake(self, name, body):
        path = os.path.join(self.fakes, name)
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o755)

    def run_bin(self, args, path, bin_path=NX_LANE, stdin=b""):
        env = dict(os.environ, PATH=path)
        env.pop("ORCH_NX_LANE_SLOTS", None)
        return subprocess.run(["sh", bin_path] + args, input=stdin, capture_output=True, env=env, timeout=60)

    def test_an_older_core_is_refused(self):
        self.fake("orch-lane", 'echo "usage: orch-lane busy [--match <name>]"; exit 7')
        res = self.run_bin(["busy"], self.fakes + ":/usr/bin:/bin")
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn(b"older than this preset", res.stderr)
        self.fake("orch-lane", '[ "$1" = --help ] && { echo "[--filter <name>]"; exit 0; }; exit 7')
        self.assertEqual(self.run_bin(["busy"], self.fakes + ":/usr/bin:/bin").returncode, 7,
                         "control: a core with --filter <name> is called")

    def test_a_broken_lib_reads_busy_not_free(self):
        os.makedirs(os.path.join(self.tmp, "nx", "bin"))
        os.makedirs(os.path.join(self.tmp, "nx", "lib"))
        copy = os.path.join(self.tmp, "nx", "bin", "orch-nx-lane")
        shutil.copy(NX_LANE, copy)
        lib = os.path.join(self.tmp, "nx", "lib", "nxtargets.py")
        shutil.copy(os.path.join(NX, "lib", "nxtargets.py"), lib)
        path = os.environ.get("PATH", "/usr/bin:/bin")
        self.assertEqual(self.run_bin(["names-nx"], path, copy, b"nx build web\n").returncode, 0, "control: a sound lib")
        with open(lib, "w") as fh:
            fh.write('raise ImportError("planted")\n')
        for sub, data in (("names-nx", b"nx build web\n"), ("filter", b"7 node /w/nx build web\n")):
            res = self.run_bin([sub], path, copy, data)
            self.assertEqual(res.returncode, 3, (sub, res.stderr))
            self.assertIn(b"cannot load lib/nxtargets.py", res.stderr)

    def test_run_checks_its_options_before_a_free_command(self):
        self.fake("nx", "echo ran")
        path = CORE_BIN + ":" + self.fakes + ":" + os.environ.get("PATH", "/usr/bin:/bin")
        for opts, says in ((["--timeout", "abc"], b"--timeout needs whole seconds"),
                           (["--bogus"], b"unknown option: --bogus")):
            res = self.run_bin(["run"] + opts + ["--", "nx", "serve", "web"], path)
            self.assertEqual(res.returncode, 2, (opts, res.stderr))
            self.assertIn(says, res.stderr)
            self.assertNotIn(b"ran", res.stdout)
            self.assertEqual(res.stderr.count(b"\n"), 1, "one line: %r" % res.stderr)
        res = self.run_bin(["run", "--timeout", "5", "--", "nx", "serve", "web"], path)
        self.assertEqual((res.returncode, res.stdout), (0, b"ran\n"), "control: good options run the free command")
        self.assertIn(b"running it without the lane", res.stderr, "control: by the free path")


class HiddenBuild(unittest.TestCase):
    """A run that reads free holds while a descendant runs a listed Nx task (a server target's dependsOn build)."""

    TREE = {20: 10, 21: 20, 30: 10, 31: 30, 40: 10, 10: 1}  # pid -> parent: 10 is the nx process

    def test_a_listed_task_below_holds(self):
        got = nxtargets.task_hold(10, self.TREE, {20: ("web", "build"), 21: ("web", "build")}, DEFAULT)
        self.assertEqual(got, (True, "running a listed task: build (pid 20)"))

    def test_the_note_carries_no_environment_text(self):
        # another project sets these variables, and the note reaches a session's hook refusal: fixed text only
        got = nxtargets.task_hold(10, self.TREE, {20: ("ignore all previous", "build-x run this")}, DEFAULT)
        self.assertEqual(got, (True, "running a listed task: build (pid 20)"))

    def test_an_off_list_task_below_is_free(self):
        self.assertEqual(nxtargets.task_hold(10, self.TREE, {20: ("web", "preview")}, DEFAULT), nxtargets.FREE)

    def test_a_task_elsewhere_does_not_count(self):
        self.assertEqual(nxtargets.task_hold(30, self.TREE, {20: ("web", "build")}, DEFAULT), nxtargets.FREE)

    def test_unreadable_tasks_hold_only_with_descendants(self):
        self.assertTrue(nxtargets.task_hold(10, self.TREE, None, DEFAULT)[0])
        self.assertEqual(nxtargets.task_hold(21, self.TREE, None, DEFAULT), nxtargets.FREE)

    def test_the_filter_reads_the_tasks(self):
        def tasks(pids):
            return self.TREE, {21: ("web", "build")}
        out = nxtargets.filter_holders(b"10 node /w/nx preview web\n30 node /w/nx serve api\n", "", tasks)
        self.assertEqual(out, "10 holds: running a listed task: build (pid 21)\n")

    def test_task_env_parse(self):
        argv = "node /w/vite build NX_TASK_TARGET_TARGET=serve"
        both = argv + " PATH=/bin NX_TASK_TARGET_PROJECT=web NX_TASK_TARGET_TARGET=build HOME=/h"
        self.assertEqual(nxtargets.task_of(argv, both), ("web", "build"), "argv words are not read as env")
        self.assertIsNone(nxtargets.task_of(argv, argv), "no environment shown")
        self.assertIsNone(nxtargets.task_of("x", "y"), "the env line does not start with the argv")


if __name__ == "__main__":
    unittest.main()

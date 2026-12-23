"""Tests for the kill guard's detector (`lib/orchlib/killguard.py`) and its copy of the shell splitter (`shellsplit.py`).

The positive table holds every form of a broad kill the design lists; the negative table every shape that only names the
words or kills a recorded pid and must stay allowed. `table_misses` is the one checker both tables run through, and the
planted violations at the bottom feed it a detector that allows everything and one that refuses everything: each must fail it.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import shellsplit as paradev_shellsplit  # the paradev plugin's copy
from orchlib import killguard, shellsplit

# Commands that RUN a broad kill. Written by the Write tool: the fixtures hold the words.
POSITIVE = [
    "pkill x",
    "pkill -f x",
    "pkill -9 -f 'a b' 2>/dev/null; for b in 1 2; do echo $b; done",
    "killall Foo",
    "killall -9 -u me",
    "echo hi; pkill x",
    "true && pkill x",
    "false || killall x",
    "sleep 1 | pkill x",
    "sleep 1 & pkill x",
    "echo a\npkill x\necho b",
    "for p in a b; do pkill $p; done",
    "if true; then pkill x; fi",
    "{ pkill x; }",
    "(pkill x)",
    "f() { pkill x; }; f",
    "bash -c 'pkill x'",
    "sh -c \"echo a; killall x\"",
    "bash -lc 'bash -c \"pkill x\"'",
    "echo $(pkill x)",
    "echo `killall x`",
    "cat <(pkill x)",
    "x=$(pkill y)",
    "env pkill x",
    "env FOO=1 -i pkill x",
    "FOO=1 pkill x",
    "nohup pkill x",
    "nohup killall x &",
    "command pkill x",
    "exec pkill x",
    "time pkill x",
    "nice -n 5 pkill x",
    "sudo pkill x",
    "sudo -u root killall x",
    "timeout 5 pkill x",
    "timeout -s KILL 5 killall x",
    "/usr/bin/pkill x",
    "/usr/bin/killall x",
    "./pkill x",
    "\\pkill x",
    "'pkill' x",
    "\"killall\" x",
    "pkill x 2>/dev/null",
    "2>/dev/null pkill x",
    "xargs pkill < list",
    "echo x | xargs -n1 killall",
    "xargs -I{} pkill {}",
    "bash <<'EOF'\npkill x\nEOF",
    "eval 'pkill x'",
    "eval pkill x",
    # a call the parse cannot prove is read raw, and the text names the program
    "python3 -c 'import os; os.system(\"pkill x\")'",
    "python3 <<'EOF'\nimport os\nos.system('pkill x')\nEOF",
    "node -e 'require(\"child_process\").execSync(\"killall x\")'",
    "find . -exec pkill x \\;",
    "a=pkill; $a x",
    "$'pkill' x",
    "cat <<EOF | sh\n$(echo pkill x)\nEOF",
    "orch-inbox list; pkill x",
    "orch-questions add --file - <<EOF\n$(pkill x)\nEOF",
    "pkill 'unterminated",
    "ssh host pkill x",
    "su -c 'pkill x'",
    "watch pkill x",
    # the same broad kill by another plain route
    "kill -9 -1",
    "kill -KILL -1",
    "kill -s 9 -1",
    "kill -- -1",
    "kill 0",
    "kill -9 0",
    "kill $(pgrep -f x)",
    "kill -9 `pgrep x`",
    "kill -9 $(pgrep -f x | head -1)",
    "pgrep x | xargs kill",
    "pgrep -f x | xargs -r kill -9",
    # a statement form, a wrapper the lists do not know, a glued redirect, a body a shell reads
    "case $(uname) in Darwin) pkill -f node ;; esac",
    "case x in\n  x) pkill -f node ;;\nesac",
    "function k { pkill -f node; }; k",
    "k () { pkill -f node; }; k",
    "coproc pkill -f node",
    "sudo --user root pkill x",
    "nice --adjustment 5 pkill x",
    "exec -a nm pkill -f node",
    "busybox killall x",
    "arch -arm64 pkill x",
    "flock /tmp/l pkill x",
    "npm exec -- pkill x",
    "tmux send-keys 'pkill node' Enter",
    "tmux new -d 'pkill -f node'",
    "awk 'BEGIN{system(\"pkill -f node\")}'",
    "git -c alias.k='!pkill x' k",
    "trap 'pkill x' EXIT",
    "pkill>/dev/null -f node",
    ">out 2>&1 pkill x",
    "killall5 -9",
    "find . -exec pkill x \\;",
    "find . -name x -exec killall {} +",
    "bash -c \"$(cat <<'EOF'\npkill x\nEOF\n)\"",
    "eval \"$(cat <<'EOF'\nkillall x\nEOF\n)\"",
    "kill -9 -01",
    "kill -9 00",
    "kill -9 +0",
    "for p in $(pgrep -f node); do kill -9 $p; done",
    "PIDS=$(pgrep -f node); kill -9 $PIDS",
    "pgrep x | while read p; do kill $p; done",
    "kill -9 $(pidof node)",
    "pidof node | xargs kill",
    "kill $(lsof -ti:3000)",
    "lsof -ti:3000 | xargs kill -9",
    "ps aux | grep node | awk '{print $2}' | xargs kill -9",
    "kill $(sudo pgrep x)",
    "export P=$(pgrep x); kill $P",
    "PIDS=$(pgrep -f node | head -1); kill -9 $PIDS",
    "pgrep x | head -1 | xargs kill",
    "P=`pgrep x`; kill -9 $P",
    "P=\"$(pgrep x | head -1)\" && kill \"$P\"",
    "read P < <(pgrep x); kill $P",
    "pgrep x > /tmp/p; kill $(cat /tmp/p)",
    # a pid source whose output something in the call could carry (rule B fails) and is not discarded (rule A fails)
    "kill $PID; [ \"$(pgrep -f x | wc -l)\" = 0 ] && echo gone",
    "kill $PID; pgrep x | wc -l",
    "kill $PID; echo \"$(pgrep -f x | wc -l) left\"",
    "pgrep -f node | sudo xargs kill -9",
    "lsof -ti:3000 | sudo xargs kill -9",
    "pgrep -f node |\n  xargs kill -9",
    "pgrep x |& xargs kill",
    "echo $(pgrep -f node) | xargs kill -9",
    "echo \"$(pgrep -f node | xargs kill -9)\"",
    "echo $(pgrep x) > /tmp/p; kill $(cat /tmp/p)",
    "printf -v P %s \"$(pgrep x)\"; kill $P",
    "pgrep -f node | head -1 > /tmp/p; kill $(cat /tmp/p)",
    "for n in vite node; do pgrep -f $n; done | xargs kill -9",
    "{ pgrep -f vite; pgrep -f node; } | xargs kill -9",
    "sh -c 'pgrep -f node' | xargs kill -9",
    "bash -c 'pgrep -f node; kill $P'",
    "P=$(pgrep test); kill $P",
    "pgrep x 2>&1 | head -1 > /tmp/p; kill $(cat /tmp/p)",
    # the scanner gave up (`${X:-y}`): the text is read with no shape
    "lsof -ti:${PORT:-3000} | xargs kill -9",
    "PIDS=$(pgrep -f ${APP:-node})\nkill -9 $PIDS",
    "echo ${X:-1}; kill -s 9 -1",
    "echo ${X:-1}; kill -s TERM -s 9 0",
    "echo ${X:-1}; kill -9 -s KILL -1",
    # a script or an interpreter fed by a pipe: the text that feeds it is searched
    "cat <<'EOF' | python3 -\nimport os; os.system(\"pkill -f node\")\nEOF",
    "echo 'import os; os.system(\"pkill x\")' | python3 -",
    "echo 'pkill x' > k.sh; sh k.sh",
    # the second review's forms: a substitution beside a raw read, a pipe cut across lines, a writer's own pipeline, an assignment
    # prefix, a source after a `cd` inside `$(...)`, a discard that is not the only target, a given-up payload
    "python3 -c 'import os; os.system(\"pkill -f node\")' \"$(echo a | cat)\"",
    "cd /tmp; echo 'pkill -f node' | bash -s \"$(pwd)\"",
    "PORT=$(cat .port) pkill -f vite",
    "echo 'pkill -f node' | tee k.sh; sh k.sh",
    "cat <<'EOF' | tee k.sh\npkill -f node\nEOF\nsh k.sh",
    "echo 'pkill -f node' |\n  sh",
    "echo 'pkill -f node' |& sh",
    "pgrep -f node >/dev/null >/tmp/p; kill $(cat /tmp/p)",
    "echo 'pkill -f node' > k.sh; . k.sh",
    "echo 'pkill -f node' | dash",
    "PID=$(cd app && pgrep -f node); kill $PID",
    "kill $(sleep 1; pgrep -f node)",
    "sh -c 'lsof -ti:${PORT:-3000}' | xargs kill -9",
    "PIDS=($(pgrep x)); kill ${PIDS[@]}",
    "mapfile -t A < <(pgrep x); kill \"${A[@]}\"",
    "while read p; do kill $p; done < <(pgrep x)",
    # the same text reaches a shell or interpreter another way: a second piece with the same reason, a pipe, a file the call
    # writes and runs, an expansion the scanner gives up on, a flag cluster, a second find -exec
    "python3 -c 'print(1)'; python3 -c 'import os; os.system(\"pkill -f node\")'",
    "bash setup.sh && bash -c 'pkill -f node' _",
    "echo 'pkill -f node' | sh",
    "cat <<'EOF' | bash\npkill -f node\nEOF",
    "echo 'import os; os.system(\"pkill x\")' | python3",
    "cat > /tmp/stop.sh <<'EOF'\npkill -f node\nEOF\nbash /tmp/stop.sh",
    "echo 'pkill -f node' > k.sh; sh k.sh",
    "printf 'killall x\\n' > k.sh && chmod +x k.sh && ./k.sh",
    "PORT=${PORT:-3000}; kill -9 $(lsof -ti:$PORT)",
    "kill -9 $(pgrep -f ${APP:-node})",
    "echo ${X:-1}; kill -9 -1",
    "bash -c $'cd /x\\npkill -f node'",
    "php -r 'exec(\"pkill -f node\");'",
    "python3 -uc 'import os; os.system(\"pkill x\")'",
    "perl -le 'system(\"killall x\")'",
    "find . -name '*.pid' -exec cat {} \\; -exec pkill -f node \\;",
]

# Commands that only name the words, or stop one process by the id it recorded.
NEGATIVE = [
    "ls",
    "grep pkill file",
    "grep -r killall .",
    "rg 'pkill|killall' src",
    "echo pkill",
    "echo \"do not run killall\"",
    "printf '%s\\n' pkill",
    "git commit -m 'refuse pkill and killall'",
    "git log --grep=pkill",
    "cat > note.md <<'EOF'\npkill and killall are refused\nEOF",
    "cat >> f <<EOF\npkill x\nEOF",
    "tee f <<'EOF'\nkillall x\nEOF",
    "man pkill",
    "which killall",
    "command -v pkill",
    "type pkill",
    "pkill-guard --help",
    "./pkill.sh",
    "ls .pkill",
    "mypkill x",
    "skill x",
    "git branch kill-guard",
    "git checkout feat/kill-guard",
    "echo 'x' # pkill x",
    "kill $PID",
    "kill -9 $PID",
    "kill -0 $PID",
    "kill %1",
    "kill -TERM 4242",
    "kill -1",
    "kill -l",
    "kill -s TERM 1234",
    "kill 1234 5678",
    "pgrep -f x",
    "pgrep x | head -1",
    "pgrep x > pids; wc -l pids",
    "PID=$(pgrep -f mything); echo $PID",
    "sleep 100 & echo $! > pid",
    "bash -c 'echo pkill'",
    "echo $(echo killall)",
    "python3 -c 'print(1)'",
    "python3 script.py",
    "xargs echo < list",
    "find . -name pkill -print",
    "echo 'x' | xargs -n1 echo killall",
    # the commit and PR text idiom, calls with a raw reason whose raw text does not name the word
    "git commit -m \"$(cat <<'EOF'\nfeat: refuse pkill and killall\nEOF\n)\"",
    "gh pr create --title t --body \"$(cat <<'EOF'\nrefuses pkill\nEOF\n)\"",
    "gh pr create --body-file - <<'EOF'\nrefuses pkill\nEOF",
    "git commit -F - <<'EOF'\nrefuses killall\nEOF",
    "orch-inbox write --dir d --from s --file - <<'EOF'\nI ran no pkill\nEOF",
    "orc-inbox write --dir d --from s --file - <<'EOF'\nI ran no killall\nEOF",
    "orch-questions add --file - <<'EOF'\nthe guard refuses pkill\nEOF",
    "orc-questions add --file - <<'EOF'\nthe guard refuses killall\nEOF",
    "source .venv/bin/activate && grep -rn pkill src",
    ". ./env.sh; rg killall",
    "sh tools/install-prepush.sh && git commit -m 'refuse pkill'",
    "bash script.sh; grep pkill log",
    "grep -c pkill ${CLAUDE_PLUGIN_ROOT}/skills/x/SKILL.md",
    "for f in ${files}; do grep pkill $f; done",
    "find . -name '*.py' -exec grep -l pkill {} +",
    "pnpm test -- -t 'refuses pkill'",
    "uv run pytest -k pkill_guard",
    "python3 -c 'print(1)'; grep pkill f",
    "ssh host 'grep pkill /var/log/x'",
    "trap 'rm -f $tmp' EXIT; grep pkill f",
    "kill $!",
    "kill %2",
    "kill -9 12345",
    "pgrep -f x; kill 4242",
    # rule A: the source's own output is discarded, wherever it sits; rule B: nothing in the call could carry it
    "kill $PID; pgrep -f x >/dev/null && echo up",
    "echo ${X:-1}; kill -s -1",
    "kill $PID; pgrep -f x &>/dev/null && echo up",
    "kill $PID; echo \"a | b > c\"; pgrep -f x || echo gone",
    "kill $PID; pgrep -f x >/dev/null 2>&1 && echo up",
    "kill $PID; pgrep -f x 2>>check.err || echo gone",
    "kill $PID; ls | pgrep -f x >/dev/null && echo up",
    # a raw read searches what could feed the piece, not a commit message or an unrelated grep
    "tools/leak-check.sh && git commit -m \"$(cat <<'EOF'\nfix: refuse pkill\nEOF\n)\"",
    "./run.sh 2>&1 | tail -5; grep pkill f",
    "orch-inbox write --dir d --from s --file - <<'EOF'\nI ran no pkill\nEOF\n./run.sh",
    "HITS=$(grep -rn pkill src | wc -l)",
    "V=$(python3 -c 'print(1)'); git commit -m \"refuse pkill\"",
    "P=$(pgrep test)",
    # a recorded pid stopped, then checked: the check is a plain command, or a count nothing takes as pids
    "kill \"$PID\"; sleep 1; pgrep -f myserver || echo gone",
    "kill $PID; pgrep -f x",
    "kill $PID; ps -p $PID > /dev/null || echo gone",
    "kill $PID; lsof -ti:3000",
    "kill \"$PID\"; if pgrep -f x >/dev/null; then echo up; fi",
    "kill $P; while pgrep -f x >/dev/null; do sleep 1; done",
    "ps -p $PID; kill $PID",
    "pidof node",
    "lsof -ti:3000",
    "killall-notes.md",
    "git commit -m \"$(cat <<'EOF'\nfeat: refuse pkill\nEOF\n)\" && gh pr create --title t --body \"$(cat <<'EOF'\nrefuses pkill\nEOF\n)\"",
    "python3 tests.py && grep pkill f",
    "python3 -m unittest x; grep pkill f",
    "./run.sh && grep pkill f",
    "",
]


def table_misses(detect, positive, negative):
    """The commands the detector gets wrong: a positive it allows, a negative it refuses."""
    misses = []
    for command in positive:
        if not detect(command)[0]:
            misses.append(("allowed", command))
    for command in negative:
        if detect(command)[0]:
            misses.append(("refused", command))
    return misses


class DetectorTests(unittest.TestCase):
    def test_positive_table_is_refused(self):
        self.assertEqual(table_misses(killguard.refused, POSITIVE, []), [])

    def test_negative_table_is_allowed(self):
        self.assertEqual(table_misses(killguard.refused, [], NEGATIVE), [])

    def test_names_are_the_programs_run(self):
        self.assertEqual(killguard.refused("pkill -f x")[0], ["pkill"])
        self.assertEqual(killguard.refused("pkill a; killall b")[0], ["pkill", "killall"])
        self.assertEqual(killguard.refused("kill -9 -1")[0], ["kill (pid 0 or -1)"])

    def test_a_parsed_call_has_no_raw_reason(self):
        self.assertEqual(killguard.refused("bash -c 'pkill x'")[1], None)
        self.assertEqual(killguard.refused("echo $(pkill x)")[1], None)

    def test_an_unparsable_call_that_names_the_word_is_read_raw(self):
        names, reason = killguard.refused("pkill 'unterminated")
        self.assertEqual(names, ["pkill"])
        self.assertIn("tokeniser", reason)

    def test_an_unparsable_call_without_the_word_is_allowed(self):
        self.assertEqual(killguard.refused("kill 'unterminated"), ([], None))

    def test_not_a_string_is_allowed(self):
        for value in (None, 5, [], {}):
            self.assertEqual(killguard.refused(value), ([], None))

    def test_the_nesting_bound_reads_raw(self):
        command = "pkill x"
        for _ in range(8):
            command = "bash -c %s" % shellsplit.shlex.quote(command)
        names, reason = killguard.refused(command)
        self.assertEqual(names, ["pkill"])
        self.assertIn("nesting", reason)

    def test_the_refusal_text_says_what_to_do(self):
        text = killguard.refusal(["pkill"], None)
        for part in ("`pkill`", "harness task id", "pid you recorded", "pgrep", "pgrep -f x >/dev/null", "`! <command>`", "Write tool"):
            self.assertIn(part, text)
        self.assertIn("Matched on the call's text because: x", killguard.refusal(["pkill"], "x"))
        self.assertLess(len(text), 900)


class PatternCostTests(unittest.TestCase):
    def test_the_kill_zero_search_answers_a_crafted_text_fast(self):
        """5000 bare `-s` words: a pattern whose option group can match them two ways does not finish. Run in a child with a
        timeout, so a regression fails in seconds and does not hang the suite."""
        import subprocess
        code = ("import sys; sys.path.insert(0, %r); from orchlib import killguard; "
                "killguard.KILL_ZERO.search('kill ' + '-s -! ' * 5000 + 'x')" % os.path.join(HERE, "..", "lib"))
        try:
            done = subprocess.run([sys.executable, "-I", "-c", code], timeout=5, capture_output=True)
        except subprocess.TimeoutExpired:
            self.fail("the KILL_ZERO search took over 5 s on a crafted text")
        self.assertEqual(done.returncode, 0, done.stderr)


class PlantedViolationTests(unittest.TestCase):
    """The checker fails a detector that allows everything and one that refuses everything (a guard ships with a planted
    violation)."""

    def test_a_detector_that_allows_everything_fails_the_positive_table(self):
        self.assertEqual(len(table_misses(lambda c: ([], None), POSITIVE, [])), len(POSITIVE))

    def test_a_detector_that_refuses_everything_fails_the_negative_table(self):
        self.assertEqual(len(table_misses(lambda c: (["pkill"], None), [], NEGATIVE)), len(NEGATIVE))

    def test_a_detector_that_misses_only_substitutions_fails(self):
        def detect(command):
            return ([], None) if "$(" in command else killguard.refused(command)
        self.assertTrue(table_misses(detect, POSITIVE, []))

    def test_a_detector_that_counts_every_pid_source_fails_the_negative_table(self):
        def detect(command):
            names, reason = killguard.refused(command)
            if not names and "kill" in command and any(w in command for w in ("pgrep", "lsof", "ps ")):
                return (["kill (pids from pgrep)"], None)
            return names, reason
        self.assertTrue(table_misses(detect, [], NEGATIVE))

    def test_a_detector_without_rule_a_fails_the_negative_table(self):
        def detect(command):
            names, reason = killguard.refused(command)
            if not names and "kill $" in command and "pgrep" in command and "/dev/null" in command:
                return (["kill (pids from pgrep)"], None)
            return names, reason
        self.assertTrue(table_misses(detect, [], NEGATIVE))

    def test_a_detector_without_rule_b_fails_the_negative_table(self):
        def detect(command):
            names, reason = killguard.refused(command)
            if not names and "kill $" in command and "pgrep" in command:
                return (["kill (pids from pgrep)"], None)
            return names, reason
        self.assertTrue(table_misses(detect, [], NEGATIVE))

    def test_a_detector_that_ignores_pid_sources_fails_the_positive_table(self):
        def detect(command):
            names, reason = killguard.refused(command)
            return ([n for n in names if "pid" not in n], reason) if not reason else (names, reason)
        self.assertTrue(table_misses(detect, POSITIVE, []))

    def test_a_detector_with_no_raw_read_fails(self):
        def detect(command):
            names, reason = killguard.refused(command)
            return ([], None) if reason else (names, reason)
        self.assertTrue(table_misses(detect, POSITIVE, []))


def function_sources(path):
    """{function or class name: its AST dump without the docstring} for the top level of a module."""
    import ast
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            body = node.body[1:] if node.body and isinstance(node.body[0], ast.Expr) and isinstance(
                getattr(node.body[0], "value", None), ast.Constant) and isinstance(node.body[0].value.value, str) else node.body
            out[node.name] = ast.dump(ast.Module(body=body, type_ignores=[])) + ast.dump(node.args) if hasattr(node, "args") else ast.dump(ast.Module(body=body, type_ignores=[]))
    return out


class ShellsplitAstTests(unittest.TestCase):
    """The core's `shellsplit.py` is the paradev plugin's, function for function (docstrings aside)."""
    CORE = os.path.join(PLUGINS, "orchestrator", "lib", "orchlib", "shellsplit.py")
    ORIGINAL = os.path.join(PLUGINS, "orchestrator-paradev", "lib", "shellsplit.py")

    def test_every_function_is_the_same(self):
        mine, theirs = function_sources(self.CORE), function_sources(self.ORIGINAL)
        self.assertEqual(sorted(mine), sorted(theirs))
        self.assertGreaterEqual(len(mine), 10)
        for name in mine:
            with self.subTest(function=name):
                self.assertEqual(mine[name], theirs[name])

    def test_a_planted_change_to_one_function_fails_the_comparison(self):
        import tempfile
        with open(self.ORIGINAL, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('lex.commenters = ""', text)
        with tempfile.TemporaryDirectory() as tmp:
            planted = os.path.join(tmp, "shellsplit.py")
            with open(planted, "w", encoding="utf-8") as fh:
                fh.write(text.replace('lex.commenters = ""', 'lex.commenters = "#"', 1))
            self.assertNotEqual(function_sources(planted)["tokens"], function_sources(self.ORIGINAL)["tokens"])


class ShellsplitCopyTests(unittest.TestCase):
    """The core's `shellsplit` equals the paradev plugin's on shared cases (the plugins install separately)."""
    CASES = ["a && b", "a; b | c", "bash -c 'a && b'", "echo \"a;b\" ; c", "cat <<'E'\nbody\nE\nls", "x=$(cat <<'W'\nt\nW\n)",
             "echo $(a $(b))", "a \\\n b", "echo `a` | c", "bash -lc 'x'", "sh -c 'a' b", "# note\nls", "echo $'x'",
             "cat <<E\n$(a)\nE", "pkill 'open"]

    @staticmethod
    def outcome(fn, *args):
        try:
            return fn(*args)
        except paradev_shellsplit.Raw as why:
            return ("Raw", str(why))
        except shellsplit.Raw as why:
            return ("Raw", str(why))

    def test_the_copy_agrees(self):
        for command in self.CASES:
            with self.subTest(command=command):
                self.assertEqual(shellsplit.split(command), paradev_shellsplit.split(command))
                self.assertEqual(shellsplit.split_marked(command), paradev_shellsplit.split_marked(command))
                self.assertEqual(self.outcome(shellsplit.scan, command), self.outcome(paradev_shellsplit.scan, command))
                self.assertEqual(shellsplit.tokens(command), paradev_shellsplit.tokens(command))
                self.assertEqual(shellsplit.sub_heads(command), paradev_shellsplit.sub_heads(command))
                toks = shellsplit.tokens(command)
                if toks:
                    self.assertEqual(shellsplit.shell_payload(toks), paradev_shellsplit.shell_payload(toks))

    def test_the_constants_agree(self):
        for name in ("PLACEHOLDER", "SHELLS", "SHELL_ARG_OPTS", "SHELL_FLAGS", "BACKTICK"):
            self.assertEqual(getattr(shellsplit, name), getattr(paradev_shellsplit, name))
        for name in ("DELIM", "IDIOM_HEAD", "IDIOM_TAIL", "ASSIGN", "SUB_HEAD"):
            self.assertEqual(getattr(shellsplit, name).pattern, getattr(paradev_shellsplit, name).pattern)


if __name__ == "__main__":
    unittest.main()

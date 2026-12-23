"""Every hook script a `hooks.json` runs fails open on malformed input (CLAUDE.md, Hooks): exit 0, nothing on stderr, no
traceback, and stdout empty or exactly one JSON object.

The set comes from `test_manifests.iter_entries` (every `plugins/*/hooks/hooks.json`), so a new plugin's manifest is
seen. Two entry shapes are accepted: one that names a `.py` under `${CLAUDE_PLUGIN_ROOT}/hooks/` (run here directly with
the running python, because the gate would skip it in an unmarked session and so test nothing), and one whose args are
the gate script plus a mode word (`gate.sh block`), which names no script. Any other shape fails with a message to add a
runner. `test_manifests` owns the table that declares every entry, and `test_hook_gate` pins `gate.sh block`.

Each run is isolated: cwd an empty temp dir, no `CLAUDE_PROJECT_DIR`, an isolated HOME, config dir and plugin data dir, a
fixed session id, a minimal PATH, and `PYTHONIOENCODING=utf-8:strict`, which is what a session's UTF-8 locale gives
stdin (with no locale Python reads it with `surrogateescape`, and invalid bytes would never raise). Some hooks do work on
an empty payload (read settings files, run `ps`, write state), so the isolation is part of the guard.

Seven inputs, each in two states (unmarked; marked, with the nx hook enabled): `""`, `{not json`, `[]`, `null`, invalid
UTF-8, an object with every field wrongly typed, and a well-typed object naming paths that do not exist. The first four
only prove a catch-all wrapper exists; the other three catch a hook that handles `JSONDecodeError` and then indexes a
field. A hook that blocks does so only on a well-formed payload, so no exception is made for `nx_wait`, `close_guard` or `kill_guard`
here: their own tests cover the block.

Not caught: a failure that needs a well-formed payload of a shape not listed, state a hook reads from a real session
(the isolation removes it), a hook run under a different python, and a hook that is slow rather than wrong.
"""
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_manifests as manifests  # module import, so unittest does not collect its classes twice

ROOT = manifests.ROOT
SESSION = "hook-inputs-session"
MIN_SCRIPTS = 8
SCRIPT = re.compile(r"^\$\{CLAUDE_PLUGIN_ROOT\}/hooks/([A-Za-z0-9_]+\.py)$")
GATE_ARG = re.compile(r"^\$\{CLAUDE_PLUGIN_ROOT\}/hooks/gate\.sh$")
MODE = re.compile(r"^[a-z]+$")

INPUTS = {
    "empty": b"",
    "not-json": b"{not json",
    "list": b"[]",
    "null": b"null",
    "bad-utf8": b'\xff\xfe{"session_id": "%s"}' % SESSION.encode(),
    "wrong-types": json.dumps({"session_id": 5, "hook_event_name": [], "tool_name": {}, "tool_input": "x",
                               "tool_response": "y", "transcript_path": 7, "cwd": 3, "prompt": 1,
                               "last_assistant_message": 2, "stop_hook_active": "no", "agent_id": 9}).encode(),
    "missing-paths": json.dumps({"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                 "tool_input": {"command": "echo hi"}, "transcript_path": "/nonexistent/t.jsonl",
                                 "cwd": "/nonexistent/cwd"}).encode(),
}
STATES = ("unmarked", "marked")


def scripts_of(root):
    """([(plugin, relative script path)], [problem]) over every entry; each script once."""
    found, problems = [], []
    for plugin, event, _matcher, hook in manifests.iter_entries(root):
        args = hook.get("args") or []
        named = [a for a in args if SCRIPT.match(a)]
        if len(named) == 1 and hook.get("command") in ("python3", "sh"):
            item = (plugin, "hooks/" + SCRIPT.match(named[0]).group(1))
            if item not in found:
                found.append(item)
        elif len(args) == 2 and GATE_ARG.match(args[0]) and MODE.match(args[1]):
            continue  # a gate mode with no script (`gate.sh block`)
        else:
            problems.append("%s %s: an entry shape with no runner here (%r): add a runner to test_hook_inputs"
                            % (plugin, event, hook))
    return sorted(found), problems


def run_one(root, plugin, script, data, marked, timeout=60):
    """The completed process of one isolated run of a hook script."""
    tmp = os.path.realpath(tempfile.mkdtemp())
    try:
        cwd = os.path.join(tmp, "cwd")
        os.mkdir(cwd)
        pdata = os.path.join(tmp, "data")
        os.makedirs(os.path.join(pdata, "active"))
        if marked:
            open(os.path.join(pdata, "active", SESSION), "w").close()
        env = {"HOME": tmp, "PATH": os.pathsep.join((os.path.dirname(sys.executable), "/usr/bin", "/bin")),
               "CLAUDE_PLUGIN_ROOT": os.path.join(root, "plugins", plugin), "CLAUDE_PLUGIN_DATA": pdata,
               "CLAUDE_CONFIG_DIR": os.path.join(tmp, "cfg"), "CLAUDE_CODE_SESSION_ID": SESSION,
               "PYTHONIOENCODING": "utf-8:strict"}
        if marked:
            env["CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED"] = "true"
        try:
            return subprocess.run([sys.executable, os.path.join(root, "plugins", plugin, script)], input=data,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, timeout=timeout)
        except subprocess.TimeoutExpired:  # a hang on malformed input is a fail-open breach, named like any other
            return subprocess.CompletedProcess([], -1, b"", b"timeout after %d s" % timeout)
    finally:
        shutil.rmtree(tmp, True)


def verdict(proc):
    """None when the run failed open, else why not."""
    if proc.returncode != 0:
        return "timeout" if proc.stderr.startswith(b"timeout after") else "exit %d" % proc.returncode
    if proc.stderr:
        return "stderr: %s" % proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1][:120]
    if proc.stdout.strip():
        try:
            if not isinstance(json.loads(proc.stdout.decode("utf-8")), dict):
                return "stdout is not one JSON object"
        except ValueError:
            return "stdout is not one JSON object"
    return None


def matrix(root, found, inputs=INPUTS, states=STATES):
    """[problem] over every script x input x state, run eight at a time."""
    jobs = [(plugin, script, name, state) for plugin, script in found for name in inputs for state in states]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        runs = list(pool.map(lambda j: run_one(root, j[0], j[1], inputs[j[2]], j[3] == "marked"), jobs))
    out = []
    for (plugin, script, name, state), proc in zip(jobs, runs):
        why = verdict(proc)
        if why:
            out.append("%s/%s on %s (%s): %s" % (plugin, script, name, state, why))
    return out


class RealTreeTests(unittest.TestCase):
    def test_every_hook_script_fails_open_on_malformed_input(self):
        found, shape = scripts_of(ROOT)
        self.assertEqual([], shape)
        self.assertGreaterEqual(len(found), MIN_SCRIPTS, "too few scripts ran: the manifest glob is wrong")
        self.assertEqual([], matrix(ROOT, found))


WRAPPED = "import json, sys\ntry:\n    json.load(sys.stdin)\nexcept BaseException:\n    sys.exit(0)\n"
NO_WRAPPER = "import json, sys\njson.load(sys.stdin)\n"
# passes the first four inputs, fails on bad UTF-8 and on wrong types
JSON_ONLY = ("import json, sys\ntry:\n    data = json.loads(sys.stdin.read() or '{}')\nexcept json.JSONDecodeError:\n"
             "    sys.exit(0)\nif not isinstance(data, dict):\n    sys.exit(0)\ndata.get('tool_input', {}).get('command')\n")
# guards its field types, so only the invalid bytes (a UnicodeDecodeError) get through
TYPED_ONLY = ("import json, sys\ntry:\n    data = json.loads(sys.stdin.read() or '{}')\nexcept json.JSONDecodeError:\n"
              "    sys.exit(0)\nif not isinstance(data, dict) or not isinstance(data.get('tool_input', {}), dict):\n"
              "    sys.exit(0)\n")


def plugin_with(tmp, script_text, args=None):
    """A temp root holding one plugin whose hooks.json runs `hooks/h.py` with `script_text`."""
    hooks = os.path.join(tmp, "plugins", "planted", "hooks")
    os.makedirs(hooks)
    with open(os.path.join(hooks, "h.py"), "w") as fh:
        fh.write(script_text)
    entry = {"type": "command", "command": "python3", "args": args or ["${CLAUDE_PLUGIN_ROOT}/hooks/h.py"]}
    with open(os.path.join(hooks, "hooks.json"), "w") as fh:
        json.dump({"hooks": {"Stop": [{"hooks": [entry]}]}}, fh)
    return tmp


class PlantedTests(unittest.TestCase):
    def failures(self, script_text):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        plugin_with(tmp, script_text)
        found, shape = scripts_of(tmp)
        self.assertEqual(([("planted", "hooks/h.py")], []), (found, shape))
        return matrix(tmp, found)

    @staticmethod
    def inputs_of(problems):
        return {re.search(r" on ([a-z0-9-]+) \(", p).group(1) for p in problems}

    def test_a_wrapped_hook_passes(self):
        self.assertEqual([], self.failures(WRAPPED))

    def test_a_hook_with_no_wrapper_is_reported(self):
        self.assertTrue(self.inputs_of(self.failures(NO_WRAPPER)) >= {"empty", "not-json"})

    def test_a_hook_catching_only_json_errors_fails_the_three_added_inputs(self):
        got = self.inputs_of(self.failures(JSON_ONLY))
        self.assertTrue({"bad-utf8", "wrong-types"} <= got, got)
        self.assertFalse(got & {"empty", "not-json", "list", "null"}, got)

    def test_invalid_bytes_alone_fail_a_typed_hook(self):
        self.assertEqual({"bad-utf8"}, self.inputs_of(self.failures(TYPED_ONLY)))

    def test_a_traceback_with_exit_zero_is_reported(self):
        self.assertTrue(self.failures("import sys\nsys.stderr.write('Traceback (most recent call last):\\n')\n"))

    def test_a_hang_is_reported_with_its_script_and_input(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        plugin_with(tmp, "import time\ntime.sleep(30)\n")
        found, _ = scripts_of(tmp)
        proc = run_one(tmp, "planted", "hooks/h.py", b"", False, timeout=1)
        self.assertEqual("timeout", verdict(proc))
        self.assertEqual([("planted", "hooks/h.py")], found)

    def test_stdout_must_be_empty_or_one_json_object(self):
        self.assertEqual([], self.failures("print('{\"systemMessage\": \"x\"}')\n"))
        self.assertTrue(self.failures("print('hello')\n"))

    def test_an_unknown_entry_shape_asks_for_a_runner(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        plugin_with(tmp, WRAPPED, ["${CLAUDE_PLUGIN_ROOT}/hooks/h.sh"])
        found, shape = scripts_of(tmp)
        self.assertEqual([], found)
        self.assertEqual(1, len(shape), shape)
        self.assertIn("add a runner", shape[0])

    def test_a_gate_mode_names_no_script(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        plugin_with(tmp, WRAPPED, ["${CLAUDE_PLUGIN_ROOT}/hooks/gate.sh", "block"])
        self.assertEqual(([], []), scripts_of(tmp))


if __name__ == "__main__":
    unittest.main()

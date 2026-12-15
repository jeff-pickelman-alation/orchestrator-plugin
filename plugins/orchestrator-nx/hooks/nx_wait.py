#!/usr/bin/env python3
"""Opt-in Nx wait hook: a Bash call that holds the Nx lane waits for it to clear before it starts.

A PreToolUse hook on Bash. Reads the hook's stdin JSON. It waits, it never locks: it calls `orch-nx-lane wait`.

  switch off (the default), non-Bash call, no nx in the command   -> allow at once, the lane is never called
  nx in the command, lane clear (or clears within the wait)       -> allow
  wait ran out                                                    -> exit 2: the call is blocked, stderr names the
                                                                     holders, says `matched raw because: <reason>`
                                                                     when the whole call text was read, and says how
                                                                     to retry
  a command wrapped in `orch-nx-lane run` / `orch-lane run`       -> that part passes through (the lane serialises it)
  hook-internal error (lane tool missing, bad regex, bad stdin)   -> allow, with a `systemMessage` note

The splitting and data decisions live in this plugin's lib/nxmatch.py (found beside hooks/ under CLAUDE_PLUGIN_ROOT).
Which text holds the lane is decided by `orch-nx-lane names-nx` (one rule, lib/nxtargets.py: a run holds when one of its
targets is on the lane's list, or cannot be read); this hook only splits the
command into pieces at `&&`, `||`, `;`, `|`, `&` and newlines, drops the lane-wrapped ones, and drops text that is data:
a piece whose program is on a short list of programs whose arguments are data (`cat`, `echo`, `grep`, `git commit`...),
heredoc bodies owned by such a program, and the `$(cat <<'EOF' ... EOF)` commit-message idiom. Kept text goes to
`names-nx` with copies beside it (lib/nxmatch.py `name_lines`) that only add matches; a shell, ssh or subshell wrapper that
is the call's one kept piece is first replaced by the command it runs, judged with the payload's `cwd`. Anything that could
run Nx (an executor among the shell words, a file the call writes and then uses, or the first word of a
substitution, a write to a file a tool runs by convention, a substitution, an option that names a program, an unterminated
heredoc) makes the call match raw (the original text through `pieces`), and an exception in the passes falls back
to the same raw match. The data decisions rest on a short list, so a program off it that reads the text is waited
for. `nx_wait_extra_match` is applied to the pieces
before the data pieces are dropped. A background Bash call
is waited for when it starts, not while it runs. Platform facts this relies on (docs/platform-notes.md, § Nx wait
hook): exit 2 blocks, any other failure and a timeout let the call run, and a plugin's bin/ is NOT on a hook's PATH.

`nx_wait_ignore` (an extended regex) is the opposite of the extra match: the lines it matches, after the cut into parts,
are dropped from both tests, so a call whose every part that holds the lane matches does not wait, and the same regex goes to
`orch-nx-lane wait --exclude-regex` so a running process that matches is not a holder. A regex grep or the lane rejects
is not applied: the call waits with no ignore and a note says so.

Options: CLAUDE_PLUGIN_OPTION_NX_WAIT_ENABLED / _NX_WAIT_SECONDS / _NX_WAIT_EXTRA_MATCH / _NX_WAIT_IGNORE, set only after a user
configured them; anything unset falls back to the defaults in this plugin's manifest.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(HERE)
PREFIX = "CLAUDE_PLUGIN_OPTION_"
MARGIN = 10  # seconds kept between the wait and the hooks.json timeout, for the lane's own start-up and our output
# The installed plugin has lib/ next to hooks/ under CLAUDE_PLUGIN_ROOT; a checkout has it beside this file's folder.
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))

try:
    import nxmatch  # after the sys.path lines above, which make it importable
except Exception:  # a broken or half-copied install: main says so and allows the call; a hook's own failure never blocks
    nxmatch = None


NOTES = []  # a setting that was not applied: shown to the session when the call is allowed, in the refusal otherwise


class Note(Exception):
    """A hook-internal problem: allow the call and say why."""


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def settings():
    """(enabled, wait_seconds, extra_regex, ignore_regex, hook_timeout). Env first, the manifest default for what is unset."""
    manifest = load_json(os.path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")) or {}
    cfg = manifest.get("userConfig") or {}

    def pick(key):
        raw = os.environ.get(PREFIX + key.upper())
        if raw is not None:
            return raw
        opt = cfg.get(key)
        return opt.get("default") if isinstance(opt, dict) else None

    enabled = pick("nx_wait_enabled")
    if isinstance(enabled, str):
        enabled = {"true": True, "false": False}.get(enabled.strip().lower())
    enabled = enabled is True

    secs = pick("nx_wait_seconds")
    try:
        secs = int(float(str(secs).strip()))
    except (TypeError, ValueError, OverflowError):
        secs = None
    if secs is None or secs < 1:
        default = (cfg.get("nx_wait_seconds") or {}).get("default")
        secs = int(default) if isinstance(default, (int, float)) and default >= 1 else 60

    extra = pick("nx_wait_extra_match")
    extra = extra if isinstance(extra, str) else ""

    ignore = pick("nx_wait_ignore")
    ignore = ignore if isinstance(ignore, str) and ignore.strip() else ""

    timeout = None
    hooks = load_json(os.path.join(PLUGIN_ROOT, "hooks", "hooks.json")) or {}
    try:
        timeout = int(hooks["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"])
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    if timeout:
        secs = max(1, min(secs, timeout - MARGIN))
    return enabled, secs, extra, ignore, timeout


_LANE_ENV = []


def lane_env():
    """The environment for the lane tool: a hook's PATH has no plugin bin/, so put the core's bin/ on it."""
    if not _LANE_ENV:
        env = dict(os.environ)
        core = core_bin()
        if core:
            # no empty entry when PATH is unset: an empty entry is the working folder
            env["PATH"] = core + (os.pathsep + env["PATH"] if env.get("PATH") else "")
        _LANE_ENV.append(env)
    return _LANE_ENV[0]


def core_bin():
    """The core plugin's bin/ directory, or None. From installed_plugins.json (`orchestrator@<marketplace>`), else the
    sibling of this plugin (a marketplace loaded in place)."""
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    data = load_json(os.path.join(cfg, "plugins", "installed_plugins.json")) or {}
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    for name, entries in sorted(plugins.items()):
        if name.split("@")[0] != "orchestrator" or not isinstance(entries, list):
            continue
        for entry in entries:
            path = entry.get("installPath") if isinstance(entry, dict) else None
            if path and os.path.isfile(os.path.join(path, "bin", "orch-lane")):
                return os.path.join(path, "bin")
    sibling = os.path.join(os.path.dirname(PLUGIN_ROOT), "orchestrator", "bin")
    return sibling if os.path.isfile(os.path.join(sibling, "orch-lane")) else None




def run(argv, text=None, timeout=None):
    try:
        # errors="replace": the lane's output is data of any bytes; a strict decode would crash the hook, not fail open.
        return subprocess.run(argv, input=text, capture_output=True, text=True, errors="replace", env=lane_env(),
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Note("could not run %s: %s" % (os.path.basename(argv[0]), exc))


def relevant(lane, kept, every, extra, cwd=None, ignore=""):
    """Does the call hold the Nx lane (a listed target, or one that cannot be read)? Returns why, or "" when it does not.
    `ignore` (a regex) drops the lines it matches from both tests, after the lines are cut into the parts they hold, so
    an ignored run beside another run still waits for the other."""
    if kept:
        res = run([lane, "names-nx"], "\n".join(nxmatch.drop_ignored(nxmatch.name_lines(kept, cwd), ignore)))
        if res.returncode == 0:
            first = res.stdout.strip().splitlines()[0] if res.stdout.strip() else ""
            return first.rsplit("# holds: ", 1)[-1] if "# holds: " in first else "it runs Nx"
        if res.returncode != 1:
            raise Note("orch-nx-lane names-nx failed (exit %d): %s" % (res.returncode, res.stderr.strip()[:200]))
    if extra:
        res = run(["grep", "-Eq", "--", extra], "\n".join(nxmatch.drop_ignored(every, ignore)))
        if res.returncode == 0:
            return "it matches nx_wait_extra_match"
        if res.returncode != 1:
            raise Note("the extra match is not a valid extended regex: %s" % extra)
    return ""


def final_holders(stderr):
    """The holders named when the wait timed out (the lane prints them at the start and again at the end)."""
    lines = stderr.strip().splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if "timed out" in lines[i]:
            return "\n".join(lines[i:])
    return stderr.strip()


def raw_line(why):
    """The refusal's line naming why the call was matched raw (none when it was judged on its own text)."""
    if not why:
        return ""
    return "nx wait hook: matched raw because: %s. The whole call text was read, heredoc bodies included.\n" % why


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return 0
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return 0
    enabled, secs, extra, ignore, _timeout = settings()
    if not enabled:
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return 0
    if nxmatch is None:
        raise Note("lib/nxmatch.py cannot be imported from %s" % PLUGIN_ROOT)
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    kept, every, why = nxmatch.analyse_why(command, cwd)
    if not every:
        return 0
    lane = os.path.join(PLUGIN_ROOT, "bin", "orch-nx-lane")
    if not os.path.isfile(lane):
        raise Note("%s is missing" % lane)
    if ignore:
        try:
            nxmatch.check_ignore(ignore)
        except ValueError as exc:
            NOTES.append("nx_wait_ignore is not a valid extended regex (%s), so it was not applied" % str(exc)[:120])
            ignore = ""
    because = relevant(lane, kept, every, extra, cwd, ignore)
    if not because:
        return 0
    wait = [lane, "wait", "--timeout", str(secs)]
    res = run(wait + ["--exclude-regex", ignore] if ignore else wait)
    if res.returncode == 2 and ignore and "not a valid regular expression" in res.stderr:  # the lane's awk refused a regex grep took: the call waits with no ignore
        NOTES.append("the lane did not accept nx_wait_ignore as a regular expression, so it was not applied")
        res = run(wait)
    if res.returncode == 0:
        return 0
    if res.returncode == 124 and "held by:" not in res.stderr:
        # no probe ever found a holder: the wait ran out on a failed check, and a hook's own failure never blocks a call
        last = res.stderr.strip().splitlines()[-1][:200] if res.stderr.strip() else "no output"
        raise Note("the Nx lane check failed for the whole wait (%s)" % last)
    if res.returncode == 124:
        sys.stderr.write(
            "nx wait hook: the Nx lane stayed busy for %ds, so this Bash call was not started (it holds the lane: %s).\n"
            "%s\n%s"
            "If this call does not run Nx and its text only mentions it, the hook misread it: put the text in a file with the "
            "Write tool, or move the line that names Nx out of this call.\n"
            "Retry it through the lane, which queues behind the holder: `orch-nx-lane run -- <your command>`. "
            "To see who holds the lane: `orch-nx-lane busy`; if a holder is not really using it, "
            "`orch-nx-lane busy --exclude <substring of its argv>`.\n" % (secs, because, final_holders(res.stderr), raw_line(why))
        )
        for note in NOTES:
            sys.stderr.write("nx wait hook: %s.\n" % note)
        return 2
    raise Note("orch-nx-lane wait failed (exit %d): %s" % (res.returncode, res.stderr.strip()[:200]))


if __name__ == "__main__":
    message = None
    try:
        code = main()
    except Note as note:
        message = "%s; the Bash call was allowed without waiting" % note
        code = 0
    except Exception as exc:  # a broken helper must not wedge every Bash call
        message = "internal error (%s: %s); the Bash call was allowed" % (type(exc).__name__, exc)
        code = 0
    if not code:  # one JSON object on stdout: a second one would make the whole output unreadable
        parts = ([message] if message else []) + NOTES
        if parts:
            json.dump({"systemMessage": "nx wait hook: %s." % "; ".join(parts)}, sys.stdout)
    sys.exit(0 if code is None else code)

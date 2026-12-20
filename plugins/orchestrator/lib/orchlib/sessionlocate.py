"""Which terminal runs a Claude Code session now: the positive identification `orch-roster locate` prints.

Two records answer together. The plugin's own session state (`sessionstate`, `<data dir>/sessions/<id>.json`, written
by the session-state hook) names the backend terminal a session's Claude process runs in and that process (`pid`,
`pid_start`). Claude Code's own registry (`<config dir>/sessions/<pid>.json`) names the session that process runs now:
Claude Code rewrites its `sessionId` on `/clear` in the same process and removes the file when the process exits
(docs/platform-notes.md § Claude Code's session registry). The hook state alone is not enough: once a session is
unmarked the hook stops recording it, so its file can still name a process that has since `/clear`ed into another
session.

A session is located only when every check holds; anything else is unlocated, with the reason, and never a guess:
1. its state names a terminal, a pid and that pid's start;
2. that process is alive with that start (`procs.proc_state`; a `ps` that cannot be trusted is not "alive");
3. the registry file for that pid parses, names that pid and this session, and a `procStart` within `START_SLACK`
   seconds of the state's start (both are `ps` lstart strings in UTC);
4. no other registry file names this session (a resume elsewhere, or a file the reader cannot vouch for).
"""
import os

from . import config, procs, sessionstate

# The hook's `pid_start` and the registry's `procStart` come from two readers of the same start; whole seconds, so a
# read across a second boundary differs by one.
START_SLACK = 2


def registry_dir(env):
    """Claude Code's session registry: `<config dir>/sessions` (not the plugin's own `<data dir>/sessions`)."""
    return os.path.join(config.config_dir(env), "sessions")


def _pid(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def locate(data_dir, registry, session, snap):
    """`("located", terminal)` when `session` is positively identified as running in `terminal` now, else
    `("unlocated", why)`. `registry` is Claude Code's registry folder (`registry_dir`); `snap` a `procs.snapshot()`."""
    state = sessionstate.load(data_dir, session) if data_dir else None
    if state is None:
        return "unlocated", "no session state for %s in the plugin data dir" % session
    terminal = state.get("terminal")
    pid = _pid(state.get("pid"))
    started = sessionstate.process_started(state)
    if not isinstance(terminal, str) or not terminal:
        return "unlocated", "its session state names no terminal"
    if pid is None or started is None:
        return "unlocated", "its session state names no process (pid and start)"
    alive = procs.proc_state(snap, pid, state.get("pid_start"))
    if alive != "alive":
        return "unlocated", ("its process %d is gone" % pid if alive == "gone"
                             else "the process list cannot be read, so process %d is not known alive" % pid)
    entry = config.load_json_object(os.path.join(registry, "%d.json" % pid))
    if entry is None:
        return "unlocated", "Claude Code's registry has no readable entry for process %d" % pid
    if _pid(entry.get("pid")) != pid:
        return "unlocated", "the registry entry for process %d names another pid" % pid
    if entry.get("sessionId") != session:
        return "unlocated", "process %d runs another session now (a /clear, or a different session)" % pid
    reg_start = sessionstate.lstart_seconds(entry.get("procStart"))
    if reg_start is None or abs(reg_start - started) > START_SLACK:
        return "unlocated", "the registry's start for process %d is not the session state's" % pid
    try:
        names = os.listdir(registry)
    except OSError as exc:
        return "unlocated", "Claude Code's registry cannot be listed (%s)" % exc.__class__.__name__
    for name in sorted(names):
        if not name.endswith(".json") or name == "%d.json" % pid:
            continue
        other = config.load_json_object(os.path.join(registry, name))
        if other is not None and other.get("sessionId") == session:
            return "unlocated", "another registry entry (%s) names the session too" % name
    return "located", terminal

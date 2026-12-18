"""The close guard hook's decision and its would-refuse log (`hooks/close_guard.py` reads, prints and exits).

A PreToolUse hook on Bash. For a call that runs a raw destructive `superset`/`paradev` verb (`closeverbs.destructive`) in a
guarded session (`guardsession.is_guarded`: a records folder names the session), by mode:

  close_guard_mode `log` (the default)  exit 0; one line appended to `$CLAUDE_PLUGIN_DATA/close-guard/would-refuse.log`
  close_guard_mode `refuse`             exit 2 with one stderr paragraph: what was refused, the `orch-close` form when the
                                        words parse (else a fixed sentence per pair: `no_form_sentences`),
                                        `partner: ! <raw command>`, the text-only advice, the resumed-session line

A later release flips only the default, once the logged raw closes fall below about 10 a day (a week of log-only data first). The log line holds the time, the session id, the verb pair and its `orch-close` form (literal ids only), and the
reason a raw read was used; never any other part of the command. The hook never reads the transcript: a refused close is
approved by the partner typing `! <the printed command>` (a `!` command never reaches PreToolUse) or by using the app.

Not covered (the partner is the only way round, and nothing here claims more): a close inside a program the call runs that
is not a shell and whose text does not name the verb (a script file, `make`, a binary, an interpreter that builds the verb
at run time); the host service's HTTP endpoint and any future Paradev tool that closes; a `!` command typed at the prompt; a
program word the word test cannot see (`super''set`, a glob); tools other than Bash and Monitor that run a shell command
(a `Bash`-matcher hook runs for Monitor too); keystroke closes (`terminals send --keys ctrl+c`); sessions no records folder
names. Not guarded: a session between its start or `/clear`
and its first `orch-boot`; an address written with no `session:`; a predecessor whose successor has since booted with a new token;
the session that closed an effort once it is reopened; a records folder outside the policy's `records-root`; a session that
boots onto a `closed` address and finishes the archives off it; **a predecessor session unmarked at `reseating`**, which the
hook-scope gate (`hooks/gate.sh`) no longer runs the hook for (it is being closed, and the hook only logs by default);
a session that ran `orch-unmark` (it asks before it runs, so the person saw the hook go off).
Docs: docs/platform-notes.md § Close guard hook.

Every failure of the hook's own (a missing core, a finder that cannot answer, a detector exception, an unwritable log) is
a `systemMessage` note and exit 0: it never blocks or breaks the session. Only the refusing mode exits 2, and only as the
documented function.
"""
import datetime
import json
import os

import closeverbs
import guardsession
import privatefs
import workspacemark

MODE_VAR = "CLAUDE_PLUGIN_OPTION_CLOSE_GUARD_MODE"
LOG_DIR = "close-guard"
LOG_NAME = "would-refuse.log"
SAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-")
ADVICE = ("If this call only mentions the command as text (a note, a commit message, a file it writes), write the text with "
          "the Write tool instead of putting it on a Bash command line. A session the records still name (a closed effort's, "
          "a predecessor's) is refused too, also after a `--resume` for other work: the partner types `! <command>` in the "
          "pane, or uses another terminal or the app.")
MAX_RAW = 400


class Outcome(object):
    """What the hook does: exit `code`, write `stderr` (the refusal), and show `message` to the session."""

    def __init__(self, code=0, stderr="", message=None):
        self.code, self.stderr, self.message = code, stderr, message


def mode(env, plugin_root):
    """`refuse` or `log`. The env option (set after a user configured it), else the manifest default, else `log`;
    anything that is not `refuse` reads as `log`, so a typo never starts refusing."""
    value = env.get(MODE_VAR)
    if value is None:
        try:
            with open(os.path.join(plugin_root, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
                value = json.load(fh)["userConfig"]["close_guard_mode"]["default"]
        except (OSError, ValueError, KeyError, TypeError):
            value = "log"
    return "refuse" if isinstance(value, str) and value.strip().lower() == "refuse" else "log"


def data_dir(env):
    """The plugin data dir, else (the variable unset) a per-user folder under `$TMPDIR`, so another local user's planted
    folder or link at a fixed path is never written through."""
    base = env.get("CLAUDE_PLUGIN_DATA")
    if base:
        return base
    fallback = os.path.join(env.get("TMPDIR") or "/tmp", "orchestrator-paradev-close-guard-%d" % os.getuid())
    if not privatefs.safe_dir(fallback):
        raise OSError("%s is a link or another user's folder; not written through" % fallback)
    return fallback


def log_path(env):
    return os.path.join(data_dir(env), LOG_DIR, LOG_NAME)


def clean(value):
    """`value` if it is made of id characters only, else `?`: a session id is the only payload text that reaches the log."""
    return value if isinstance(value, str) and 0 < len(value) <= 80 and set(value) <= SAFE else "?"


def log_line(now, session, pairs, reason):
    """One tab-separated line: time, session, the pairs, their forms, the raw reason or `-`. Only parsed words and fixed text."""
    forms = [p.form for p in pairs if p.form]
    return "\t".join((now.strftime("%Y-%m-%dT%H:%M:%SZ"), "session=" + clean(session),
                      "pair=" + ", ".join(closeverbs.pair_name(p) for p in pairs),
                      "form=" + ("; ".join(forms) if forms else "-"), "raw=" + (reason or "-")))


def append_log(env, line):
    """Append `line` (a single `O_APPEND` write, so concurrent calls never interleave). The dir is 0700, the file 0600."""
    folder = os.path.join(data_dir(env), LOG_DIR)
    privatefs.make_dirs(folder)
    fd = privatefs.open_append(os.path.join(folder, LOG_NAME))
    try:
        os.write(fd, (line + "\n").encode("utf-8"))
    finally:
        os.close(fd)


# The sentence a pair with no `orch-close` form gets in place of the plain "nothing in orch-close does it". Fixed text only:
# it reaches the session as the refusal.
NO_FORM = {
    "workspaces delete": ("`workspaces delete` removes the worktree folder with any uncommitted changes, and the workspace "
                          "cannot be restored: a delete is the partner's decision, never a step you add. `orch-close "
                          "--archive <id>` is the checked way to put a workspace away; it keeps the folder, so it is a "
                          "different action, not the same one checked."),
}
READ_RAW = ("`orch-close` does `%s`, but the call's text was read raw, so no form could be offered: write the call so "
            "its words parse (no wrapper) to get one.")


def no_form_sentences(pairs):
    """One sentence for each pair (once) that has no `orch-close` form: a pair `orch-close` does (`closeverbs.FORMED`)
    gets here only when read raw; any other is the partner's, with its own sentence in NO_FORM when it has one."""
    sentences, seen = [], set()
    for pair in pairs:
        name = closeverbs.pair_name(pair)
        if pair.form or name in seen:
            continue
        seen.add(name)
        if (pair.group, pair.verb) in closeverbs.FORMED:
            sentences.append(READ_RAW % name)
        else:
            sentences.append(NO_FORM.get(name, "Nothing in `orch-close` does `%s`: it is the partner's." % name))
    return sentences


def refusal(command, pairs, reason):
    """The stderr paragraph of a refusal."""
    names = ", ".join("`%s`" % closeverbs.pair_name(p) for p in pairs)
    forms = [p.form for p in pairs if p.form]
    text = ("close guard: this Bash call runs a raw destructive verb (%s) in a session an orchestrator records folder names, so it "
            "was not started." % names)
    if reason:
        text += " (Matched raw because: %s. The whole call text was read.)" % reason
    if forms:
        text += " Use `orch-close`, which checks the id against the roster and the live listing: %s." % "; ".join(forms)
    for sentence in no_form_sentences(pairs):
        text += " " + sentence
    shown = command if len(command) <= MAX_RAW else command[:MAX_RAW] + " ..."
    return "%s\npartner: ! %s\n%s\n" % (text, shown, ADVICE)


def skipped_note(skipped):
    shown = "; ".join(line[len("skipped "):] for line in skipped[:3])
    more = " (and %d more)" % (len(skipped) - 3) if len(skipped) > 3 else ""
    return ("close guard: no records folder names this session, but the scan skipped %d folder(s) it could not read: %s%s"
            % (len(skipped), shown, more))


def run(stdin_text, env, plugin_root, now=None):
    """Decide one hook call. Raises on an internal error: the hook script turns that into a note and exit 0."""
    try:
        payload = json.loads(stdin_text or "{}")
    except ValueError:
        return Outcome(message="close guard: could not read the hook input, so the call was allowed")
    if not isinstance(payload, dict):
        return Outcome(message="close guard: could not read the hook input, so the call was allowed")
    if payload.get("tool_name") != "Bash":
        return Outcome()
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return Outcome()
    pairs, reason = closeverbs.destructive(command)
    if not pairs:
        return Outcome()
    session = payload.get("session_id")
    if not isinstance(session, str) or not session:
        return Outcome()
    core = workspacemark.core_bin(plugin_root, env, marker="orch-inbox")
    if core is None:
        return Outcome(message="close guard: the orchestrator plugin was not found, so it could not tell whether this session "
                               "is guarded and allowed the call")
    guard = guardsession.is_guarded(session, core, env)
    if guard.note:
        return Outcome(message="close guard: %s; the call was allowed" % guard.note)
    if not guard.guarded:
        return Outcome(message=skipped_note(guard.skipped) if guard.skipped else None)
    if mode(env, plugin_root) == "refuse":
        return Outcome(2, refusal(command, pairs, reason))
    try:
        append_log(env, log_line(now or datetime.datetime.now(datetime.timezone.utc), session, pairs, reason))
    except OSError as exc:
        return Outcome(message="close guard: could not write the would-refuse log (%s); the call was allowed" % exc)
    return Outcome()

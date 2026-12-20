"""The launcher's model check and the launch budget, shared by `orch-reseat` and `orch-seat-reseat`.

`run` here differs from `paradevws.run` on purpose: a timed-out call returns exit 124 instead of raising, so the model
check can tell "the call timed out, so a session may have started" from "the call could not start". The caller's
`Stop` is `paradevws.Stop`, so both commands map its code to their own exit.
"""
import json
import os
import re
import subprocess

from paradevws import Stop

EXIT_BAD = 2
BANNER = "Claude Code v[0-9]"
BANNER_ALLOWANCE = 30
BUDGET_SECONDS = 570
SENTINEL_MODEL = "__orch_probe_invalid__"
PROBE_PROMPT = "Reply with the one word probe and do nothing else."
CHECKED_AGENT = "claude"
REJECTION = re.compile(r'Unsupported model "(?P<model>[^"]*)" for [^.\n]*\. Choose one of: (?P<names>[^\n]*)')
VERSION_TAILS = (re.compile(r"\[[^\]]*\]$"), re.compile(r":\d+$"), re.compile(r"-v\d+$"), re.compile(r"-\d{8}$"))
# The first launcher version that takes any --model and starts a session with it (CLI 2.0.20, read in `agents create -h`
# and `agents list --local --json`, 2026-12-18): from it on, the sentinel probe would launch a real session.
VALIDATES_BELOW = (2, 0, 20)
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
# The banner's logo glyphs before the model line's text. `_` is kept: an unrecognised name is shown as given.
LOGO = re.compile(r"^[^A-Za-z0-9_~/\[]+")
# The ` with <level> effort` tail Claude Code draws on the model row when a level is set (cc model-config, "Check the
# effort level you set"): anchored at the end, so a name holding "with" mid-way is not read as a level.
EFFORT = re.compile(r"\s+with\s+(\S+)\s+effort$")
# The levels `claude --effort` takes for a seat (cc cli-reference, `--effort`). Its sixth, `ultracode`, is refused on
# purpose: it also turns on dynamic workflows (multi-agent orchestration), which is not a reasoning level.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
# Claude Code's notice for a --model it does not know (2.1.352), matched on any quoted name: between the banner and the
# first prompt row it can only name the model this launch passed, however Claude Code rewrote its case or tail.
NOTICE = re.compile(r'Model "[^"]*" isn\'t recognized')
CANNOT = ("cannot check the model: %s. Nothing was written. Only when this says the list or the launcher's version "
          "could not be read, and only with a name you know the launcher takes, pass --no-model-check")


def run(cmd, timeout=None, failed=EXIT_BAD, stands=None, env=None):
    """Run `cmd` (in `env` when given, else this process's environment). A command that can't start stops with
    `failed`, and `stands` (a sentence or None) is appended to the message: once something is written or launched, that
    is the caller's state line, never bad input. A timeout returns exit 124 with the limit on stderr."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except OSError as exc:
        raise Stop(failed, "could not run %s: %s.%s" % (cmd[0], exc, " " + stands if stands else ""))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timed out after %ss" % timeout)


def budget(parts, cap=BUDGET_SECONDS):
    """Refuse (Stop 2) when the waits in `parts`, [(label or None, seconds)], sum past `cap`: a shell call is limited to
    600 s, and the calls between the waits ride on top."""
    total = sum(seconds for _, seconds in parts)
    if total > cap:
        shown = " + ".join(("%s %d" % (label, seconds)) if label else "%d" % seconds for label, seconds in parts)
        raise Stop(EXIT_BAD, "the timeouts sum to %d s (%s), over the %d s cap: a shell call is limited to 600 s, and "
                             "the gate's and the poll's own calls ride on top. Lower them. Nothing was written"
                   % (total, shown, cap))


def check_effort(agent, effort):
    """Refuse (Stop 2) an --effort the launch would not take: empty, or for --agent claude a word outside
    EFFORT_LEVELS. None (omitted) passes no flag; another agent's value passes through unchecked."""
    if effort is None:
        return
    if not effort.strip():
        raise Stop(EXIT_BAD, "--effort must be non-empty")
    if agent != CHECKED_AGENT:
        return
    if effort == "ultracode":
        raise Stop(EXIT_BAD, "--effort ultracode is refused: it also turns on dynamic workflows (multi-agent "
                             "orchestration), not only a reasoning level. Choose one of %s. Nothing was written"
                   % ", ".join(EFFORT_LEVELS))
    if effort not in EFFORT_LEVELS:
        raise Stop(EXIT_BAD, "--effort %r is not a level Claude Code takes: choose one of %s. Nothing was written"
                   % (effort, ", ".join(EFFORT_LEVELS)))


def effort_args(effort):
    """The launch's `--effort <effort>` arguments, or none when effort is None (omitted: no flag passed)."""
    return [] if effort is None else ["--effort", effort]


def plain_candidate(part):
    """The last dotted part of a prefixed id with a trailing date, revision or bracketed suffix taken off."""
    while True:
        stripped = part
        for tail in VERSION_TAILS:
            stripped = tail.sub("", stripped)
        if stripped == part:
            return part
        part = stripped


def refuse_prefixed(model):
    """Layer 1 of the model check: no launcher call. `<prefix>.<vendor>.<name>` is never a launcher name."""
    parts = model.split(".")
    if len(parts) >= 3:
        plain = plain_candidate(parts[-1])
        raise Stop(EXIT_BAD, "--model %r is a provider-prefixed id, and the launcher takes the plain model name%s. "
                             "Nothing was written" % (model, "; did you mean `%s`?" % plain if plain else ""))


def hint_for(model, names):
    """The longest listed name the id equals or starts with (then the end or a non-alphanumeric), or None. An alias
    (a name with no digit) is only ever hinted when the id IS the alias."""
    best = None
    for name in names:
        if model == name or (model.startswith(name) and not model[len(name)].isalnum()
                             and any(ch.isdigit() for ch in name)):
            if best is None or len(name) > len(best):
                best = name
    return best


def check_command(launch):
    """The launch command with only --model and --prompt replaced: the same flags, host and output mode."""
    cmd = list(launch)
    cmd[cmd.index("--model") + 1] = SENTINEL_MODEL
    cmd[cmd.index("--prompt") + 1] = PROBE_PROMPT
    return cmd


def version_command(launch):
    """The launch command's own launcher (everything before `agents`) with `--version`: the same binary the probe and
    the launch reach."""
    return launch[:launch.index("agents")] + ["--version"]


def launcher_version(launch, timeout):
    """The launcher's version as (major, minor, patch) and its text, or (None, why it could not be read). One
    `--version` call: it launches nothing."""
    cmd = version_command(launch)
    try:
        proc = run(cmd, timeout=timeout)
    except Stop as stop:
        return None, str(stop)
    found = VERSION.search(proc.stdout or "") if proc.returncode == 0 else None
    if not found:
        return None, "`%s --version` exited %d with no version" % (os.path.basename(cmd[-2]), proc.returncode)
    return tuple(int(part) for part in found.groups()), found.group(0)


def check_line(state, detail):
    """The verdict line for a check that let the run go on: `accepted`, or `deferred` to the banner read-back."""
    if state == "deferred":
        return "model check: not run (%s); the banner read-back checks it" % detail
    return "model check: accepted"


def model_check(agent, model, launch, workspace, call_timeout, close=None):
    """Ask the launcher which models it accepts. Returns ("accepted", None), ("rejected", message), ("cannot", reason)
    or ("deferred", reason). A probe that started a session is `deferred` once that session is closed, and raises Stop
    when it could not be (or there is no `close`). `close(terminal id)` ends such a
    session (None: closed, else why not): the id comes from this run's own `agents create` output, so it is closed here,
    never printed as a raw command; with no `close` it is reported to the partner.

    The probe runs only on a launcher whose version is below VALIDATES_BELOW. A newer one is never probed (the probe
    would start a session): the state is `deferred`, and the caller checks the model in the successor's banner instead
    (`readback_model`). A version that cannot be read is `cannot`: nothing is launched on a launcher that cannot say
    what it is."""
    if agent != CHECKED_AGENT:
        return "cannot", "only --agent %s can be checked (got %r)" % (CHECKED_AGENT, agent)
    version, text = launcher_version(launch, call_timeout)
    if version is None:
        return "cannot", "the launcher's version could not be read (%s)" % text
    if version >= VALIDATES_BELOW:
        return "deferred", "launcher does not validate models: CLI %s" % text
    cmd = check_command(launch)
    try:
        proc = run(cmd, timeout=call_timeout)
    except Stop as stop:
        return "cannot", str(stop)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    started = None
    try:
        data = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except ValueError:
        data = {}
    if isinstance(data, dict):
        started = data.get("sessionId") or data.get("terminalId")
    if proc.returncode == 0 or started:
        # The launcher took the sentinel, so it validates nothing whatever its version says. Once the probe's own
        # session is closed this is the same case as a launcher at VALIDATES_BELOW or later: the banner read-back
        # checks the model. A session it could not close (or one with no id) stops the run for the partner.
        why = close(started) if started and close is not None else "no close was possible"
        if why is None:
            return "deferred", ("the launcher took the invalid sentinel model, so it does not validate models (CLI %s); "
                                "the probe's session %s was closed" % (text, started))
        outcome = ("could not close it (%s): report it to your partner" % why if started and close is not None else
                   "report it to your partner%s" % (" (session %s)" % started if started else ""))
        raise Stop(EXIT_BAD, "the model check started a session%s (the launcher took the invalid sentinel model, so "
                             "this launcher does not validate models); %s. Nothing was written" % (
                                 " %s" % started if started else "", outcome))
    if proc.returncode == 124:
        return "cannot", ("the check call %s, so a session may have started: look with `superset terminals list "
                          "--workspace %s --local` and report any you did not start to your partner" % (
                              proc.stderr.strip() or "timed out", workspace))
    found = REJECTION.search(out)
    if not found or found.group("model") != SENTINEL_MODEL:
        reason = "the launcher's answer (exit %d) carried no accepted-model list I can read" % proc.returncode
        if "--effort" in cmd:
            # CANNOT's way on is --no-model-check, which would carry a flag this launcher refused into the real
            # launch, past the point where nothing is written yet.
            reason += ("; the check passed --effort %s, which this launcher may not take: run again without --effort "
                       "before --no-model-check" % cmd[cmd.index("--effort") + 1])
        return "cannot", reason
    text = found.group("names").strip()
    if text.endswith("."):
        text = text[:-1]
    names = [name.strip() for name in text.split(", ")]
    if not text or not all(names):
        return "cannot", "the launcher's accepted-model list is empty or malformed"
    if model in names:
        return "accepted", None
    hint = hint_for(model, names)
    return "rejected", "the launcher does not accept %r. Accepted: %s. Nothing was written%s" % (
        model, ", ".join(names), "; did you mean `%s`?" % hint if hint else "")



def banner_row(lines):
    """The index of the banner's version row (`Claude Code v<n>`), or None."""
    for i, line in enumerate(lines):
        if re.search(BANNER, line):
            return i
    return None


def unlogo(line):
    """A banner row with the logo glyphs before its text taken off."""
    return LOGO.sub("", line).strip()


def model_part(lines):
    """The row under the banner's version row up to its ` · <plan>` tail, logo glyphs taken off, or None until that row
    has the shape Claude Code draws (`<name> · <plan>`): a row of another shape (a narrow pane's layout, a notice) is
    not read as a model."""
    i = banner_row(lines)
    if i is None or i + 1 >= len(lines):
        return None
    row = unlogo(lines[i + 1])
    if " · " not in row:
        return None
    return row.split(" · ")[0].strip()


def banner_model(lines):
    """The model name on the banner's model row (`model_part`) with a ` with <x> effort` tail taken off, or None."""
    part = model_part(lines)
    if part is None:
        return None
    return EFFORT.sub("", part) or None


def banner_effort(lines):
    """The level in the model row's ` with <x> effort` tail, or None (no tail, or the row not drawn yet)."""
    part = model_part(lines)
    found = EFFORT.search(part) if part is not None else None
    return found.group(1) if found else None


def effort_readback(effort, lines):
    """The `effort read-back:` line for the level passed, or None while the banner's model row is unread. It is only
    ever printed: the tail was seen missing on Sonnet and Haiku at their default level (docs/platform-notes.md), so a
    row without it proves nothing about the session's level."""
    if model_part(lines) is None:
        return None
    shown = banner_effort(lines)
    if shown == effort:
        return "effort read-back: ok (the banner shows %s)" % shown
    if shown is None:
        return ("effort read-back: not shown (the banner's model row has no `with <level> effort` tail): --effort %s "
                "is unconfirmed" % effort)
    return "effort read-back: the banner shows %s, not --effort %s: check the session's level" % (shown, effort)


def readback_model(model, lines):
    """Judge --model on a fresh session's screen. Returns (None, None) while the banner's model row is unread, else
    ("unrecognised", why), ("ok", the name shown) or ("unnamed", the name shown).

    Claude Code shows a model it recognises by its display name (`opus`, `claude-opus-5-5` and `default` all as
    `Opus 5.5`) and one it does not as given, with an `isn't recognized` notice between the banner and the prompt
    (Claude Code 2.1.352 through CLI 2.0.20, docs/platform-notes.md). So `unrecognised` (the notice, or the name shown as
    given) is positive evidence of a model Claude Code does not know. `unnamed` (a display name sharing no word with
    --model) is not: an alias such as `default` resolves to another family's name, so the caller only reports it."""
    i = banner_row(lines)
    if i is not None:
        end = next((k for k in range(i, len(lines)) if lines[k].lstrip().startswith("\u276f")), len(lines))
        if any(NOTICE.search(line) for line in lines[i:end]):  # the notice can only name the model just launched
            return "unrecognised", "Claude Code does not recognise --model %r: its banner says the model isn't recognized" % model
    name = banner_model(lines)
    if name is None:
        return None, None
    if bare(name) == bare(model):  # a variant of --model (case, a `[1m]` tail) is still the name shown as given
        return "unrecognised", "Claude Code does not recognise --model %r: its banner shows the name as given" % model
    words = re.findall(r"[a-z]{3,}", re.sub(r"\([^)]*\)", "", name).lower())
    return ("ok" if any(word in model.lower() for word in words) else "unnamed"), name


def bare(name):
    """A model name compared without case or a `[...]` tail (`sonnet[1m]`): Claude Code may draw either way."""
    return re.sub(r"\[[^\]]*\]$", "", name.strip()).casefold()


def readback_line(state, name, model):
    """The `model read-back:` verdict line for a model Claude Code recognised."""
    if state == "ok":
        return "model read-back: ok (the banner shows %s)" % json.dumps(name, ensure_ascii=False)
    return ("model read-back: recognised; the banner shows %s, which shares no word with --model %s: check it is the "
            "model you meant" % (json.dumps(name, ensure_ascii=False), model))

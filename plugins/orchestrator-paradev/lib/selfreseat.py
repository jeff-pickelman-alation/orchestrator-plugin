"""The logic of `orch-reseat`: replace this orchestrator with a fresh session of itself. The command
(`bin/orch-reseat`) holds the usage text, the argument parsing and the exit; `reseat` takes the parsed options and
raises `paradevws.Stop` with the exit code. The command's docstring is the contract.
"""
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time

import closeguard
import launcher
import orcname
import paradevws
import screens
from paradevws import Stop

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
MANIFEST = os.path.join(ROOT, ".claude-plugin", "plugin.json")
BOUND_VAR = "CLAUDE_PLUGIN_OPTION_RESEAT_BOUND_MINUTES"
POLL_VAR = "ORCH_RESEAT_POLL"
CALL_VAR = "ORCH_RESEAT_CALL_TIMEOUT"
MAX_POLL_SECONDS = 86400
DEFAULT_CALL_TIMEOUT = 20
MODEL_READ_SECONDS = 20  # how long the model read-back reads the successor's banner, inside the online wait

EXIT_BAD = 2
EXIT_REFUSED = 3
EXIT_READBACK = 4
EXIT_LAUNCH = 5
EXIT_RECLAIMED = 6
# Handed over, the model unconfirmed: the successor went online while the banner's `isn't recognized` read stood, with no
# recognised read since. Not 0, whose row says to issue nothing and end the turn: the partner must hear which model was
# asked and what the banner said, and a line printed beside exit 0 is missed by a caller acting on the code.
EXIT_UNCONFIRMED = 7

STANDS = "`reseating` stands; do not set online yourself. Tell your partner."
COMMANDS = ("orch-inbox", "orch-continuation-lint", "superset")
# The core's `address set` reads the launch nonce from this variable (orchlib.address.LAUNCH_NONCE_VAR): a preset never
# imports the core, so the name is mirrored here.
NONCE_VAR = "ORCH_LAUNCH_NONCE"

# The gate's two modes: the address `online` (the usual run), or `reseating` taken by the human path (a /clear the
# partner was asked for) that this run finishes instead, launching the successor itself.
ONLINE = "online"
FINISH = "finishing a human-path reseating"
NO_CLEAR = ("Do not /clear this pane: this run took over a human-path reseating, and a /clear here would boot a second "
            "orchestrator.")


def say(message):
    sys.stderr.write("orch-reseat: %s\n" % message)


def positive_int(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def manifest_bound():
    try:
        with open(MANIFEST, encoding="utf-8") as fh:
            option = json.load(fh)["userConfig"]["reseat_bound_minutes"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return positive_int(option.get("default")) if isinstance(option, dict) else None


def resolve_bound(args):
    for value in (args.bound_minutes, os.environ.get(BOUND_VAR), manifest_bound()):
        number = positive_int(value) if value is not None else None
        if number is not None:
            return number
    raise Stop(EXIT_BAD, "no bound: pass --bound-minutes (the manifest default is unreadable)")


def seconds_from_env(var, default):
    """A positive number of seconds (at most a day) from $var, read before anything is written: a typo must fail as
    bad input then, not as a traceback after the address already says `reseating`."""
    text = os.environ.get(var, str(default))
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None or not (0 < value <= MAX_POLL_SECONDS):
        raise Stop(EXIT_BAD, "%s must be a number of seconds above 0 and at most %d, got %r"
                   % (var, MAX_POLL_SECONDS, text))
    return value


def resolve_call_timeout():
    """The per-call limit for the gate's and the poll's own commands."""
    return seconds_from_env(CALL_VAR, DEFAULT_CALL_TIMEOUT)


def resolve_poll():
    """The read-back poll interval."""
    return seconds_from_env(POLL_VAR, "5")


def check_budget(args):
    launcher.budget([("launch", args.launch_timeout), ("banner", args.banner_timeout),
                     (None, launcher.BANNER_ALLOWANCE), ("online", args.online_timeout)])


def preflight():
    """Every command the run needs is on PATH, checked before the gate so a missing one fails with nothing written."""
    missing = [name for name in COMMANDS if shutil.which(name) is None]
    if missing:
        raise Stop(EXIT_BAD, "command not found on PATH: %s. Nothing was written" % ", ".join(missing))


def run(cmd, timeout=None, failed=EXIT_BAD, stands=False, env=None):
    """`launcher.run`: after `reseating` is written (`stands`), a command that can't start stops with the launch or
    read-back code and the `reseating` line, never bad input, so the caller knows the address no longer says online."""
    return launcher.run(cmd, timeout=timeout, failed=failed, stands=STANDS if stands else None, env=env)


def core_launches(call_timeout):
    """Whether the core's `address set` takes `--launching` (and so `--reclaim`): an older core does not, and refuses the
    flag. A probe that times out is a stop, not an older core: which write to make must not hang on a slow call."""
    proc = run(["orch-inbox", "address", "set", "--help"], timeout=call_timeout)
    if proc.returncode == 124:
        raise Stop(EXIT_BAD, "the probe of the orchestrator plugin's `address set` timed out. Nothing was written")
    return proc.returncode == 0 and "--launching" in proc.stdout


def gate_mode(addr, finish_declared, launch_supported):
    """The mode the gate lets this run go on in (ONLINE or FINISH), from one `address get --token` read; else Stop 3.

    A `reseating` with `launch: yes` is never taken over: a command launched a successor for it, which may still be
    booting. A `reseating` without one was taken by the human path, which launches nothing itself: this run may finish
    it only on `finish_declared` (no session was started by hand for it, and the partner was told not to /clear this
    pane) and with a core that writes the launch fence. The token proves no newer epoch exists (a newer one means a new
    token), and the write's compare-and-swap on the epoch read here refuses one that appears after the read."""
    if addr.get("legacy") == "true" or addr.get("holder") != "yes":
        raise Stop(EXIT_REFUSED, "the gate: --token does not hold the address (epoch %s)" % addr.get("epoch", "?"))
    state = addr.get("state")
    if state == "online":
        return ONLINE
    if state != "reseating":
        raise Stop(EXIT_REFUSED, "the gate: the address is %s, not online" % state)
    if addr.get("launch") == "yes":
        raise Stop(EXIT_REFUSED, "the gate: the address is reseating with a launch on file: a successor a command "
                                 "launched may still be booting, so never launch a second. Act on nothing; tell your "
                                 "partner")
    if not finish_declared:
        raise Stop(EXIT_REFUSED, "the gate: the address is reseating, taken by the human path (a /clear). orch-reseat "
                                 "can finish it: pass --finish-human-path to declare that no session was started by hand "
                                 "for this hand-over and that your partner was told not to /clear this pane")
    if not launch_supported:
        raise Stop(EXIT_REFUSED, "the gate: finishing a human-path reseating needs `address set --launching`, which the "
                                 "installed orchestrator plugin lacks: update it. Nothing was written")
    return FINISH


def address_get(records, token=None, timeout=None):
    cmd = ["orch-inbox", "address", "get", "--dir", records] + (["--token", token] if token else [])
    proc = run(cmd, timeout=timeout)
    if proc.returncode != 0:
        raise Stop(EXIT_REFUSED, "cannot read the address: %s" % (proc.stderr.strip() or proc.returncode))
    return paradevws.address_fields(proc.stdout)


TITLE_MARKER = "orch-session-title="  # the core plugin's hook reads it (orchlib.sessiontitle); plugins install separately
MAX_TITLE = 48


def session_title(domain):
    """`(title, warning)`: the successor's session title, `[orc] <domain>` (`orcname.workspace_name`), or None, and why
    there is none when a `--domain` was given. The prompt stays ASCII with no quote character, one line, so a domain
    takes letters, digits, dot, dash, underscore and inner spaces, starting with a letter or digit, `MAX_TITLE`
    characters at most with the label. Any other domain gets no title: the re-seat itself goes on, since a name is no
    reason to stop one."""
    if not domain:
        return None, None
    title = orcname.workspace_name(domain)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]*[A-Za-z0-9._-]|[A-Za-z0-9]", domain) or len(title) > MAX_TITLE:
        return None, ("--domain %r cannot name a session (letters, digits, `.`, `-`, `_` and inner spaces, at most %d "
                      "characters with the `[orc] ` label): the successor keeps the name Claude Code gives it"
                      % (domain, MAX_TITLE))
    return title, None


def successor_prompt(continuation, title=None):
    """The successor's whole first prompt. Its fixed text is ASCII with no quote character; the path it carries is
    whatever the caller passed, and quoting it is the launcher's job. It names the boot because nothing else in a
    fresh session's first turn does: the continuation's Next step need not, and the skills that hold the rule are not
    loaded yet. It calls the session the successor, since "re-seated" is the word the skill uses for the predecessor
    that stands down. A prompt that begins with a path would title the session by it, so `title` ends the prompt as the
    marker the core plugin's UserPromptSubmit hook turns into the session's title."""
    prompt = ("Read %s. You are the successor session orch-reseat launched: before you act on its Next step, run the "
              "boot in the orchestrator-reseat skill, every step of its successor boot section, beginning with "
              "orch-boot. Then follow the file." % continuation)
    return prompt + (" (%s%s)" % (TITLE_MARKER, title) if title else "")


def plan(args, bound, terminal, prompt, launching=False):
    """The commands, in order, with the values only a real run learns shown as placeholders. `launching`: the core
    takes `--launching`, so the reseating write carries the launch fence (its nonce goes in the environment)."""
    records = args.dir
    return [
        ["orch-inbox", "address", "get", "--dir", records, "--token", args.token],
        ["orch-continuation-lint", "--kind", "orchestrator", args.prompt_file],
        ["orch-inbox", "address", "set", "--dir", records, "--token", args.token, "--epoch",
         "<epoch from address get>", "--state", "reseating", "--bound-minutes", str(bound), "--prev-terminal",
         terminal] + (["--launching"] if launching else []),
        ["superset", "agents", "create", "--workspace", args.workspace, "--local", "--agent", args.agent, "--model",
         args.model] + launcher.effort_args(args.effort) + ["--prompt", prompt, "--json"],
        ["superset", "terminals", "wait", "--workspace", args.workspace, "--local", "--terminal",
         "<sessionId from agents create>", "--match", launcher.BANNER, "--timeout", str(args.banner_timeout), "--json"],
        ["orch-inbox", "address", "get", "--dir", records],
    ]


def resolve_effort(args):
    """The level the launch passes: --effort, else (for --agent claude) this session's own $CLAUDE_EFFORT, which Claude
    Code sets in a Bash subprocess to the session's level, so an omitted --effort keeps the successor at the
    predecessor's level rather than its settings'. Returns the line that says where a carried level came from, or
    None. A value --effort would refuse is not carried."""
    launcher.check_effort(args.agent, args.effort)
    if args.effort is not None or args.agent != launcher.CHECKED_AGENT:
        return None
    own = os.environ.get("CLAUDE_EFFORT")
    if not own:
        return None
    if own not in launcher.EFFORT_LEVELS:
        return "effort: none passed ($CLAUDE_EFFORT is %r, not a level --effort takes here)" % own
    args.effort = own
    return "effort: %s (carried from $CLAUDE_EFFORT)" % own


def model_check(args, launch, call_timeout):
    def close(tid):  # a session the check itself started: its id is `agents create`'s own output
        return closeguard.close_terminal(lambda cmd: run(cmd, timeout=call_timeout), args.workspace, tid, None)
    return launcher.model_check(args.agent, args.model, launch, args.workspace, call_timeout, close=close)


def reseat(args):
    if not args.workspace or not args.agent or not args.model or not args.token:
        raise Stop(EXIT_BAD, "--workspace, --agent, --model and --token must be non-empty")
    launcher.refuse_prefixed(args.model)
    carried = resolve_effort(args)
    args.dir = os.path.abspath(args.dir)
    args.prompt_file = os.path.abspath(args.prompt_file)
    terminal = args.terminal or os.environ.get("SUPERSET_TERMINAL_ID")
    if not terminal:
        raise Stop(EXIT_BAD, "no terminal id for this session: pass --terminal (or run inside Superset, which sets "
                             "SUPERSET_TERMINAL_ID); the successor needs it to close this session")
    bound = resolve_bound(args)
    interval = resolve_poll()
    call_timeout = resolve_call_timeout()
    check_budget(args)
    title, title_warning = session_title(args.domain)
    if title_warning:
        say("warning: " + title_warning)
    prompt = successor_prompt(args.prompt_file, title)

    # 1. The gate, the same for a dry run: a dry run never passes what the real run refuses. Nothing is written until
    # all of it holds.
    preflight()
    launching = core_launches(call_timeout)
    steps = plan(args, bound, terminal, prompt, launching)
    if not args.no_background_tasks:
        raise Stop(EXIT_REFUSED, "the gate needs --no-background-tasks: declare that no background task, monitor or "
                                 "subagent of yours is running. If one is, hold and tell your partner")
    addr = address_get(args.dir, args.token, call_timeout)
    mode = gate_mode(addr, args.finish_human_path, launching)
    epoch = addr.get("epoch")
    lint = run(steps[1], timeout=call_timeout)
    if lint.returncode != 0:
        raise Stop(EXIT_REFUSED, "the gate: the continuation does not lint clean:\n%s" % (
            lint.stderr.strip() if lint.returncode == 124 else lint.stdout.strip()))
    for line in lint.stdout.splitlines():
        if line.startswith("WARN"):
            say(line)  # a size warning on a passing gate: the successor prunes at its first boundary
    if not launching:
        say("the installed orchestrator plugin has no `address set --launching`: the reseating is written without "
            "the launch fence, so a successor this run closes cannot be followed by going back online")

    if args.dry_run:
        print("gate: ok (%s)" % mode)
        if carried:
            print(carried)
        if args.no_model_check:
            print("model check: not run (--no-model-check)")
        else:
            state, detail = model_check(args, steps[3], call_timeout)
            if state == "rejected":
                raise Stop(EXIT_BAD, "model check: rejected: %s" % detail)
            print("model check: not run (%s)" % detail if state == "cannot" else launcher.check_line(state, detail))
        print("dry run: no command that writes or launches is executed. The commands, in order (the last one repeats "
              "until the epoch moves%s):" % ("; the reseating write's nonce goes in $%s" % NONCE_VAR
                                             if launching else ""))
        for cmd in steps:
            print("  " + " ".join(shlex.quote(part) for part in cmd))
        return 0

    if carried:
        say(carried)

    # The model check: after the gate, before anything is written.
    readback = False
    if args.no_model_check:
        say("model check skipped (--no-model-check)")
    else:
        state, detail = model_check(args, steps[3], call_timeout)
        if state == "rejected":
            raise Stop(EXIT_BAD, "model check: rejected: %s" % detail)
        if state == "cannot":
            raise Stop(EXIT_BAD, launcher.CANNOT % detail)
        readback = state == "deferred"
        if readback:
            say(launcher.check_line(state, detail))

    # 2. Reseating, with this run's launch nonce: never printed, never in argv. From here on this session only reads
    # back.
    nonce_env = dict(os.environ, **{NONCE_VAR: secrets.token_hex(32)}) if launching else None
    steps[2][steps[2].index("<epoch from address get>")] = epoch
    proc = run(steps[2], timeout=call_timeout, env=nonce_env)
    if proc.returncode == 124:  # timed out: the write may still have landed (the child holds a lock), so read it back
        try:
            now = address_get(args.dir, args.token, call_timeout)
        except Stop:
            now = {}
        if (now.get("state") == "reseating" and now.get("holder") == "yes" and now.get("epoch") == epoch
                and now.get("prev_terminal") == terminal and (not launching or now.get("launch") == "yes")):
            # this run's write: in finish mode the address said `reseating` with this token before it, so only the
            # launch fence it adds (and its terminal) tell the two apart
            proc = subprocess.CompletedProcess(steps[2], 0, "", "")
        elif now.get("state") == "online" and now.get("holder") == "yes":
            raise Stop(EXIT_REFUSED, "reseating was not written: the write timed out and the address still says "
                                     "online with your token. Nothing was written")
        elif (launching and mode == FINISH and now.get("state") == "reseating" and now.get("holder") == "yes"
              and now.get("epoch") == epoch and now.get("launch") != "yes"):
            raise Stop(EXIT_REFUSED, "the write timed out and the address is still the human path's reseating, with no "
                                     "launch: nothing was written and nothing launched")
        elif now.get("state") == "online" and now.get("holder") == "no":
            raise Stop(EXIT_READBACK, "the `reseating` write timed out and another session now holds the address "
                                      "(online, epoch %s, not your token): you no longer own it. Do not act as the "
                                      "orchestrator and do not set anything; tell your partner." % now.get("epoch", "?"))
        else:
            seen = ("it read state %s, holder %s" % (now.get("state"), now.get("holder"))) if now else (
                "the address could not be read back")
            raise Stop(EXIT_READBACK, "the `reseating` write timed out and %s, so whether it landed is unknown. "
                                      "Read it with `orch-inbox address get`; do not set online yourself. Tell your "
                                      "partner." % seen)
    if proc.returncode != 0:
        raise Stop(EXIT_REFUSED, "reseating was not written: %s" % proc.stderr.strip())
    say("reseating written at epoch %s (bound %d minutes, prev_terminal %s%s)" % (
        epoch, bound, terminal, ", finishing a human-path reseating" if mode == FINISH else ""))
    # The one way back online is the command's own, after it closed the successor it launched, and never in a run
    # that took over a human-path reseating: that reseating was not this run's to undo.
    reclaim = (lambda e: reclaim_online(args, e, call_timeout, nonce_env)) if launching and mode == ONLINE else None
    try:
        code = launch_and_read_back(args, steps, epoch, interval, call_timeout, readback, reclaim)
    except Stop as stop:
        if mode == FINISH and stop.code in (EXIT_READBACK, EXIT_LAUNCH):
            raise Stop(stop.code, "%s %s" % (stop, NO_CLEAR))
        raise
    if mode == FINISH:
        print(NO_CLEAR)
    return code


def reclaim_online(args, epoch, call_timeout, nonce_env):
    """`(True, new epoch)` when the address went back online with this token by `--reclaim`, else `(False, why)`. A
    reclaim that timed out is read back: online with this token means it landed."""
    proc = run(["orch-inbox", "address", "set", "--dir", args.dir, "--token", args.token, "--epoch", str(epoch),
                "--state", "online", "--reclaim"], timeout=call_timeout, failed=EXIT_READBACK, stands=True,
               env=nonce_env)
    if proc.returncode == 0:
        return True, paradevws.address_fields(proc.stdout).get("epoch", "?")
    if proc.returncode == 124:
        try:
            now = address_get(args.dir, args.token, call_timeout)
        except Stop:
            now = {}
        if now.get("state") == "online" and now.get("holder") == "yes":
            return True, now.get("epoch", "?")
    return False, (proc.stderr or "").strip() or "exit %d" % proc.returncode


def launch_and_read_back(args, steps, epoch, interval, call_timeout, readback, reclaim):
    """Steps 3 and 4, after `reseating` is written: the launch, then the read-back. Returns 0 handed over, or 7 handed
    over with the model unconfirmed (`EXIT_UNCONFIRMED`); raises Stop 4, 5 or 6. A successor the address
    shows online is not closed; one that goes online between that read and the close can be (Stop 4 names it)."""
    # 3. Launch.
    proc = run(steps[3], timeout=args.launch_timeout, failed=EXIT_LAUNCH, stands=True)
    try:
        launched = json.loads(proc.stdout) if proc.returncode == 0 else {}
    except ValueError:
        launched = {}
    successor = (launched.get("sessionId") or launched.get("terminalId")) if isinstance(launched, dict) else None
    if not successor:
        raise Stop(EXIT_LAUNCH, "the launch failed (exit %d): %s. `reseating` stands; do not set online yourself. "
                                "Tell your partner, with `superset terminals list --workspace %s --local`, which "
                                "shows whether anything started." % (proc.returncode, (proc.stderr or proc.stdout)
                                                                    .strip(), args.workspace))
    say("successor terminal %s" % successor)

    # 4. Read back: the banner, then a newer epoch at online.
    steps[4][steps[4].index("<sessionId from agents create>")] = successor
    proc = run(steps[4], timeout=args.banner_timeout + launcher.BANNER_ALLOWANCE, failed=EXIT_READBACK, stands=True)
    if proc.returncode != 0:
        raise Stop(EXIT_READBACK, "read-back failed: no Claude Code banner on terminal %s within %ss (%s). "
                                  "`reseating` stands; do not set online yourself. Tell your partner."
                   % (successor, args.banner_timeout, proc.stderr.strip()))
    deadline = time.time() + args.online_timeout
    model = ModelReadback(args, successor, call_timeout, reclaim) if readback else None
    if model is None and args.effort is not None:
        say("effort read-back: not run (no banner read on this run: %s): --effort %s is unconfirmed" % (
            "--no-model-check" if args.no_model_check else "the launcher checked the model", args.effort))

    def address():
        return paradevws.address_fields(run(steps[5], timeout=call_timeout, failed=EXIT_READBACK, stands=True).stdout)
    while True:
        code = model.step(address, epoch) if model is not None else None  # the screen first: the banner is freshest now
        if code is not None:
            return code
        now = address()
        if moved_online(now, epoch):
            if model is not None and model.unconfirmed():
                say("model read-back: %s, yet the successor went online before a second read: tell your partner which "
                    "model it was asked to run and what its banner said" % model.detail)
                handed_over(now, successor)
                return EXIT_UNCONFIRMED
            return handed_over(now, successor)
        if time.time() >= deadline:
            struck = (" The banner said: %s; the launch was left open." % model.detail) if (
                model is not None and model.unconfirmed()) else ""
            raise Stop(EXIT_READBACK, "read-back failed: the banner showed on terminal %s, but the address did not "
                                      "move past epoch %s to online within %ss.%s %s"
                       % (successor, epoch, args.online_timeout, struck, STANDS))
        time.sleep(min(interval, max(deadline - time.time(), 0.01)))


def moved_online(now, epoch):
    return now.get("state") == "online" and positive_int(now.get("epoch")) and int(now["epoch"]) > int(epoch)


def handed_over(now, successor):
    print("handed over: %s%s is online at epoch %s on terminal %s" % (
        now.get("name", "?"), " [%s]" % now["ref"] if now.get("ref") else "", now["epoch"], successor))
    return 0


class ModelReadback(object):
    """The model check a launcher that does not validate defers to, run one screen read per pass of the online poll so
    the address is still read on every pass. Only positive evidence closes the successor: Claude Code's banner saying
    it does not recognise --model (`launcher.readback_model`) on two reads in a row (a first strike gets its second
    read even past the window), with the address read once more before the close and again after it. A banner row
    still unread after MODEL_READ_SECONDS, or a failed read, closes nothing: the hand-over goes on unchecked and says so,
    since a successor that boots and goes online must never be closed under it.

    `reclaim(epoch)` (None: this run may not) takes the address back online after the close, only when the close ran
    and the re-list shows the successor gone, and the address still reads `reseating` at this run's epoch with its
    launch on file: the one successor that could have gone online is closed, and one that went online meanwhile moved
    the epoch, which the reclaim's compare-and-swap refuses."""

    def __init__(self, args, successor, call_timeout, reclaim=None):
        self.args, self.successor, self.call_timeout, self.reclaim = args, successor, call_timeout, reclaim
        self.until = time.time() + MODEL_READ_SECONDS
        self.strikes = 0
        self.done = False
        self.detail = None  # what the first `unrecognised` read said

    def unconfirmed(self):
        """True while an `unrecognised` read stands with no recognised read since."""
        return bool(self.strikes) and not self.done

    def step(self, address, epoch):
        """One read and judgement. Returns EXIT_UNCONFIRMED when the successor went online after two `unrecognised`
        reads (handed over, printed here, not closed); raises Stop 4 or 6 after closing a successor on an
        unrecognised model; else None. Never any other value: the loop returns whatever is not None."""
        if self.done:
            return None
        if not self.strikes and time.time() >= self.until:  # a standing strike always gets its second read
            say("model read-back: not read (the banner's model row did not show within %ds); the hand-over goes on "
                "without it" % MODEL_READ_SECONDS)
            self.done = True
            return None
        try:
            lines = screens.lines_of(paradevws.read_text(self.args.workspace, self.successor,
                                                         timeout=self.call_timeout))
        except Stop as stop:
            say("a read of the successor failed (%s); reading again" % stop)
            return None
        state, detail = launcher.readback_model(self.args.model, lines)
        if state is None:
            return None
        effort = getattr(self.args, "effort", None)
        if effort is not None and not self.strikes:  # said once, at the first read of the model row
            say(launcher.effort_readback(effort, lines))
        if state != "unrecognised":
            say(launcher.readback_line(state, detail, self.args.model))
            if self.strikes:  # the earlier read is the only positive evidence the read-back had: say it too
                say("model read-back: an earlier read said %s; the later read above is the one that counts" % self.detail)
            self.done = True
            return None
        self.strikes += 1
        if self.detail is None:
            self.detail = detail
        if self.strikes < 2:
            return None
        now = address()
        if moved_online(now, epoch):
            say("model read-back: %s, yet the successor went online: tell your partner which model it was asked to run "
                "and what its banner said" % detail)
            handed_over(now, self.successor)
            return EXIT_UNCONFIRMED
        closed = closeguard.close_terminal(
            lambda cmd: run(cmd, timeout=self.call_timeout, failed=EXIT_READBACK, stands=True), self.args.workspace,
            self.successor, None)
        outcome = ("Closed the launch %s" % self.successor if closed is None else
                   "The launch %s could not be closed (%s): name it to your partner" % (self.successor, closed))
        after = address()  # the successor may have gone online between the read above and the close
        if moved_online(after, epoch):
            raise Stop(EXIT_READBACK, "read-back failed: %s. %s, but the address went online at epoch %s on it "
                                      "meanwhile: the address now names a session that may be closed. Do not set the "
                                      "address yourself. Tell your partner." % (detail, outcome, after["epoch"]))
        refused = ""
        if (closed is None and self.reclaim is not None and after.get("state") == "reseating"
                and after.get("epoch") == str(epoch) and after.get("launch") == "yes"):
            ok, result = self.reclaim(epoch)
            if ok:
                raise Stop(EXIT_RECLAIMED, "read-back failed: %s. %s. You hold the address again: online at epoch %s "
                                           "with your token, and no boot read the inbox: run `orch-inbox list --dir %s` "
                                           "and act on every pending and reconcile row (claim a reconcile item again "
                                           "before its done), and re-arm any recorded watch you stopped for the gate. "
                                           "Then carry on as the orchestrator, and tell your partner the model was not "
                                           "recognised." % (detail, outcome, result, self.args.dir))
            refused = " Going back online was refused (%s)." % result
        raise Stop(EXIT_READBACK, "read-back failed: %s. %s.%s %s" % (detail, outcome, refused, STANDS))


def validate(args):
    """The checks that run before `reseat`: here in `lib/`, so the command holds only the argument parsing."""
    if args.bound_minutes is not None and args.bound_minutes <= 0:
        raise Stop(EXIT_BAD, "--bound-minutes must be a positive integer")
    for timeout in (args.banner_timeout, args.online_timeout, args.launch_timeout):
        if not 0 < timeout <= MAX_POLL_SECONDS:  # a larger one overflows subprocess's timeout after the write
            raise Stop(EXIT_BAD, "timeouts must be positive and at most %d seconds" % MAX_POLL_SECONDS)

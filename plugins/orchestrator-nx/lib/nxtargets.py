"""Which Nx runs hold the lane: the allow-list, defined once for both readers of a command.

The lane's process probe reads a process's argv (`orch-lane --filter nx` runs `orch-nx-lane filter`) and the wait hook
reads a Bash call's text (`orch-nx-lane names-nx`); both hand a line to `verdict`. A run holds the lane when one of its
targets is on the list (`DEFAULT_TARGETS`, plus the names in ORCH_NX_LANE_TARGETS), or when its targets cannot be read:
a wrong "free" costs a build killed for memory, which the lane exists to prevent, and a wrong "held" costs a wait.
`nx reset` holds too: it deletes the cache or stops the daemon a run uses. Everything else (dev servers of any target
name, storybook, `nx watch`, graph, show, mcp, custom targets) is free.

The probe also reads what a running process is doing now: a run that reads free (`nx preview web`) holds while a process
below it runs a listed Nx task (its `dependsOn` build), seen in the task's environment (`task_hold`). Text cannot show that.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

DEFAULT_TARGETS = ("build", "format", "lint", "test", "typecheck")
# Whether `<entry>-<x>` counts as listed (`build-storybook`, `test-ci`): such names usually run the listed work. A
# long-lived watcher named `build-*` or `test-*` then holds the lane while it runs; `--exclude` / `nx_wait_ignore` trim it.
DASH_NAMES = True
# Nx's own target aliases (`nx t web` runs `test`), applied to an infer form's command word and a `run` word's target.
ALIASES = {"b": "build", "e": "e2e", "l": "lint", "s": "serve", "t": "test"}
# The shell's command boundaries: an invocation ends at one. `<` and `>` are here so that neither is read as a word, but a
# redirection does not end an invocation (`segment` skips it and its target: `nx >log build web`). `(` and a backtick
# open a substitution, so they also stand for text that cannot be read where a target belongs (they are kept in the
# invocation as opaque words, and end it).
ENDS = frozenset((";", "&", "|", ")", "<", ">"))
OPENS = frozenset(("(", "`"))
TOKEN = re.compile(r"[;&|()`<>]|[^\s;&|()`<>]+")
# Characters that make a word's value unknowable from the text: an expansion, a substitution, an escape, a glob, a brace.
OPAQUE = re.compile(r"[$`\\*?\[\]{}()]")
NX_WORD = re.compile(r"^nx(@[^/]*|[.]js)?$")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")  # a shell assignment word
# Programs that run a command with words the text does not show appended to it.
APPENDERS = frozenset(("xargs", "parallel"))
# Nx's options that name the targets of a run.
TARGET_OPTIONS = ("-t", "--target", "--targets")
MAX_LEADING_OPTIONS = 8
# Nx's own commands that read the project graph and run no task; their -t/--targets option is a filter.
READ_ONLY = frozenset(("show", "graph", "dep-graph", "report"))
# A redirection's operator words (`>`, `>>`, `2>&1`, `&>`, `>|`, `<&`): it does not end the invocation, so the words
# after its target are still the command's (`nx >log build web` runs `nx build web`).
REDIRECT_PARTS = frozenset(("<", ">", "&", "|"))
UNREADABLE = "its targets cannot be read"
TASK_VARS = ("NX_TASK_TARGET_PROJECT=", "NX_TASK_TARGET_TARGET=")


def targets(setting):
    """The list: the defaults plus the names in `setting` (ORCH_NX_LANE_TARGETS: separated by commas or blanks). The
    setting only adds; a default is never removed, whatever it holds."""
    extra = [name for name in re.split(r"[\s,]+", setting or "") if name]
    return tuple(DEFAULT_TARGETS) + tuple(name for name in extra if name not in DEFAULT_TARGETS)


def listed(name, names):
    """`name` is on the list, or is a listed target with a `:` suffix: `format` covers Nx's `format:check` and
    `format:write`, and `build` covers `build:production` (a project's `test:watch` holds too: that is the safe side).
    With DASH_NAMES, a `-` suffix counts as well."""
    return list_entry(name, names) is not None


def resolve(target):
    """`target` with an Nx alias in its first part spelled out: `t:ci` -> `test:ci`."""
    head, sep, rest = target.partition(":")
    return ALIASES.get(head, head) + sep + rest


def words(line):
    """The line's words: runs of non-blank characters, with `;`, `&`, `|`, `(`, `)`, `<`, `>` and a backtick as words of
    their own, and every quote character deleted (`"nx build"` reads as `nx build`). A process's argv (ps joins it with
    blanks) and a Bash call's text are read by this one tokenizer."""
    out = []
    for tok in TOKEN.findall(line):
        tok = tok.replace("'", "").replace('"', "")
        if tok:
            out.append(tok)
    return out


def is_nx(word):
    """A word whose last path segment is nx, nx.js or nx@<version>: the program or a launcher's argument. The value of an
    assignment counts (`NXBIN=./node_modules/.bin/nx`): `verdict` holds such a line, since a later `$NXBIN build` runs it.
    A backslash is dropped first, as the shell drops it (`\\nx` and `n\\x` run nx), the way `words` drops quotes."""
    word = word.replace("\\", "")
    m = ASSIGN.match(word)
    return bool(NX_WORD.match((word[m.end():] if m else word).rsplit("/", 1)[-1]))


def opaque(word):
    return word in OPENS or bool(OPAQUE.search(word))


def hold(why):
    return True, why


def unreadable(detail):
    return True, "%s (%s)" % (UNREADABLE, detail)


FREE = (False, "")


def worst(a, b):
    """Of two readings of one invocation, the one that holds (the first if both or neither do)."""
    return a if a[0] or not b[0] else b


def segment(ws, start, closes=False):
    """The words of the invocation that starts at ws[start], up to a boundary (an `ENDS` word, left out). A substitution
    inside it (`$( ... )`, `( ... )`, a backtick pair) is one opaque word: its words are not this invocation's (an nx word
    among them starts an invocation of its own). An unclosed one runs to the end of the line. With `closes` (the
    invocation sits inside a backtick substitution), a backtick closes it, so it is an `ENDS` word."""
    out, i = [], start
    while i < len(ws):
        w = ws[i]
        if w in ("<", ">") or (w == "&" and i + 1 < len(ws) and ws[i + 1] == ">"):
            i = redirection_end(ws, i)
            if out and out[-1].isdigit():
                out.pop()  # the descriptor of `2>err` is the redirection's, not a word of the command
            continue
        if w in ENDS or (closes and w == "`"):
            break
        if w in OPENS:
            i = substitution_end(ws, i)
            out.append(SUBSTITUTION)
            continue
        out.append(w)
        i += 1
    return out


SUBSTITUTION = "$(...)"  # an opaque word


def redirection_end(ws, i):
    """The index after the redirection that starts at ws[i]: its operator words, then its target word. A target that
    opens a substitution stops there, so the substitution is read as an opaque word of the command (an nx word inside
    it is judged as an invocation of its own)."""
    while i < len(ws) and ws[i] in REDIRECT_PARTS:
        i += 1
    if i < len(ws) and ws[i] not in ENDS and ws[i] not in OPENS:
        i += 1
    return i


def substitution_end(ws, i):
    """The index after the substitution that opens at ws[i]: the matching `)` or the next backtick."""
    if ws[i] == "`":
        j = ws.index("`", i + 1) if "`" in ws[i + 1:] else len(ws)
        return j + 1
    depth, j = 0, i
    while j < len(ws):
        if ws[j] == "(":
            depth += 1
        elif ws[j] == ")":
            depth -= 1
            if not depth:
                return j + 1
        j += 1
    return j


def own_words(after):
    """The words Nx reads itself: those before a `--`, after which the words go to the tool a target runs."""
    return after[:after.index("--")] if "--" in after else after


def option_values(after):
    """The values of every -t, --target and --targets in `after`: `-t a,b`, `-t a b`, `-t=a`, `--targets=a,b`, `-ta`, and
    `--targets= a` (an empty `=` value reads the next words, as the spaced form does). A value list runs until a word that
    starts with `-`; each value is split at commas. None when no such option appears."""
    after = own_words(after)
    found, values, i = False, [], 0
    while i < len(after):
        w = after[i]
        name, eq, val = w.partition("=")
        if name in TARGET_OPTIONS and eq and val:
            found, i = True, i + 1
            values += val.split(",")
            continue
        if w in TARGET_OPTIONS or (name in TARGET_OPTIONS and eq):
            found, i = True, i + 1
            while i < len(after) and not after[i].startswith("-"):
                values += after[i].split(",")
                i += 1
            continue
        if w.startswith("-t") and not w.startswith("--") and len(w) > 2:  # `-tlint`
            found = True
            values += w[2:].split(",")
        i += 1
    return [v for v in values if v] if found else None


def judge_values(values, names):
    """Option values that name targets: one opaque value or one listed value holds."""
    for v in values:
        if opaque(v):
            return unreadable("a target is not literal text: %s" % v)
    for v in values:
        if listed(v, names):
            return hold("target %s" % v)
    return FREE


def task_list(command, after, names):
    """A run-many or affected run: holds when a value of its target options is listed or opaque, or when it has none."""
    values = option_values(after)
    if not values:
        return unreadable("%s with no -t" % command)
    return judge_values(values, names)


def spec_target(word):
    """The target part of a `<project>:<target>` word: the text after its first `:` outside a `${...}`, or None when it has
    no such `:`. So `$P:serve` and `${P:-web}:serve` name `serve`, while `$X` names nothing readable."""
    depth, i = 0, 0
    while i < len(word):
        if word.startswith("${", i):
            depth, i = depth + 1, i + 2
            continue
        ch = word[i]
        if ch == "}" and depth:
            depth -= 1
        elif ch == ":" and not depth:
            return word[i + 1:]
        i += 1
    return None


def judge_target(target, names):
    """One target named in a word: opaque holds, listed (after Nx's aliases) holds, anything else is free."""
    if opaque(target):
        return unreadable("a target is not literal text: %s" % target)
    if listed(resolve(target), names):
        return hold("target %s" % resolve(target))
    return FREE


def with_options(got, after, names):
    """An infer or `run` reading, made to hold also when its -t/--target/--targets values hold: Nx reads the positional
    target and that option under one name, so a listed or opaque value may be the target that runs."""
    values = option_values(after)
    return worst(got, judge_values(values, names)) if values else got


def run_form(after, names):
    """`nx run <project>:<target>[:<configuration>]`: every word Nx reads that is not an option and has a `:` names a
    target; one that holds holds the run (an option's value cannot shadow the spec). No such word: unreadable."""
    specs = [w for w in own_words(after) if not w.startswith("-")]
    got, seen = FREE, False
    for w in specs:
        target = spec_target(w)
        if target is not None:
            seen = True
            got = worst(got, judge_target(target, names))
    if not seen:
        first = specs[0] if specs else None
        if first is None:
            return unreadable("run with no project:target")
        return unreadable("run of %s, with no readable :target" % first)
    return with_options(got, after, names)


def command(ws, names):
    """One invocation, from its command word on. The infer form (`nx <target> <project>`), the `<project>:<target>`
    shorthand and Nx's own commands (`format:check`, `affected:build`, `show`, `graph`...) are all read as a name to
    look up: the whole word, and the text after its first `:` when it has one."""
    if not ws:
        return FREE  # bare nx, `nx --version`, `nx --help`: no run
    c, after = ws[0], ws[1:]
    if c in ("run-many", "affected"):
        return task_list(c, after, names)
    if c == "run":
        return run_form(after, names)
    if c == "exec":
        return unreadable("nx exec runs a command, not a named target")
    if c == "watch":
        return FREE  # the command after `--` runs as an nx process of its own when a file changes, and is judged then
    if c == "reset":
        # Not a target, but it deletes the cache or stops the daemon that a run in progress uses: it waits its turn.
        return hold("nx reset deletes the cache or stops the daemon a run uses")
    if c in READ_ONLY:
        return FREE  # it runs no task: a -t/--targets here filters what it shows (`nx show projects -t build`)
    target = spec_target(c)
    if opaque(c) and (target is None or opaque(target)):
        return unreadable("the command is not literal text: %s" % c)
    if target is None:
        got = judge_target(c, names)
    else:
        # `<project>:<target>`: the target part decides, so a project named like a listed target (`test-app:serve`,
        # `t:dev`) is not read as one. Nx's own `format:check` and `format:write` are the colon commands whose head is
        # the name.
        got = judge_target(target, names)
        if c.partition(":")[0] == "format":
            got = worst(got, hold("target %s" % c))
    return with_options(got, after, names)


def invocation(ws, names, depth=0):
    """An invocation from the word after nx. A leading option is skipped; a bare one followed by a word may be a flag or
    take that word as its value, so both readings are made and the one that holds wins (`nx --verbose serve web` is free
    both ways, `nx --skip-nx-cache build web` holds)."""
    if not ws or not ws[0].startswith("-"):
        return command(ws, names)
    if depth >= MAX_LEADING_OPTIONS:
        return unreadable("too many options before the command")
    if "=" in ws[0] or len(ws) == 1 or ws[1].startswith("-") or ws[1] in OPENS:
        return invocation(ws[1:], names, depth + 1)
    return worst(invocation(ws[1:], names, depth + 1), invocation(ws[2:], names, depth + 1))


def appended(ws, i):
    """The nx word at ws[i] is run by xargs or parallel, which append words the text does not show."""
    j = i - 1
    while j >= 0 and ws[j] not in ENDS:
        if ws[j].rsplit("/", 1)[-1] in APPENDERS:
            return True
        j -= 1
    return False


def verdict(line, names):
    """(holds, why) for a line (an argv or a command text), or None when no word of it is an nx word. Every nx word starts
    an invocation, and the line holds when any of them does; the words of a `watch` invocation are its later command,
    not a run, so an nx word among them is not read."""
    ws, seen, i = words(line), False, 0
    while i < len(ws):
        if not is_nx(ws[i]):
            i += 1
            continue
        seen = True
        if appended(ws, i):
            return unreadable("xargs or parallel adds words to it")
        if ASSIGN.match(ws[i]):
            return unreadable("nx is put in a variable, so the command that runs it cannot be read")
        seg = segment(ws, i + 1, ws[:i].count("`") % 2 == 1)
        got = invocation(seg, names)
        if got[0]:
            return got
        first = next((w for w in seg if not w.startswith("-")), None)
        i += 1 + (len(seg) if first == "watch" else 0)
    return FREE if seen else None


def holding(lines, names):
    """The (line, why) pairs of the lines that hold the lane."""
    out = []
    for line in lines:
        got = verdict(line, names)
        if got and got[0]:
            out.append((line, got[1]))
    return out


# ---- what a running process is doing: the Nx tasks below it ----------------------------------------------------------


def task_of(argv, shown):
    """(project, target) of an Nx task process, or None. `argv` is its argv as ps prints it, `shown` the same line with its
    environment after it (`ps -E`): only the words after the argv are read, so an argv word cannot pose as one."""
    if not shown.startswith(argv):
        return None
    found = {}
    for word in shown[len(argv):].split():
        for var in TASK_VARS:
            if word.startswith(var):
                found.setdefault(var, word[len(var):])
    target = found.get(TASK_VARS[1])
    return (found.get(TASK_VARS[0], "?"), target) if target else None


def environ_task(data):
    """(project, target) from a Linux /proc/<pid>/environ blob, or None."""
    found = {}
    for item in data.split(b"\0"):
        text = item.decode("utf-8", "replace")
        for var in TASK_VARS:
            if text.startswith(var):
                found.setdefault(var, text[len(var):])
    target = found.get(TASK_VARS[1])
    return (found.get(TASK_VARS[0], "?"), target) if target else None


def descendants(pid, tree):
    """Every pid below `pid` in `tree` (pid -> parent pid)."""
    kids = {}
    for child, parent in tree.items():
        kids.setdefault(parent, []).append(child)
    out, todo = [], list(kids.get(pid, ()))
    while todo:
        p = todo.pop()
        if p in out or p == pid:
            continue
        out.append(p)
        todo += kids.get(p, ())
    return out


def task_hold(pid, tree, tasks, names):
    """Does a process below `pid` run a listed Nx task? `tasks` maps a pid to its (project, target); None means the tasks
    could not be read, and then a process with any descendant holds (it may be building)."""
    below = sorted(descendants(pid, tree))
    if tasks is None:
        return unreadable("the tasks it runs") if below else FREE
    for p in below:
        task = tasks.get(p)
        entry = task and list_entry(task[1], names)
        if entry:
            # Fixed text only: the environment is set by whatever started the process (another project, another
            # effort), and this reason reaches a session's hook refusal. The list entry is this session's own.
            return hold("running a listed task: %s (pid %d)" % (entry, p))
    return FREE


def list_entry(name, names):
    """The entry of `names` that makes `name` listed (as `listed` reads it), or None."""
    seps = (":", "-") if DASH_NAMES else (":",)
    for t in names:
        if name == t or any(name.startswith(t + s) for s in seps):
            return t
    return None


def ps_lines(args):
    """ps's output lines as (pid, rest), or None when ps cannot run. A pid that is gone is just not listed."""
    try:
        res = subprocess.run(["ps"] + args, capture_output=True)
    except OSError:
        return None
    if res.returncode != 0 and (res.stdout.strip() or res.stderr.strip()):
        return None  # ps failed; exit 1 with no output at all is "every pid asked for is gone"
    out = {}
    for line in res.stdout.decode("utf-8", "replace").splitlines():
        head, _, rest = line.strip().partition(" ")
        if head.isdigit():
            out[int(head)] = rest.lstrip(" ")
    return out


def read_tasks(pids):
    """(tree, tasks) for the processes below `pids`: the tree as pid -> parent pid, and the Nx task each descendant runs,
    from its environment (Linux: /proc/<pid>/environ; elsewhere: `ps -E`, which shows a same-user process's environment).
    tasks is None when the environments cannot be read; the tree is None when ps cannot run."""
    table = ps_lines(["-A", "-o", "pid=,ppid="])
    if table is None:
        return None, None
    tree = {}
    for pid, rest in table.items():
        if rest.strip().isdigit():
            tree[pid] = int(rest.strip())
    below = sorted({p for pid in pids for p in descendants(pid, tree)})
    if not below:
        return tree, {}
    tasks = {}
    if os.path.isdir("/proc/self"):
        for p in below:
            try:
                with open("/proc/%d/environ" % p, "rb") as fh:
                    task = environ_task(fh.read())
            except OSError:  # gone, or another user's: not a task of this run
                continue
            if task:
                tasks[p] = task
        return tree, tasks
    plist = ",".join(str(p) for p in below)
    argv = ps_lines(["-ww", "-o", "pid=,args=", "-p", plist])
    shown = ps_lines(["-E", "-ww", "-o", "pid=,args=", "-p", plist])
    if argv is None or shown is None:
        return tree, None
    for p, line in argv.items():
        task = task_of(line, shown.get(p, ""))
        if task:
            tasks[p] = task
    return tree, tasks


# ---- the subcommands orch-nx-lane runs (each returns its exit status) -------------------------------------------------


def names_nx(text, setting):
    """`orch-nx-lane names-nx`: (exit status, output) over text, one command per line. Each line that holds is printed
    with `  # holds: <why>` after it; exit 0 when one holds, 1 when none does."""
    got = holding(text.splitlines(), targets(setting))
    return (0 if got else 1), "".join("%s  # holds: %s\n" % pair for pair in got)


def filter_holders(data, setting, tasks_of=read_tasks):
    """`orch-nx-lane filter`, the `orch-lane --filter nx` contract: the input is `<pid> <argv>` lines (bytes: an argv need
    not be UTF-8); the output is `<pid> holds: <why>` for each that holds. Each line is judged on its own, and one that
    cannot be judged holds, so one odd argv never fails the whole check. A line that reads free is then checked for a
    listed Nx task running below it (`task_hold`); `tasks_of(pids)` reads the processes once for all of them."""
    names = targets(setting)
    rows = []  # [pid, why or None], in input order
    for raw in data.decode("utf-8", "replace").splitlines():
        pid, _, argv = raw.strip().partition(" ")
        if not pid.isdigit():
            continue
        try:
            got = verdict(argv, names)
        except Exception as exc:  # any bug on one argv: that process holds, and the other lines are still judged
            got = (True, "could not be read (%s)" % type(exc).__name__)
        rows.append([int(pid), got[1] if got and got[0] else None])
    free = [pid for pid, why in rows if why is None]
    if free:
        tree, tasks = tasks_of(free)
        for row in rows:
            if row[1] is None:
                got = task_hold(row[0], tree, tasks, names) if tree is not None else unreadable("the process tree")
                row[1] = got[1] if got[0] else None
    return "".join("%d holds: %s\n" % (pid, why) for pid, why in rows if why)


LAUNCHERS = {"pnpm": ("exec", "dlx"), "yarn": ("dlx",), "npx": (), "npm": ("exec",), "bunx": ()}
SHELL_TEXT = re.compile(r"[;&|()`<>$\\*?\[\]{}'\"\s]")


def reads_free(argv, setting):
    """`orch-nx-lane run -- <cmd>`: True only when the command IS one Nx invocation (an nx word first, or after a launcher:
    `pnpm [exec|dlx]`, `yarn [dlx]`, `npx`, `npm exec`, `bunx` and their options), no word holds shell text, and that
    invocation reads free. Anything else (a script, a shell, an nx word that is an argument) is not known to be free."""
    if not argv or any(SHELL_TEXT.search(w) for w in argv):
        return False
    i, base = 0, argv[0].rsplit("/", 1)[-1]
    if base in LAUNCHERS:
        i = 1
        while i < len(argv) and (argv[i].startswith("-") or argv[i] in LAUNCHERS[base]):
            i += 1
    if i >= len(argv) or not is_nx(argv[i]):
        return False
    if i and "/" in argv[i]:
        return False  # after a launcher, a path is an option's value (`yarn --cwd libs/nx compile`), not the program
    names = targets(setting)
    # `verdict` too: it starts an invocation at every nx word, so a launcher option that takes nx as its value
    # (`npx -p nx nx build web`) cannot make the real nx read as a target. No word holds shell text, so the join is exact.
    return not invocation(argv[i + 1:], names)[0] and not verdict(" ".join(argv), names)[0]


def emit(text):
    """Write `text` to stdout as UTF-8 bytes: the locale's encoding (`python3 -I` ignores PYTHONIOENCODING) may not hold
    a character of an echoed line, and a failed write must be the caller's exit 3, never a traceback and exit 1."""
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def main_names_nx(_args):
    """Exit 0 when a line on stdin holds, 1 when none does, 3 on an internal error (one line on stderr)."""
    try:
        code, text = names_nx(sys.stdin.buffer.read().decode("utf-8", "replace"), os.environ.get("ORCH_NX_LANE_TARGETS"))
        emit(text)
    except Exception as exc:  # a CLI never prints a traceback
        sys.stderr.write("orch-nx-lane names-nx: internal error (%s: %s)\n" % (type(exc).__name__, exc))
        return 3
    return code


def main_filter(_args):
    """Exit 0 with the holders on stdout; 3 on an internal error (the lane then reads busy)."""
    try:
        emit(filter_holders(sys.stdin.buffer.read(), os.environ.get("ORCH_NX_LANE_TARGETS")))
    except Exception as exc:  # a CLI never prints a traceback
        sys.stderr.write("orch-nx-lane filter: internal error (%s: %s)\n" % (type(exc).__name__, exc))
        return 3
    return 0


def main_reads_free(args):
    """Exit 0 when the command in `args` reads free, 1 otherwise (an error is "not known to be free")."""
    try:
        return 0 if reads_free(args, os.environ.get("ORCH_NX_LANE_TARGETS")) else 1
    except Exception:  # not known to be free: the run takes the lock
        return 1

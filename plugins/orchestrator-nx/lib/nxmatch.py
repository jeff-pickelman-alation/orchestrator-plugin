"""Which text of a Bash call could run Nx: the splitting, data and raw-match decisions of the Nx wait hook.

`analyse(command, cwd)` returns (kept pieces, all pieces); the hook hands the kept pieces, through `name_lines` (copies and
parts that only add waits, and a lone wrapper line replaced by its payload), to `orch-nx-lane names-nx`.
The module only decides what text to feed it. It does no I/O of its own beyond `git config` for the hooks folder.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shlex
import subprocess

import aliasname
from nxtargets import ASSIGN  # a shell assignment word: one definition for both readers

# a lane run at command position: optional `(`, optional VAR=value words, optional path, then `orch-nx-lane run`
WRAPPED = re.compile(r"^\s*\(?\s*([A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(\S*/)?(orch?-nx-lane|orch?-lane)\s+run(\s|$)")


def split(command):
    """Split at `&&`, `||`, `;`, `|`, `&` and newlines that are outside quotes, so `sh -c 'a && b'` stays one piece."""
    return [piece for piece, _sep in split_marked(command)]


def split_marked(command):
    """`split`, with each piece's separator: a list of (piece, the separator character before it, "" for the first)."""
    out, cur, quote, i, sep = [], [], None, 0, ""
    while i < len(command):
        c = command[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < len(command):
                cur.append(c)
                i += 1
                c = command[i]
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "\\" and i + 1 < len(command):
            cur.append(c)
            i += 1
            c = command[i]
        elif c in ";|&\n":
            out.append(("".join(cur), sep))
            cur, sep = [], c
            i += 1
            continue
        cur.append(c)
        i += 1
    out.append(("".join(cur), sep))
    return out


def pieces(command):
    """The command's pieces that are not wrapped in a lane run."""
    return [p.strip() for p in split(command) if p.strip() and not WRAPPED.match(p)]


class Raw(Exception):
    """The scanner cannot prove a heredoc body is data: the call is matched raw (its original text through `pieces`)."""


PLACEHOLDER = "HEREDOC_TEXT"
BACKTICK = chr(96)
# `<<` or `<<-`, optional blanks, then one word of bare characters, '...', "..." and \x parts
DELIM = re.compile(r"<<(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s'\"\\;|&()<>])+)")
IDIOM_HEAD = re.compile(r"^\$\(cat[ \t]+$")
IDIOM_TAIL = re.compile(r"[ \t\r\n]*\)")
# Programs whose arguments are data: they print, list, copy or search, and never start the program they are given.
DATA = frozenset("cat tee echo printf grep rg ls cd pwd mkdir touch cp mv rm head tail wc sort uniq diff jq gh which type "
                 "orch-inbox orch-questions orch-workspace-mark orch-continuation-lint orch-resume-pointer "
                 "orch-skill-diff orch-boot orch-own-workspace true false : exit return".split())
# `gh` runs an extension or an alias named by its first argument, so only the built-in command groups are data
GH_DATA = frozenset("pr issue repo run workflow release api auth browse codespace gist label ruleset search secret variable "
                    "status project cache org ssh-key gpg-key completion alias config".split())
# `orch-notify scope` and `match` only read records; `send` copies a file the call may have written into another folder,
# so it stays off the list (the written-file link keeps judging it).
NOTIFY_DATA = frozenset("scope match".split())
GIT_DATA = frozenset("status add commit log diff show push pull fetch branch switch checkout tag stash rev-parse remote".split())
# A word that can run what it is given. Matched by basename on every word outside heredoc bodies, quoted or not.
EXECUTORS = frozenset("bash sh zsh dash ksh fish source eval xargs parallel node ruby perl".split())
WRITE_TARGET = re.compile(r">>?\|?[ \t]*('[^']*'|\"[^\"]*\"|[^\s;|&<>()'\"]+)")


def scan(command):
    """Steps 0 and 1 in one pass over the original text. Returns (text, heredocs): the text with backslash-newlines
    deleted (outside single quotes), comments removed, every heredoc body and its terminator removed and each operator
    rewritten to `<<HD<k>`, and `$(cat <<'W' ... W )` replaced by one placeholder word. Raises Raw for an unterminated
    heredoc, or an unquoted one whose body has `$(` or a backtick."""
    out, stack, subs, pending, heredocs = [], ["top"], [], [], 0
    i, n, escaped = 0, len(command), -1  # `escaped`: the index just after the last backslash pair
    while i < n:
        c, mode = command[i], stack[-1]
        if c == "\\" and i + 1 < n and mode != "sq":
            if command[i + 1] != "\n":
                out.append(command[i:i + 2])
            i += 2
            escaped = i
            continue
        if mode == "sq":
            out.append(c)
            if c == "'":
                stack.pop()
            i += 1
            continue
        if mode == "arith":
            out.append(c)
            if c == ")":
                stack.pop()
            i += 1
            continue
        if c == "$" and command.startswith("$((", i):
            out.append("$((")
            stack += ["arith", "arith"]
            i += 3
            continue
        if c == "$" and command.startswith("$(", i):
            subs.append(len(out))
            out.append("$(")
            stack.append("sub")
            i += 2
            continue
        if mode == "dq":
            out.append(c)
            if c == '"':
                stack.pop()
            i += 1
            continue
        # a command context: top, sub or paren
        if c == "$" and command.startswith(("$'", "${"), i):  # ANSI-C quotes and parameter expansions: not modelled here
            raise Raw("an expansion the scanner does not model")
        if c in "'\"":
            stack.append("sq" if c == "'" else "dq")
        elif c == "(" and mode != "top":
            stack.append("paren")
        elif c == ")" and mode != "top":
            stack.pop()
            if mode == "sub":
                subs.pop()
        elif c == "#" and (i == 0 or command[i - 1] in " \t\n;&|") and escaped != i:
            while i < n and command[i] != "\n":
                i += 1
            continue
        elif command.startswith("<<", i):
            m = DELIM.match(command, i)
            if m:
                word = re.sub(r"['\"\\]", "", m.group(2))
                quoted = any(ch in m.group(2) for ch in "'\"\\")
                rest = command[m.end():command.find("\n", m.end()) if "\n" in command[m.end():] else n]
                idiom = mode == "sub" and not rest.strip() and IDIOM_HEAD.match("".join(out[subs[-1]:]) or "")
                pending.append((m.group(1) == "-", word, quoted, bool(idiom)))
                out.append("<<HD%d" % heredocs)
                heredocs += 1
                i = m.end()
                continue
            out.append("<<")  # also a here-string `<<<`: no delimiter follows its first two characters, so it lands here
            i += 2
            continue
        out.append(c)
        i += 1
        if c == "\n" and pending:
            for dash, word, quoted, idiom in pending:
                body, i = read_body(command, i, dash, word, quoted)
                if not quoted and ("$(" in body or BACKTICK in body):
                    raise Raw("an unquoted heredoc whose body has a substitution")
                tail = IDIOM_TAIL.match(command, i) if idiom else None
                if tail:
                    del out[subs.pop():]
                    out.append(PLACEHOLDER)
                    stack.pop()
                    i = tail.end()
            pending = []
    if pending:
        raise Raw("a heredoc with no body")
    return "".join(out), heredocs


def read_body(command, i, dash, word, quoted):
    """The heredoc body that starts at command[i]: (its text, the index after its terminator line)."""
    n, lines = len(command), []
    while i < n:
        end = command.find("\n", i)
        end = n if end < 0 else end
        line, i = command[i:end], end + 1
        while not quoted and re.search(r"(?<!\\)(\\\\)*\\$", line) and i <= n:  # an unquoted body joins continuations
            end = command.find("\n", i)
            end = n if end < 0 else end
            line, i = line[:-1] + command[i:end], end + 1
        if (line.lstrip("\t") if dash else line) == word:
            return "\n".join(lines), min(i, n)
        lines.append(line)
    raise Raw("a heredoc with no terminator line")


def tokens(piece):
    """The piece's words (parens and braces trimmed), or None when it does not tokenise."""
    lex = shlex.shlex(piece.lstrip("({ \t").rstrip(")} \t"), posix=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        return None


def command_of(toks):
    """The tokens from the first word on (leading NAME=value words skipped), or [] for a piece of assignments."""
    k = 0
    while k < len(toks) and ASSIGN.match(toks[k]):
        k += 1
    return toks[k:]


def is_data(toks):
    """On the data list. A piece with a leading NAME=value word is not (that word is not a listed program), since the
    variable can name a program to run."""
    if not toks:
        return False
    rest = toks[1:]
    if toks[0] == "git" and rest[:1] == ["-C"]:
        rest = rest[2:]
    nxt = rest[0] if rest else ""
    if toks[0] == "gh":
        return nxt in GH_DATA
    head = aliasname.canonical(toks[0])
    if head == "orch-notify":
        return nxt in NOTIFY_DATA
    return head in DATA or (toks[0] == "command" and nxt in ("-v", "-V")) or (toks[0] == "git" and nxt in GIT_DATA)


def outside_single(piece, needle):
    quoted, i = False, 0
    while i < len(piece):
        if piece[i] == "\\" and not quoted:
            i += 2
            continue
        if piece[i] == "'":
            quoted = not quoted
        elif not quoted and piece.startswith(needle, i):
            return True
        i += 1
    return False


def abbreviates(arg, *full):
    """`arg` (before any `=`) is one of the long options or an abbreviation of one (git and GNU sort accept unambiguous
    prefixes): at least `--` and one more character."""
    name = arg.split("=", 1)[0]
    return len(name) >= 3 and name.startswith("--") and any(f.startswith(name) for f in full)


def option_runs_program(toks):
    """A data-list piece holding an option that names a program to run: `rg --pre`, `sort --compress-program`, `git`'s
    `--upload-pack`, `--receive-pack`, `--exec` (and `--exec-path`) or a global `-c` (config can name a program),
    `gh alias set --shell` or a `!` expansion."""
    if not toks:
        return False
    head, args = toks[0], toks[1:]
    if head == "rg":
        return any(a == "--pre" or a.startswith(("--pre=", "--hostname-bin")) for a in args)
    if head == "sort":
        return any(abbreviates(a, "--compress-program") for a in args)
    if head == "git":
        global_opts = []
        for a in args:  # the options before the subcommand; `-C <dir>` takes a value
            if not a.startswith("-"):
                break
            global_opts.append(a)
        return (any(abbreviates(a, "--upload-pack", "--receive-pack", "--exec-path", "--exec") for a in args)
                or any(a == "-c" or (a.startswith("-c") and not a.startswith("--")) or a.startswith("--config-env")
                       for a in global_opts))
    if head == "gh" and args[:2] == ["alias", "set"]:
        return any(a in ("--shell", "-s") or a.startswith("!") for a in args[2:])
    return False


ASSIGNING_EXPANSION = re.compile(r"\$\{[^}]*=")


def assigns_variable(piece, toks):
    """A data-list piece that can set a variable a later piece runs: `: ${c:=...}`, `echo ${t=...}`, `printf -v c ...`."""
    return bool(ASSIGNING_EXPANSION.search(piece)) or bool(toks and toks[0] == "printf" and "-v" in toks[1:])


def keep_raw(piece, toks=None):
    """A data-list piece that can still run something: a substitution, a process substitution or an option that names a
    program (a piece that does not tokenise is not a data-list piece at all, so it is kept without this)."""
    return ("$(" in piece or outside_single(piece, BACKTICK)
            or any(outside_single(piece, op) for op in ("<(", ">(", "=("))
            or option_runs_program(toks) or assigns_variable(piece, toks))


# The first word inside `$(` (group 1), `<(` or `>(` (group 2) or a backtick pair (group 3): the program the substitution
# starts. `$(<f)` reads a file and `$((` is arithmetic: neither has a word here. A closing backtick is consumed with its
# pair, so it opens nothing.
HEAD = r"\s*([^\s()`;&|<>'\"]+)"
SUB_HEAD = re.compile(r"\$\(" + HEAD + r"|[<>]\(" + HEAD + r"|`" + HEAD + r"[^`]*`")


def quote_at(piece, pos):
    """The quote (`'` or `"`) that piece[pos] sits inside, or None. A quote of the other kind does not open one, and a
    backslash escapes the next character outside single quotes. Quotes are read as paired, as valid shell has them."""
    quote, i = None, 0
    while i < pos:
        c = piece[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if c in "'\"" and quote in (None, c):
            quote = None if quote else c
        i += 1
    return quote


def sub_heads(piece):
    """The basenames of the first words of the substitutions in `piece` that run. Not those whose opener is escaped, or
    inside single quotes (`$(` and a backtick are text there), or inside any quotes for `<(` and `>(` (text in double
    quotes too)."""
    heads = []
    for m in SUB_HEAD.finditer(piece):
        quote = quote_at(piece, m.start())
        if quote == "'" or (quote and m.group(2)) or escaped(piece, m.start()):
            continue
        heads.append(next(g for g in m.groups() if g).rstrip("/").rsplit("/", 1)[-1])
    return heads


def is_executor(base):
    return base in EXECUTORS or base.startswith("python")


def runs_a_program(toks_per_piece):
    """The first executor among the shell words (the words the tokeniser yields, so a quoted multi-word argument is one
    word and `-m "bump node"` is not read as `node`, while a quoted `"bash"` is), or `.` as a first word; "" when none.
    A piece that does not tokenise is kept raw on its own. The heredoc bodies are already gone. A word is read by
    basename, and by the part after its last `=` (`--shell=bash`)."""
    for toks in toks_per_piece:
        for word in toks or ():
            for part in {word, word.rsplit("=", 1)[-1]}:
                base = part.rsplit("/", 1)[-1]
                if is_executor(base):
                    return base
    return "." if any(command_of(t)[:1] == ["."] for t in toks_per_piece if t is not None) else ""


def written_files(text, pieces_toks, folders=True):
    """The names (basenames) of the files the call writes: redirect targets (spaced or not), the arguments of `tee`,
    and the arguments of `cp` and `mv`, so a file reached by another path, or copied, is still linked. With `folders`,
    also the folders they are written into."""
    found = redirect_targets(text)
    for toks in pieces_toks:
        cmd = command_of(toks) if toks is not None else []
        if cmd[:1] in (["tee"], ["cp"], ["mv"]):
            found += [t for t in cmd[1:] if not t.startswith("-")]
    names = {f.rstrip("/").rsplit("/", 1)[-1] for f in found if f.rstrip("/")}
    for f in found if folders else ():  # `find scripts -exec`, `make -C dir` reach a file without its name
        names |= {part for part in f.split("/")[:-1] if part not in ("", ".", "..")}
    return names


# Files a task runner, build tool, hook manager or shell reads by convention, compared by lowercase basename. This is an
# enumeration: a convention file it misses is a known lost wait (the trade-off of keeping routine message-file writes free).
CONVENTION = frozenset("""
makefile gnumakefile justfile package.json project.json nx.json turbo.json lerna.json deno.json deno.jsonc bunfig.toml
rakefile taskfile.yml taskfile.yaml gruntfile.js gulpfile.js build.xml build.gradle build.gradle.kts settings.gradle
settings.gradle.kts pom.xml build build.bazel workspace workspace.bazel module.bazel cmakelists.txt gemfile brewfile
vagrantfile jenkinsfile earthfile dockerfile containerfile procfile setup.py setup.cfg pyproject.toml conftest.py
noxfile.py tox.ini lefthook.yml lefthook.yaml .lefthook.yml .lefthook.yaml .pre-commit-config.yaml .pre-commit-hooks.yaml
.envrc .yarnrc.yml .bazelrc
""".split())
CONVENTION_SUFFIXES = (".mk", ".config.js", ".config.cjs", ".config.mjs", ".config.ts", ".config.cts", ".config.mts")


def hooks_path(cwd):
    """The configured `core.hooksPath` of the repo at `cwd`, or "". A failure to ask raises, and the call goes raw."""
    res = subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True, text=True, cwd=cwd or None, timeout=5)
    return res.stdout.strip()


def runs_by_convention(target, hooks, cwd=None):
    """A write target a tool runs without being told its name: a build or task file (`Makefile`, `*.mk`, `justfile`,
    `package.json`...), a file in a hooks folder (`.husky/`, `.git/hooks/`, the configured `core.hooksPath`), or a glob."""
    if any(ch in target for ch in "*?["):
        return True
    parts = [x for x in target.split("/") if x not in ("", ".")]
    base = parts[-1].lower() if parts else ""
    if base in CONVENTION or base.endswith(CONVENTION_SUFFIXES):
        return True
    if ".husky" in parts or any(a == ".git" and b == "hooks" for a, b in zip(parts, parts[1:])):
        return True
    if hooks:
        want = [x for x in hooks.split("/") if x not in ("", ".")]
        if os.path.isabs(hooks) or hooks.startswith("~"):
            want = [x for x in os.path.expanduser(hooks).split("/") if x]
            full = os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(target))).split("/")
            full = [x for x in full if x]
            # a relative target is judged against the payload cwd; its tail also counts when it ends in the folder's name
            return full[:len(want)] == want or any(parts[i:i + 1] == want[-1:] for i in range(len(parts)))
        return any(parts[i:i + len(want)] == want for i in range(len(parts)))
    return False


def escaped(text, i):
    """The character at text[i] follows an odd number of backslashes."""
    n, j = 0, i - 1
    while j >= 0 and text[j] == "\\":
        n, j = n + 1, j - 1
    return n % 2 == 1


def redirect_targets(text):
    """The redirect targets (`>`, `>>`, `>|`, with or without a space) whose operator sits outside quotes, so an arrow in
    a quoted message (`-m "a -> [b]"`) is not read as a write."""
    quoted, q = [], None
    for i, c in enumerate(text):
        if q:
            if c == q and not (q == '"' and escaped(text, i)):
                q = None
        elif c in "'\"" and not escaped(text, i):
            q = c
        quoted.append(q is not None)
    return [m.group(1).strip("'\"") for m in WRITE_TARGET.finditer(text) if not quoted[m.start()]]


MOVER = re.compile(r"(?:^|[;&|\n(){`]|\$\()\s*(?:cd|pushd|popd)(?:\s|$|;|&|\|)")
MOVER_OPTS = ("--chdir", "--git-dir", "--work-tree")


def moves_directory(text, pieces_toks):
    """Anything in the call that can change the working directory or git's repo: `cd`, `pushd`, `popd` (also inside a
    subshell or a substitution), `-C`, `--chdir`, `--git-dir`, `--work-tree` (`git -C`, `env -C`...). Read anywhere in the
    call, quoted or not, whether or not it comes before the write: the wider rule is the safe side."""
    if MOVER.search(text):
        return True
    return any(t == "-C" or t.startswith(MOVER_OPTS) for toks in pieces_toks for t in (toks or ()))


def unresolvable(target):
    """A write target the hook cannot resolve against the payload's directory: a `~` or an expansion."""
    return target.startswith("~") or "$" in target or BACKTICK in target


def convention_targets(text, pieces_toks):
    """The places the call writes: redirect targets, the arguments of `tee`, the destination of `cp` and `mv`, and
    `dd`'s `of=` (reported as a glob-like wildcard, since dd can write anywhere a tool then runs)."""
    found = redirect_targets(text)
    for toks in pieces_toks:
        cmd = command_of(toks) if toks is not None else []
        args = [t for t in cmd[1:] if not t.startswith("-")]
        if cmd[:1] == ["tee"]:
            found += args
        elif cmd[:1] in (["cp"], ["mv"]) and args:
            found.append(args[-1])
        elif cmd[:1] == ["dd"] and any(t.startswith("of=") for t in cmd[1:]):
            found.append("*")
    return found


def prune(command, cwd=None):
    """(kept pieces, all pieces for `extra`, None) per spec steps 0-5, or (None, None, reason) when the call must be
    matched raw. The reason is short, generic and names the first route taken; every route has one."""
    try:
        text, heredocs = scan(command)
    except Raw as why:
        return None, None, str(why)
    every, fed, pipe = [], [], False
    for piece, sep in split_marked(text):  # `fed`: the piece may read a pipe (`|`, `|&`, and over-reading `||`)
        if piece.strip():
            if not WRAPPED.match(piece):
                every.append(piece.strip())
                fed.append(pipe or sep == "|")
            pipe = False
        else:
            pipe = pipe or sep == "|"
    toks = [tokens(p) for p in every]
    for k in range(heredocs):  # a heredoc is data only when a data-list program owns it (an idiom's owner is `cat`)
        if not re.search(r"<<HD%d(?!\d)" % k, text):
            continue
        owner = [t for p, t in zip(every, toks) if re.search(r"<<HD%d(?!\d)" % k, p)]
        if len(owner) != 1 or not is_data(owner[0]):
            return None, None, "a heredoc fed to a program that is not on the data list"
    runner = runs_a_program(toks) or next((h for p in every for h in sub_heads(p) if is_executor(h)), "")
    if runner:
        return None, None, "a word that runs a program: %s" % runner
    for p, t, f in zip(every, toks, fed):  # a piece that is not on the list may run what a pipe hands it
        if f and not is_data(t):
            return None, None, "a piece fed by | or || that is not on the data list: %s" % program_name(p)
        if PLACEHOLDER in p and not is_data(t):  # the idiom's text goes to this piece, which must only read it
            return None, None, "a commit-message idiom fed to a program that is not on the data list"
    targets = convention_targets(text, toks)
    if targets:
        if any(unresolvable(t) for t in targets):
            return None, None, "a write to a target with ~ or an expansion"
        if moves_directory(text, toks) and any(t != "/dev/null" for t in targets):  # the cwd no longer names the repo
            return None, None, "a write in a call that changes directory"
        if "hookspath" in text.lower():  # the call may set the hooks folder itself
            return None, None, "the call mentions core.hooksPath"
        hooks = hooks_path(cwd)
        for t in targets:
            if runs_by_convention(t, hooks, cwd):
                return None, None, "a write to a file a tool runs by convention: %s" % t
    files = written_files(text, toks)
    leaves = written_files(text, toks, folders=False)  # a substitution runs a file, not a folder
    for p in every:  # a substitution runs its first word even in a data program's arguments
        for head in sub_heads(p):
            if head in leaves:
                return None, None, "a substitution runs a file the call writes: %s" % head
    for p, t in zip(every, toks):
        words = {w.rstrip("/").rsplit("/", 1)[-1] for w in (t if t is not None else p.split())}
        hit = (files & words) | {w for w in words if any(g in w for g in "*?[") and any(fnmatch.fnmatchcase(f, w) for f in files)}
        if hit and not is_data(t):
            return None, None, "a later piece names a file or folder the call writes: %s" % sorted(hit)[0]
    return [p for p, t in zip(every, toks) if keep_raw(p, t) or not is_data(t)], every, None


def program_name(piece):
    """The piece's program, for a reason: its first blank-separated word that is not a NAME=value assignment, by basename.
    An assignment can hold a secret and the reason goes to stderr, so it is never printed. The piece may not tokenise."""
    for word in piece.split():
        if not ASSIGN.match(word):
            return word.rsplit("/", 1)[-1]
    return ""


def analyse_why(command, cwd=None):
    """(kept pieces, all pieces for `extra`, reason). The reason is None unless the call was matched raw; then both lists
    are `pieces(command)` of the original text. A bug in the new passes is a raw match with its own reason, so
    an error there costs a wait and never removes one. This is the only place that decides raw."""
    try:
        kept, every, reason = prune(command, cwd)
    except Exception as exc:
        kept, every, reason = None, None, "an error in the match pass (%s)" % type(exc).__name__
    if reason is not None:
        parts = pieces(command)
        return parts, parts, reason
    return kept, every, None


def analyse(command, cwd=None):
    """(kept pieces, all pieces for `extra`): `analyse_why` without the reason."""
    return analyse_why(command, cwd)[:2]


OPENER = re.compile(r"(\$\(|\(|`|[\"'\\])")


def open_lead_in(text):
    """The text with a blank after every `$(`, `(`, backtick, double quote, single quote and backslash. `names-nx` wants
    a blank, a `/` or a line start before the word nx, so a run written straight after an opener or a quote
    (`bash -c "nx build"`) is invisible to it as it stands."""
    return OPENER.sub(r"\1 ", text)


# Where a part of a line ends: the characters that end a command, read inside quotes too. A bracket or a backtick is not
# one (a scope like `fix(nx)` stays whole), and neither is a quote (a quoted "nx" stays joined to its quotes).
CUT = re.compile(r"[;&|]")


OPENING = re.compile(r"[$<>]\(")
# A part that ends in the bare word nx: no arguments, so it prints help and holds no lane worth waiting for.
BARE_NX = re.compile(r"(?:^|[\s/\"'=])nx(?:@\S*|[.]js)?$")


def usable(part):
    """A cut part worth handing on: not one that opens a substitution it does not close (it could name Nx and lose the
    words that say which target runs), and not one that ends in a bare nx (a regex or a sentence that has `nx`
    before a separator)."""
    part = part.strip()
    return bool(part) and len(OPENING.findall(part)) <= part.count(")") and part.count(BACKTICK) % 2 == 0 \
        and not BARE_NX.search(part)


# A wrapper runs its payload: `bash -c "<payload>"`, `ssh host <payload>`, `( <payload> )`. Unwrapping gives the payload
# typed on its own, judged as any bare command is: its data pieces are skipped (`bash -c "echo nx build"` runs no build),
# and its runs are read by `names-nx`.
SHELLS = frozenset(("bash", "sh", "zsh"))
SHELL_ARG_OPTS = frozenset(("-o", "+o", "-O", "+O"))
SHELL_FLAGS = frozenset(("--login", "--noprofile", "--norc", "--posix"))
SSH_VALUE_LETTERS = frozenset("BbcDEeFIiJLlmOoPpQRSWw")  # OpenSSH's option letters that take a value
REDIRECT = re.compile(r"^(\d*|&)(>>?|<|>&|<&|>\||&>>?)(.*)$")
UNWRAP_DEPTH = 4
# a word nx anywhere in a dropped word, read more broadly than `nxtargets.is_nx` judges one word (`-oX=nx`, a
# store path `nx@1/x`): a dropped word it matches keeps the wrapper whole, judged as written
NX_WORD = re.compile(r"(?:^|[\s/\"'=])nx(?:@\S*|[.]js)?(?=\s|$)")
RUNS_HERE = re.compile(r"\$\(|`|<\(|>\(")


class Whole(Exception):
    """The wrapper is left whole: text the unwrap would drop could run something on this machine."""


def runs_here(word):
    """A word the unwrap drops that this machine would still run, or that names nx (a substitution, a backtick, a
    process substitution, a word nx): `ssh -o "ProxyCommand ..."` and `> "$(...)"` run here, not in the payload."""
    return bool(RUNS_HERE.search(word) or NX_WORD.search(word))


def strip_redirects(toks):
    """(the words without their redirections, the output redirections as text). A redirection that reads (`<`, `<<<`) or
    whose target runs here leaves the wrapper whole. A bare operator at the end had its target cut off at a separator
    (`2>&1` split at `&`)."""
    words, redirs, i = [], [], 0
    while i < len(toks):
        m = REDIRECT.match(toks[i])
        if not m or i == 0:
            words.append(toks[i])
            i += 1
            continue
        if "<" in m.group(2):
            raise Whole("an input redirection")
        if m.group(3):
            target, i = m.group(3), i + 1
        elif i + 1 < len(toks):
            target, i = toks[i + 1], i + 2
        else:
            target, i = "", i + 1
        if runs_here(target):
            raise Whole("a redirection target that runs here")
        redirs.append(m.group(1) + m.group(2) + (target if target.startswith("&") or not target else shlex.quote(target)))
    return words, redirs


def shell_payload(toks):
    """(the words the unwrap drops, the payload) of `bash|sh|zsh <flags> -c <string>`, or None. Words after the string are
    positional arguments the string can run (`"$@"`), so then it is not one."""
    if os.path.basename(toks[0]) not in SHELLS:
        return None
    i = 1
    while i < len(toks):
        word = toks[i]
        if word in SHELL_ARG_OPTS:
            i += 2
        elif word in SHELL_FLAGS:
            i += 1
        elif re.match(r"^-[A-Za-z]+$", word):
            if "c" in word[1:]:
                return (toks[1:i + 1], toks[i + 1]) if i + 2 == len(toks) else None
            i += 1
        else:
            return None
    return None


def ssh_payload(toks):
    """(the words the unwrap drops, the remote command) of `ssh <options> [--] host <words>`, or None. ssh joins the remote
    words with blanks, as the remote shell reads them. A remote command that starts with `-` is an option OpenSSH reads
    after the host."""
    if os.path.basename(toks[0]) != "ssh":
        return None
    i = 1
    while i < len(toks):
        word = toks[i]
        if word == "--":
            i += 1
            break
        if not word.startswith("-") or len(word) == 1:
            break
        for j, ch in enumerate(word[1:], 1):
            if ch in SSH_VALUE_LETTERS:
                if not word[j + 1:]:
                    i += 1  # the option's value is the next word
                break
        i += 1
    if i >= len(toks) - 1:
        return None
    if toks[i + 1].startswith("-"):
        raise Whole("ssh options after the host")
    return toks[1:i + 1], " ".join(toks[i + 1:])


def group_payload(line):
    """(the output redirections after it, the text inside) of one `( ... )` group that is the whole line, or None."""
    text = line.strip()
    if not text.startswith("("):
        return None
    depth, quote, i = 0, None, 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "\\":
            i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                rest, redirs = text[i + 1:].strip(), []
                if rest:
                    try:
                        words, redirs = strip_redirects(["x"] + shlex.split(rest))
                    except ValueError:
                        return None
                    if words != ["x"]:
                        return None
                return redirs, text[1:i]
        i += 1
    return None


def payload_of(line):
    """(the text a wrapper line runs, the wrapper's output redirections), or None when the line is not a wrapper."""
    if "$'" in line or '$"' in line:
        raise Whole("shlex does not read $'...' or $\"...\" quoting as the shell does")
    got = group_payload(line)
    if got is not None:
        return got[1], got[0]
    try:
        toks = shlex.split(line)
    except ValueError:
        return None
    toks, redirs = strip_redirects(toks) if toks else ([], [])
    if not toks:
        return None
    got = shell_payload(toks) or ssh_payload(toks)
    if got is None:
        return None
    dropped, payload = got
    if any(runs_here(word) for word in dropped):
        raise Whole("a dropped word runs here")
    if redirs and "#" in payload:
        raise Whole("a comment in the payload would swallow the redirections put back on it")
    return payload, redirs


def lone(kept):
    """The kept pieces without a lone `1` or `2`: the digit `2>&1` leaves when the call is split at `&`."""
    return [k for k in kept if k.strip() not in ("1", "2")]


def unwrap(line, cwd=None, depth=0):
    """The lines a wrapper line stands for: its payload's kept pieces, each unwrapped in turn. `[line]` when it is not a
    wrapper, when text the unwrap would drop could run here, when the nesting is deeper than UNWRAP_DEPTH, or when a
    piece ends in a bare nx (`names-nx` then reads the line whole). The payload is a command of its own:
    `analyse_why` judges it with the call's directory and the wrapper's output redirections put back on it, so a write to
    a hooks folder or a build file is judged as typed bare. Only a lone kept piece is unwrapped (`name_lines`)."""
    if depth >= UNWRAP_DEPTH:
        return [line]
    try:
        got = payload_of(line)
    except Whole:
        return [line]
    if got is None:
        return [line]
    payload, redirs = got
    kept = analyse_why(payload + "".join(" " + r for r in redirs), cwd)[0]
    out = []
    for piece in kept:
        for under in unwrap(piece.strip(), cwd, depth + 1) if len(lone(kept)) == 1 else [piece.strip()]:
            if BARE_NX.search(under.strip()):
                return [line]
            out.append(under)
    return out


def name_lines(kept, cwd=None):
    """The lines handed to `names-nx`: the kept lines, a copy of each with the blanks put in, and the parts of both cut at
    `CUT`. All go: `names-nx` holds when any line holds, so with the originals present every copy and part only ever adds
    a wait. The parts let `nx_wait_ignore` drop an ignored run inside one quoted string while a build beside it still
    waits. A failure making a set leaves the rest.

    A wrapper line (`unwrap`) is first replaced by its payload's lines, but only when it is the call's one kept piece: the
    outer call can run what a payload prints or writes (`bash -c "echo nx build" | sh`), and then the payload is not judged
    alone. A wrapper line is the one thing replaced rather than added to. A failure unwrapping keeps the lines as they are,
    so an error costs a wait and never removes one."""
    try:
        if len(lone(kept)) == 1:
            kept = [line for k in kept for line in unwrap(k, cwd)]
    except Exception:  # the unwrap only removes waits: without it the match is the lines as they are
        pass
    lines = list(kept)
    try:
        lead = [open_lead_in(k) for k in kept]
    except Exception:  # the copies only add waits: without them the match is the originals' alone
        lead = []
    lines += lead
    try:
        lines += [part.strip() for k in list(kept) + lead if CUT.search(k) for part in CUT.split(k) if usable(part)]
    except Exception:  # the parts only add waits
        pass
    return lines


SUBPART = re.compile(r"[;&|()`'\"<>]|\$\(")  # the finer cut for a line the ignore matches: substitutions and quoted text too


def _grep(args, lines):
    """(exit status, output lines) of `grep -a <args>` over `lines`, as bytes so odd characters cannot raise."""
    res = subprocess.run(["grep", "-a"] + args, input="\n".join(lines).encode("utf-8", "replace"),
                         capture_output=True, timeout=10)
    return res.returncode, res.stdout.decode("utf-8", "replace").splitlines(), res.stderr.decode("utf-8", "replace").strip()


def drop_ignored(lines, ignore):
    """`lines` minus what the extended regex `ignore` (the `nx_wait_ignore` setting) covers. Empty or blank ignores
    nothing. `grep -E` reads it, the same reader the hook's extra match uses, so one regex dialect serves both settings.
    A line it does not match is kept whole. A line it matches is cut at `;`, `&`, `|`, parentheses, backticks, quotes and
    redirections, and only the parts it does not match are kept: a line holding an ignored run beside another run
    (`echo $(a) $(b)`) keeps the other run's part, so an ignored run never hides a heavy one. A failure running `grep`
    keeps every line: the setting is then not applied, and an unapplied setting only costs a wait.
    Raises ValueError for a regex `grep` rejects."""
    if not ignore or not ignore.strip():
        return list(lines)
    flat = [part for line in lines for part in line.split("\n")]
    try:
        code, rest, err = _grep(["-Ev", "--", ignore], flat)
        if code == 2:
            raise ValueError(err or "invalid regular expression")
        rest = rest if code == 0 else []
        code, hit, _err = _grep(["-E", "--", ignore], flat)
        if code != 0:
            return rest
        parts = [part.strip() for line in hit for part in SUBPART.split(line) if part.strip()]
        code, left, _err = _grep(["-Ev", "--", ignore], parts)
        return rest + (left if code == 0 else [])
    except (OSError, subprocess.SubprocessError):
        return list(lines)


def check_ignore(ignore):
    """Raise ValueError unless `ignore` is a regex `grep` reads and one that does not match every command (`a|`, `.*`,
    `^` would bypass the lane for every call). Empty or blank is fine: it ignores nothing."""
    if not ignore or not ignore.strip():
        return
    drop_ignored([], ignore)
    if not drop_ignored(["x"], ignore) and not drop_ignored([" "], ignore):
        raise ValueError("it matches every command, the empty one included")

"""Which raw destructive `superset`/`paradev` verbs a Bash call runs: the detector of the close guard hook.

`destructive(command) -> (pairs, raw_reason)`. `pairs` is a list of `Pair(group, verb, form)`: the destructive
group+verb pairs the call runs (`panes close`, `terminals close`, `workspaces archive`, `workspaces delete`,
`sessions close`, `workspaces restart|sleep`, `hosts remove`, `environments replace|save`, and the top-level `stop`), with
the `orch-close` form that does the same when the words parse (`form` is None for the verbs the partner runs; `FORMED`
names the pairs that have one). `workspaces delete` is its own verb, never read as the archive: it removes the worktree
folder with any uncommitted changes and cannot be restored, where the archive keeps the folder, and nothing in
`orch-close` deletes. `raw_reason` is None when
every pair was read from parsed shell words, else the reason the whole call text was read raw (the same shape as the
Nx wait hook's "matched raw because"): then `pairs` holds what the raw text read named. A pair with `-h` or `--help`
among its words is not destructive.

Three passes, the Nx wait hook's design (docs/design.md, docs/platform-notes.md § Close guard hook):
1. A word test: a call without the word `superset` or `paradev` (not preceded by `.`) is allowed at once, so the path
   `~/.paradev/...` and a long word that merely contains the name cost nothing.
2. The parsed path: `shellsplit` cuts the call at `&&`, `||`, `;`, `|`, `&` and newlines outside quotes, unwraps
   `bash -c`/`-lc`/`-ic`, and reads each piece's program word (assignments, `env`, `nohup`, `command`, `time` and shell
   keywords skipped), then the group, then the verb, options skipped. Substitutions (`$(...)`, backticks, `<(...)`) are
   read as commands of their own, wherever they sit.
3. The raw fallback: when the call holds something that can run text the parse did not read (a shell it cannot unwrap, a
   pipe into one, `xargs`, `find -exec`, `eval`, `sudo`, `timeout`, `watch`, `script`, `trap`, `source`, an inline
   interpreter, a heredoc fed to a program that is not data, a substitution or variable in program position, an
   expansion the scanner does not model) AND its whole text holds a destructive pair, the call is refused raw. A heredoc
   body owned by a data program (`cat > f <<'EOF'`) stays data.

It does no I/O. What it cannot see is in the hook's docstring and docs/platform-notes.md § Close guard hook.
"""
from __future__ import annotations

import collections
import os
import re

import shellsplit

PROGRAMS = frozenset(("superset", "paradev"))
# The word test of pass 1. Not preceded by `.` or a word character, so `.paradev/` and `xsuperset` do not match.
FAST = re.compile(r"(?<![.\w])(superset|paradev)\b")

GROUPS = {"panes": "panes", "terminals": "terminals", "term": "terminals", "workspaces": "workspaces",
          "ws": "workspaces", "sessions": "sessions", "hosts": "hosts", "environments": "environments"}
VERBS = {"close": "close", "archive": "archive", "delete": "delete", "restart": "restart", "sleep": "sleep",
         "remove": "remove", "replace": "replace", "save": "save"}
DESTRUCTIVE = frozenset((("panes", "close"), ("terminals", "close"), ("workspaces", "archive"), ("workspaces", "delete"),
                         ("workspaces", "restart"), ("workspaces", "sleep"), ("sessions", "close"),
                         ("hosts", "remove"), ("environments", "replace"), ("environments", "save")))
FORMED = frozenset((("panes", "close"), ("terminals", "close"), ("workspaces", "archive")))  # the pairs `form_for` forms
VALUE_OPTS = frozenset(("--api-key",))  # the global options that take a value
FORM_VALUE_OPTS = frozenset(("--api-key", "--workspace", "--pane", "--terminal", "--host"))
HELP = frozenset(("-h", "--help"))
# `\Z`, not `$`: `$` also matches before a final newline, which would carry a line break into a printed id.
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}\Z")
MAX_DEPTH = 6

# Words that start a command position without being a program.
KEYWORDS = frozenset(("do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "(", ")", "function"))
FUNCTION_DEF = re.compile(r"^[A-Za-z_][\w.-]*\(\)\{?$")
# Wrappers read through to the program they run.
TRANSPARENT = frozenset(("nohup", "command", "exec", "builtin", "time", "noglob", "nice"))
# Programs that can run text the parse did not read, whatever their arguments.
ALWAYS_RAW = frozenset(("eval", "xargs", "parallel", "watch", "script", "trap", "sudo", "timeout", "source", ".", "dash",
                        "ksh", "fish", "npx", "bunx", "pnpm", "yarn", "uv", "setsid", "stdbuf", "caffeinate"))
INTERPRETERS = frozenset(("node", "ruby", "perl", "php"))
INLINE_FLAGS = frozenset(("-c", "-e", "-E", "-", "-p", "-pe", "-ne", "--eval"))
FIND_EXEC = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
# Programs whose arguments and heredoc bodies are data: they print, list, copy, search or file it and never run what they
# are given. The core's two that take a report or a question on stdin are here under both their names. A substitution in
# an unquoted heredoc is run by the shell, so `shellsplit.scan` sends that call to the raw read whoever owns the body.
DATA = frozenset("cat tee echo printf grep rg head tail wc sort uniq diff jq ls "
                 "orch-inbox orc-inbox orch-questions orc-questions".split())

Pair = collections.namedtuple("Pair", "group verb form")


def pair_name(pair):
    return pair.group + (" " + pair.verb if pair.verb else "")


def skip_options(args, i):
    """The index of the first word at or after `i` that is not a global option (`--json`, `--quiet`, `--api-key <v>`, any
    other option)."""
    while i < len(args) and args[i].startswith("-") and args[i] not in HELP:
        i += 2 if args[i] in VALUE_OPTS else 1
    return i


def option_values(rest):
    """({--workspace|--pane|--terminal: value}, [positional words], keep_terminal) of the words after a verb."""
    values, words, keep, i = {}, [], False, 0
    while i < len(rest):
        word = rest[i]
        name, eq, value = word.partition("=")
        if word == "--keep-terminal":
            keep = True
        elif name in FORM_VALUE_OPTS and eq:
            values[name] = value
        elif word in FORM_VALUE_OPTS:
            if i + 1 < len(rest):
                values[word] = rest[i + 1]
            i += 1
        elif not word.startswith("-"):
            words.append(word)
        i += 1
    return values, words, keep


def literal(value, placeholder):
    return value if isinstance(value, str) and ID.match(value) else placeholder


def form_for(group, verb, rest):
    """The `orch-close` command that does what the raw pair does, or None for a verb the partner runs. Only a literal id
    that matches `ID` is copied; anything else is a placeholder, so no other command text reaches the form."""
    values, words, keep = option_values(rest)
    base = "orch-close --dir <records> --token <yours>"
    if (group, verb) == ("panes", "close"):
        return "%s --workspace %s --pane %s%s" % (base, literal(values.get("--workspace"), "<id>"),
                                                  literal(values.get("--pane"), "<id>"),
                                                  " --keep-terminal" if keep else "")
    if (group, verb) == ("terminals", "close"):
        return "%s --workspace %s --terminal %s" % (base, literal(values.get("--workspace"), "<id>"),
                                                    literal(values.get("--terminal"), "<id>"))
    if (group, verb) == ("workspaces", "archive"):
        # `archive` takes several ids: one command each, so none is dropped from the form.
        return "; ".join("%s --archive %s" % (base, literal(w, "<id>")) for w in (words or [None]))
    return None


def parse_pair(args):
    """The Pair the words after a program word run, or None: no destructive pair, or a help request."""
    if any(a in HELP for a in args):
        return None
    i = skip_options(args, 0)
    if i >= len(args):
        return None
    if args[i] == "stop":
        return Pair("stop", "", None)
    group = GROUPS.get(args[i])
    if group is None:
        return None
    j = skip_options(args, i + 1)
    verb = VERBS.get(args[j]) if j < len(args) else None
    if verb is None or (group, verb) not in DESTRUCTIVE:
        return None
    return Pair(group, verb, form_for(group, verb, args[j + 1:]))


# --- the raw text read ---------------------------------------------------------------------------------------------

GLOBAL = r"(?:\s+(?:--json|--quiet|--api-key(?:=|\s+)\S+))*"
# Words may be split by quotes and commas too (`["superset", "panes", "close"]` in an interpreter's argument list).
SEP = r"[\s\"',\[\]]+"
PAIR_TEXT = re.compile(r"(?<![\w.-])(" + "|".join(GROUPS) + r")" + GLOBAL + SEP + "(" + "|".join(VERBS) + r")(?![\w-])")
STOP_TEXT = re.compile(r"(?<![.\w])(?:superset|paradev)['\"]?" + GLOBAL + SEP + r"stop(?![\w-])")
HELP_TEXT = re.compile(r"(?<![\w-])(?:-h|--help)(?![\w-])")
CLAUSE_END = re.compile(r"[;|&\n\"'`)]")


def helps(text, end):
    """The words after a pair (up to the end of its clause) hold `-h` or `--help`."""
    tail = text[end:end + 300]
    cut = CLAUSE_END.search(tail)
    return bool(HELP_TEXT.search(tail[:cut.start()] if cut else tail))


def raw_pairs(text):
    """The destructive pairs the whole call text names, read as plain words. Not a parse: it decides a refusal only for a call
    that holds something that can run text (pass 3)."""
    found = []
    for m in PAIR_TEXT.finditer(text):
        group, verb = GROUPS[m.group(1)], VERBS[m.group(2)]
        if (group, verb) in DESTRUCTIVE and not helps(text, m.end()):
            found.append(Pair(group, verb, None))
    for m in STOP_TEXT.finditer(text):
        if not helps(text, m.end()):
            found.append(Pair("stop", "", None))
    return found


# --- the parsed path -----------------------------------------------------------------------------------------------

OPEN = re.compile(r"\$\((?!\()|[<>]\(|`")


def substitutions(text):
    """The texts of the substitutions in `text` that run: `$(...)`, backticks, `<(...)`, `>(...)`, outermost first (each is
    read in turn, so a nested one is found then). Not one inside single quotes or after a backslash, and `<(`/`>(` are
    text inside double quotes. An unclosed one runs to the end of the text."""
    out, pos = [], 0
    while True:
        m = OPEN.search(text, pos)
        if not m:
            return out
        quote = shellsplit.quote_at(text, m.start())
        if quote == "'" or shellsplit.escaped(text, m.start()) or (quote and m.group()[0] in "<>"):
            pos = m.end()
            continue
        if m.group() == "`":
            end = m.end()
            while end < len(text) and not (text[end] == "`" and not shellsplit.escaped(text, end)):
                end += 1
            out.append(text[m.end():end])
            pos = end + 1
            continue
        depth, end, q = 1, m.end(), None
        while end < len(text):
            c = text[end]
            if q:
                if c == "\\" and q == '"':
                    end += 1
                elif c == q:
                    q = None
            elif c in "'\"":
                q = c
            elif c == "\\":
                end += 1
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        out.append(text[m.end():end])
        pos = end + 1


def skip_env(words):
    """`env`'s words after the program: options and NAME=value words dropped. None when `-S` (a string it splits and runs)."""
    i = 0
    while i < len(words):
        w = words[i]
        if w == "-S" or w.startswith("--split-string"):
            return None
        if w in ("-u", "-C", "--unset", "--chdir"):
            i += 2
        elif w.startswith("-") or shellsplit.ASSIGN.match(w):
            i += 1
        else:
            break
    return words[i:]


def strip_head(cmd):
    """(the words from the program word on, reason). Keywords, function definitions and the transparent wrappers are read
    through. The reason is set when a wrapper hides the program (`env -S`)."""
    while cmd:
        word = cmd[0]
        base = os.path.basename(word)
        if word in KEYWORDS or FUNCTION_DEF.match(word):
            cmd = cmd[1:]
        elif base == "env":
            cmd = skip_env(cmd[1:])
            if cmd is None:
                return [], "env -S"
        elif base in TRANSPARENT:
            cmd = cmd[1:]
            while cmd and cmd[0].startswith("-"):
                cmd = cmd[2:] if base == "nice" and cmd[0] == "-n" else cmd[1:]
        else:
            break
    return cmd, None


REDIRECT = re.compile(r"^\d*[<>]+&?(?!\()(.*)$")


def drop_redirects(words):
    """`words` without redirections (`2>/dev/null`, `>&2`, `> file`): they sit anywhere in a command and are not its program,
    group or verb."""
    out, skip = [], False
    for w in words:
        if skip:
            skip = False
        elif REDIRECT.match(w):
            skip = not REDIRECT.match(w).group(1)  # a bare operator takes the next word as its target
        else:
            out.append(w)
    return out


def owns_text(piece, toks):
    """The piece feeds text to what it runs: a heredoc or a here-string."""
    return "<<" in piece


class Walk(object):
    """The state of one call's read: parsed pairs and the reasons the text must be read raw."""

    def __init__(self):
        self.pairs = []
        self.reasons = []

    def raw(self, reason):
        if reason not in self.reasons:
            self.reasons.append(reason)

    def add(self, pair):
        if pair is not None and pair not in self.pairs:
            self.pairs.append(pair)

    def text(self, command, depth):
        if depth > MAX_DEPTH:
            self.raw("nesting deeper than %d" % MAX_DEPTH)
            return
        bodies = []
        try:
            clean, _count = shellsplit.scan(command, bodies)
        except shellsplit.Raw as why:
            self.raw(str(why))
            return
        pieces = [p for p, _sep in shellsplit.split_marked(clean) if p.strip()]
        toks = [shellsplit.tokens(p) for p in pieces]
        for k, body in bodies:  # a heredoc body is data only when a data program owns it
            tag = re.compile(r"<<HD%d(?!\d)" % k)
            owner = [t for p, t in zip(pieces, toks) if tag.search(p)]
            head = strip_head(shellsplit.command_of(owner[0]))[0] if len(owner) == 1 and owner[0] else []
            base = os.path.basename(head[0]) if head else ""
            if base in DATA:
                continue
            if base in shellsplit.SHELLS and shellsplit.shell_payload(head) is None:
                self.text(body, depth + 1)  # a shell reads the body as commands
            else:
                self.raw("a heredoc fed to a program that is not on the data list")
        for piece, tok in zip(pieces, toks):
            self.piece(piece, tok, depth)

    def piece(self, piece, toks, depth):
        for inner in substitutions(piece):
            self.text(inner, depth + 1)
        if toks is None:
            self.raw("a piece the tokeniser cannot read")
            return
        cmd, why = strip_head(drop_redirects(shellsplit.command_of(toks)))
        if why:
            self.raw(why)
        if not cmd:
            return
        first = cmd[0]
        if "$" in first or shellsplit.BACKTICK in first or first.startswith(("(", "<", ">")):
            self.raw("a substitution or variable in program position")
            return
        base = os.path.basename(first)
        if base in PROGRAMS:
            self.add(parse_pair(cmd[1:]))
        elif base in shellsplit.SHELLS:
            got = shellsplit.shell_payload(cmd)
            if got is None:
                self.raw("a shell the splitter cannot unwrap: %s" % base)
            else:
                self.text(got[1], depth + 1)
        elif base in ALWAYS_RAW:
            self.raw("a word that runs a program: %s" % base)
            if base == "eval":
                self.text(" ".join(cmd[1:]), depth + 1)
        elif base == "find" and any(w in FIND_EXEC for w in cmd[1:]):
            self.raw("a word that runs a program: find -exec")
        elif (base.startswith("python") or base in INTERPRETERS) and (owns_text(piece, toks) or any(w in INLINE_FLAGS for w in cmd[1:])):
            self.raw("an inline interpreter: %s" % ("python" if base.startswith("python") else base))


def destructive(command):
    """(pairs, raw_reason): see the module docstring."""
    if not isinstance(command, str) or not FAST.search(command):
        return [], None
    walk = Walk()
    walk.text(command, 0)
    pairs, reason = list(walk.pairs), None
    if walk.reasons:
        seen = {pair_name(p) for p in pairs}
        added = [p for p in raw_pairs(command) if pair_name(p) not in seen]
        if added:  # the text names a pair the parse did not: the call is refused on the raw read
            reason = walk.reasons[0]
            pairs += added
    return pairs, reason

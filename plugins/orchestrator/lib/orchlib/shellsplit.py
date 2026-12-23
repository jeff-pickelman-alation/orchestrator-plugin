"""The shell splitter the kill guard reads a Bash call with: a copy of the splitting functions of `orchestrator-paradev`'s
`lib/shellsplit.py` (itself a copy of `orchestrator-nx`'s `lib/nxmatch.py`; the plugins install separately, so the code is
copied, not imported). `tests/test_kill_guard_verbs.py` holds the copy equal to the paradev one on shared cases.

One departure from the Nx original, additive: `scan` takes an optional `bodies` list and appends `(heredoc index, body)` for
every heredoc it removes, so the caller can read a body owned by a program that is not data. Without `bodies` it is the
original.
"""
from __future__ import annotations

import os
import re
import shlex

PLACEHOLDER = "HEREDOC_TEXT"
BACKTICK = chr(96)
# `<<` or `<<-`, optional blanks, then one word of bare characters, '...', "..." and \x parts
DELIM = re.compile(r"<<(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s'\"\\;|&()<>])+)")
IDIOM_HEAD = re.compile(r"^\$\(cat[ \t]+$")
IDIOM_TAIL = re.compile(r"[ \t\r\n]*\)")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# The first word inside `$(` (group 1), `<(` or `>(` (group 2) or a backtick pair (group 3): the program the substitution
# starts. `$(<f)` reads a file and `$((` is arithmetic: neither has a word here. A closing backtick is consumed with its
# pair, so it opens nothing.
HEAD = r"\s*([^\s()`;&|<>'\"]+)"
SUB_HEAD = re.compile(r"\$\(" + HEAD + r"|[<>]\(" + HEAD + r"|`" + HEAD + r"[^`]*`")
# A wrapper runs its payload: `bash -c "<payload>"`, `ssh host <payload>`, `( <payload> )`. Unwrapping gives the payload
# typed on its own, judged as any bare command is.
SHELLS = frozenset(("bash", "sh", "zsh"))
SHELL_ARG_OPTS = frozenset(("-o", "+o", "-O", "+O"))
SHELL_FLAGS = frozenset(("--login", "--noprofile", "--norc", "--posix"))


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


class Raw(Exception):
    """The scanner cannot prove a heredoc body is data: the call is matched raw (its original text through `pieces`)."""


def scan(command, bodies=None):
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
            for at, (dash, word, quoted, idiom) in enumerate(pending):
                body, i = read_body(command, i, dash, word, quoted)
                if bodies is not None:
                    bodies.append((heredocs - len(pending) + at, body))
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


def escaped(text, i):
    """The character at text[i] follows an odd number of backslashes."""
    n, j = 0, i - 1
    while j >= 0 and text[j] == "\\":
        n, j = n + 1, j - 1
    return n % 2 == 1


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


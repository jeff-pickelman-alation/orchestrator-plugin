"""The argument helpers the bin scripts share: `Parser`, the `type=` callables (`nonneg_int`, `positive_int`,
`poll_seconds`) and `records_dir`, called from a handler. This is the one module in `lib/` that may use argparse: a bin
script's argument checks live here once instead of in each script. Its `orchlib` imports are inside the helpers that
need them, so a bin that only builds a parser (the prerequisites checker must run on a broken install) loads argparse
and os only."""
import argparse
import os

MAX_POLL_SECONDS = 86400


class Parser(argparse.ArgumentParser):
    """Bad input is one line on stderr and exit 2, as the CLI rule says; argparse's own usage block is dropped (--help
    still prints it). Subparsers inherit the class (`add_subparsers` defaults `parser_class` to it), and a subcommand
    parser reports its own errors under its own prog, so `tool sub: ...`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._subcommand_actions = []

    def add_subparsers(self, **kwargs):
        action = super().add_subparsers(**kwargs)
        if action.metavar is None:
            self._subcommand_actions.append(action)
        return action

    def parse_known_args(self, args=None, namespace=None):
        # A missing subcommand is reported by the action's name, so a name that lists the choices tells the caller what
        # to type. It is rebuilt on every parse, after the add_parser calls, from the choices as they stand; a metavar
        # the caller passed is never touched.
        for action in self._subcommand_actions:
            action.metavar = "{%s}" % ",".join(action.choices)
        return super().parse_known_args(args, namespace)

    def error(self, message):
        self.exit(2, "%s: %s\n" % (self.prog, " ".join(str(message).split())))


def nonneg_int(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return value


def positive_int(text):
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def poll_seconds(text):
    """A poll interval: a positive number of seconds, at most a day. Zero would spin, and a negative, non-finite or
    larger one makes the sleep itself fail."""
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None or not (0 < value <= MAX_POLL_SECONDS):
        raise argparse.ArgumentTypeError("must be a number of seconds above 0 and at most %d, got %r"
                                         % (MAX_POLL_SECONDS, text))
    return value


def scan_root(text, flag="--root"):
    """The records root a finder scans: `text` (the flag's value) as an absolute directory, else the policy's
    `records-root`. None when there is no such directory and none was given; address.BadInput when one was given and
    is not a directory."""
    from orchlib import questioncount
    if text is None:
        return questioncount.records_root(os.environ)
    return given_dir(text, flag)


def given_dir(text, flag):
    """The absolute path of a directory flag the user gave; address.BadInput (exit 2 in the scripts) when it is not a
    directory. A flag the user typed wrong is refused, never treated as absent."""
    from orchlib import address
    path = os.path.abspath(text)
    if not os.path.isdir(path):
        raise address.BadInput("%s is not a directory: %s" % (flag, text))
    return path


def records_dir(text):
    """The absolute path of the `--dir` the user gave; address.BadInput (exit 2 in the scripts) when it is not a directory."""
    return given_dir(text, "--dir")


def own_session_and_data(session_flag, data_dir_flag, env, script):
    """`(session, data dir, own)` for a command that acts on a session's own mark (`orch-mark`, `orch-unmark`): the
    session is `--session`, else `$CLAUDE_CODE_SESSION_ID`, and inside a session only that one; the data dir and `own`
    are `pointer.own_data_dir`'s. ValueError (one line; exit 2 in the scripts) otherwise."""
    from orchlib import config, pointer, sessionstate
    try:
        session = config.own_session(session_flag, env)
    except ValueError as exc:
        raise ValueError("%s; a session marks, unmarks, registers and reads only itself" % exc)
    if not sessionstate.is_session_id(session):
        raise ValueError("no usable session id: pass --session <id> or run it inside a session")
    data_dir, own = pointer.own_data_dir(data_dir_flag, env, script)
    if not data_dir:
        raise ValueError("cannot find the plugin data dir; pass --data-dir <dir>")
    return session, data_dir, own

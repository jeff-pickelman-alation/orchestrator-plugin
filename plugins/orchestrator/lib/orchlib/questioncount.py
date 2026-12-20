"""The footer's view of the open questions. Light on purpose: it runs on every status-line render.

It reads the policy's `records-root` and `ask-mode` (one read), lists each domain's `questions/open/` and reads
each `ORCHESTRATOR` address file, and in the orchestrator's own pane lists its `waiting/` (the seats waiting on the
partner); it opens no question file and takes no lock. It imports only `calendar`, `json`, `os`, `re`, `stat`, `sys`,
`time`, `orchlib.config`, `orchlib.private` and `orchlib.seatwait`, so a status line never pays for (or breaks on) the
lock, the inbox, the roster or the policy writer. One exception, paid only while some address reads `reseating`:
`orchlib.address`, for the bound arithmetic (`address.stalled`), which has one home. Its
address reader is its own and small; `tests/test_question_count.py` holds it to `address.parse` on shared fixtures.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import stat
import sys
import time

from . import config, private, seatwait

ID_RE = re.compile(r"^q-\d{8}T\d{6}\.\d{6}Z-\d+-[0-9a-f]{8}\.json$")
FOLDERS = ("open", "answered", "acted", "withdrawn")
STAMP_NAME = "footer-seen"
STAMP_REFRESH_SECONDS = 60
# Mirrors address.KNOWN_KEYS and address.STATES (a test holds them equal).
KNOWN_KEYS = ("state", "ref", "token", "epoch", "since", "bound_minutes", "prev_terminal", "session",
              "handover_since", "closed_session", "prev_session", "launch", "handover_by")
STATES = ("online", "reseating", "closed")
SEP = " · "
NAME_MAX = 40  # a domain name the footer prints: a folder name, capped so one long name cannot push the rest off
STALLED_MAX = 3  # stalled hand-overs the footer names; the rest are counted (`+N more`), so many cannot fill the row
MODES = ("auto", "footer", "form")
MODE_FILE = "ask-mode"
MODE_READ_BYTES = 64
POLICY_KEYS = ("records-root", MODE_FILE)


def questions_dir(records):
    return os.path.join(records, "questions")


def format_age(seconds):
    """`45s`, `12m`, `3h`, `2d`: the largest whole unit, never negative."""
    seconds = max(int(seconds), 0)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return "%d%s" % (seconds // size, unit)
    return "%ds" % seconds


def id_epoch(name):
    """Seconds since the epoch from a question file name's stamp, or None."""
    try:
        return calendar.timegm(time.strptime(name[2:17], "%Y%m%dT%H%M%S"))
    except ValueError:
        return None


def filed_since(records, since, strict=False):
    """Whether any question was filed at or after `since` (strictly after with `strict`) (`YYYY-MM-DDTHH:MM:SSZ`), in any folder: a question keeps its
    creation stamp in its file name across every move, so one filed and answered inside the turn still counts. Reads
    names only. None (unknown) when `since` is unreadable or no folder could be listed."""
    try:
        floor = calendar.timegm(time.strptime(since, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None
    listed = False
    for folder in FOLDERS:
        try:
            names = os.listdir(os.path.join(questions_dir(records), folder))
        except OSError:
            continue
        listed = True
        for name in names:
            if ID_RE.match(name):
                stamp = id_epoch(name)
                if stamp is not None and (stamp > floor if strict else stamp >= floor):
                    return True
    return False if listed else None


def read_policy(env):
    """{key: value} for the policy keys the footer reads (`records-root`, `ask-mode`), from one read of the global
    policy. Empty when the file is missing or unreadable."""
    try:
        with open(config.policy_path(env), encoding="utf-8") as fh:
            return config.policy_values(fh.read(), POLICY_KEYS)
    except (OSError, ValueError):
        return {}


def records_root(env, policy=None):
    """The directory the footer scans: the policy's `records-root` (`~` and a leading `$HOME` expanded, a trailing
    `/` dropped, symlinks resolved), else `$HOME/orch-records`. None when that directory does not exist. `policy` is
    the dict `read_policy` returned, when the caller already read it."""
    home = env.get("HOME") or os.path.expanduser("~")
    value = (read_policy(env) if policy is None else policy).get("records-root")
    if not value:
        value = os.path.join(home, "orch-records")
    elif value == "~" or value.startswith("~/"):
        value = home + value[1:]
    else:
        for prefix in ("${HOME}", "$HOME"):
            if value == prefix or value.startswith(prefix + "/"):
                value = home + value[len(prefix):]
                break
    root = os.path.realpath(value)  # also drops a trailing `/` and resolves a symlink
    return root if os.path.isdir(root) else None


def _normalise_mode(text):
    text = text.strip().lower()
    return text if text in MODES else "?"


def ask_mode(env, records, policy=None):
    """How the orchestrator asks the partner: `(mode, source)`, the one resolver the footer and `orch-questions how`
    both call. `<records>/ask-mode` when it exists (a regular file; a directory or FIFO is `?`), else the global policy's last `ask-mode:` bullet,
    else `auto`. `mode` is one of MODES or `?` (empty, unknown, not UTF-8, a directory, two lines): `?` behaves as
    `auto`. `source` is `file`, `policy` or `default`. The per-repo personal file is not read."""
    path = os.path.join(records, MODE_FILE)
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):  # a directory or a FIFO: never open it (a FIFO blocks)
            return "?", "file"
        with open(path, "rb") as fh:
            raw = fh.read(MODE_READ_BYTES)
    except FileNotFoundError:
        raw = None
    except OSError:  # a file that cannot be opened
        return "?", "file"
    if raw is not None:
        try:
            return _normalise_mode(raw.decode("utf-8")), "file"
        except ValueError:
            return "?", "file"
    value = (read_policy(env) if policy is None else policy).get(MODE_FILE)
    if value is not None:
        return _normalise_mode(value), "policy"
    return "auto", "default"


class Domain(object):
    """One immediate subdirectory of the records root: its address and its open questions."""

    def __init__(self, name, path):
        self.name = name
        self.path = path
        self.has_address = False
        self.address_name = None
        self.state = None
        self.session = None
        self.since = None
        self.since_text = None
        self.bound_minutes = None
        self.open_names = []
        self.unreadable = False
        self.oldest_epoch = None


def _parse_since(value):
    """Seconds since the epoch for a `since:` value (`YYYY-MM-DDTHH:MM:SSZ`), or None when absent or unreadable."""
    try:
        return calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None


def _pick_here(readable, session):
    """The domain whose address records `session`: None when none does, or when it cannot be told apart. One match is
    here. Several (a session id outlives an effort, and `--resume` keeps it): the one whose address was set most
    recently (the newest `since`); an exact tie, or a `since` missing or unreadable on any match, is unknown.
    Returns `(domain, unknown)`."""
    if session is None:
        return None, False
    matches = [d for d in readable if d.session == session]
    if len(matches) <= 1:
        return (matches[0] if matches else None), False
    if any(d.since is None for d in matches):
        return None, True
    newest = max(d.since for d in matches)
    winners = [d for d in matches if d.since == newest]
    return (winners[0], False) if len(winners) == 1 else (None, True)


def here_records(env, session):
    """The records folder whose address names `session` and is `online` (its real path), by the footer's own lookup;
    else None: no session id, no records root, no address naming it, a tie, or a state other than `online`. The
    question hooks act only for this folder, so a session that is not "here" files and marks nothing."""
    if not isinstance(session, str) or not session:
        return None
    root = records_root(env)
    if root is None:
        return None
    here, _unknown = _pick_here([d for d in scan(root) if not d.unreadable], session)
    if here is None or here.state != "online":
        return None
    return os.path.realpath(here.path)


def hook_sync_main(raw, env):
    """`orch-questions hook-sync` on the hook payload `raw`: `(exit code, stdout, stderr)`. 0 with two lines (the
    records folder, its open count) when the payload's session is here, and a third, the model's line as a JSON
    string, when the preset asked for it (`ORCH_HOOK_SYNC_CONTEXT`) and this call said it first, then, when the preset
    asked for it (`ORCH_HOOK_SYNC_SEATS`), `{workspace id: waiting}` for the roster's seat rows as a JSON object
    (`seathook.seats_waiting`); 3 and nothing when it is not, or when it is not the session this runs in; 2 for a
    payload that is not a JSON object; 1 and one line for any other failure, so a preset's hook reads a reason, never a
    traceback. The question module loads only once the session is here: this runs at every turn end."""
    try:
        payload = json.loads(raw or "null")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return 2, "", "orch-questions: hook-sync reads a hook payload (a JSON object) on stdin\n"
    try:
        session = payload.get("session_id")
        # a payload naming another session than the one this runs in is forged: the id is plain text in the address
        if config.foreign_session(session, env) or here_records(env, session) is None:
            return 3, "", ""
        from orchlib import questions  # questions imports this module

        synced = questions.hook_sync(env, payload)
    except Exception as exc:  # one line for the preset's hook, which reports it
        return 1, "", "orch-questions: hook-sync failed: %s: %s\n" % (type(exc).__name__, exc)
    if synced is None:
        return 3, "", ""
    out = "%s\n%d\n" % synced[:2]
    if synced[2] and env.get("ORCH_HOOK_SYNC_CONTEXT"):  # a third line only for a preset that asks: an older one reads two
        out += json.dumps(synced[2]) + "\n"
    if env.get("ORCH_HOOK_SYNC_SEATS"):  # a JSON object, told from the model's line (a JSON string) by its type
        try:
            from orchlib import seathook

            out += json.dumps(seathook.seats_waiting(synced[0]), sort_keys=True) + "\n"
        except Exception:  # the seats line is extra: the holder's own count and line stand without it
            pass
    return 0, out, ""


def _read_address(domain):
    """Fill `domain` from its address file. A file that cannot be read or understood marks it unreadable. A path that
    is not a regular file (a directory on a case-insensitive filesystem, say) is no address."""
    if not os.path.isfile(os.path.join(domain.path, "ORCHESTRATOR")):
        return
    try:
        with open(os.path.join(domain.path, "ORCHESTRATOR"), encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        domain.unreadable = True
        return
    domain.has_address = True
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        domain.unreadable = True
        return
    name = lines[0].strip()
    if ":" in name and name.split(":", 1)[0] in KNOWN_KEYS:
        domain.unreadable = True
        return
    fields = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key or " " in key:
            domain.unreadable = True
            return
        if key in KNOWN_KEYS:
            fields[key] = value
    state = fields.get("state")
    try:
        int(fields.get("epoch", "0"))
        if fields.get("bound_minutes"):
            int(fields["bound_minutes"])
    except ValueError:
        domain.unreadable = True
        return
    if state is not None and state not in STATES:
        domain.unreadable = True
        return
    domain.address_name = name
    domain.state = state
    domain.session = fields.get("session") or None
    domain.since = _parse_since(fields.get("since"))
    domain.since_text = fields.get("since")
    domain.bound_minutes = int(fields["bound_minutes"]) if fields.get("bound_minutes") else None


def count_open(records):
    """How many open questions `records` holds: the same name scan the footer uses (`ID_RE` names in
    `questions/open/`; no file opened, no lock taken). A missing folder is 0; an unlistable one raises OSError."""
    try:
        return sum(1 for n in os.listdir(os.path.join(records, "questions", "open")) if ID_RE.match(n))
    except FileNotFoundError:
        return 0


def scan(root):
    """Every domain under `root`, sorted by name: a folder holding an `ORCHESTRATOR` file or a `questions/` folder.
    Opens only each `ORCHESTRATOR`; lists `questions/open/`."""
    domains = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return domains
    for name in names:
        path = os.path.join(root, name)
        if name.startswith(".") or not os.path.isdir(path):
            continue
        if not (os.path.isfile(os.path.join(path, "ORCHESTRATOR")) or os.path.isdir(os.path.join(path, "questions"))):
            continue  # not a records folder: it has neither an address nor a questions folder
        domain = Domain(name, path)
        _read_address(domain)
        try:
            domain.open_names = sorted(n for n in os.listdir(os.path.join(path, "questions", "open"))
                                       if ID_RE.match(n))
        except FileNotFoundError:
            pass
        except OSError:
            domain.unreadable = True
        if domain.open_names:
            domain.oldest_epoch = id_epoch(domain.open_names[0])
        domains.append(domain)
    return domains


def printable_name(name):
    """A domain name fit for a status line or a printed line (`orch-notify send` uses it too, so one folder reads the
    same in both): every character that does not print (an escape, a newline) becomes `?`,
    and so does `·`, the footer's segment separator (a reader of the footer finds where the segment ends by it),
    capped at NAME_MAX. The name is a folder name, and the status line is a terminal."""
    return "".join(c if c.isprintable() and c != "·" else "?" for c in name)[:NAME_MAX]


def stalled_text(readable, now):
    """`hand-over stalled: <domain> <age> (bound <N>m)` for each domain whose address has stood `reseating` past its
    bound (`address.stalled`), several joined under `hand-overs stalled:`, the first STALLED_MAX named and the rest
    counted as `+N more`; `""` when none has. Past the bound nobody holds that effort and no successor is coming, so
    every orchestrator's footer shows it: the partner is the one who can act."""
    reseating = [d for d in readable if d.state == "reseating"]
    if not reseating:
        return ""
    from orchlib import address  # only here: every other render stays as light as the module docstring says

    parts = []
    for d in reseating:
        got = address.stalled({"state": d.state, "since": d.since_text, "bound_minutes": d.bound_minutes}, d.path,
                              clock=lambda: now)
        if got is not None:
            since, bound = got
            parts.append("%s %s (bound %dm)" % (printable_name(d.name), format_age(now - since), bound))
    if not parts:
        return ""
    more = ", +%d more" % (len(parts) - STALLED_MAX) if len(parts) > STALLED_MAX else ""
    return ("hand-over stalled: " if len(parts) == 1 else "hand-overs stalled: ") + ", ".join(parts[:STALLED_MAX]) + more


def _stamp(domain, now):
    """Record that a status line ran in a pane whose session is this domain's: touch `<domain>/footer-seen` unless
    it is fresher than a minute. A failure is silent."""
    path = os.path.join(domain.path, STAMP_NAME)
    try:
        if now - os.stat(path).st_mtime < STAMP_REFRESH_SECONDS:
            return
    except OSError:
        pass
    try:
        try:
            private.write_new(path, b"")
        except FileExistsError:
            pass
        if not os.path.islink(path):  # a link planted here is never followed, not even to touch its target
            os.utime(path, None)
    except OSError:
        pass


def segment(env, payload, now=None):
    """The footer text for the pane that sent `payload` (the status-line JSON): `""` when there is nothing to show.
    Only an orchestrator's own pane (a session some address names) shows anything: a plain session and a seat's
    session are in no address, so they get `""` whatever is open, unreadable or unfindable."""
    now = time.time() if now is None else now
    policy = read_policy(env)
    root = records_root(env, policy)
    if root is None:
        return ""
    session = payload.get("session_id") if isinstance(payload, dict) else None
    session = session if isinstance(session, str) and session else None
    domains = scan(root)
    readable = [d for d in domains if not d.unreadable]
    unreadable = len(domains) - len(readable)
    here, unknown_here = _pick_here(readable, session)
    if here is None and not unknown_here:
        return ""
    if here is not None and not config.foreign_session(session, env):  # a forged payload must not say the footer shows
        _stamp(here, now)
    total = sum(len(d.open_names) for d in readable)
    with_questions = sum(1 for d in readable if d.open_names)
    text = ""
    if here is not None and here.open_names:
        text = "questions: %d here%s (/orch-questions)%s%d across %d" % (
            len(here.open_names), " (reseating)" if here.state == "reseating" else "", SEP, total, with_questions)
    elif total:
        text = "questions: %d across %d" % (total, with_questions)
    if unreadable:
        text = text + SEP + "%d unreadable" % unreadable if text else "questions: %d unreadable" % unreadable
    if here is not None:
        try:
            waiting = seatwait.count_waiting(here.path)
        except OSError:
            waiting = "?"
        if waiting:
            text = text + SEP + "seats waiting on you: %s" % waiting if text else "seats waiting on you: %s" % waiting
    row = "ask:%s (/orch-ask-mode)" % ask_mode(env, here.path, policy)[0] if here is not None else "ask:?"
    row = row + SEP + text if text else row
    try:
        stalled = stalled_text(readable, now)
    except Exception:  # the stalled text drops alone; the rest of the row still shows
        stalled = ""
    # Last: other efforts' hand-overs never push this pane's own questions and waiting seats off a narrow row.
    return row + SEP + stalled if stalled else row


def print_segment(payload_file):
    """`orch-questions count`: print the segment for the payload in `payload_file`, or on stdin when that is empty or
    None. Returns 0 on every path, with no bytes when there is nothing to show or anything goes wrong; the command
    parses its own arguments."""
    try:
        payload = {}
        try:
            if payload_file:
                with open(payload_file, encoding="utf-8") as fh:
                    payload = json.load(fh)
            elif not sys.stdin.isatty():
                payload = json.loads(sys.stdin.read())
        except (OSError, ValueError):
            payload = {}
        text = segment(os.environ, payload)
        if text:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
    except BaseException:  # a status line must never see a traceback or a non-zero exit
        pass
    return 0

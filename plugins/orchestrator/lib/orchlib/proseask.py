"""Prose-ask detector: does a turn's final message ask the partner for something that no open question names?

The core skill says every such ask is a question on disk. This module finds the sentences that look like one, drops
those an open question already names, and reports which of six gates fire. The detector and `gates` are pure
functions; the log and the hook's flow (`decide`) are below them and take every path and environment as arguments.

The patterns and exclusions are the ones measured on a replay of real turns; a narrower or wider pattern changes the
measured rates, so change them together with a new measurement.
"""
from __future__ import annotations

import calendar
import contextlib
import fcntl
import json
import os
import re
import tempfile
import time
import uuid

from orchlib import proseaskjudge, sessionstate

YOU = r"(?:your|you)"
# "core": waiting on the partner, needs their approval, "tell me", direct questions to them.
CORE = {
    "waiting_on_you": r"\b(?:waiting|waits?)\s+(?:for|on)\s+" + YOU + r"\b|^\W*(?:still\s+)?waiting on you\W*:",
    "needs_your": (r"\b(?:only\s+)?needs?\s+your\s+"
                   r"(?:ok|okay|approval|go|go-ahead|decision|answer|ruling|word|sign-?off|call|pick|review|merge)\b"),
    "tell_me": r"\b(?:let me know|tell me (?:which|whether|if|when|what|how)|say the word)\b",
    "direct_question": (r"\b(?:should I|shall I|do you want|would you like|want me to|which (?:one|option) do you"
                        r"|what should I|is it ok(?:ay)? (?:to|if))\b[^?\n]{0,200}\?"),
    "once_you": r"\bonce you (?:approve|confirm|decide|say so|give the go|merge|restart|reply|answer)\b",
}
# "wide": shapes the core misses (awaiting, please <verb>, blocked on you, ready for your <noun>, a to-do for them).
WIDE = {
    "awaiting_your": r"\bawait(?:s|ing)?\s+" + YOU + r"\b",
    "please_verb": (r"\bplease\s+(?:approve|confirm|merge|review|restart|run|check|decide|answer|pick|choose|reply"
                    r"|look|test|try|reload|type|paste|open)\b"),
    "blocked_on_you": r"\bblock(?:ed|s|ing)?\s+on\s+" + YOU + r"\b",
    "ready_for_your": r"\bready for your\s+(?:review|approval|ok|go|merge|look|eyes|call|decision|sign-?off|pass|test)\b",
    "your_call": r"\byour (?:call|pick|choice|decision)\s*[:?]|^\W*your (?:call|pick)\b",
    "could_you": r"\b(?:could|can|would|will) you\b[^?\n]{0,200}\?",
    "you_need_to": (r"\byou(?:'ll)? (?:need|have|want) to\s+(?:approve|confirm|merge|review|restart|run|check|decide"
                    r"|answer|pick|choose|reply|look|test|reload|type|paste|open|log|sign|install|set|re-?auth|click"
                    r"|grant|update)\b"),
}
# "anyq": any unit that ends in a question mark (a brainstorm's clarifying question has no marker words).
ANYQ = {"any_question": r"\?\W*$"}
FAMILIES = {"core": CORE, "wide": WIDE, "anyq": ANYQ}
RX = {(fam, k): re.compile(v, re.I | re.M) for fam, d in FAMILIES.items() for k, v in d.items()}
NON_WORD_RUN = re.compile(r"\W+")


class _Hit(object):
    def __init__(self, start):
        self._start = start

    def start(self):
        return self._start


class _AnyQuestion(object):
    r"""`ANYQ`'s pattern, `\?\W*$` under `re.M`, found in linear time. The regex retries `\W*` from every `?` and
    backtracks over the rest of its run of non-word characters, so a long run of `? ` or `?!` costs time quadratic in
    its length (17 s and 50 s over 20 000 characters, past the Stop hook's timeout). The same match, run by run: a `?`
    matches when the run of non-word characters after it reaches a newline (`\W` takes `\n`, and `$` matches before
    it) or the end of the text. In one run the first `?` has the longest tail, so if it fails every later one does."""
    pattern = ANYQ["any_question"]

    def search(self, text):
        for run in NON_WORD_RUN.finditer(text):
            first = text.find("?", run.start(), run.end())
            if first >= 0 and (run.end() == len(text) or text.find("\n", first + 1, run.end()) >= 0):
                return _Hit(first)
        return None


RX[("anyq", "any_question")] = _AnyQuestion()
BASE = ("core", "wide")
WITH_ANYQ = ("core", "wide", "anyq")

NEG = re.compile(r"\b(?:nothing|no|not|none|never|without|neither|nor)\b|n't\b", re.I)
PAST_GOV = re.compile(r"\b(?:was|were|had been|wasn't|weren't)\s+(?:still\s+|also\s+)?$", re.I)  # right before the match
PAST_CL = re.compile(
    r"\b(?:earlier|already answered|you answered|you said|you gave|you chose|you picked|answered)\b", re.I)
COND_WORD = re.compile(r"\b(?:if|when|after|once)\b", re.I)
WILL_I = re.compile(r"\bI(?:'ll| will)\b", re.I)


def conditional(clause):
    """Whether a line of `clause` has a conditional word (`if`, `when`, `after`, `once`) and a later `I'll` or `I will`:
    `\b(?:if|when|after|once)\b.*\bI(?:'ll| will)\b` (re.I), in linear time. The regex retries `.*` from every
    conditional word and backtracks to it, quadratic in the line's length. Per line (`.` does not cross `\n`, and only
    `\n`: `str.splitlines` would split on more), the leftmost conditional word ends first, so a later `I'll` after any
    of them is after it too; `pos=` keeps the text before it, so `\b` still sees the real previous character.
    `units` already splits on `\n`, so a clause holds none today: the split keeps the meaning if that changes."""
    for line in clause.split("\n"):
        word = COND_WORD.search(line)
        if word and WILL_I.search(line, word.end()):
            return True
    return False


CLAUSE_SPLIT = re.compile(r";|:\s|, but\b|\band\b|\s[—–-]{1,2}\s", re.I)
FENCE = re.compile(r"```.*?```", re.S)
QUOTE_LINE = re.compile(r"^\s*>.*$", re.M)
CODE = re.compile(r"`[^`\n]+`")
SENT_END = re.compile(r"(?<=[.!?])[\"')\]*]*\s+(?=[\"'(\[*#`]*[A-Z0-9])|\n")
LABEL = re.compile(r":\**\s*$")
LISTITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
STOP = {"the", "and", "for", "you", "your", "that", "this", "with", "are", "was", "were", "has", "have", "had", "but",
        "not", "its", "it's", "from", "into", "onto", "then", "than", "them", "they", "their", "there", "here", "what",
        "which", "when", "will", "would", "should", "could", "can", "one", "two", "all", "any", "now", "still", "just",
        "also", "out", "off", "our", "his", "her", "him", "she", "who", "how", "why", "yes", "too", "via", "per", "each",
        "only", "about", "after", "before", "over", "under", "again", "more", "most", "some", "such", "own", "same",
        "being", "been", "does", "did", "doing", "let", "know", "tell", "want", "need", "needs", "waiting", "wait",
        "please", "question", "questions", "open", "ask", "asks", "asked"}
NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
COUNT_RX = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b[^.\n]{0,40}?\bquestions?\b", re.I)
MAX_HEADER = 60


def words(text):
    return {w for w in re.findall(r"[a-z][a-z0-9'_-]{2,}", text.lower()) if w not in STOP}


def _str(value):
    return value if isinstance(value, str) else ""


def open_questions(rows):
    """The open-question facts from `questions._list` rows: id, header, text, option labels (the judge reads these)
    and a bag of the content words of the header, text, options and context (the excusal reads this). Rows that are
    unreadable or not objects are skipped."""
    out = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("unreadable") or not isinstance(row.get("question"), dict):
            continue
        q = row["question"]
        opts = " ".join("%s %s" % (_str(o.get("label")), _str(o.get("description")))
                        for o in q.get("options") or [] if isinstance(o, dict))
        header = _str(q.get("header"))
        labels = [_str(o.get("label")) for o in q.get("options") or [] if isinstance(o, dict)]
        out.append({"id": _str(row.get("id")), "header": header, "text": _str(q.get("question")), "options": labels,
                    "bag": words(" ".join([header, _str(q.get("question")), opts, _str(row.get("context"))]))})
    return out


def units(text):
    """Split a final message into sentence units: fences and quote lines out; inline code protected from the
    splitter (the sentence splitter needs whitespace after the full stop, so versions, file names and question ids,
    which have none, never split); a label line (ends in ':') plus the list items under it is one unit."""
    body = QUOTE_LINE.sub(" ", FENCE.sub(" ", text))
    store = []

    def protect(m):
        store.append(m.group(0))
        return "\x00%d\x01" % (len(store) - 1)

    body = CODE.sub(protect, body)
    lines = body.split("\n")
    merged, i = [], 0
    while i < len(lines):
        ln = lines[i]
        if LABEL.search(ln.strip()) and ln.strip():
            j = i + 1
            group = [ln]
            while j < len(lines) and (LISTITEM.match(lines[j]) or (not lines[j].strip() and j + 1 < len(lines)
                                                                     and LISTITEM.match(lines[j + 1]) and j == i + 1)):
                group.append(lines[j])
                j += 1
            if len(group) > 1:
                merged.append(("L", " ".join(g.strip() for g in group)))
                i = j
                continue
        merged.append(("S", ln))
        i += 1
    out = []
    for kind, chunk in merged:
        pieces = [chunk] if kind == "L" else SENT_END.split(chunk)
        for p in pieces:
            p = re.sub(r"\x00(\d+)\x01", lambda m: store[int(m.group(1))], p).strip()
            if p:
                out.append(p)
    return out


def _clause_of(unit, pos):
    start = 0
    for m in CLAUSE_SPLIT.finditer(unit):
        if m.end() <= pos:
            start = m.end()
        elif m.start() > pos:
            return start, m.start()
    return start, len(unit)


def detect(text, fams=BASE):
    """[("family:pattern", unit)] for every unit with a match that its own clause does not exclude."""
    out = []
    for u in units(text):
        for (fam, k), rx in RX.items():
            if fam not in fams:
                continue
            hit = rx.search(u)
            if not hit:
                continue
            cs, ce = _clause_of(u, hit.start())
            pre, clause = u[cs:hit.start()], u[cs:ce]
            if NEG.search(pre) or PAST_GOV.search(pre) or PAST_CL.search(clause) or conditional(clause):
                continue
            out.append(("%s:%s" % (fam, k), u))
            break
    return out


def excused(unit, opened):
    """Why an open question already names this unit (`id`, `header`, `overlap`, `generic-cmd`, `generic-count`), or
    None. The header matches case-insensitively on word boundaries; the overlap is >= half of the unit's content words
    (needs >= 3) found in one open question; the generic forms need `/orch-questions` or a count equal to the open
    count. The plain words `question(s)` excuse nothing."""
    low = unit.lower()
    for q in opened:
        if q["id"] and q["id"] in unit:
            return "id"
        h = q["header"].strip().lower()
        if len(h) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(h) + r"(?![a-z0-9])", low):
            return "header"
    uw = words(unit)
    if len(uw) >= 3:
        for q in opened:
            if len(uw & q["bag"]) / float(len(uw)) >= 0.5:
                return "overlap"
    if opened and re.search(r"/orch?-questions", low):
        return "generic-cmd"
    for m in COUNT_RX.finditer(low):
        n = m.group(1)
        n = int(n) if n.isdigit() else NUMW.get(n)
        if opened and n == len(opened):
            return "generic-count"
    return None


def gates(text, opened, filed):
    """The six gates over `text`, with `opened` from `open_questions` and `filed` (a question was filed this turn:
    True, False, or None when unknown, which makes B2 and B2q None). A: an ask and nothing open. B: an ask no open
    question names. B2: B and nothing filed this turn. The q forms add the any-question family."""
    out = {}
    for suffix, fams in (("", BASE), ("q", WITH_ANYQ)):
        asks = detect(text, fams)
        unexcused = [a for a in asks if not excused(a[1], opened)]
        b = bool(unexcused)
        out["A" + suffix] = bool(asks) and not opened
        out["B" + suffix] = b
        out["B2" + suffix] = None if filed is None else (b and not filed)
    return out


# --- the fire log and the hook's flow -------------------------------------------------------------------------------

LOG_DIR = "prose-ask"
LOG_NAME = "fires.jsonl"
LOCK_NAME = "fires.lock"
KEEP_SECONDS = 14 * 24 * 3600
MAX_UNIT = 200
MAX_OPEN_LISTED = 4
MAX_TEXT = 20000  # characters of the message's tail the detector reads: bounds the patterns' cost
GATE_ORDER = ("A", "B", "B2", "Aq", "Bq", "B2q")
LINE_KEYS = ("t", "id", "session", "gates", "family", "unit", "open", "n_open", "judge", "latency_ms", "warned")
OUTCOME_KEYS = ("t", "outcome_of", "filed", "stops")
PENDING_NAME = "pending.json"
OUTCOME_STOPS = 3  # a fire's outcome is final at its third later Stop in the session...
OUTCOME_SECONDS = 30 * 60  # ...or after 30 minutes, whichever comes first
MAX_PENDING = 20  # fires awaited per session
WARN_UNIT = 120
HOOK_TIMEOUT = 20  # hooks.json: the judge's wait (proseaskjudge.TIMEOUT_SECONDS) plus the lock waits and file work


def _cut(text, limit):
    return sessionstate.sanitise(re.sub(r"\s+", " ", text).strip(), limit)


def _iso(now):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def candidate(text, opened, filed):
    """(gates, family, unit) for a turn the pre-filter nominates (gate Bq: an ask, of the wide net, that no open
    question names), else None. `unit` is the first unexcused ask unit."""
    fired = gates(text, opened, filed)
    if not fired["Bq"]:
        return None
    pick = next(a for a in detect(text, WITH_ANYQ) if not excused(a[1], opened))
    return fired, pick[0].split(":")[0], pick[1]


def fire_line(found, opened, judged, now, session, fire_id):
    """The log line for a nominated turn: `found` from `candidate`, `judged` from `proseaskjudge.run`. Keys are exactly
    `LINE_KEYS`: `t`, `id`, `session`, `gates` (all six, each true, false or null when unknowable), `family` and `unit`
    (cut to 200 characters), `open` (up to four open headers, each cut to 60) and `n_open`, then the judge's `judge`
    (ASK, CUT, OK, error or timeout), `latency_ms` and `warned`. Text is cut after control and escape characters are
    removed. Nothing else of the message is kept."""
    fired, family, unit = found
    verdict = judged["verdict"]
    return {"t": _iso(now), "id": fire_id, "session": session, "gates": {g: fired[g] for g in GATE_ORDER},
            "family": family, "unit": _cut(unit, MAX_UNIT),
            "open": [_cut(q["header"], MAX_HEADER) for q in opened[:MAX_OPEN_LISTED]], "n_open": len(opened),
            "judge": verdict or ("timeout" if judged["error"] == "timeout" else "error"),
            "latency_ms": judged["latency_ms"], "warned": verdict == "ASK"}


def warning(unit):
    """The one line the partner sees on an ASK verdict."""
    return ('Prose-ask check: "%s" asks you for something, but no open question names it, so it is not in '
            '/orch-questions.' % _cut(unit, WARN_UNIT))


@contextlib.contextmanager
def _locked(directory):
    """Yield True holding an exclusive lock on the log's sibling lock file, or False when it stays held (the caller
    skips its write: a dropped log line is cheaper than a stalled turn end)."""
    fd = os.open(os.path.join(directory, LOCK_NAME), os.O_CREAT | os.O_RDWR | sessionstate.NOFOLLOW, 0o600)
    try:
        held = False
        for _ in range(sessionstate.LOCK_TRIES):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                time.sleep(sessionstate.LOCK_WAIT)
        yield held
    finally:
        os.close(fd)


def _stamp(row):
    try:
        stamp = json.loads(row).get("t")
    except (ValueError, AttributeError):
        return None
    return stamp if isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp) else None


def _due(path, now):
    """Whether the log's first line (the oldest: lines are appended in time order) is past the 14 days or unreadable."""
    try:
        with open(path, encoding="utf-8") as fh:
            first = fh.readline()
    except OSError:
        return False
    if not first:
        return False  # an empty file (everything expired) has nothing to drop
    stamp = _stamp(first)
    return stamp is None or stamp < time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - KEEP_SECONDS))


def _prune_locked(path, now):
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - KEEP_SECONDS))
    try:
        with open(path, encoding="utf-8") as fh:
            rows = fh.readlines()
    except OSError:
        return
    kept = [r for r in rows if (_stamp(r) or "") >= cutoff and _stamp(r)]  # a line with no valid `t` is dropped
    if len(kept) == len(rows):
        return
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        os.unlink(tmp)
    except OSError:
        pass
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | sessionstate.NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.writelines(kept)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)  # gone after a successful replace; removes the leftover of a failed write
        except OSError:
            pass


def prune_log(data_dir, now):
    """Drop log lines older than 14 days (a line with no valid `t` counts as old). Costs one file open and one line
    read when nothing is due."""
    directory = os.path.join(data_dir, LOG_DIR)
    path = os.path.join(directory, LOG_NAME)
    if not _due(path, now) or not sessionstate.safe_dir(directory):
        return
    with _locked(directory) as held:
        if held:
            _prune_locked(path, now)


def _append(directory, line):
    """Append one JSON line to the log; the caller holds the lock. The file is 0600 on every write."""
    fd = os.open(os.path.join(directory, LOG_NAME), os.O_WRONLY | os.O_APPEND | os.O_CREAT | sessionstate.NOFOLLOW,
                 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)


def log_fire(data_dir, line, now):
    """Append `line` to the fire log and say whether it was written: the directory 0700 (a symlink or another user's
    directory is refused), the file 0600 on every write, the append one `write` under the lock. The prune is
    `prune_log`'s, run before this."""
    directory = os.path.join(data_dir, LOG_DIR)
    if not sessionstate.safe_dir(directory):
        return False
    with _locked(directory) as held:
        if held:
            _append(directory, line)
        return held


def _read_pending(directory):
    """{session: [{id, t, stops}]} from the pending file, {} when it is missing or not that shape."""
    try:
        with open(os.path.join(directory, PENDING_NAME), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for session, fires in data.items():
        rows = [f for f in fires if isinstance(f, dict) and isinstance(f.get("id"), str) and _stamp(json.dumps(f))
                and isinstance(f.get("stops"), int)] if isinstance(fires, list) else []
        if rows:
            out[session] = rows
    return out


def _write_pending(directory, pending, now):
    cutoff = _iso(now - KEEP_SECONDS)
    pending = {s: [f for f in fires if f["t"] >= cutoff] for s, fires in pending.items()}
    path = os.path.join(directory, PENDING_NAME)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | sessionstate.NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({s: f for s, f in pending.items() if f}, fh)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def await_outcome(data_dir, session, fire_id, now):
    """Record that fire `fire_id` of `session` awaits its outcome (`settle`), at most `MAX_PENDING` per session."""
    directory = os.path.join(data_dir, LOG_DIR)
    if not sessionstate.safe_dir(directory):
        return
    with _locked(directory) as held:
        if held:
            pending = _read_pending(directory)
            fires = pending.setdefault(session, [])
            fires.append({"id": fire_id, "t": _iso(now), "stops": 0})
            pending[session] = fires[-MAX_PENDING:]
            _write_pending(directory, pending, now)


def settle(data_dir, records, session, now):
    """At a Stop of `session`: count it for each fire still awaiting its outcome and, for a fire whose question was
    filed strictly after it, or that reached `OUTCOME_STOPS` later Stops or `OUTCOME_SECONDS`, append
    `{t, outcome_of, filed, stops}` to the log and forget it. Any question filed in the records folder counts, whoever
    filed it, and one filing credits every fire then awaiting. Reads no lock when nothing awaits this session."""
    from orchlib import questioncount

    directory = os.path.join(data_dir, LOG_DIR)
    if session not in _read_pending(directory):
        return
    with _locked(directory) as held:
        if not held:
            return
        pending = _read_pending(directory)
        keep = []
        for fire in pending.get(session, []):
            fire["stops"] += 1
            began = calendar.timegm(time.strptime(fire["t"], "%Y-%m-%dT%H:%M:%SZ"))
            in_window = now - began < OUTCOME_SECONDS  # a question filed after the 30 minutes is not this fire's
            filed = questioncount.filed_since(records, fire["t"], strict=True) if in_window else False
            if filed or fire["stops"] >= OUTCOME_STOPS or now - began >= OUTCOME_SECONDS:
                _append(directory, {"t": _iso(now), "outcome_of": fire["id"], "filed": filed is True,
                                    "stops": fire["stops"]})
            else:
                keep.append(fire)
        pending[session] = keep
        _write_pending(directory, pending, now)


def _judge(text, opened, env, judge):
    with tempfile.TemporaryDirectory() as scratch:
        return judge(proseaskjudge.build_prompt(text, opened), env, scratch)


def decide(env, payload, now, data_dir, manifest_path, judge=proseaskjudge.run):
    """Handle this Stop payload in the orchestrator pane. Returns `(line, warning)`: the fire line (None when the turn
    is not nominated; it was written to the log unless the log was unwritable) and the partner-visible text (None unless the judge said
    ASK). Reads in the cheapest-first order and stops at the first "no": the payload, the option, the pane
    (`questioncount.here_records`), the prune, the outcomes of earlier fires (`settle`), the detector, the open
    questions, then the judge (a child process, at most `proseaskjudge.TIMEOUT_SECONDS`).

    "Filed this turn" (B2, B2q) is a question file stamped at or after the turn's start (`prompt_at`); it is unknown
    (null) with no readable `prompt_at` and on a second Stop of one turn (`stop_hook_active`). It is also unreliable
    for a turn that began with no prompt, where the session-state hook moves `prompt_at` at that Stop in parallel;
    the outcome metric does not use it."""
    from orchlib import config, questioncount, questions

    if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop" or payload.get("agent_id"):
        return None, None
    session, text = payload.get("session_id"), payload.get("last_assistant_message")
    if not isinstance(session, str):
        return None, None
    if not config.prose_ask_enabled(env, manifest_path):
        return None, None
    records = questioncount.here_records(env, session)
    if records is None:
        return None, None
    try:
        prune_log(data_dir, now)
        settle(data_dir, records, session, now)
    except (OSError, ValueError):
        pass  # a log that cannot be pruned or settled must not stop the line being written
    if not isinstance(text, str) or not text.strip():
        return None, None
    text = text[-MAX_TEXT:]
    if not detect(text, WITH_ANYQ):
        return None, None
    opened = open_questions(questions.read_open(records))
    began = sessionstate.prompt_at(data_dir, session)
    second_stop = payload.get("stop_hook_active") is True
    filed = None if began is None or second_stop else questioncount.filed_since(records, began)
    found = candidate(text, opened, filed)
    if found is None:
        return None, None
    judged = _judge(text, opened, env, judge)
    line = fire_line(found, opened, judged, now, session, uuid.uuid4().hex[:12])
    shown = warning(found[2]) if line["warned"] else None  # the judge was paid for: a log failure keeps the warning
    try:
        if log_fire(data_dir, line, now):
            await_outcome(data_dir, session, line["id"], now)  # only a logged fire can be scored
    except (OSError, ValueError):
        pass
    return line, shown

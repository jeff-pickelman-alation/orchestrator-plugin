"""Questions for the partner, on disk: the orchestrator records one and ends its turn; the partner answers it
through `/orch-questions`; the orchestrator acts on the answer.

Layout under the records dir (one file per question, JSON, named `q-<stamp>-<pid>-<nonce>.json`):

    questions/.tmp/          staging; a crashed write leaves its file here, never in a state folder
    questions/open/          asked, not answered
    questions/answered/      answered, not acted on (the boot lists these like `reconcile` items)
    questions/acted/         acted on (or an orphan withdrawal the holder has acknowledged)
    questions/withdrawn/     no longer needed; `orphan: true` when the partner withdrew it for a dead orchestrator

Every write holds the records lock and checks the fencing token like `inbox.claim` does, except an orphan withdrawal.
One move is always: under the lock, repair, stage the rewritten JSON in `.tmp/`, publish it into the target folder,
unlink the source. A crash between the last two leaves the id in two folders; the repair (later state wins) runs
first in every mover and in `list`, so the next `list` clears it. The footer's count takes no lock and never repairs.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import time

from orchlib import address, continuation, inbox, pluginskills, private
from orchlib import questioncount
from orchlib.questioncount import ID_RE, MODE_FILE, MODES, format_age, questions_dir

BadInput = address.BadInput
Refused = address.Refused

FOOTER_STAMP = "footer-seen"
FOOTER_WINDOW_SECONDS = 6 * 3600
HEADER_MAX = 12
# The stored `choice` of a pick list answered with nothing picked (`choices` is then []). Text, so a reader that
# prints `choice` (`orch-questions list`, an older plugin's included) shows what was answered.
NONE_PICKED = "(none picked)"
# Why an empty pick list stays open: `form_reached` is false, so the person may never have reached it.
NOT_REACHED = ("unanswered: the form does not show it was reached (no answers came back, or a single-select in it "
               "has no answer other than skip)")
# A folder's ids are removed when the same id is in one of these later folders.
_LATER = {"open": ("answered", "acted", "withdrawn"), "answered": ("acted",), "withdrawn": ("acted",)}

# Seam the tests replace: runs after the target is published and before the source is unlinked.
_after_publish = lambda: None


def _dir(records, folder):
    return os.path.join(questions_dir(records), folder)


def _tmp(records):
    return _dir(records, ".tmp")


def _now(now):
    return time.time() if now is None else now


def _iso(ts):
    return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name(qid):
    """The file name for an id given as a bare id, a name, or a path."""
    base = os.path.basename(str(qid).rstrip("/"))
    if not base.endswith(".json"):
        base += ".json"
    if not ID_RE.match(base):
        raise BadInput("not a question id: %r" % qid)
    return base


def validate(question):
    """Raise BadInput unless `question` is a form question the question tool accepts (and one `answer` can record).
    `multiSelect: true` is a pick list: independent picks answering one decision. Its labels hold no comma, so the
    tool's joined answer splits back into labels without ambiguity."""
    if not isinstance(question, dict):
        raise BadInput("the question must be a JSON object")
    text, header, options = question.get("question"), question.get("header"), question.get("options")
    if not isinstance(text, str) or not text.strip().endswith("?"):
        raise BadInput("`question` must be text ending with a question mark")
    if not isinstance(header, str) or not header.strip() or len(header) > HEADER_MAX:
        raise BadInput("`header` must be 1-%d characters" % HEADER_MAX)
    if not isinstance(options, list) or not 2 <= len(options) <= 4:
        raise BadInput("`options` must hold 2-4 options")
    labels = []
    for option in options:
        if (not isinstance(option, dict) or not isinstance(option.get("label"), str) or not option["label"].strip()
                or not isinstance(option.get("description"), str) or not option["description"].strip()):
            raise BadInput("each option needs a non-empty `label` and `description`")
        labels.append(option["label"])
    if len(set(labels)) != len(labels):
        raise BadInput("option labels must be unique")
    multi = question.get("multiSelect", False)
    if not isinstance(multi, bool):
        raise BadInput("`multiSelect` must be a boolean")
    if multi and any("," in label or label != label.strip() for label in labels):
        raise BadInput("`multiSelect: true` needs option labels without a comma or edge spaces (the answer is split on "
                       "commas and stripped)")


_VAR_PATH = re.compile(r"(?<![^\s(\[<`\"'\u201c\u2018])(~|\$\{?[A-Za-z_]\w*\}?)/\S*")


def path_problem(text):
    """Why the paths in a question's text cannot be opened from the dialog (None when they can): an absolute path
    must exist from this session and must not run straight into the closing `?` (a terminal's link detector takes
    the `?` into the path); a variable or `~` path never resolves for the partner. The paths are the ones the
    continuation lint reads (`continuation.absolute_paths`): two components, so a slash command or `and/or` is not
    one, and a path with a space goes in backticks."""
    var = _VAR_PATH.search(text)
    if var:
        return "the question names %s, which does not resolve for your partner: give the absolute path" % var.group(0)
    for path in continuation.absolute_paths(text):
        if re.search(re.escape(path) + r"\?", text):
            return "the path %s runs into a question mark: put words after it, mid-sentence" % path
        if not os.path.exists(path):
            return ("the path %s was not found from this session (a path with a space goes in backticks; a route "
                    "or pattern goes in an option description)" % path)
    return None


def _dump(data):
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise BadInput("cannot read %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise BadInput("not a question file: %s" % path)
    return data


def _question_file(path):
    """A question file read as the one shape every reader may rely on, or `BadInput`. The id is the file name's stem
    by construction (`_publish_new` sets it), so a missing one is filled in from the name and one that differs, or is
    not a string, is refused: a mismatch would let a form bind an id the name does not carry. `question`, `answer`
    and `withdrawn` are objects when present; `null` reads as absent, as `bootrows` reads it. A refused file is an
    `unreadable` row, and the writers (`_move`, `mark_notified`) refuse it too: repair or delete it by hand."""
    data = _read_json(path)
    stem = os.path.basename(path)[:-len(".json")]
    if "id" not in data:
        data["id"] = stem
    elif data["id"] != stem:
        raise BadInput("id does not match the file name: %s" % path)
    for field in ("question", "answer", "withdrawn"):
        if data.get(field) is not None and not isinstance(data[field], dict):
            raise BadInput("not a question file (%s is not an object): %s" % (field, path))
    return data


def _names(records, folder):
    try:
        return sorted(n for n in os.listdir(_dir(records, folder)) if ID_RE.match(n))
    except FileNotFoundError:
        return []


def repair(records):
    """Under the lock: remove an id from an earlier folder when a later folder holds it (a mover crashed between its
    publish and its unlink). Returns the removed paths."""
    removed = []
    for folder, later in _LATER.items():
        for name in _names(records, folder):
            if any(os.path.exists(os.path.join(_dir(records, other), name)) for other in later):
                path = os.path.join(_dir(records, folder), name)
                try:
                    os.unlink(path)
                    removed.append(path)
                except OSError:
                    pass
    return removed


def _holder(records, token):
    addr = address.read(records)
    address.require_holder(addr, token)
    return addr


def add(records, token, question, blocking=False, context=None, now=None):
    """Record one question; return the published path. The holder only (`require_holder`, under the lock)."""
    validate(question)
    problem = path_problem(question["question"])
    if problem:
        raise BadInput(problem)
    if context is not None and (not isinstance(context, str) or not context.strip()):
        raise BadInput("--context must be non-empty text")
    ts = _now(now)
    with address.locked(records):
        _holder(records, token)
        body = {"blocking": bool(blocking), "context": context, "created": _iso(ts), "notified_at": None,
                "question": question}
        return _publish_new(records, body)


def _publish_new(records, body):
    """Publish `body` into open/ under a fresh name, with its `id` inside equal to that name. `publish_data` stages
    the bytes before it picks a name, so the name is chosen here and a taken one restarts the staging."""
    for _ in range(inbox.PUBLISH_ATTEMPTS):
        name = inbox.fresh_name("q", "json")
        data = dict(body, id=name[:-len(".json")])
        try:
            return inbox.publish_data(_tmp(records), _dir(records, "open"), _dump(data), lambda n=name: n, "q",
                                      attempts=1)
        except FileExistsError:
            continue
    raise BadInput("could not find a free question name after %d tries" % inbox.PUBLISH_ATTEMPTS)


def _find(records, name, folders):
    for folder in folders:
        path = os.path.join(_dir(records, folder), name)
        if os.path.isfile(path):
            return folder, path
    return None, None


def _move(records, name, src_folder, dst_folder, mutate):
    """The one mover. Callers hold the lock and have repaired."""
    src = os.path.join(_dir(records, src_folder), name)
    data = _question_file(src)
    mutate(data)
    try:
        path = inbox.publish_data(_tmp(records), _dir(records, dst_folder), _dump(data), lambda: name, "move",
                                  attempts=1)
    except FileExistsError:
        raise Refused("%s already exists in %s/: not overwriting it" % (name, dst_folder))
    _after_publish()
    os.unlink(src)
    return path


def _row(path):
    data = _question_file(path)
    data["path"] = os.path.abspath(path)
    return data


def _list(records, folder):
    rows = []
    for name in _names(records, folder):
        try:
            rows.append(_row(os.path.join(_dir(records, folder), name)))
        except BadInput as exc:
            path = os.path.join(_dir(records, folder), name)
            stub = {"id": name[:-len(".json")], "path": path, "unreadable": str(exc)}
            try:
                withdrawn = _read_json(path).get("withdrawn")
            except BadInput:
                withdrawn = None
            if isinstance(withdrawn, dict):  # kept so `list_orphaned` can tell a holder's own withdrawal from an orphan
                stub["withdrawn"] = withdrawn
            rows.append(stub)
    rows.sort(key=lambda r: (str(r.get("created") or ""), r["id"]))
    return rows


def read_open(records):
    """Open questions, oldest first, with no lock and no repair: for a reader that runs at every turn end and may only
    be a moment stale (an answered file can show here for milliseconds). Unreadable rows carry `unreadable`."""
    return _list(records, "open")


def list_open(records):
    """Open questions, oldest first. Repairs first (so it takes the lock exclusively)."""
    with address.locked(records):
        repair(records)
        return _list(records, "open")


def list_answered(records):
    with address.locked(records):
        repair(records)
        return _list(records, "answered")


def list_orphaned(records):
    """Questions the partner withdrew for a dead orchestrator, not yet acknowledged by a holder."""
    with address.locked(records):
        repair(records)
        out = []
        for row in _list(records, "withdrawn"):
            if row.get("unreadable") and "withdrawn" not in row:
                out.append(row)  # its `withdrawn` could not be read at all: never hidden
            elif (row.get("withdrawn") or {}).get("orphan"):
                out.append(row)
        return out


def answer(records, qid, token, choice, notes=None, other=False, none=False, now=None):
    """Record the answer. `choice` is a label (or free text with `other`); for a pick list (`multiSelect: true`) a
    non-empty list of distinct labels, each validated, never with `other` (typed text goes in `notes`). `none` (with
    no `choice`) records a pick list answered with nothing picked. The stored `choice` stays a string (a pick list:
    the labels joined with ", " in option order, or `NONE_PICKED`) and `choices` is added only for a pick list, so
    every reader of `choice` keeps working."""
    name = _name(qid)
    if none and choice:
        raise BadInput("--none takes no --choice")
    picks = [] if none else _picks(choice)
    ts = _now(now)
    with address.locked(records):
        addr = _holder(records, token)
        repair(records)
        return _answer_locked(records, name, addr, picks, notes, other, ts)


def _picks(choice):
    picks = [choice] if isinstance(choice, str) else choice
    if (not isinstance(picks, list) or not picks
            or not all(isinstance(c, str) and c.strip() for c in picks)):
        raise BadInput("--choice must be non-empty")
    return picks


def _choice_text(picks):
    """The stored `choice` of a pick list: its labels joined with ", ", or `NONE_PICKED` for none."""
    return ", ".join(picks) if picks else NONE_PICKED


def _answer_locked(records, name, addr, picks, notes, other, ts):
    """The answer move, for a caller that holds the lock, has checked the holder (`addr`) and has repaired. Empty
    `picks` is a pick list answered with nothing picked."""
    folder, path = _find(records, name, ("open",))
    if folder is None:
        where, _ = _find(records, name, ("answered", "acted", "withdrawn"))
        raise Refused("%s is not open%s" % (name, " (it is %s)" % where if where else ""))
    try:
        question = _question_file(path)["question"]
        labels = [o["label"] for o in question["options"]]
    except (KeyError, TypeError):
        raise BadInput("%s is not a question file (no question options)" % name)
    multi = question.get("multiSelect") is True
    if not picks and not multi:
        raise BadInput("--none is for a pick list (`multiSelect: true`); this question takes one --choice")
    if len(picks) > 1 and not multi:
        raise BadInput("more than one --choice is for a pick list (`multiSelect: true`); this question takes one")
    if multi and other:
        raise BadInput("--other is not for a pick list: pass the picked labels as --choice and typed text as --notes")
    if len(set(picks)) != len(picks):
        raise BadInput("--choice labels must be distinct")
    if not other and any(c not in labels for c in picks):
        raise BadInput("--choice must be one of %s, or pass --other for free text" % labels)
    ordered = [l for l in labels if l in picks] if multi else picks

    def mutate(data):
        data["answer"] = {"choice": _choice_text(ordered) if multi else picks[0], "notes": notes, "at": _iso(ts),
                          "epoch": addr["epoch"], "session_name": addr["name"], "other": bool(other)}
        if multi:
            data["answer"]["choices"] = ordered

    return _move(records, name, "open", "answered", mutate)


def read_question(records, qid):
    """(folder, data) of an answered question, looked for in `answered`, then `acted` (a move publishes the target before
    it removes the source, so a read between the two sees one of them). Reads only: no lock (`address.locked` is not
    re-entrant, and a caller may hold it) and no repair. A malformed id is `BadInput`; an id in neither folder, a file
    that cannot be read, or one with no answer (an acknowledged orphan withdrawal sits in `acted` without one) is
    `Refused`: no answer is no yes."""
    name = _name(qid)
    for folder in ("answered", "acted"):
        path = os.path.join(_dir(records, folder), name)
        if not os.path.isfile(path):
            continue
        try:
            data = _question_file(path)
        except BadInput as exc:
            raise Refused(str(exc))
        if not isinstance(data.get("answer"), dict) or not isinstance(data.get("question"), dict):
            raise Refused("%s holds no answer" % name)
        return folder, data
    raise Refused("%s is not an answered question" % name)


def acted(records, qid, token, now=None):
    name = _name(qid)
    ts = _now(now)
    with address.locked(records):
        _holder(records, token)
        repair(records)
        folder, path = _find(records, name, ("answered", "withdrawn"))
        if folder == "withdrawn" and not (_question_file(path).get("withdrawn") or {}).get("orphan"):
            folder = None  # a withdrawal the holder made itself has nothing to acknowledge
        if folder is None:
            raise Refused("%s is not an answered question or an orphan withdrawal" % name)

        def mutate(data):
            data["acted_at"] = _iso(ts)

        return _move(records, name, folder, "acted", mutate)


def withdraw(records, qid, reason, token=None, orphan=False, now=None):
    """Withdraw an open question. The holder passes its token; `orphan=True` needs none (the partner's word, in
    `reason`) and is allowed on any domain, online included."""
    name = _name(qid)
    if not isinstance(reason, str) or not reason.strip():
        raise BadInput("--reason must say why (and, for an orphan withdrawal, whose word it is)")
    if not orphan and token is None:
        raise BadInput("withdraw needs --token (or --orphan on the partner's word)")
    ts = _now(now)
    with address.locked(records):
        if not orphan:
            _holder(records, token)
        repair(records)
        folder, _ = _find(records, name, ("open",))
        if folder is None:
            where, _ = _find(records, name, ("answered", "acted", "withdrawn"))
            raise Refused("%s is not open%s" % (name, " (it is %s: act on it, don't withdraw it)" % where
                                                 if where == "answered" else " (it is %s)" % where if where else ""))

        def mutate(data):
            data["withdrawn"] = {"reason": reason, "at": _iso(ts), "orphan": bool(orphan)}

        return _move(records, name, "open", "withdrawn", mutate)


def mark_notified(records, qid, token, now=None):
    """Mark first, push second: a second call is `Refused`, and the caller then skips the push."""
    name = _name(qid)
    ts = _now(now)
    with address.locked(records):
        _holder(records, token)
        repair(records)
        folder, path = _find(records, name, ("open",))
        if folder is None:
            raise Refused("%s is not open" % name, cause="not-open")
        data = _question_file(path)
        if data.get("notified_at"):
            raise Refused("%s was already notified at %s" % (name, data["notified_at"]), cause="already-notified")
        data["notified_at"] = _iso(ts)
        private.make_dirs(_tmp(records))
        private.write_replace(path, _dump(data), stage_dir=_tmp(records))


def footer_state(records, now=None):
    """(seen, age): whether the footer stamped `<records>/footer-seen` within 6 hours, and the stamp's age in seconds
    (None when there is no stamp)."""
    try:
        age = max(_now(now) - os.path.getmtime(os.path.join(records, FOOTER_STAMP)), 0)
    except OSError:
        return False, None
    return age <= FOOTER_WINDOW_SECONDS, age


def footer_reaches(records, env=None):
    """(reaches, why): whether the footer counts questions filed in `records`. It scans only
    `<records-root>/<domain>/questions/open/`, so a folder not directly under the root is never counted (and the
    hooks, which look the folder up through the same scan, never file for it). `why` names the reason when not."""
    root = questioncount.records_root(os.environ if env is None else env)
    if root is None:
        return False, "no records root found"
    if os.path.dirname(os.path.realpath(records)) != root:
        return False, "the footer reads the records root %s" % root
    return True, None


def how(records, blocking, live_seats, now=None, env=None, notify=True):
    """Three lines. Line 1: `form` (the partner is at the pane), `disk` (record it and end the turn) or
    `disk+notify` (disk, plus one notification: the question blocks, or the footer is not showing). Line 2: the
    footer's state with its age. Line 3: the partner's mode and where it came from (`ask_mode`), with a note when it
    changes the answer: the watch gap in `form` mode with seats running, or the footer missing in `footer` mode with
    no seat. By the mode: `auto` and `?` ask by form with no seat running, else by disk; `footer` asks by disk, by
    form only when no seat runs and the footer is not showing; `form` always asks by form. A folder the footer cannot
    reach (`footer_reaches`) never gets `disk` (line 2 says so): `form`, except a blocking question that a
    notification can announce (`notify`) stays `disk+notify`. With `notify` false no answer carries a
    notification, so it is `disk` only while the footer is showing, else `form`."""
    if not isinstance(live_seats, int) or live_seats < 0:
        raise BadInput("--live-seats must be a number, zero or more: every roster seat not retired")
    seen, age = footer_state(records, now)
    reach, why = footer_reaches(records, env)
    seen = seen and reach  # a `footer-seen` stamp in a folder the footer does not scan proves nothing
    mode, source = questioncount.ask_mode(os.environ if env is None else env, records)
    note = ""
    if mode == "form":
        first = "form"
        if live_seats > 0:
            note = " (watch gap: seats are running)"
    elif live_seats == 0 and (mode != "footer" or not seen):
        first = "form"
        if mode == "footer":
            note = " (footer not showing: form)"
    elif not notify:
        first = "disk" if seen else "form"  # `seen` is false for a folder the footer cannot reach
    elif not reach:
        first = "disk+notify" if blocking else "form"
    else:
        first = "disk+notify" if blocking or not seen else "disk"
    if not reach:
        second = "footer: will not show this folder (%s)" % why
    elif seen:
        second = "footer: seen %s ago" % format_age(age)
    elif age is None:
        second = "footer: not seen (no stamp yet)"
    else:
        second = "footer: not seen (last %s ago)" % format_age(age)
    return [first, second, "mode: %s (%s)%s" % (mode, source, note)]


def how_notes(lines):
    """The notes `how`'s three lines carry, as (kind, `->` line) pairs: `watch-gap`, `footer-form` (footer mode, no
    seat, no footer), `mode-unknown`, `footer-not-seen`. `how()` stays three lines; the CLI and `orch-boot` print
    these beside them."""
    _first, second, third = lines
    notes = []
    if second.startswith("footer: will not show"):
        notes.append(("footer-unreachable", "-> the footer will not show this folder, whatever your partner's status "
                                            "line holds: tell your partner once per session, in its own short "
                                            "message, that questions here reach them by the form or a notification "
                                            "only; keep records directly under the policy's records-root (an existing "
                                            "directory) to get the footer"))
    if third.endswith("(watch gap: seats are running)"):
        notes.append(("watch-gap", "-> watch gap: your partner chose `form` with seats running, so nothing watches "
                                   "the seats while a form is open; say so once per session, then put up the form"))
    if third.endswith("(footer not showing: form)"):
        notes.append(("footer-form", "-> in `footer` mode with no seat running and no footer showing, the question "
                                     "goes by form"))
    if third.startswith("mode: ? "):
        notes.append(("mode-unknown", "-> the mode is unreadable %s, so it behaves as `auto`: tell your partner once "
                                      "per session which source it is; `/orch-ask-mode auto` clears a file (a directory "
                                      "named `ask-mode` is removed by hand), re-running setup clears the policy line"
                      % third[len("mode: ? "):]))  # `?` never carries a note, so the rest is `(<source>)`
    if second.startswith("footer: not seen"):
        notes.append(("footer-not-seen", "-> the footer is not showing: tell your partner once per session, in its "
                                         "own short message (or the form's prose mirror when one is up), never inside "
                                         "a longer report, and give them `orch-questions snippet` fitted to their "
                                         "status-line script (`--payload-var <the variable it reads stdin into>`, "
                                         "`--leading-newline` when its own output ends without a newline); never "
                                         "write their script or settings"))
    return notes


def how_steps(records, lines, blocking, env=None):
    """The `->` lines `orch-questions how` prints after its three lines: the step for the way it chose, then one per
    note. Only what comes before `add`: `add` prints everything after it. The form step says the hooks file and record
    the form's questions only when they will (`hooks_verdict`); otherwise it says to `add` first."""
    if lines[0] == "form":
        filing, _marking, reason = hooks_verdict(records, os.environ if env is None else env)
        if filing:
            way = ("-> put up the form (the question tool), at most four questions, one per item, with a one-line prose "
                   "mirror of each in the same reply. The plugin's hooks file each question on disk before the form "
                   "shows and record each reply when it returns; act on what the result's orch-questions line says "
                   "(acted after acting). With no \"on disk before the form showed\" line before the form, nothing was "
                   "filed: ask each question still open with orch-questions add")
        else:
            way = ("-> the hooks will not file a form question (%s): record each question with orch-questions add "
                   "first (do what it prints, except ending the turn and any notify step), then put up the form with the same question "
                   "object and a one-line prose mirror; record each reply with orch-questions answer" % reason)
    else:
        way = ("-> pipe the question (the form's own shape; one per call) to orch-questions add with --file -, or write it "
               "to a file in the records folder first, since --file reads nothing outside it and the records root: "
               "orch-questions add --dir %s --token <yours> --file <json|->%s --context \"<what each answer unblocks>\" and do "
               "what `add` prints" % (records, " --blocking" if blocking else ""))
    return [way] + [text for _kind, text in how_notes(lines)]


FORM_AFTER_ADD = ("-> put up the form now with the same question object (the question tool, at most four questions, "
                  "with a one-line prose mirror of each): the footer will not show this question and no notification "
                  "is due, so the form is how your partner sees it. The hooks do not file here, so record each reply "
                  "with orch-questions answer")


def add_steps(records, path, blocking, now=None, env=None, notify=True):
    """What `orch-questions add` prints on success, after the path: the mirror, the mark step (`mark_step`), the
    notify step when `how` would say `disk+notify` (the same predicate), and the last step: end the turn, or, when the
    footer will not show the question and no notification is due, the form (`FORM_AFTER_ADD`)."""
    seen, _age = footer_state(records, now)
    reach, _why = footer_reaches(records, env)
    due = notify and (blocking or (reach and not seen))
    qid = os.path.basename(path)[:-len(".json")]
    steps = ["-> mirror the question as one prose line in your reply: a form or a footer can be missed, the "
             "scrollback line is what is recovered",
             mark_step(records, env)]
    if due:
        steps.append("-> notify: run orch-questions notified %s --dir %s --token <yours> first, then send one "
                     "notification (load the deferred PushNotification; \"not sent\" is an expected outcome); on exit "
                     "3, do what `notified` prints" % (qid, records))
    if not due and not (reach and seen):
        steps.append(FORM_AFTER_ADD)
        return steps
    steps.append("-> end the turn; never sit waiting for the answer: the footer shows the count in an orchestrator's "
                 "own pane (one that runs the snippet), and your partner answers with /orch-questions")
    return steps


# What `notified` prints on exit 3, per refusal cause (`address.Refused.cause`).
_NOTIFIED_STOP = ("-> stop: you don't hold the address online (a successor holds it, it is reseating, or you never "
                  "went online): send no notification, act on nothing and tell your partner")
NOTIFIED_NEXT = {
    "no-address": _NOTIFIED_STOP,
    "not-holder": _NOTIFIED_STOP,
    "not-online": _NOTIFIED_STOP,
    "closed": "-> stop: this effort is closed, so no session holds its address: send no notification, act on nothing "
              "and tell your partner; reopening is their call",
    "not-open": "-> skip the push: the question is no longer open (answered or withdrawn)",
    "already-notified": "-> skip the push: the question is already marked as notified (the mark is written before the "
                        "push, so delivery is unconfirmed); tell your partner if you doubt it arrived",
}


def _mode_holder(records, token):
    """The address, when `token` holds it and it is online. A refusal says who does hold it (and its state), so the
    partner knows which pane the switch belongs in; no address file is its own refusal."""
    addr = address.read(records)  # a corrupt address is BadInput (exit 2)
    try:
        address.require_holder(addr, token)
    except Refused as exc:
        if addr is None:
            raise Refused("no address file in %s: the orchestrator must set itself online first" % records)
        raise Refused("%s; the address is held by session %s (%s)" % (exc, addr["name"], addr["state"] or "no state"),
                      cause=exc.cause)
    return addr


def _write_mode(records, mode):
    path = os.path.join(records, MODE_FILE)
    private.write_replace(path, (mode + "\n").encode("utf-8"))


def set_mode(records, token, mode):
    """Write `<records>/ask-mode`; return the mode. The holder only, under the lock; the file lands by temp + replace."""
    if mode not in MODES:
        raise BadInput("the mode must be one of %s, found %r" % (", ".join(MODES), mode))
    with address.locked(records):
        _mode_holder(records, token)
        _write_mode(records, mode)
    return mode


def toggle_mode(records, token, env=None):
    """`auto` goes to `footer`; `footer`, `form` and `?` go to `auto`, judged on the resolved mode (file, policy or
    default). The read and the write share one lock, so two toggles never read the same value. Returns the new mode."""
    with address.locked(records):
        _mode_holder(records, token)
        current, _ = questioncount.ask_mode(os.environ if env is None else env, records)
        new = "footer" if current == "auto" else "auto"
        _write_mode(records, new)
    return new


# --- The form path: the plugin's hooks file the question tool's questions and record its replies. ---------------

BIND_FOLDER = ".bind"
BIND_TTL_SECONDS = 86400
_CALL_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _session_holder(records, session):
    """The address, when `session` is the session id it records, it is `online` and it carries a token: the fence the
    question hooks use instead of a token (they have the session id from the harness's payload, never a token). The
    check runs under the caller's lock on the same read `require_holder` makes; a successor going online rewrites or
    drops `session:` under that lock, so a predecessor's hook is refused from then on, as a stale token is."""
    addr = address.read(records)
    if addr is None:
        raise Refused("no address file in %s" % records, cause="no-address")
    if addr.get("state") == "closed":
        raise address.closed_refusal(addr)
    if not addr.get("token") or not isinstance(session, str) or not session or addr.get("session") != session:
        raise Refused("this session does not hold the address in %s" % records, cause="not-holder")
    if addr.get("state") != "online":
        raise Refused("the address in %s is not online" % records, cause="not-online")
    return addr


def _bind_path(records, call):
    if not isinstance(call, str) or not _CALL_RE.match(call):
        raise BadInput("not a tool call id: %r" % (call,))
    return os.path.join(_dir(records, BIND_FOLDER), call + ".json")


def _prune_bindings(records, ts):
    """Drop bindings older than a day: a form dismissed or clarified gets no reply, so its binding is never read."""
    folder = _dir(records, BIND_FOLDER)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        path = os.path.join(folder, name)
        try:
            if ts - os.path.getmtime(path) > BIND_TTL_SECONDS:
                os.unlink(path)
        except OSError:
            pass


def _write_binding(records, path, data):
    private.make_dirs(_tmp(records))
    private.make_dirs(os.path.dirname(path))
    private.write_replace(path, _dump(data), stage_dir=_tmp(records))


def form_item_problem(item):
    """Why disk cannot hold this form item (None when it can): it needs question text and options with unique labels,
    or no reply could be recorded against it. `validate()` is stricter on purpose and is not applied: the tool, not
    `add`, decides what a form holds."""
    if not isinstance(item, dict):
        return "not a question object"
    if not isinstance(item.get("question"), str) or not item["question"].strip():
        return "no question text"
    options = item.get("options")
    if not isinstance(options, list) or not options:
        return "no options"
    labels = [o.get("label") if isinstance(o, dict) else None for o in options]
    if not all(isinstance(l, str) and l.strip() for l in labels):
        return "an option has no label"
    if len(set(labels)) != len(labels):
        return "option labels repeat"
    return None


class FormFilingError(Exception):
    """`file_form` failed part-way: `filed` holds the rows already on disk (status `filed` or `on disk`, with ids), so
    the failure line names them and the footer count and the line agree. Nothing is rolled back."""

    def __init__(self, message, filed):
        super().__init__(message)
        self.filed = filed


def shape(question):
    """The question object a form and an `add` agree on: text, header, each option's label and description, and whether
    it is a pick list. Two questions of one shape are the same question, whatever else a file around them holds."""
    options = question.get("options") if isinstance(question, dict) else None
    if not isinstance(options, list):
        return None
    return (question.get("question"), question.get("header"),
            [(o.get("label"), o.get("description")) if isinstance(o, dict) else None for o in options],
            question.get("multiSelect") is True)


def file_form(records, session, call, items, now=None):
    """File the question tool's questions (`items`, its `tool_input.questions`) before the form shows; return one row
    per item: {text, header, status (`filed`, `on disk` or `skipped`), id, reason, replaces}.

    An open file with the same question object (text, header, options, pick list or not) that this call has not
    already taken is reused (`on disk`): a question `add`ed first, or put up again unchanged, is not filed twice. The
    same text with anything else changed is filed new, and `replaces` names the oldest open file with that text, which
    the model withdraws if the new one replaces it. The call's binding (`questions/.bind/<call>.json`) records which
    file each item is; `record_form` answers only those, and a second filing of the same call (the other plugin's
    hook) reads the binding and writes nothing. The online holder's session only (`_session_holder`)."""
    path = _bind_path(records, call)
    if not isinstance(items, list):
        raise BadInput("the question tool's questions must be a list")
    ts = _now(now)
    with address.locked(records):
        _session_holder(records, session)
        repair(records)
        _prune_bindings(records, ts)
        if os.path.isfile(path):
            return [dict(row) for row in _read_json(path).get("items") or []]
        rows, taken, open_rows = [], set(), None
        for item in items:
            problem = form_item_problem(item)
            text = item.get("question") if isinstance(item, dict) else None
            header = item.get("header") if isinstance(item, dict) else None
            row = {"text": text, "header": header, "status": None, "id": None, "reason": None, "replaces": None}
            if problem:
                row.update(status="skipped", reason=problem)
                rows.append(row)
                continue
            if open_rows is None:
                open_rows = [r for r in _list(records, "open") if isinstance(r.get("question"), dict)]
            same_text = [r for r in open_rows if r["question"].get("question") == text and r["id"] not in taken]
            matches = [r for r in same_text if shape(r["question"]) == shape(item)]
            if len(matches) > 1:  # which file the form shows is not decidable here: bind none, file nothing new
                row.update(status="ambiguous", reason="ambiguous: %d open files hold this question (%s)"
                           % (len(matches), ", ".join(r["id"] for r in matches)))
                rows.append(row)
                continue
            if matches:
                row.update(status="on disk", id=matches[0]["id"])
            else:
                body = {"blocking": False, "context": None, "created": _iso(ts), "notified_at": None,
                        "question": item}
                try:
                    qid = os.path.basename(_publish_new(records, body))[:-len(".json")]
                except Exception as exc:  # name what is already filed; nothing is rolled back
                    raise FormFilingError("%s: %s" % (type(exc).__name__, exc), [r for r in rows if r["id"]])
                row.update(status="filed", id=qid, replaces=same_text[0]["id"] if same_text else None)
            taken.add(row["id"])
            rows.append(row)
        _write_binding(records, path, {"call": call, "session": session, "created": _iso(ts), "items": rows})
        return rows


def form_reached(items, answers):
    """Whether a returned form shows the person reached its pick lists: `answers` is a dict (a Post that carried
    none is not a submitted form) and every single-select in `items` has a text answer under a text no other item
    shares: non-blank and not `skip` alone (any case), which defers the question rather than answers it. The tool
    result has no key for a pick list submitted with nothing ticked, and none for a question the person skipped past
    (`docs/platform-notes.md` § The question tool's multi-select answer), so only an answered single-select shows the
    form was walked; a form of pick lists only is taken as reached."""
    if not isinstance(answers, dict) or not isinstance(items, list):
        return False
    texts = [i.get("question") for i in items if isinstance(i, dict)]
    for i in items:
        if not isinstance(i, dict) or i.get("multiSelect") is True:
            continue
        reply = answers.get(i.get("question"))
        if texts.count(i.get("question")) > 1 or not isinstance(reply, str) or reply.strip().lower() in ("", "skip"):
            return False
    return True


def map_reply(question, reply, reached=False):
    """(picks, notes, other) for the form's reply to `question`, or (None, why) when it records nothing. A
    single-select: an exact label, else `skip` (any case) leaves it open, else the typed text with `other`. A pick
    list: the parts that are labels, in option order, with the rest in `notes`. On a pick list with no label (no
    reply, a blank one, an empty list, or text only), `reached` (`form_reached`) records it with no pick, typed text
    in `notes`, except `skip` alone (any case), which leaves it open as on a single-select; otherwise it stays open.
    A pick list with a comma in a label and text in the reply records nothing, because the tool joins labels with
    ", " and the reply cannot be split back reliably (`add` refuses such a label, so only a form built against the
    rule reaches this)."""
    multi = question.get("multiSelect") is True
    empty = reply is None or reply == [] or (isinstance(reply, str) and not reply.strip())
    if empty and multi and reached:
        return ([], None, False), None
    if empty:
        return None, "unanswered" if reached or not multi else NOT_REACHED
    if not isinstance(reply, str):
        return None, "the reply is not text"
    labels = [o["label"] for o in question["options"]]
    if multi:
        comma = next((l for l in labels if "," in l), None)
        if comma is not None:
            return None, 'ambiguous: a pick list with a comma in a label ("%s") cannot be split reliably' % comma
        parts = [p.strip() for p in reply.strip().split(",")]
        picks = [l for l in labels if l in parts]
        if not picks and reply.strip().lower() == "skip":
            return None, "skip"
        if not picks and not reached:
            return None, "no option picked: %s" % NOT_REACHED
        rest = [p for p in parts if p and p not in labels]
        return (picks, ", ".join(rest) or None, False), None
    if reply in labels or reply.strip() in labels:
        return ([reply if reply in labels else reply.strip()], None, False), None
    if reply.strip().lower() == "skip":
        return None, "skip"
    return ([reply.strip()], None, True), None


def record_form(records, session, call, items, answers, now=None):
    """Record the form's replies (`answers`, keyed by question text, as the tool returns them) on the files this call
    bound; return one row per bound item: {text, header, status, id, choice, notes, why, where}. Statuses: `recorded`
    (a label, a pick list with nothing picked in a form `form_reached` says was walked, or found already answered:
    the other plugin's hook recorded it), `typed` (free text on a single-select,
    recorded with `other`), `left open` (`why`), `not open` (withdrawn or acted meanwhile; `where`), `skipped` (never
    filed), `not bound` (no binding for this call, or the item is not the one bound), `failed` (`why`: that file could
    not be recorded; the others stand). Nothing is matched by text alone. The binding stays for `file_form`'s
    one-day prune, so the other plugin's hook recording the same call reads `recorded`, not `not bound`."""
    path = _bind_path(records, call)
    reached = form_reached(items, answers)
    answers = answers if isinstance(answers, dict) else {}
    items = items if isinstance(items, list) else []
    ts = _now(now)
    with address.locked(records):
        addr = _session_holder(records, session)
        repair(records)
        if not os.path.isfile(path):
            return [{"text": i.get("question") if isinstance(i, dict) else None,
                     "header": i.get("header") if isinstance(i, dict) else None, "status": "not bound", "id": None}
                    for i in items]
        rows = []
        bound_items = _read_json(path).get("items") or []
        counts = {}
        for bound in bound_items:  # every item with the text counts, bound or not: the answer key is shared
            counts[bound.get("text")] = counts.get(bound.get("text"), 0) + 1
        for index, bound in enumerate(bound_items):
            row = {"text": bound.get("text"), "header": bound.get("header"), "id": bound.get("id"), "status": None,
                   "choice": None, "notes": None, "why": None, "where": None}
            rows.append(row)
            if not row["id"]:
                row.update(status="left open" if bound.get("status") == "ambiguous" else "skipped",
                           why=bound.get("reason"))
                continue
            if row["text"] is not None and counts.get(row["text"], 0) > 1:  # the tool keys answers by text: one
                row.update(status="left open", why="ambiguous: %d items in this form share this text, and the tool "
                           "returns one answer for it" % counts[row["text"]])  # reply cannot tell these apart
                continue
            given = items[index] if index < len(items) else None
            if not isinstance(given, dict) or given.get("question") != row["text"]:
                row["status"] = "not bound"
                continue
            name = _name(row["id"])
            folder, fpath = _find(records, name, ("open", "answered", "acted", "withdrawn"))
            if folder == "answered":  # the other plugin's hook recorded it first: report it the same way
                try:
                    given_answer = _question_file(fpath).get("answer") or {}
                    row.update(status="typed" if given_answer.get("other") else "recorded",
                               choice=given_answer.get("choice"), notes=given_answer.get("notes"))
                except (BadInput, OSError, AttributeError) as exc:  # one damaged file never stops the others
                    row.update(status="failed", why=str(exc) or type(exc).__name__)
                continue
            if folder != "open":
                row.update(status="not open", where=folder or "gone")
                continue
            try:
                mapped, why = map_reply(_question_file(fpath)["question"], answers.get(row["text"]), reached)
                if mapped is None:
                    row.update(status="left open", why=why)
                    continue
                picks, notes, other = mapped
                _answer_locked(records, name, addr, picks, notes, other, ts)
            except (BadInput, Refused, OSError, KeyError, TypeError) as exc:  # one bad file never undoes the others
                row.update(status="failed", why=str(exc) or type(exc).__name__)
                continue
            row.update(status="typed" if other else "recorded", choice=_choice_text(picks), notes=notes)
        return rows


def bound_ids(records, call):
    """The ids a call's binding names ([] when there is none or it cannot be read). Takes no lock: it serves the
    failure line, which must not wait."""
    try:
        return [row["id"] for row in _read_json(_bind_path(records, call)).get("items") or []
                if isinstance(row, dict) and row.get("id")]
    except (BadInput, OSError, TypeError, KeyError):
        return []


def _label(row):
    return ("%s %s" % (row.get("id") or "", row.get("header") or row.get("text") or "")).strip()


def form_filed_line(records, rows):
    """The `additionalContext` the Pre hook prints after `file_form`."""
    disk = [r for r in rows if r["status"] in ("filed", "on disk")]
    parts = []
    if disk:
        parts.append("orch-questions: on disk before the form showed, so the sidebar mark and the other orchestrators' footers "
                     "count it: %s (the plugin records each reply when the form returns; if no form showed, withdraw "
                     "each with orch-questions withdraw <id> --dir %s --token <yours> --reason \"no form\"). After the "
                     "form, your prose line names each id with its recorded choice, or open."
                     % ("; ".join(_label(r) for r in disk), records))
    for r in disk:
        if r.get("replaces"):
            parts.append("%s was filed new because its options changed: withdraw %s if it replaces it."
                         % (_label(r), r["replaces"]))
    for r in rows:
        if r["status"] == "ambiguous":
            parts.append("%s: %s; record its reply with orch-questions answer <one of those ids> --dir %s --token "
                         "<yours> --choice <label>." % (r.get("header") or r.get("text") or "a question", r["reason"],
                                                         records))
    for r in rows:
        if r["status"] == "skipped":
            parts.append("NOT on disk: %s (%s): ask it with orch-questions add if it is still open after the form."
                         % (r.get("header") or r.get("text") or "a question", r.get("reason")))
    return " ".join(parts)


def _clarify_step(qid, records):
    """What to do with typed text recorded as an answer that may be a request to clarify."""
    return ("if they ask for clarification rather than answer, run orch-questions acted %s --dir %s --token <yours> "
            "(it is recorded, so it cannot be withdrawn), answer in prose, then ask it again as a new question the way "
            "orch-questions how says." % (qid, records))


def form_recorded_line(records, rows, mark=None):
    """The `additionalContext` the Post hook prints after `record_form`; `mark` is the by-hand mark step to add when
    the replies changed the open count and no mark hook is running."""
    parts = []
    done = [r for r in rows if r["status"] in ("recorded", "typed")]
    if done:
        parts.append("orch-questions: recorded %s: act on each, then orch-questions acted <id> --dir %s --token <yours>; "
                     "your prose line names each id and recorded choice."
                     % ("; ".join("%s = %s%s" % (_label(r), r["choice"], " + %s" % r["notes"] if r.get("notes") else "")
                                  for r in done), records))
        if mark:
            parts.append(mark)
    for r in rows:
        if r["status"] == "typed":
            parts.append("%s = typed text \"%s\": %s" % (_label(r), r["choice"], _clarify_step(r["id"], records)))
        elif r["status"] == "recorded" and r["choice"] == NONE_PICKED and r.get("notes"):
            parts.append("%s = nothing picked, with typed text \"%s\": read the text before you act on none: it may "
                         "name picks or ask for something else; %s"
                         % (_label(r), r["notes"], _clarify_step(r["id"], records)))
    left = [r for r in rows if r["status"] == "left open"]
    if left:
        parts.append("Left open (the sidebar mark and the footers keep showing them; /orch-questions answers them "
                     "later): %s." % "; ".join("%s (%s)" % (_label(r), r["why"]) for r in left))
    for r in left:
        if str(r.get("why")).startswith("ambiguous"):
            parts.append("%s: record the one they meant by hand: orch-questions answer %s --dir %s --token <yours> "
                         "--choice <label>." % (_label(r), r["id"] or "<one of the ids above>", records))
    for r in rows:
        if r["status"] == "not bound":
            parts.append("NOT recorded: %s (the form was not filed by the hooks): if it is on disk (orch-questions "
                         "list), record the reply with orch-questions answer." % (r.get("header") or r.get("text")))
        elif r["status"] == "not open":
            parts.append("NOT recorded: %s is %s." % (_label(r), r["where"]))
        elif r["status"] == "failed":
            parts.append("NOT recorded: %s (%s): record it with orch-questions answer %s --dir %s --token <yours>."
                         % (_label(r), r["why"], r["id"], records))
    return " ".join(parts)


def form_failed_line(records, event, call, error, filed=None):
    """What a question hook prints when it failed: Pre, the questions are not on disk; Post, the replies are not
    recorded, naming the bound ids when the binding can be read."""
    if event == "PreToolUse":
        said = ("orch-questions: the form's questions are NOT on disk (%s): ask each one still open after the form "
                "with orch-questions add" % error)
        if filed:
            said += (". Already on disk, so do not add them again: %s; each is answered with orch-questions answer "
                     "<id> --dir %s --token <yours> --choice <label>, or withdrawn with orch-questions withdraw <id> "
                     "--dir %s --token <yours> --reason \"form not shown\""
                     % ("; ".join(_label(r) for r in filed), records, records))
        return said
    ids = bound_ids(records, call) if records else []
    return ("orch-questions: replies NOT recorded (%s): run orch-questions answer <id> --dir %s --token <yours> "
            "--choice <label> (--none for a pick list submitted with nothing ticked, when every single-select in "
            "its form has an answer other than skip) for each of %s"
            % (error, records, ", ".join(ids) or "the bound questions"))


def hooks_verdict(records, env):
    """(filing, marking, reason): whether the question hooks act for `records` in this session, so the commands say
    so instead of a by-hand step. Filing: this session (`CLAUDE_CODE_SESSION_ID`) is the online holder the footer's
    lookup finds, it is `records`, and a question hook has run for it since it went online (`hook_seen` on either
    stamp: the preset's hook files through `hook-sync` too). An installed hook is no evidence: a plugin enabled or
    updated mid-session loads its hooks only in the next session. Marking: filing, the backend preset's mark hook is
    installed and enabled, and it has run since going online. `reason` names the first that fails (None when both
    hold)."""
    from orchlib import bootrows  # bootrows imports this module

    reaches, why = footer_reaches(records, env)
    if not reaches:
        return False, False, "the hooks look for the records only under the records root (%s)" % why
    here = questioncount.here_records(env, env.get("CLAUDE_CODE_SESSION_ID"))
    if here is None or here != os.path.realpath(records):
        return False, False, ("this session is not the online holder of %s (no session id, another folder is newer, "
                              "or not online)" % records)
    marked = hook_seen(records, MARK_HOOK_STAMP)
    if not (marked or hook_seen(records, FORM_HOOK_STAMP)):
        return False, False, "no question hook has run in this session since it went online"
    status = pluginskills.hook_status(env, bootrows.BACKEND_SKILL[0], MARK_HOOK)
    if status != "ok":
        return True, False, "the backend preset's mark hook is not installed (%s)" % status
    if not marked:
        return True, False, "the mark hook has not run in this session since it went online"
    return True, True, None


MARK_HOOK = os.path.join("hooks", "question_mark.py")
MARK_HOOK_STAMP = "mark-hook-seen"
FORM_HOOK_STAMP = "form-hook-seen"


def stamp_mark_hook(records, session):
    """`hook-sync` writes `<records>/mark-hook-seen` each time the preset's hook reaches it for the online holder:
    the evidence `hooks_verdict` needs, because an installed file does not prove this session loaded the hook (it was
    installed after the session started, or hooks are off). The stamp holds the session id that wrote it. False when
    `session` does not hold the address (nothing written)."""
    return _stamp(records, MARK_HOOK_STAMP, session)


def stamp_form_hook(records, session):
    """`form_hook` writes `<records>/form-hook-seen` each time it acts on the question tool for the online holder:
    the same evidence, for filing."""
    return _stamp(records, FORM_HOOK_STAMP, session)


def _stamp(records, name, session):
    """Write the stamp under the records lock, holder check first, so a session that lost the address between the
    hook's lookup and here leaves no evidence for its successor. A write failure is silent (still True)."""
    try:
        with address.locked(records):
            _session_holder(records, session)
            private.write_replace(os.path.join(records, name), session.encode("utf-8"))
    except Refused:
        return False
    except OSError:
        pass
    return True


def hook_seen(records, name):
    """True when the stamp `name` was written by the session the address names now and is no older than its `since`
    (the hook ran for the session online now: a rename keeps `since`, so the session id is what tells a resumed
    session from its predecessor)."""
    try:
        path = os.path.join(records, name)
        stamped = os.path.getmtime(path)
        with open(path, encoding="utf-8") as fh:
            who = fh.read().strip()
        addr = address.read(records) or {}
        since = address.parse_since(addr.get("since"))
    except (OSError, BadInput, ValueError):
        return False
    return since is not None and stamped >= since and bool(who) and who == addr.get("session")


def mark_step(records, env=None):
    """The mark line `add`, `answer` and `withdraw` print: the hooks do it, or by hand with the reason. It runs after
    the command's write, so a verdict that cannot be read says by hand instead of failing a done command."""
    try:
        _filing, marking, reason = hooks_verdict(records, os.environ if env is None else env)
    except Exception as exc:  # the write is done: never turn it into a failure
        marking, reason = False, "their state could not be read: %s: %s" % (type(exc).__name__, exc)
    if marking:
        return MARK_STEP_HOOKS
    return MARK_STEP_BY_HAND % reason


MARK_STEP_HOOKS = ("-> your backend preset's hooks re-mark your sidebar row after this call and at every turn end; run "
                   "its mark by hand only at boot or when a hook printed that the mark failed (not after acted: it does "
                   "not change the open count)")
MARK_STEP_BY_HAND = ("-> run your backend preset's mark step by hand, if it has one (the hooks will not: %s); not after "
                     "acted: it does not change the open count. A failed mark never blocks: the question on disk is the "
                     "record")


FORM_TOOL = "AskUserQuestion"
FORM_EVENTS = ("PreToolUse", "PostToolUse")


def form_hook(env, data, say=True, marked=False):
    """What a question hook does with one hook payload: `(records, line)`. `records` is the folder this session holds
    online (None: not here, and nothing was done). `line` is the `additionalContext` for the model, or None: the
    payload is not the question tool's Pre or Post, or it is a subagent's (`agent_id`: it shares its parent's session
    id, and its form is not the orchestrator's question), or the other plugin's hook said it first (`_claim_line`;
    `say=False` neither says nor claims it). A failure becomes the failure line, never an exception."""
    if not isinstance(data, dict):
        return None, None
    records = questioncount.here_records(env, data.get("session_id"))
    event = data.get("hook_event_name")
    if records is None or data.get("agent_id") or data.get("tool_name") != FORM_TOOL or event not in FORM_EVENTS:
        return records, None
    session, call = data.get("session_id"), data.get("tool_use_id")
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if not stamp_form_hook(records, session):
        return None, None  # the address moved on since the lookup: this hook is a stale session's
    try:
        if event == "PreToolUse":
            line = form_filed_line(records, file_form(records, session, call, tool_input.get("questions")))
        else:
            response = data.get("tool_response") if isinstance(data.get("tool_response"), dict) else {}
            answers = response.get("answers") if isinstance(response.get("answers"), dict) \
                else tool_input.get("answers")
            mark = None if marked else mark_step(records, dict(env, CLAUDE_CODE_SESSION_ID=session))
            line = form_recorded_line(records, record_form(records, session, call, tool_input.get("questions"),
                                                           answers), None if mark == MARK_STEP_HOOKS else mark)
        return records, (line if say and line and _claim_line(records, call, event) else None)
    except Refused:
        return None, None  # lost the address while filing: nothing was written, nothing to say
    except Exception as exc:  # a hook's own failure is a line for the model, never a broken session
        return records, form_failed_line(records, event, call, "%s: %s" % (type(exc).__name__, exc),
                                         getattr(exc, "filed", None))


def _claim_line(records, call, event):
    """True for the first of the core's hook and a preset's `hook-sync` to say the line for this call and event, so
    the model reads it once when both plugins' hooks run. An `O_EXCL` marker beside the call's binding (pruned with
    it)."""
    marker = _bind_path(records, call)[:-len(".json")] + ".%s.said" % event
    try:
        private.make_dirs(os.path.dirname(marker))
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return False
    except OSError:
        pass  # best effort: an unwritable marker never turns a done filing into a failure; the line may print twice
    return True


def hook_sync(env, data):
    """`orch-questions hook-sync` for a backend preset's hook, once the payload's session is here: do what the core
    question hook does for this payload (idempotent with it: the call's binding and the records lock), stamp
    `mark-hook-seen` (not for the retrier's synthetic `Retry` payload: a retrier is no evidence the hook loads), and
    return `(records, open count, line)`. `line` is the `additionalContext` for the model when this call said it
    first, else None: a preset loaded without the core's hook must say it, and with both it is said once. A filing
    or recording failure still returns the records and count, so the mark runs. It files and answers on the
    payload's session id, checked under the lock against the address's `session:`. That id is plain text in the
    address file, so the id alone is no gate: the caller is (a hook, by full path, under no allow rule, with a
    payload naming another session than this process's refused before this runs). None when the session is not
    here or lost the address meanwhile."""
    records, line = form_hook(env, data, say=bool(env.get("ORCH_HOOK_SYNC_CONTEXT")),
                              marked=data.get("hook_event_name") != "Retry")  # the preset's own hook marks next
    if records is None:
        return None
    if data.get("hook_event_name") != "Retry" and not stamp_mark_hook(records, data.get("session_id")):
        return None
    return records, questioncount.count_open(records), line

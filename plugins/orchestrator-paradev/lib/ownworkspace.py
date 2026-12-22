"""The logic of `orch-own-workspace`: read this session's own workspace after a boot and classify the
predecessor's terminal. The command (`bin/orch-own-workspace`) holds the argument parsing, the usage text and the
exit; `run` takes the parsed options and prints the report, and raises `paradevws.Stop` with the exit code.
"""
import calendar
import math
import os
import re
import shlex
import sys
import time
import urllib.parse

import closeguard
import orcname
import paradevws
import screens
from paradevws import Stop, agent_states, panes_of, tag_set

UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
ME_TERMINAL = re.compile(r"\bterminal\W{0,3}(%s)" % UUID)
RERUN = ("  -> expected right after a re-seat: run this command again in a minute; report it only if it is still "
         "running then")
REPORT_NEXT = "  -> report it to your partner; never close it, never message it"


def address_fields(records):
    """The `key: value` lines of ONE `orch-inbox address get`, as a dict (prev_terminal, since and state come from the
    same read)."""
    proc = paradevws.run(["orch-inbox", "address", "get", "--dir", records])
    if proc.returncode != 0:
        raise Stop(paradevws.EXIT_FAILED, "orch-inbox address get failed: %s" % (proc.stderr.strip() or proc.returncode))
    return paradevws.address_fields(proc.stdout)


def clock_override():
    """$ORCH_OWN_WORKSPACE_NOW, epoch seconds: the clock the hand-over window judges against (a test hook; unset, the
    real clock). A value that is not a number is ignored."""
    try:
        return float(os.environ["ORCH_OWN_WORKSPACE_NOW"])
    except (KeyError, ValueError):
        return None


def since_epoch(fields):
    """(epoch seconds of the address's online stamp, None) or (None, why there is none): the stamp must be there,
    readable, and the address `online`."""
    state = fields.get("state")
    if state == "reseating":
        return None, "the address state is reseating, not online: a reseating stamp is not an online stamp"
    if state != "online":
        return None, "the address state is %s, not online: only an online address carries a hand-over time" % (
            state or "unknown")
    try:
        return calendar.timegm(time.strptime(fields.get("since", ""), "%Y-%m-%dT%H:%M:%SZ")), None
    except ValueError:
        return None, "no hand-over time on the address (since: %r is absent or unreadable)" % fields.get("since")


def handover_state(fields, session_id, now=None, located=None):
    """([target terminals], None) when the hand-over path's ADDRESS conditions hold on this read, else ([], why not):
    the address is `online`, names this session, names a target, and has a readable `handover_since` (the time a new
    token went online over a reseating) under screens.HANDOVER_MAX_AGE old. The age is the hand-over's, never
    `since`'s: the holder's own writes move `since`. A `prev_terminal` with no `handover_since` is an address written
    before that field, so the path does not apply. The screen conditions are `Reader.hand_over`'s.

    The targets: `located` (the terminal `orch-roster locate` names for the address's `prev_session`: positively the
    predecessor's session) and the address's `prev_terminal`. A `handover_by: hand` hand-over was started by hand, so
    its `prev_terminal` was never shown to run the predecessor's session: it is a target only when it is the located
    terminal. An address with no `handover_by` (written before the field) keeps the `prev_terminal` alone."""
    if not session_id:
        return [], "off: this session's id is unknown ($CLAUDE_CODE_SESSION_ID is unset and no --session)"
    state = fields.get("state")
    if state != "online":
        return [], "off: the address state is %s, not online (the successor has not come online)" % (state or "unknown")
    held = fields.get("session")
    if not held:
        return [], "off: the address names no session id, so it cannot be shown to be this session's"
    if held != session_id:
        return [], "off: the address names another session (%s), not this one (%s)" % (held, session_id)
    prev, by = fields.get("prev_terminal"), fields.get("handover_by")
    if by is None:
        targets = [prev] if prev else []
    else:
        targets = [located] if located else []
        if prev and prev != located and by != "hand":
            targets.append(prev)
    if not targets:
        if by == "hand" and prev:
            return [], ("off: the successor was started by hand (handover_by: hand), so the address's prev_terminal is "
                        "taken only when its prev_session is located to it, and it was not")
        return [], "off: the address names no prev_terminal and its prev_session was not located to a terminal"
    if not fields.get("handover_since"):
        return [], ("off: the address records no hand-over time (no handover_since: an address written before that "
                    "field, or not a hand-over); only the strict screen path applies")
    try:
        since = calendar.timegm(time.strptime(fields["handover_since"], "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return [], "off: no hand-over time on the address (handover_since: %r is unreadable)" % fields["handover_since"]
    age = (time.time() if now is None else now) - since
    if age >= screens.HANDOVER_MAX_AGE:
        return [], "off: the hand-over was %d minutes ago; the hand-over path holds under %d minutes" % (
            age // 60, screens.HANDOVER_MAX_AGE // 60)
    return targets, None


LOCATED_LABEL = "address prev_session (located)"


def locate_prev(address, session_id):
    """(terminal or None, note or None): the terminal the address's `prev_session` runs in now, by
    `orch-roster locate` (the core's read of its own session state and Claude Code's session registry), asked only
    when the address is `online` for this session and names a different `prev_session`. Anything short of a
    `located <terminal>` line on exit 0 (unlocated, an older core with no `locate` verb, a failed run) names no
    terminal, and the note says why."""
    prev = address.get("prev_session")
    if (address.get("state") != "online" or not session_id or address.get("session") != session_id or not prev
            or prev == session_id):
        return None, None
    head = "note: the address's prev_session %s was not located to a terminal" % prev
    try:
        proc = paradevws.run(["orch-roster", "locate", "--session", prev])
    except (OSError, Stop) as exc:
        return None, "%s (orch-roster could not be run: %s)" % (head, exc)
    out = (proc.stdout or "").strip().splitlines()
    first = out[0].strip() if out else ""
    if proc.returncode == 0 and first.startswith("located "):
        tid = first[len("located "):].strip()
        if re.fullmatch(UUID, tid):
            return tid, None
        return None, "%s (orch-roster locate printed %r, not a terminal id)" % (head, first[:80])
    if proc.returncode == 1 and first.startswith("unlocated "):
        return None, "%s (%s)" % (head, first[len("unlocated "):][:200])
    why = ((proc.stderr or "").strip().splitlines() or [first or "no output"])[-1][:200]
    return None, "%s (orch-roster locate exit %s: %s; a core older than the locate verb cannot locate it)" % (
        head, proc.returncode, why)


def me_terminal(path):
    """The terminal id on the `- Me:` bullet of `## Roster`: the first UUID directly after the word `terminal`. The
    bullet runs over its indented continuation lines. (id or None, note or None)"""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
    except OSError as exc:
        return None, "note: the continuation is not readable (%s): no Me-line candidate" % exc
    in_roster = False
    bullet = None
    for line in lines:
        if line.startswith("## "):
            in_roster = line.strip() == "## Roster"
            if bullet is not None:
                break
            continue
        if not in_roster:
            continue
        if bullet is None:
            if line.startswith("- Me:"):
                bullet = [line]
            continue
        if line.startswith("  ") and line.strip():
            bullet.append(line)
        else:
            break
    if bullet is None:
        return None, None
    found = ME_TERMINAL.search(" ".join(l.strip() for l in bullet))
    return (found.group(1) if found else None), None


def roster_rows(records):
    """The roster file's rows, parsed: ([(kind, fields)], note). ([], None) when the file is absent; ([], note) when it
    does not parse or cannot be read (never an exit 1)."""
    if not os.path.exists(os.path.join(records, "roster")):
        return [], None
    try:
        proc = paradevws.run(["orch-roster", "--dir", records, "show"])
    except (OSError, Stop):
        return [], "note: orch-roster could not be run: no roster-file candidate"
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout or "").strip().splitlines()
        return [], "note: the roster file is not readable (%s): falling back to the Me line" % (why[-1] if why else proc.returncode)
    return closeguard.parse_roster(proc.stdout), None


OLDER_LABEL = "roster older orchestrator row"


def of_label(of):
    """An `of=` name as printed: percent-encoded (a row's value is free text and must not forge an output line) and cut
    before encoding, so no escape is split."""
    return urllib.parse.quote(of[:20])


def named_elsewhere(records, tid):
    """True when another records folder under the root names `tid`, and also when that cannot be read: an older
    orchestrator's terminal has no age bound, so a failed look is not clearance. `orch-roster find` exits 0 on a match
    and 1 on none."""
    try:
        proc = paradevws.run(["orch-roster", "find", "--terminal", tid, "--except", records])
    except (OSError, Stop):
        return True
    return proc.returncode not in (0, 1) or any(l.startswith("match ") for l in (proc.stdout or "").splitlines())


def candidate_list(records, address, continuation, own=None, older=None, session_id=None, located=None):
    """The predecessor candidates, [[terminal, [sources]]], and the notes to print: `closeguard.predecessors` over the
    roster, with the continuation's Me line read only when it can matter (a continuation given, no `orchestrator`
    row terminal), then the older orchestrators' terminals (`closeguard.older_predecessors`: a `handed=` trail row). The
    `older` dict, when given, is filled with {terminal: of=} for the ones the older path may judge. With `session_id`,
    the terminal the address's `prev_session` is located to (`locate_prev`) is a candidate too, and the `located`
    list, when given, receives it (or None)."""
    rows, note = roster_rows(records)
    notes = [note] if note else []
    tid, located_note = locate_prev(address, session_id)
    if located_note:
        notes.append(located_note)
    if located is not None:
        located.append(tid)
    me = None
    if continuation is not None and not any(kind == "orchestrator" and row.get("terminal") for kind, row in rows):
        me, me_note = me_terminal(continuation)
        if me_note:
            notes.append(me_note)
    candidates = closeguard.predecessors(rows, address, me)
    if tid:
        for cand in candidates:
            if cand[0] == tid:
                cand[1].insert(0, LOCATED_LABEL)
                break
        else:
            candidates.insert(0, [tid, [LOCATED_LABEL]])
    found, left_out = closeguard.older_predecessors(rows, address, own)
    for tid in sorted(found):
        if named_elsewhere(records, tid):
            del found[tid]
            left_out.append((tid, "another records folder names it, or that could not be read"))
    for tid, of in sorted(found.items()):
        label = "%s, of=%s" % (OLDER_LABEL, of_label(of))
        for cand in candidates:
            if cand[0] == tid:
                cand[1].append(label)
                break
        else:
            candidates.append([tid, [label]])
    if left_out:  # one line: a hand-over row is never pruned, so a per-row note would grow with every boot
        notes.append("note: %d older trail row(s) not judged as an older orchestrator's (%s)" % (
            len(left_out), "; ".join("%s: %s" % (tid, why) for tid, why in left_out[:3]) + ("; ..." if len(left_out) > 3 else "")))
    if older is not None:
        older.update(found)
    return candidates, notes


def predecessor_classes(records, wid, own, continuation, session_id, read_gap=3.0, only=None):
    """{terminal: class} for each predecessor candidate (or just `only`'s), read the way `run` reads them once: the same
    address, listing, sessions and classifier. `orch-close` judges an own-workspace close on this."""
    address = address_fields(records)
    listing = paradevws.panes_listing(wid)
    reader = Reader(wid, own, continuation, None, None, clock_override(), session_id, read_gap)
    older, located = {}, []
    candidates, _ = candidate_list(records, address, continuation, own, older, session_id, located)
    reader.older = older
    reader.located = located[0]
    reader.use_address(address)
    reader.pane_agents = agent_states(listing)
    sessions = reader.sessions()
    return dict((tid, reader.classify(tid, sessions)[0]) for tid, _ in candidates if only is None or tid in only)


def close_line(records, token, continuation, session_id, wid, own_terminal_arg, pane=None, terminal=None):
    """The `orch-close` command that closes a predecessor `run` classed closable: the arguments `run` itself was given
    (continuation, session, an explicit own terminal), the token left as the placeholder the orchestrator fills."""
    parts = ["orch-close", "--dir", shlex.quote(records), "--token", token]
    if continuation is not None:
        parts += ["--continuation", shlex.quote(os.path.abspath(continuation))]
    if session_id:
        parts += ["--session", shlex.quote(session_id)]
    if own_terminal_arg:
        parts += ["--own-terminal", shlex.quote(own_terminal_arg)]
    parts += ["--workspace", shlex.quote(wid)]
    parts += ["--pane", shlex.quote(pane)] if pane else ["--terminal", shlex.quote(terminal)]
    return " ".join(parts)


def background_panes(listing):
    """Pane ids shown in a main-area tab that is not the active one (`activeTabId` null, absent or naming no main-area
    tab: none is known to be in the background). Sidebar tabs are not judged: the sidebar keeps its own active tab."""
    active = paradevws.active_tab(listing)
    if active is None:
        return set()
    return set(pane["id"] for tab in listing.get("tabs") or [] if tab is not active for pane in tab.get("panes") or [])


class Reader:
    def __init__(self, workspace, own, continuation, since, no_since, now=None, session_id=None, read_gap=3.0):
        self.workspace = workspace
        self.own = own
        self.continuation = continuation
        self.since = since
        self.no_since = no_since
        self.now = now
        self.session_id = session_id
        self.read_gap = read_gap
        self.pane_agents = {}   # terminal id -> the agent state of each pane showing it (`agent_states`)
        self.older = {}         # terminal -> of=: the older orchestrators' terminals the older path may judge
        self.state_fields = {}  # the address as last read, for the older path's two address conditions
        self.located = None     # the terminal the address's prev_session is located to (`locate_prev`), else None
        self.hand_targets = []  # the hand-over path's target terminals while it holds (`handover_state`), else []
        self.hand_off = "the address has not been read"

    def use_address(self, fields):
        """Judge the hand-over path's address conditions on `fields` (one `orch-inbox address get`); re-run it on a
        fresh read after a wait."""
        self.since, self.no_since = since_epoch(fields)
        self.state_fields = fields
        self.hand_targets, self.hand_off = handover_state(fields, self.session_id, self.now, self.located)

    def read_text(self, tid):
        return paradevws.read_text(self.workspace, tid)

    def hand_by(self, tid):
        """The `by:` text of a hand-over close of `tid`: what made it a target."""
        named = []
        if tid == self.state_fields.get("prev_terminal"):
            named.append("prev_terminal")
        if tid == self.located:
            named.append("located by prev_session")
        return "hand-over (%s, address online for this session)" % ", ".join(named)

    def hand_over(self, tid, text, sessions=None):
        """(class, note) for a screen the strict path read `other`: `finished` when the hand-over path closes it,
        `running` when the screen is live or changed between two reads, else `other` with the `hand-over:` note
        saying why not. Two targets that differ and are both live (`sessions`: listed, not exited) take neither: which
        one ran the predecessor is then not known."""
        if not self.hand_targets:
            return "other", self.hand_off
        if tid not in self.hand_targets:
            return "other", ("this terminal is not a hand-over target (the address's prev_terminal or the terminal its "
                             "prev_session is located to): it came from the roster or the continuation's Me line")
        rival = [t for t in self.hand_targets if t != tid and t in (sessions or {}) and not sessions[t].get("exited")]
        if rival:
            return "other", ("two live terminals are hand-over targets, %s and %s (the address's prev_terminal and the "
                             "terminal its prev_session is located to): neither is closed by hand-over; report both" % (
                                 tid, rival[0]))
        lines = screens.lines_of(text)
        if screens.is_running_wide(lines):
            return "running", None
        top, _, why = screens.idle_tail(lines, hint_ok=True)
        if top is not None:
            why = self.hint_reason(lines, top)
            top = top if why is None else None
        if top is None:
            if screens.rules_missing(lines):
                return self.degraded_hand_over(tid, lines)
            return "other", "the screen does not end idle at the input box (%s)" % why
        if screens.message_after_last_turn(lines, top):
            return "other", screens.MESSAGE_AFTER_TURN
        if self.read_gap > 0:
            time.sleep(self.read_gap)
        try:
            again = screens.lines_of(self.read_text(tid))
        except Stop as exc:  # one failed read must not end the run: it stays `other`, reported, not closed
            return "other", "the second read failed (%s)" % exc
        top2, _, why2 = screens.idle_tail(again, hint_ok=True)
        if top2 is not None:
            why2 = self.hint_reason(again, top2)
            top2 = top2 if why2 is None else None
        if screens.is_running_wide(again):
            return "running", None
        if top2 is None:
            return "other", "the screen does not end idle at the input box on the second read (%s)" % why2
        if screens.message_after_last_turn(again, top2):
            return "other", screens.MESSAGE_AFTER_TURN
        if not screens.same_above(lines, screens.last_rule(lines), again, screens.last_rule(again)):
            return "running", None  # the text above the input box changed between two reads: something is drawing
        return "finished", None

    def older_hand_over(self, tid, text):
        """(class, note) for an older orchestrator's terminal (`self.older`: a `handed=` trail row, see
        `closeguard.older_predecessors`) whose screen the strict and hand-over paths read `other`. Stricter than the
        hand-over path, because nothing bounds its age and the screen shows another session's continuation: the address is
        `online` for this session, the screen ends idle at the input box with an EMPTY prompt row and no footer hint, no
        message after the last turn, two reads agree above the box, and every pane showing it lists a Claude agent
        `idle` on a fresh listing. A screen that lost its input box rules is `other` (no degraded path)."""
        if self.state_fields.get("state") != "online" or not self.session_id or (
                self.state_fields.get("session") != self.session_id):
            return "other", "older orchestrator: the address is not online for this session"
        lines = screens.lines_of(text)
        if screens.is_running_wide(lines):
            return "running", None
        why = self.older_idle_reason(tid, lines)
        if why:
            return "other", "older orchestrator: %s" % why
        if self.read_gap > 0:
            time.sleep(self.read_gap)
        try:
            again = screens.lines_of(self.read_text(tid))
            fresh = agent_states(paradevws.panes_listing(self.workspace))
        except Stop as exc:  # one failed read must not end the run: it stays `other`, reported, not closed
            return "other", "older orchestrator: the second read failed (%s)" % exc
        if screens.is_running_wide(again):
            return "running", None
        why = self.older_idle_reason(tid, again)
        if why:
            return "other", "older orchestrator: on the second read, %s" % why
        why = self.idle_reason(tid, fresh.get(tid))
        if why:
            return "other", "older orchestrator: %s" % why
        if not screens.same_above(lines, screens.last_rule(lines), again, screens.last_rule(again)):
            return "running", None  # the text above the input box changed between two reads: something is drawing
        return "finished", None

    def older_idle_reason(self, tid, lines):
        """None when `lines` end idle at an input box with an empty prompt row, no hint footer and no message after the
        last turn; else why not."""
        top, prompt, why = screens.idle_tail(lines)
        if top is None:
            return screens.RULES_MISSING if screens.rules_missing(lines) else "the screen does not end idle at the input box (%s)" % why
        if not screens.is_blank(prompt):
            return "the prompt row has text (a draft or a suggestion)"
        if screens.message_after_last_turn(lines, top):
            return screens.MESSAGE_AFTER_TURN
        return None

    def continuation_paths(self):
        """The continuation path as given and, when it differs, its realpath (the screen may show either); [] when
        no --continuation was given."""
        return screens.continuation_paths(self.continuation)

    def hint_reason(self, lines, top):
        """None unless the footer holds the bare `/tasks to see subagents` hint without the turn's done line (the
        continuation path, then the `✻ ... done` line, nothing else above the rule `top`): then why not. The hint
        names nothing running only for a predecessor that handed over, and the done line is what shows that turn."""
        return screens.hint_reason(lines, self.continuation_paths(), top)

    def idle_reason(self, tid, states):
        """None when `states` (the agent state of each pane showing `tid`) says the agent is idle in every pane."""
        return paradevws.idle_reason(states)

    def corroboration_reason(self, tid, lines, k):
        """None when a degraded input box (a bare `❯` row at lines[k], its rules lost from the read) is corroborated,
        else the first thing missing: the predecessor's pane(s) must all report its agent `idle` (on the listing taken
        before the first read; `degraded_hand_over` checks a fresh one after the second), and the screen above the row
        must show the continuation path and the turn's done line with nothing else between it and the row. (The
        footer is `screens.degraded_box`'s.)"""
        why = self.idle_reason(tid, self.pane_agents.get(tid))
        if why:
            return why
        paths = self.continuation_paths()
        if not paths:
            return "no --continuation given: the path line cannot be checked"
        return screens.done_line_reason(lines, paths, k)

    def degraded_hand_over(self, tid, lines):
        """(class, note) for a screen with a `❯` row and no rule at all. The rules are what proves the input box, so
        a bare `❯` row between blank lines stands in for it only with the corroboration `corroboration_reason` names,
        a second read that matches the first (a guard against a half-drawn screen, not against a stale buffer: a stale
        buffer matches itself) and the agent `idle` again on a fresh pane listing taken after that read (the host's
        state, which a stale buffer cannot fake); anything short of that is `other`, with the cause in the note."""
        k, why = screens.degraded_box(lines)
        if k is None:
            return "other", "%s (%s)" % (screens.RULES_MISSING, why)
        why = self.corroboration_reason(tid, lines, k)
        if why:
            return "other", "%s (%s)" % (screens.RULES_MISSING, why)
        if self.read_gap > 0:
            time.sleep(self.read_gap)
        try:
            again = screens.lines_of(self.read_text(tid))
        except Stop as exc:
            return "other", "the second read failed (%s)" % exc
        if screens.is_running_wide(again):
            return "running", None
        k2, why2 = screens.degraded_box(again)
        if k2 is None:
            return "other", "%s (the second read: %s)" % (screens.RULES_MISSING, why2)
        if not screens.same_above(lines, k, again, k2):
            return "other", "%s (the two reads differ above the input box: the screen is still changing)" % screens.RULES_MISSING
        try:
            fresh = agent_states(paradevws.panes_listing(self.workspace))
        except Stop as exc:
            return "other", "%s (the pane listing after the second read failed: %s)" % (screens.RULES_MISSING, exc)
        why = self.idle_reason(tid, fresh.get(tid))
        if why:
            return "other", "%s (after the second read: %s)" % (screens.RULES_MISSING, why)
        return "finished", "degraded"

    def sessions(self):
        return paradevws.sessions(self.workspace)

    def classify(self, tid, sessions):
        """(class, prompt_row, session); the session carries `_reason` for an `other`."""
        if self.own and tid == self.own:
            return "yours", None, sessions.get(tid)
        session = sessions.get(tid)
        if session is None:
            return "gone", None, None
        if session.get("exited"):
            return "exited", None, session
        text = self.read_text(tid)
        cls, prompt, reason = screens.classify(text, self.continuation, self.since, self.no_since, self.now)
        by, note = ("screen" if cls == "finished" else None), None
        if cls == "other":
            cls, note = self.hand_over(tid, text, sessions)
            older = tid in self.older and cls == "other"
            if older:
                cls, note = self.older_hand_over(tid, text)
            if cls == "finished":
                if older:
                    by = "older orchestrator (roster handed= row, of=%s; screen idle, agent idle)" % of_label(
                        self.older[tid])
                else:
                    by = self.hand_by(tid)
                if note == "degraded":
                    by += "; %s, accepted on corroboration" % screens.RULES_GONE
                prompt = "empty" if screens.is_blank(screens.prompt_text(screens.lines_of(text))) else "has text"
            elif cls == "running":
                reason = None
        lines = screens.lines_of(text)
        top = screens.idle_tail(lines)[0] if by == "screen" else None
        return cls, prompt, dict(session, _text=text, _reason=reason if cls == "other" else None, _by=by,
                                 _note=note if cls == "other" else None,
                                 _restored=top is not None and screens.restored_seen(lines, top, recap=True))


def above_rule(text, count=8):
    """The last lines above the last rule, verbatim (leading whitespace kept), so a report of an `other` screen carries
    a real capture of any notice or wrapped recap the classifier does not know yet."""
    lines = screens.lines_of(text)
    rule = screens.last_rule(lines)
    if rule is None:
        return []
    return [l.rstrip() for l in lines[max(0, rule - count):rule]]


def last_lines(text, count=5):
    kept = [l.strip() for l in screens.lines_of(text) if not screens.is_blank(l)]
    return " | ".join(kept[-count:])


def run(args):
    records = os.path.abspath(args.dir)
    if not os.path.isdir(records):
        raise Stop(paradevws.EXIT_BAD, "--dir is not a directory: %s" % args.dir)
    if args.continuation is not None and not args.continuation:
        raise Stop(paradevws.EXIT_BAD, "--continuation must not be empty (omit the flag on a first boot)")
    ws = paradevws.find(paradevws.entries(), args.workspace)
    wid = ws.get("id")
    own, own_source = None, None
    if args.terminal:
        own, own_source = args.terminal, "--terminal"
    elif os.environ.get("SUPERSET_TERMINAL_ID"):
        own, own_source = os.environ["SUPERSET_TERMINAL_ID"], "$SUPERSET_TERMINAL_ID"
    listing = paradevws.panes_listing(wid)
    panes = panes_of(listing)
    session_id = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    address = address_fields(records)
    reader = Reader(wid, own, args.continuation, None, None, clock_override(), session_id, args.read_gap)
    located = []
    candidates, notes = candidate_list(records, address, args.continuation, own, reader.older, session_id, located)
    reader.located = located[0]
    reader.use_address(address)
    reader.pane_agents = agent_states(listing)
    sessions = reader.sessions()

    if args.continuation is None and (candidates or address.get("handover_since")):
        notes.append("note: no --continuation: the screen path is off; pass it if this session was started from one")

    def evaluate():
        reader.use_address(address_fields(records))  # the address too is read again: a wait can outlast what it said
        try:  # and so can an agent's state; one failed listing leaves no state (the degraded path then reads `other`) rather than ending the wait
            reader.pane_agents = agent_states(paradevws.panes_listing(wid))
        except Stop:
            reader.pane_agents = {}  # fail closed: no state is not an idle one
        sess = reader.sessions()
        return sess, dict((tid, reader.classify(tid, sess)) for tid, _ in candidates)

    results = dict((tid, reader.classify(tid, sessions)) for tid, _ in candidates)
    # an older orchestrator's tab the owner is working in must not hold every boot: only the candidates other sources name wait
    waited_for = [tid for tid, srcs in candidates if any(not src.startswith(OLDER_LABEL) for src in srcs)]
    if args.wait > 0:
        start = time.monotonic()
        while any(results[t][0] == "running" for t in waited_for):
            left = args.wait - (time.monotonic() - start)
            if left <= 0:
                break
            for t in waited_for:
                if results[t][0] == "running":
                    print("waiting: predecessor %s running, %ds left" % (t, int(math.ceil(left))))
            sys.stdout.flush()
            time.sleep(min(args.wait_interval, max(left, 0)))
            try:
                sessions, results = evaluate()
            except Stop as exc:  # keep the last good read: the lines below are what the reader acts on
                print("waiting: re-read failed (%s); using the last read" % exc)
                break

    print("workspace: %s %s" % (wid, ws.get("name")))
    if own:
        shown = panes.get(own, [])
        print("own terminal: %s (%s) shown in %d pane(s)" % (own, own_source, len(shown)))
        if not shown:
            print("  show it: %s, then %s (check again before running it: a pane opened by agents create may not be "
                  "listed yet; if new-tab reports no pane layout, run %s, which brings the app to the front, "
                  "then list the panes again and retry new-tab, up to %d times, %d s apart, focusing a pane that "
                  "now shows the terminal instead; retry only while new-tab still reports no pane layout, and after "
                  "any other failure list the panes and focus one that shows the terminal first)" % (
                      " ".join(paradevws.new_tab_cmd(wid, own)),
                      " ".join(paradevws.focus_cmd(wid, "<paneId from its output>")),
                      " ".join(paradevws.open_cmd(wid)), paradevws.OPEN_TRIES, paradevws.OPEN_WAIT))
        elif len(shown) > 1:
            print("  note: %d panes show your terminal; closing any one ends your session; leave them" % len(shown))
        elif shown[0] in background_panes(listing):
            print("  focus it: %s" % " ".join(paradevws.focus_cmd(wid, shown[0])))
        # the exact `me` line for this session: the row names this terminal (and its pane when one shows it), never
        # the predecessor's
        print("  roster: orch-roster me --dir %s --name <name> --workspace %s --terminal %s%s" % (
            shlex.quote(records), shlex.quote(wid), shlex.quote(own),
            " --pane %s" % shlex.quote(shown[0]) if len(shown) == 1 else ""))
    else:
        print("own terminal: unknown")
    if args.domain:
        want_name = shlex.quote(orcname.workspace_name(args.domain))
        name = ws.get("name") if isinstance(ws.get("name"), str) else ""
        parsed = orcname.parse(name)
        named = parsed is not None and parsed[0] == args.domain
        tagged = args.domain in tag_set(ws.get("tags"))
        if named and tagged and parsed[1] == "label":
            print("name/tag: ok")
        elif named and tagged:
            print("name/tag: fix: superset workspaces update %s --local --name %s (renames the old %s; the tags are "
                  "kept), then run orch-workspace-mark" % (wid, want_name, shlex.quote(orcname.legacy_name(args.domain))))
        else:
            print("name/tag: fix: superset workspaces update %s --local --name %s --tag %s (replaces the tag set), "
                  "then run orch-workspace-mark" % (wid, want_name, shlex.quote(args.domain)))
    else:
        print("name/tag: not checked")
    if args.session and os.environ.get("CLAUDE_CODE_SESSION_ID") and args.session != os.environ["CLAUDE_CODE_SESSION_ID"]:
        print("session: --session %s is used; $CLAUDE_CODE_SESSION_ID is %s" % (args.session,
                                                                                os.environ["CLAUDE_CODE_SESSION_ID"]))
    for note in notes:
        print(note)

    gone_older = 0
    for tid, srcs in candidates:
        cls, prompt, session = results[tid]
        if cls == "gone" and not panes.get(tid) and all(src.startswith(OLDER_LABEL) for src in srcs):
            gone_older += 1  # one summary line, not a block per old row on every boot
            continue
        print("predecessor %s (%s): %s" % (tid, ", ".join(srcs), cls))
        closable = own is not None and cls in ("exited", "finished", "gone")
        shown = panes.get(tid, [])
        if cls == "yours":
            print("  -> your own terminal: leave it, nothing to close")
        elif own is not None and cls == "gone" and not shown:
            print("  -> already gone: nothing to close")
        elif closable:
            if cls == "finished":
                print("  by: %s" % (session or {}).get("_by"))
                if (session or {}).get("_restored"):
                    print("  restored: %s" % screens.RESTORED_NOTE)
                print("  prompt row: %s" % ("empty" if prompt == "empty" else
                                            "has text (a suggestion or a draft; the read cannot tell)"))
            if shown:
                print("  close: %s" % close_line(records, "<yours>", args.continuation, session_id, wid, args.terminal,
                                                 pane=shown[0]))
                if len(shown) > 1:
                    print("  note: two panes show it; the close ends the terminal, re-run this command for the "
                          "dead pane")
            else:
                print("  close: %s" % close_line(records, "<yours>", args.continuation, session_id, wid, args.terminal,
                                                 terminal=tid))
            print("  -> run the close line yourself, then run this command again; the close is done when a run "
                  "prints no close: and no running line")
        else:
            text = (session or {}).get("_text", "")
            title = closeguard.terminal_title((session or {}).get("title"))
            print("  report: title=%s last lines: %s" % (title, last_lines(text)))
            if cls == "other":
                if (session or {}).get("_reason"):
                    print("  reason: %s" % session["_reason"])
                if (session or {}).get("_note"):
                    print("  hand-over: %s" % session["_note"])
                for line in above_rule(text):
                    print("    |%s" % line)
            if cls == "running" and ("address prev_terminal" in srcs or LOCATED_LABEL in srcs):
                print(RERUN)
            else:
                print(REPORT_NEXT)
    if gone_older:
        print("older orchestrators' terminals already gone: %d (nothing to close)" % gone_older)
    known = set(tid for tid, _ in candidates)
    for tid, session in sorted(sessions.items(), key=lambda kv: str(kv[0])):
        if tid in known or (own and tid == own):
            continue
        print("other terminal %s title=%s exited=%s: presumed the owner's; report it, never close it" % (
            tid, closeguard.terminal_title(session.get("title")), str(bool(session.get("exited"))).lower()))
    dead = set(tid for tid in panes if tid not in sessions or sessions[tid].get("exited"))
    for tid in sorted(dead):
        if tid in known:
            continue
        for pid in panes[tid]:
            print("dead pane %s -> %s: report it" % (pid, tid))
    return 0

"""Classify the text of `superset terminals read` for a predecessor's terminal. Fail-safe: anything unmatched is
`other`, which is only ever reported, never closed.

The read is the visible screen only (no scrollback). `finished` is a strict structure seen on real captures:

    <the continuation path, alone on its line>
    <blank lines>
    ONE `✻ <word> for <duration> · done <time>` line and nothing else on it
    <blank lines>
    [ONE recap block: `※ recap: <text>` and its word-wrap lines, if any]   <- Claude Code draws it once idle
    <blank lines>
    [ONE `⏺ Background shell command didn't finish before the previous session ended` line, first, right after the done
     line or the recap (a resumed session's own line; the sentence is from Claude Code's binary, its position a peer's
     report; after any other block it reads `other`)]
    <blank lines>
    [ONE feedback-survey block: `⏺ How is Claude doing this session?[ (optional)]` and, on the next line, its
     `<digit>: <Word>` options]                                            <- Claude Code's survey, one capture
    <blank lines>
    [ONE notice line, ONE usage-credits line and ONE auto-compact hint line (`<N>% until auto-compact` or `auto-compact next`,
     after at least 20 spaces; REAL captures), any order, the last non-blank lines before the rule]
                                              <- right-aligned harness notices; the usage-credits line is the exact
                                                 `Now using usage credits` after at least 20 spaces (a narrower pane
                                                 reads `other`)
    <top rule: a plain rule, or a titled one (`──── <session title> (Branch) ─`, a named or branched session: a run of
     `─`, the title, a closing run of `─`, as wide as the bottom rule; a titled line of another width is text)>
    ❯<prompt text, possibly empty>
    <bottom rule: always plain>
    <footer lines, none naming a shell, a task or `to manage` outside its `⎇ <branch>` segment and the questions
     footer's `hand-over stalled:` segment (a branch or an effort named `fix/shell-prompts` is not a shell); a line that is exactly `/tasks to see subagents`, with
     no count, is not counted on the hand-over path once the done-line check holds, and keeps the footer busy on
     the strict path and the degraded box (the hint alone is backed by one report, not a capture)>

Between the path and the rule, in that order only, nothing else is accepted. An idle-compaction block may come first
after the done line and its recap, whole or not at all (`skip_idle_compaction`): one or more `⎿ Referenced file ...` bullets (a normal or
a non-breaking space after `⎿`; a long path's wrapped lines), at most one `⎿ Skills restored ...` bullet after them, blank
lines, then the `∷ Compacted while idle ...` line (backed by a peer's report, not a capture; a bullet other than these two, a block under a narrow pane whose closing
line wraps, and any other order against the survey or the notice are known gaps that read `other`). A notice line is any ` · `-joined
sequence of these whole segments, each at most once, in any order, with leading whitespace: `new task? /clear to save
<n>k tokens`; `Plugins updated: <n> plugin(s) · Run /reload-plugins to apply`; `[✔ ]Update installed · [/]restart
to <word>` (the harness's wording varies by version: `/restart to apply`, `Restart to update`); and `✘ Auto-update
failed · Run claude doctor` (a capture: alone and after the task notice, right-aligned on the line under a recap). What a capture or report
backs: the update segment alone and with the task notice (captures); `Plugins updated: <n> plugins · Run
/reload-plugins to apply · ✔ Update installed · Restart to update` and `✔ Update installed · Restart to update`
(REPORTED lines from a tracker issue, not a byte-for-byte terminal capture: the glyph form of `Restart to update` is
reported; the glyphless form is accepted and stays SYNTHETIC). The other orders and subsets of the three segments are
accepted without a capture. No other notice is invented (effort-level, usage-limit, context-warning and cache-expired
notices are known gaps: they read `other` until a real capture adds them; so do two update wordings on one line, which
no capture has, and a notice too wide for the terminal, which would wrap onto a second line (two notice lines read `other`) or be
cut, in a way nobody has captured; the width is not checked against the rule line).
A recap's wrap lines (a) follow with no blank between,
(b) are indented as the recap line is, two columns in (the one real capture), or aligned to where its text starts, (c) do not start with `❯ ⏺ ✻ ⎿ ※` or look
like a spinner, (d) keep the block's text within 400 characters plus 40 slack, and (e) are word-wrap proven: the
previous line plus a space plus the next line's first word would exceed the terminal width (the rule line's length).
The survey block is accepted in exactly that slot (after the `✻` line or the recap, before the notice, its two lines
adjacent) and matched by its stable parts; its real capture is `finished-survey-real.txt`. The same two lines
anywhere else (after the rule, as a `❯` input line, apart, one of them alone, with a line between) read `other`.
One real wrapped recap has been captured (indent 2, `finished-recap-wrapped-real.txt`); the flush and aligned forms and (e) beyond that one capture are unvalidated, and a mismatch reads `other`.

What the screen proves: the LAST turn ended with the path. It does not prove no turn followed the hand-over, so
`finished` also needs the hand-over window: the `done <time>` (local wall-clock, minute resolution) lies 0 to 5 whole
minutes after the minute of `since` (the address's online stamp, epoch seconds), the turn, which lasted the
`for <duration>`, began before `since`, and `since` is at most 12 hours old (the line has no date, so a turn a day later
at the same clock minute would otherwise match). No `done` part, an invalid time, no `since`, or a UTC offset that changes within
an hour of `since` (daylight-saving change): `other`.

A second, independent path closes a predecessor that DECLARED itself (`idle_tail`, `is_running_wide`; the caller,
`orch-own-workspace`, holds the address conditions): everything above the input box is ignored and only the tail is
judged: the last rule, a `❯` row right above it, a rule above that, and a short footer (at most FOOTER_MAX lines)
that names no shell, task, monitor or selection (outside the `⎇ <branch>` token and the `hand-over stalled:` segment). A screen with no rule line at all but a bare `❯` row between blank lines (a read
that lost the rules) is `degraded_box`, which the hand-over path accepts only with corroboration (`Reader.hand_over`). On that path the bare
`/tasks to see subagents` footer hint also needs the continuation path and the done line (`Reader.hint_reason`), so it
needs --continuation. Whether the screen is idle is then proven by reading it twice.

`running` is checked first: `esc to interrupt` in the footer (the lines after the last rule line, or the last 3
lines when there is no rule), or a spinner line (`<glyph> <word>… (<time>`) among the last 15 lines. `is_running_wide`
adds any spinner-shaped line above the input box in those 15 lines (`above_box`): the footer's status rows are not
read as a spinner.
"""
import os
import re
import time
import unicodedata

RULE_CHARS = set("─  ")
# The input box's TOP rule can carry the session's title inline (a named or branched session): a run of `─`, one space,
# the title (`<title> (Branch)`), one space, and a closing run of `─`, as wide as the bottom rule (REAL capture, v2.1.348:
# 39 `─`, the title, one `─`, 150 columns). Only the top rule is seen titled, so only the top rule is read that way
# (`is_top_rule`); the bottom rule stays plain. The line starts at column 0 with a run of at least 3 `─` (the capture's
# is 39; how a narrower pane or a longer title shortens it is not captured, so the floor is low and the width check below
# carries the weight), holds at least 10 `─` in all (the plain rule's floor) and is as wide as the bottom rule, so prose
# with a few `─` is not a rule. A title with an emoji or a joiner is measured per code point, which can differ from the
# columns the harness pads to: such a title reads as no box (a refusal, never an accept) until a capture settles it. A title is text the harness drew, never a structure glyph or a
# spinner's `esc to interrupt`.
TITLED_RULE = re.compile(r"^─{3,} (?P<title>[^\s─].*) ─+\s*$")
FINISHED_LINE = re.compile(r"^\s*✻ \S+ for (?P<dur>\d+[hms](?: \d+[hms]){0,2})"
                           r"(?: · done (?P<time>(?P<h>\d{1,2}):(?P<m>\d{2})(?: ?(?P<ap>[AP]M))?))?\s*$")
DURATION_PART = re.compile(r"(\d+)([hms])")
RECAP_LINE = re.compile(r"^(\s*)※ recap: \S")
RECAP_PREFIX = "※ recap: "
NOTICE_TASK = r"new task\? /clear to save \d+(?:\.\d+)?k tokens"
# Matched by its stable parts, since the harness words it differently by version: an optional `✔ `, `Update installed`
# as drawn, ` · `, `/restart` or `Restart` (the `r` in either case), ` to ` and one word.
NOTICE_UPDATE = r"(?:✔ )?Update installed · /?[Rr]estart to [a-z]+"
# The third known segment, from a tracker report of a plugin update: the count, singular or plural, then the reload hint.
NOTICE_PLUGINS = r"Plugins updated: \d+ plugins? · Run /reload-plugins to apply"
# The fourth, from a real capture of an idle seat whose harness could not update itself.
NOTICE_FAILED = r"✘ Auto-update failed · Run claude doctor"
NOTICE_SEGMENT = re.compile(r"(?:(?P<task>%s)|(?P<plugins>%s)|(?P<update>%s)|(?P<failed>%s))"
                            % (NOTICE_TASK, NOTICE_PLUGINS, NOTICE_UPDATE, NOTICE_FAILED))
NOTICE_SEP = " · "


class NoticeLine(object):
    """A notice line: leading whitespace, then known segments joined by ` · `, each segment at most once, in any order.
    A segment is matched WHOLE (two of them contain ` · ` inside), so this walks the line segment by segment rather
    than splitting on the separator, and a half of a segment is not a segment."""

    def match(self, line):
        if not line[:1].isspace():
            return None
        text = line.strip()
        pos, seen = 0, set()
        while True:
            found = NOTICE_SEGMENT.match(text, pos)
            if found is None or found.lastgroup in seen:
                return None
            seen.add(found.lastgroup)
            pos = found.end()
            if pos == len(text):
                return True
            if not text.startswith(NOTICE_SEP, pos):
                return None
            pos += len(NOTICE_SEP)


NOTICE_LINE = NoticeLine()
# The status line Claude Code right-aligns above the input box once the weekly window is spent. Matched by its whole
# known wording AND a wide left margin (a line that merely contains the words, or sits at the margin, is the agent's).
USAGE_CREDITS_LINE = re.compile(r"^ {20,}Now using usage credits\s*$")
# The hint Claude Code right-aligns on the one row above the input box's top rule when a session nears its auto-compact
# threshold: `<N>% until auto-compact` (REAL, v2.1.340, drawn 55 spaces in at 80 columns) or `auto-compact next` (REAL, 61
# spaces in). It is drawn on busy screens too (above the box, under a spinner row), so it proves nothing about idleness:
# it is only skipped in the notice slot, where any other line still refuses. Whole-line wording after the same wide margin
# as USAGE_CREDITS_LINE.
AUTO_COMPACT_HINT = re.compile(r"^ {20,}(?:\d{1,3}% until auto-compact|auto-compact next)\s*$")
STRUCTURE_GLYPHS = "❯⏺✻⎿※"
ESC_INTERRUPT = "esc to interrupt"
TITLE_REFUSED = re.compile("[%s]|%s" % (STRUCTURE_GLYPHS, ESC_INTERRUPT))
RECAP_CAP = 440
WINDOW_MINUTES = 5
MAX_STAMP_AGE = 12 * 3600
# The hand-over path (which ignores the screen's text) holds only this long after the address's `handover_since` (the hand-over's own
# time, not `since`): the boot check runs within minutes of it, so a later run falls back to the strict path and its five-minute window.
HANDOVER_MAX_AGE = 60 * 60
SPINNER = re.compile(r"^\s*[^\w\s] \S+… \(\d+[hms]\b")
# The hand-over path judges liveness from the screen alone, so it uses a wider test: any spinner-shaped line (a glyph,
# a label of several words, an ellipsis), with or without a timer, above the input box in the last 15 lines.
SPINNER_WIDE = re.compile(r"^\s*[^\w\s] .{1,80}…")
# Lines the harness itself prints into an idle session, not the agent's output. Two patterns, matched by the fixed
# prefix and fixed closing words only, never by glyph (any other line is still the agent's); `is_running_wide` reads
# neither as a spinner. The strings come from a peer's report of what an idle seat showed, not from a capture held here;
# the position of an echo is that of `finished-recap-wrapped-real.txt`.
#  - HARNESS_ECHO: the echo of an inbound cross-session message (`› Message from @<name, truncated with …>: <text>`,
#    which the glyph-and-ellipsis shape of SPINNER_WIDE would otherwise read as a spinner). The harness draws it ABOVE
#    the turn that answers it, so an echo above the last done line is a finished turn's, and one BELOW it is a message
#    newer than the last finished turn: its turn is pending or about to start (`after_done` refuses it).
#  - HARNESS_IDLE_NOTICE: the notice that a process asked to be told when the session is next idle
#    (`∷ ... asked to be told when this session is next idle`). It starts no turn, so it may sit between the done line and
#    the input box (`skip_harness`).
HARNESS_ECHO = re.compile(r"^\s*› Message from @\S")
# Newer harness text ends the first line ` —` and wraps the rest (`it will get one automated status notice; ...`) onto
# indented continuation lines (REPORTED, v2.1.346, never captured here; `skip_harness` reads the wrap).
HARNESS_IDLE_NOTICE = re.compile(r"^\s*∷ .*asked to be told when this session is next idle(?P<dash>\s+—)?\s*$")
IDLE_NOTICE_WRAP = re.compile(r"^\s+it will get one automated status notice\b")
IDLE_NOTICE_WRAP_MORE = 2
# The notice a resumed session shows after it was copied to another Claude account
# (`∷ Copied to <address>. The original stays with the account that started it.`; REAL capture, the fixture
# `finished-copied-notice-real.txt` with its address redacted). It starts no turn, so `skip_harness` passes it where it
# passes an idle notice. Matched whole from column 0: the address (one token holding one `@`) is the only variable
# part, so any other text on the line, before or after, is still unrecognised.
HARNESS_COPIED_NOTICE = re.compile(r"^∷ Copied to [^\s@]+@[^\s@]+\. The original stays with the account that started it\.\s*$")
# The line Claude Code draws when a resumed session had a background shell command running when the previous process
# exited. The sentence is a fixed literal in Claude Code 2.1.348 (found in its binary, no interpolation; its sibling
# sentences for workflows and agents are other strings and are not accepted) and its screen position (after the done line,
# before the `new task?` hint, over an idle box) is a peer's report, not a capture held here. Matched whole, on the glyph
# and the sentence only: any other `⏺` text is the agent's.
RESTORED_LINE = re.compile(r"^⏺ Background shell command didn't finish before the previous session ended\s*$")
MESSAGE_AFTER_TURN = "a message arrived after the last turn; its turn may not have started"


def is_harness_line(line):
    return bool(HARNESS_ECHO.match(line) or HARNESS_IDLE_NOTICE.match(line))


# The footer's bare hint to open the task list, with no running count. Only the hand-over path, with the done-line
# check holding, may drop it before FOOTER_BUSY reads the footer (`footer_reason`). Any other text on the line (a
# count, a shell) keeps the footer busy everywhere.
TASKS_HINT = re.compile(r"^\s*/tasks to see subagents\s*$")
# A normal or a non-breaking space: the harness draws non-breaking spaces in places in the footer.
_SP = "[ \u00a0]"
FOOTER_BUSY = re.compile(r"\bshells?\b|\btasks?\b|\bmonitors?\b|to" + _SP + "+manage", re.IGNORECASE)
# The head of the agents tail `↓ to manage`. A pane that cuts or wraps the row can leave `↓` alone (`↓ to man…`, or `↓ to`
# with `manage` on the next row), which FOOTER_BUSY cannot read, so the glyph refuses by itself (`footer_reason`). Only a
# digit directly after it is let through: a status line's commits-behind count (`↓2`), a shape no cut of the tail leaves.
FOOTER_ARROW = re.compile("↓(?![0-9])")
# The status line's branch segment, `⎇ <branch>`: a branch name holds no space, and its words (`fix/shell-prompts`) are the
# branch's, not a shell's. It and FOOTER_STALLED below are the only text dropped before FOOTER_BUSY reads a line, so
# every other word, in any segment or order, still keeps the footer busy; a repo or PR-title segment is not dropped and
# refuses.
FOOTER_BRANCH = re.compile("⎇" + _SP + r"+\S+")
# The core's questions footer segment for other efforts' stalled hand-overs, in its own grammar
# (`orchlib.questioncount.stalled_text`): `hand-over stalled: ` or `hand-overs stalled: `, then one to three items
# `<name> <age> (bound <N>m)` joined by `, `, then an optional `, +<N> more`. A name is a folder name the core caps at 40
# characters and in which it turns every `·` into `?` (`printable_name`), so it holds no `·`; an age is one number and a
# unit (`format_age`). The segment starts its line or follows a `·`, and ends the line or a `·` follows it. A name may not
# hold an item's own `<age> (bound` tail, so a busy word cannot ride inside it between two such tails. Only a whole
# segment is dropped: a row the pane cut, or any text the grammar does not cover after the segment, leaves the line to
# FOOTER_BUSY, which refuses a shell, task or monitor word in it (an effort named for one included).
_AGE_BOUND = _SP + r"\d+[smhd]" + _SP + r"\(bound" + _SP
_STALLED_ITEM = "(?:(?!" + _AGE_BOUND + ")[^·]){1,40}" + _AGE_BOUND + r"\d+m\)"
FOOTER_STALLED = re.compile(
    "(?:^|(?<=·))" + _SP + "*hand-overs?" + _SP + "+stalled:" + _SP + "+" + _STALLED_ITEM
    + "(?:," + _SP + _STALLED_ITEM + "){0,2}" + "(?:," + _SP + r"\+\d+" + _SP + "more)?"
    + "(?=" + _SP + "*(?:·|$))")


def footer_busy(line):
    """True when a footer line names a shell, a task, a monitor or `to manage` outside its branch segment and its
    stalled hand-over segment."""
    return bool(FOOTER_BUSY.search(FOOTER_STALLED.sub("", FOOTER_BRANCH.sub("", line))))


# A selection or a dialog's footer: not the idle input box's.
FOOTER_SELECTION = re.compile(r"esc to cancel|enter to select|to navigate", re.IGNORECASE)
# Real idle captures hold three non-blank lines after the last rule (the model row, a questions row, the permissions
# row), and a multi-row status line reported five. The cap is a count of lines, not a list of the status rows Claude Code
# draws, so a row it adds later cannot turn an idle screen into `other`; it stays under the 13 lines of the one real
# capture of a dialog with a long footer (`prompt-permission-real.txt`). A line naming a shell, a task, a monitor or a
# selection fails whatever the count.
FOOTER_MAX = 8
# The most rows between the input box's two rules that `above_box` looks across for the top rule (a wrapped draft).
BOX_ROWS_MAX = 10
# The cause alone; `orch-seat-reseat` puts the two rows around the prompt row (`box_rows_seen`) and the command that
# focuses the seat's current pane after it.
RULES_GONE = "input box rules missing from the read"
RULES_LOST = RULES_GONE + ": the buffer may be stale"
RULES_MISSING = RULES_LOST + "; show the workspace in the app with the pane in view and run again"
NO_BOX = "no input box (two rules around a `❯` row) at the end of the screen"
PROMPT_NUMBERED = re.compile(r"^❯\s*\d+\.")
SURVEY_QUESTION = re.compile(r"^\s*⏺ How is Claude doing this session\?(?: \(optional\))?\s*$")
SURVEY_OPTIONS = re.compile(r"^\s+\d: \S+(?:\s+\d: \S+){1,5}\s*$")
# After the path: the end of the line, a space or a closing bracket or quote, or a sentence mark that itself ends the
# line or is followed by a space (so `<path>.pre-52` is another file's name, and `<path>.` is the path).
AFTER_PATH = r"(?:$|[\s)\]}`'\"]|[.,;:](?:$|\s))"
# Before the path: not a character of a longer path (`/other/<path>` is another file).
PATH_BEFORE = r"(?<![\w./~-])"


def is_blank(line):
    return line.replace(" ", " ").strip() == ""


def is_rule(line):
    """A plain rule: at least ten `─` and nothing but `─` and spaces. The input box's bottom rule, and its top rule when
    the session has no title."""
    return line.count("─") >= 10 and set(line) <= RULE_CHARS


def display_width(line):
    """The columns `line` takes on the screen: wide and fullwidth characters count two; combining marks, format characters
    (a zero-width joiner, a variation selector) and emoji skin-tone modifiers none."""
    return sum(0 if unicodedata.category(c) in ("Mn", "Me", "Cf") or "\U0001f3fb" <= c <= "\U0001f3ff"
               else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)


def is_top_rule(line, bottom):
    """True when `line` can be the input box's top rule over the plain rule `bottom`: a plain rule, or a titled one as
    wide as `bottom` (a titled line of another width is text, so a short line of prose cannot stand in for the rule)."""
    if is_rule(line):
        return True
    found = TITLED_RULE.match(line)
    return (found is not None and line.count("─") >= 10 and is_rule(bottom) and not TITLE_REFUSED.search(found.group("title"))
            and display_width(line.rstrip()) == display_width(bottom.rstrip()))


def top_rule_at(lines, i):
    """True when `lines[i]` is an input box's top rule: a plain rule, or a titled one with a plain rule of its width two
    lines below (the prompt row between)."""
    return is_rule(lines[i]) or (i + 2 < len(lines) and is_top_rule(lines[i], lines[i + 2]))


def box_width(lines, end):
    """The width of the input box whose top rule is `lines[end]`, from its plain rule; 0 when there is no such rule."""
    if end < len(lines) and is_rule(lines[end]):
        return len(lines[end])
    return len(lines[end + 2]) if end + 2 < len(lines) and top_rule_at(lines, end) else 0


def lines_of(text):
    lines = text.split("\n")
    while lines and is_blank(lines[-1]):
        lines.pop()
    return lines


def last_rule(lines):
    for i in range(len(lines) - 1, -1, -1):
        if is_rule(lines[i]):
            return i
    return None


def is_running(lines):
    rule = last_rule(lines)
    footer = lines[rule + 1:] if rule is not None else lines[-3:]
    if any(ESC_INTERRUPT in line for line in footer):
        return True
    return any(SPINNER.match(line) for line in lines[-15:])


def above_box(lines):
    """The lines a turn's spinner can be drawn on: the last 15 lines, cut at the input box's top rule. The status
    line's rows (a PR row with a title cut by `…`) sit under the box and are not a turn's. The cut is made only when
    the box shape is seen: the last rule, an earlier rule within BOX_ROWS_MAX lines of it, and a `❯` row directly under
    that earlier rule (a draft may wrap over several rows). A screen with no rule that ends in a bare `❯` row
    (`rules_missing`) is cut at that row. Anything else (a stray rule in output, no box drawn) keeps the whole tail, so
    doubt never reads idle. A footer row that looks like a spinner is judged by `footer_reason` alone."""
    rule = last_rule(lines)
    end = len(lines)
    if rule is not None:
        for i in range(rule - 1, max(-1, rule - 1 - BOX_ROWS_MAX), -1):
            if is_top_rule(lines[i], lines[rule]):
                if lines[i + 1].startswith("❯"):
                    end = i
                break
    elif rules_missing(lines):
        end = max(i for i, line in enumerate(lines) if line.startswith("❯"))
    return lines[max(0, len(lines) - 15):max(0, end)]


def is_running_wide(lines):
    """`is_running`, plus any spinner-shaped line above the input box within the last 15 lines (the hand-over path's
    liveness test; `above_box` says why the footer is left out)."""
    return is_running(lines) or any(
        SPINNER_WIDE.match(line) and not is_harness_line(line) and not COMPACT_BULLET.match(line)
        for line in above_box(lines))


def hint_in_footer(lines):
    """True when a line after the last rule is exactly the bare `/tasks to see subagents` hint."""
    r = last_rule(lines)
    return r is not None and any(TASKS_HINT.match(line) for line in lines[r + 1:])


# The footer's agents segment, `← <n> agent[s]` with or without a ` · ↓ to manage` tail. What each part shows, from real
# reads on Claude Code 2.1.354: `↓ to manage` drew while a background subagent of the session ran (it can give way to
# `/tasks to see subagents` before that subagent ends, so its absence proves nothing); the `←` part drew as
# `← 1 done · ↓ to manage` beside one finished `claude --bg` session and as `← for agents` in a fresh session, so its count
# is inferred to be the agent view's background sessions, machine-wide, not this session's subagents (`← <n> agent` with
# a count is the form a peer reported, not captured here). A bare `← <n> agent` holds no busy word, so `footer_reason`
# passes it on a read with rules, while the tail refuses on every read (FOOTER_BUSY, FOOTER_ARROW).
# `orch-seat-reseat --accept-stopped-agents` (the orchestrator's vouch, from the seat's own agents list, that no subagent
# of the seat runs) drops the `← <n> agent` part alone, and only when it is the one counted segment on its line. A showing
# tail contradicts that vouch, so it is never dropped and the footer refuses.
AGENTS_SEGMENT = re.compile(r"(?:^|(?<=\s))←" + _SP + r"\d+" + _SP + r"agents?(?=\s*$|\s+·)")
COUNTED_SEGMENT = re.compile(r"\b\d+" + _SP + "[A-Za-z]")


def strip_agents(line):
    """(the line without its agents segments, the segments dropped). A `· ↓ to manage` tail stays on the line and refuses
    it. A counted segment of any other noun on the line (`2 workflows · ← 1 agent`) keeps the line whole, so a caller that
    refuses any trace of the segment (`agents_trace`) still sees it."""
    rest = AGENTS_SEGMENT.sub("", line)
    if COUNTED_SEGMENT.search(rest):
        return line, []
    return rest, [m.group(0) for m in AGENTS_SEGMENT.finditer(line)]


def strip_agents_lines(lines):
    """`lines` with the agents segments `strip_agents` drops taken out."""
    return [strip_agents(line)[0] for line in lines]


def agents_segments(lines):
    """The agents segments `footer_reason(agents_ok=True)` drops from the footer `lines`, in order."""
    return [seg for line in lines for seg in strip_agents(line)[1]]


def footer_reason(lines, hint_ok=False, agents_ok=False):
    """Why the lines after the input box are not an idle footer, or None: at most FOOTER_MAX non-blank lines, none
    naming a shell, a task, a monitor or a selection. The bare `/tasks to see subagents` hint names a task, so it
    keeps the footer busy unless `hint_ok`: only the hand-over path passes that, and only after `done_line_reason`
    holds (`Reader.hand_over`), because the hint alone does not prove nothing runs."""
    footer = [line for line in lines if not is_blank(line) and not (hint_ok and TASKS_HINT.match(line))]
    if any(ESC_INTERRUPT in line for line in footer):
        return "the footer says esc to interrupt: a turn is running"
    if len(footer) > FOOTER_MAX:
        return "more than %d lines after the input box" % FOOTER_MAX
    if agents_ok:  # after `esc to interrupt` and the line count, which judged the unstripped lines
        footer = strip_agents_lines(footer)
    if any(footer_busy(line) for line in footer):
        return "the footer names a shell, task or monitor"
    if any(FOOTER_SELECTION.search(line) for line in footer):
        return "the footer is a selection's, not the input box's"
    if any(FOOTER_ARROW.search(FOOTER_BRANCH.sub("", line)) for line in footer):
        return ("the footer holds a `↓`, the head of the agents tail `↓ to manage` (whole, cut or wrapped): a subagent "
                "may be running")
    return None


def idle_tail(lines, hint_ok=False, agents_ok=False):
    """(top rule index, prompt row text, None) when the screen ends idle at Claude Code's input box, else (None, None,
    why). The ONE definition of that tail, shared by the strict path and the hand-over path: `r` is the last rule line,
    `lines[r-1]` starts with `❯` (not a numbered choice), `lines[r-2]` is a rule, and the lines after `r` are a short
    footer (`footer_reason`; `hint_ok` as there). Everything above is not judged here."""
    r = last_rule(lines)
    if r is None or r < 2:
        return None, None, NO_BOX
    prompt = lines[r - 1]
    if not prompt.startswith("❯") or not is_top_rule(lines[r - 2], lines[r]):
        return None, None, NO_BOX
    if PROMPT_NUMBERED.match(prompt):
        return None, None, "the `❯` row is a numbered choice, not the input box"
    why = footer_reason(lines[r + 1:], hint_ok, agents_ok)
    if why:
        return None, None, why
    return r - 2, prompt[1:], None


def rules_missing(lines):
    """True for a screen whose last `❯` row is bare and that has no rule line at all: the shape of a read that lost the input box's
    rules (a hidden terminal's buffer). A screen with any rule line is judged by `idle_tail` alone, and a `❯` row that
    holds text (a numbered choice, a draft) is not this shape."""
    rows = [line for line in lines if line.startswith("❯")]
    return last_rule(lines) is None and bool(rows) and is_blank(rows[-1][1:])


def box_lost(lines):
    """True for a screen with no rule line at all, unless its last `❯` row is a numbered choice (a dialog draws no box):
    wider than `rules_missing`, since the `❯` row may hold text or be gone too. It says only that a full redraw is worth
    asking for. Nothing may pass on it, and `above_box` must not cut on it: a row with text may have a turn under it."""
    rows = [line for line in lines if line.startswith("❯")]
    return last_rule(lines) is None and not (rows and PROMPT_NUMBERED.match(rows[-1]))


def row_seen(line, edge):
    """One row of a read, named by its shape and never by its text (a titled rule's title and a draft are the partner's
    words): `blank`, a titled rule and its width, the count of `─` with its width and the classes of the other
    characters, or text with its width and its classes. A control character is shown escaped (`\\r`, `\\x1b`): it is
    the evidence a read was mangled. `edge` names a row past the end of the read."""
    if line is None:
        return "nothing (%s)" % edge
    if is_blank(line):
        return "blank"
    width = display_width(line.rstrip(" "))
    if TITLED_RULE.match(line) and line.count("─") >= 10:
        return "a titled rule, %d columns" % width
    kinds = set()
    for c in line:
        if c == "─":
            continue
        if unicodedata.category(c) == "Cc":
            kinds.add(ascii(c)[1:-1])
        elif c.isdigit():
            kinds.add("digits")
        elif c.isalpha():
            kinds.add("letters")
        elif is_blank(c):
            kinds.add("spaces")
        elif "\u2500" <= c <= "\u257f":
            kinds.add("box-drawing characters")
        else:
            kinds.add("other characters")
    named = ", ".join(sorted(kinds))
    rules = line.count("─")
    if rules:
        return "%d `─` in %d columns%s" % (rules, width, ", with " + named if named else "")
    return "text in %d columns (%s)" % (width, named)


def box_rows_seen(lines):
    """What stands directly above and below the last `❯` row, where an input box's two rules belong: the evidence a
    rules-missing refusal carries, so a lost read (both blank) is told apart from a mangled rule without a capture."""
    rows = [i for i, line in enumerate(lines) if line.startswith("❯")]
    if not rows:
        return "no `❯` row"
    k = rows[-1]
    return "above the `❯` row: %s; below it: %s" % (
        row_seen(lines[k - 1] if k > 0 else None, "the top of the read"),
        row_seen(lines[k + 1] if k + 1 < len(lines) else None, "the end of the read"))


# Any trace of the footer's agents segment. A read that lost the input box's rules loses cells inside rows too (the real
# capture `finished-degraded-box.txt` blanks a mode row down to `← 1 agent`), so a segment whose `↓ to manage` tail is
# gone reads as a bare `← 1 agent`, which `footer_reason` passes: the bare form and the cut one cannot be told apart from
# such a read. A path that judges one (`orch-seat-reseat --accept-rules-missing`) refuses any trace, the bare form
# included, save, under `--accept-stopped-agents`, the whole segments `strip_agents` drops. `← 1 done` and `← for agents`
# are traces `strip_agents` never drops, so they refuse such a read under both flags.
AGENTS_TRACE = re.compile(r"←|\bagents?\b", re.IGNORECASE)


def agents_trace(lines):
    """True when a line of `lines` (a footer) holds any trace of the agents segment (`AGENTS_TRACE`) outside its
    `⎇ <branch>` token, whose name is the partner's and may hold the word."""
    return any(AGENTS_TRACE.search(FOOTER_BRANCH.sub("", line)) for line in lines)


def degraded_box(lines, agents_ok=False):
    """(prompt row index, None) when the screen ends in a bare `❯` row, a blank line directly above and below it,
    and a footer `footer_reason` accepts (`agents_ok` as there), with no rule line anywhere: the input box as a read
    that lost the rules draws it. Else (None, why). Not an input box by itself: the caller must corroborate it
    (`Reader.hand_over`)."""
    if last_rule(lines) is not None:
        return None, NO_BOX
    rows = [i for i, line in enumerate(lines) if line.startswith("❯")]
    if not rows:
        return None, NO_BOX
    k = rows[-1]
    if not is_blank(lines[k][1:]) or PROMPT_NUMBERED.match(lines[k]):
        return None, "the `❯` row holds text, not a bare prompt"
    if k < 1 or k + 1 >= len(lines) or not is_blank(lines[k - 1]) or not is_blank(lines[k + 1]):
        return None, "the `❯` row has no blank line directly above and below it"
    why = footer_reason(lines[k + 1:], agents_ok=agents_ok)
    if why:
        return None, why
    return k, None


def prompt_text(lines):
    """The text after the `❯` of the input box `idle_tail` or `degraded_box` finds, else None."""
    top, prompt, _ = idle_tail(lines, hint_ok=True)  # classification is decided by the caller; this only reads the row
    if top is not None:
        return prompt
    k, _ = degraded_box(lines)
    return lines[k][1:] if k is not None else None


def skip_harness(lines, i, end):
    """The index after any `HARNESS_IDLE_NOTICE` and `HARNESS_COPIED_NOTICE` lines at `i` and the blank lines around
    them. An idle notice whose first line ends ` —` is followed by its wrap: a line starting with the stable words
    `it will get one automated status notice`, then at most `IDLE_NOTICE_WRAP_MORE` adjacent lines of the same indent that start with no structure glyph and are
    not spinner-shaped; a dash-ended notice without that wrap is not skipped, so the caller refuses it. An echo is not
    skipped: below the done line it is a pending turn (`after_done`)."""
    while i < end:
        found = HARNESS_IDLE_NOTICE.match(lines[i])
        if found is None:
            if not is_blank(lines[i]) and not HARNESS_COPIED_NOTICE.match(lines[i]):
                break
            i += 1
            continue
        if found.group("dash") is None:
            i += 1
            continue
        j = i + 1
        if j >= end or not IDLE_NOTICE_WRAP.match(lines[j]):
            break
        indent = len(lines[j]) - len(lines[j].lstrip())
        j += 1
        more = 0
        while (j < end and more < IDLE_NOTICE_WRAP_MORE and not is_blank(lines[j])
               and len(lines[j]) - len(lines[j].lstrip()) == indent
               and lines[j].lstrip()[0] not in STRUCTURE_GLYPHS + "∷›"
               and not SPINNER_WIDE.match(lines[j]) and not is_tail_notice(lines[j])):
            j += 1
            more += 1
        i = j
    return i


# The block Claude Code draws when it compacts an idle session: `⎿ Referenced file <path>` lines (a long path wraps
# onto indented lines), an optional `⎿ Skills restored (...)` line, blank lines, then the `∷ Compacted while idle ...`
# line. Matched by the fixed prefixes only, never the wording after them. The bullet is `⎿` then two characters, each a
# normal or a non-breaking space (the harness draws the latter). The strings come from a peer's report of an idle
# seat's screen, not a capture held here.
COMPACT_BULLET = re.compile(r"^ {2}⎿" + _SP + r"{2}(?P<what>Referenced file\b|Skills restored\b)")
COMPACT_NOTICE = re.compile(r"^\s*∷ Compacted while idle\b")
# Where a bullet's text starts (`  ⎿`, then the two-character separator) and where its wrap lines do.
COMPACT_TEXT_COLUMN = 5
COMPACT_WRAP_MAX = 6
COMPACT_SKILLS_WRAP_MAX = 30  # a skills list is long


def skip_idle_compaction(lines, i, end):
    """The index after a whole idle-compaction block at `i` (one or more `Referenced file` bullets with their wrapped
    lines, at most one `Skills restored` bullet last, blank lines, the `Compacted while idle` line, then the blank lines
    around it), else `i` unchanged: a bullet block not closed by that line, or a bullet alone, is not skipped, so the
    caller refuses it."""
    j, files, skills = i, 0, 0
    while j < end:
        found = COMPACT_BULLET.match(lines[j])
        if found is None or skills:
            break
        if found.group("what").startswith("Skills"):
            skills += 1
            cap = COMPACT_SKILLS_WRAP_MAX
        else:
            files += 1
            cap = COMPACT_WRAP_MAX
        j += 1
        wrapped = 0
        while (j < end and not is_blank(lines[j]) and len(lines[j]) - len(lines[j].lstrip()) == COMPACT_TEXT_COLUMN
               and lines[j].lstrip()[0] not in STRUCTURE_GLYPHS + "∷›" and wrapped < cap
               and not NOTICE_LINE.match(lines[j])):
            j += 1
            wrapped += 1
    if not files:
        return i
    while j < end and is_blank(lines[j]):
        j += 1
    if j >= end or not COMPACT_NOTICE.match(lines[j]):
        return i
    return skip_harness(lines, j + 1, end)


def is_tail_notice(line):
    """True for a right-aligned harness line the notice slot accepts (a notice line, the usage-credits line or the
    auto-compact hint); `skip_survey_and_notice` and `recap_block_end` share it so a new shape is added once."""
    return bool(NOTICE_LINE.match(line) or USAGE_CREDITS_LINE.match(line) or AUTO_COMPACT_HINT.match(line))


def skip_survey_and_notice(lines, i, end):
    """The index after an optional restored-session line (`RESTORED_LINE`, first), an optional idle-compaction block
    (`skip_idle_compaction`), the optional feedback-survey pair
    and the optional notice line, usage-credits line and auto-compact hint line (each at most once, in any order) that may
    follow the done
    line (and a recap block), with the blank lines around them, and any number of `HARNESS_IDLE_NOTICE` lines between
    them; `classify` and `done_line_reason` share it, so the strict and
    the degraded path accept the same tail."""
    while i < end and is_blank(lines[i]):
        i += 1
    if i < end and RESTORED_LINE.match(lines[i]):  # at most once, first: directly after the done line or the recap
        i = skip_harness(lines, i + 1, end)
    i = skip_harness(lines, i, end)
    i = skip_idle_compaction(lines, i, end)
    if i + 1 < end and SURVEY_QUESTION.match(lines[i]) and SURVEY_OPTIONS.match(lines[i + 1]):
        i = skip_harness(lines, i + 2, end)
    pending = [NOTICE_LINE.match, USAGE_CREDITS_LINE.match, AUTO_COMPACT_HINT.match]  # each at most once, in any order
    while i < end:
        hit = next((m for m in pending if m(lines[i])), None)
        if hit is None:
            break
        pending.remove(hit)
        i = skip_harness(lines, i + 1, end)
    return i


def done_line_reason(lines, paths, end, recap=False):
    """None when the screen above line `end` (the `❯` row on the degraded path, the input box's top rule on the
    hand-over path's /tasks-hint check and on `orch-seat-reseat`'s gate) ties the turn to the hand-over as `classify`
    does: the continuation path on a line, directly after it (blank lines apart) a `✻ <word> for <duration> · done
    <time>` line, and between that line and `end` nothing but `after_done`'s lines. A recap block is accepted only with
    `recap` (`orch-seat-reseat`: a seat idle for minutes may show one); without it a screen with one reads `other`.
    Anything else there, such as a later turn, is a reason. The done time is not judged against the hand-over window
    (the hand-over path never does)."""
    p = turn_path_line(lines, paths, end)
    if p is None or in_prompt_block(lines, p):
        return "no continuation path line above the input box"
    i = p + 1
    while i < end and is_blank(lines[i]):
        i += 1
    done = FINISHED_LINE.match(lines[i]) if i < end else None
    if done is None or done.group("time") is None:
        return "no `✻ ... for ... · done <time>` line directly after the path"
    return after_done(lines, i, end, recap)


def after_done(lines, d, end, recap=False):
    """None when the lines between the done line `lines[d]` and `end` are only blank lines, a recap block (with
    `recap`), one restored-session line, one idle-compaction block, one feedback-survey pair, then one notice line, one usage-credits line and one auto-compact hint line in any order,
    and wrapped idle-subscription notices between them: the lines Claude Code
    draws on its own after a turn ends. Else why not."""
    i = d + 1
    while i < end and is_blank(lines[i]):
        i += 1
    if recap and i < end and RECAP_LINE.match(lines[i]):
        width = box_width(lines, end)
        i = recap_block_end(lines, i, end, width)
        if i is None:
            return "a recap block that breaks a wrap rule"
        while i < end and is_blank(lines[i]):
            i += 1
    i = skip_survey_and_notice(lines, i, end)
    if i != end and HARNESS_ECHO.match(lines[i]):
        return MESSAGE_AFTER_TURN
    if i != end:
        what = ("a recap block (not accepted on this path)" if RECAP_LINE.match(lines[i]) and not recap
                else repr(lines[i].rstrip()))
        return "unrecognised line between the done line and the input box: %s" % what
    return None


def message_after_last_turn(lines, end):
    """True when a `HARNESS_ECHO` line lies after the last `✻ ... · done <time>` line above `end` (the one `done_tail`
    anchors on): a message newer than the last finished turn. For a path that does not read the lines above the input
    box (the hand-over path). With no such done line above `end`, any echo above `end` counts: nothing visible says its
    turn finished."""
    for d in range(end - 1, -1, -1):
        found = FINISHED_LINE.match(lines[d])
        if found and found.group("time") is not None:
            return any(HARNESS_ECHO.match(l) for l in lines[d + 1:end])
    return any(HARNESS_ECHO.match(l) for l in lines[:end])


def done_tail(lines, end, recap=False):
    """(index of the last `✻ ... · done <time>` line above `end`, None) when only `after_done`'s lines follow it,
    else (None, why): the end of the last turn, whatever it printed."""
    for d in range(end - 1, -1, -1):
        found = FINISHED_LINE.match(lines[d])
        if found and found.group("time") is not None:
            why = after_done(lines, d, end, recap)
            return (d, None) if why is None else (None, why)
    return None, "no `✻ ... for ... · done <time>` line above the input box: the last turn's end is not on the screen"


def last_bullet(lines, end):
    """The last `⏺` line above `end`, stripped, or None: what the last turn said last, for a report."""
    for i in range(end - 1, -1, -1):
        if lines[i].lstrip().startswith("⏺") and not RESTORED_LINE.match(lines[i]) and not SURVEY_QUESTION.match(lines[i]):
            return lines[i].strip()
    return None


RESTORED_CUT_OFF = "a background shell command it had running was cut off"
RESTORED_NOTE = "the session was resumed after a restart: %s; check what that command was doing" % RESTORED_CUT_OFF
# Said when the line first shows after the gate's reads: the seat's session restarted during the re-seat.
RESTORED_LATE_NOTE = ("the seat's session was restarted during the re-seat (the line was not there at the gate): %s, so "
                      "the --no-seat-work declaration did not hold; check what that command was doing, and read the "
                      "successor's screen: a restart may have idled it too" % RESTORED_CUT_OFF)


def restored_seen(lines, top, recap=False):
    """True when a restored-session line (`RESTORED_LINE`) sits between the last turn's done line and `top`: the line
    `after_done` accepts, said aloud so a caller can name it."""
    d, _ = done_tail(lines, top, recap)
    return d is not None and any(RESTORED_LINE.match(l) for l in lines[d + 1:top])


def continuation_paths(continuation):
    """The continuation path as given and, when it differs, its realpath (the screen may show either); [] when there is
    none."""
    paths = [continuation] if continuation else []
    if paths and os.path.realpath(paths[0]) != paths[0]:
        paths.append(os.path.realpath(paths[0]))
    return paths


def hint_reason(lines, paths, top, recap=False):
    """None unless the footer holds the bare `/tasks to see subagents` hint without the turn's done line (the
    continuation path, then the `✻ ... done` line, nothing else above the rule `top`; a recap block too with `recap`,
    as `done_line_reason` says): then why not. The hint names nothing running only for a session that handed over, and
    the done line is what shows that turn."""
    if not hint_in_footer(lines):
        return None
    if not paths:
        return "the footer holds the /tasks hint, which needs --continuation to check the done line"
    why = done_line_reason(lines, paths, top, recap)
    return None if why is None else "the footer holds the /tasks hint, and the screen lacks the done line (%s)" % why


def same_above(first, first_end, second, second_end):
    """True when two reads hold the same lines (trailing whitespace aside) above their own end index (the last rule,
    or a degraded box's `❯` row): the two-read comparison that tells a settled screen from one still drawing."""
    return [l.rstrip() for l in first[:first_end]] == [l.rstrip() for l in second[:second_end]]


WRAP_JOIN_ROWS = 4  # the most rows one wrapped path is joined from
#                     Claude Code 2.1.348 hard-wraps a space-free path at the pane width: every row but the last is exactly
#                     the width and each later row keeps the two-space indent (a real capture).


def screen_width(lines):
    """The terminal's width as the widest plain rule on the screen shows it; 0 with no rule (then no row is joined)."""
    return max([display_width(l) for l in lines if is_rule(l)] or [0])


def path_pattern(path):
    return re.compile(PATH_BEFORE + re.escape(path) + AFTER_PATH)


def full_row(line, width):
    """True when `line` fills a terminal row of exactly `width` columns (trailing spaces cut); a row wider than the
    terminal is a read whose text and rules disagree, not a wrap."""
    return display_width(line.rstrip()) == width


def wrapped_path_end(lines, i, pattern, width, echo_ok=False):
    """The index of the last row of a path that starts on row `i` and runs over the rows after it, or None. The
    terminal breaks a long path at its width, so every row but the last is full (`full_row`); the next row's leading
    spaces are an indent, not path. Only a match of `pattern` (the continuation's own path) that starts on row `i` and
    ends on a later row counts. Refused when the path is the tail of a longer one (the row above is full and ends in a
    path character, and the match starts the row), and when the rows start a prompt (`❯`, the first row of the block of
    full rows: an echoed prompt is not the turn's mention)."""
    if width <= 0 or not full_row(lines[i], width):
        return None
    text, starts = "", []
    for j in range(i, min(i + WRAP_JOIN_ROWS, len(lines))):
        row = lines[j].rstrip() if j == i else lines[j].strip()
        if j > i and not row:
            return None
        starts.append(len(text))
        text += row
        if j > i:
            hit = pattern.search(text)
            if hit and hit.start() < starts[1] and hit.end() > starts[-1]:
                return None if wrapped_block_hazard(lines, i, hit, width, echo_ok) else j
        if not full_row(lines[j], width):
            return None  # a row that is not full ends the wrap
    return None


def is_prompt_row(line):
    """True for a row that starts with the `❯` prompt glyph (indent allowed): an echoed or drafted prompt, not a turn."""
    return line.lstrip().startswith("❯")


def in_prompt_block(lines, p):
    """True when row `p` sits in an echoed prompt block: the contiguous non-blank rows above it (and the row itself) hold
    a row that starts with `❯`, however short the rows between. A blank row ends the block: no capture shows how the
    harness draws a paragraph break inside an echoed prompt, so a `❯` row above a blank row is not looked past."""
    top = p
    while top > 0 and lines[top - 1].strip():
        top -= 1
    return any(is_prompt_row(l) for l in lines[top:p + 1])


def tail_of_longer_path(lines, i, start, width, strict=False):
    """True when a match that starts at column `start` of row `i` is the tail of a longer path: it starts the row's
    text, and the row above is non-blank, fills the terminal (`full_row`) and ends in a path character. `strict` (the
    one-row match, where a row of prose may end the same way) also needs the last word of the row above to hold a `/`.
    Width 0 (no rule on the screen) tests nothing."""
    if width <= 0 or i == 0 or not full_row(lines[i - 1], width):
        return False
    return tail_shape(lines, i, start, strict)


def tail_shape(lines, i, start, strict=False):
    """`tail_of_longer_path` without the width: the match starts row `i`'s text and the row above is non-blank and
    ends in a path character (with `strict`, its last word also holds a `/`). On a read with no rules, nothing tells
    whether the row above filled the terminal, so this shape alone is the hazard (`unknown_width_tail`)."""
    if i == 0 or not lines[i - 1].strip():
        return False
    above = lines[i - 1].rstrip()
    if start != len(lines[i]) - len(lines[i].lstrip()) or re.match(r"[\w./~-]", above[-1:]) is None:
        return False
    return not strict or "/" in above.split()[-1]


def unknown_width_tail(lines, paths, p):
    """True when a match of `paths` on row `p` has `tail_shape` (the one-row test): on a read with no rules, a path
    that may be the tail of a longer one, which `path_line` cannot rule out without a width."""
    return any(tail_shape(lines, p, m.start(), strict=True)
               for path in paths for m in path_pattern(path).finditer(lines[p]))


def wrapped_block_hazard(lines, i, hit, width, echo_ok=False):
    """True when the wrapped match is not the turn's own mention: it is the tail of a longer path that the row above
    already filled, or it sits in a prompt block (`in_prompt_block`). `echo_ok` (the successor's landing, which looks
    for the echoed prompt) skips the prompt test."""
    if not echo_ok and in_prompt_block(lines, i):
        return True
    return tail_of_longer_path(lines, i, hit.start(), width)


def path_line(lines, paths, width=0, echo_ok=False):
    """The index of the last line holding one of `paths` whole (followed by the end of the line, a space or closing
    punctuation), or None. With a terminal `width` (`screen_width`), a path drawn over several full rows counts too, and
    the index is its last row (`wrapped_path_end`; `echo_ok` lets an echoed `❯` prompt hold it)."""
    found = None
    for path in paths:
        pattern = path_pattern(path)
        for i, line in enumerate(lines):
            if pattern.search(line):  # a row whose every match is the tail of a longer path is not a mention
                end = i if any(not tail_of_longer_path(lines, i, m.start(), width, strict=True)
                               for m in pattern.finditer(line)) else None
            else:
                end = wrapped_path_end(lines, i, pattern, width, echo_ok)
            if end is not None and (found is None or end > found):
                found = end
    return found


def turn_path_line(lines, paths, end):
    """`path_line` over the lines above `end`, except that a path line which is the last turn's last line holding it
    and sits below that turn's `✻ ... · done <time>` line, after a `COMPACT_BULLET` line, is read as the compaction
    block's listing of the continuation as a referenced file, not the turn's mention: then the search stops above the
    done line. Any other path below the done line (a recap quoting it) stays the anchor, and so does a path above a
    later done line (a turn that finished after an earlier compaction)."""
    width = screen_width(lines)
    p = path_line(lines[:end], paths, width)
    if p is None:
        return None
    for d in range(end - 1, -1, -1):
        found = FINISHED_LINE.match(lines[d])
        if found and found.group("time") is not None:
            if d < p and any(COMPACT_BULLET.match(l) for l in lines[d + 1:p + 1]):
                return path_line(lines[:d], paths, width)
            break
    return p


def seconds_of(duration):
    unit = {"h": 3600, "m": 60, "s": 1}
    return sum(int(n) * unit[u] for n, u in DURATION_PART.findall(duration))


def local_clock(epoch):
    return time.strftime("%H:%M:%S", time.localtime(epoch))


def window_reason(done, duration, since, now):
    """None when the `✻` line's `done` time (a FINISHED_LINE match) ties the last turn to the hand-over, else the
    reason it does not. Pure: `since` and `now` are epoch seconds; the zone is the process's (`time.localtime`). The
    line carries no date, so the clock time is placed on the date nearest `since`: a turn that ended a day later at the
    same clock minute reads as in the window. A stamp older than MAX_STAMP_AGE is therefore too old to tie any turn to
    the hand-over, and the closing happens soon after the hand-over in every flow that offers one."""
    if now - since > MAX_STAMP_AGE:
        return "the address's online stamp (%s local) is more than %d hours old: too old to tie a turn to it" % (
            local_clock(since), MAX_STAMP_AGE // 3600)
    if done.group("time") is None:
        return "no done time on the finished line"
    hour, minute, ap = int(done.group("h")), int(done.group("m")), done.group("ap")
    if minute > 59 or (ap and not 1 <= hour <= 12) or (not ap and hour > 23):
        return "done time %s is not a valid clock time" % done.group("time")
    if ap:
        hour = hour % 12 + (12 if ap == "PM" else 0)
    if time.localtime(since - 3600).tm_gmtoff != time.localtime(since + 3600).tm_gmtoff:
        return "the UTC offset changes within an hour of since %s (daylight-saving change)" % local_clock(since)
    day = time.localtime(since)
    nearest = None
    for shift in (-1, 0, 1):
        stamp = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + shift, hour, minute, 0, 0, 0, -1))
        if nearest is None or abs(stamp - since) < abs(nearest - since):
            nearest = stamp
    gap = int((nearest - (since - since % 60)) // 60)
    where = "done %s, address since %s local" % (done.group("time"), local_clock(since))
    if not 0 <= gap <= WINDOW_MINUTES:
        return "done-time outside the hand-over window (%s; %d whole minutes after since, window 0 to %d)" % (
            where, gap, WINDOW_MINUTES)
    if nearest + 60 - seconds_of(duration) > since:
        return ("the last turn may have begun after the hand-over (%s; it lasted %s; the done time has minute "
                "resolution, so a turn this short that ended in the stamp's minute reads this way)" % (where, duration))
    return None


def first_word(line):
    parts = line.split()
    return parts[0] if parts else ""


def recap_block_end(lines, i, end, width):
    """The index just past the recap block that starts at lines[i] (a RECAP_LINE), or None when a wrap line breaks a
    rule (a)-(e). A line that is not a wrap line ends the block; the caller judges it. Width 0 (a read with no rules)
    cannot tell a wrap line from a line drawn under the recap, so any wrap line breaks the block there."""
    lead = len(RECAP_LINE.match(lines[i]).group(1))
    text = lines[i].strip()
    j = i + 1
    while j < end:
        line = lines[j]
        if (is_blank(line) or is_tail_notice(line) or RESTORED_LINE.match(line)
                or SURVEY_QUESTION.match(line) or COMPACT_BULLET.match(line)):
            break
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if (width <= 0 or indent not in (lead, lead + 2, lead + len(RECAP_PREFIX)) or stripped[0] in STRUCTURE_GLYPHS
                or SPINNER.match(line)
                or len(lines[j - 1].rstrip()) + 1 + len(first_word(line)) <= width):
            return None
        text += " " + stripped.rstrip()
        j += 1
    if len(text) > RECAP_CAP:
        return None
    return j


def classify(text, continuation, since, no_since="no hand-over time on the address", now=None):
    """(class, prompt_row, reason) for a screen that is neither the own terminal nor gone nor exited. class is
    `running`, `finished` or `other`; prompt_row is `empty` or `has text` for `finished`, else None; reason says why
    an `other` is one (None otherwise). `since` is the address's online stamp in epoch seconds, or None (with
    `no_since` as the reason): `finished` needs it. `continuation` is None on a first boot: a screen that is not running
    then reads `other`. `now` is epoch seconds, default the clock."""
    lines = lines_of(text)
    if is_running(lines):
        return "running", None, None
    if continuation is None:  # a first boot: no continuation path to look for on the screen
        return "other", None, "no --continuation given: the screen path needs the continuation's path"
    paths = [continuation]
    real = os.path.realpath(continuation)
    if real != continuation:
        paths.append(real)
    p = turn_path_line(lines, paths, len(lines))
    if p is None or in_prompt_block(lines, p):
        return "other", None, "no continuation path line"
    end = p + 1
    while end < len(lines) and not top_rule_at(lines, end):
        end += 1
    if end >= len(lines):
        return "other", None, "no rule line after the path"
    width = box_width(lines, end)
    i = p + 1
    while i < end and is_blank(lines[i]):
        i += 1
    done = FINISHED_LINE.match(lines[i]) if i < end else None
    if done is None:
        return "other", None, "no `✻ ... for` line directly after the path"
    i += 1
    while i < end and is_blank(lines[i]):
        i += 1
    if i < end and RECAP_LINE.match(lines[i]):
        i = recap_block_end(lines, i, end, width)
        if i is None:
            return "other", None, "recap block breaks a wrap rule"
        while i < end and is_blank(lines[i]):
            i += 1
    i = skip_survey_and_notice(lines, i, end)
    if i != end and HARNESS_ECHO.match(lines[i]):
        return "other", None, MESSAGE_AFTER_TURN
    if i != end:
        return "other", None, "unrecognised line above the rule: %r" % lines[i].rstrip()
    top, prompt, why = idle_tail(lines)
    if top != i:  # the shared tail check must find the same input box the structure ended at
        return "other", None, why or "no prompt row between two rules"
    reason = no_since if since is None else window_reason(done, done.group("dur"), since, time.time() if now is None else now)
    if reason is not None:
        return "other", None, reason
    return "finished", "empty" if is_blank(prompt) else "has text", None

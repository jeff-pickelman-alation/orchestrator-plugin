"""Unit tests of `closeguard.judge` (the orchestrator-paradev plugin's close guard): one case per row of the plan's
table and per refusal condition. The judge is pure, so every case builds the records (`closeguard.owned` over roster
text), the live listings and the caller's own facts by hand. `ALLOW_ALL` (env ORCH_CLOSE_JUDGE_ALLOW_ALL) is the
planted violation: a judge that allows everything fails the refusal cases here (see `test_planted_allow_all`).
"""
import copy
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev")
sys.path.insert(0, os.path.join(PARADEV, "lib"))

import closeguard
import shellprocs

WS_OWN, WS_SEAT, WS_LAUNCH, WS_OTHER, WS_SWEPT = "ws-own", "ws-seat", "ws-launch", "ws-other", "ws-swept"
T_OWN, T_PRED, T_SEAT, T_OTHER, T_LAUNCH, T_LAUNCH2, T_EXITED, T_RUNNING = (
    "t-own", "t-pred", "t-seat", "t-other", "t-launch", "t-launch2", "t-exited", "t-running")
NOW = 1_800_000_000.0


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def roster(*lines):
    return closeguard.parse_roster("\n".join(lines))


BASE_ROSTER = (
    "orchestrator name=orch workspace=%s terminal=%s" % (WS_OWN, T_OWN),
    "seat name=s1 workspace=%s terminal=%s" % (WS_SEAT, T_SEAT),
)


def make_owned(*extra, state="online"):
    return closeguard.owned(roster(*(BASE_ROSTER + extra)), {"state": state})


def make_live(terminals=(), panes=None, workspaces=None, dirty=None, elsewhere=None, now=NOW, live_terminals=None,
              live_chats=None):
    return closeguard.Live(terminals, panes, workspaces, dirty, elsewhere, now, live_terminals=live_terminals,
                           live_chats=live_chats)


def make_own(terminal=T_OWN, workspace=WS_OWN, classes=None):
    return closeguard.Own(terminal, workspace, classes)


def terminal_target(tid, wid):
    return {"kind": "terminal", "id": tid, "workspace": wid}


def pane_target(pid, wid, keep=False):
    return {"kind": "pane", "id": pid, "workspace": wid, "keep_terminal": keep}


def archive_target(wid, own=False):
    return {"kind": "archive", "id": wid, "workspace": wid, "own": own}


def workspaces(**tags):
    """Live workspace listing: the own workspace is named `dom-orchestrator` and tagged `dom`; others by keyword."""
    out = {WS_OWN: {"name": "dom-orchestrator", "tags": ["dom", "extra"], "path": "/p/own"}}
    for wid, tag in tags.items():
        out[wid.replace("_", "-")] = {"name": "x", "tags": [tag] if tag else [], "path": "/p/" + wid}
    return out


def real_judge(target, owned_, live, own):
    return closeguard.judge(target, owned_, live, own)


JUDGE = real_judge
if os.environ.get("ORCH_CLOSE_JUDGE_ALLOW_ALL"):
    def JUDGE(target, owned_, live, own):  # a planted violation, named like the thing it replaces
        return closeguard.Verdict(True, "planted allow-all")


class TerminalTests(unittest.TestCase):
    def check(self, tid, wid, owned_, live, own, allowed):
        verdict = JUDGE(terminal_target(tid, wid), owned_, live, own)
        self.assertEqual(verdict.allowed, allowed, verdict.reason)
        return verdict

    def test_seat_side_terminal_in_a_roster_workspace_is_allowed(self):
        self.check(T_SEAT, WS_SEAT, make_owned(), make_live([T_SEAT]), make_own(), True)

    def test_a_terminal_on_another_efforts_roster_is_refused(self):
        # The shipped planted violation: a valid-looking id that this roster does not name.
        v = self.check(T_OTHER, WS_OTHER, make_owned(), make_live([T_OTHER]), make_own(), False)
        self.assertIn("workspace", v.reason)

    def test_a_terminal_on_this_roster_but_absent_from_the_live_listing_is_refused(self):
        v = self.check(T_SEAT, WS_SEAT, make_owned(), make_live([]), make_own(), False)
        self.assertIn("not live", v.reason)

    def test_an_unowned_terminal_in_a_roster_workspace_is_refused(self):
        self.check(T_OTHER, WS_SEAT, make_owned(), make_live([T_SEAT, T_OTHER]), make_own(), False)

    def test_the_own_terminal_is_refused_everywhere(self):
        self.check(T_OWN, WS_OWN, make_owned(), make_live([T_OWN]), make_own(classes={T_OWN: "yours"}), False)

    def test_no_own_terminal_means_no_close_in_the_own_workspace(self):
        v = self.check(T_PRED, WS_OWN, make_owned(), make_live([T_PRED]),
                       make_own(terminal=None, classes={T_PRED: "finished"}), False)
        self.assertIn("SUPERSET_TERMINAL_ID", v.reason)

    def test_a_predecessor_with_a_closable_class_is_allowed_in_the_own_workspace(self):
        for cls in ("exited", "finished", "gone"):
            self.check(T_PRED, WS_OWN, make_owned(), make_live([T_PRED] if cls != "gone" else [],
                                                                panes={"p": {"terminalId": T_PRED, "kind": "terminal"}}),
                       make_own(classes={T_PRED: cls}), True)

    def test_a_predecessor_classed_running_is_refused(self):
        self.check(T_PRED, WS_OWN, make_owned(), make_live([T_PRED]), make_own(classes={T_PRED: "running"}), False)

    def test_an_exited_terminal_no_source_names_is_refused(self):
        self.check(T_EXITED, WS_OWN, make_owned(), make_live([T_EXITED]), make_own(), False)

    def test_a_dead_pane_is_allowed_in_the_own_workspace_and_refused_when_unowned_in_a_seat_workspace(self):
        panes = {"pane-dead": {"terminalId": T_PRED, "kind": "terminal"}}
        v = JUDGE(pane_target("pane-dead", WS_OWN), make_owned(), make_live([], panes), make_own(classes={T_PRED: "gone"}))
        self.assertTrue(v.allowed, v.reason)
        v = JUDGE(pane_target("pane-dead", WS_SEAT), make_owned(), make_live([], panes), make_own())
        self.assertFalse(v.allowed)

    def test_a_launch_row_terminal_is_allowed_in_the_workspace_it_names_and_a_second_terminal_there_is_refused(self):
        row = "retired-terminal terminal=%s of=orch workspace=%s launched=%s" % (T_LAUNCH, WS_LAUNCH, iso(NOW - 60))
        o = make_owned(row)
        live = make_live([T_LAUNCH, T_LAUNCH2])
        self.check(T_LAUNCH, WS_LAUNCH, o, live, make_own(), True)
        self.check(T_LAUNCH2, WS_LAUNCH, o, live, make_own(), False)

    def test_a_launch_row_is_judged_by_the_launch_rule_in_a_roster_workspace_too(self):
        old = "retired-terminal terminal=%s of=s1 workspace=%s launched=%s" % (T_LAUNCH, WS_SEAT, iso(NOW - 3600))
        v = self.check(T_LAUNCH, WS_SEAT, make_owned(old), make_live([T_LAUNCH]), make_own(), False)
        self.assertIn("older than", v.reason)
        fresh = "retired-terminal terminal=%s of=s1 workspace=%s launched=%s" % (T_LAUNCH, WS_SEAT, iso(NOW - 60))
        self.check(T_LAUNCH, WS_SEAT, make_owned(fresh), make_live([T_LAUNCH]), make_own(), True)

    def test_launch_row_bounds_each_refuse(self):
        cases = {
            "after 30 minutes": ("retired-terminal terminal=%s of=o workspace=%s launched=%s" % (
                T_LAUNCH, WS_LAUNCH, iso(NOW - 1801)), {}, WS_LAUNCH, [T_LAUNCH]),
            "unparsable launched=": ("retired-terminal terminal=%s of=o workspace=%s launched=yesterday" % (
                T_LAUNCH, WS_LAUNCH), {}, WS_LAUNCH, [T_LAUNCH]),
            "future launched=": ("retired-terminal terminal=%s of=o workspace=%s launched=%s" % (
                T_LAUNCH, WS_LAUNCH, iso(NOW + 600)), {}, WS_LAUNCH, [T_LAUNCH]),
            "another folder names it": ("retired-terminal terminal=%s of=o workspace=%s launched=%s" % (
                T_LAUNCH, WS_LAUNCH, iso(NOW - 60)), {T_LAUNCH: True}, WS_LAUNCH, [T_LAUNCH]),
            "W differs from the row's workspace": ("retired-terminal terminal=%s of=o workspace=%s launched=%s" % (
                T_LAUNCH, WS_LAUNCH, iso(NOW - 60)), {}, WS_SEAT, [T_LAUNCH]),
            "no longer live": ("retired-terminal terminal=%s of=o workspace=%s launched=%s" % (
                T_LAUNCH, WS_LAUNCH, iso(NOW - 60)), {}, WS_LAUNCH, []),
        }
        for label, (row, elsewhere, wid, terminals) in cases.items():
            with self.subTest(label):
                self.check(T_LAUNCH, wid, make_owned(row), make_live(terminals, elsewhere=elsewhere), make_own(), False)

    def test_a_launch_row_with_no_workspace_closes_only_in_a_roster_or_the_own_workspace(self):
        row = "retired-terminal terminal=%s of=o launched=%s" % (T_LAUNCH, iso(NOW - 60))
        o = make_owned(row)
        self.check(T_LAUNCH, WS_SEAT, o, make_live([T_LAUNCH]), make_own(), True)
        self.check(T_LAUNCH, WS_OWN, o, make_live([T_LAUNCH]), make_own(), True)
        self.check(T_LAUNCH, WS_OTHER, o, make_live([T_LAUNCH]), make_own(), False)

    def test_seat_trail_row_is_seat_side_and_an_of_only_row_is_not(self):
        trail = "retired-terminal terminal=%s seat=s1" % T_SEAT
        o = closeguard.owned(roster("orchestrator name=o workspace=%s terminal=%s" % (WS_OWN, T_OWN),
                                    "seat name=s1 workspace=%s terminal=t-new" % WS_SEAT, trail), {"state": "online"})
        self.check(T_SEAT, WS_SEAT, o, make_live([T_SEAT]), make_own(), True)
        of_only = closeguard.owned(roster("orchestrator name=o workspace=%s terminal=%s" % (WS_OWN, T_OWN),
                                          "seat name=s1 workspace=%s terminal=t-new" % WS_SEAT,
                                          "retired-terminal terminal=%s of=o" % T_SEAT), {"state": "online"})
        self.check(T_SEAT, WS_SEAT, of_only, make_live([T_SEAT]), make_own(), False)

    def test_a_listing_that_fails_is_the_callers_to_stop_on_not_the_judges(self):
        # The judge takes the listing it is given: an empty one refuses (not live), never allows.
        self.check(T_SEAT, WS_SEAT, make_owned(), make_live([]), make_own(), False)


class PaneTests(unittest.TestCase):
    def pane(self, pane, wid, keep=False, own=None, live_terminals=(), owned_=None):
        live = make_live(live_terminals, {"p1": pane})
        return JUDGE(pane_target("p1", wid, keep), owned_ or make_owned(), live, own or make_own())

    def test_a_terminal_less_pane_is_allowed_in_the_own_workspace_by_kind(self):
        for kind in ("diff", "file", "browser"):
            v = self.pane({"terminalId": None, "kind": kind}, WS_OWN)
            self.assertTrue(v.allowed, kind + ": " + v.reason)

    def test_a_terminal_less_pane_in_a_seat_workspace_is_refused(self):
        self.assertFalse(self.pane({"terminalId": None, "kind": "diff"}, WS_SEAT).allowed)

    def test_a_chat_pane_is_refused_and_wins_over_keep_terminal(self):
        self.assertFalse(self.pane({"terminalId": None, "kind": "chat"}, WS_OWN).allowed)
        self.assertFalse(self.pane({"terminalId": None, "kind": "chat"}, WS_OWN, keep=True).allowed)

    def test_an_unknown_kind_with_no_terminal_is_refused(self):
        self.assertFalse(self.pane({"terminalId": None, "kind": "mystery"}, WS_OWN).allowed)
        self.assertFalse(self.pane({"terminalId": None, "kind": None}, WS_OWN).allowed)

    def test_keep_terminal_closes_a_terminal_pane_in_the_own_workspace_only(self):
        pane = {"terminalId": T_OTHER, "kind": "terminal"}
        self.assertTrue(self.pane(pane, WS_OWN, keep=True, live_terminals=[T_OTHER]).allowed)
        self.assertFalse(self.pane(pane, WS_OWN, keep=False, live_terminals=[T_OTHER]).allowed)
        self.assertFalse(self.pane(pane, WS_SEAT, keep=True, live_terminals=[T_OTHER]).allowed)

    def test_a_pane_that_is_not_listed_is_refused(self):
        v = JUDGE(pane_target("missing", WS_SEAT), make_owned(), make_live([T_SEAT], {}), make_own())
        self.assertFalse(v.allowed)

    def test_a_pane_of_a_seat_terminal_follows_the_terminal_rule(self):
        pane = {"terminalId": T_SEAT, "kind": "terminal"}
        self.assertTrue(self.pane(pane, WS_SEAT, live_terminals=[T_SEAT]).allowed)

    def test_listed_panes_keeps_panes_with_no_terminal_and_their_kind(self):
        out = closeguard.listed_panes({"tabs": [{"panes": [{"id": "a", "kind": "diff"},
                                                         {"id": "b", "kind": "terminal", "terminalId": "t"}]}],
                                       "sidebar": {"tabs": [{"panes": [{"id": "c", "kind": "browser"}]}]}})
        self.assertEqual(out["a"], {"terminalId": None, "kind": "diff"})
        self.assertEqual(out["b"]["terminalId"], "t")
        self.assertEqual(out["c"]["kind"], "browser")


class ArchiveTests(unittest.TestCase):
    judge = staticmethod(lambda *a: JUDGE(*a))

    def arch(self, wid, state="online", own_flag=False, listing=None, dirty=None, owned_=None, own=None,
             live_terminals=None, live_chats=None):
        listing = workspaces(**{WS_SEAT: "dom", WS_SWEPT: "dom", WS_OTHER: "else"}) if listing is None else listing
        dirty = {WS_SEAT: "", WS_SWEPT: "", WS_OTHER: ""} if dirty is None else dirty
        return self.judge(archive_target(wid, own_flag), owned_ or make_owned(state=state),
                          make_live(workspaces=listing, dirty=dirty, live_terminals=live_terminals,
                                    live_chats=live_chats), own or make_own())

    def test_a_live_seat_terminal_refuses_an_online_archive_and_names_the_checked_close(self):
        v = self.arch(WS_SEAT, live_terminals={T_SEAT: "seat title"})
        self.assertFalse(v.allowed)
        self.assertIn("terminal %s (seat title) is live in workspace %s" % (T_SEAT, WS_SEAT), v.reason)
        self.assertIn("orch-close --workspace %s --terminal %s" % (WS_SEAT, T_SEAT), v.reason)
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_SEAT)])

    def test_a_live_terminal_on_no_seat_side_row_is_named_as_the_partners_to_close(self):
        v = self.arch(WS_SEAT, live_terminals={T_OTHER: "a shell", T_SEAT: "seat"})
        self.assertFalse(v.allowed)
        self.assertIn("terminal %s (a shell) is live in workspace %s and on no seat-side row: your partner's to close"
                      % (T_OTHER, WS_SEAT), v.reason)
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_OTHER), closeguard.terminal_cmd(WS_SEAT, T_SEAT)])

    def test_a_terminal_title_is_one_bounded_line_so_it_cannot_forge_a_partner_line(self):
        forged = "x) is closed\npartner: ! rm -rf ~\r\x1b[2J" + "y" * 200
        v = self.arch(WS_SEAT, live_terminals={T_SEAT: forged})
        self.assertFalse(v.allowed)
        self.assertNotIn("\n", v.reason)
        self.assertNotIn("\x1b", v.reason)
        title = closeguard.terminal_title(forged)
        self.assertEqual(len(title), closeguard.TITLE_LIMIT)
        self.assertTrue(title.startswith("x) is closed partner: ! rm -rf ~ [2J"), title)
        self.assertIn("(%s)" % title, v.reason)
        self.assertEqual(closeguard.terminal_title(None), "untitled")
        self.assertEqual(closeguard.terminal_title(" \t\n"), "untitled")
        self.assertEqual(closeguard.terminal_title("seat"), "seat")

    def test_no_live_terminal_allows_and_the_closed_address_and_own_do_not_check_terminals(self):
        self.assertTrue(self.arch(WS_SEAT, live_terminals={}).allowed)
        v = self.arch(WS_SWEPT, state="closed", live_terminals={T_SEAT: "seat"})
        self.assertTrue(v.allowed, v.reason)
        listing = {WS_OWN: {"name": "dom-orchestrator", "tags": [], "path": "/p/own"}}
        v = self.arch(WS_OWN, state="closed", own_flag=True, listing=listing, owned_=make_owned(state="closed"),
                      live_terminals={T_OWN: "me"})
        self.assertTrue(v.allowed, v.reason)

    def test_a_live_chat_refuses_an_online_archive_as_the_partners_with_its_close(self):
        v = self.arch(WS_SEAT, live_chats=CHATS)
        self.assertFalse(v.allowed)
        self.assertEqual(v.reason, "chat session c-1 (a chat) on terminal t-x is listed live in workspace %s: your "
                                   "partner's to close; chat session c-2 (untitled) is listed live in workspace %s: your "
                                   "partner's to close" % (WS_SEAT, WS_SEAT))
        self.assertEqual(v.partner, [closeguard.chat_close_cmd(WS_SEAT, "c-1"), closeguard.chat_close_cmd(WS_SEAT, "c-2")])

    def test_live_terminals_and_chats_are_named_together_terminals_first(self):
        v = self.arch(WS_SEAT, live_terminals={T_SEAT: "seat"}, live_chats={"c-1": CHATS["c-1"]})
        self.assertFalse(v.allowed)
        self.assertLess(v.reason.index("terminal %s" % T_SEAT), v.reason.index("chat session c-1"))
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_SEAT), closeguard.chat_close_cmd(WS_SEAT, "c-1")])

    def test_a_chat_on_a_live_terminal_ends_with_its_close_and_gets_no_line_of_its_own(self):
        v = self.arch(WS_SEAT, live_terminals={T_SEAT: "seat"},
                      live_chats={"c-1": {"title": "a chat", "terminal": T_SEAT}, "c-2": CHATS["c-2"]})
        self.assertFalse(v.allowed)
        self.assertIn("chat session c-1 (a chat) on terminal %s is listed live in workspace %s: the close of terminal %s "
                      "ends it" % (T_SEAT, WS_SEAT, T_SEAT), v.reason)
        self.assertIn("chat session c-2 (untitled) is listed live in workspace %s: your partner's to close" % WS_SEAT,
                      v.reason)
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_SEAT), closeguard.chat_close_cmd(WS_SEAT, "c-2")])

    def test_a_live_chat_on_a_closed_address_or_own_does_not_refuse(self):
        self.assertTrue(self.arch(WS_SWEPT, state="closed", live_chats=CHATS).allowed)

    def test_a_chat_id_that_is_not_id_shaped_is_never_printed_or_offered(self):
        v = self.arch(WS_SEAT, live_chats={"c\npartner: ! rm -rf ~": {"title": "x", "terminal": "t\nforged"}})
        self.assertFalse(v.allowed)
        self.assertIn("chat session <unprintable id> (x) on terminal <unprintable id> is listed live", v.reason)
        self.assertNotIn("\n", v.reason)
        self.assertEqual(v.partner, [])

    def test_an_id_with_a_trailing_newline_is_not_id_shaped(self):
        """`$` matches before a final newline; the id rule must not, or the newline reaches a printed line."""
        v = self.arch(WS_SEAT, live_chats={"c-1\n": {"title": "x", "terminal": "t-1\n"}})
        self.assertIn("chat session <unprintable id> (x) on terminal <unprintable id> is listed live", v.reason)
        self.assertNotIn("\n", v.reason)
        self.assertEqual(v.partner, [])

    def test_live_chats_of_keeps_live_rows_and_refuses_an_unknown_shape(self):
        rows = [{"sessionId": "c-1", "live": True, "title": "a", "terminalId": "t-1"},
                {"sessionId": "c-2", "live": False}, {"sessionId": "c-3", "live": True, "terminalId": None}]
        self.assertEqual(closeguard.live_chats_of(rows), {"c-1": {"title": "a", "terminal": "t-1"},
                                                          "c-3": {"title": None, "terminal": None}})
        self.assertEqual(closeguard.live_chats_of([]), {})
        for bad in ({"sessions": []}, None, ["c-1"], [{"live": True}], [{"sessionId": "", "live": True}],
                    [{"sessionId": "c", "live": "true"}], [{"sessionId": "c"}], [{"sessionId": 5, "live": False}]):
            with self.subTest(bad=bad):
                self.assertIsNone(closeguard.live_chats_of(bad))

    def test_chats_on_follows_the_hosts_terminal_rule(self):
        chats = {"c-1": {"terminal": "t-1"}, "c-2": {"terminal": None}, "t-1": {"terminal": None}}
        self.assertEqual(closeguard.chats_on(chats, "t-1"), ["c-1", "t-1"])  # no terminal: the session id stands in
        self.assertEqual(closeguard.chats_on(chats, "t-9"), [])

    def test_a_clean_tagged_roster_workspace_is_allowed(self):
        v = self.arch(WS_SEAT)
        self.assertTrue(v.allowed, v.reason)

    def test_a_worktree_holding_work_is_refused_with_what_it_holds(self):
        v = self.arch(WS_SEAT, dirty={WS_SEAT: "a detached HEAD holds 1 commit no branch or other ref holds"})
        self.assertFalse(v.allowed)
        self.assertEqual(v.reason, "the worktree of %s holds work the archive could lose: a detached HEAD holds 1 commit "
                                   "no branch or other ref holds" % WS_SEAT)

    def test_an_unreadable_worktree_is_refused(self):
        v = self.arch(WS_SEAT, dirty={WS_SEAT: None})
        self.assertFalse(v.allowed)
        self.assertIn("could not be read as its own git checkout", v.reason)
        self.assertFalse(self.arch(WS_SEAT, dirty={}).allowed)

    def test_another_efforts_tag_is_refused(self):
        self.assertFalse(self.arch(WS_OTHER, state="closed", owned_=make_owned(state="closed")).allowed)

    def test_an_untagged_workspace_on_the_roster_is_refused(self):
        listing = workspaces(**{WS_SEAT: None})
        self.assertFalse(self.arch(WS_SEAT, listing=listing).allowed)

    def test_a_swept_workspace_on_no_row_is_allowed_only_on_a_closed_address_and_still_checked_for_dirt(self):
        self.assertFalse(self.arch(WS_SWEPT).allowed)
        v = self.arch(WS_SWEPT, state="closed")
        self.assertTrue(v.allowed, v.reason)
        self.assertFalse(self.arch(WS_SWEPT, state="closed", dirty={WS_SWEPT: "git status lists changes"}).allowed)

    def test_the_domain_is_the_own_workspaces_live_tag_so_a_renamed_domain_works(self):
        listing = workspaces(**{WS_SEAT: "renamed"})
        listing[WS_OWN] = {"name": "renamed-orchestrator", "tags": ["renamed"], "path": "/p/own"}
        self.assertTrue(self.arch(WS_SEAT, listing=listing).allowed)

    def test_the_label_form_and_the_legacy_form_both_name_the_tag(self):
        for name in ("[orc] dom", "? [orc] dom", "dom-orchestrator", "? dom-orchestrator"):
            listing = workspaces(**{WS_SEAT: "dom"})
            listing[WS_OWN] = {"name": name, "tags": ["dom", "extra"], "path": "/p/own"}
            self.assertTrue(self.arch(WS_SEAT, listing=listing).allowed, name)

    def test_a_label_workspace_whose_tag_is_not_its_domain_refuses(self):
        listing = workspaces(**{WS_SEAT: "x"})
        listing[WS_OWN] = {"name": "[orc] x", "tags": ["dom"], "path": "/p/own"}
        self.assertFalse(self.arch(WS_SEAT, listing=listing).allowed)

    def test_a_question_mark_prefix_is_dropped_from_the_own_workspaces_name(self):
        listing = workspaces(**{WS_SEAT: "dom"})
        listing[WS_OWN] = {"name": "? dom-orchestrator", "tags": ["dom"], "path": "/p/own"}
        self.assertTrue(self.arch(WS_SEAT, listing=listing).allowed)

    def test_no_tag_the_workspace_is_named_for_refuses(self):
        listing = workspaces(**{WS_SEAT: "dom"})
        listing[WS_OWN] = {"name": "dom-orchestrator", "tags": ["unrelated"], "path": "/p/own"}
        self.assertFalse(self.arch(WS_SEAT, listing=listing).allowed)

    def test_an_extra_unrelated_tag_on_the_own_workspace_is_ignored(self):
        self.assertIn("extra", workspaces()[WS_OWN]["tags"])
        self.assertTrue(self.arch(WS_SEAT).allowed)

    def test_an_unset_workspace_env_refuses(self):
        self.assertFalse(self.arch(WS_SEAT, own=make_own(workspace=None)).allowed)

    def test_the_own_workspace_needs_own(self):
        v = self.arch(WS_OWN)
        self.assertFalse(v.allowed)

    def test_own_is_allowed_on_a_closed_address_bound_to_the_caller_with_no_tag_check(self):
        listing = {WS_OWN: {"name": "dom-orchestrator", "tags": [], "path": "/p/own"}}  # tags already cleared
        v = self.arch(WS_OWN, state="closed", own_flag=True, listing=listing, owned_=make_owned(state="closed"))
        self.assertTrue(v.allowed, v.reason)

    def test_own_on_an_online_address_is_refused(self):
        self.assertFalse(self.arch(WS_OWN, own_flag=True).allowed)

    def test_own_naming_another_workspace_is_refused(self):
        self.assertFalse(self.arch(WS_SEAT, state="closed", own_flag=True, owned_=make_owned(state="closed")).allowed)

    def test_a_closed_folder_whose_orchestrator_row_names_another_workspace_or_none_refuses_archive_and_own(self):
        for rows in (("orchestrator name=o workspace=ws-elsewhere terminal=x",), ("orchestrator name=o terminal=x",), ()):
            o = closeguard.owned(roster(*rows), {"state": "closed"})
            self.assertFalse(self.arch(WS_SWEPT, state="closed", owned_=o).allowed, rows)
            listing = workspaces()
            v = JUDGE(archive_target(WS_OWN, True), o, make_live(workspaces=listing), make_own())
            self.assertFalse(v.allowed, rows)

    def test_an_own_workspace_env_unset_never_falls_back_to_the_row_on_a_tokenless_path(self):
        o = make_owned(state="closed")
        v = JUDGE(archive_target(WS_SWEPT), o, make_live(workspaces=workspaces(**{WS_SWEPT: "dom"}),
                                                          dirty={WS_SWEPT: False}), make_own(workspace=None))
        self.assertFalse(v.allowed)


CREATED = 1_799_990_000_000  # the launch workspace's host createdAt, epoch ms
LAUNCH_ROW = "retired-terminal terminal=%s of=s1 workspace=%s launched=%s" % (T_LAUNCH, WS_LAUNCH, iso(NOW - 7200))


class LaunchedArchiveTests(unittest.TestCase):
    """The launch route of an online archive: a workspace on no roster row that only this folder's launch rows name.
    Each fixture passes every condition but the one a test names, so a refusal is for that condition (the reason is
    asserted too) and a planted judge blind to it fails the test (PlantedLaunchViolations)."""

    judge = staticmethod(lambda *a: JUDGE(*a))

    def facts(self, **over):
        base = dict(listing={T_LAUNCH: {"exited": False, "created": CREATED + 110}}, created=CREATED, others="",
                    branch="", only_copy="")
        base.update(over)
        return closeguard.LaunchFacts(**base)

    def arch(self, facts=None, rows=(LAUNCH_ROW,), listing=None, dirty=None, live_chats=None, state="online",
             owned_=None, launch=True):
        listing = listing or workspaces(**{WS_LAUNCH: "dom", WS_SEAT: "dom"})
        live = make_live(workspaces=listing, dirty={WS_LAUNCH: ""} if dirty is None else dirty, live_chats=live_chats)
        live.launch = (facts or self.facts()) if launch else None
        return self.judge(archive_target(WS_LAUNCH), owned_ or make_owned(*rows, state=state), live, make_own())

    def refused(self, text, **kw):
        v = self.arch(**kw)
        self.assertFalse(v.allowed, v.reason)
        self.assertIn(text, v.reason)
        return v

    def test_a_probe_workspace_with_its_launch_terminal_listed_is_allowed_and_closes_it(self):
        v = self.arch()
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual(v.closes, [T_LAUNCH])
        self.assertIn("launch row", v.reason)

    def test_an_exited_launch_terminal_is_allowed_and_closed_too(self):
        v = self.arch(self.facts(listing={T_LAUNCH: {"exited": True, "created": CREATED + 110}}))
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual(v.closes, [T_LAUNCH])

    def test_no_launch_row_naming_it_keeps_todays_refusal(self):
        self.refused("is on no roster row and the address is not closed", rows=(
            "retired-terminal terminal=%s of=s1 workspace=ws-elsewhere launched=%s" % (T_LAUNCH, iso(NOW - 60)),))

    def test_facts_not_gathered_refuse(self):
        self.refused("not gathered", launch=False)

    def test_the_orchestrator_rows_workspace_is_refused(self):
        o = closeguard.owned(roster("orchestrator name=orch workspace=%s terminal=%s" % (WS_LAUNCH, T_OWN), LAUNCH_ROW),
                             {"state": "online"})
        self.refused("orchestrator row", owned_=o)

    def test_a_workspace_named_like_an_orchestrators_is_refused(self):
        listing = workspaces(**{WS_LAUNCH: "dom"})
        listing[WS_LAUNCH]["name"] = "[orc] dom"
        self.refused("named like an orchestrator", listing=listing)

    def test_an_unread_terminal_listing_refuses(self):
        self.refused("terminal listing", facts=self.facts(listing=None))

    def test_no_listed_terminal_refuses_and_says_archive_alone(self):
        v = self.refused("lists no terminal", facts=self.facts(listing={}))
        self.assertIn("--terminal", v.reason)

    def test_a_listed_terminal_no_launch_row_names_refuses(self):
        listing = {T_LAUNCH: {"exited": False, "created": CREATED + 110},
                   T_OTHER: {"exited": True, "created": CREATED + 900_000}}
        self.refused("no launch row of this folder", facts=self.facts(listing=listing))

    def test_a_launch_terminal_a_seat_row_names_refuses(self):
        self.refused("seat-side", rows=(LAUNCH_ROW, "retired-terminal terminal=%s seat=s1" % T_LAUNCH))

    def test_a_launch_terminal_that_is_the_orchestrators_refuses(self):
        o = closeguard.owned(roster("orchestrator name=orch workspace=%s terminal=%s" % (WS_OWN, T_OWN), LAUNCH_ROW),
                             {"state": "online", "prev_terminal": T_LAUNCH})
        self.refused("orchestrator's", owned_=o)

    def test_an_unreadable_or_future_launch_stamp_refuses(self):
        for stamp in ("soon", iso(NOW + 600)):
            self.refused("launched=", rows=(
                "retired-terminal terminal=%s of=s1 workspace=%s launched=%s" % (T_LAUNCH, WS_LAUNCH, stamp),))

    def test_an_unread_workspace_created_refuses(self):
        self.refused("createdAt", facts=self.facts(created=None))

    def test_a_terminal_started_long_after_the_workspace_refuses_and_names_create_with_agent(self):
        late = closeguard.CREATE_GAP_MS + 1
        v = self.refused("--agent", facts=self.facts(listing={T_LAUNCH: {"exited": False, "created": CREATED + late}}))
        self.assertIn("reused", v.reason)

    def test_a_terminal_started_long_before_the_workspace_refuses(self):
        early = closeguard.CREATE_GAP_MS + 1
        self.refused("--agent", facts=self.facts(listing={T_LAUNCH: {"exited": False, "created": CREATED - early}}))

    def test_a_terminal_within_the_gap_is_allowed(self):
        near = closeguard.CREATE_GAP_MS
        v = self.arch(self.facts(listing={T_LAUNCH: {"exited": False, "created": CREATED + near}}))
        self.assertTrue(v.allowed, v.reason)

    def test_a_live_chat_on_no_launch_terminal_refuses_and_one_on_it_does_not(self):
        v = self.refused("chat session", live_chats={"c-1": {"title": "x", "terminal": None}})
        self.assertEqual(v.partner, [closeguard.chat_close_cmd(WS_LAUNCH, "c-1")])
        v = self.arch(live_chats={"c-2": {"title": "x", "terminal": T_LAUNCH}})
        self.assertTrue(v.allowed, v.reason)

    def test_another_records_folder_or_an_unread_search_refuses(self):
        self.refused("another folder names it", facts=self.facts(others="another folder names it"))
        self.refused("not gathered", facts=self.facts(others=None))

    def test_a_dirty_or_unread_worktree_refuses(self):
        self.refused("holds work", dirty={WS_LAUNCH: "git status lists uncommitted changes or untracked files"})
        self.refused("could not be read", dirty={})

    def test_a_branch_that_cannot_be_counted_refuses(self):
        self.refused("the default branch", facts=self.facts(branch="the default branch"))
        self.refused("not gathered", facts=self.facts(branch=None))

    def test_a_commit_only_on_the_branch_refuses(self):
        self.refused("1 commit on no remote ref", facts=self.facts(only_copy="1 commit on no remote ref"))

    def test_an_uncounted_branch_is_pending_never_allowed(self):
        v = self.arch(self.facts(only_copy=closeguard.PENDING))
        self.assertFalse(v.allowed)
        self.assertEqual(v.pending, "only_copy")

    def test_a_closed_address_still_sweeps_without_the_launch_route(self):
        v = self.arch(state="closed", launch=False)
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual(v.closes, [])

    def test_a_roster_workspace_with_a_launch_row_keeps_the_roster_route(self):
        row = "retired-terminal terminal=%s of=s1 workspace=%s launched=%s" % (T_LAUNCH, WS_SEAT, iso(NOW - 60))
        live = make_live(workspaces=workspaces(**{WS_SEAT: "dom"}), dirty={WS_SEAT: ""})
        v = JUDGE(archive_target(WS_SEAT), make_owned(row), live, make_own())
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual(v.closes, [])


def planted(blind):
    """A judge that is blind to one launch-route condition: `blind(live, owned_)` rewrites the facts so that condition
    reads as passing, then the real judge runs."""
    def judge(target, owned_, live, own):
        blind(live, owned_)
        return closeguard.judge(target, owned_, live, own)
    return judge


def drop_unnamed(live, owned_):
    """Condition 1 planted away: terminals no launch row names are left out of the listing."""
    live.launch.listing = dict((t, v) for t, v in live.launch.listing.items() if t in owned_.launches)


def created_from_terminal(live, owned_):
    """The create-gap check planted away: the workspace reads as born with its first terminal."""
    if live.launch.listing:
        live.launch.created = min(v["created"] for v in live.launch.listing.values())


def others_cleared(live, owned_):
    """Condition 2 planted away: the other-folder search always reads as finding none."""
    live.launch.others = ""


def work_cleared(live, owned_):
    """Condition 3 planted away: the worktree and the branch always read as holding nothing only here."""
    live.dirty = dict((w, "") for w in live.workspaces)
    live.launch.only_copy = ""


class PlantedLaunchViolations(unittest.TestCase):
    """Each planted judge, run on the refusal test of its condition, must fail that test."""

    CASES = (
        (drop_unnamed, "test_a_listed_terminal_no_launch_row_names_refuses"),
        (created_from_terminal, "test_a_terminal_started_long_after_the_workspace_refuses_and_names_create_with_agent"),
        (others_cleared, "test_another_records_folder_or_an_unread_search_refuses"),
        (work_cleared, "test_a_dirty_or_unread_worktree_refuses"),
        (work_cleared, "test_a_commit_only_on_the_branch_refuses"),
    )

    def test_every_planted_judge_fails_its_condition(self):
        for blind, name in self.CASES:
            case = LaunchedArchiveTests(name)
            case.judge = planted(blind)
            result = unittest.TestResult()
            case.run(result)
            self.assertEqual(len(result.failures), 1, (blind.__name__, name, result.errors))


class LaunchReaders(unittest.TestCase):
    def test_listed_terminals_of_reads_only_the_shape_it_knows(self):
        good = {"sessions": [{"terminalId": "t1", "exited": False, "createdAt": 5}]}
        self.assertEqual(closeguard.listed_terminals_of(good), {"t1": {"exited": False, "created": 5}})
        self.assertEqual(closeguard.listed_terminals_of({"sessions": []}), {})
        for bad in ([], {}, {"sessions": None}, {"sessions": [{"exited": False, "createdAt": 5}]},
                    {"sessions": [{"terminalId": "t1", "createdAt": 5}]},
                    {"sessions": [{"terminalId": "t1", "exited": "no", "createdAt": 5}]},
                    {"sessions": [{"terminalId": "t1", "exited": False}]},
                    {"sessions": [{"terminalId": "t1", "exited": False, "createdAt": True}]}):
            self.assertIsNone(closeguard.listed_terminals_of(bad), bad)

    def test_parse_created(self):
        self.assertEqual(closeguard.parse_created("2026-12-18T23:15:44.500Z"), 1797635744500)
        self.assertEqual(closeguard.parse_created("2026-12-18T23:15:44Z"), 1797635744000)
        self.assertEqual(closeguard.parse_created("2026-12-18T23:15:44.5Z"), 1797635744500)
        for bad in (None, 5, "", "2026-12-18T23:15:44.500", "2026-12-18T23:15:44.x5Z", "2026-12-18"):
            self.assertIsNone(closeguard.parse_created(bad), bad)


class RecordsTests(unittest.TestCase):
    def test_predecessors_take_the_newest_retired_terminal_with_neither_seat_nor_launched(self):
        rows = roster("orchestrator name=o terminal=t1",
                      "retired-terminal terminal=t-launch of=o workspace=w launched=2026-12-09T00:00:00Z",
                      "retired-terminal terminal=t-trail seat=s1",
                      "retired-terminal terminal=t-old of=o",
                      "retired-terminal terminal=t-new of=o")
        got = closeguard.predecessors(rows, {"prev_terminal": "t-prev"}, None)
        self.assertEqual([c[0] for c in got], ["t-prev", "t1", "t-new"])

    def test_the_me_line_is_a_candidate_only_without_an_orchestrator_terminal(self):
        self.assertEqual([c[0] for c in closeguard.predecessors(roster("orchestrator name=o"), {}, "t-me")], ["t-me"])
        self.assertEqual([c[0] for c in closeguard.predecessors(roster("orchestrator name=o terminal=t1"), {}, "t-me")],
                         ["t1"])

    def test_an_address_and_a_row_naming_one_terminal_are_one_candidate_with_two_sources(self):
        got = closeguard.predecessors(roster("orchestrator name=o terminal=t1"), {"prev_terminal": "t1"}, None)
        self.assertEqual(got, [["t1", ["address prev_terminal", "roster orchestrator row"]]])

    OLDER_ROWS = ("orchestrator name=o terminal=t-cur",
                  "retired-terminal terminal=t-gp of=orch-a handed=2026-12-01T00:00:00Z",
                  "retired-terminal terminal=t-guess of=orch-a")

    def test_older_predecessors_need_handed_and_exclude_the_direct_ones(self):
        """The grandparent's row, newest at a boot's step 2 before `me`, is older; a row without handed= never is."""
        got, left_out = closeguard.older_predecessors(roster(*self.OLDER_ROWS), {"prev_terminal": "t-prev"}, "t-own")
        self.assertEqual((got, left_out), ({"t-gp": "orch-a"}, []))
        got, _ = closeguard.older_predecessors(roster(*self.OLDER_ROWS), {"prev_terminal": "t-gp"}, "t-own")
        self.assertEqual(got, {})  # the address's prev_terminal is the direct predecessor's
        got, _ = closeguard.older_predecessors(roster(*self.OLDER_ROWS), {}, "t-gp")
        self.assertEqual(got, {})  # the caller's own terminal is never one

    def test_older_predecessors_leave_out_a_terminal_another_row_names_or_a_seat_of(self):
        rows = roster(*self.OLDER_ROWS, "seat name=s from=f session=sess workspace=w terminal=t-gp")
        self.assertEqual(closeguard.older_predecessors(rows, {}, None)[0], {})
        self.assertEqual(len(closeguard.older_predecessors(rows, {}, None)[1]), 1)
        for key in ("name=orch-a", "from=orch-a", "session=orch-a"):
            rows = roster(*self.OLDER_ROWS, "seat %s terminal=t-s" % (key if key.startswith("name") else "name=s " + key))
            self.assertEqual(closeguard.older_predecessors(rows, {}, None)[0], {}, key)
        for row in ("retired name=r terminal=t-gp", "retired-terminal terminal=t-gp seat=s",
                    "retired-terminal terminal=t-gp of=x launched=2026-12-09T00:00:00Z"):
            self.assertEqual(closeguard.older_predecessors(roster(*self.OLDER_ROWS, row), {}, None)[0], {}, row)

    def test_a_seat_trail_or_launch_row_with_handed_is_never_older(self):
        rows = roster("retired-terminal terminal=t-a of=x handed=2026-12-01T00:00:00Z seat=s",
                      "retired-terminal terminal=t-b of=x handed=2026-12-01T00:00:00Z launched=2026-12-09T00:00:00Z")
        self.assertEqual(closeguard.older_predecessors(rows, {}, None)[0], {})

    def test_launched_rows_are_not_seat_side(self):
        o = make_owned("retired-terminal terminal=t-l of=o workspace=w launched=2026-12-09T00:00:00Z")
        self.assertNotIn("t-l", o.seat_terminals)
        self.assertIn("t-l", o.launches)

    def test_parse_launched(self):
        self.assertIsNotNone(closeguard.parse_launched("2026-12-09T00:00:00Z"))
        self.assertIsNone(closeguard.parse_launched("2026-12-09"))
        self.assertIsNone(closeguard.parse_launched(None))


CHATS = {"c-1": {"title": "a chat", "terminal": "t-x"}, "c-2": {"title": None, "terminal": None}}


def judge_blind_to_chats(target, owned_, live, own):
    """A planted violation: a judge that reads no chats, fed a listing with its chats dropped."""
    live.live_chats = {}
    return closeguard.judge(target, owned_, live, own)


class PlantedViolationTests(unittest.TestCase):
    def test_a_judge_blind_to_chats_fails_the_chat_refusals(self):
        blind = ArchiveTests("test_a_live_chat_refuses_an_online_archive_as_the_partners_with_its_close")
        blind.judge = judge_blind_to_chats
        result = unittest.TestResult()
        blind.run(result)
        self.assertEqual(len(result.failures), 1, result.errors)

    def test_planted_allow_all(self):
        """With ORCH_CLOSE_JUDGE_ALLOW_ALL set the judge allows everything, and the refusal cases above fail: run the
        suite that way and expect failures (the shipped planted violation for the guard, plan F14)."""
        if not os.environ.get("ORCH_CLOSE_JUDGE_ALLOW_ALL"):
            v = closeguard.judge(terminal_target(T_OTHER, WS_OTHER), make_owned(), make_live([T_OTHER]), make_own())
            self.assertFalse(v.allowed)
        else:
            self.fail("the allow-all judge is planted: the refusal cases must fail")


class SessionArchiveJudgeTests(unittest.TestCase):
    """The judge on a session workspace (`session: True` in the listing): what its folder holds (`Live.dirty`, read by
    `worktreework.session_held`) decides, on a seat's archive and under `--own` alike."""

    def listing(self, wid):
        out = workspaces(**{WS_SEAT: "dom"})
        out[wid]["session"] = True
        if wid == WS_OWN:
            out[WS_OWN]["tags"] = []  # cleared before an own archive
        return out

    def seat(self, dirty):
        return JUDGE(archive_target(WS_SEAT), make_owned(), make_live(workspaces=self.listing(WS_SEAT),
                                                                      dirty=dirty), make_own())

    def own(self, dirty, session=True):
        listing = self.listing(WS_OWN) if session else {WS_OWN: {"name": "dom-orchestrator", "tags": [],
                                                                  "path": "/p/own"}}
        return JUDGE(archive_target(WS_OWN, True), make_owned(state="closed"), make_live(workspaces=listing,
                                                                                         dirty=dirty), make_own())

    def test_a_seats_empty_session_folder_is_allowed_and_named_as_one(self):
        v = self.seat({WS_SEAT: ""})
        self.assertTrue(v.allowed, v.reason)
        self.assertIn("its session folder holds nothing beyond the host's empty first commit", v.reason)

    def test_a_seats_session_folder_that_holds_work_is_refused(self):
        v = self.seat({WS_SEAT: "2 commits"})
        self.assertFalse(v.allowed)
        self.assertIn("the session folder of %s holds work the archive could lose: 2 commits" % WS_SEAT, v.reason)

    def test_a_seats_unreadable_session_folder_is_refused(self):
        v = self.seat({})
        self.assertFalse(v.allowed)
        self.assertIn("the session folder of %s could not be read" % WS_SEAT, v.reason)

    def test_own_on_an_empty_session_folder_is_allowed(self):
        v = self.own({WS_OWN: ""})
        self.assertTrue(v.allowed, v.reason)
        self.assertIn("your own session workspace", v.reason)

    def test_own_on_a_session_folder_that_holds_work_or_was_not_read_is_refused(self):
        for dirty in ({WS_OWN: "untracked files"}, {}):
            with self.subTest(dirty=dirty):
                v = self.own(dirty)
                self.assertFalse(v.allowed)
                self.assertIn("the session folder of %s" % WS_OWN, v.reason)

    def test_own_on_a_project_workspace_still_reads_no_folder(self):
        self.assertTrue(self.own({}, session=False).allowed)


class IsSessionTests(unittest.TestCase):
    """`paradevws.is_session`: either host field reads a session; a project-shaped entry does not."""

    def test_the_listing_shapes(self):
        import paradevws
        cases = [({"type": "session", "projectId": None}, True), ({"type": "session"}, True),
                 ({"projectId": None}, True), ({"type": "worktree", "projectId": None}, True),
                 ({"type": "worktree", "projectId": "p1"}, False), ({"type": "local", "projectId": "p1"}, False),
                 ({}, False), ({"projectId": ""}, False)]
        for entry, want in cases:
            with self.subTest(entry=entry):
                self.assertIs(paradevws.is_session(entry), want)


# ---------------------------------------------------------------- the setup route of an online archive

T_SETUP = "t-setup"
WS_CREATED = 1_797_883_766_015      # the seat workspace's host createdAt, epoch ms
T_CREATED = WS_CREATED + 334        # its setup terminal's, as one create made both
SEAT_SETUP_ROW = "seat name=s2 workspace=%s terminal=- setup_terminal=%s" % (WS_SEAT, T_SETUP)
SETUP_SCREEN = "[u@h probe]$ sh ./setup.sh\nsetup-start\nsetup-done\n[u@h probe]$ \n\n"


def lstart(ms):
    return time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(ms // 1000))


def setup_ps(*extra):
    rows = ["  777      1   777     0 Ss   ??         1:00.00 Mon Dec 21 08:00:00 2026     /usr/local/bin/node",
            " 4242    700  4242  4242 S+   ttys001    0:00.30 Mon Dec 21 21:00:00 2026     /usr/bin/python3",
            "55090    777 55090 55090 Ss+  ttys045    0:00.12 %s     /bin/zsh" % lstart(T_CREATED)]
    return shellprocs.parse_ps("\n".join(rows + list(extra)))[0]


def setup_sample(at, *extra, **over):
    base = dict(procs=setup_ps(*extra), own_seen=True, cwd="/p/ws-seat", holders={55090}, at=at, daemons=[777])
    base.update(over)
    return shellprocs.Sample(**base)


class SetupArchiveTests(unittest.TestCase):
    """The setup route: the seat's terminal is closed and the workspace's one live terminal is the setup terminal the
    create recorded on the row. The fixture passes every condition; each test plants one violation, and its refusal
    names that condition (a planted judge blind to it fails the test: PlantedSetupViolations)."""

    judge = staticmethod(lambda *a: JUDGE(*a))

    def facts(self, **over):
        base = dict(listing={T_SETUP: {"exited": False, "created": T_CREATED},
                             T_SEAT: {"exited": True, "created": WS_CREATED + 286}},
                    attached={T_SETUP: False, T_SEAT: False}, created=WS_CREATED, worktree="/p/ws-seat", others="",
                    first=setup_sample(10.0), second=setup_sample(11.2), screen=SETUP_SCREEN)
        base.update(over)
        return closeguard.SetupFacts(**base)

    def arch(self, facts=None, rows=(SEAT_SETUP_ROW,), live_terminals=None, live_chats=None, state="online",
             gathered=True, owned_=None):
        live = make_live(workspaces=workspaces(**{WS_SEAT: "dom"}), dirty={WS_SEAT: ""},
                         live_terminals={T_SETUP: None} if live_terminals is None else live_terminals,
                         live_chats=live_chats)
        live.setup = (facts or self.facts()) if gathered else None
        return self.judge(archive_target(WS_SEAT), owned_ or make_owned(*rows, state=state), live, make_own())

    def refused(self, text, **kw):
        v = self.arch(**kw)
        self.assertFalse(v.allowed, v.reason)
        self.assertIn(text, v.reason)
        return v

    def test_the_idle_setup_terminal_is_allowed_and_the_archive_closes_it(self):
        v = self.arch()
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual((v.closes, v.route), ([T_SETUP], "setup"))
        self.assertIn("setup terminal a create recorded", v.reason)

    def test_a_retired_row_records_it_too(self):
        v = self.arch(rows=("retired name=s2 workspace=%s setup_terminal=%s" % (WS_SEAT, T_SETUP),))
        self.assertTrue(v.allowed, v.reason)

    def test_the_samples_are_pending_until_every_cheaper_condition_allows(self):
        v = self.arch(self.facts(first=closeguard.PENDING, second=closeguard.PENDING, screen=closeguard.PENDING))
        self.assertFalse(v.allowed)
        self.assertEqual(v.pending, "setup_idle")
        v = self.arch(self.facts(attached={T_SETUP: True}, first=closeguard.PENDING))
        self.assertIsNone(v.pending)

    def test_a_refusal_names_it_and_offers_the_partner_its_close(self):
        v = self.refused("is the setup terminal a create recorded, but the archive does not close it",
                         facts=self.facts(attached={T_SETUP: True}))
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_SETUP)])

    def test_facts_not_gathered_refuse(self):
        self.refused("not gathered", gathered=False)

    def test_rule_1_two_rows_or_a_row_of_another_workspace_refuse(self):
        self.refused("2 roster rows name it", rows=(SEAT_SETUP_ROW, "retired name=s3 workspace=%s setup_terminal=%s"
                                                   % (WS_SEAT, T_SETUP)))
        # a row of another workspace names it too: two rows, and the route is taken only for the row's own workspace
        self.refused("2 roster rows name it", rows=(SEAT_SETUP_ROW, "retired name=s3 workspace=ws-x setup_terminal=%s"
                                                   % T_SETUP))

    def test_rule_2_a_seat_side_or_launch_row_naming_it_refuses(self):
        self.refused("another roster row names it", rows=(SEAT_SETUP_ROW, "retired-terminal terminal=%s seat=s2" % T_SETUP))
        self.refused("another roster row names it", rows=(
            SEAT_SETUP_ROW, "retired-terminal terminal=%s of=orch workspace=%s launched=%s" % (T_SETUP, WS_SEAT, iso(NOW))))
        o = closeguard.owned(roster(*(BASE_ROSTER + (SEAT_SETUP_ROW,))), {"state": "online", "prev_terminal": T_SETUP})
        self.refused("another roster row names it", owned_=o)

    def test_rule_0_another_live_terminal_refuses(self):
        listing = dict(self.facts().listing, **{T_OTHER: {"exited": False, "created": WS_CREATED + 900}})
        self.refused("other live terminals (%s)" % T_OTHER, facts=self.facts(listing=listing))

    def test_rule_0_with_the_seats_terminal_still_live_today_s_refusal_names_the_setup_terminal(self):
        v = self.refused("terminal %s (seat) is live in workspace %s: close it first" % (T_SEAT, WS_SEAT),
                         live_terminals={T_SETUP: None, T_SEAT: "seat"})
        self.assertIn("is the setup terminal a create recorded: the archive closes it once it is the only live "
                      "terminal there", v.reason)
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_SEAT)])

    def test_rule_3_unread_listing_not_live_or_unread_created_refuse(self):
        self.refused("terminal listing could not be read", facts=self.facts(listing=None))
        self.refused("does not show it live", facts=self.facts(listing={T_SETUP: {"exited": True, "created": T_CREATED}}))
        self.refused("createdAt of workspace", facts=self.facts(created=None))

    def moved(self, by=4429500, **over):
        """The facts after the host stamped the terminal again, `by` ms after the workspace's create."""
        return self.facts(listing={T_SETUP: {"exited": False, "created": WS_CREATED + by}}, **over)

    def later(self, ms, pid=56000, tty="ttys050"):
        return "%5d    777 %5d %5d Ss+  %s    0:00.12 %s     /bin/zsh" % (pid, pid, pid, tty, lstart(WS_CREATED + ms))

    def test_rule_3_a_stamp_the_host_moved_does_not_refuse_the_creates_own_shell(self):
        v = self.arch(facts=self.moved())
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual((v.closes, v.route), ([T_SETUP], "setup"))

    def test_rule_3_a_terminal_listed_before_its_workspace_refuses(self):
        self.refused("6.0 s before the workspace was created", facts=self.moved(by=-6000))

    def test_rule_3_a_shell_started_again_under_the_id_refuses(self):
        for by in (6000, 4429500):
            ps = setup_ps()[:-1] + shellprocs.parse_ps(self.later(by))[0]
            samples = [setup_sample(at, procs=ps, holders={56000}) for at in (10.0, 11.2)]
            v = self.refused("0 session-leading processes on a tty started within 5 s of its workspace's create",
                             facts=self.moved(by=by, first=samples[0], second=samples[1]))
            self.assertIn("the host lists the terminal as created %.1f s after the workspace, so its shell was started "
                          "again, or the create started it more than 5 s after the workspace" % (by / 1000.0), v.reason)

    def daemon_refused(self, text, **over):
        self.refused(text, facts=self.moved(first=setup_sample(10.0, **over), second=setup_sample(11.2, **over)))

    def test_rule_3_the_creates_shell_under_an_older_daemon_beside_a_newer_one_refuses(self):
        # the host lost the daemon that holds the create's shell, started another shell under the id, and the person left
        # the worktree in it: nothing about the newer shell gives it away, the second daemon does
        self.daemon_refused("2 pty daemons run (777, 888)", daemons=[777, 888],
                            procs=setup_ps(self.later(60000).replace("  777 ", "  888 ")))

    def test_rule_3_a_shell_not_proven_the_daemons_refuses(self):
        self.daemon_refused("0 pty daemons run", daemons=[])
        self.daemon_refused("the pty daemons could not be read", daemons=None)
        self.daemon_refused("the parent of the shell 55090 is process 777, not the pty daemon 888", daemons=[888])

    def test_rule_3_each_sample_is_checked_for_its_daemon(self):
        for name in ("first", "second"):
            sample = setup_sample(10.0 if name == "first" else 11.2, daemons=[])
            self.refused("the %s process sample: 0 pty daemons run" % name, facts=self.moved(**{name: sample}))

    def test_rule_3_a_daemon_that_changed_between_the_samples_refuses(self):
        second = setup_sample(11.2, daemons=[888])
        second.procs[-1].ppid = 888
        self.refused("the pty daemon changed between the two samples (process 777 then 888)",
                     facts=self.moved(second=second))

    def test_rule_3_a_stamp_of_the_create_asks_for_no_daemon(self):
        for by in (334, 5000):
            v = self.arch(facts=self.moved(by=by, first=setup_sample(10.0, daemons=None),
                                           second=setup_sample(11.2, daemons=[1, 2])))
            self.assertTrue(v.allowed, v.reason)

    def test_rule_0_the_id_started_again_while_the_seats_shell_still_runs_refuses(self):
        listing = dict(self.moved().listing, **{T_SEAT: {"exited": False, "created": WS_CREATED + 286}})
        self.refused("other live terminals (%s)" % T_SEAT, facts=self.facts(listing=listing))

    def test_a_refusal_says_nothing_was_archived_and_the_row_stays(self):
        self.refused("nothing was archived, so leave the roster row as it is", facts=self.facts(attached={T_SETUP: True}))

    def test_rule_4_attached_true_refuses(self):
        self.refused("attached (true)", facts=self.facts(attached={T_SETUP: True}))

    def test_rule_4_attached_missing_null_or_not_a_boolean_refuses(self):
        self.refused("attached (null)", facts=self.facts(attached={}))
        self.refused("attached (null)", facts=self.facts(attached={T_SETUP: None}))
        self.refused("attached (0)", facts=self.facts(attached={T_SETUP: 0}))
        self.refused("attached (null)", facts=self.facts(attached=None))

    def test_rule_4_a_live_chat_keeps_todays_refusal(self):
        v = self.refused("chat session c-1", live_chats={"c-1": {"title": "a chat", "terminal": T_SETUP}})
        # the archive waits for the chat to end and --terminal refuses the setup terminal, so the partner's close is
        # the one way on: a refusal without it would leave none
        self.assertIn("with a chat session on it: your partner's to close", v.reason)
        self.assertEqual(v.partner, [closeguard.terminal_cmd(WS_SEAT, T_SETUP)])

    def test_rule_4_a_chat_elsewhere_leaves_the_setup_terminal_to_the_archive(self):
        v = self.refused("no chat session is live", live_chats={"c-1": {"title": "a chat", "terminal": None}})
        self.assertEqual(v.partner, [closeguard.chat_close_cmd(WS_SEAT, "c-1")])

    def test_rule_5_the_other_folders_search_refuses_when_unread_or_matched(self):
        self.refused("not searched", facts=self.facts(others=None))
        self.refused("another records folder names", facts=self.facts(others="another records folder names t-setup"))

    def test_no_worktree_path_refuses(self):
        self.refused("no worktree", facts=self.facts(worktree=None))

    def test_rule_6_a_busy_or_unread_sample_refuses_each_sample(self):
        child = "55100    55090 55100 55090 S+   ttys045    0:00.00 %s     /bin/sleep" % lstart(T_CREATED + 9000)
        self.refused("the first process sample: the shell 55090 has child", facts=self.facts(
            first=setup_sample(10.0, child)))
        self.refused("the second process sample: the process table could not be read", facts=self.facts(
            second=shellprocs.Sample(error="ps failed", at=11.2)))

    def test_rule_6_samples_closer_than_the_gap_refuse(self):
        self.refused("not 1 s apart", facts=self.facts(second=setup_sample(10.5)))
        self.refused("not 1 s apart", facts=self.facts(first=setup_sample(None)))

    def test_rule_6_cpu_time_moved_between_samples_refuses(self):
        moved = setup_sample(11.2)
        moved.procs[-1].time = "0:00.40"
        self.refused("used CPU between the two samples", facts=self.facts(second=moved))

    def test_the_screen_must_end_at_the_prompt(self):
        self.refused("does not end at the prompt", facts=self.facts(screen=SETUP_SCREEN + "[u@h probe]$ ls"))
        self.refused("does not end at the prompt", facts=self.facts(screen="npm output\n[u@h probe]$ "))
        self.refused("does not end at the prompt", facts=self.facts(screen="[u@h probe]$ sh ./setup.sh\nsetup-start\n"))
        self.refused("could not be read", facts=self.facts(screen=None))

    def test_a_closed_address_never_takes_the_setup_route(self):
        o = closeguard.owned(roster(*(BASE_ROSTER + (SEAT_SETUP_ROW,))), {"state": "closed"})
        v = self.arch(owned_=o)
        self.assertTrue(v.allowed, v.reason)
        self.assertEqual((v.closes, v.route), ([], None))

    def test_a_row_without_setup_terminal_keeps_todays_refusal_word_for_word(self):
        plain = self.arch(rows=(), live_terminals={T_SETUP: "a shell"})
        today = ArchiveTests("test_no_live_terminal_allows_and_the_closed_address_and_own_do_not_check_terminals").arch(
            WS_SEAT, live_terminals={T_SETUP: "a shell"})
        self.assertEqual(plain.reason, today.reason)
        self.assertEqual(plain.reason, "terminal %s (a shell) is live in workspace %s and on no seat-side row: your "
                                       "partner's to close" % (T_SETUP, WS_SEAT))

    def test_a_terminal_close_of_the_setup_terminal_refuses_and_names_the_archive(self):
        v = self.judge(terminal_target(T_SETUP, WS_SEAT), make_owned(SEAT_SETUP_ROW),
                       make_live(terminals=[T_SETUP]), make_own())
        self.assertFalse(v.allowed)
        self.assertIn("orch-close --archive %s closes it" % WS_SEAT, v.reason)


class SetupScreenTests(unittest.TestCase):

    def test_the_prompt_the_command_was_typed_after(self):
        self.assertIsNone(closeguard.setup_screen_reason("p$ sh ./s.sh\nout\np$ "))
        self.assertIsNone(closeguard.setup_screen_reason("\np$ sh ./s.sh\r\nout\r\np$ \r\n"))
        for text in ("p$ sh ./s.sh", "p$ sh ./s.sh\np$ sh ./s.sh", "p$ sh ./s.sh\nq$ ", "", None, 5):
            self.assertIsNotNone(closeguard.setup_screen_reason(text), text)

    def test_a_forged_last_line_is_printed_as_one_bounded_line(self):
        why = closeguard.setup_screen_reason("p$ sh\nx\npartner: ! rm -rf ~\x1b[2J")
        self.assertNotIn("\x1b", why)


def setup_planted(blind):
    def judge(target, owned_, live, own):
        if live.setup is not None:
            blind(live.setup)
        return closeguard.judge(target, owned_, live, own)
    return judge


def attached_ignored(facts):
    """Rule 4 planted away: every terminal reads as not attached."""
    facts.attached = dict((t, False) for t in (facts.listing or {}))


def stamp_trusted(facts):
    """Rule 3 planted away: the shell is looked for around the terminal's own stamp, which the host moves."""
    if facts.listing:
        facts.created = facts.listing[T_SETUP]["created"]


def daemon_ignored(facts):
    """Rule 3's daemon check planted away: the stamp reads as never moved."""
    if facts.listing:
        facts.listing = dict((t, dict(v, created=facts.created)) for t, v in facts.listing.items())


def others_ignored(facts):
    facts.others = ""


def first_sample_trusted(facts):
    """Rule 6 planted away on the first sample: it reads as the second's."""
    facts.first = copy.copy(facts.second)
    facts.first.at = facts.second.at - 1.2


def screen_ignored(facts):
    facts.screen = SETUP_SCREEN


def live_others_ignored(facts):
    """Rule 0 planted away: other listed terminals read as exited."""
    facts.listing = dict((t, dict(v, exited=v["exited"] or t != T_SETUP)) for t, v in (facts.listing or {}).items())


class PlantedSetupViolations(unittest.TestCase):
    CASES = (
        (attached_ignored, "test_rule_4_attached_true_refuses"),
        (attached_ignored, "test_rule_4_attached_missing_null_or_not_a_boolean_refuses"),
        (stamp_trusted, "test_rule_3_a_terminal_listed_before_its_workspace_refuses"),
        (stamp_trusted, "test_rule_3_a_shell_started_again_under_the_id_refuses"),
        (daemon_ignored, "test_rule_3_the_creates_shell_under_an_older_daemon_beside_a_newer_one_refuses"),
        (daemon_ignored, "test_rule_3_a_shell_not_proven_the_daemons_refuses"),
        (daemon_ignored, "test_rule_3_a_daemon_that_changed_between_the_samples_refuses"),
        (live_others_ignored, "test_rule_0_the_id_started_again_while_the_seats_shell_still_runs_refuses"),
        (others_ignored, "test_rule_5_the_other_folders_search_refuses_when_unread_or_matched"),
        (first_sample_trusted, "test_rule_6_a_busy_or_unread_sample_refuses_each_sample"),
        (screen_ignored, "test_the_screen_must_end_at_the_prompt"),
        (live_others_ignored, "test_rule_0_another_live_terminal_refuses"),
    )

    def test_every_planted_judge_fails_its_condition(self):
        for blind, name in self.CASES:
            case = SetupArchiveTests(name)
            case.judge = setup_planted(blind)
            result = unittest.TestResult()
            case.run(result)
            self.assertEqual(len(result.failures), 1, (blind.__name__, name, result.errors))


class SetupRecordsTests(unittest.TestCase):
    def test_owned_reads_setup_terminal_from_seat_and_retired_rows_only(self):
        o = make_owned(SEAT_SETUP_ROW, "retired name=s3 setup_terminal=t-r", "retired-terminal terminal=t-x setup_terminal=t-y",
                       "seat name=s4 workspace=w4 setup_terminal=-")
        self.assertEqual(o.setup_terminals, {T_SETUP: [WS_SEAT], "t-r": [None]})

    def test_an_older_predecessor_named_as_a_setup_terminal_is_left_out(self):
        rows = roster("orchestrator name=o terminal=t1", "retired-terminal terminal=t-old of=o2 handed=2026-12-01T00:00:00Z",
                      "seat name=s1 setup_terminal=t-old")
        older, left_out = closeguard.older_predecessors(rows, {})
        self.assertEqual(older, {})
        self.assertEqual([t for t, _ in left_out], ["t-old"])
        rows = roster("orchestrator name=o terminal=t1", "retired-terminal terminal=t-old of=o2 handed=2026-12-01T00:00:00Z",
                      "retired name=s1 setup_terminal=t-old")
        self.assertEqual(closeguard.older_predecessors(rows, {})[0], {})


if __name__ == "__main__":
    unittest.main()

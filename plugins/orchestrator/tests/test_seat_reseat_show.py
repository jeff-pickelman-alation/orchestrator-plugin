"""`seatreseat.show` after a `panes new-tab` that reports no pane layout: it opens the workspace once, then lists the
panes and retries new-tab at most OPEN_TRIES times, waiting OPEN_WAIT between tries, and stops with the follow-up code
when the layout never appears or the open fails. `time.sleep` and every superset call are replaced, so the bound
costs no wall time."""
import os
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))
sys.dont_write_bytecode = True
import paradevws
import seatreseat

WS = "ws-1"
SUCC = "term-succ"
NO_LAYOUT = "superset panes new-tab failed: This workspace has no pane layout in the desktop app yet."
EMPTY = {"tabs": [], "sidebar": {"tabs": []}}
ONE = {"tabs": [{"id": "t", "panes": [{"id": "pane-9", "kind": "terminal", "terminalId": SUCC}]}],
       "sidebar": {"tabs": []}}
TWO = {"tabs": [{"id": "t", "panes": [{"id": "pane-app", "kind": "terminal", "terminalId": SUCC},
                                     {"id": "pane-9", "kind": "terminal", "terminalId": SUCC}]}],
       "sidebar": {"tabs": []}}
APP_ONLY = {"tabs": [{"id": "t", "panes": [{"id": "pane-app", "kind": "terminal", "terminalId": SUCC}]}],
            "sidebar": {"tabs": []}}
SHOWN = {"tabs": [{"id": "t", "panes": [{"id": "pane-1", "kind": "terminal", "terminalId": SUCC}]}],
         "sidebar": {"tabs": []}}


class FakeCtx:
    """Just what `show` reads: the workspace, the successor and `call` (the open and the focus)."""

    def __init__(self, open_exit=0, focus_exit=0):
        self.workspace, self.successor, self.calls, self.open_exit = WS, SUCC, [], open_exit
        self.focus_exit = focus_exit
        self.timeouts = []

    def call(self, cmd, timeout=None, failed=None):
        self.calls.append(cmd)
        self.timeouts.append(timeout)
        code = {"open": self.open_exit, "focus": self.focus_exit}.get(cmd[2], 0)
        return types.SimpleNamespace(returncode=code, stderr="open refused" if code else "", stdout="")


def new_tab_results(*results):
    """A json_of stand-in for new-tab: each call returns the next result, or raises it when it is an exception."""
    queue = list(results)

    def json_of(cmd, what, **kwargs):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    json_of.left = queue
    return json_of


def stop(message):
    return seatreseat.Stop(1, message)


def next_listing(listed, timeout):
    """A panes_listing stand-in: each call returns the next listing, or raises it when it is an exception."""
    next_listing.timeouts.append(timeout)
    item = listed.pop(0)
    if isinstance(item, Exception):
        raise item
    return item


next_listing.timeouts = []


class ShowAfterNoLayout(unittest.TestCase):
    def run_show(self, ctx, json_of, listings):
        listed = list(listings)
        with mock.patch.object(seatreseat.paradevws, "json_of", json_of), \
                mock.patch.object(seatreseat.paradevws, "panes_listing", lambda ws, timeout=60: next_listing(listed, timeout)), \
                mock.patch.object(seatreseat.time, "sleep") as sleep, \
                mock.patch.object(seatreseat, "verdict") as verdict:
            self.said = verdict
            return seatreseat.show(ctx, EMPTY), sleep

    def test_a_pane_the_open_made_is_focused_without_a_second_new_tab(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT))
        (hand, pane), sleep = self.run_show(ctx, json_of, [SHOWN])
        self.assertEqual((hand, pane), (None, "pane-1"))
        self.assertEqual([c[1:3] for c in ctx.calls], [["workspaces", "open"], ["panes", "focus"]])
        sleep.assert_not_called()

    def test_new_tab_is_retried_until_the_layout_exists(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), stop(NO_LAYOUT), {"paneId": "pane-9"})
        (hand, pane), sleep = self.run_show(ctx, json_of, [EMPTY, EMPTY, ONE])
        self.assertEqual((hand, pane), (None, "pane-9"))
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual([c[1:3] for c in ctx.calls].count(["workspaces", "open"]), 1)

    def test_a_pane_the_app_adds_after_new_tab_is_focused_and_reported_not_closed(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), {"paneId": "pane-9"})
        (hand, pane), sleep = self.run_show(ctx, json_of, [EMPTY, TWO])  # the app's pane appeared after the new-tab
        self.assertEqual((hand, pane), (None, "pane-app"))  # the first pane the listing shows, not the new-tab's
        self.assertEqual([c[1:3] for c in ctx.calls], [["workspaces", "open"], ["panes", "focus"]])
        self.assertIn("pane-app", ctx.calls[-1])
        notes = [c.args[0] for c in self.said.call_args_list if c.args[0].startswith("note: 2 panes")]
        self.assertEqual(len(notes), 1)
        self.assertIn("close none", notes[0])

    def test_one_pane_after_new_tab_says_nothing(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), {"paneId": "pane-1"})
        (hand, pane), _sleep = self.run_show(ctx, json_of, [EMPTY, SHOWN])
        self.assertEqual((hand, pane), (None, "pane-1"))
        self.assertFalse([c for c in self.said.call_args_list if c.args[0].startswith("note:")])

    def test_a_new_tab_pane_the_listing_does_not_show_yet_counts_as_a_second_pane(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), {"paneId": "pane-9"})
        (hand, pane), _sleep = self.run_show(ctx, json_of, [EMPTY, APP_ONLY])  # pane-9 made, only the app's listed
        self.assertEqual((hand, pane), (None, "pane-app"))  # focus and exit stay as they were; nothing is closed
        self.assertEqual([c[1:3] for c in ctx.calls], [["workspaces", "open"], ["panes", "focus"]])
        notes = [c.args[0] for c in self.said.call_args_list if c.args[0].startswith("note: 2 panes")]
        self.assertEqual(len(notes), 1)

    def test_a_failed_list_right_after_the_open_is_another_try(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), {"paneId": "pane-9"})
        listings = [stop("superset panes list failed: app not ready"), EMPTY, ONE]
        (hand, pane), sleep = self.run_show(ctx, json_of, listings)
        self.assertEqual((hand, pane), (None, "pane-9"))
        self.assertEqual(sleep.call_count, 1)

    def test_a_new_tab_failure_other_than_no_layout_is_not_repeated(self):
        # a new-tab that failed (or timed out) may still have made its pane: a second one would double it. With no
        # pane showing after it, the run stops and the hand message sends the person to look before any new-tab.
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), stop("superset panes new-tab timed out"))
        (hand, pane), sleep = self.run_show(ctx, json_of, [EMPTY, EMPTY])
        self.assertIsNone(pane)
        self.assertIn("timed out", hand)
        self.assertIn("focus one that shows %s; run `panes new-tab` only if none does" % SUCC, hand)
        self.assertNotIn("retry `panes new-tab`", hand)
        self.assertEqual(json_of.left, [])  # the first try and one after the open, no more
        sleep.assert_not_called()

    def test_a_new_tab_that_timed_out_but_made_its_pane_is_focused(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), stop("superset panes new-tab timed out"))
        (hand, pane), sleep = self.run_show(ctx, json_of, [EMPTY, ONE])  # the list after the failure shows the pane
        self.assertEqual((hand, pane), (None, "pane-9"))
        self.assertEqual([c[1:3] for c in ctx.calls], [["workspaces", "open"], ["panes", "focus"]])
        self.assertEqual(json_of.left, [])

    def test_a_failed_list_after_a_failed_new_tab_still_stops_with_the_failure(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), stop("superset panes new-tab timed out"))
        (hand, pane), _sleep = self.run_show(ctx, json_of, [EMPTY, stop("superset panes list failed: app busy")])
        self.assertIsNone(pane)
        self.assertIn("timed out", hand)  # the new-tab's failure, not the list's

    def test_the_last_try_failing_with_no_layout_lists_once_more_before_stopping(self):
        ctx = FakeCtx()
        json_of = new_tab_results(*[stop(NO_LAYOUT)] * (1 + paradevws.OPEN_TRIES))
        listings = [EMPTY] * paradevws.OPEN_TRIES + [ONE]  # the pane shows only on the list after the last failure
        (hand, pane), _sleep = self.run_show(ctx, json_of, listings)
        self.assertEqual((hand, pane), (None, "pane-9"))

    def test_a_failed_list_on_the_last_try_stops_with_the_list_failure(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT))
        listings = [stop("superset panes list failed: app starting")] * paradevws.OPEN_TRIES
        (hand, pane), sleep = self.run_show(ctx, json_of, listings)
        self.assertIsNone(pane)
        self.assertIn("app starting", hand)
        self.assertEqual(sleep.call_count, paradevws.OPEN_TRIES - 1)

    def test_a_new_tab_with_no_pane_id_and_an_empty_settle_list_says_to_look_first(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), {})
        (hand, pane), _sleep = self.run_show(ctx, json_of, [EMPTY, EMPTY])
        self.assertIsNone(pane)
        self.assertIn("returned no paneId", hand)
        self.assertIn("focus one that shows %s; run `panes new-tab` only if none does" % SUCC, hand)

    def test_a_failed_settle_list_keeps_the_new_tabs_own_pane(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop(NO_LAYOUT), {"paneId": "pane-9"})
        (hand, pane), _sleep = self.run_show(ctx, json_of, [EMPTY, stop("superset panes list failed: busy")])
        self.assertEqual((hand, pane), (None, "pane-9"))

    def test_a_focus_failure_after_the_open_says_to_focus_not_to_new_tab(self):
        ctx = FakeCtx(focus_exit=1)
        json_of = new_tab_results(stop(NO_LAYOUT))
        (hand, pane), _sleep = self.run_show(ctx, json_of, [SHOWN])
        self.assertIsNone(pane)
        self.assertIn("workspaces open` already ran", hand)
        self.assertIn("focus pane pane-1", hand)
        self.assertNotIn("retry `panes new-tab`", hand)

    def test_every_call_in_the_fallback_has_the_short_timeout(self):
        ctx = FakeCtx()
        next_listing.timeouts.clear()
        seen = []

        def json_of(cmd, what, timeout=60):
            seen.append((what, timeout))
            if len(seen) == 1:
                raise stop(NO_LAYOUT)
            return {"paneId": "pane-9"}
        self.run_show(ctx, json_of, [EMPTY, ONE])
        self.assertEqual(seen[0], ("superset panes new-tab", 60))  # the first try, before the open, keeps its own
        self.assertEqual({t for _, t in seen[1:]} | set(next_listing.timeouts), {paradevws.OPEN_CALL_TIMEOUT})
        self.assertEqual(ctx.timeouts[0], paradevws.OPEN_CALL_TIMEOUT)  # the open itself

    def test_the_allowance_sums_every_call_and_sleep_in_the_fallback(self):
        calls = 2 + 2 * paradevws.OPEN_TRIES  # the open, a list and a new-tab per try, the list after the new-tab
        self.assertEqual(paradevws.OPEN_ALLOWANCE,
                         calls * paradevws.OPEN_CALL_TIMEOUT + (paradevws.OPEN_TRIES - 1) * paradevws.OPEN_WAIT)

    def test_the_retries_stop_at_the_bound(self):
        ctx = FakeCtx()
        json_of = new_tab_results(*[stop(NO_LAYOUT)] * (1 + paradevws.OPEN_TRIES))
        (hand, pane), sleep = self.run_show(ctx, json_of, [EMPTY] * (paradevws.OPEN_TRIES + 1))  # one more list after the last failure
        self.assertIsNone(pane)
        self.assertIn("showing it failed", hand)
        self.assertIn("`workspaces open` already ran and raises the app, so do not run it again", hand)
        self.assertIn("list the panes and focus one that shows", hand)
        self.assertEqual(json_of.left, [])  # the first try plus OPEN_TRIES retries, no more
        self.assertEqual(sleep.call_count, paradevws.OPEN_TRIES - 1)
        self.assertEqual([c[1:3] for c in ctx.calls].count(["workspaces", "open"]), 1)

    def test_an_open_that_fails_is_not_retried(self):
        ctx = FakeCtx(open_exit=1)
        json_of = new_tab_results(stop(NO_LAYOUT))
        (hand, pane), sleep = self.run_show(ctx, json_of, [])
        self.assertIsNone(pane)
        self.assertIn("workspaces open failed", hand)
        self.assertNotIn("already ran", hand)
        self.assertNotIn("may still have been delivered", hand)
        sleep.assert_not_called()

    def test_an_open_that_times_out_says_the_link_may_have_been_delivered(self):
        ctx = FakeCtx(open_exit=124)
        (hand, pane), _sleep = self.run_show(ctx, new_tab_results(stop(NO_LAYOUT)), [])
        self.assertIsNone(pane)
        self.assertIn("the link may still have been delivered", hand)

    def test_another_new_tab_failure_does_not_open(self):
        ctx = FakeCtx()
        json_of = new_tab_results(stop("superset panes new-tab failed: No terminal session x on this host"))
        (hand, pane), sleep = self.run_show(ctx, json_of, [])
        self.assertIsNone(pane)
        self.assertEqual(ctx.calls, [])

    def test_an_error_reported_on_stdout_reaches_the_check(self):
        run = types.SimpleNamespace(returncode=1, stderr="", stdout='{"error": "This workspace has no pane layout"}')
        with mock.patch.object(paradevws, "run", lambda cmd, timeout=60: run):
            with self.assertRaises(paradevws.Stop) as raised:
                paradevws.json_of(["superset", "panes", "new-tab"], "superset panes new-tab")
        self.assertIn(seatreseat.NO_LAYOUT, str(raised.exception))


if __name__ == "__main__":
    unittest.main()

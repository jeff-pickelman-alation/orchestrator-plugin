"""Tests for orch-pr-watch (orchlib.prwatch, orchlib.prwatchstate, orchlib.ghrun and the CLI).

Fixtures under fixtures/prwatch/ come from real reads (anonymised: example-org/example-repo, example-user, synthetic
oids). Required checks, the merge queue and fork PRs were never probed: their fixtures are synthetic and unvalidated.
HOME and CLAUDE_CONFIG_DIR point into scratch dirs; nothing here calls the real `gh`.
"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-pr-watch")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import ghrun, prwatch, prwatchcycle, profiledetect
import prwatchfix as fx
from prwatchfix import Handler, core, check_run, status_ctx
from gitfix import git


def slurp(path):
    with open(path) as fh:
        return fh.read()


def read_core(script):
    h = Handler(script)
    return prwatch.read_core(fx.REPO, 1, h), h


class GhRunTests(unittest.TestCase):
    def test_runner_env_and_stdin(self):
        seen = {}

        def run(argv, **kw):
            seen.update(kw)
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, "{}", "")

        proc, why = ghrun.run_gh(run, {"PATH": "/x"}, ["api", "x"], 7)
        self.assertIsNone(why)
        self.assertEqual(seen["argv"], ["gh", "api", "x"])
        self.assertEqual(seen["env"]["GH_PROMPT_DISABLED"], "1")
        self.assertEqual(seen["env"]["NO_COLOR"], "1")
        self.assertEqual(seen["stdin"], subprocess.DEVNULL)
        self.assertEqual(seen["errors"], "replace")
        self.assertEqual(seen["timeout"], 7)

    def test_runner_reasons(self):
        for exc, why in ((subprocess.TimeoutExpired("gh", 1), "timed out"), (OSError(), "gh not found"),
                         (subprocess.SubprocessError(), "gh exit 1")):
            def run(argv, **kw):
                raise exc  # noqa: B023  run() is called in the iteration that defines it
            self.assertEqual(ghrun.run_gh(run, {}, ["x"], 1), (None, why))

    def test_profiledetect_uses_the_shared_runner(self):
        with mock.patch.object(ghrun, "run_gh", return_value=(None, "timed out")) as m:
            ctx = profiledetect.Ctx(HERE, subprocess.run, {}, None)
            self.assertEqual(ctx.gh_run(["api", "x"]), (None, "timed out"))
        self.assertTrue(m.called)


class GhJsonTests(unittest.TestCase):
    def test_missing_gh_is_gh_fail(self):
        h = Handler({"core": [{"_raise": "OSError"}]})
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertEqual(cm.exception.detail, "gh not found")

    def test_timeout_is_gh_fail(self):
        h = Handler({"core": [{"_raise": "timeout"}]})
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertEqual(cm.exception.detail, "timed out")

    def test_nonzero_detail_truncated_and_sanitised(self):
        err = "boom\nsecond line " + "x" * 400
        h = Handler({"core": [{"_fail": {"rc": 1, "stderr": err}}]})
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertLessEqual(len(cm.exception.detail), 200)
        self.assertNotIn("\n", cm.exception.detail)
        self.assertTrue(cm.exception.detail.startswith("boom"))

    def test_nonzero_without_stderr_names_the_exit(self):
        h = Handler({"core": [{"_fail": {"rc": 3}}]})
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertEqual(cm.exception.detail, "gh exit 3")

    def test_not_json_is_gh_fail(self):
        h = Handler({"core": [{"_text": "<html>"}]})
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.read_core(fx.REPO, 1, h)
        self.assertEqual(cm.exception.detail, "not JSON")

    def test_stdout_only_stderr_hint_ignored(self):
        h = Handler({"core": [core()]})  # the fake writes an eight-line hint to stderr on success
        self.assertEqual(prwatch.read_core(fx.REPO, 1, h)["state"], "OPEN")

    def test_not_found_exit_one_is_parse_fail(self):
        body = {"data": {"repository": {"pullRequest": None}},
                "errors": [{"type": "NOT_FOUND", "path": ["repository", "pullRequest"], "message": "Could not resolve"}]}
        h = Handler({"core": [{"_fail": {"rc": 1, "stdout": json.dumps(body), "stderr": "gh: Could not resolve"}}]})
        with self.assertRaises(prwatch.ParseFail) as cm:
            prwatch.read_core(fx.REPO, 9999, h)
        self.assertEqual(cm.exception.detail, "no such PR")

    def test_strings_with_f_and_integer_with_big_f(self):
        h = Handler()
        prwatch.read_core(fx.REPO, 7, h)
        argv = h.calls[0][1]
        pairs = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1)]
        self.assertIn(("-f", "owner=example-org"), pairs)
        self.assertIn(("-f", "repo=example-repo"), pairs)
        self.assertIn(("-F", "n=7"), pairs)
        self.assertFalse([p for p in pairs if p[0] == "-F" and not p[1].startswith("n=")])


class ReadCoreTests(unittest.TestCase):
    def test_real_shape_parses(self):
        h = Handler({"core": [fx.load("core-real.json")]})
        c = prwatch.read_core(fx.REPO, 19, h)
        self.assertEqual(c["state"], "MERGED")
        self.assertEqual(c["merged_at"], "2026-11-20T22:58:08Z")
        self.assertEqual(c["checks"]["kind"], "none")
        self.assertEqual(c["author"], "example-user")
        self.assertEqual(c["head_repo"], "example-org/example-repo")
        self.assertEqual(len(c["commits"]), 12)
        self.assertEqual(c["requests"][0], {"login": "copilot-pull-request-reviewer", "at": "2026-11-20T21:54:40Z"})

    def test_rollup_null_is_none(self):
        c, _ = read_core({"core": [core(contexts=None)]})
        self.assertEqual({k: v for k, v in c["checks"].items() if not k.startswith("all_")},
                         {"kind": "none", "total": 0, "passing": 0, "pending": 0, "failing": 0, "red": [], "red_keys": [],
                          "src": "rollup", "invisible": 0, "unseen": [], "missing": [], "required_known": True,
                          "statuses_known": True, "rollup_state": None})
        self.assertEqual(c["checks"]["all_total"], 0)

    def test_zero_contexts_is_none(self):
        c, _ = read_core({"core": [core(contexts=[])]})
        self.assertEqual(c["checks"]["kind"], "none")

    def test_pending_counts_pending_not_passing(self):
        c, _ = read_core({"core": [core(contexts=[check_run("a", "IN_PROGRESS", None), check_run("b", "QUEUED", None),
                                                  status_ctx("c", "PENDING"), status_ctx("d", "EXPECTED")])]})
        k = c["checks"]
        self.assertEqual((k["kind"], k["pending"], k["passing"], k["failing"]), ("all", 4, 0, 0))

    def test_failure_is_red_with_name(self):
        c, _ = read_core({"core": [core(contexts=[check_run("lint", conclusion="FAILURE"), check_run("ok"),
                                                  status_ctx("ci/z", "ERROR"), check_run("skip", conclusion="SKIPPED"),
                                                  check_run("neutral", conclusion="NEUTRAL")])]})
        k = c["checks"]
        self.assertEqual((k["failing"], k["passing"], k["total"]), (2, 3, 5))
        self.assertEqual(k["red"], ["lint", "ci/z"])

    def test_every_red_conclusion(self):
        for concl in ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR", "STALE"):
            c, _ = read_core({"core": [core(contexts=[check_run("x", conclusion=concl)])]})
            self.assertEqual(c["checks"]["failing"], 1, concl)

    def test_required_counts_required_only(self):
        c, _ = read_core({"core": [core(contexts=[check_run("req", conclusion="FAILURE", required=True),
                                                  check_run("adv", conclusion="FAILURE"), check_run("ok", required=True)])]})
        k = c["checks"]
        self.assertEqual((k["kind"], k["total"], k["failing"], k["passing"], k["red"]), ("required", 2, 1, 1, ["req"]))

    def test_no_required_counts_all(self):
        c, _ = read_core({"core": [core(contexts=[check_run("a", conclusion="FAILURE"), check_run("b")])]})
        self.assertEqual((c["checks"]["kind"], c["checks"]["total"]), ("all", 2))

    def test_contexts_page_two_read(self):
        first = core(contexts=[check_run("a")])
        first["data"]["repository"]["pullRequest"]["head"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"][
            "pageInfo"] = {"hasNextPage": True, "endCursor": "C1"}
        c, h = read_core({"core": [first], "ctx": [fx.contexts_page([check_run("late", conclusion="FAILURE")])]})
        self.assertEqual((c["checks"]["total"], c["checks"]["failing"], c["checks"]["red"]), (2, 1, ["late"]))
        self.assertIn("ctx", h.kinds())
        argv = [a for k, a in h.calls if k == "ctx"][0]
        self.assertIn("after=C1", argv)
        self.assertIn("oid=" + fx.HEAD, argv)

    def test_more_than_ten_pages_parse_fail(self):
        first = core(contexts=[check_run("a")])
        first["data"]["repository"]["pullRequest"]["head"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"][
            "pageInfo"] = {"hasNextPage": True, "endCursor": "C"}
        script = {"core": [first], "ctx": [fx.contexts_page([check_run("p")], has_next=True, cursor="C")]}
        with self.assertRaises(prwatch.ParseFail) as cm:
            read_core(script)
        self.assertIn("more than 1000 contexts", cm.exception.detail)

    def test_threads_paged_and_counted(self):
        first = core(threads=[False, True])
        first["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"] = {"hasNextPage": True, "endCursor": "T1"}
        c, h = read_core({"core": [first], "threads": [fx.threads_page([False, False, True])]})
        self.assertEqual(c["unresolved"], 3)
        self.assertIn("threads", h.kinds())

    def test_more_than_ten_thread_pages_parse_fail(self):
        first = core()
        first["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"] = {"hasNextPage": True, "endCursor": "T"}
        with self.assertRaises(prwatch.ParseFail) as cm:
            read_core({"core": [first], "threads": [fx.threads_page([False], has_next=True, cursor="T")]})
        self.assertIn("more than 1000 threads", cm.exception.detail)

    def test_page_with_moved_head_restarts_once_then_gh_fail(self):
        first = core(threads=[False])
        first["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"] = {"hasNextPage": True, "endCursor": "T1"}
        script = {"core": [first], "threads": [fx.threads_page([False], head="d" * 40)]}
        with self.assertRaises(prwatch.GhFail) as cm:
            read_core(script)
        self.assertIn("head moved", cm.exception.detail)

    def test_page_with_moved_head_recovers_on_restart(self):
        moved = core(threads=[False])
        moved["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"] = {"hasNextPage": True, "endCursor": "T1"}
        settled = core(threads=[True])
        script = {"core": [moved, settled], "threads": [fx.threads_page([False], head="d" * 40)]}
        c, h = read_core(script)
        self.assertEqual(c["unresolved"], 0)
        self.assertEqual(h.kinds().count("core"), 2)

    def test_missing_top_level_key_names_it(self):
        keys = ["state", "mergedAt", "mergeable", "mergeStateStatus", "reviewDecision", "headRefOid", "headRefName",
                "headRepository", "author", "baseRefName", "baseRefOid", "baseRef", "mergeQueueEntry", "commits", "head",
                "reviewThreads", "comments", "rr", "mq"]
        for key in keys:
            resp = core()
            del resp["data"]["repository"]["pullRequest"][key]
            with self.assertRaises(prwatch.ParseFail, msg=key) as cm:
                read_core({"core": [resp]})
            self.assertIn(key, cm.exception.detail)

    def test_node_without_conclusion_parse_fail(self):
        node = check_run("x")
        del node["conclusion"]
        with self.assertRaises(prwatch.ParseFail) as cm:
            read_core({"core": [core(contexts=[node])]})
        self.assertIn("conclusion", cm.exception.detail)

    def test_unknown_typename_parse_fail(self):
        with self.assertRaises(prwatch.ParseFail):
            read_core({"core": [core(contexts=[{"__typename": "Mystery", "x": 1}])]})

    def test_merged_without_merged_at_parse_fail(self):
        with self.assertRaises(prwatch.ParseFail) as cm:
            read_core({"core": [core(state="MERGED", mergedAt=None)]})
        self.assertIn("mergedAt", cm.exception.detail)

    def test_null_base_ref_is_a_value(self):
        c, _ = read_core({"core": [core(baseRef=None, state="CLOSED")]})
        self.assertIsNone(c["base_tip"])

    def test_null_head_repository_is_a_value(self):
        c, _ = read_core({"core": [core(headRepository=None)]})
        self.assertIsNone(c["head_repo"])

    def test_null_comment_author_is_a_value(self):
        c, _ = read_core({"core": [core(comments=[fx.comment(5, author=False)])]})
        self.assertEqual(c["comments"], [{"id": 5, "bot": False, "slash": False, "login": None}])

    def test_comment_flags(self):
        c, _ = read_core({"core": [core(comments=[fx.comment(1, typename="Bot", login="x[bot]"),
                                                  fx.comment(2, body="  \n /merge now"), fx.comment(3)])]})
        self.assertEqual([(x["id"], x["bot"], x["slash"]) for x in c["comments"]],
                         [(1, True, False), (2, False, True), (3, False, False)])

    def test_queue_fields(self):
        c, _ = read_core({"core": [core(mergeQueueEntry={"state": "QUEUED"}, queue=[("added", "2026-11-23T01:00:00Z")])]})
        self.assertEqual((c["queue_entry"], c["queue_last"]), ("QUEUED", {"type": "added", "at": "2026-11-23T01:00:00Z"}))

    def test_commits_and_total(self):
        c, _ = read_core({"core": [core(commits=["1" * 40, "2" * 40])]})
        self.assertEqual((c["commits"], c["commits_total"]), (["1" * 40, "2" * 40], 2))


def mk(**kw):
    """A parsed core dict for core(**kw)."""
    return prwatch.read_core(fx.REPO, 1, Handler({"core": [core(**kw)]}))


class HeadArrivedTests(unittest.TestCase):
    G1 = fx.load("activity-g1.json")

    def arrive(self, rows, head, **kw):
        c = mk(headRefOid=head, headRefName=kw.pop("ref", "example-branch"), **kw)
        h = Handler({"activity": [rows]})
        return prwatch.head_arrived(fx.REPO, c, h), h

    def test_scenarios_from_g1(self):
        for name in ("g1-1-normal-push", "g1-2-force-push", "g1-3-update-branch-merge", "g1-5-update-branch-rebase"):
            sc = self.G1[name]
            got, _ = self.arrive(sc["rows"], sc["newest_after"])
            self.assertEqual(got, sc["newest_ts"], name)

    def test_older_head_reads_its_own_row(self):
        sc = self.G1["g1-2-force-push"]
        old = sc["rows"][1]
        got, _ = self.arrive(sc["rows"], old["after"])
        self.assertEqual(got, old["timestamp"])

    def test_no_row_unknown(self):
        got, _ = self.arrive([fx.activity_row("e" * 40, "2026-11-23T09:00:00Z")], fx.HEAD)
        self.assertIsNone(got)

    def test_deleted_branch_row_ignored(self):
        rows = [fx.activity_row(fx.HEAD, "2026-11-23T10:00:00Z", "branch_deletion"),
                fx.activity_row(fx.HEAD, "2026-11-23T09:00:00Z", "push")]
        got, _ = self.arrive(rows, fx.HEAD)
        self.assertEqual(got, "2026-11-23T09:00:00Z")

    def test_ties_take_the_newest(self):
        rows = [fx.activity_row(fx.HEAD, "2026-11-23T08:00:00Z"), fx.activity_row(fx.HEAD, "2026-11-23T09:30:00Z"),
                fx.activity_row(fx.HEAD, "2026-11-23T07:00:00Z")]
        got, _ = self.arrive(rows, fx.HEAD)
        self.assertEqual(got, "2026-11-23T09:30:00Z")

    def test_fork_unknown_no_call(self):
        got, h = self.arrive([fx.activity_row(fx.HEAD, "2026-11-23T09:00:00Z")], fx.HEAD,
                             headRepository={"nameWithOwner": "someone/example-repo"})
        self.assertIsNone(got)
        self.assertEqual(h.calls, [])

    def test_head_repo_case_insensitive(self):
        got, h = self.arrive([fx.activity_row(fx.HEAD, "2026-11-23T09:00:00Z")], fx.HEAD,
                             headRepository={"nameWithOwner": "Example-Org/Example-Repo"})
        self.assertEqual(got, "2026-11-23T09:00:00Z")
        self.assertEqual(len(h.calls), 1)

    def test_head_repo_null_unknown(self):
        got, h = self.arrive([fx.activity_row(fx.HEAD, "2026-11-23T09:00:00Z")], fx.HEAD, headRepository=None)
        self.assertIsNone(got)
        self.assertEqual(h.calls, [])

    def test_no_commit_date_fallback(self):
        c = mk()
        c["commits_dates"] = ["2026-11-23T01:00:00Z"]  # even if a date were known, no row means None
        h = Handler({"activity": [[]]})
        self.assertIsNone(prwatch.head_arrived(fx.REPO, c, h))

    def test_request_is_one_call_with_an_encoded_ref(self):
        got, h = self.arrive([fx.activity_row(fx.HEAD, "2026-11-23T09:00:00Z")], fx.HEAD, ref="fix-#12&x=1/y")
        argv = h.calls[0][1]
        path = [a for a in argv if "activity" in a][0]
        self.assertEqual(len(h.calls), 1)
        self.assertNotIn("--paginate", argv)
        self.assertIn("ref=refs%2Fheads%2Ffix-%2312%26x%3D1%2Fy", path)
        self.assertIn("per_page=100", path)
        self.assertEqual(path.count("&"), 1)

    def test_activity_gh_fail_propagates(self):
        c = mk()
        with self.assertRaises(prwatch.GhFail):
            prwatch.head_arrived(fx.REPO, c, Handler({"activity": [{"_fail": {"rc": 1, "stderr": "nope"}}]}))


class ReviewFactsTests(unittest.TestCase):
    PR1 = fx.load("reviews-pr1.json")[0]
    C1, C2, C3 = [r["commit_id"] for r in (PR1[0], PR1[2], PR1[5])]

    def facts(self, reviews, reviewer=None, **kw):
        kw.setdefault("commits", [self.C1, self.C2, self.C3])
        kw.setdefault("headRefOid", kw["commits"][-1])
        c = mk(**kw)
        return prwatch.review_facts(fx.REPO, 1, c, Handler({"reviews": [[reviews]]}), reviewer=reviewer), c

    def test_newest_review_chosen(self):
        rf, _ = self.facts([fx.review(1, at="2026-11-23T10:00:00Z"), fx.review(2, at="2026-11-23T11:00:00Z", state="APPROVED"),
                            fx.review(3, at="2026-11-23T09:00:00Z")], commits=[fx.HEAD])
        self.assertEqual((rf["login"], rf["state"], rf["submitted"], rf["commit"]),
                         ("copilot-pull-request-reviewer[bot]", "APPROVED", "2026-11-23T11:00:00Z", "aaaaaaa"))
        self.assertEqual(sorted(rf["review_ids"]), [1, 2, 3])
        self.assertEqual((rf["body_chars"], rf["commits_after"]), (100, 0))

    def test_slurped_pages_are_flattened(self):
        c = mk()
        h = Handler({"reviews": [[[fx.review(1)], [fx.review(2, at="2026-11-23T12:00:00Z")]]]})
        self.assertEqual(prwatch.review_facts(fx.REPO, 1, c, h)["review_ids"], [1, 2])
        argv = h.calls[0][1]
        self.assertIn("--paginate", argv)
        self.assertIn("--slurp", argv)

    def test_reviewer_prefix_filter_case_folded(self):
        revs = [fx.review(1, login="Copilot", at="2026-11-23T10:00:00Z"),
                fx.review(2, login="human-one", at="2026-11-23T11:00:00Z", utype="User")]
        rf, _ = self.facts(revs, reviewer="copilot", commits=[fx.HEAD])
        self.assertEqual(rf["login"], "Copilot")
        rf, _ = self.facts([fx.review(1, login="copilot-pull-request-reviewer[bot]")], reviewer="COPILOT", commits=[fx.HEAD])
        self.assertEqual(rf["login"], "copilot-pull-request-reviewer[bot]")
        rf, _ = self.facts(revs, reviewer="nobody", commits=[fx.HEAD])
        self.assertIsNone(rf["login"])

    def test_author_reply_not_the_review(self):
        # PR 1's real sequence up to the author's reply on the new head: the bot has not reviewed it yet
        rf, c = self.facts(self.PR1[:3], commits=[self.C1, self.C2])
        self.assertEqual(rf["login"], "copilot-pull-request-reviewer[bot]")
        self.assertEqual(rf["commit"], self.C1[:7])
        self.assertEqual(rf["commits_after"], 1)
        self.assertEqual(len(rf["review_ids"]), 3)  # the author's replies still count as new review ids
        self.assertFalse(prwatch.review_is_of_head(c, rf, "2026-11-12T22:04:00Z"))

    def test_author_compare_is_case_folded(self):
        rf, _ = self.facts([fx.review(1, login="Example-User", utype="User")], commits=[fx.HEAD])
        self.assertIsNone(rf["login"])

    def test_old_head_review_after_push(self):
        old, head = "1" * 40, "2" * 40
        rf, c = self.facts([fx.review(1, commit=old, at="2026-11-23T10:00:30Z")], commits=[old, head])
        self.assertEqual((rf["commit"], rf["commits_after"]), ("1111111", 1))
        self.assertGreater(rf["submitted"], "2026-11-23T10:00:00Z")  # later than the push, yet not of the head
        self.assertFalse(prwatch.review_is_of_head(c, rf, "2026-11-23T10:00:00Z"))

    def test_review_commit_gone(self):
        rf, _ = self.facts([fx.review(1, commit="9" * 40)], commits=[fx.HEAD])
        self.assertEqual(rf["commits_after"], "gone")

    def test_review_commit_unknown_when_history_is_long(self):
        c = mk(commits=[fx.HEAD])
        c["commits_total"] = 250
        rf = prwatch.review_facts(fx.REPO, 1, c, Handler({"reviews": [[[fx.review(1, commit="9" * 40)]]]}))
        self.assertEqual(rf["commits_after"], "unknown")

    def test_requested_time_matched_by_prefix(self):
        for login in ("copilot-pull-request-reviewer", "COPILOT-PULL-REQUEST-REVIEWER"):
            rf, _ = self.facts([fx.review(1)], commits=[fx.HEAD],
                               requests=[("other", "2026-11-23T08:00:00Z"), (login, "2026-11-23T09:00:00Z", "Bot"),
                                         (login, "2026-11-23T09:30:00Z", "Bot")])
            self.assertEqual(rf["requested"], "2026-11-23T09:30:00Z")

    def test_requested_none_without_event(self):
        rf, _ = self.facts([fx.review(1)], commits=[fx.HEAD])
        self.assertIsNone(rf["requested"])

    def test_requested_team_by_name(self):
        rf, _ = self.facts([fx.review(1, login="core-team", utype="User")], commits=[fx.HEAD],
                           requests=[("core-team", "2026-11-23T09:00:00Z", "Team")])
        self.assertEqual(rf["requested"], "2026-11-23T09:00:00Z")

    def test_no_review(self):
        rf, _ = self.facts([], commits=[fx.HEAD])
        self.assertEqual(rf, {"login": None, "review_ids": [], "requested": None, "requested_by": None})

    def test_no_review_names_the_request(self):
        rf, _ = self.facts([], commits=[fx.HEAD], requests=[("copilot-pull-request-reviewer", "2026-11-23T09:00:00Z")])
        self.assertEqual((rf["login"], rf["requested"], rf["requested_by"]),
                         (None, "2026-11-23T09:00:00Z", "copilot-pull-request-reviewer"))
        rf, _ = self.facts([], reviewer="someone", commits=[fx.HEAD],
                           requests=[("copilot-pull-request-reviewer", "2026-11-23T09:00:00Z")])
        self.assertEqual((rf["requested"], rf["requested_by"]), (None, None))

    def test_newest_request_wins_on_both_branches(self):
        reqs = [("copilot-pull-request-reviewer", "2026-11-23T09:30:00Z"), ("copilot-pull-request-reviewer", "2026-11-23T09:00:00Z")]
        rf, _ = self.facts([], commits=[fx.HEAD], requests=reqs)
        self.assertEqual(rf["requested"], "2026-11-23T09:30:00Z")
        rf, _ = self.facts([fx.review(1)], commits=[fx.HEAD], requests=reqs)
        self.assertEqual(rf["requested"], "2026-11-23T09:30:00Z")

    def test_filtered_pool_still_shows_the_matching_request(self):
        # a review by someone else leaves the --reviewer pool empty: the request of the wanted reviewer is still shown
        rf, _ = self.facts([fx.review(1, login="human-one", utype="User")], reviewer="copilot", commits=[fx.HEAD],
                           requests=[("copilot-pull-request-reviewer", "2026-11-23T09:00:00Z")])
        self.assertEqual((rf["login"], rf["requested_by"]), (None, "copilot-pull-request-reviewer"))

    def test_two_matching_logins_show_the_newest_by_name(self):
        rf, _ = self.facts([], reviewer="copilot", commits=[fx.HEAD],
                           requests=[("copilot-pull-request-reviewer", "2026-11-23T09:00:00Z"),
                                     ("copilot-swe-agent", "2026-11-23T10:00:00Z")])
        self.assertEqual((rf["requested"], rf["requested_by"]), ("2026-11-23T10:00:00Z", "copilot-swe-agent"))

    def test_a_full_login_pins_its_request_and_the_match_is_case_folded(self):
        reqs = [("copilot-swe-agent", "2026-11-23T09:00:00Z"), ("copilot", "2026-11-23T10:00:00Z")]
        rf, _ = self.facts([], reviewer="copilot-swe-agent", commits=[fx.HEAD], requests=reqs)
        self.assertEqual(rf["requested_by"], "copilot-swe-agent")  # the shorter login is not a match for the longer one
        rf, _ = self.facts([], reviewer="COPILOT-SWE", commits=[fx.HEAD], requests=reqs)
        self.assertEqual(rf["requested_by"], "copilot-swe-agent")

    def test_team_request_reads_as_its_slug(self):
        reqs = [("Core Reviewers", "2026-11-23T09:00:00Z", "Team", "core-reviewers")]
        rf, _ = self.facts([], commits=[fx.HEAD], requests=reqs)
        self.assertEqual(rf["requested_by"], "core-reviewers")
        rf, _ = self.facts([], reviewer="core-reviewers", commits=[fx.HEAD], requests=reqs)
        self.assertEqual(rf["requested_by"], "core-reviewers")

    def test_pending_review_ignored(self):
        pending = fx.review(5, at=None, state="PENDING")
        rf, _ = self.facts([pending], commits=[fx.HEAD])
        self.assertIsNone(rf["login"])
        self.assertEqual(rf["review_ids"], [])

    def test_null_commit_id_and_null_user(self):
        rf, _ = self.facts([fx.review(1, commit=None), fx.review(2, login=None, at="2026-11-23T12:00:00Z")], commits=[fx.HEAD])
        self.assertEqual((rf["commit"], rf["commits_after"]), ("-", "gone"))
        self.assertEqual(rf["review_ids"], [1, 2])

    def test_body_counted_not_printed(self):
        rf, _ = self.facts([fx.review(1, body="secret body text")], commits=[fx.HEAD])
        self.assertEqual(rf["body_chars"], len("secret body text"))
        self.assertNotIn("secret", json.dumps(rf))

    def test_is_of_head_cases(self):
        def of_head(at, requested=None, commit=fx.HEAD, arrived="2026-11-23T09:00:00Z"):
            reqs = [("copilot-pull-request-reviewer", requested, "Bot")] if requested else []
            rf, c = self.facts([fx.review(1, commit=commit, at=at)], commits=[fx.HEAD], requests=reqs)
            return prwatch.review_is_of_head(c, rf, arrived)
        self.assertTrue(of_head("2026-11-23T10:00:00Z"))
        self.assertTrue(of_head("2026-11-23T10:00:00Z", requested="2026-11-23T09:30:00Z"))
        self.assertFalse(of_head("2026-11-23T10:00:00Z", requested="2026-11-23T10:30:00Z"))
        self.assertFalse(of_head("2026-11-23T08:00:00Z"))
        self.assertFalse(of_head("2026-11-23T10:00:00Z", commit="9" * 40))
        self.assertIsNone(of_head("2026-11-23T10:00:00Z", arrived=None))
        self.assertFalse(prwatch.review_is_of_head(mk(), {"login": None, "review_ids": []}, "2026-11-23T09:00:00Z"))
        self.assertTrue(of_head("2026-11-23T10:00:00Z", commit=fx.HEAD[:7]))  # prefix compare, either way

    def test_is_of_head_since(self):
        def of_head(since, at="2026-11-23T10:00:00Z", requested=None, arrived="2026-11-23T09:00:00Z"):
            reqs = [("copilot-pull-request-reviewer", requested, "Bot")] if requested else []
            rf, c = self.facts([fx.review(1, at=at)], commits=[fx.HEAD], requests=reqs)
            return prwatch.review_is_of_head(c, rf, arrived, since=since)
        # the issue's timeline: a review of the head after it arrived, no request event, the reviewer re-run by a comment
        self.assertTrue(of_head(None))
        self.assertFalse(of_head("2026-11-23T10:30:00Z"))   # before the re-run: stale news
        self.assertFalse(of_head("2026-11-23T10:00:00Z"))   # strictly after: the same second is not after
        self.assertTrue(of_head("2026-11-23T09:59:59Z"))
        self.assertTrue(of_head("2026-11-23T08:00:00Z"))    # before the head arrived: the arrival rule still binds, since adds nothing
        self.assertFalse(of_head("2026-11-23T08:00:00Z", at="2026-11-23T08:30:00Z"))
        # composes with a request event: both bounds hold
        self.assertFalse(of_head("2026-11-23T09:10:00Z", requested="2026-11-23T10:30:00Z"))
        self.assertTrue(of_head("2026-11-23T09:10:00Z", requested="2026-11-23T09:30:00Z"))
        self.assertFalse(of_head("2026-11-23T09:40:00Z", requested="2026-11-23T09:30:00Z", at="2026-11-23T09:35:00Z"))
        self.assertTrue(of_head("2026-11-23T09:30:00Z", requested="2026-11-23T09:30:00Z", at="2026-11-23T09:35:00Z"))
        self.assertIsNone(of_head("2026-11-23T09:10:00Z", arrived=None))  # nothing can be pinned, whatever since says
        rf = {"login": None, "review_ids": []}
        self.assertFalse(prwatch.review_is_of_head(mk(), rf, "2026-11-23T09:00:00Z", since="2026-11-23T09:10:00Z"))

    def test_valid_since_is_the_strict_utc_form(self):
        for good in ("2026-11-23T10:00:00Z", "2026-02-28T00:00:00Z"):
            self.assertTrue(prwatch.valid_since(good), good)
        for bad in ("", "2026-1-2T3:4:5Z", "2026-11-23t10:00:00z", "2026-11-23T10:00:00", "2026-11-23T10:00:00+00:00",
                    "2026-02-30T00:00:00Z", "2026-11-23T10:00:00Z\n", "\uff12\uff10\uff12\uff16-11-23T10:00:00Z", "yesterday"):
            self.assertFalse(prwatch.valid_since(bad), repr(bad))

    def test_read_pr_threads_since_to_of_head(self):
        script = pr_script(core(), reviews=[[[fx.review(1, at="2026-11-23T10:00:00Z")]]])
        f = prwatch.read_pr(fx.REPO, 1, Handler(script), sleep=fx.Sleeper(), reviewer="copilot")
        self.assertTrue(f["of_head"])
        f = prwatch.read_pr(fx.REPO, 1, Handler(script), sleep=fx.Sleeper(), reviewer="copilot", since="2026-11-23T10:30:00Z")
        self.assertFalse(f["of_head"])
        f = prwatch.read_pr(fx.REPO, 1, Handler(script), sleep=fx.Sleeper(), reviewer="copilot", since="2026-11-23T09:30:00Z")
        self.assertTrue(f["of_head"])


def pr_script(*cores, **extra):
    s = fx.default_script()
    s["core"] = list(cores)
    s.update(extra)
    return s


def read_pr(*cores, **kw):
    h = Handler(pr_script(*cores))
    sl = fx.Sleeper()
    return prwatch.read_pr(fx.REPO, 1, h, sleep=sl, **kw), sl, h


def merge_core(mergeable, mss=None, **kw):
    mss = mss or {"MERGEABLE": "CLEAN", "CONFLICTING": "DIRTY", "UNKNOWN": "UNKNOWN"}[mergeable]
    return core(mergeable=mergeable, mergeStateStatus=mss, **kw)


class MergeableTests(unittest.TestCase):
    def test_g4_sequence_stale_then_conflicting(self):
        # g4.out, first conflict: the old MERGEABLE value at +3 s, UNKNOWN at +5 s, CONFLICTING at +15 s; the
        # base oid (baseRefOid) was the same on every read, so no rule may depend on it moving.
        f, sl, h = read_pr(merge_core("MERGEABLE"), merge_core("UNKNOWN"), merge_core("CONFLICTING"))
        self.assertEqual(f["mergeable_read"], "CONFLICTING")
        self.assertEqual(sl.calls, [15, 15])
        self.assertEqual(h.kinds().count("core"), 3)

    def test_g4_nonconflict_sequence(self):
        # g4.out, the non-conflicting base push: stale CONFLICTING, UNKNOWN, MERGEABLE, MERGEABLE. A read that
        # says CONFLICTING is trusted at once, as is the first read here; the later pair is what a MERGEABLE needs.
        f, sl, _ = read_pr(merge_core("UNKNOWN"), merge_core("MERGEABLE"), merge_core("MERGEABLE"))
        self.assertEqual((f["mergeable_read"], sl.calls), ("MERGEABLE", [15, 15]))

    def test_two_mergeable_reads_trusted(self):
        f, sl, _ = read_pr(merge_core("MERGEABLE"), merge_core("MERGEABLE"))
        self.assertEqual((f["mergeable_read"], sl.calls), ("MERGEABLE", [15]))

    def test_single_mergeable_is_not_trusted_alone(self):
        f, sl, _ = read_pr(merge_core("MERGEABLE"), merge_core("UNKNOWN"))
        self.assertEqual(f["mergeable_read"], "unknown")
        self.assertEqual(sl.calls, [15, 15, 15, 15])

    def test_unknown_after_cap(self):
        f, sl, _ = read_pr(merge_core("UNKNOWN"))
        self.assertEqual((f["mergeable_read"], sl.calls), ("unknown", [15, 15, 15, 15]))

    def test_conflicting_trusted_at_once(self):
        f, sl, h = read_pr(merge_core("CONFLICTING"))
        self.assertEqual((f["mergeable_read"], sl.calls, h.kinds().count("core")), ("CONFLICTING", [], 1))

    def test_dirty_trusted_at_once(self):
        f, sl, _ = read_pr(merge_core("UNKNOWN", mss="DIRTY"))
        self.assertEqual((f["mergeable_read"], sl.calls), ("CONFLICTING", []))

    def test_prior_read_counts_as_first(self):
        f, sl, _ = read_pr(merge_core("MERGEABLE"), prior_mergeable_age=90)
        self.assertEqual((f["mergeable_read"], sl.calls), ("MERGEABLE", []))

    def test_prior_read_too_recent_waits(self):
        f, sl, _ = read_pr(merge_core("MERGEABLE"), prior_mergeable_age=5)
        self.assertEqual((f["mergeable_read"], sl.calls), ("MERGEABLE", [15]))

    def test_merged_skips_mergeable_and_queue(self):
        f, sl, h = read_pr(core(state="MERGED", mergedAt="2026-11-23T01:00:00Z", mergeable="UNKNOWN",
                                mergeStateStatus="UNKNOWN", queue=[("removed", "2026-11-23T00:00:00Z")]))
        self.assertEqual((f["mergeable_read"], sl.calls, h.kinds().count("core")), ("-", [], 1))
        self.assertFalse(f["queue"]["left"])

    def test_closed_with_base_gone_reads_fine(self):
        f, sl, _ = read_pr(core(state="CLOSED", baseRef=None, mergeable="UNKNOWN", mergeStateStatus="UNKNOWN"))
        self.assertEqual((f["mergeable_read"], f["base_tip"], sl.calls), ("-", None, []))

    def test_read_pr_carries_the_review_and_arrival(self):
        f, _, _ = read_pr(merge_core("CONFLICTING"))
        self.assertEqual(f["head_arrived"], "2026-11-23T09:00:00Z")
        self.assertIsNone(f["review"]["login"])
        self.assertFalse(f["of_head"])


class QueueTests(unittest.TestCase):
    """The merge queue was never probed: every fixture here is synthetic and unvalidated."""
    REMOVED = [("removed", "2026-11-23T08:00:00Z")]

    def test_queue_removed_confirmed_left(self):
        f, sl, h = read_pr(merge_core("CONFLICTING", queue=self.REMOVED), merge_core("CONFLICTING", queue=self.REMOVED))
        self.assertTrue(f["queue"]["left"])
        self.assertEqual((f["queue"]["last"], f["queue"]["last_at"]), ("removed", "2026-11-23T08:00:00Z"))
        self.assertEqual(sl.calls, [20])

    def test_queue_removed_then_merged_not_left(self):
        f, _, _ = read_pr(merge_core("MERGEABLE", queue=self.REMOVED),
                          core(state="MERGED", mergedAt="2026-11-23T08:00:05Z", queue=self.REMOVED))
        self.assertFalse(f["queue"]["left"])
        self.assertEqual(f["state"], "MERGED")

    def test_queue_removed_then_requeued_not_left(self):
        f, _, _ = read_pr(merge_core("CONFLICTING", queue=self.REMOVED),
                          merge_core("CONFLICTING", mergeQueueEntry={"state": "QUEUED"},
                                     queue=self.REMOVED + [("added", "2026-11-23T08:00:10Z")]))
        self.assertFalse(f["queue"]["left"])
        self.assertEqual(f["queue"]["entry"], "QUEUED")

    def test_queue_added_not_left(self):
        f, sl, _ = read_pr(merge_core("CONFLICTING", mergeQueueEntry={"state": "QUEUED"}, queue=[("added", "2026-11-23T08:00:00Z")]))
        self.assertEqual((f["queue"]["left"], sl.calls), (False, []))

    def test_queue_no_events(self):
        f, _, _ = read_pr(merge_core("CONFLICTING"))
        self.assertEqual(f["queue"], {"entry": None, "last": None, "last_at": None, "left": False, "unknown": False})

    def test_queue_item_types_unsupported_unknown(self):
        err = {"_fail": {"rc": 1, "stdout": json.dumps({"errors": [{"message": "Variable itemTypes: Expected "
               "ADDED_TO_MERGE_QUEUE_EVENT to be one of ..."}]}), "stderr": "gh: invalid itemTypes"}}
        f, _, h = read_pr(err, merge_core("CONFLICTING"))
        self.assertTrue(f["queue"]["unknown"])
        self.assertEqual(f["mergeable_read"], "CONFLICTING")
        self.assertNotIn("MERGE_QUEUE_EVENT", h.calls[1][1][-1])

    def test_other_gh_failure_is_not_swallowed_as_queue_unknown(self):
        with self.assertRaises(prwatch.GhFail):
            read_pr({"_fail": {"rc": 1, "stderr": "boom"}})


import tempfile
from orchlib import prwatchstate, pointer

NOW = 1795000000.0


class Scratch(unittest.TestCase):
    def setUp(self):
        import shutil
        self.tmp = tempfile.mkdtemp(prefix="prw-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def d(self, *parts):
        return os.path.join(self.tmp, *parts)


class StateHomeTests(Scratch):
    def test_default_home_order(self):
        env = {"CLAUDE_PLUGIN_DATA": self.d("envdata")}
        records = self.d("rec")
        os.makedirs(records)
        self.assertEqual(prwatchstate.state_home(records, self.d("sd"), self.d("dd"), env, "x"), (self.d("sd"), None))
        self.assertEqual(prwatchstate.state_home(records, None, self.d("dd"), env, "x"), (os.path.join(records, "watch"), records))
        self.assertEqual(prwatchstate.state_home(None, None, self.d("dd"), env, "x"), (self.d("dd", "pr-watch"), None))
        self.assertEqual(prwatchstate.state_home(None, None, None, env, "x"), (self.d("envdata", "pr-watch"), None))
        cached = self.d("cfg", "plugins", "cache", "mk", "orchestrator", "1.0", "bin", "orch-pr-watch")
        os.makedirs(os.path.dirname(cached))
        open(cached, "w").close()
        home, rec = prwatchstate.state_home(None, None, None, {}, cached)
        self.assertEqual(os.path.realpath(home), os.path.realpath(self.d("cfg", "plugins", "data", "orchestrator-mk", "pr-watch")))

    def test_no_home_value_error_names_flag(self):
        with self.assertRaises(ValueError) as cm:
            prwatchstate.state_home(None, None, None, {}, "/nowhere/orch-pr-watch")
        self.assertIn("--state-dir", str(cm.exception))

    def test_dir_must_exist(self):
        with self.assertRaises(ValueError) as cm:
            prwatchstate.state_home(self.d("missing"), None, None, {}, "x")
        self.assertIn("--dir", str(cm.exception))
        self.assertFalse(os.path.exists(self.d("missing")))

    def test_data_dir_for_order_and_resume_pointer_uses_it(self):
        self.assertEqual(pointer.data_dir_for("/a", {"CLAUDE_PLUGIN_DATA": "/b"}, "x"), "/a")
        self.assertEqual(pointer.data_dir_for(None, {"CLAUDE_PLUGIN_DATA": "/b"}, "x"), "/b")
        self.assertIsNone(pointer.data_dir_for(None, {}, "/nowhere/x"))
        src = slurp(os.path.join(PLUGIN, "bin", "orch-resume-pointer"))
        self.assertIn("pointer.data_dir_for(", src)
        self.assertNotIn("derive_data_dir(", src)


class StoreTests(Scratch):
    def store(self, repo="example-org/example-repo", n=5, records=None, home=None):
        return prwatchstate.Store(home or self.d("home"), records, repo, n)

    def test_key_includes_owner_and_repo(self):
        a, b = self.store("a-b/c", 1), self.store("a/b-c", 1)
        self.assertNotEqual(a.path, b.path)
        self.assertNotEqual(self.store("x/r", 1).path, self.store("y/r", 1).path)
        self.assertTrue(self.store("Example-Org/Example-Repo", 7).path.endswith(os.path.join("example-org", "example-repo", "pr-7.json")))

    def test_missing_is_the_empty_shape(self):
        self.assertEqual(self.store().load(), {"pr": "example-org/example-repo#5", "baseline": None, "readers": {}, "watch": None})

    def test_arm_sets_and_rearm_replaces(self):
        s = self.store()
        s.arm("a" * 40, [1, 2], 10, ["lint"], NOW)
        b = s.load()["baseline"]
        self.assertEqual((b["head"], b["review_ids"], b["last_comment_id"], b["red"]), ("a" * 40, [1, 2], 10, ["lint"]))
        self.assertEqual(prwatchstate.epoch(b["armed_at"]), NOW)
        s.arm("b" * 40, [3], 11, [], NOW + 5)
        self.assertEqual(s.load()["baseline"]["head"], "b" * 40)

    def test_readers_independent(self):
        s = self.store()
        self.assertIsNone(s.record_read("seat", {"head": "a"}, NOW))
        self.assertIsNone(s.record_read("orch", {"head": "z"}, NOW))
        self.assertEqual(s.record_read("seat", {"head": "b"}, NOW + 1)["fields"], {"head": "a"})
        self.assertEqual(s.record_read("orch", {"head": "y"}, NOW + 1)["fields"], {"head": "z"})

    def test_unreadable_state_value_error_file_left(self):
        s = self.store()
        os.makedirs(os.path.dirname(s.path))
        with open(s.path, "w") as fh:
            fh.write("{ not json")
        for call in (s.load, lambda: s.arm("a" * 40, [], 0, [], NOW), lambda: s.record_read("x", {}, NOW)):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(slurp(s.path), "{ not json")

    def test_state_for_another_pr_is_refused(self):
        s = self.store()
        s.arm("a" * 40, [], 0, [], NOW)
        other = self.store("example-org/other", 5)
        os.makedirs(os.path.dirname(other.path))
        os.replace(s.path, other.path)
        with self.assertRaises(ValueError):
            other.load()

    def test_write_atomic(self):
        s = self.store()
        s.arm("a" * 40, [1], 0, [], NOW)
        before = slurp(s.path)
        with mock.patch("os.replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                s.arm("b" * 40, [2], 0, [], NOW)
        self.assertEqual(slurp(s.path), before)
        self.assertEqual(os.listdir(os.path.dirname(s.path)).count("pr-5.json"), 1)
        self.assertEqual([f for f in os.listdir(os.path.dirname(s.path)) if f.endswith(".tmp") or ".tmp" in f], [])

    def test_concurrent_readers(self):
        code = ("import sys; sys.path.insert(0, %r); from orchlib import prwatchstate as p; "
                "s = p.Store(sys.argv[1], None, 'example-org/example-repo', 5); "
                "[s.record_read('r' + sys.argv[2], {'i': i}, 1.0) for i in range(5)]") % os.path.join(PLUGIN, "lib")
        procs = [subprocess.Popen([sys.executable, "-c", code, self.d("home"), str(i)]) for i in range(20)]
        self.assertEqual([p.wait() for p in procs], [0] * 20)
        self.assertEqual(sorted(self.store().load()["readers"]), sorted("r%d" % i for i in range(20)))

    def test_records_lock_is_taken_when_dir_given(self):
        records = self.d("rec")
        os.makedirs(records)
        s = self.store(records=records, home=os.path.join(records, "watch"))
        with mock.patch("orchlib.address.locked", wraps=prwatchstate.address.locked) as lk:
            s.arm("a" * 40, [], 0, [], NOW)
            s.log(["x"], NOW)
        self.assertEqual([c.args[0] for c in lk.call_args_list], [records, records])
        self.assertTrue(os.path.exists(os.path.join(records, "ORCHESTRATOR.lock")))

    def test_home_lock_is_not_the_records_lock(self):
        s = self.store()
        s.arm("a" * 40, [], 0, [], NOW)
        self.assertIn("pr-watch.lock", os.listdir(self.d("home")))
        self.assertNotIn("ORCHESTRATOR.lock", os.listdir(self.d("home")))

    def test_watch_started_then_exited(self):
        s = self.store()
        self.assertIsNone(s.watch_started(111, "a" * 40, NOW, NOW + 300))
        w = s.load()["watch"]
        self.assertEqual((w["pid"], w["head"], w["exited"], w["trigger"]), (111, "a" * 40, None, None))
        s.heartbeat(111, NOW + 60, NOW + 400)
        self.assertEqual(prwatchstate.epoch(s.load()["watch"]["last_read"]), NOW + 60)
        s.watch_exited(111, "REVIEW", NOW + 90)
        w = s.load()["watch"]
        self.assertEqual((w["trigger"], prwatchstate.epoch(w["exited"])), ("REVIEW", NOW + 90))

    def test_started_over_an_exited_record_returns_it(self):
        s = self.store()
        s.watch_started(111, "a" * 40, NOW, NOW + 300)
        s.watch_exited(111, "REVIEW", NOW + 10)
        prev = s.watch_started(222, "a" * 40, NOW + 100, NOW + 400)
        self.assertEqual((prev["trigger"], prev["pid"]), ("REVIEW", 111))
        self.assertEqual(s.load()["watch"]["pid"], 222)

    def test_exit_does_not_clobber_other_watcher(self):
        s = self.store()
        s.watch_started(111, "a" * 40, NOW, NOW + 300)
        s.watch_started(222, "a" * 40, NOW + 5, NOW + 300)
        s.watch_exited(111, "REVIEW", NOW + 10)
        s.heartbeat(111, NOW + 20, NOW + 500)
        w = s.load()["watch"]
        self.assertEqual((w["pid"], w["exited"]), (222, None))

    def test_log_appends(self):
        s = self.store()
        s.log(["PR a", "TRIGGER X y"], NOW)
        s.log(["PR b"], NOW + 1)
        text = slurp(s.log_path).splitlines()
        self.assertEqual(len(text), 3)
        self.assertTrue(text[0].endswith("PR a") and text[2].endswith("PR b"))
        self.assertTrue(s.log_path.endswith("pr-5.log"))


class WatchViewTests(unittest.TestCase):
    def rec(self, **kw):
        base = {"pid": 4242, "head": "a" * 40, "started": prwatchstate.iso(NOW), "last_read": prwatchstate.iso(NOW + 60),
                "next_due": prwatchstate.iso(NOW + 400), "exited": None, "trigger": None}
        base.update(kw)
        return base

    def test_states(self):
        view = prwatchstate.watch_view
        self.assertEqual(view(None, NOW, False), ("unrecorded", None))
        self.assertEqual(view(self.rec(), NOW + 120, True), ("running 2m", None))
        text, flag = view(self.rec(), NOW + 3 * 3600 + 60, True)  # alive, heartbeat long past next_due
        self.assertEqual((text, flag), ("silent 3h", "watch=silent 3h"))
        self.assertEqual(view(self.rec(exited=prwatchstate.iso(NOW + 100), trigger="REVIEW"), NOW + 145, False),
                         ("exited REVIEW 45s ago", None))
        self.assertEqual(view(self.rec(), NOW + 120, False), ("exited UNKNOWN 1m ago", None))

    def test_ages(self):
        a = prwatchstate.age
        self.assertEqual([a(x) for x in (0, 45, 59, 60, 720, 3 * 3600, 2 * 86400 + 5)], ["0s", "45s", "59s", "1m", "12m", "3h", "2d"])

    def test_pid_alive(self):
        self.assertTrue(prwatchstate.pid_alive(os.getpid()))
        self.assertFalse(prwatchstate.pid_alive(2 ** 22 + 12345))
        with mock.patch("os.kill", side_effect=PermissionError):
            self.assertTrue(prwatchstate.pid_alive(1))
        self.assertFalse(prwatchstate.pid_alive(0))
        self.assertFalse(prwatchstate.pid_alive(2 ** 80))  # a corrupt pid is a not-alive pid, never an OverflowError


def facts(*cores, **kw):
    cores = cores or (core(**kw),)
    h = Handler(pr_script(*cores))
    return prwatch.read_pr(fx.REPO, 1, h, sleep=fx.Sleeper())


def baseline(head=fx.HEAD, review_ids=(), last_comment_id=0, red=(), armed_at=prwatchstate.iso(NOW)):  # noqa: B008  NOW is a constant, so the default is one value on every call
    return {"head": head, "armed_at": armed_at, "review_ids": list(review_ids), "last_comment_id": last_comment_id,
            "red": list(red)}


def names(ev):
    return [t[0] for t in ev["triggers"]]


class EvaluateTests(unittest.TestCase):
    def ev(self, f=None, want=fx.HEAD, bl=None, **kw):
        return prwatch.evaluate(f or facts(**kw), want, bl, NOW)

    def test_nothing_on_a_quiet_pr(self):
        self.assertEqual(names(self.ev(bl=baseline())), [])

    def test_trigger_merged_and_closed(self):
        merged = self.ev(state="MERGED", mergedAt="2026-11-23T01:00:00Z")
        self.assertEqual(names(merged), ["MERGED"])  # a merged PR is not also CLOSED
        self.assertEqual(names(self.ev(state="CLOSED")), ["CLOSED"])
        self.assertNotIn("MERGED", names(self.ev()))

    def test_trigger_head(self):
        self.assertEqual(names(self.ev(want="d" * 7)), ["HEAD"])
        self.assertEqual(names(self.ev(want=fx.HEAD[:7])), [])
        self.assertEqual(names(self.ev(want=fx.HEAD)), [])

    def test_trigger_conflict(self):
        self.assertEqual(names(self.ev(mergeable="CONFLICTING", mergeStateStatus="DIRTY")), ["CONFLICT"])
        self.assertEqual(names(self.ev(mergeable="UNKNOWN", mergeStateStatus="DIRTY")), ["CONFLICT"])
        self.assertNotIn("CONFLICT", names(self.ev(mergeStateStatus="BEHIND")))  # behind is never a trigger
        self.assertNotIn("CONFLICT", names(self.ev(mergeStateStatus="BLOCKED")))

    def test_trigger_check_required_always(self):
        red = [check_run("req", conclusion="FAILURE", required=True), check_run("adv", conclusion="FAILURE")]
        self.assertEqual(names(self.ev(contexts=red)), ["CHECK"])
        self.assertEqual(names(self.ev(contexts=red, bl=baseline(red=["req"]))), ["CHECK"])
        self.assertEqual(names(self.ev(contexts=[check_run("req", required=True), check_run("adv", conclusion="FAILURE")])), [])

    def test_all_mode_preexisting_red_no_trigger(self):
        red = [check_run("cov", conclusion="FAILURE"), check_run("ok")]
        self.assertEqual(names(self.ev(contexts=red, bl=baseline(red=["cov"]))), [])
        # the positive control: a red name the baseline did not know does trigger
        self.assertEqual(names(self.ev(contexts=red + [check_run("new", conclusion="FAILURE")], bl=baseline(red=["cov"]))), ["CHECK"])
        # no baseline: all-mode red is only a count on the line
        self.assertEqual(names(self.ev(contexts=red)), [])

    def test_trigger_review_new_review_id_needs_baseline(self):
        h = Handler(pr_script(core()))
        h.script["reviews"] = [[[fx.review(7), fx.review(8, login="example-user", utype="User")]]]
        f = prwatch.read_pr(fx.REPO, 1, h, sleep=fx.Sleeper())
        ev = self.ev(f, bl=baseline(review_ids=[7]))
        self.assertEqual(names(ev), ["REVIEW"])  # id 8 is the author's reply: it still counts as new
        self.assertIn("1 new review", ev["triggers"][0][1])
        self.assertEqual(ev["since"], ["REVIEW"])
        self.assertEqual(names(self.ev(f, bl=baseline(review_ids=[7, 8]))), [])
        self.assertEqual(names(self.ev(f)), [])  # no baseline: the since parts are off
        self.assertEqual(names(self.ev(f, bl=baseline(head="d" * 40, review_ids=[]))), [])  # another head: off

    def test_trigger_review_new_human_comment(self):
        cs = [fx.comment(10), fx.comment(11, typename="Bot", login="x[bot]"), fx.comment(12, body="/x"), fx.comment(13)]
        ev = self.ev(bl=baseline(last_comment_id=10), comments=cs)
        self.assertEqual(names(ev), ["REVIEW"])
        self.assertIn("1 new comment", ev["triggers"][0][1])
        self.assertEqual(names(self.ev(bl=baseline(last_comment_id=13), comments=cs)), [])
        self.assertEqual(names(self.ev(comments=cs)), [])

    def test_trigger_review_levels_need_no_baseline(self):
        self.assertEqual(names(self.ev(reviewDecision="CHANGES_REQUESTED")), ["REVIEW"])
        ev = self.ev(threads=[False, True, False])
        self.assertEqual(names(ev), ["REVIEW"])
        self.assertIn("unresolved=2", ev["triggers"][0][1])
        self.assertEqual(ev["since"], [])  # levels are not "since" parts: a re-arm does not discard them
        self.assertEqual(names(self.ev(threads=[True])), [])

    def test_trigger_ejected(self):
        self.assertEqual(names(self.ev(mergeQueueEntry={"state": "UNMERGEABLE"})), ["EJECTED"])
        self.assertEqual(names(self.ev(mergeQueueEntry={"state": "QUEUED"})), [])
        removed = [("removed", "2026-11-23T08:00:00Z")]
        f = facts(core(mergeable="CONFLICTING", queue=removed), core(mergeable="CONFLICTING", queue=removed))
        after_arm = baseline(armed_at="2026-11-23T07:00:00Z")
        before_arm = baseline(armed_at="2026-11-23T09:00:00Z")
        self.assertIn("EJECTED", names(self.ev(f, bl=after_arm)))
        self.assertNotIn("EJECTED", names(self.ev(f, bl=before_arm)))
        self.assertNotIn("EJECTED", names(self.ev(f)))  # no baseline: queue=left, no trigger

    def test_trigger_order(self):
        f = facts(state="OPEN", mergeable="CONFLICTING", mergeStateStatus="DIRTY", reviewDecision="CHANGES_REQUESTED",
                  contexts=[check_run("r", conclusion="FAILURE", required=True)], mergeQueueEntry={"state": "UNMERGEABLE"})
        self.assertEqual(names(self.ev(f, want="d" * 7)), ["HEAD", "CONFLICT", "CHECK", "REVIEW", "EJECTED"])

    def test_flags(self):
        ev = self.ev(bl=baseline())
        self.assertEqual(ev["flags"], ["checks=none"])
        f = facts(core(headRepository=None, mergeable="UNKNOWN", mergeStateStatus="UNKNOWN"))
        flags = self.ev(f, bl=baseline(head="d" * 40))["flags"]
        for want in ("checks=none", "head-arrived=unknown", "mergeable=unknown", "baseline=other-head"):
            self.assertIn(want, flags)
        flags = self.ev()["flags"]
        self.assertIn("baseline=none (review and comment triggers are off)", flags)
        self.assertNotIn("baseline=other-head", flags)
        self.assertNotIn("checks=none", self.ev(contexts=[check_run("a")])["flags"])
        h = Handler(pr_script(core())); f = prwatch.read_pr(fx.REPO, 1, h, sleep=fx.Sleeper())
        f["queue"]["unknown"] = True
        self.assertIn("queue=unknown", self.ev(f)["flags"])


NOW_ISO = prwatchstate.iso(NOW)


class CliCase(Scratch):
    """Runs bin/orch-pr-watch as a subprocess with a fake `gh` first on PATH, HOME and CLAUDE_CONFIG_DIR in scratch."""

    def setUp(self):
        Scratch.setUp(self)
        self.bin = self.d("bin")
        os.makedirs(self.bin)
        gh = os.path.join(self.bin, "gh")
        with open(gh, "w") as fh:
            fh.write("#!%s\nimport sys\nsys.path.insert(0, %r)\nimport fakegh\nfakegh.main()\n" % (sys.executable, HERE))
        os.chmod(gh, 0o755)
        self.fake = self.d("fake")
        os.makedirs(self.fake)
        self.home = self.d("home")
        self.state = self.d("state")
        self.set_script(fx.default_script())

    def set_script(self, script):
        for f in os.listdir(self.fake):
            os.unlink(os.path.join(self.fake, f))
        with open(os.path.join(self.fake, "script.json"), "w") as fh:
            json.dump(script, fh)

    def calls(self):
        path = os.path.join(self.fake, "calls.log")
        return slurp(path).splitlines() if os.path.exists(path) else []

    def env(self, **extra):
        env = {"PATH": self.bin + os.pathsep + os.environ["PATH"], "HOME": self.d("h"), "CLAUDE_CONFIG_DIR": self.d("cfg"),
               "FAKE_GH_DIR": self.fake, "ORCH_PR_WATCH_TEST_SPACING": "0", "ORCH_PR_WATCH_TEST_QUEUE_WAIT": "0",
               "ORCH_PR_WATCH_TEST_NOW": str(NOW)}
        env.update(extra)
        return env

    def cli(self, *args, **env):
        p = subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, env=self.env(**env),
                           cwd=self.tmp, timeout=60)
        return p.returncode, p.stdout, p.stderr

    def one(self, *extra, **env):
        return self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state, *extra, **env)

    def store(self, n=1):
        return prwatchstate.Store(self.state, None, fx.REPO, n)


class CliOneShotTests(CliCase):
    def test_line1_and_line2_exact(self):
        s = self.store()
        s.arm(fx.HEAD, [7], 0, ["lint"], NOW - 3 * 3600)
        s.record_read("default", {"head": "aaaaaaa", "checks": "none"}, NOW - 120)
        script = fx.default_script()
        script["core"] = [core(contexts=[check_run("lint", conclusion="FAILURE"), check_run("ok")], threads=[False],
                               requests=[("copilot-pull-request-reviewer", "2026-11-23T09:30:00Z", "Bot")])]
        script["reviews"] = [[[fx.review(7, at="2026-11-23T09:20:00Z"), fx.review(8, at="2026-11-23T10:00:00Z")]]]
        self.set_script(script)
        code, out, err = self.one()
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], "PR example-org/example-repo#1 head=aaaaaaa state=OPEN merged=- mergeable=MERGEABLE mss=CLEAN "
                         "base=ccccccc checks=all src=rollup unseen=0 total=2 passing=1 pending=0 failing=1 red=lint all-total=2 all-pending=0 all-failing=1 unresolved=1 queue=none "
                         "baseline=3h read=2m watch=unrecorded")
        self.assertEqual(lines[1], "review=copilot-pull-request-reviewer[bot]:COMMENTED@aaaaaaa submitted=2026-11-23T10:00:00Z "
                         "requested=2026-11-23T09:30:00Z head-arrived=2026-11-23T09:00:00Z commits-after=0 body=100 "
                         "new-since-baseline=1/0")
        self.assertEqual(lines[2], "TRIGGER REVIEW 1 new review, unresolved=1")
        self.assertTrue(any(l.startswith("CHANGE checks") for l in lines))

    def test_review_none_line2(self):
        self.store().arm(fx.HEAD, [], 0, [], NOW)
        code, out, _ = self.one()
        self.assertEqual(out.splitlines()[1], "review=none requested=- requested-by=- head-arrived=2026-11-23T09:00:00Z "
                         "new-since-baseline=0/0")

    def test_review_none_line2_names_the_request(self):
        self.store().arm(fx.HEAD, [], 0, [], NOW)
        script = fx.default_script()
        script["core"] = [core(requests=[("copilot-pull-request-reviewer", "2026-11-23T09:30:00Z", "Bot")])]
        self.set_script(script)
        code, out, err = self.one()
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines()[1], "review=none requested=2026-11-23T09:30:00Z "
                         "requested-by=copilot-pull-request-reviewer head-arrived=2026-11-23T09:00:00Z new-since-baseline=0/0")

    def test_review_none_line2_team_without_slug_is_cleaned(self):
        self.store().arm(fx.HEAD, [], 0, [], NOW)
        script = fx.default_script()
        script["core"] = [core(requests=[("Core Reviewers", "2026-11-23T09:30:00Z", "Team")])]
        self.set_script(script)
        code, out, err = self.one()
        self.assertEqual(code, 0, err)
        self.assertIn(" requested-by=Core_Reviewers head-arrived=", out.splitlines()[1])

    def test_first_read_no_change_lines_then_per_reader(self):
        self.assertFalse([l for l in self.one("--reader", "seat")[1].splitlines() if l.startswith("CHANGE")])
        script = fx.default_script()
        script["core"] = [core(contexts=[check_run("a", conclusion="FAILURE")])]
        self.set_script(script)
        seat = self.one("--reader", "seat")[1]
        orch = self.one("--reader", "orch")[1]
        self.assertIn("CHANGE checks none -> all", seat)  # seat saw 'none' before
        self.assertNotIn("CHANGE", orch)  # orch's first read: nothing to compare with
        self.assertNotIn("CHANGE", self.one("--reader", "seat")[1])  # and now seat's previous read is the new one

    def test_exit_zero_with_triggers_and_flags_printed(self):
        script = fx.default_script()
        script["core"] = [core(reviewDecision="CHANGES_REQUESTED")]
        self.set_script(script)
        code, out, _ = self.one()
        self.assertEqual(code, 0)
        self.assertIn("TRIGGER REVIEW changes-requested", out)
        self.assertIn("! checks=none", out)
        self.assertIn("! baseline=none (review and comment triggers are off)", out)
        self.assertIn("new-since-baseline=-", out)

    def test_sanitised_names(self):
        script = fx.default_script()
        script["core"] = [core(contexts=[check_run("bad\nname " + "x" * 80, conclusion="FAILURE")])]
        self.set_script(script)
        _, out, _ = self.one()
        red = [w for w in out.splitlines()[0].split() if w.startswith("red=")][0]
        self.assertEqual(red, "red=bad_name_" + "x" * 51)
        self.assertEqual(len(red), 4 + 60)

    def test_red_names_capped(self):
        script = fx.default_script()
        script["core"] = [core(contexts=[check_run("c%d" % i, conclusion="FAILURE") for i in range(8)])]
        self.set_script(script)
        self.assertIn("red=c0,c1,c2,c3,c4+3 ", self.one()[1])

    def test_exit4_gh_fail_nothing_recorded(self):
        script = fx.default_script()
        script["core"] = [{"_fail": {"rc": 1, "stderr": "HTTP 502\nbad gateway"}}]
        self.set_script(script)
        code, out, _ = self.one()
        self.assertEqual((code, out), (4, "PR example-org/example-repo#1 GH-FAIL HTTP_502_bad_gateway\n"))
        self.assertFalse(os.path.exists(self.store().path))

    def test_exit4_parse_fail(self):
        resp = core()
        del resp["data"]["repository"]["pullRequest"]["mergeable"]
        script = fx.default_script()
        script["core"] = [resp]
        self.set_script(script)
        code, out, _ = self.one()
        self.assertEqual((code, out), (4, "PR example-org/example-repo#1 PARSE-FAIL pullRequest.mergeable\n"))
        self.assertFalse(os.path.exists(self.store().path))

    def test_exit2_usage(self):
        for head in ("abc", "xyz1234", "a" * 41):
            self.assertEqual(self.cli("1", "--head", head, "--repo", fx.REPO, "--state-dir", self.state)[0], 2, head)
        self.assertEqual(self.cli("1", "--repo", fx.REPO, "--state-dir", self.state)[0], 2)
        self.assertEqual(self.cli("0", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state)[0], 2)
        self.assertEqual(self.calls(), [])

    def test_exit2_unsafe_repo_and_bad_numbers(self):
        # a host-shaped repo (`gh --repo` would aim at `h`) is refused like a path-shaped one
        for repo in ("../x", "x/..", "./x", "x/.", "git@h:x/r", "h:x/r", "-x/r"):
            code, _, err = self.cli("1", "--head", fx.HEAD, "--repo", repo, "--state-dir", self.state)
            self.assertEqual(code, 2, repo)
        for flag, value in (("--interval", "-5"), ("--max-gh-fails", "0"), ("--max-minutes", "-1")):
            code, _, err = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state, "--watch", flag, value)
            self.assertEqual(code, 2, flag)
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(self.state))

    def test_no_state_home_exit2_names_flag(self):
        code, out, err = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO)
        self.assertEqual(code, 2)
        self.assertIn("--state-dir", err)

    def test_uppercase_head_is_lowered(self):
        self.assertEqual(self.cli("1", "--head", fx.HEAD.upper(), "--repo", fx.REPO, "--state-dir", self.state)[0], 0)

    def test_repo_from_repoid_and_no_default(self):
        repo = self.d("work")
        os.makedirs(repo)
        git(repo, "init", "-q")
        git(repo, "remote", "add", "origin", "https://github.com/Example-Org/Example-Repo.git")
        p = subprocess.run([sys.executable, CLI, "1", "--head", fx.HEAD, "--state-dir", self.state], cwd=repo,
                           capture_output=True, text=True, env=self.env())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("PR example-org/example-repo#1 "))
        bare = self.d("bare")
        os.makedirs(bare)
        git(bare, "init", "-q")
        p = subprocess.run([sys.executable, CLI, "1", "--head", fx.HEAD, "--state-dir", self.state], cwd=bare,
                           capture_output=True, text=True, env=self.env())
        self.assertEqual(p.returncode, 2)
        self.assertIn("--repo", p.stderr)

    def test_non_github_host_na(self):
        repo = self.d("work")
        os.makedirs(repo)
        git(repo, "init", "-q")
        git(repo, "remote", "add", "origin", "https://git.example.net/some-org/some-repo.git")
        self.set_script(fx.default_script())
        p = subprocess.run([sys.executable, CLI, "1", "--head", fx.HEAD, "--state-dir", self.state], cwd=repo,
                           capture_output=True, text=True, env=self.env())
        self.assertEqual((p.returncode, p.stdout), (0, "PR #%d n/a (forge not supported)\n! forge=not-supported\n" % 1))
        self.assertEqual(self.calls(), [])

    def test_the_log_has_every_printed_line(self):
        _, out, _ = self.one()
        logged = slurp(self.store().log_path).splitlines()
        self.assertEqual([l.split(" ", 1)[1] for l in logged], out.splitlines())

    def test_watch_field_states(self):
        s = self.store()
        pid_live = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (pid_live.kill(), pid_live.wait()))
        s.watch_started(pid_live.pid, fx.HEAD, NOW - 600, NOW + 100)
        self.assertIn("watch=running 10m", self.one()[1])
        s.watch_started(pid_live.pid, fx.HEAD, NOW - 7200, NOW - 3600)  # alive, heartbeat long overdue
        out = self.one()[1]
        self.assertIn("watch=silent 2h", out)
        self.assertIn("! watch=silent 2h", out)
        s.watch_started(2 ** 22 + 99, fx.HEAD, NOW - 600, NOW + 100)  # a dead pid with no exit
        self.assertIn("watch=exited UNKNOWN 10m ago", self.one()[1])
        s.watch_exited(2 ** 22 + 99, "REVIEW", NOW - 60)
        self.assertIn("watch=exited REVIEW 1m ago", self.one()[1])

    def test_baseline_none_names_the_other_home(self):
        records, data = self.d("rec"), self.d("data")
        os.makedirs(records)
        prwatchstate.Store(os.path.join(data, "pr-watch"), None, fx.REPO, 1).arm(fx.HEAD, [], 0, [], NOW)
        code, out, _ = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--dir", records, "--data-dir", data)
        self.assertEqual(code, 0)
        self.assertIn("! baseline=none (review and comment triggers are off); a state file for this PR exists in the plugin data dir", out)
        code, out, _ = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--dir", records, "--data-dir", self.d("empty"))
        self.assertNotIn("plugin data dir", out)
        self.assertTrue(os.path.exists(os.path.join(records, "watch", "example-org", "example-repo", "pr-1.json")))


class CliArmTests(CliCase):
    def comment_script(self, *cs, **kw):
        script = fx.default_script()
        script["core"] = [core(comments=list(cs), **kw)]
        self.set_script(script)

    def test_first_arm_arms_and_prefixes_line_one(self):
        self.comment_script(fx.comment(10))
        code, out, _ = self.one("--arm")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("ARMED PR example-org/example-repo#1 head=aaaaaaa "))
        b = self.store().load()["baseline"]
        self.assertEqual((b["head"], b["last_comment_id"]), (fx.HEAD, 10))
        self.assertNotIn("TRIGGER", out)

    def test_review_level_based_until_rearm(self):
        self.comment_script()
        self.one("--arm")
        self.comment_script(fx.comment(11, body="please do not merge yet"))
        seat = self.one("--reader", "seat")[1]
        orch = self.one("--reader", "orch")[1]
        for out in (seat, orch):  # a read does not consume the trigger
            self.assertIn("TRIGGER REVIEW 1 new comment", out)
        code, out, _ = self.one("--arm")
        self.assertEqual(code, 0)
        self.assertIn("NOT ARMED unhandled 1 new comment; --rearm to acknowledge", out)
        self.assertFalse(out.startswith("ARMED"))
        self.assertEqual(self.store().load()["baseline"]["last_comment_id"], 0)  # the old baseline stands
        self.assertIn("TRIGGER REVIEW", self.one("--reader", "orch")[1])
        code, out, _ = self.one("--rearm")
        self.assertTrue(out.startswith("ARMED "))
        self.assertNotIn("TRIGGER", out)
        self.assertEqual(self.store().load()["baseline"]["last_comment_id"], 11)
        for reader in ("seat", "orch"):
            self.assertNotIn("TRIGGER", self.one("--reader", reader)[1])

    def test_arm_over_unhandled_level_trigger_still_arms(self):
        self.comment_script()
        self.one("--arm")
        self.comment_script(threads=[False])
        code, out, _ = self.one("--arm")
        self.assertTrue(out.startswith("ARMED "))  # unresolved threads are levels: a re-arm does not discard them
        self.assertIn("TRIGGER REVIEW unresolved=1", out)

    def test_arm_refused_head_moved(self):
        self.comment_script(headRefOid="d" * 40, commits=["d" * 40])
        for flag in ("--arm", "--rearm"):
            code, out, err = self.one(flag)
            self.assertEqual(code, 2)
            self.assertIn("NOT ARMED head moved: head=ddddddd wanted=aaaaaaa", out)
        self.assertIsNone(self.store().load()["baseline"])

    def test_since_off_for_other_head(self):
        self.comment_script()
        self.one("--arm")
        self.comment_script(fx.comment(11), headRefOid="d" * 40, commits=["d" * 40])
        code, out, _ = self.cli("1", "--head", "d" * 7, "--repo", fx.REPO, "--state-dir", self.state)
        self.assertNotIn("TRIGGER REVIEW", out)
        self.assertIn("baseline=other-head", out.splitlines()[0])
        self.assertIn("! baseline=other-head", out)
        self.assertIn("new-since-baseline=-", out)

    def test_arm_records_red_names_so_all_mode_red_is_not_new(self):
        script = fx.default_script()
        script["core"] = [core(contexts=[check_run("cov", conclusion="FAILURE")])]
        self.set_script(script)
        self.one("--arm")
        self.assertEqual(self.store().load()["baseline"]["red"], ["cov"])
        self.assertNotIn("TRIGGER CHECK", self.one()[1])


import select
import signal
import time


class ArmNoteTests(unittest.TestCase):
    """`arm_note`: an arm that nothing keeps watching says so on its own line."""

    NO_WATCHER = "armed with no watcher: run --watch"
    HEAD = "a" * 40

    def rec(self, head):
        return {"pid": 4242, "head": head}

    def test_table(self):
        note = prwatchcycle.arm_note
        for view in ("exited GREEN 16s ago", "unrecorded", "running green 3m", "running review 3m", "silent 2m"):
            with self.subTest(view):
                self.assertEqual(note(True, view, self.rec(self.HEAD), self.HEAD), self.NO_WATCHER)
                self.assertIsNone(note(False, view, self.rec(self.HEAD), self.HEAD))
        self.assertIsNone(note(True, "running 3m", self.rec(self.HEAD), self.HEAD))  # control: a live watcher on this head
        self.assertIsNone(note(True, "running 3m", self.rec("a" * 7), self.HEAD))  # a prefix is the same head
        self.assertEqual(note(True, "running 3m", self.rec("b" * 40), self.HEAD),
                         "armed on aaaaaaa, the watcher is on bbbbbbb: run --watch on this head")
        self.assertIsNone(note(False, "running 3m", self.rec("b" * 40), self.HEAD))
        self.assertIsNone(note(True, "running 3m", {"pid": 4242}, self.HEAD))  # an old record with no head: no claim


class CliArmNoteTests(CliCase):
    NO_WATCHER = "! armed with no watcher: run --watch"

    def live_watcher(self, head, until="any"):
        self.store().watch_started(os.getpid(), head, NOW, NOW + 400, until)  # this test's pid: alive for the CLI's check

    def test_a_one_shot_arm_or_rearm_with_no_watcher_says_so(self):
        for flag in ("--arm", "--rearm"):
            with self.subTest(flag):
                os.path.exists(self.state) and shutil.rmtree(self.state)
                code, out, err = self.one(flag)
                self.assertEqual(code, 0, err)
                self.assertTrue(out.startswith("ARMED "), out)
                self.assertIn(self.NO_WATCHER, out.splitlines())

    def test_a_live_watcher_on_another_head_is_named(self):
        self.live_watcher("b" * 40)
        code, out, err = self.one("--arm")
        self.assertEqual(code, 0, err)
        self.assertIn("! armed on aaaaaaa, the watcher is on bbbbbbb: run --watch on this head", out.splitlines())

    def test_a_live_watcher_on_this_head_and_a_plain_read_print_no_note(self):
        self.live_watcher(fx.HEAD)
        out = self.one("--arm")[1]
        self.assertIn("watch=running", out)  # control: the watcher is seen
        self.assertNotIn("armed with no watcher", out)
        self.assertNotIn("the watcher is on", out)
        shutil.rmtree(self.state)
        out = self.one()[1]  # a read that arms nothing
        self.assertNotIn("armed with no watcher", out)

    def test_a_watch_run_that_arms_prints_no_such_note(self):
        s = fx.default_script()
        s["core"] = [core(state="MERGED", mergedAt="2026-11-23T01:00:00Z")]
        self.set_script(s)
        code, out, err = self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state, "--watch",
                                  "--interval", "0", "--arm")
        self.assertEqual(code, 10, err)
        self.assertTrue(out.startswith("ARMED "), out)  # control: it did arm
        self.assertNotIn("armed with no watcher", out)


class WatchCase(CliCase):
    def watch(self, *extra, **env):
        return self.cli("1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state, "--watch", "--interval", "0",
                        *extra, **env)

    def armed(self, **kw):
        self.store().arm(fx.HEAD, kw.get("review_ids", []), kw.get("last_comment_id", 0), kw.get("red", []), NOW)

    def script_core(self, *cores, **extra):
        s = fx.default_script()
        s["core"] = list(cores)
        s.update(extra)
        self.set_script(s)

    def final(self, out):
        return [l for l in out.splitlines() if l.startswith("PR-WATCH ")]

    def spawn(self, *extra):
        env = dict(self.env())
        return subprocess.Popen([sys.executable, CLI, "1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state,
                                 "--watch", "--interval", "600", *extra], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, cwd=self.tmp)

    def first_line(self, proc, timeout=20):
        ready, _, _ = select.select([proc.stdout], [], [], timeout)
        return proc.stdout.readline() if ready else None


class WatchTests(WatchCase):
    def test_armed_first_line(self):
        self.script_core(core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        code, out, _ = self.watch("--arm")
        self.assertEqual(code, 10)
        self.assertTrue(out.startswith("ARMED PR example-org/example-repo#1 head=aaaaaaa "))
        self.assertEqual(self.final(out), ["PR-WATCH example-org/example-repo#1 MERGED at=2026-11-23T01:00:00Z at=" + NOW_ISO])

    def test_each_trigger_exit_code(self):
        moved = core(headRefOid="d" * 40, commits=["d" * 40])
        cases = [("MERGED", 10, core(state="MERGED", mergedAt="2026-11-23T01:00:00Z")),
                 ("CONFLICT", 11, core(mergeable="CONFLICTING", mergeStateStatus="DIRTY")),
                 ("REVIEW", 12, core(threads=[False])),
                 ("CHECK", 13, core(contexts=[check_run("r", conclusion="FAILURE", required=True)])),
                 ("EJECTED", 14, core(mergeQueueEntry={"state": "UNMERGEABLE"})),
                 ("CLOSED", 15, core(state="CLOSED")),
                 ("HEAD", 16, moved)]
        for name, want, resp in cases:
            self.armed()
            self.script_core(resp)
            code, out, err = self.watch()
            self.assertEqual(code, want, "%s: %s %s" % (name, out, err))
            self.assertIn("PR-WATCH example-org/example-repo#1 %s " % name, self.final(out)[0])
            self.assertEqual(self.store().load()["watch"]["trigger"], name)

    def test_quiet_pr_keeps_reading_then_timeout_20(self):
        self.armed()
        self.script_core(core())
        code, out, _ = self.watch("--max-minutes", "0")
        self.assertEqual(code, 20)
        self.assertIn(" TIMEOUT ", self.final(out)[0])
        self.assertEqual(self.store().load()["watch"]["trigger"], "TIMEOUT")

    def test_bounded_loop_reads_again_and_prints_only_changes(self):
        self.armed()
        a, b = core(contexts=None), core(contexts=[check_run("x")])
        self.script_core(a, a, b)  # read 1 uses two core calls (the mergeable confirm); read 2 sees the checks
        code, out, _ = self.watch(ORCH_PR_WATCH_TEST_MAX_READS="3")
        self.assertEqual(code, 20)
        self.assertEqual(len([l for l in out.splitlines() if l.startswith("PR example-org")]), 1)  # line 1 once
        self.assertIn("CHANGE checks none -> all", out)
        self.assertEqual(self.calls().count([c for c in self.calls() if c.startswith("activity")][0]), 3)

    def test_retry_then_recover(self):
        self.armed()
        fail = {"_fail": {"rc": 1, "stderr": "HTTP 502"}}
        self.script_core(fail, fail, core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        code, out, _ = self.watch()
        self.assertEqual(code, 10)
        self.assertEqual(len([l for l in out.splitlines() if " RETRY " in l]), 2)
        self.assertIn("PR-WATCH example-org/example-repo#1 RETRY 1/10 HTTP_502 in 0s", out)

    def test_gh_fail_after_max(self):
        self.armed()
        self.script_core({"_fail": {"rc": 1, "stderr": "HTTP 502"}})
        code, out, _ = self.watch("--max-gh-fails", "3")
        self.assertEqual(code, 31)
        self.assertEqual(len([l for l in out.splitlines() if " RETRY " in l]), 2)
        self.assertIn(" GH-FAIL HTTP_502 ", self.final(out)[-1])
        self.assertEqual(self.store().load()["watch"]["trigger"], "GH-FAIL")

    def test_parse_fail_30_and_no_such_pr_30(self):
        self.armed()
        resp = core()
        del resp["data"]["repository"]["pullRequest"]["head"]
        self.script_core(resp)
        code, out, _ = self.watch()
        self.assertEqual(code, 30)
        self.assertIn(" PARSE-FAIL pullRequest.head ", self.final(out)[-1])
        gone = {"_fail": {"rc": 1, "stdout": json.dumps({"errors": [{"type": "NOT_FOUND"}]}), "stderr": "x"}}
        self.script_core(gone)
        code, out, _ = self.watch()
        self.assertEqual(code, 30)
        self.assertIn("PARSE-FAIL no_such_PR", out)
        self.assertEqual(len([c for c in self.calls() if c.startswith("core")]), 1)  # NOT_FOUND ends at once, no retry

    def test_watch_needs_baseline(self):
        code, out, err = self.watch()
        self.assertEqual(code, 2)
        self.assertIn("arm first", err)
        self.assertEqual(self.calls(), [])
        self.store().arm("d" * 40, [], 0, [], NOW)  # a baseline for another head is not one for this head
        self.assertEqual(self.watch()[0], 2)

    def test_watch_rearm_over_unhandled_trigger(self):
        self.armed()
        self.script_core(core(comments=[fx.comment(11, body="please wait")]))
        code, out, _ = self.watch("--arm")
        self.assertEqual(code, 12)
        self.assertIn("NOT ARMED unhandled 1 new comment; --rearm to acknowledge", out)
        self.assertFalse(out.startswith("ARMED"))
        self.assertEqual(self.store().load()["baseline"]["last_comment_id"], 0)
        code, out, _ = self.watch("--rearm", ORCH_PR_WATCH_TEST_MAX_READS="1")  # arms: the comment is now handled
        self.assertEqual(code, 20)
        self.assertEqual(self.store().load()["baseline"]["last_comment_id"], 11)

    def test_arm_refused_when_head_moved_exit_2(self):
        self.script_core(core(headRefOid="d" * 40, commits=["d" * 40]))
        code, out, _ = self.watch("--arm")
        self.assertEqual(code, 2)
        self.assertIn("NOT ARMED head moved", out)

    def test_prev_watch_on_line_one(self):
        s = self.store()
        self.armed()
        s.watch_started(4242, fx.HEAD, NOW - 7200, NOW - 7000)
        s.watch_exited(4242, "REVIEW", NOW - 1800)
        self.script_core(core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        _, out, _ = self.watch()
        self.assertIn(" prev-watch=exited REVIEW 30m ago", out.splitlines()[0])

    def test_watch_record_exited_seen_by_another_reader(self):
        self.armed()
        self.script_core(core(threads=[False]))
        self.assertEqual(self.watch()[0], 12)
        code, out, _ = self.one("--reader", "orch")
        self.assertIn("watch=exited REVIEW 0s ago", out)

    def test_second_watcher_refused_and_record_untouched(self):
        self.armed()
        other = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        self.store().watch_started(other.pid, fx.HEAD, NOW - 60, NOW + 600)
        self.script_core(core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        code, out, err = self.watch()
        self.assertEqual(code, 2)
        self.assertIn(str(other.pid), err)
        self.assertEqual(self.store().load()["watch"]["pid"], other.pid)
        self.assertEqual(self.calls(), [])

    def test_stale_heartbeat_does_not_block_a_new_watcher(self):
        self.armed()
        other = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        self.store().watch_started(other.pid, fx.HEAD, NOW - 7200, NOW - 3600)
        self.script_core(core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        self.assertEqual(self.watch()[0], 10)


class WatchUntilReviewTests(WatchCase):
    def until(self, *extra, **env):
        return self.watch("--until", "review", *extra, **env)

    def reviews(self, *rs):
        s = fx.default_script()
        s["reviews"] = [[list(rs)]]
        self.set_script(s)

    def test_until_review_already_landed_needs_no_baseline(self):
        self.reviews(fx.review(1, at="2026-11-23T10:00:00Z"))
        code, out, _ = self.until()
        self.assertEqual(code, 12)
        self.assertIn(" REVIEW review copilot-pull-request-reviewer[bot]@aaaaaaa submitted=2026-11-23T10:00:00Z", self.final(out)[0])
        self.assertIsNone(self.store().load()["baseline"])

    def test_until_review_ignores_unresolved_and_waits(self):
        s = fx.default_script()
        s["core"] = [core(threads=[False])]
        self.set_script(s)
        code, out, _ = self.until(ORCH_PR_WATCH_TEST_MAX_READS="2")
        self.assertEqual(code, 20)
        self.assertEqual(len([c for c in self.calls() if c.startswith("activity")]), 2)

    def test_until_review_head_arrived_unknown_exit_2(self):
        s = fx.default_script()
        s["activity"] = [[]]
        s["reviews"] = [[[fx.review(1, at="2026-11-23T10:00:00Z")]]]
        self.set_script(s)
        code, out, _ = self.until()
        self.assertEqual(code, 2)
        self.assertIn("CANNOT-PIN head-arrived unknown", self.final(out)[-1])

    def test_until_review_no_request_event_still_ends(self):
        self.reviews(fx.review(1, at="2026-11-23T09:00:01Z"))
        self.assertEqual(self.until()[0], 12)

    def test_until_review_waits_for_a_request_that_came_after(self):
        s = fx.default_script()
        s["core"] = [core(requests=[("copilot-pull-request-reviewer", "2026-11-23T10:30:00Z", "Bot")])]
        s["reviews"] = [[[fx.review(1, at="2026-11-23T10:00:00Z")]]]
        self.set_script(s)
        self.assertEqual(self.until(ORCH_PR_WATCH_TEST_MAX_READS="1")[0], 20)

    def test_until_review_older_commit_does_not_end(self):
        self.reviews(fx.review(1, commit=fx.OLD, at="2026-11-23T10:00:00Z"))
        code, out, _ = self.until(ORCH_PR_WATCH_TEST_MAX_READS="1")
        self.assertEqual(code, 20)
        self.assertIn("commits-after=gone", out)

    def test_until_review_author_reply_does_not_end(self):
        self.reviews(fx.review(1, login="example-user", utype="User", at="2026-11-23T10:00:00Z"))
        self.assertEqual(self.until(ORCH_PR_WATCH_TEST_MAX_READS="1")[0], 20)

    def test_until_review_ends_on_terminal_and_head(self):
        s = fx.default_script()
        s["core"] = [core(state="MERGED", mergedAt="2026-11-23T01:00:00Z")]
        self.set_script(s)
        self.assertEqual(self.until()[0], 10)
        s["core"] = [core(headRefOid="d" * 40, commits=["d" * 40])]
        self.set_script(s)
        self.assertEqual(self.until()[0], 16)

    def test_reviewer_prefix_applies(self):
        self.reviews(fx.review(1, login="someone-else", utype="User", at="2026-11-23T10:00:00Z"))
        self.assertEqual(self.until("--reviewer", "copilot", ORCH_PR_WATCH_TEST_MAX_READS="1")[0], 20)
        self.assertEqual(self.until("--reviewer", "someone", ORCH_PR_WATCH_TEST_MAX_READS="1")[0], 12)


class WatchSignalTests(WatchCase):
    def quiet(self):
        self.armed()
        self.script_core(core())

    def test_armed_line_before_exit(self):
        self.quiet()
        proc = self.spawn("--rearm")
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close(), proc.stderr.close()))
        line = self.first_line(proc)
        self.assertIsNotNone(line, "no output while the watcher runs: stdout is block-buffered")
        self.assertTrue(line.startswith("ARMED PR example-org/example-repo#1 "), line)
        self.assertIsNone(proc.poll())
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=20), 143)

    def test_buffering_control_sees_nothing_without_the_fix(self):
        # the harness can tell: a child that prints one line and sleeps, without line buffering, shows nothing
        child = subprocess.Popen([sys.executable, "-c", "import time; print('hello'); time.sleep(5)"],
                                 stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (child.kill(), child.wait(), child.stdout.close()))
        self.assertIsNone(self.first_line(child, timeout=1))

    def test_sigterm_sigint_sighup_record_stopped(self):
        for sig, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129)):
            self.quiet()
            proc = self.spawn()
            self.assertIsNotNone(self.first_line(proc), sig)
            proc.send_signal(sig)
            self.assertEqual(proc.wait(timeout=20), code, sig)
            proc.stdout.close()
            proc.stderr.close()
            w = self.store().load()["watch"]
            self.assertEqual((w["trigger"], w["exited"] is not None), ("STOPPED", True), sig)

    def test_signal_handler_does_not_deadlock(self):
        # Signalled while another process holds the state lock, the watcher stops and finishes once the lock is free.
        # The first line is written after the handlers are installed, so the signal cannot land before them; the exit
        # record needs the lock, so the watcher cannot have exited while we hold it.
        import fcntl
        self.quiet()
        proc = self.spawn("--rearm")
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close(), proc.stderr.close()))
        self.assertIsNotNone(self.first_line(proc), "no first line: the handlers may not be installed")
        fd = os.open(os.path.join(self.state, "pr-watch.lock"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            proc.send_signal(signal.SIGTERM)
            time.sleep(0.5)
            self.assertIsNone(proc.poll())  # its exit record is waiting on our lock
        finally:
            os.close(fd)  # releases the lock
        self.assertEqual(proc.wait(timeout=20), 143)
        w = self.store().load()["watch"]
        self.assertEqual((w["trigger"], w["exited"] is not None), ("STOPPED", True))


class WatchStopWaitTests(WatchCase):
    """The stop signal only sets a flag, so every wait in the loop must watch it: a stop during one ends the watch in
    seconds, not when the wait runs out."""

    def stopped_within(self, proc, seconds):
        start = time.monotonic()
        code = proc.wait(timeout=seconds + 30)
        elapsed = time.monotonic() - start
        proc.stdout.close()
        proc.stderr.close()
        w = self.store().load()["watch"]
        return code, elapsed < seconds, w["trigger"]

    def test_stop_during_the_mergeability_wait_of_a_read(self):
        # UNKNOWN mergeability makes the read wait SPACING seconds between rereads (60 s here) before any line prints
        self.armed()
        self.script_core(core(mergeable="UNKNOWN", mergeStateStatus="UNKNOWN"))
        env = dict(self.env(), ORCH_PR_WATCH_TEST_SPACING="30")
        proc = subprocess.Popen([sys.executable, CLI, "1", "--head", fx.HEAD, "--repo", fx.REPO, "--state-dir", self.state,
                                 "--watch", "--interval", "600"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, cwd=self.tmp)
        self.addCleanup(lambda: (proc.poll() is None and (proc.kill(), proc.wait())))
        give_up = time.monotonic() + 20
        while not any(c.startswith("core ") for c in self.calls()) and time.monotonic() < give_up:
            time.sleep(0.05)  # polls the fake gh's call log: no event to wait on across the process boundary
        self.assertTrue(any(c.startswith("core ") for c in self.calls()), "the first read never started")
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.stopped_within(proc, 10), (143, True, "STOPPED"))

    def test_stop_during_the_retry_wait(self):
        self.armed()
        self.script_core({"_fail": {"rc": 1, "stderr": "HTTP 502"}})
        proc = self.spawn()
        self.addCleanup(lambda: (proc.poll() is None and (proc.kill(), proc.wait())))
        line = self.first_line(proc)
        self.assertIn(" RETRY 1/10 ", line or "")  # then it waits min(600 x 2, 300) s
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.stopped_within(proc, 10), (143, True, "STOPPED"))


# --- a permanent `gh` failure ends the watch at once -----------------------------------------------------------------
# REAL fixtures (fixtures/prwatch/gh-failures-real.json) are the 401 and not-logged-in forms captured from gh 2.105.0; every
# other failure class below is SYNTHETIC: the forms are from gh's documented behaviour, not probed.

REAL = fx.load("gh-failures-real.json")
ARGV = {"core": ["api", "graphql", "-f", "query=x"], "activity": ["api", "repos/o/r/activity?ref=r"],
        "reviews": ["api", "--paginate", "--slurp", "repos/o/r/pulls/1/reviews"]}
SSO_BODY = "HTTP 403 SSO Bad credentials gh auth login"


def gh_fail(kind, rc=1, stdout="", stderr=""):
    return prwatch.gh_json(ARGV[kind], Handler({kind: [{"_fail": {"rc": rc, "stdout": stdout, "stderr": stderr}}]}))


def perm_cases():
    """(label, rc, stdout, stderr): each must raise GhPermanentFail on every kind."""
    jb = json.dumps
    real = REAL["badtoken"]
    return [
        ("REAL 401 graphql", real["rc"], real["graphql_stdout"], real["stderr"]),
        ("REAL 401 activity", real["rc"], real["activity_stdout"], real["stderr"]),
        ("REAL 401 reviews (slurped list)", real["rc"], real["reviews_stdout"], real["stderr"]),
        ("REAL not logged in (exit 4)", REAL["nologin"]["rc"], REAL["nologin"]["stdout"], REAL["nologin"]["stderr"]),
        ("exit 4, other stderr", 4, "", "something else entirely"),
        ("INSUFFICIENT_SCOPES", 1, jb({"errors": [{"type": "INSUFFICIENT_SCOPES", "message": "x"}]}), "gh: failed"),
        ("FORBIDDEN type", 1, jb({"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible"}]}), "gh: failed"),
        ("scopes phrase", 1, "", "Your token has not been granted the required scopes to execute this query."),
        ("SAML enforcement", 1, "", "Resource protected by organization SAML enforcement."),
        ("403 status line", 1, "", "gh: Resource not accessible by integration (HTTP 403)"),
        ("404 status line", 1, "", "gh: Not Found (HTTP 404)"),
        ("REST body status 403", 1, jb({"message": "nope", "status": "403"}), "x"),
        ("REST body status 404 int", 1, jb({"message": "nope", "status": 404}), "x"),
        ("REST list body status 401", 1, jb([{"message": "nope", "status": "401"}]), "x"),
    ]


def retry_cases():
    """(label, rc, stdout, stderr): each must raise a plain GhFail on every kind."""
    jb = json.dumps
    partial = core(comments=[fx.comment(1, body=SSO_BODY), fx.comment(2, body="x" * 3 + "401" + "y" * 4)], commits=["f401" + "0" * 36])
    partial["errors"] = [{"type": "INTERNAL", "message": "something broke"}]
    return [
        ("rate-limit 403 with message", 1, "", "gh: API rate limit exceeded for user ID 1. (HTTP 403)"),
        ("secondary rate limit", 1, "", "gh: You have exceeded a secondary rate limit. (HTTP 403)"),
        ("abuse wording", 1, "", "gh: You have triggered an abuse detection mechanism. (HTTP 403)"),
        ("try again later 403", 1, "", "gh: Maximum number of login attempts exceeded. Please try again later. (HTTP 403)"),
        ("RATE_LIMITED type", 1, jb({"errors": [{"type": "RATE_LIMITED", "message": "x"}]}), "gh: failed"),
        ("FORBIDDEN typed but rate-limit message", 1,
         jb({"errors": [{"type": "FORBIDDEN", "message": "You have exceeded a rate limit"}]}), "gh: failed"),
        ("REST body rate limit message", 1, jb({"message": "API rate limit exceeded", "status": "403"}), "x"),
        ("rate limit beats an anchored 401 line", 1, "", "gh: Bad credentials, rate limit (HTTP 401)"),
        ("502", 1, "", "gh: Bad Gateway (HTTP 502)"),
        ("HTTP_502 bare", 1, "", "HTTP 502"),
        ("429", 1, "", "gh: Too Many Requests (HTTP 429)"),
        ("moved while paging", 1, "", "head moved while paging"),
        ("403 with non-JSON stdout, no gh line", 1, "<html>blocked</html>", "blocked"),
        ("connection reset, port 54033", 1, "", "read tcp 10.0.0.5:54033->140.82.113.6:443: read: connection reset by peer"),
        ("partial data with sso/401/403 in comments and oids", 1, jb(partial), "gh: failed"),
        ("associated / sso-proxy host", 1, "", "dial tcp: lookup sso-proxy.example.com: associated no such host"),
        ("bare gh: HTTP 403", 1, "", "gh: HTTP 403"),
        ("proxy said ... (HTTP 403)", 1, "", "proxy said (HTTP 403) and closed"),
        ("upstream (HTTP 403), no gh: start", 1, "", "error: upstream (HTTP 403)"),
        ("exit 1 with only the not-logged-in text", 1, "", "To get started with GitHub CLI, please run:  gh auth login"),
        ("exit 3", 3, "", ""),
    ]


class GhClassifyTests(unittest.TestCase):
    def test_soft_permanent_classes_need_a_confirm_read(self):
        soft = [("404 line", "", "gh: Not Found (HTTP 404)"), ("REST status 404", json.dumps({"message": "x", "status": "404"}), "x"),
                ("FORBIDDEN type", json.dumps({"errors": [{"type": "FORBIDDEN"}]}), "gh: failed")]
        for label, out, err in soft:
            with self.subTest(case=label), self.assertRaises(prwatch.GhPermanentFail) as cm:
                gh_fail("activity", 1, out, err)
            self.assertTrue(cm.exception.needs_confirm, label)
        for label, rc, out, err in perm_cases():
            if label in ("404 status line", "REST body status 404 int", "FORBIDDEN type"):
                continue
            with self.subTest(case=label), self.assertRaises(prwatch.GhPermanentFail) as cm:
                gh_fail("core", rc, out, err)
            self.assertFalse(cm.exception.needs_confirm, label)

    def test_permanent_classes_on_every_kind(self):
        for kind in ("core", "activity", "reviews"):
            for label, rc, out, err in perm_cases():
                if label.startswith("REAL 401") and kind not in label and not (label == "REAL 401 graphql" and kind == "core"):
                    continue  # each REAL 401 stdout belongs to its own kind
                with self.subTest(kind=kind, case=label):
                    with self.assertRaises(prwatch.GhPermanentFail):
                        gh_fail(kind, rc, out, err)

    def test_permanent_is_a_gh_fail(self):
        with self.assertRaises(prwatch.GhFail):
            gh_fail("core", 4)

    def test_retryable_classes_on_every_kind(self):
        for kind in ("core", "activity", "reviews"):
            for label, rc, out, err in retry_cases():
                with self.subTest(kind=kind, case=label):
                    with self.assertRaises(prwatch.GhFail) as cm:
                        gh_fail(kind, rc, out, err)
                    self.assertNotIsInstance(cm.exception, prwatch.GhPermanentFail)

    def test_runner_failures_are_retryable_and_flag_gh_not_found(self):
        for raised, flag, detail in (("OSError", True, "gh not found"), ("timeout", False, "timed out")):
            with self.subTest(raised=raised):
                try:
                    prwatch.gh_json(ARGV["core"], Handler({"core": [{"_raise": raised}]}))
                except prwatch.GhFail as exc:
                    self.assertNotIsInstance(exc, prwatch.GhPermanentFail)
                    self.assertEqual((exc.not_installed, exc.detail), (flag, detail))
        try:
            gh_fail("core", 1, "", "HTTP 502")
        except prwatch.GhFail as exc:
            self.assertFalse(exc.not_installed)
        run = lambda argv, **kw: (_ for _ in ()).throw(subprocess.SubprocessError())
        with self.assertRaises(prwatch.GhFail) as cm:
            prwatch.gh_json(ARGV["core"], run)
        self.assertEqual((cm.exception.detail, cm.exception.not_installed), ("gh exit 1", False))

    def test_not_found_is_a_parse_fail_and_wins_over_forbidden(self):
        for errors in ([{"type": "NOT_FOUND"}], [{"type": "FORBIDDEN"}, {"type": "NOT_FOUND"}]):
            with self.assertRaises(prwatch.ParseFail):
                gh_fail("core", 1, json.dumps({"errors": errors}), "gh: x (HTTP 403)")

    def test_rate_limit_check_never_reads_stdout_as_text(self):
        # a retryable-looking word in a non-JSON stdout must not rescue a permanent failure
        with self.assertRaises(prwatch.GhPermanentFail):
            gh_fail("core", 1, "rate limit abuse try again temporarily", "gh: Bad credentials (HTTP 401)")

    def test_classification_runs_on_raw_text(self):
        # clean() turns spaces into `_`: a phrase matcher run after it would never match
        with self.assertRaises(prwatch.GhPermanentFail) as cm:
            gh_fail("core", 1, "", "Your token has not been granted the required scopes")
        self.assertIn("has_not_been_granted", cm.exception.detail)


class RateLimitedTests(unittest.TestCase):
    def test_words_places_and_case(self):
        for word in ("rate limit", "abuse", "try again", "temporarily"):
            self.assertTrue(ghrun.rate_limited("x %s y" % word.upper(), None), word)
            self.assertTrue(ghrun.rate_limited("", {"errors": [{"message": "a %s b" % word}]}), word)
            self.assertTrue(ghrun.rate_limited("", {"message": "a %s b" % word}), word)
            self.assertTrue(ghrun.rate_limited("", [{"message": "a %s b" % word}]), word)
        self.assertTrue(ghrun.rate_limited("", {"errors": [{"type": "RATE_LIMITED"}]}))

    def test_nothing_else_matches(self):
        self.assertFalse(ghrun.rate_limited("gh: Bad credentials (HTTP 401)", {"message": "Bad credentials"}))
        self.assertFalse(ghrun.rate_limited("", None))
        self.assertFalse(ghrun.rate_limited("", {"errors": [{"type": "FORBIDDEN", "message": "no"}]}))

    def test_stdout_text_is_not_searched(self):
        # the predicate takes parsed JSON only: there is no argument through which raw stdout text could match
        self.assertFalse(ghrun.rate_limited("", "rate limit"))


class QueueAuthTests(unittest.TestCase):
    def test_auth_failure_on_the_queue_call_reaches_the_loop_as_permanent(self):
        h = Handler({"core": [{"_fail": {"rc": 1, "stdout": "", "stderr": "gh: Bad credentials (HTTP 401)"}}]})
        with self.assertRaises(prwatch.GhPermanentFail):
            prwatch.read_pr(fx.REPO, 1, h, sleep=lambda s: None)
        self.assertEqual(h.kinds(), ["core"])  # not retried without the queue fields, not turned into queue-unknown


def fail(stderr, rc=1, stdout=""):
    return {"_fail": {"rc": rc, "stdout": stdout, "stderr": stderr}}


BAD401 = fail(REAL["badtoken"]["stderr"], 1, REAL["badtoken"]["graphql_stdout"])
LINE401 = "permanent: gh:_Bad_credentials_(HTTP_401)"


class PermanentWatchTests(WatchCase):
    def retries(self, out):
        return [l for l in out.splitlines() if " RETRY " in l]

    def core_calls(self):
        return [c for c in self.calls() if c.startswith("core")]

    def test_first_read_401_ends_at_once(self):
        self.armed()
        self.script_core(BAD401)
        code, out, _ = self.watch()
        self.assertEqual(code, 31)
        self.assertEqual(self.retries(out), [])
        self.assertEqual(len(self.core_calls()), 1)
        self.assertIn(" GH-FAIL %s at=" % LINE401, self.final(out)[-1])
        self.assertEqual(self.store().load()["watch"]["trigger"], "GH-FAIL")

    def test_first_read_401_does_not_sleep(self):
        self.armed()
        self.script_core(BAD401)
        started = time.time()
        code, out, _ = self.watch("--interval", "20")  # a sleeping implementation takes 40 s or more
        self.assertEqual(code, 31)
        self.assertLess(time.time() - started, 10)

    def test_first_read_exit4_not_logged_in(self):
        self.armed()
        self.script_core(fail(REAL["nologin"]["stderr"], 4))
        code, out, _ = self.watch()
        self.assertEqual(code, 31)
        self.assertEqual(self.retries(out), [])
        self.assertEqual(len(self.core_calls()), 1)
        self.assertIn(" GH-FAIL permanent: ", self.final(out)[-1])

    def test_first_read_gh_not_found_is_permanent(self):
        self.armed()
        empty = self.d("empty-path")
        os.makedirs(empty)
        code, out, _ = self.watch(PATH=empty)
        self.assertEqual(code, 31)
        self.assertEqual(self.retries(out), [])
        self.assertIn(" GH-FAIL permanent: gh_not_found at=", self.final(out)[-1])

    def test_mid_watch_gh_not_found_retries_and_is_never_permanent(self):
        self.armed()
        shimdir = self.d("shim")
        os.makedirs(shimdir)
        shim = os.path.join(shimdir, "gh")
        with open(shim, "w") as fh:  # answers the first read's calls, then deletes itself after the `reviews` call
            fh.write("#!%s\nimport os, sys\nsys.path.insert(0, %r)\nimport fakegh\n"
                     "kind = fakegh.classify(sys.argv[1:])\n"
                     "try:\n    fakegh.main()\nfinally:\n    if kind == 'reviews':\n        os.unlink(%r)\n" % (sys.executable, HERE, shim))
        os.chmod(shim, 0o755)
        self.script_core(core(), core(), core())
        code, out, _ = self.watch("--max-gh-fails", "2", PATH=shimdir)
        self.assertEqual(code, 31)
        self.assertEqual(len(self.retries(out)), 1)
        self.assertIn("RETRY 1/2 gh_not_found", out)
        self.assertNotIn("permanent:", out)
        self.assertIn(" GH-FAIL gh_not_found at=", self.final(out)[-1])

    def test_mid_watch_one_spurious_401_is_confirmed_then_recovers(self):
        self.armed()
        self.script_core(core(), core(), BAD401, core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        code, out, _ = self.watch()
        self.assertEqual(code, 10)
        self.assertEqual(len(self.retries(out)), 1)

    def test_mid_watch_two_401s_end_permanent_after_one_retry(self):
        self.armed()
        self.script_core(core(), core(), BAD401)
        code, out, _ = self.watch()
        self.assertEqual(code, 31)
        self.assertEqual(len(self.retries(out)), 1)
        self.assertIn(" GH-FAIL %s at=" % LINE401, self.final(out)[-1])
        self.assertIn("RETRY 1/10 confirm gh:_Bad_credentials_(HTTP_401) in 0s", self.retries(out)[0])  # the line names itself

    def test_a_plain_failure_resets_the_confirm(self):
        self.armed()
        self.script_core(core(), core(), BAD401, fail("HTTP 502"), BAD401)
        code, out, _ = self.watch("--max-gh-fails", "10")
        self.assertEqual(code, 31)
        # 401 (confirm RETRY), 502 (RETRY, resets), 401 (confirm RETRY again), 401 forever (the last repeats) ends
        self.assertEqual(len(self.retries(out)), 3)
        self.assertIn(" GH-FAIL %s at=" % LINE401, self.final(out)[-1])

    def test_a_good_read_resets_the_confirm(self):
        self.armed()
        self.script_core(core(), core(), BAD401, core(), BAD401, core())
        code, out, _ = self.watch("--max-gh-fails", "10", ORCH_PR_WATCH_TEST_MAX_READS="3")
        self.assertEqual(code, 20)  # 401, good, 401: never two in a row, so never GH-FAIL
        self.assertEqual(len(self.retries(out)), 2)

    def test_max_gh_fails_wins_over_the_confirm_and_carries_the_prefix(self):
        self.armed()
        self.script_core(core(), core(), BAD401)
        code, out, _ = self.watch("--max-gh-fails", "1")
        self.assertEqual(code, 31)
        self.assertEqual(self.retries(out), [])
        self.assertIn(" GH-FAIL %s at=" % LINE401, self.final(out)[-1])
        self.armed()
        self.script_core(core(), core(), fail("HTTP 502"))
        code, out, _ = self.watch("--max-gh-fails", "1")
        self.assertEqual(code, 31)
        self.assertIn(" GH-FAIL HTTP_502 at=", self.final(out)[-1])

    def test_first_read_404_on_activity_then_good_read_retries_once(self):
        # a just-opened PR can answer 404 on a REST read for a moment: a first-read 404 is confirmed, never ends at once
        self.armed()
        script = fx.default_script()
        script["activity"] = [fail("gh: Not Found (HTTP 404)"), [fx.activity_row(fx.HEAD, "2026-11-23T09:00:00Z")]]
        script["core"] = [core(), core(), core(state="MERGED", mergedAt="2026-11-23T01:00:00Z")]
        self.set_script(script)
        code, out, _ = self.watch()
        self.assertEqual(code, 10)
        self.assertEqual(self.retries(out), ["PR-WATCH example-org/example-repo#1 RETRY 1/10 confirm gh:_Not_Found_(HTTP_404) in 0s"])

    def test_404_then_404_ends_permanent_after_one_confirm(self):
        self.armed()
        self.script_core(fail("gh: Not Found (HTTP 404)"))
        code, out, _ = self.watch()
        self.assertEqual(code, 31)
        self.assertEqual(len(self.retries(out)), 1)
        self.assertEqual(len(self.core_calls()), 2)
        self.assertIn(" GH-FAIL permanent: gh:_Not_Found_(HTTP_404) at=", self.final(out)[-1])

    def test_forbidden_first_read_is_confirmed_too(self):
        forbidden = fail("gh: failed", 1, json.dumps({"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible"}]}))
        self.armed()
        self.script_core(forbidden, core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        code, out, _ = self.watch()
        self.assertEqual(code, 10)
        self.assertEqual(len(self.retries(out)), 1)
        self.script_core(forbidden)
        code, out, _ = self.watch()
        self.assertEqual(code, 31)
        self.assertEqual(len(self.retries(out)), 1)
        self.assertIn(" GH-FAIL permanent: gh:_failed at=", self.final(out)[-1])

    def test_hard_signals_beat_soft_ones(self):
        both = fail("gh: Bad credentials (HTTP 401)", 1, json.dumps({"errors": [{"type": "FORBIDDEN"}]}))
        self.armed()
        self.script_core(both)
        code, out, _ = self.watch()
        self.assertEqual((code, self.retries(out)), (31, []))

    def test_rate_limited_403_still_retries(self):
        self.armed()
        limited = fail("gh: API rate limit exceeded for user ID 1. (HTTP 403)")
        self.script_core(limited, limited, core(state="MERGED", mergedAt="2026-11-23T01:00:00Z"))
        code, out, _ = self.watch()
        self.assertEqual(code, 10)
        self.assertEqual(len(self.retries(out)), 2)

    def test_activity_403_on_the_first_read_ends_at_once(self):
        self.armed()
        script = fx.default_script()
        script["core"] = [core()]
        script["activity"] = [fail("gh: Resource not accessible by integration (HTTP 403)")]
        self.set_script(script)
        code, out, _ = self.watch()
        self.assertEqual(code, 31)
        self.assertEqual(self.retries(out), [])
        self.assertIn(" GH-FAIL permanent: ", self.final(out)[-1])

    def test_one_shot_401_line_and_watch_view(self):
        self.script_core(BAD401)
        code, out, _ = self.one()
        self.assertEqual((code, out), (4, "PR example-org/example-repo#1 GH-FAIL gh:_Bad_credentials_(HTTP_401)\n"))
        self.armed()
        self.watch()  # the watcher ends GH-FAIL and records it
        code, out, _ = self.one()
        self.assertEqual(code, 4)
        self.assertRegex(out, r"^PR example-org/example-repo#1 GH-FAIL gh:_Bad_credentials_\(HTTP_401\) watch=exited GH-FAIL \S+ ago\n$")

    def test_one_shot_fail_line_survives_a_damaged_watch_record(self):
        self.script_core(BAD401)
        self.store().watch_started(os.getpid(), fx.HEAD, NOW, NOW + 240)
        with open(self.store().path) as fh:
            state = json.load(fh)
        del state["watch"]["pid"]
        with open(self.store().path, "w") as fh:
            json.dump(state, fh)
        code, out, err = self.one()
        self.assertEqual((code, out), (4, "PR example-org/example-repo#1 GH-FAIL gh:_Bad_credentials_(HTTP_401)\n"), err)


if __name__ == "__main__":
    unittest.main()

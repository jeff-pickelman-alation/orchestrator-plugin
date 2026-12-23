"""Tests for the session-state hook and orchlib.sessionstate."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
HOOK = os.path.join(PLUGIN, "hooks", "session_state.py")
FIXTURES = os.path.join(HERE, "fixtures", "hook", "2.1.335")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import config, seatwait, sessionstate

T0 = float(int(time.time()))  # the real clock: file mtimes are real and the prune compares them with `now`
SID = "sess-1"
LSTART = "Thu Dec  3 10:00:00 2026"


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class FakePs(object):
    """Stands in for the one `ps` call. `rows` are (pid, ppid, lstart, args); `fail` makes it return None."""

    def __init__(self, rows=None, fail=False):
        self.rows = rows if rows is not None else [(500, 1, LSTART, "/bin/claude --model x")]
        self.fail = fail
        self.calls = []

    def __call__(self, env):
        self.calls.append(dict(env))
        if self.fail:
            return None
        return "".join("%6d %6d %s %s\n" % row for row in self.rows)


def payload(event, **extra):
    data = {"session_id": SID, "hook_event_name": event, "cwd": "/w", "transcript_path": "/t.jsonl",
            "scratchpad_dir": "/s"}
    data.update(extra)
    return data


class StateCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="sessstate-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.env = {"SUPERSET_TERMINAL_ID": "T1"}
        self.ps = FakePs()

    def rec(self, event, at=0, env=None, ps=None, sid=SID, **extra):
        data = payload(event, **extra)
        data["session_id"] = sid
        sessionstate.record(self.dir, data, self.env if env is None else env, T0 + at,
                            self.ps if ps is None else ps, ppid=500)

    def state(self, sid=SID):
        with open(os.path.join(sessionstate.sessions_dir(self.dir), sid + ".json"), encoding="utf-8") as fh:
            return json.load(fh)


class OwnSessionTests(unittest.TestCase):
    """The one rule for which session a command or a payload may act for: the one `$CLAUDE_CODE_SESSION_ID` names
    when it is set. A pre-allowed command takes no prompt, so a flag or payload naming another session must not
    reach that session's state."""

    def test_own_session_flag_must_match_a_set_variable(self):
        env = {"CLAUDE_CODE_SESSION_ID": "this-1"}
        self.assertEqual(config.own_session(None, env), "this-1")
        self.assertEqual(config.own_session("", env), "this-1")  # an empty flag is no flag
        self.assertEqual(config.own_session("this-1", env), "this-1")
        with self.assertRaises(ValueError) as cm:
            config.own_session("other-2", env)
        self.assertIn("not this session", str(cm.exception))
        # control: outside a session (no variable) the flag is the only source and stands
        self.assertEqual(config.own_session("other-2", {}), "other-2")
        self.assertIsNone(config.own_session(None, {}))

    def test_foreign_session(self):
        env = {"CLAUDE_CODE_SESSION_ID": "this-1"}
        self.assertTrue(config.foreign_session("other-2", env))
        self.assertTrue(config.foreign_session(None, env))  # a payload naming no session is not this one's
        self.assertFalse(config.foreign_session("this-1", env))
        # control: with no variable there is nothing to compare against
        self.assertFalse(config.foreign_session("other-2", {}))
        self.assertFalse(config.foreign_session("other-2", {"CLAUDE_CODE_SESSION_ID": ""}))


class RecordTests(StateCase):
    def test_stop_writes_counts_and_last(self):
        with open(os.path.join(FIXTURES, "C1.json"), encoding="utf-8") as fh:
            events = json.load(fh)["events"]
        stop = [e for e in events if e["event"] == "Stop" and e["stdin"]["background_tasks"]][0]
        data = dict(stop["stdin"])
        data["last_assistant_message"] = "\x1b[31mdone\x1b[0m\nsecond line"
        sessionstate.record(self.dir, data, stop["env"], T0, FakePs(), ppid=500)
        state = self.state("session-07")
        self.assertEqual(state["event"], "stop")
        self.assertEqual(state["background_tasks"], 1)
        self.assertEqual(state["session_crons"], 0)
        self.assertEqual(state["last"], "done")
        self.assertEqual(state["v"], 1)

    def test_session_start_with_a_list_source_records_start(self):
        self.rec("SessionStart", 0, source=["x"])
        self.assertEqual(self.state()["event"], "start")

    def test_an_unhashable_event_name_is_ignored(self):
        for name in (["Stop"], {"a": 1}):
            data = {"session_id": SID, "hook_event_name": name}
            sessionstate.record(self.dir, data, self.env, T0, self.ps, ppid=500)
        self.assertFalse(os.path.exists(os.path.join(sessionstate.sessions_dir(self.dir), SID + ".json")))

    def test_counts_accept_ints(self):
        self.rec("Stop", background_tasks=3, session_crons=2)
        self.assertEqual((self.state()["background_tasks"], self.state()["session_crons"]), (3, 2))

    def test_prompt_opens_turn_records_prompt_at_and_clears_error(self):
        self.rec("SessionStart", 0, source="startup")
        self.rec("StopFailure", 5, error="rate_limit")
        self.assertEqual(self.state()["error"], "rate_limit")
        self.rec("UserPromptSubmit", 10)
        state = self.state()
        self.assertEqual(state["turn"], "open")
        self.assertEqual(state["prompt_at"], iso(T0 + 10))
        self.assertEqual(state["event"], "prompt")
        self.assertNotIn("error", state)

    def test_stop_while_closed_sets_turn_start_to_previous_turn_at(self):
        self.rec("UserPromptSubmit", 10)
        self.rec("Stop", 20)  # after a prompt: prompt_at stays as the prompt wrote it
        self.assertEqual(self.state()["prompt_at"], iso(T0 + 10))
        self.rec("Stop", 50)  # turn was closed, no prompt fired
        state = self.state()
        self.assertEqual(state["prompt_at"], iso(T0 + 20))
        self.assertEqual(state["turn_at"], iso(T0 + 50))
        self.assertEqual(state["turn"], "closed")

    def test_two_stops_while_closed_prompt_at_is_first_stop(self):
        self.rec("SessionStart", 0, source="startup")
        self.rec("Stop", 10)
        self.rec("Stop", 30)
        state = self.state()
        self.assertEqual(state["prompt_at"], iso(T0 + 10))
        self.assertEqual(state["turn_at"], iso(T0 + 30))
        self.rec("StopFailure", 60, error="x")
        state = self.state()
        self.assertEqual(state["prompt_at"], iso(T0 + 30))
        self.assertEqual(state["turn_at"], iso(T0 + 60))

    def test_first_stop_with_no_earlier_turn_leaves_prompt_at_absent(self):
        self.rec("SessionStart", 0, source="startup")
        self.rec("Stop", 10)
        self.assertNotIn("prompt_at", self.state())
        self.assertEqual(self.state()["turn_at"], iso(T0 + 10))

    def test_every_turn_event_stamps_turn_at(self):
        self.rec("SessionStart", 0, source="startup")
        self.assertNotIn("turn_at", self.state())
        self.assertEqual(self.state()["turn"], "closed")
        for step, name in enumerate(["UserPromptSubmit", "Stop", "StopFailure", "SessionEnd"], 1):
            self.rec(name, step * 10)
            self.assertEqual(self.state()["turn_at"], iso(T0 + step * 10), name)
        self.rec("SessionStart", 99, source="compact")
        self.assertEqual(self.state()["turn_at"], iso(T0 + 40))
        self.assertEqual(self.state()["at"], iso(T0 + 99))

    def test_resume_recomputes_pid(self):
        self.rec("SessionStart", 0, source="startup")
        self.assertEqual(self.state()["pid"], 500)
        new = FakePs([(777, 1, "Fri Dec  4 08:00:00 2026", "/bin/claude")])
        sessionstate.record(self.dir, payload("SessionStart", source="resume"), self.env, T0 + 5, new, ppid=777)
        state = self.state()
        self.assertEqual((state["pid"], state["pid_start"], state["event"]), (777, "Fri Dec  4 08:00:00 2026", "resume"))
        sessionstate.record(self.dir, payload("Stop"), self.env, T0 + 9, FakePs(fail=True), ppid=999)
        self.assertEqual(self.state()["pid"], 777)
        self.rec("SessionStart", 12, source="fork")
        self.assertEqual(self.state()["event"], "fork")

    def test_start_event_names(self):
        for source, want in [("startup", "start"), ("resume", "resume"), ("clear", "clear"),
                             ("compact", "compact"), ("fork", "fork")]:
            self.rec("SessionStart", 0, source=source)
            self.assertEqual(self.state()["event"], want)

    def test_marker_seen_true_is_kept(self):
        env = {"CLAUDE_CODE_ENTRYPOINT": "cli"}
        self.rec("SessionStart", 0, env=env, source="startup")
        self.assertEqual(self.state()["marker"], {"scratchpad": True, "entrypoint": "cli"})
        for name in ("StopFailure", "SessionEnd"):
            data = payload(name)
            del data["scratchpad_dir"]
            sessionstate.record(self.dir, data, {}, T0 + 5, self.ps, ppid=500)
            self.assertEqual(self.state()["marker"], {"scratchpad": True, "entrypoint": "cli"}, name)

    def test_marker_false_stays_false_without_scratchpad(self):
        data = payload("SessionStart", source="startup")
        del data["scratchpad_dir"]
        sessionstate.record(self.dir, data, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, T0, self.ps, ppid=500)
        self.assertEqual(self.state()["marker"], {"scratchpad": False, "entrypoint": "sdk-cli"})

    def test_marker_absent_key_with_interactive_entrypoint_is_unknown(self):
        """A payload with no `scratchpad_dir` and the interactive entrypoint proves nothing: unknown, not headless."""
        data = payload("SessionStart", source="startup")
        del data["scratchpad_dir"]
        sessionstate.record(self.dir, data, {"CLAUDE_CODE_ENTRYPOINT": "cli"}, T0, self.ps, ppid=500)
        self.assertEqual(self.state()["marker"], {"scratchpad": None, "entrypoint": "cli"})
        self.assertIsNone(sessionstate.interactive(self.state()))

    def test_marker_absent_key_with_any_sdk_entrypoint_is_headless(self):
        for entry in ("sdk-cli", "sdk-ts", "sdk-py"):
            with self.subTest(entry):
                data = payload("SessionStart", source="startup")
                del data["scratchpad_dir"]
                sessionstate.record(self.dir, data, {"CLAUDE_CODE_ENTRYPOINT": entry}, T0, self.ps, ppid=500)
                self.assertIs(sessionstate.interactive(self.state()), False)

    def test_normalise_keeps_an_unknown_marker_unknown(self):
        prior = {"marker": {"scratchpad": None, "entrypoint": "cli"}}
        self.assertEqual(sessionstate._normalise(prior)["marker"], {"scratchpad": None, "entrypoint": "cli"})

    def test_marker_absent_key_and_entrypoint_is_unknown(self):
        data = payload("SessionStart", source="startup")
        del data["scratchpad_dir"]
        sessionstate.record(self.dir, data, {}, T0, self.ps, ppid=500)
        self.assertEqual(self.state()["marker"], {"scratchpad": None, "entrypoint": None})

    def test_marker_unknown_upgrades_when_the_key_appears(self):
        data = payload("SessionStart", source="startup")
        del data["scratchpad_dir"]
        sessionstate.record(self.dir, data, {"CLAUDE_CODE_ENTRYPOINT": "cli"}, T0, self.ps, ppid=500)
        self.rec("Stop", 5, env={"CLAUDE_CODE_ENTRYPOINT": "cli"})
        self.assertEqual(self.state()["marker"]["scratchpad"], True)

    def test_ps_runs_under_c_utc_env(self):
        self.rec("SessionStart", 0, source="startup", env={"LANG": "fr_FR.UTF-8", "TZ": "Asia/Tokyo"})
        self.assertEqual(len(self.ps.calls), 1)
        self.assertEqual(self.ps.calls[0].get("LC_ALL"), "C")
        self.assertEqual(self.ps.calls[0].get("TZ"), "UTC")

    def test_stop_clears_error(self):
        self.rec("StopFailure", 5, error="overloaded")
        self.rec("Stop", 10)
        self.assertNotIn("error", self.state())

    def test_stop_failure_records_error_and_closes_turn(self):
        self.rec("UserPromptSubmit", 5)
        self.rec("StopFailure", 10, error="\x1b[1mrate_limit\x07" + "x" * 80, last_assistant_message="API error\nmore")
        state = self.state()
        self.assertEqual((state["event"], state["turn"]), ("stop-failure", "closed"))
        self.assertTrue(state["error"].startswith("rate_limit"))
        self.assertLessEqual(len(state["error"]), 30)
        self.assertNotIn("\x1b", state["error"])
        self.assertEqual(state["last"], "API error")

    def test_stop_records_transcript_path(self):
        for name in ("SessionStart", "UserPromptSubmit", "Stop"):
            self.rec(name, 0, transcript_path="<config>/p/%s.jsonl" % name)
            self.assertEqual(self.state()["transcript_path"], "<config>/p/%s.jsonl" % name)

    def test_session_end_records_reason_and_closes_turn(self):
        self.rec("UserPromptSubmit", 5)
        self.rec("SessionEnd", 9, reason="\x1b[2Jother" + "y" * 60)
        state = self.state()
        self.assertEqual((state["event"], state["turn"]), ("end", "closed"))
        self.assertTrue(state["reason"].startswith("other"))
        self.assertLessEqual(len(state["reason"]), 30)
        self.assertNotIn("\x1b", state["reason"])

    def test_resume_moves_terminal_to_terminals_before(self):
        self.rec("SessionStart", 0, env={"SUPERSET_TERMINAL_ID": "T1"}, source="startup")
        self.rec("SessionStart", 10, env={"SUPERSET_TERMINAL_ID": "T2"}, source="resume")
        state = self.state()
        self.assertEqual(state["terminal"], "T2")
        self.assertEqual(state["terminals_before"], [{"id": "T1", "until": iso(T0 + 10)}])
        self.rec("SessionStart", 20, env={"SUPERSET_TERMINAL_ID": "T2"}, source="resume")
        self.assertEqual(self.state()["terminals_before"], [{"id": "T1", "until": iso(T0 + 10)}])

    def test_paradev_terminal_id_is_the_fallback(self):
        self.rec("SessionStart", 0, env={"PARADEV_TERMINAL_ID": "P1"}, source="startup")
        self.assertEqual(self.state()["terminal"], "P1")
        self.rec("Stop", 5, env={})
        self.assertNotIn("terminal", self.state())

    def test_terminals_before_capped_at_5(self):
        for i in range(9):
            self.rec("SessionStart", i, env={"SUPERSET_TERMINAL_ID": "T%d" % i}, source="resume")
        before = self.state()["terminals_before"]
        self.assertEqual([b["id"] for b in before], ["T3", "T4", "T5", "T6", "T7"])
        self.assertEqual(self.state()["terminal"], "T8")

    def test_session_start_records_pid_and_start(self):
        # the parent is claude: its pid and start
        self.rec("SessionStart", 0, source="startup")
        state = self.state()
        self.assertEqual((state["pid"], state["pid_start"]), (500, LSTART))
        # the parent is not claude: the nearest ancestor named claude
        rows = [(100, 1, "Mon Dec  1 01:00:00 2026", "/sbin/launchd"),
                (200, 100, "Tue Dec  2 02:00:00 2026", "/usr/bin/claude --flag a b"),
                (300, 200, "Wed Dec  3 03:00:00 2026", "/bin/zsh -c hook"),
                (400, 300, LSTART, "python3 hook.py")]
        sessionstate.record(self.dir, payload("SessionStart", source="startup"), self.env, T0 + 1,
                            FakePs(rows), ppid=400)
        state = self.state()
        self.assertEqual((state["pid"], state["pid_start"]), (200, "Tue Dec  2 02:00:00 2026"))
        # ps failing: both absent
        sessionstate.record(self.dir, payload("SessionStart", source="resume"), self.env, T0 + 2,
                            FakePs(fail=True), ppid=400)
        state = self.state()
        self.assertNotIn("pid", state)
        self.assertNotIn("pid_start", state)
        # no claude anywhere: absent
        sessionstate.record(self.dir, payload("SessionStart", source="resume"), self.env, T0 + 3,
                            FakePs(rows[:1] + rows[2:]), ppid=400)
        self.assertNotIn("pid", self.state())

    def test_pid_carried_forward(self):
        self.rec("SessionStart", 0, source="startup")
        later = FakePs()
        self.rec("Stop", 5, ps=later)
        self.assertEqual(later.calls, [])
        self.assertEqual(self.state()["pid"], 500)

    def test_bad_session_id_writes_nothing(self):
        for bad in ("../x", "a/b", "", "x" * 65, "a b", None, 7):
            self.rec("Stop", 0, sid=bad)
        self.assertFalse(os.path.exists(sessionstate.sessions_dir(self.dir)))

    def test_prune_removes_old_files_only(self):
        sdir = sessionstate.sessions_dir(self.dir)
        os.makedirs(sdir)
        for name, days in (("old", 15), ("new", 1)):
            for ext in (".json", ".lock"):
                path = os.path.join(sdir, name + ext)
                with open(path, "w") as fh:
                    fh.write("{}")
                os.utime(path, (T0 - days * 86400, T0 - days * 86400))
        self.rec("SessionStart", 0, source="startup")
        names = sorted(os.listdir(sdir))
        self.assertNotIn("old.json", names)
        self.assertNotIn("old.lock", names)
        self.assertIn("new.json", names)
        self.assertIn("new.lock", names)

    def test_lock_pruned_only_with_its_json(self):
        sdir = sessionstate.sessions_dir(self.dir)
        os.makedirs(sdir)
        lock = os.path.join(sdir, "x.lock")
        js = os.path.join(sdir, "x.json")
        for path, days in ((lock, 15), (js, 1)):
            with open(path, "w") as fh:
                fh.write("{}")
            os.utime(path, (T0 - days * 86400, T0 - days * 86400))
        self.rec("SessionStart", 0, source="startup")
        self.assertTrue(os.path.exists(lock))
        self.assertTrue(os.path.exists(js))

    def test_dir_0700_files_0600(self):
        self.rec("SessionStart", 0, source="startup")
        sdir = sessionstate.sessions_dir(self.dir)
        self.assertEqual(stat.S_IMODE(os.stat(sdir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(sdir, SID + ".json")).st_mode), 0o600)

    def test_load_all_counts_unreadable(self):
        self.rec("Stop", 0)
        sdir = sessionstate.sessions_dir(self.dir)
        with open(os.path.join(sdir, "bad.json"), "w") as fh:
            fh.write("{not json")
        with open(os.path.join(sdir, "list.json"), "w") as fh:
            fh.write("[1]")
        states, unreadable = sessionstate.load_all(self.dir)
        self.assertEqual([s["session"] for s in states], [SID])
        self.assertEqual(unreadable, 2)
        self.assertEqual(sessionstate.load_all(os.path.join(self.dir, "nowhere")), ([], 0))

    def test_sanitise_strips_controls_and_ansi(self):
        self.assertEqual(sessionstate.sanitise("\x1b[31mred\x1b[0m\x00a\x7fb\x1b]0;title\x07c\x1bZd", 80), "redabcd")
        self.assertEqual(sessionstate.sanitise("abcdefghij", 5), "abcd…")
        self.assertEqual(sessionstate.sanitise("abcde", 5), "abcde")
        self.assertEqual(sessionstate.sanitise(None, 5), "")


class ReviewFixTests(StateCase):
    def test_session_id_with_trailing_newline_writes_nothing(self):
        self.rec("Stop", 0, sid="abc\n")
        self.assertFalse(os.path.exists(sessions_path(self.dir)))

    def test_wrong_typed_prior_is_repaired(self):
        self.rec("Stop", 0)
        path = os.path.join(sessionstate.sessions_dir(self.dir), SID + ".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"terminals_before": 5, "turn_at": 7, "turn": ["x"], "marker": 1, "terminal": {"a": 1},
                       "prompt_at": None, "background_tasks": "many"}, fh)
        self.rec("Stop", 5)
        state = self.state()
        self.assertEqual(state["turn_at"], iso(T0 + 5))
        self.assertEqual(state["turn"], "closed")
        self.assertEqual(state["terminal"], "T1")
        self.assertNotIn("terminals_before", state)
        self.assertEqual(state["marker"]["scratchpad"], True)

    def test_symlinked_sessions_dir_refused(self):
        target = tempfile.mkdtemp(prefix="sessstate-target-")
        self.addCleanup(shutil.rmtree, target, True)
        os.chmod(target, 0o755)
        os.symlink(target, sessionstate.sessions_dir(self.dir))
        self.rec("SessionStart", 0, source="startup")
        self.assertEqual(os.listdir(target), [])
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o755)

    def test_existing_loose_dir_is_chmodded_and_lock_is_0600(self):
        sdir = sessionstate.sessions_dir(self.dir)
        os.makedirs(sdir)
        os.chmod(sdir, 0o755)
        self.rec("Stop", 0)
        self.assertEqual(stat.S_IMODE(os.stat(sdir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(sdir, SID + ".lock")).st_mode), 0o600)

    def test_ps_runs_before_the_lock_is_taken(self):
        import fcntl
        self.rec("Stop", 0)  # creates the lock file
        lock = os.path.join(sessionstate.sessions_dir(self.dir), SID + ".lock")
        held = []

        def ps(env):
            fd = os.open(lock, os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except OSError:
                held.append(True)
            finally:
                os.close(fd)
            return "%6d %6d %s %s\n" % (500, 1, LSTART, "/bin/claude")

        self.rec("SessionStart", 5, ps=ps, source="resume")
        self.assertEqual(held, [False])
        self.assertEqual(self.state()["pid"], 500)

    def test_lock_retry_waits_about_two_seconds(self):
        self.assertGreaterEqual(sessionstate.LOCK_TRIES * sessionstate.LOCK_WAIT, 1.9)

    def test_cwd_terminal_and_transcript_path_are_bounded(self):
        self.rec("SessionStart", 0, source="startup", cwd="/w\x1b[31m\nx" + "d" * 2000,
                 transcript_path="/t/" + "p" * 3000, env={"SUPERSET_TERMINAL_ID": "T\x1b[1m\n" + "z" * 500})
        state = self.state()
        for key in ("cwd", "terminal"):
            self.assertNotIn("\x1b", state[key])
            self.assertNotIn("\n", state[key])
        self.assertLessEqual(len(state["cwd"]), 512)
        self.assertLessEqual(len(state["terminal"]), 128)
        self.assertEqual(len(state["transcript_path"]), 1024)
        self.rec("SessionStart", 1, source="resume", env={"SUPERSET_TERMINAL_ID": "T2"})
        for entry in self.state()["terminals_before"]:
            self.assertNotIn("\x1b", entry["id"])

    def test_sanitise_strips_c1_bidi_and_invisibles(self):
        dirty = "a\x85b\x9fc\u202ed\u2066e\u2029f\u2028g\u200bh\u200fi\ufeffj\u2060k"
        self.assertEqual(sessionstate.sanitise(dirty, 80), "abcdefghijk")

    # one per class with no glyph that `_CONTROL` leaves: soft hyphen, joiner, Arabic mark, Hangul fillers, variation
    # selectors, a tag, an annotation mark and a byte that is not UTF-8
    NO_GLYPH = "\u00ad\u034f\u061c\u115f\u3164\uffa0\ufe0f\U000e0100\U000e0041\ufff9\udc80"

    def test_sanitise_strips_every_character_with_no_glyph(self):
        for char in self.NO_GLYPH:
            with self.subTest(char=ascii(char)):
                self.assertEqual(sessionstate.sanitise("a%sb" % char, 80), "ab")
        shown = "e\u0301 \u65e5\u672c \U0001f600"  # control: what a reader sees stays
        self.assertEqual(sessionstate.sanitise(shown, 80), shown)

    def test_a_stripped_character_takes_no_room_in_the_limit(self):
        self.assertEqual(sessionstate.sanitise("\ufe0f".join("abcde"), 5), "abcde")
        self.assertEqual(sessionstate.sanitise("\ufe0f".join("abcdef"), 5), "abcd\u2026")

    def test_a_stored_value_that_is_compared_later_keeps_them(self):
        """A folder named with an emoji holds a variation selector: stripped, it would name no folder."""
        cwd, terminal = "/w/\u2764\ufe0f", "T\u00ad1"
        self.rec("SessionStart", 0, source="startup", cwd=cwd, env={"SUPERSET_TERMINAL_ID": terminal})
        self.assertEqual((self.state()["cwd"], self.state()["terminal"]), (cwd, terminal))
        self.rec("SessionStart", 1, source="resume", env={"SUPERSET_TERMINAL_ID": "T2"})
        self.rec("Stop", 2, env={"SUPERSET_TERMINAL_ID": "T2", "CLAUDE_CODE_ENTRYPOINT": "sdk\u00ad-cli"})
        self.assertEqual([t["id"] for t in self.state()["terminals_before"]], [terminal])  # read back and written again
        self.assertEqual(self.state()["marker"]["entrypoint"], "sdk\u00ad-cli")  # stripped, it would read as headless

    def test_last_skips_a_line_that_shows_nothing(self):
        self.rec("Stop", 0, last_assistant_message="\u3164\n\U000e0041\ufe0f \nhello\u00ad there\nmore")
        self.assertEqual(self.state()["last"], "hello there")
        self.rec("Stop", 1, last_assistant_message="\u3164\n")
        self.assertNotIn("last", self.state())

    def test_last_is_first_nonempty_line_of_first_4096(self):
        self.rec("Stop", 0, last_assistant_message="\n\n  \nhello there\nmore")
        self.assertEqual(self.state()["last"], "hello there")
        self.rec("Stop", 1, last_assistant_message="\n" * 5000 + "late")
        self.assertNotIn("last", self.state())

    def test_counts_clamped(self):
        self.rec("Stop", 0, background_tasks=10 ** 9, session_crons=-4)
        self.assertEqual((self.state()["background_tasks"], self.state()["session_crons"]), (10 ** 6, 0))

    def test_failed_write_leaves_no_tmp_file(self):
        self.rec("Stop", 0)
        with mock.patch("os.replace", side_effect=OSError("boom")):
            try:
                self.rec("Stop", 5)
            except OSError:
                pass
        names = os.listdir(sessionstate.sessions_dir(self.dir))
        self.assertEqual([n for n in names if ".tmp." in n], [])

    def test_prune_removes_stale_tmp_and_orphan_lock(self):
        sdir = sessionstate.sessions_dir(self.dir)
        os.makedirs(sdir)
        for name, days in (("a.json.tmp.1", 15), ("b.lock", 15), ("c.json.tmp.2", 1), ("d.lock", 1)):
            path = os.path.join(sdir, name)
            with open(path, "w") as fh:
                fh.write("x")
            os.utime(path, (T0 - days * 86400, T0 - days * 86400))
        self.rec("SessionStart", 0, source="startup")
        names = os.listdir(sdir)
        for gone in ("a.json.tmp.1", "b.lock"):
            self.assertNotIn(gone, names)
        for kept in ("c.json.tmp.2", "d.lock"):
            self.assertIn(kept, names)

    def test_start_leaves_turn_unchanged_on_existing_file(self):
        self.rec("UserPromptSubmit", 5)
        self.rec("SessionStart", 9, source="resume")
        state = self.state()
        self.assertEqual((state["turn"], state["turn_at"], state["prompt_at"]), ("open", iso(T0 + 5), iso(T0 + 5)))

    def test_stop_without_counts_or_last_removes_carried_keys(self):
        self.rec("Stop", 0, background_tasks=[1], session_crons=[2], last_assistant_message="hi")
        self.rec("Stop", 5)
        state = self.state()
        for key in ("background_tasks", "session_crons", "last"):
            self.assertNotIn(key, state)

    def test_stop_keeps_a_digest_of_each_cron_prompt(self):
        crons = [{"id": "a", "prompt": "Reply TICK."}, {"id": "b", "prompt": 7}, "x", {"id": "c"}]
        self.rec("Stop", 0, session_crons=crons)
        state = self.state()
        self.assertEqual(state["session_crons"], 4)
        self.assertEqual(state["cron_prompts"], [seatwait.prompt_hash("Reply TICK.")])
        self.assertNotIn("Reply TICK.", json.dumps(state))  # a digest, never the prompt's text

    def test_cron_prompts_follow_the_latest_stop_and_are_capped(self):
        self.rec("Stop", 0, session_crons=[{"prompt": "p%d" % i} for i in range(50)])
        self.assertEqual(len(self.state()["cron_prompts"]), sessionstate.CRON_PROMPTS_KEPT)
        self.rec("UserPromptSubmit", 1)
        self.assertEqual(len(self.state()["cron_prompts"]), sessionstate.CRON_PROMPTS_KEPT)
        self.rec("Stop", 2, session_crons=[])
        self.assertNotIn("cron_prompts", self.state())
        self.rec("Stop", 3, session_crons=2)
        self.assertNotIn("cron_prompts", self.state())

    def test_a_corrupt_cron_prompts_field_is_dropped(self):
        good = seatwait.prompt_hash("x")
        for bad, kept in (("abc", None), ([good, "nothex", 3], [good]), ([good] * 50, [good] * 20)):
            path = os.path.join(sessionstate.sessions_dir(self.dir), SID + ".json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"session": SID, "cron_prompts": bad}, fh)
            self.rec("UserPromptSubmit", 0)
            self.assertEqual(self.state().get("cron_prompts"), kept)

    def test_end_while_closed_leaves_prompt_at_unchanged(self):
        self.rec("UserPromptSubmit", 5)
        self.rec("Stop", 10)
        self.rec("SessionEnd", 20)
        state = self.state()
        self.assertEqual(state["prompt_at"], iso(T0 + 5))
        self.assertEqual(state["turn_at"], iso(T0 + 20))

    def test_current_terminal_never_in_terminals_before(self):
        for i, tid in enumerate(("T1", "T2", "T1")):
            self.rec("SessionStart", i, env={"SUPERSET_TERMINAL_ID": tid}, source="resume")
        state = self.state()
        self.assertEqual(state["terminal"], "T1")
        self.assertEqual([t["id"] for t in state["terminals_before"]], ["T2"])

    def test_stop_failure_without_error_omits_key(self):
        self.rec("StopFailure", 0, error="x")
        self.rec("StopFailure", 5)
        self.assertNotIn("error", self.state())


def sessions_path(data_dir):
    return sessionstate.sessions_dir(data_dir)


class InteractiveTests(StateCase):
    def replay(self, name):
        with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as fh:
            events = json.load(fh)["events"]
        sdir = tempfile.mkdtemp(prefix="sessstate-fx-")
        self.addCleanup(shutil.rmtree, sdir, True)
        for i, ev in enumerate(events):
            if ev["event"] == "PostToolUse":
                continue  # the hook is not registered on it
            sessionstate.record(sdir, ev["stdin"], ev["env"], T0 + i, FakePs(fail=True), ppid=1)
        states, unreadable = sessionstate.load_all(sdir)
        self.assertEqual(unreadable, 0)
        self.assertTrue(states, name)
        return states

    def test_interactive_rule_matches_task0(self):
        for name in ("A1", "A2", "A6", "C1", "E1a", "E1c", "F1"):
            for state in self.replay(name):
                self.assertIs(sessionstate.interactive(state), True, name)
        for name in ("B1", "B2", "B3", "B4"):
            for state in self.replay(name):
                self.assertIs(sessionstate.interactive(state), False, name)

    def test_no_marker_is_none(self):
        self.assertIsNone(sessionstate.interactive({"session": "x"}))
        self.assertIsNone(sessionstate.interactive({"marker": "junk"}))
        self.assertIsNone(sessionstate.interactive({"marker": {"entrypoint": "cli"}}))


class HookProcessTests(unittest.TestCase):
    def run_hook(self, stdin, env_extra=None, drop=()):
        env = dict(os.environ)
        for key in drop:
            env.pop(key, None)
        env.update(env_extra or {})
        proc = subprocess.run([sys.executable, HOOK], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, universal_newlines=True, timeout=30)
        return proc

    def test_hook_entry_point_interactive_payload_without_scratchpad_dir_is_not_headless(self):
        """The shape the reporter saw: interactive entrypoint, no `scratchpad_dir` in the hook's stdin."""
        data = tempfile.mkdtemp(prefix="sessstate-hook-")
        self.addCleanup(shutil.rmtree, data, True)
        env = {"CLAUDE_PLUGIN_DATA": data, "SUPERSET_TERMINAL_ID": "T1", "CLAUDE_CODE_ENTRYPOINT": "cli"}
        stdin = payload("Stop")
        del stdin["scratchpad_dir"]
        proc = self.run_hook(json.dumps(stdin), env)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        with open(os.path.join(data, "sessions", SID + ".json"), encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertIsNot(sessionstate.interactive(state), False, state["marker"])

    def test_hook_moves_only_this_sessions_waiting_entry(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="sessstate-wait-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        rec = os.path.join(tmp, "orch-records", "effort")
        os.makedirs(rec)
        open(os.path.join(rec, "ORCHESTRATOR"), "w").close()
        seatwait.register(rec, "seat-a", SID, "every-turn")
        seatwait.register(rec, "seat-b", "sess-2", "every-turn")
        seatwait.move(rec, "seat-b", "waiting")
        env = {"CLAUDE_PLUGIN_DATA": os.path.join(tmp, "data"), "HOME": tmp,
               "CLAUDE_CONFIG_DIR": os.path.join(tmp, "cfg")}
        proc = self.run_hook(json.dumps(payload("Stop", session_crons=[{"prompt": "tick"}])), env)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        self.assertEqual(seatwait.read(rec, "seat-a")[0], "waiting")
        self.run_hook(json.dumps(payload("UserPromptSubmit", prompt="tick")), env)
        self.assertEqual(seatwait.read(rec, "seat-a")[0], "waiting")
        self.run_hook(json.dumps(payload("UserPromptSubmit", prompt="yes, go")), env)
        self.assertEqual(seatwait.read(rec, "seat-a")[0], "idle")
        self.assertEqual(seatwait.read(rec, "seat-b")[0], "waiting")

    def test_hook_prints_nothing_and_exits_0(self):
        data = tempfile.mkdtemp(prefix="sessstate-hook-")
        self.addCleanup(shutil.rmtree, data, True)
        env = {"CLAUDE_PLUGIN_DATA": data, "SUPERSET_TERMINAL_ID": "T1"}
        for name in ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd"):
            proc = self.run_hook(json.dumps(payload(name, source="startup")), env)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""), name)
        with open(os.path.join(data, "sessions", SID + ".json"), encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertEqual((state["event"], state["terminal"]), ("end", "T1"))
        for stdin in ("{not json", "", "[1]", "null"):
            proc = self.run_hook(stdin, env)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""), stdin)
        blocker = os.path.join(data, "file")
        with open(blocker, "w") as fh:
            fh.write("x")
        proc = self.run_hook(json.dumps(payload("Stop")), {"CLAUDE_PLUGIN_DATA": os.path.join(blocker, "sub")})
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        home = tempfile.mkdtemp(prefix="sessstate-home-")
        self.addCleanup(shutil.rmtree, home, True)
        proc = self.run_hook(json.dumps(payload("Stop")), {"HOME": home, "CLAUDE_CONFIG_DIR": home},
                             drop=("CLAUDE_PLUGIN_DATA",))
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        written = [d for base, dirs, _ in os.walk(home) for d in dirs if d == "sessions"]
        self.assertEqual(written, [])  # nothing written without a data dir

    def test_hook_without_lib_prints_nothing_and_exits_0(self):
        root = tempfile.mkdtemp(prefix="sessstate-nolib-")
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "hooks"))
        script = os.path.join(root, "hooks", "session_state.py")
        shutil.copy(HOOK, script)
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=root, CLAUDE_PLUGIN_DATA=os.path.join(root, "data"))
        proc = subprocess.run([sys.executable, script], input=json.dumps(payload("Stop")), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, universal_newlines=True, timeout=30)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_huge_stdin_exits_quietly_and_writes_nothing(self):
        data = tempfile.mkdtemp(prefix="sessstate-big-")
        self.addCleanup(shutil.rmtree, data, True)
        big = json.dumps(payload("Stop", last_assistant_message="x" * (2 << 20)))
        proc = self.run_hook(big, {"CLAUDE_PLUGIN_DATA": data})
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        self.assertFalse(os.path.exists(os.path.join(data, "sessions", SID + ".json")))


if __name__ == "__main__":
    unittest.main()

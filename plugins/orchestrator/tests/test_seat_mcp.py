"""Tests for `orch-seat-mcp` (orchlib.seatmcp, settingsmerge.plan_denied_servers, questions.read_question and the roster's
`retire` refusal). Every test works in temp folders with an isolated git config, a temp HOME and a temp Claude config
dir; no test calls `gh` or a real MCP server.
"""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-seat-mcp")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

import gitfix
from orchlib import address, cachettl, config, questions, roster, seatmcp, settingsmerge as sm

REL = sm.LOCAL_SETTINGS_REL
LINE = "- seat-mcp-off: playwright, railway-mcp-server (ask first)\n"
SEAT = "s1"


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def denied(folder):
    try:
        data = json.loads(slurp(os.path.join(folder, REL)))
    except FileNotFoundError:
        return []
    return [e.get("serverName") for e in data.get("deniedMcpServers", [])]


class ParseTests(unittest.TestCase):
    def test_a_line_reads_names_and_the_one_suffix(self):
        self.assertEqual(seatmcp.parse_line("playwright, railway-mcp-server (ask first)"),
                         [("playwright", False), ("railway-mcp-server", True)])
        self.assertEqual(seatmcp.parse_line("claude.ai Gmail, plugin:a:b (Ask First)"),
                         [("claude.ai Gmail", False), ("plugin:a:b", True)])

    def test_no_line_none_and_empty_are_the_empty_list(self):
        self.assertEqual(seatmcp.parse_line(None), [])
        self.assertEqual(seatmcp.parse_line(""), [])
        self.assertEqual(seatmcp.parse_line("none"), [])

    def test_a_bad_item_is_refused_and_named(self):
        for bad in ("x (ask)", "x (ask first) y", "a,,b", "a, a", "n" * 101, "a\x01b", "x!", "x (ask first) (ask first)"):
            with self.assertRaises(address.BadInput, msg=bad) as ctx:
                seatmcp.parse_line(bad)
            self.assertIn("seat-mcp-off", str(ctx.exception))

    def test_a_mistyped_suffix_is_never_an_open_server_of_that_name(self):
        with self.assertRaises(address.BadInput) as ctx:
            seatmcp.parse_line("railway-mcp-server (ask)")
        self.assertIn("railway-mcp-server (ask)", str(ctx.exception))


class Base(gitfix.GitCase):
    def setUp(self):
        super().setUp()
        self.env = dict(os.environ)
        self.records = os.path.join(self.tmp, "records")
        os.makedirs(self.records)
        self.main = self.repo("main", remotes={"origin": "https://github.com/o/r.git"})
        self.wt = self.worktree("wt", "feat/one")
        self.add_seat(SEAT, self.wt, "feat/one")

    def worktree(self, name, branch):
        path = os.path.join(self.tmp, name)
        gitfix.git(self.main, "worktree", "add", "-q", "-b", branch, path)
        return os.path.realpath(path)

    def add_seat(self, name, worktree=None, branch=None, **more):
        r = roster.read(self.records) or roster.Roster()
        fields = {"from": name}
        if worktree:
            fields["worktree"] = worktree
        if branch:
            fields["branch"] = branch
        fields.update(more)
        roster.add(r, name, fields)
        roster.write(self.records, r)

    def row(self, name=SEAT):
        return dict(roster.read(self.records).seat(name))

    def policy(self, text=LINE):
        os.makedirs(os.path.dirname(config.policy_path(os.environ)), exist_ok=True)
        with open(config.policy_path(os.environ), "w", encoding="utf-8") as fh:
            fh.write(text)

    def personal(self, text):
        path = seatmcp.repoid.personal_profile_path(os.environ, self.wt)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def write_settings(self, data, folder=None):
        folder = folder or self.wt
        os.makedirs(os.path.join(folder, ".claude"), exist_ok=True)
        with open(os.path.join(folder, REL), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)

    def read_settings(self, folder=None):
        return json.loads(slurp(os.path.join(folder or self.wt, REL)))

    def set(self, seat=SEAT, path=None):
        return seatmcp.set_off(os.environ, self.records, seat, path)

    def on(self, server, approved=None, seat=SEAT, path=None):
        return seatmcp.turn_on(os.environ, self.records, seat, server, approved, path)

    def clear(self, seat=SEAT, path=None, gone=False):
        return seatmcp.clear(os.environ, self.records, seat, path, gone)

    def show(self, seat=SEAT, path=None):
        return seatmcp.show(os.environ, self.records, seat, path)

    def answered(self, seat, server, choice=seatmcp.ALLOW, folder="answered", created=None, other=False,
                 question=None, answer=True, stamp="20261222T180000.000000Z"):
        os.makedirs(os.path.join(self.records, "questions", folder), exist_ok=True)
        qid = "q-%s-1-%08x" % (stamp, abs(hash((seat, server, choice, folder, stamp))) % 16 ** 8)
        data = {"id": qid, "created": created or address.stamp(), "blocking": False, "context": None,
                "notified_at": None, "question": question or seatmcp.question_for(seat, server)}
        if answer:
            data["answer"] = {"choice": choice, "notes": None, "at": address.stamp(), "epoch": 1,
                              "session_name": "x", "other": other}
        with open(os.path.join(self.records, "questions", folder, qid + ".json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return qid


class ReadLineTests(Base):
    def test_absent_global_and_personal_lines(self):
        self.assertEqual(seatmcp.read_line(os.environ, self.wt), ([], []))
        self.policy(LINE)
        self.assertEqual(seatmcp.read_line(os.environ, self.wt)[0], [("playwright", False), ("railway-mcp-server", True)])
        self.personal("- seat-mcp-off: playwright\n")
        self.assertEqual(seatmcp.read_line(os.environ, self.wt)[0], [("playwright", False)])
        self.personal("- seat-mcp-off: none\n")
        self.assertEqual(seatmcp.read_line(os.environ, self.wt)[0], [])

    def test_it_reads_the_seats_folder_and_never_calls_gh(self):
        gh = os.path.join(self.tmp, "bin", "gh")
        self.write(self.tmp, "bin/gh", "#!/bin/sh\necho called >> %s\nexit 1\n" % os.path.join(self.tmp, "gh-called"))
        os.chmod(gh, 0o755)
        self.policy(LINE)
        with mock.patch.dict(os.environ, {"PATH": os.path.dirname(gh) + os.pathsep + os.environ["PATH"]}):
            self.assertEqual(len(seatmcp.read_line(os.environ, self.wt)[0]), 2)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "gh-called")))

    def test_an_ambiguous_remote_is_a_note_and_the_personal_file_is_not_read(self):
        gitfix.git(self.main, "remote", "add", "upstream", "https://github.com/o/up.git")
        self.policy(LINE)
        names, notes = seatmcp.read_line(os.environ, self.wt)
        self.assertEqual(len(names), 2)
        self.assertTrue(notes and notes[0].startswith("note:"))


class DeniedPlanTests(Base):
    def test_entries_added_removed_and_the_rest_kept_in_order(self):
        self.write_settings({"a": 1, "deniedMcpServers": [{"serverName": "mine"}, {"serverUrl": "u"}], "z": {"k": 2}})
        (path, old, new), = sm.plan_denied_servers(self.wt, ["playwright", "mine"], [])
        data = json.loads(new)
        self.assertEqual(list(data), ["a", "deniedMcpServers", "z"])
        self.assertEqual(data["deniedMcpServers"], [{"serverName": "mine"}, {"serverUrl": "u"}, {"serverName": "playwright"}])

    def test_an_emptied_list_drops_the_key_and_a_missing_file_is_not_created_to_remove(self):
        self.write_settings({"a": 1, "deniedMcpServers": [{"serverName": "x"}]})
        (_, _, new), = sm.plan_denied_servers(self.wt, [], ["x"])
        self.assertEqual(json.loads(new), {"a": 1})
        (path, old, new), = sm.plan_denied_servers(self.main, [], ["x"])
        self.assertEqual((old, new), (None, None))

    def test_a_list_that_is_not_a_list_is_refused(self):
        self.write_settings({"deniedMcpServers": "x"})
        with self.assertRaises(sm.Refused):
            sm.plan_denied_servers(self.wt, ["a"], [])


class SetTests(Base):
    def test_set_writes_the_entries_the_row_and_leaves_git_clean(self):
        self.policy()
        lines = self.set()
        self.assertEqual(denied(self.wt), ["playwright", "railway-mcp-server"])
        row = self.row()
        self.assertEqual(row["mcp-off"], "playwright,railway-mcp-server!")
        self.assertEqual(row["mcp-on"], "-")
        self.assertRegex(row["mcp-since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(gitfix.git(self.wt, "status", "--porcelain").stdout, "")
        self.assertIn("off (ask first): railway-mcp-server", lines)

    def test_no_line_and_nothing_recorded_writes_nothing(self):
        lines = self.set()
        self.assertEqual(lines, ["nothing to do: no seat-mcp-off line"])
        self.assertFalse(os.path.exists(os.path.join(self.wt, REL)))
        self.assertNotIn("mcp-since", self.row())

    def test_a_deleted_line_takes_recorded_names_out_and_a_dropped_name_comes_out(self):
        self.policy()
        self.set()
        self.policy("- seat-mcp-off: playwright\n")
        self.set()
        self.assertEqual(denied(self.wt), ["playwright"])
        self.assertEqual(self.row()["mcp-off"], "playwright")
        self.policy("")
        self.set()
        self.assertEqual(denied(self.wt), [])
        self.assertEqual(self.row()["mcp-off"], "-")

    def test_the_persons_own_denial_including_the_same_name_is_kept_by_set_on_and_clear(self):
        self.write_settings({"deniedMcpServers": [{"serverName": "playwright"}, {"serverName": "mine"}]})
        self.policy()
        lines = self.set()
        self.assertTrue([l for l in lines if l.startswith("note:") and "playwright" in l])
        self.assertEqual(self.row()["mcp-off"], "railway-mcp-server!")
        with self.assertRaises(sm.Refused):
            self.on("playwright")
        self.assertEqual(denied(self.wt), ["playwright", "mine", "railway-mcp-server"])
        self.clear()
        self.assertEqual(denied(self.wt), ["playwright", "mine"])

    def test_a_rerun_never_turns_off_what_the_seat_turned_on(self):
        self.policy()
        self.set()
        self.on("playwright")
        lines = self.set()
        self.assertEqual(denied(self.wt), ["railway-mcp-server"])
        self.assertEqual(self.row()["mcp-on"], "playwright")
        self.assertIn("left on: playwright (turned on in this seat)", lines)

    def test_mcp_since_is_never_moved(self):
        self.policy()
        self.set()
        first = self.row()["mcp-since"]
        self.set()
        self.assertEqual(self.row()["mcp-since"], first)

    def test_a_file_with_an_env_token_keeps_it_and_no_output_or_leftover_holds_it(self):
        secret = "tok-7f3a9c-do-not-print"
        self.write_settings({"env": {"TOKEN": secret}, "model": "x"})
        self.policy()
        lines = self.set()
        self.assertEqual(self.read_settings()["env"]["TOKEN"], secret)
        self.assertNotIn(secret, "\n".join(lines))
        for name in os.listdir(os.path.join(self.wt, ".claude")):
            self.assertEqual(name, "settings.local.json")
        self.assertEqual(os.listdir(self.records).count("settings.local.json"), 0)

    def test_a_malformed_file_is_refused_and_left_alone(self):
        os.makedirs(os.path.join(self.wt, ".claude"))
        self.write(self.wt, REL, "{not json")
        self.policy()
        with self.assertRaises(sm.Refused):
            self.set()
        self.assertEqual(slurp(os.path.join(self.wt, REL)), "{not json")
        self.assertNotIn("mcp-off", self.row())

    def test_the_settings_write_failing_puts_the_row_back(self):
        self.policy()
        before = self.row()
        with mock.patch.object(sm, "apply_edit", side_effect=sm.WriteFailed("disk")):
            with self.assertRaises(sm.WriteFailed):
                self.set()
        self.assertEqual(self.row(), before)

    def test_the_row_is_written_before_the_file_gains_an_entry(self):
        self.policy()
        seen = {}

        def spy(path, old, new, verify, **kw):
            seen["row"] = self.row().get("mcp-off")
            raise sm.WriteFailed("stop here")
        with mock.patch.object(sm, "apply_edit", side_effect=spy):
            with self.assertRaises(sm.WriteFailed):
                self.set()
        self.assertEqual(seen["row"], "playwright,railway-mcp-server!")

    def test_the_row_is_written_after_the_file_loses_an_entry(self):
        self.policy()
        self.set()
        self.policy("")
        seen = {}
        real = sm.apply_edit

        def spy(path, old, new, verify, **kw):
            seen["row"] = self.row().get("mcp-off")
            return real(path, old, new, verify, **kw)
        with mock.patch.object(sm, "apply_edit", side_effect=spy):
            self.set()
        self.assertEqual(seen["row"], "playwright,railway-mcp-server!")  # still names both while the file loses them
        self.assertEqual(self.row()["mcp-off"], "-")

    def test_a_rerun_repairs_a_row_that_names_a_name_the_file_lost(self):
        self.policy()
        self.set()
        self.write_settings({})
        self.assertEqual(self.show()[0], "playwright: on")
        self.assertTrue([l for l in self.show() if l.startswith("note:") and "does not deny" in l])
        self.set()
        self.assertEqual(denied(self.wt), ["playwright", "railway-mcp-server"])

    def test_a_failed_exclude_append_is_repaired_by_a_rerun(self):
        self.policy()
        with mock.patch.object(sm, "add_exclude_line", side_effect=sm.WriteFailed("ro")):
            with self.assertRaises(cachettl.Partial):
                self.set()
        self.assertNotEqual(gitfix.git(self.wt, "status", "--porcelain").stdout, "")
        self.set()
        self.assertEqual(gitfix.git(self.wt, "status", "--porcelain").stdout, "")

    def test_a_policy_with_a_bad_line_is_bad_input(self):
        self.policy("- seat-mcp-off: playwright (ask)\n")
        with self.assertRaises(address.BadInput):
            self.set()
        self.assertFalse(os.path.exists(os.path.join(self.wt, REL)))


class UnreadLineTests(Base):
    def test_a_line_that_could_not_be_read_is_not_a_deleted_line(self):
        self.personal("- seat-mcp-off: playwright, railway-mcp-server (ask first)\n")
        self.set()
        self.assertEqual(self.row()["mcp-off"], "playwright,railway-mcp-server!")
        gitfix.git(self.main, "remote", "add", "upstream", "https://github.com/o/up.git")  # the remote turns ambiguous
        lines = self.set()
        self.assertEqual(denied(self.wt), ["playwright", "railway-mcp-server"])
        self.assertEqual(self.row()["mcp-off"], "playwright,railway-mcp-server!")
        self.assertTrue([l for l in lines if "could not be read in full" in l])

    def test_an_unreadable_policy_file_is_not_a_deleted_line_either(self):
        self.policy()
        self.set()
        path = config.policy_path(os.environ)
        os.unlink(path)
        os.mkdir(path)  # exists and cannot be read as a file, as a root-run suite also sees it
        self.set()
        self.assertEqual(denied(self.wt), ["playwright", "railway-mcp-server"])


class TtlTests(Base):
    def ttl(self, ttl):
        env = os.environ
        fp = [l for l in cachettl.plan(env, self.wt, ttl) if l.startswith("fingerprint: ")][0].split(": ")[1]
        cachettl.apply(env, self.wt, ttl, None, None, None, None, fp)

    def test_each_order_and_each_cleaned_up_first_loses_nothing(self):
        self.policy()
        for first in ("set", "ttl"):
            self.write_settings({"keep": 1})
            if first == "set":
                self.set()
                self.ttl("1h")
            else:
                self.ttl("1h")
                self.set()
            data = self.read_settings()
            self.assertEqual(data["promptCacheTtl"], "1h")
            self.assertEqual(len(data["deniedMcpServers"]), 2)
            self.assertEqual(data["keep"], 1)
            if first == "set":
                self.ttl("unset")
                self.clear()
            else:
                self.clear()
                self.ttl("unset")
            self.assertEqual(self.read_settings(), {"keep": 1})
            self.set()
            self.ttl("1h")
            self.clear()
            self.ttl("unset")
            self.assertEqual(self.read_settings(), {"keep": 1})
            self.assertEqual(self.row()["mcp-off"], "-")
        self.assertEqual(gitfix.git(self.wt, "status", "--porcelain").stdout, "")


class GuardTests(Base):
    def setUp(self):
        super().setUp()
        self.policy()

    def test_a_main_checkout_its_subfolder_and_a_worktree_subfolder_are_refused(self):
        self.add_seat("m", self.main)
        with self.assertRaises(sm.Refused):
            self.set("m")
        sub = os.path.join(self.main, "sub")
        os.makedirs(sub)
        self.add_seat("sm", sub)
        with self.assertRaises(sm.Refused):
            self.set("sm")
        wsub = os.path.join(self.wt, "sub")
        os.makedirs(wsub)
        self.add_seat("sw", wsub)
        with self.assertRaises(sm.Refused):
            self.set("sw")
        for folder in (self.main, sub, wsub):
            self.assertFalse(os.path.exists(os.path.join(folder, REL)))

    def test_another_seats_worktree_is_refused_for_a_row_without_its_own(self):
        self.add_seat("nowt", None, "feat/two")
        with self.assertRaises(sm.Refused) as ctx:
            self.set("nowt", self.wt)
        self.assertIn(SEAT, str(ctx.exception))

    def test_a_row_without_a_worktree_needs_a_path_and_its_branch_checked_out(self):
        other = self.worktree("wt2", "feat/two")
        self.add_seat("nowt", None, "feat/two")
        with self.assertRaises(address.BadInput):
            self.set("nowt")
        with self.assertRaises(sm.Refused):
            self.set("nowt", self.worktree("wt3", "feat/three"))
        self.set("nowt", other)
        self.assertEqual(denied(other), ["playwright", "railway-mcp-server"])

    def test_a_row_with_neither_worktree_nor_branch_is_refused_for_any_path(self):
        other = self.worktree("wt2", "feat/two")
        self.add_seat("bare", None, None)
        with self.assertRaises(sm.Refused) as ctx:
            self.set("bare", other)
        self.assertIn("neither worktree= nor branch=", str(ctx.exception))
        self.assertFalse(os.path.exists(os.path.join(other, REL)))

    def test_a_path_that_is_not_the_rows_worktree_is_bad_input(self):
        other = self.worktree("wt2", "feat/two")
        with self.assertRaises(address.BadInput):
            self.set(SEAT, other)

    def test_set_refuses_the_callers_own_folder_but_show_does_not(self):
        old = os.getcwd()
        os.chdir(self.wt)
        self.addCleanup(os.chdir, old)
        with self.assertRaises(sm.Refused):
            self.set()
        self.show()

    def test_a_folder_above_every_project_is_refused(self):
        home = os.path.realpath(os.environ["HOME"])
        gitfix.git(home, "init", "-q", "-b", "main")
        with open(roster.path(self.records), "a", encoding="utf-8") as fh:  # a hand-written row: `add` refuses it
            fh.write("seat name=h from=h worktree=%s\n" % home)
        with self.assertRaises((sm.Refused, address.BadInput)):
            self.set("h")

    def test_a_session_workspace_passes_only_when_the_row_names_it_and_it_is_empty_with_no_remote(self):
        ws = os.path.join(self.tmp, "session")
        os.makedirs(ws)
        gitfix.git(ws, "init", "-q", "-b", "main")
        gitfix.git(ws, "commit", "-q", "--allow-empty", "-m", "first")
        self.add_seat("sess", ws)
        self.set("sess")
        self.assertEqual(denied(ws), ["playwright", "railway-mcp-server"])
        ws2 = os.path.join(self.tmp, "session2")
        os.makedirs(ws2)
        gitfix.git(ws2, "init", "-q", "-b", "main")
        self.write(ws2, "f", "x")
        gitfix.git(ws2, "add", "-A")
        gitfix.git(ws2, "commit", "-q", "-m", "work")
        self.add_seat("sess2", ws2)
        with self.assertRaises(sm.Refused):
            self.set("sess2")

    def test_no_such_seat_is_refused(self):
        with self.assertRaises(roster.EditRefused):
            self.set("nobody")


class RetireAndClearTests(Base):
    def setUp(self):
        super().setUp()
        self.policy()
        self.set()

    def retire(self):
        r = roster.read(self.records)
        roster.retire(r, SEAT)

    def test_retire_refuses_while_the_row_records_servers_and_names_the_way_out(self):
        with self.assertRaises(roster.EditRefused) as ctx:
            self.retire()
        self.assertIn("orch-seat-mcp clear", str(ctx.exception))
        self.assertIn("mcp-off=-", str(ctx.exception))
        self.clear()
        self.retire()

    def test_retire_passes_a_row_that_never_recorded_any(self):
        self.clear()
        self.assertEqual(self.row()["mcp-off"], "-")
        self.assertEqual(self.row()["mcp-on"], "-")
        self.retire()

    def test_clear_removes_only_what_set_wrote_and_empties_the_row(self):
        data = self.read_settings()
        data["deniedMcpServers"].append({"serverName": "mine"})
        self.write_settings(data)
        self.on("playwright")
        self.clear()
        self.assertEqual(denied(self.wt), ["mine"])
        self.assertEqual((self.row()["mcp-off"], self.row()["mcp-on"]), ("-", "-"))
        self.assertEqual(self.clear(), ["nothing to clear: the row of s1 records no MCP server"])

    def test_clear_for_a_folder_that_is_gone_only_empties_the_row(self):
        gitfix.git(self.main, "worktree", "remove", "--force", self.wt)
        self.assertFalse(os.path.exists(self.wt))
        self.clear()
        self.assertEqual(self.row()["mcp-off"], "-")

    def test_a_typed_path_that_does_not_exist_cannot_empty_a_row_without_a_worktree(self):
        other = self.worktree("wt2", "feat/two")
        self.add_seat("nowt", None, "feat/two")
        self.set("nowt", other)
        with self.assertRaises(address.BadInput):
            self.clear("nowt", os.path.join(self.tmp, "typo"))
        self.assertNotEqual(self.row("nowt")["mcp-off"], "-")
        self.clear("nowt", os.path.join(self.tmp, "typo"), gone=True)
        self.assertEqual(self.row("nowt")["mcp-off"], "-")

    def test_clear_with_a_broken_settings_file_exits_one_and_keeps_the_row(self):
        self.write(self.wt, REL, "{broken")
        with self.assertRaises(sm.Refused):
            self.clear()
        self.assertNotEqual(self.row()["mcp-off"], "-")


class ShowTests(Base):
    def test_show_reports_what_the_file_says(self):
        self.policy()
        self.set()
        self.assertEqual(self.show(), ["playwright: off", "railway-mcp-server: off (ask first)"])
        self.on("playwright")
        self.assertEqual(self.show(), ["playwright: on", "railway-mcp-server: off (ask first)"])

    def test_show_with_nothing_listed(self):
        self.assertEqual(self.show(), ["nothing listed: no seat-mcp-off line and nothing recorded"])


class OnTests(Base):
    def setUp(self):
        super().setUp()
        self.policy()
        self.set()

    def test_a_plain_server_turns_on_in_this_seat_only(self):
        other = self.worktree("wt2", "feat/two")
        self.add_seat("s2", other, "feat/two")
        self.set("s2")
        before = slurp(os.path.join(other, REL))
        lines = self.on("playwright")
        self.assertEqual(lines[0], "on: playwright in seat s1 only")
        self.assertIn("wait about 12 seconds, then find its tools with ToolSearch", lines)
        self.assertEqual(denied(self.wt), ["railway-mcp-server"])
        self.assertEqual(self.row()["mcp-on"], "playwright")
        self.assertEqual(self.row()["mcp-off"], "railway-mcp-server!")
        self.assertEqual(slurp(os.path.join(other, REL)), before)

    def test_on_twice_or_for_an_unlisted_server_writes_nothing(self):
        self.on("playwright")
        before = slurp(os.path.join(self.wt, REL))
        self.assertEqual(self.on("playwright"), ["already on: playwright in seat s1"])
        self.assertTrue(self.on("other")[0].startswith("not off in seat s1"))
        self.assertEqual(slurp(os.path.join(self.wt, REL)), before)

    def assertNoYes(self, approved, **kw):
        before = slurp(os.path.join(self.wt, REL))
        with self.assertRaises(seatmcp.NoYes):
            self.on("railway-mcp-server", approved)
        self.assertEqual(slurp(os.path.join(self.wt, REL)), before)
        self.assertEqual(self.row()["mcp-on"], "-")

    def test_an_ask_first_server_needs_a_yes(self):
        self.assertNoYes(None)

    def test_a_yes_for_another_seat_server_or_a_no_or_open_or_free_text_is_refused(self):
        self.assertNoYes(self.answered("s2", "railway-mcp-server"))
        self.assertNoYes(self.answered(SEAT, "playwright"))
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", choice=seatmcp.KEEP))
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", choice="anything typed", other=True))
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", choice=seatmcp.ALLOW, other=True,
                                       stamp="20261222T180002.000000Z"))  # free text that reads like the label
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", folder="open"))
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", folder="withdrawn"))
        self.assertNoYes("q-20261222T180000.000000Z-1-deadbeef")  # no such file

    def test_a_yes_asked_before_the_rows_first_set_is_refused(self):
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", created="2020-01-01T00:00:00Z"))

    def test_a_malformed_id_is_bad_input(self):
        with self.assertRaises(address.BadInput):
            self.on("railway-mcp-server", "not-an-id")

    def test_an_acted_question_with_no_answer_is_refused_without_a_traceback(self):
        self.assertNoYes(self.answered(SEAT, "railway-mcp-server", folder="acted", answer=False))

    def test_a_yes_from_answered_acted_and_a_form_filed_question_passes(self):
        qid = self.answered(SEAT, "railway-mcp-server")
        lines = self.on("railway-mcp-server", qid)
        self.assertEqual(lines[0], "on: railway-mcp-server in seat s1 only")
        self.assertEqual(denied(self.wt), ["playwright"])
        self.set()  # back to a clean state for the next two forms of yes
        self.clear()
        self.set()
        form = seatmcp.question_for(SEAT, "railway-mcp-server")
        form["multiSelect"] = False  # the question tool adds it
        self.on("railway-mcp-server", self.answered(SEAT, "railway-mcp-server", folder="acted", question=form,
                                                    stamp="20261222T180001.000000Z"))
        self.assertEqual(denied(self.wt), ["playwright"])

    def test_an_earlier_seats_yes_after_a_purge_and_readd_is_refused(self):
        old = self.answered(SEAT, "railway-mcp-server", created="2026-12-22T10:00:00Z")
        r = roster.read(self.records)
        self.clear()
        roster.retire(r := roster.read(self.records), SEAT)
        roster.purge(r, SEAT)
        roster.write(self.records, r)
        self.add_seat(SEAT, self.wt, "feat/one")
        self.set()
        self.assertNoYes(old)

    def test_a_server_stays_ask_first_after_its_policy_line_is_deleted(self):
        self.policy("")
        self.assertNoYes(None)
        self.assertNoYes(self.answered("s9", "railway-mcp-server"))

    def test_a_server_the_person_denies_is_refused_as_theirs(self):
        data = self.read_settings()
        data["deniedMcpServers"].append({"serverName": "mine"})
        self.write_settings(data)
        with self.assertRaises(sm.Refused) as ctx:
            self.on("mine")
        self.assertIn("did not write", str(ctx.exception))

    def test_a_failed_settings_write_leaves_the_row_naming_the_server_off(self):
        with mock.patch.object(sm, "apply_edit", side_effect=sm.WriteFailed("disk")):
            with self.assertRaises(sm.WriteFailed):
                self.on("playwright")
        self.assertEqual(self.row()["mcp-off"], "playwright,railway-mcp-server!")
        self.assertEqual(self.row()["mcp-on"], "-")

    def test_question_for_is_the_fixed_text(self):
        q = seatmcp.question_for("s1", "railway-mcp-server")
        self.assertEqual(q["question"], "May seat s1 turn on the MCP server railway-mcp-server?")
        self.assertEqual(q["header"], "MCP server")
        self.assertEqual([o["label"] for o in q["options"]], ["Allow for this seat", "Keep it off"])
        questions.validate(q)


class ReadQuestionTests(Base):
    def test_search_order_and_exits(self):
        qid = self.answered(SEAT, "x")
        self.assertEqual(questions.read_question(self.records, qid)[0], "answered")
        with self.assertRaises(address.BadInput):
            questions.read_question(self.records, "nope")
        with self.assertRaises(questions.Refused):
            questions.read_question(self.records, "q-20261222T180000.000000Z-1-00000000")


class CliTests(Base):
    def run_cli(self, *args):
        env = dict(os.environ)
        proc = subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, cwd=self.tmp)
        return proc

    def test_set_show_on_clear_as_subprocesses(self):
        self.policy()
        base = ["--dir", self.records, "--seat", SEAT]
        p = self.run_cli("set", *base)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(denied(self.wt), ["playwright", "railway-mcp-server"])
        self.assertEqual(self.run_cli("show", *base).stdout.splitlines()[0], "playwright: off")
        p = self.run_cli("on", "playwright", *base)
        self.assertEqual((p.returncode, p.stdout.splitlines()[0]), (0, "on: playwright in seat s1 only"))
        p = self.run_cli("on", "railway-mcp-server", *base)
        self.assertEqual(p.returncode, 3)
        self.assertIn("a rule, not a lock", p.stderr)
        self.assertEqual(p.stderr.count("\n"), 1)
        q = self.run_cli("question", "railway-mcp-server", *base)
        self.assertEqual(json.loads(q.stdout)["header"], "MCP server")
        p = self.run_cli("clear", *base)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(denied(self.wt), [])

    def test_exit_codes(self):
        self.assertEqual(self.run_cli("set", "--dir", self.records, "--seat", "nobody").returncode, 3)
        self.policy("- seat-mcp-off: x (ask)\n")
        p = self.run_cli("set", "--dir", self.records, "--seat", SEAT)
        self.assertEqual((p.returncode, p.stderr.count("\n")), (2, 1))
        self.policy()
        self.write(self.wt, REL, "{broken")
        p = self.run_cli("set", "--dir", self.records, "--seat", SEAT)
        self.assertEqual((p.returncode, p.stderr.count("\n")), (1, 1))
        self.assertNotIn("Traceback", p.stderr)

    def test_the_help_says_ask_first_is_a_rule_not_a_lock(self):
        p = self.run_cli("--help")
        self.assertEqual(p.returncode, 0)
        self.assertIn("not a lock", slurp(CLI))


if __name__ == "__main__":
    unittest.main()

"""Tests for the form path on disk: `questions.file_form` files the question tool's questions before the form shows,
`questions.record_form` records the replies when it returns, both bound by the tool call's id, and `hooks_verdict`
decides whether the commands say the hooks do it.

Every test runs against a scratch records root. HOME and CLAUDE_CONFIG_DIR point into the scratch dir, so nothing
reads or writes a real config.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import address, questioncount, questions

SESSION = "sess-1"


def item(text="Which way?", header="Pick", labels=("A", "B"), multi=False):
    return {"question": text, "header": header, "multiSelect": multi,
            "options": [{"label": l, "description": "the %s way" % l} for l in labels]}


class FormCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.records = os.path.join(self.root, "effort")
        os.makedirs(self.records)
        cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(cfg)
        self.env = {"HOME": self.tmp, "CLAUDE_CONFIG_DIR": cfg, "CLAUDE_CODE_SESSION_ID": SESSION}
        with open(os.path.join(cfg, "orchestrator-policy.md"), "w") as fh:
            fh.write("- records-root: %s\n" % self.root)
        address.set_state(self.records, "tok", 0, "online", name="orch-01", session=SESSION)

    def names(self, folder):
        d = os.path.join(self.records, "questions", folder)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def load(self, folder, qid):
        with open(os.path.join(self.records, "questions", folder, qid + ".json")) as fh:
            return json.load(fh)

    def file(self, items, call="toolu_1", session=SESSION):
        return questions.file_form(self.records, session, call, items)

    def record(self, items, answers, call="toolu_1", session=SESSION):
        return questions.record_form(self.records, session, call, items, answers)


class SessionHolderTests(FormCase):
    def test_online_matching_session(self):
        self.assertEqual(questions._session_holder(self.records, SESSION)["name"], "orch-01")

    def test_refusals(self):
        for session in ("other", None, ""):
            with self.assertRaises(address.Refused):
                questions._session_holder(self.records, session)

    def test_reseating_and_closed_refuse(self):
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        with self.assertRaises(address.Refused):
            questions._session_holder(self.records, SESSION)

    def test_no_address_refuses(self):
        os.unlink(address.address_path(self.records))
        with self.assertRaises(address.Refused):
            questions._session_holder(self.records, SESSION)

    def test_legacy_address_without_token_refuses(self):
        with open(address.address_path(self.records), "w") as fh:
            fh.write("orch-01\nstate: online\nsession: %s\n" % SESSION)
        with self.assertRaises(address.Refused):
            questions._session_holder(self.records, SESSION)


class HereRecordsTests(FormCase):
    def test_online_holder_is_here(self):
        self.assertEqual(questioncount.here_records(self.env, SESSION), self.records)

    def test_other_session_none_reseating(self):
        self.assertIsNone(questioncount.here_records(self.env, "other"))
        self.assertIsNone(questioncount.here_records(self.env, None))
        address.set_state(self.records, "tok", 1, "reseating", bound_minutes=20)
        self.assertIsNone(questioncount.here_records(self.env, SESSION))

    def test_no_root(self):
        shutil.rmtree(self.root)
        self.assertIsNone(questioncount.here_records(self.env, SESSION))


class FileFormTests(FormCase):
    def test_files_each_item_as_given(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        self.assertEqual([r["status"] for r in rows], ["filed", "filed"])
        self.assertEqual(len(self.names("open")), 2)
        data = self.load("open", rows[0]["id"])
        self.assertEqual(data["question"], item())
        self.assertIsNone(data["context"])
        self.assertEqual(sorted(data), ["blocking", "context", "created", "id", "notified_at", "question"])

    def test_same_call_twice_writes_nothing_new(self):
        first = self.file([item()])
        second = self.file([item()])
        self.assertEqual([r["id"] for r in first], [r["id"] for r in second])
        self.assertEqual(len(self.names("open")), 1)

    def test_an_added_question_is_reused(self):
        path = questions.add(self.records, "tok", item())
        rows = self.file([item()])
        self.assertEqual(rows[0]["status"], "on disk")
        self.assertEqual(rows[0]["id"] + ".json", os.path.basename(path))
        self.assertEqual(len(self.names("open")), 1)

    def test_same_text_other_options_is_a_new_file_that_names_the_old(self):
        old = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        rows = self.file([item(labels=("A", "C"))])
        self.assertEqual(rows[0]["status"], "filed")
        self.assertEqual(rows[0]["replaces"], old)
        self.assertEqual(len(self.names("open")), 2)

    def test_two_identical_items_bind_two_files(self):
        rows = self.file([item(), item()])
        self.assertEqual(len({r["id"] for r in rows}), 2)
        self.assertEqual(len(self.names("open")), 2)

    def test_malformed_item_skipped_others_filed(self):
        rows = self.file([{"question": "x"}, item()])
        self.assertEqual(rows[0]["status"], "skipped")
        self.assertTrue(rows[0]["reason"])
        self.assertEqual(rows[1]["status"], "filed")

    def test_validate_is_not_applied(self):
        rows = self.file([item(text="No question mark", header="A header over twelve")])
        self.assertEqual(rows[0]["status"], "filed")

    def test_other_session_refused_nothing_written(self):
        with self.assertRaises(address.Refused):
            self.file([item()], session="other")
        self.assertEqual(self.names("open"), [])

    def test_bad_call_id(self):
        for call in (None, "", "../x", "a" * 200):
            with self.assertRaises(address.BadInput):
                self.file([item()], call=call)
        self.assertEqual(self.names("open"), [])


class RecordFormTests(FormCase):
    def test_label_recorded_with_session_and_epoch(self):
        rows = self.file([item()])
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "recorded")
        data = self.load("answered", rows[0]["id"])
        self.assertEqual(data["answer"]["choice"], "A")
        self.assertEqual(data["answer"]["session_name"], "orch-01")
        self.assertEqual(data["answer"]["epoch"], 1)
        self.assertFalse(data["answer"]["other"])

    def test_only_the_bound_file_is_answered(self):
        a = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        b = os.path.basename(questions.add(self.records, "tok", item("Which colour?", "Colour")))[:-5]
        rows = self.file([item()])
        self.assertEqual(rows[0]["id"], a)
        self.record([item()], {"Which way?": "B"})
        self.assertEqual(self.names("answered"), [a + ".json"])
        self.assertEqual(self.names("open"), [b + ".json"])

    def test_typed_text_on_single_select(self):
        rows = self.file([item()])
        out = self.record([item()], {"Which way?": "medium, please"})
        self.assertEqual(out[0]["status"], "typed")
        data = self.load("answered", rows[0]["id"])
        self.assertEqual(data["answer"]["choice"], "medium, please")
        self.assertTrue(data["answer"]["other"])

    def test_skip_and_unanswered_left_open(self):
        self.file([item(), item("Which colour?", "Colour")])
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": " Skip "})
        self.assertEqual([r["status"] for r in out], ["left open", "left open"])
        self.assertEqual(len(self.names("open")), 2)

    def test_pick_list(self):
        fruit = item("Which fruit?", "Fruit", ("Apple", "Pear", "Plum"), multi=True)
        rows = self.file([fruit])
        self.record([fruit], {"Which fruit?": "Plum, Apple, kiwi"})
        data = self.load("answered", rows[0]["id"])
        self.assertEqual(data["answer"]["choices"], ["Apple", "Plum"])
        self.assertEqual(data["answer"]["notes"], "kiwi")

    def test_pick_list_label_with_a_comma_is_left_open(self):  # the joined reply cannot be split reliably
        q = item("Which plan?", "Plan", ("Yes, but later", "Yes", "No"), multi=True)
        self.file([q])
        out = self.record([q], {"Which plan?": "Yes, but later, No, after the freeze"})
        self.assertEqual(out[0]["status"], "left open")
        self.assertIn('("Yes, but later")', out[0]["why"])
        self.assertEqual(self.names("answered"), [])

    def test_typed_text_found_answered_is_still_typed(self):  # the other plugin's hook recorded it first
        self.file([item()])
        self.record([item()], {"Which way?": "what is B?"})
        out = self.record([item()], {"Which way?": "what is B?"})
        self.assertEqual((out[0]["status"], out[0]["choice"]), ("typed", "what is B?"))
        self.assertIn("typed text", questions.form_recorded_line(self.records, out))

    def test_non_string_reply_is_named(self):
        self.assertEqual(questions.map_reply(item(), ["A"]), (None, "the reply is not text"))
        self.assertEqual(questions.map_reply(item(), None), (None, "unanswered"))

    def test_pick_list_without_a_label_left_open_when_the_form_was_not_reached(self):
        fruit = item("Which fruit?", "Fruit", ("Apple", "Pear"), multi=True)
        self.file([item(), fruit])
        out = self.record([item(), fruit], {"Which fruit?": "kiwi"})  # the single-select has no reply
        self.assertEqual([r["status"] for r in out], ["left open", "left open"])
        self.assertEqual(len(self.names("open")), 2)


    def test_no_binding_records_nothing(self):
        questions.add(self.records, "tok", item())
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "not bound")
        self.assertEqual(self.names("answered"), [])

    def test_second_post_reports_the_recorded_answer(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A"})
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "recorded")
        self.assertEqual(out[0]["choice"], "A")
        self.assertEqual(out[0]["id"], rows[0]["id"])

    def test_binding_kept_so_the_second_post_reports_the_answer(self):
        rows = self.file([item()])  # the other plugin's hook records the same call: it must read `recorded`, not
        self.record([item()], {"Which way?": "A"})  # `not bound`: the binding outlives the record
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual((out[0]["status"], out[0]["id"], out[0]["choice"]), ("recorded", rows[0]["id"], "A"))

    def test_old_bindings_are_pruned_at_filing(self):
        self.file([item()], call="toolu_old")
        old = os.path.join(self.records, "questions", ".bind", "toolu_old.json")
        os.utime(old, (1, 1))
        self.file([item("Which colour?", "Colour")], call="toolu_new")
        self.assertEqual(self.names(".bind"), ["toolu_new.json"])

    def test_a_failing_item_does_not_undo_the_others(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        os.unlink(os.path.join(self.records, "questions", "open", rows[1]["id"] + ".json"))
        with open(os.path.join(self.records, "questions", "open", rows[1]["id"] + ".json"), "w") as fh:
            fh.write("{not json")
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A", "Which colour?": "B"})
        self.assertEqual(out[0]["status"], "recorded")
        self.assertEqual(out[1]["status"], "failed")
        self.assertTrue(out[1]["why"])

    def test_withdrawn_bound_id_not_open(self):
        rows = self.file([item()])
        questions.withdraw(self.records, rows[0]["id"], "gone", token="tok")
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "not open")
        self.assertEqual(out[0]["where"], "withdrawn")

    def test_other_session_refused(self):
        self.file([item()])
        with self.assertRaises(address.Refused):
            self.record([item()], {"Which way?": "A"}, session="other")
        self.assertEqual(self.names("answered"), [])


FRUIT = item("Which fruit?", "Fruit", ("Apple", "Pear"), multi=True)


class EmptyPickTests(FormCase):
    """A pick list submitted with nothing ticked is answered with no pick, when the form shows it was reached: every
    single-select in the form has an answer of its own, a label or typed text but not `skip` (the tool result cannot
    tell an unticked pick list from one the person never reached)."""

    def assert_none_picked(self, row, notes=None):
        self.assertEqual((row["status"], row["choice"], row["notes"]), ("recorded", questions.NONE_PICKED, notes))
        data = self.load("answered", row["id"])
        self.assertEqual(data["answer"]["choices"], [])
        self.assertEqual(data["answer"]["choice"], questions.NONE_PICKED)
        self.assertEqual(data["answer"]["notes"], notes)
        self.assertIs(data["answer"]["other"], False)

    def test_missing_key_is_none_picked(self):
        self.file([FRUIT])
        self.assert_none_picked(self.record([FRUIT], {})[0])
        self.assertEqual(self.names("open"), [])

    def test_blank_string_is_none_picked(self):
        self.file([FRUIT])
        self.assert_none_picked(self.record([FRUIT], {"Which fruit?": "  "})[0])

    def test_empty_list_is_none_picked(self):
        self.file([FRUIT])
        self.assert_none_picked(self.record([FRUIT], {"Which fruit?": []})[0])

    def test_text_with_no_label_is_none_picked_with_notes(self):
        self.file([FRUIT])
        self.assert_none_picked(self.record([FRUIT], {"Which fruit?": "kiwi"})[0], notes="kiwi")

    def test_issue_form_single_select_answered_and_two_pick_lists_empty(self):
        a = item("Which veg?", "Veg", ("Leek", "Kale"), multi=True)
        b = item("Which nut?", "Nut", ("Pecan", "Cashew"), multi=True)
        form = [item(), FRUIT, a, b]
        self.file(form)
        out = self.record(form, {"Which way?": "B", "Which fruit?": "Pear"})
        self.assertEqual([r["status"] for r in out], ["recorded"] * 4)
        self.assertEqual([r["choice"] for r in out], ["B", "Pear", questions.NONE_PICKED, questions.NONE_PICKED])
        self.assertEqual(self.names("open"), [])

    def test_unanswered_single_select_keeps_an_empty_pick_list_open(self):
        form = [item(), FRUIT]
        self.file(form)
        out = self.record(form, {})
        self.assertEqual([r["status"] for r in out], ["left open", "left open"])
        self.assertIn("single-select", out[1]["why"])
        self.assertEqual(len(self.names("open")), 2)

    def test_skip_on_the_single_select_keeps_an_empty_pick_list_open(self):  # `skip` defers, so it shows no walk
        form = [item(), FRUIT]
        self.file(form)
        for reply in ("skip", " SKIP "):
            with self.subTest(reply=reply):
                out = self.record(form, {"Which way?": reply})
                self.assertEqual([r["status"] for r in out], ["left open", "left open"])
                self.assertIn("single-select", out[1]["why"])
        self.assertEqual(self.names("answered"), [])
        out = self.record(form, {"Which way?": "typed text"})  # control: typed text is an answer, so it was reached
        self.assertEqual([(r["status"], r["choice"]) for r in out],
                         [("typed", "typed text"), ("recorded", questions.NONE_PICKED)])

    def test_no_answers_dict_records_nothing(self):  # a Post that carried no answers is not a submitted form
        self.file([FRUIT])
        for answers in (None, [], "Pear"):
            with self.subTest(answers=answers):
                out = self.record([FRUIT], answers)
                self.assertEqual(out[0]["status"], "left open")
        self.assertEqual(self.names("answered"), [])

    def test_comma_label_with_an_empty_reply_is_none_picked(self):  # nothing to split: the comma does not matter
        q = item("Which plan?", "Plan", ("Yes, but later", "No"), multi=True)
        self.file([q])
        self.assert_none_picked(self.record([q], {})[0])

    def test_found_answered_by_the_other_hook_reports_none_picked(self):
        self.file([FRUIT])
        self.record([FRUIT], {})
        self.assert_none_picked(self.record([FRUIT], {})[0])

    def test_typed_notes_on_an_empty_pick_get_the_clarify_hint(self):
        self.file([FRUIT])
        out = self.record([FRUIT], {"Which fruit?": "what is Pear?"})
        line = questions.form_recorded_line(self.records, out)
        self.assertIn("= %s + what is Pear?" % questions.NONE_PICKED, line)
        self.assertIn("if they ask for clarification", line)
        self.assertIn("read the text before you act on none: it may name picks", line)
        self.assertIn("acted %s --dir %s --token <yours> (it is recorded, so it cannot be withdrawn)"
                      % (out[0]["id"], self.records), line)
        self.file([FRUIT], call="toolu_2")  # control: an empty pick with no notes gets no hint
        rows = self.record([FRUIT], {}, call="toolu_2")
        self.assertEqual(rows[0]["status"], "recorded")
        self.assertNotIn("clarification", questions.form_recorded_line(self.records, rows))

    def test_post_failure_line_names_none(self):  # a failed Post leaves the by-hand step: an empty pick has no label
        line = questions.form_failed_line(self.records, "PostToolUse", "toolu_1", "boom")
        self.assertIn("--choice <label> (--none for a pick list submitted with nothing ticked, when every "
                      "single-select in its form has an answer other than skip)", line)

    def test_skip_alone_on_a_pick_list_stays_open(self):  # as on a single-select: `skip` defers, it does not answer
        self.file([FRUIT])
        for reply in ("skip", " SKIP "):
            with self.subTest(reply=reply):
                out = self.record([FRUIT], {"Which fruit?": reply})
                self.assertEqual((out[0]["status"], out[0]["why"]), ("left open", "skip"))
        self.assertEqual(self.names("answered"), [])
        out = self.record([FRUIT], {"Which fruit?": "Pear, skip"})  # control: a label with it is an answer
        self.assertEqual((out[0]["status"], out[0]["choice"], out[0]["notes"]), ("recorded", "Pear", "skip"))

    def test_list_prints_none_picked(self):
        self.file([FRUIT])
        self.record([FRUIT], {})
        from orchlib import bootrows
        rows = bootrows.question_rows(self.records, None)
        self.assertEqual([k for k, _l, _f in rows], ["answered"])
        self.assertTrue(rows[0][1][0].endswith("Fruit %s" % questions.NONE_PICKED), rows[0][1][0])

    def test_list_shows_typed_text_on_an_empty_pick(self):  # a request to clarify must not read as a bare none
        veg = item("Which veg?", "Veg", ("Leek", "Kale"), multi=True)
        self.file([FRUIT, veg])
        self.record([FRUIT, veg], {"Which fruit?": "what is Pear?", "Which veg?": "Kale, and soon"})
        from orchlib import bootrows
        lines = sorted(r[1][0] for r in bootrows.question_rows(self.records, None))
        self.assertTrue(any(l.endswith("Fruit %s + what is Pear?" % questions.NONE_PICKED) for l in lines), lines)
        self.assertTrue(any(l.endswith("Veg Kale") for l in lines), lines)  # control: a pick's notes stay as before


class FormReachedTests(unittest.TestCase):
    def test_reached(self):
        reached = questions.form_reached
        self.assertTrue(reached([FRUIT], {}))
        self.assertTrue(reached([item(), FRUIT], {"Which way?": "A"}))
        self.assertFalse(reached([item(), FRUIT], {"Which way?": "skip"}))  # `skip` defers: no walk shown
        self.assertFalse(reached([item(), FRUIT], {"Which way?": " Skip "}))
        self.assertTrue(reached([item(), FRUIT], {"Which way?": "skip it, A"}))  # not `skip` alone: typed text
        self.assertTrue(reached([item(), FRUIT], {"Which way?": "typed text"}))
        self.assertFalse(reached([item(), FRUIT], {}))
        self.assertFalse(reached([item(), FRUIT], {"Which way?": " "}))
        self.assertFalse(reached([item(), FRUIT], {"Which way?": ["A"]}))  # not text: not a reply of its own
        self.assertFalse(reached([FRUIT], None))
        self.assertFalse(reached([FRUIT], []))
        self.assertFalse(reached(None, {}))

    def test_a_shared_single_select_text_is_not_reached(self):  # the tool returns one answer for both
        self.assertFalse(questions.form_reached([item(), item(header="Other"), FRUIT], {"Which way?": "A"}))


class LineTests(FormCase):
    def test_filed_line_names_ids_and_the_after_form_line(self):
        rows = self.file([item(), {"question": "x"}])
        line = questions.form_filed_line(self.records, rows)
        self.assertIn("on disk before the form showed", line)
        self.assertIn(rows[0]["id"], line)
        self.assertIn("NOT on disk", line)
        self.assertIn("if no form showed, withdraw", line)

    def test_filed_line_names_the_replaced_question(self):
        old = os.path.basename(questions.add(self.records, "tok", item()))[:-5]
        line = questions.form_filed_line(self.records, self.file([item(labels=("A", "C"))]))
        self.assertIn("withdraw %s if it replaces it" % old, line)

    def test_recorded_line_names_acted_and_typed_words(self):
        rows = self.file([item(), item("Which colour?", "Colour")])
        out = self.record([item(), item("Which colour?", "Colour")], {"Which way?": "A", "Which colour?": "teal?"})
        line = questions.form_recorded_line(self.records, out)
        self.assertIn("%s Pick = A" % rows[0]["id"], line)
        self.assertIn("then orch-questions acted <id>", line)
        self.assertIn('typed text "teal?"', line)
        self.assertIn("run orch-questions acted %s --dir %s" % (rows[1]["id"], self.records), line)
        self.assertIn("as a new question the way orch-questions how says", line)
        self.assertNotIn("orch-questions withdraw", line)

    def test_the_typed_line_command_runs(self):  # the command the typed line names works on an answered file
        import re
        import subprocess
        rows = self.file([item()])
        line = questions.form_recorded_line(self.records, self.record([item()], {"Which way?": "which branch?"}))
        cmd = re.search(r"run (orch-questions acted \S+ --dir \S+) --token <yours>", line).group(1).split()
        proc = subprocess.run([sys.executable, os.path.join(PLUGIN, "bin", cmd[0])] + cmd[1:] + ["--token", "tok"],
                              capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.names("acted"), [rows[0]["id"] + ".json"])

    def test_recorded_line_names_left_open_and_not_bound(self):
        self.file([item()])
        line = questions.form_recorded_line(self.records, self.record([item()], {}))
        self.assertIn("Left open", line)
        line = questions.form_recorded_line(self.records, self.record([item()], {"Which way?": "A"}, call="toolu_9"))
        self.assertIn("NOT recorded", line)


class VerdictTests(FormCase):
    def install_preset(self, enabled=True, with_hook=True):
        path = os.path.join(self.tmp, "preset")
        os.makedirs(os.path.join(path, "hooks"), exist_ok=True)
        if with_hook:
            open(os.path.join(path, "hooks", "question_mark.py"), "w").close()
        plugins = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "plugins")
        os.makedirs(plugins, exist_ok=True)
        with open(os.path.join(plugins, "installed_plugins.json"), "w") as fh:
            json.dump({"plugins": {"orchestrator-paradev@m": [{"scope": "user", "installPath": path}]}}, fh)
        with open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"), "w") as fh:
            json.dump({"enabledPlugins": {"orchestrator-paradev@m": enabled}}, fh)

    def test_here_with_preset_hook(self):
        self.install_preset()
        questions.stamp_mark_hook(self.records, SESSION)  # the preset's hook runs the core's filing too, so it is evidence of both
        self.assertEqual(questions.hooks_verdict(self.records, self.env), (True, True, None))
        self.assertIn("hooks re-mark your sidebar row", questions.mark_step(self.records, self.env))

    def test_installed_but_not_seen_since_online(self):  # a file on disk is not a loaded hook
        self.install_preset()
        questions.stamp_form_hook(self.records, SESSION)
        filing, marking, reason = questions.hooks_verdict(self.records, self.env)
        self.assertEqual((filing, marking), (True, False))
        self.assertIn("has not run", reason)
        questions.stamp_mark_hook(self.records, SESSION)
        os.utime(os.path.join(self.records, "mark-hook-seen"), (1, 1))  # stamped before this session went online
        self.assertFalse(questions.hooks_verdict(self.records, self.env)[1])

    def test_not_here(self):
        self.install_preset()
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="other")
        filing, marking, reason = questions.hooks_verdict(self.records, env)
        self.assertEqual((filing, marking), (False, False))
        self.assertIn("not the online holder", reason)
        step = questions.mark_step(self.records, env)
        self.assertIn("by hand", step)
        self.assertIn("not the online holder", step)

    def test_no_session_id(self):
        env = dict(self.env)
        del env["CLAUDE_CODE_SESSION_ID"]
        self.assertFalse(questions.hooks_verdict(self.records, env)[0])

    def test_filing_needs_a_question_hook_seen_since_online(self):  # a plugin updated mid-session has no hooks yet
        filing, marking, reason = questions.hooks_verdict(self.records, self.env)
        self.assertEqual((filing, marking), (False, False))
        self.assertIn("no question hook has run", reason)
        questions.stamp_form_hook(self.records, SESSION)
        os.utime(os.path.join(self.records, "form-hook-seen"), (1, 1))  # stamped before this session went online
        self.assertFalse(questions.hooks_verdict(self.records, self.env)[0])
        questions.stamp_form_hook(self.records, SESSION)
        self.assertTrue(questions.hooks_verdict(self.records, self.env)[0])

    def test_the_form_hook_stamps_when_it_acts(self):
        payload = {"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                   "tool_use_id": "toolu_1", "tool_input": {"questions": [item()]}}
        questions.form_hook(self.env, payload)
        self.assertTrue(os.path.isfile(os.path.join(self.records, "form-hook-seen")))

    def test_mark_step_survives_a_verdict_that_raises(self):
        real = questioncount.here_records
        questioncount.here_records = lambda env, session: 1 / 0
        try:
            step = questions.mark_step(self.records, self.env)
        finally:
            questioncount.here_records = real
        self.assertIn("by hand", step)
        self.assertIn("ZeroDivisionError", step)

    def test_here_without_the_preset_hook(self):
        questions.stamp_form_hook(self.records, SESSION)
        for kwargs in ({"with_hook": False}, {"enabled": False}):
            self.install_preset(**kwargs)
            filing, marking, reason = questions.hooks_verdict(self.records, self.env)
            self.assertEqual((filing, marking), (True, False), kwargs)
            self.assertIn("mark hook is not installed", reason)

    def test_how_steps_form_both_ways(self):
        lines = ["form", "footer: seen 5s ago", "mode: auto (default)"]
        questions.stamp_form_hook(self.records, SESSION)
        step = questions.how_steps(self.records, lines, False, env=self.env)[0]
        self.assertIn("hooks file each question", step)
        self.assertIn("orch-questions add", step)
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="other")
        step = questions.how_steps(self.records, lines, False, env=env)[0]
        self.assertIn("the hooks will not file", step)
        self.assertIn("orch-questions add first", step)



class CopilotRoundTests(FormCase):
    """The eight findings of the first Copilot review, one red-first test each (the numbers follow addendum 3)."""

    PRE = {"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
           "tool_use_id": "toolu_1", "tool_input": {"questions": [item()]}}

    @property
    def ctx_env(self):
        return dict(self.env, ORCH_HOOK_SYNC_CONTEXT="1")

    def test_1_ambiguous_decomposition_is_left_open(self):
        q = item("Which plan?", "Plan", ("A, B", "A", "B"), multi=True)
        rows = self.file([q])
        out = self.record([q], {"Which plan?": "A, B"})
        self.assertEqual(out[0]["status"], "left open")
        self.assertIn("ambiguous", out[0]["why"])
        self.assertEqual(self.names("answered"), [])
        line = questions.form_recorded_line(self.records, out)
        self.assertIn('"A, B"', line)
        self.assertIn("orch-questions answer %s" % rows[0]["id"], line)

    def test_1_overlapping_comma_labels_are_left_open(self):  # Copilot's case: `A, B, C` / `A, B` / `C`
        q = item("Which plan?", "Plan", ("A, B, C", "A, B", "C"), multi=True)
        self.file([q])
        out = self.record([q], {"Which plan?": "A, B, C"})
        self.assertEqual(out[0]["status"], "left open")
        self.assertEqual(self.names("answered"), [])

    def test_1_a_single_select_comma_label_still_matches_exactly(self):  # control: single-select is unchanged
        q = item("Which plan?", "Plan", ("Yes, but later", "No"))
        self.assertEqual(questions.map_reply(q, "Yes, but later")[0][0], ["Yes, but later"])

    def test_2_a_hook_that_lost_the_address_writes_no_stamp_and_syncs_nothing(self):
        real = questioncount.here_records
        questioncount.here_records = lambda env, session: self.records  # the check passed, then the address moved on
        try:
            payload = dict(self.PRE, session_id="other")
            self.assertEqual(questions.form_hook(self.env, payload), (None, None))
            self.assertIsNone(questions.hook_sync(self.env, payload))
        finally:
            questioncount.here_records = real
        self.assertFalse(os.path.exists(os.path.join(self.records, "form-hook-seen")))
        self.assertFalse(os.path.exists(os.path.join(self.records, "mark-hook-seen")))
        self.assertEqual(self.names("open"), [])

    def test_6_an_unreadable_answered_file_is_a_failed_row_not_an_abort(self):
        two = [item(), item("Which colour?", "Colour")]
        rows = self.file(two)
        self.record(two, {"Which way?": "A"})
        with open(os.path.join(self.records, "questions", "answered", rows[0]["id"] + ".json"), "w") as fh:
            fh.write("{not json")
        out = self.record(two, {"Which way?": "A", "Which colour?": "B"})
        self.assertEqual(out[0]["status"], "failed")
        self.assertEqual(out[1]["status"], "recorded")

    def test_7_a_predecessors_stamp_does_not_count_after_a_rename(self):
        questions.stamp_form_hook(self.records, SESSION)
        self.assertTrue(questions.hooks_verdict(self.records, self.env)[0])
        address.rename(self.records, "tok", "orch-01", session="sess-2")  # `since` stays
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="sess-2")
        self.assertFalse(questions.hooks_verdict(self.records, env)[0])
        questions.stamp_form_hook(self.records, "sess-2")
        self.assertTrue(questions.hooks_verdict(self.records, env)[0])

    def test_8_hook_sync_carries_the_line_and_it_is_said_once(self):
        first = questions.hook_sync(self.ctx_env, self.PRE)  # the preset's hook first
        self.assertEqual(first[0], self.records)
        self.assertIn("on disk before the form showed", first[2])
        again = questions.form_hook(self.env, self.PRE)  # then the core's hook: the line was said
        self.assertEqual(again, (self.records, None))
        self.assertEqual(len(self.names("open")), 1)

    def test_8_core_first_then_the_preset_says_nothing(self):
        _records, line = questions.form_hook(self.env, self.PRE)
        self.assertIn("on disk before the form showed", line)
        self.assertIsNone(questions.hook_sync(self.ctx_env, self.PRE)[2])

    def test_8_a_preset_that_did_not_ask_leaves_the_line_to_the_core(self):  # an older preset prints nothing
        self.assertIsNone(questions.hook_sync(self.env, self.PRE)[2])
        self.assertIn("on disk before", questions.form_hook(self.env, self.PRE)[1])

    def test_8_hook_sync_main_prints_the_context_only_when_asked(self):
        raw = json.dumps(self.PRE)
        _code, plain, _err = questioncount.hook_sync_main(raw, self.env)
        self.assertEqual(len(plain.splitlines()), 2)
        raw2 = json.dumps(dict(self.PRE, tool_use_id="toolu_2"))
        _code, asked, _err = questioncount.hook_sync_main(raw2, dict(self.env, ORCH_HOOK_SYNC_CONTEXT="1"))
        lines = asked.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("on disk before the form showed", json.loads(lines[2]))


class CopilotRound2Tests(FormCase):
    """The second Copilot review's findings (addendum 4), red before each fix; letters follow the review."""

    def test_a_several_open_files_of_one_shape_bind_none(self):
        first = questions.add(self.records, "tok", item(), context="one")
        second = questions.add(self.records, "tok", item(), context="two")
        rows = self.file([item()])
        self.assertEqual((rows[0]["status"], rows[0]["id"]), ("ambiguous", None))
        self.assertIn(os.path.basename(first)[:-5] if first.endswith(".json") else first, rows[0]["reason"])
        self.assertEqual(len(self.names("open")), 2)  # nothing new filed
        out = self.record([item()], {"Which way?": "A"})
        self.assertEqual(out[0]["status"], "left open")
        self.assertEqual(self.names("answered"), [])
        line = questions.form_recorded_line(self.records, out)
        self.assertIn("orch-questions answer", line)
        self.assertIn("ambiguous", line)
        self.assertTrue(second)

    def test_b_two_items_with_one_text_are_both_left_open(self):
        two = [item(), item()]
        self.file(two)
        out = self.record(two, {"Which way?": "A"})
        self.assertEqual([r["status"] for r in out], ["left open", "left open"])
        self.assertIn("ambiguous", out[0]["why"])
        self.assertEqual(self.names("answered"), [])

    def test_b_an_unbound_item_still_shares_the_answer_key(self):
        questions.add(self.records, "tok", item(), context="one")
        questions.add(self.records, "tok", item(), context="two")  # the first item below matches both: bound to none
        other = item(labels=("X", "Y"))  # same text, other options: files new, gets an id
        rows = self.file([item(), other])
        self.assertEqual((rows[0]["status"], rows[1]["status"]), ("ambiguous", "filed"))
        out = self.record([item(), other], {"Which way?": "X"})
        self.assertEqual([r["status"] for r in out], ["left open", "left open"])
        self.assertEqual(self.names("answered"), [])

    def test_c_a_failed_publish_names_the_ids_already_filed(self):
        three = [item("One?", "One"), item("Two?", "Two"), item("Three?", "Three")]
        real, calls = questions._publish_new, []

        def flaky(records, body):
            calls.append(1)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(records, body)
        questions._publish_new = flaky
        payload = {"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                   "tool_use_id": "toolu_9", "tool_input": {"questions": three}}
        try:
            _records, line = questions.form_hook(self.env, payload)
        finally:
            questions._publish_new = real
        filed = self.names("open")
        self.assertEqual(len(filed), 1)
        self.assertIn(filed[0][:-5], line)
        self.assertIn("NOT on disk", line)
        self.assertIn("withdraw", line)

    def test_d_a_marker_failure_does_not_swallow_the_line(self):
        real = os.open

        def deny(path, *a, **k):
            if str(path).endswith(".said"):
                raise OSError(13, "Permission denied")
            return real(path, *a, **k)
        os.open = deny
        try:
            _records, line = questions.form_hook(self.env, TestPre.PAYLOAD)
        finally:
            os.open = real
        self.assertIn("on disk before the form showed", line)

    def test_e_the_recorded_line_carries_the_mark_verdict(self):
        pre = TestPre.PAYLOAD
        questions.form_hook(self.env, pre)
        post = dict(pre, hook_event_name="PostToolUse", tool_response={"answers": {"Which way?": "A"}})
        _records, line = questions.form_hook(self.env, post)
        self.assertIn("by hand", line)  # no mark hook seen this session
        self.assertIn("recorded", line)

    def test_e_the_preset_path_needs_no_by_hand_step(self):  # control: hook-sync runs inside the mark hook
        pre = TestPre.PAYLOAD
        questions.hook_sync(dict(self.env, ORCH_HOOK_SYNC_CONTEXT="1"), pre)
        post = dict(pre, hook_event_name="PostToolUse", tool_response={"answers": {"Which way?": "A"}})
        got = questions.hook_sync(dict(self.env, ORCH_HOOK_SYNC_CONTEXT="1"), post)
        self.assertIn("recorded", got[2])
        self.assertNotIn("by hand", got[2])


class TestPre:
    PAYLOAD = {"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
               "tool_use_id": "toolu_1", "tool_input": {"questions": [item()]}}


class HookSyncMainTests(FormCase):
    def test_here_prints_records_and_count(self):
        code, out, err = questioncount.hook_sync_main(json.dumps({"session_id": SESSION, "hook_event_name": "Stop"}),
                                                      self.env)
        self.assertEqual((code, out.splitlines(), err), (0, [self.records, "0"], ""))

    def test_a_failure_is_one_line_exit_1(self):  # the preset's hook reports the line; never a traceback
        real = questions.hook_sync

        def boom(env, data):
            raise OSError(20, "Not a directory")

        questions.hook_sync = boom
        try:
            code, out, err = questioncount.hook_sync_main(json.dumps({"session_id": SESSION}), self.env)
        finally:
            questions.hook_sync = real
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "orch-questions: hook-sync failed: NotADirectoryError: [Errno 20] Not a directory\n")

    def test_a_payload_naming_another_session_is_refused(self):
        """Run inside one session, a payload naming another (the holder's id is plain text in the address file) is
        exit 3 and syncs nothing: only that session's own hook may file or answer its questions. Control: the same
        payload under the holder's own variable syncs."""
        real, calls = questions.hook_sync, []
        questions.hook_sync = lambda env, data: calls.append(data)
        try:
            raw = json.dumps({"session_id": SESSION, "hook_event_name": "Stop"})
            self.assertEqual(questioncount.hook_sync_main(raw, dict(self.env, CLAUDE_CODE_SESSION_ID="intruder-1")),
                             (3, "", ""))
            self.assertEqual(calls, [])
            questioncount.hook_sync_main(raw, self.env)  # control
            self.assertEqual(len(calls), 1)
        finally:
            questions.hook_sync = real

    def test_not_here_and_bad_payload(self):
        self.assertEqual(questioncount.hook_sync_main(json.dumps({"session_id": "other"}), self.env), (3, "", ""))
        self.assertEqual(questioncount.hook_sync_main("[1]", self.env)[0], 2)


if __name__ == "__main__":
    unittest.main()

"""The modes the plugins' writers leave, one assertion per writer, under umask 022 (so a right mode is the writer's,
not the umask's). Mode bits only: CI runs as root, where a refusal never happens.

Helper behaviour is `test_private`; the rule that keeps new writers on the helper is `test_private_writes`.
"""
import datetime
import os
import stat
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator", "lib"))
sys.path.insert(0, os.path.join(PLUGINS, "orchestrator-paradev", "lib"))

from orchlib import address, continuation, inbox, pointer, questions, roster
import seatreseat
import test_roster  # module import: its BASE is a valid roster


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


class Modes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.records = os.path.join(self.root, "rec", "effort")  # does not exist: every folder is made by the writer
        self.old_umask = os.umask(0o022)

    def tearDown(self):
        os.umask(self.old_umask)
        self.tmp.cleanup()

    def assertFolders(self, *paths):
        for path in paths:
            self.assertEqual(mode(path), 0o700, path)

    def test_pointer_write_is_0600_in_new_0700_folders(self):
        data = os.path.join(self.root, "data", "plugin")
        path = pointer.write(data, self.root, "/somewhere/CONTINUATION.md")
        self.assertEqual(mode(path), 0o600)
        self.assertFolders(os.path.join(self.root, "data"), data, os.path.dirname(path))

    def test_a_killed_pointer_write_leaves_a_name_the_sweep_removes(self):
        data = os.path.join(self.root, "data")
        real = os.replace

        def die(src, dst):
            raise OSError("killed")
        os.replace = die
        try:
            with self.assertRaises(OSError):
                pointer.write(data, self.root, "/x")
        finally:
            os.replace = real
        # the failed write cleans its own temp; a kill before the cleanup leaves `<name>.json.tmp.<random>`, which the
        # sweep's pattern matches (the helper test pins the name)
        self.assertEqual(os.listdir(pointer.pointer_dir(data)), [])

    def test_address_write_is_0600_and_makes_the_records_folder_0700(self):
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        self.assertEqual(mode(address.address_path(self.records)), 0o600)
        self.assertEqual(mode(os.path.join(self.records, address.LOCK_NAME)), 0o600)
        self.assertFolders(self.records)

    def test_an_address_file_that_was_0644_becomes_0600_at_its_next_write(self):
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        os.chmod(address.address_path(self.records), 0o644)
        address.set_state(self.records, "tok", 1, "online", name="orch-02")
        self.assertEqual(mode(address.address_path(self.records)), 0o600)

    def test_inbox_item_is_0600_in_0700_folders(self):
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        path = inbox.write_item(self.records, "seat-a", b"hello\n")
        self.assertEqual(mode(path), 0o600)  # the item, not the staged file: os.link keeps the staged mode
        self.assertFolders(os.path.dirname(path), os.path.join(os.path.dirname(path), ".tmp"))

    def test_roster_write_is_0600(self):
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        roster.write(self.records, roster.parse(test_roster.BASE))
        self.assertEqual(mode(roster.path(self.records)), 0o600)

    def test_question_files_and_the_mode_file_are_0600(self):
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        q = {"question": "Which way?", "header": "Pick", "multiSelect": False,
             "options": [{"label": "A (Recommended)", "description": "a"}, {"label": "B", "description": "b"}]}
        path = questions.add(self.records, "tok", q)
        self.assertEqual(mode(path), 0o600)
        self.assertFolders(os.path.dirname(path), os.path.join(self.records, "questions", ".tmp"))
        questions.set_mode(self.records, "tok", questions.MODES[0])
        self.assertEqual(mode(os.path.join(self.records, questions.MODE_FILE)), 0o600)

    def test_a_failed_question_replace_leaves_nothing_outside_the_staging_folder(self):
        address.set_state(self.records, "tok", 0, "online", name="orch-01")
        qdir = os.path.join(self.records, "questions")
        real = os.replace
        os.replace = lambda src, dst: (_ for _ in ()).throw(OSError("killed"))
        try:
            with self.assertRaises(OSError):
                questions._write_binding(self.records, os.path.join(qdir, "bind", "x.json"), {"a": 1})
        finally:
            os.replace = real
        for folder, _, files in os.walk(qdir):
            self.assertEqual(files, [], folder)  # control: the staging folder exists, and holds nothing either

    def test_continuation_history_is_0600(self):
        cont = os.path.join(self.root, "CONTINUATION.md")
        with open(cont, "w", encoding="utf-8") as fh:
            fh.write(continuation.template("seat"))
        hist, status, _ = continuation.snapshot(cont, "seat-a", datetime.datetime.now(datetime.timezone.utc))
        self.assertEqual(status, "archived")
        self.assertEqual(mode(hist), 0o600)

    def test_save_row_is_0600_in_a_0700_folder(self):
        ctx = types.SimpleNamespace(records=self.records, predecessor="T1",
                                    opts=types.SimpleNamespace(seat="a", accept_turn=None, accept_stopped_agents=None,
                                                               accept_rules_missing=None))
        judged = types.SimpleNamespace(row="draft", turn="mid", last="x", agents=[], degraded=False)
        path = seatreseat.save_row(ctx, judged)
        self.assertEqual(mode(path), 0o600)
        self.assertFolders(os.path.dirname(path))


if __name__ == "__main__":
    unittest.main()

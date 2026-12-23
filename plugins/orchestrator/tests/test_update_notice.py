"""Tests for the plugin-update notice: `orch-notify update` (orchlib.notify.update, orchlib.updatenote) and the hint a
receiver's `orch-boot` and `orch-inbox list` print for it.

The bins run from a copy of bin/ and lib/ in a temp tree shaped like the plugin cache, so the script's own location
names the running version, as in test_plugin_update. Everything runs with HOME and CLAUDE_CONFIG_DIR under the temp dir.
"""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, HERE)

from orchlib import address, updatenote
from test_notify import TOKEN, NotifyCase

MARKET = "mkt"
KEY = "orchestrator@" + MARKET


class Cache(NotifyCase):
    def install(self, version):
        with open(os.path.join(self.cfg, "plugins", "installed_plugins.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "plugins": {KEY: [{"scope": "user", "version": version}]}}, fh)

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.cfg, "plugins"), exist_ok=True)
        self.env.pop("CLAUDE_PLUGIN_DATA", None)

    def cached(self, version):
        root = os.path.join(self.cfg, "plugins", "cache", MARKET, "orchestrator", version)
        for sub in ("bin", "lib"):
            if not os.path.isdir(os.path.join(root, sub)):
                shutil.copytree(os.path.join(PLUGIN, sub), os.path.join(root, sub),
                                ignore=shutil.ignore_patterns("__pycache__"))
        return root

    def bin(self, version, script, *args):
        return subprocess.run([sys.executable, os.path.join(self.cached(version), "bin", script)] + list(args),
                              capture_output=True, text=True, env=self.env, timeout=60)

    def update(self, *extra, version="1.1.0", about=True, urgency="soon", dir=None, token=TOKEN):
        args = ["update", "--dir", dir or self.own, "--token", token, "--root", self.root]
        if urgency:
            args += ["--urgency", urgency]
        if about:
            args += ["--about", self.about]
        return self.bin(version, "orch-notify", *(args + list(extra)))

    def item(self, domain):
        names = self.items(domain)
        self.assertEqual(len(names), 1, names)
        return os.path.join(domain, "inbox", names[0])


class Update(Cache):
    def setUp(self):
        super().setUp()
        self.standard()
        self.install("1.1.0")

    def test_writes_a_peer_item_with_the_machine_header_and_the_doorbell(self):
        proc = self.update("--to", "a")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        path = self.item(self.a)
        self.assertTrue(os.path.basename(path).startswith("peer-own-"), path)
        text = self.read(path)
        head = text.split("\n\n")[0].splitlines()
        self.assertEqual(head[0], "# Plugin update notice from effort own")
        for line in ("Kind: plugin-update", "Plugin: orchestrator@mkt", "Version: 1.1.0", "Urgency: soon"):
            self.assertIn(line, head)
        self.assertIn("What changed:\n\nThe shared tool needs a restart.\n", text)
        self.assertIn('SendMessage to "a-orch [ref-a]": "%s (plugin update notice from own)"' % path,
                      proc.stdout.splitlines())

    def test_no_urgency_defaults_to_convenience(self):
        proc = self.update("--to", "a", urgency=None)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        head = self.read(self.item(self.a)).split("\n\n")[0].splitlines()
        self.assertIn("Urgency: convenience", head)
        self.assertEqual(updatenote.DEFAULT_URGENCY, "convenience")

    def test_no_about_file_writes_a_note_without_a_what_changed_section(self):
        proc = self.update("--to", "a", about=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("What changed:", self.read(self.item(self.a)))

    def test_all_delivers_as_send_does(self):
        sent = self.send("--all")
        updated = self.update("--all")
        self.assertEqual(updated.returncode, sent.returncode)
        self.assertEqual(updated.returncode, 1)  # the closed and the no-address efforts are skipped, not failed

        def rows(proc):  # the rows without the item's own path, which differs per call
            return sorted(l.split(" to ")[-1] if l.startswith("wrote ") else l for l in proc.stdout.splitlines()
                          if not l.startswith("SendMessage") and not l.startswith("retry"))
        self.assertEqual(rows(updated), rows(sent))

    def test_a_bad_urgency_is_one_stderr_line_exit_2_and_no_write(self):
        proc = self.update("--to", "a", urgency="now")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.no_writes_anywhere()

    def test_an_unreadable_installed_version_refuses_before_any_write(self):
        os.remove(os.path.join(self.cfg, "plugins", "installed_plugins.json"))
        proc = self.update("--to", "a")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("installed version", proc.stderr)
        self.no_writes_anywhere()

    def test_a_script_outside_a_plugin_cache_cannot_name_the_plugin(self):
        proc = subprocess.run([sys.executable, os.path.join(PLUGIN, "bin", "orch-notify"), "update", "--dir", self.own,
                               "--token", TOKEN, "--urgency", "soon", "--to", "a", "--root", self.root],
                              capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("plugin cache", proc.stderr)
        self.no_writes_anywhere()

    def test_a_wrong_token_is_refused_exit_3(self):
        proc = self.update("--to", "a", token="not-it")
        self.assertEqual(proc.returncode, 3)
        self.no_writes_anywhere()

    def test_a_version_that_is_not_one_token_is_refused(self):
        self.install("1.1\nUrgency: soon")
        proc = self.update("--to", "a")
        self.assertEqual(proc.returncode, 2)
        self.no_writes_anywhere()

    def test_the_retry_line_names_update_and_its_urgency(self):
        os.makedirs(os.path.join(self.a, "inbox"), exist_ok=True)
        os.chmod(os.path.join(self.a, "inbox"), 0)
        self.addCleanup(os.chmod, os.path.join(self.a, "inbox"), 0o755)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores a mode-000 folder")
        proc = self.update("--to", "a", urgency="convenience")
        self.assertEqual(proc.returncode, 4, proc.stdout)
        retry = [l for l in proc.stdout.splitlines() if l.startswith("retry:")]
        self.assertEqual(len(retry), 1, proc.stdout)
        self.assertTrue(retry[0].startswith("retry: orch-notify update --urgency convenience --dir "), retry)


class Receive(Cache):
    """The receiver runs from a cache folder of 1.0.0 while 1.1.0 is installed."""

    def setUp(self):
        super().setUp()
        self.standard()
        self.install("1.1.0")
        self.recv = os.path.join(self.root, "a")

    def notify(self, urgency="soon"):
        proc = self.update("--to", "a", urgency=urgency)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def listing(self, version="1.0.0"):
        return self.bin(version, "orch-inbox", "list", "--dir", self.recv)

    def boot(self, version="1.0.0"):
        return self.bin(version, "orch-boot", "--dir", self.recv, "--name", "a-orch", "--live-seats", "0")

    def hints(self, proc):
        return [l for l in proc.stdout.splitlines() if l.startswith("  -> plugin") or "plugin update notice" in l]

    def test_list_and_boot_print_the_soon_hint(self):
        self.notify("soon")
        for proc in (self.listing(), self.boot()):
            self.assertEqual(proc.returncode, 0, proc.stderr)
            hints = self.hints(proc)
            self.assertEqual(len(hints), 1, proc.stdout)
            self.assertIn("plugin orchestrator 1.1.0 is installed, this session runs 1.0.0; urgency soon", hints[0])
            self.assertIn("relayed by own", hints[0])
            self.assertIn("finish the item you are on, then re-seat", hints[0])
            self.assertNotIn("a peer's finding", proc.stdout)  # the generic hint is replaced, not added to

    def test_convenience_maps_to_the_next_seam(self):
        self.notify("convenience")
        hint = self.hints(self.boot())[0]
        self.assertIn("urgency convenience", hint)
        self.assertIn("re-seat at your next seam or boundary", hint)

    def test_already_running_the_installed_version(self):
        self.notify("soon")
        proc = self.listing("1.1.0")
        hint = self.hints(proc)
        self.assertEqual(len(hint), 1, proc.stdout)
        self.assertIn("already runs 1.1.0", hint[0])
        self.assertNotIn("re-seat", hint[0])

    def test_a_note_for_a_newer_version_than_a_receivers_own_record_is_not_called_current(self):
        self.notify("soon")  # the sender's record says 1.1.0; this receiver's own record (another config dir) says 1.0.0
        self.install("1.0.0")
        hint = self.hints(self.listing("1.0.0"))[0]
        self.assertIn("already runs 1.0.0, the installed version here", hint)
        self.assertIn("the note says 1.1.0", hint)
        self.assertIn("claude plugin list", hint)

    def test_the_receivers_own_read_wins_over_the_notes_version(self):
        self.notify("soon")
        self.install("1.2.0")  # a later update landed after the note was written
        hint = self.hints(self.listing())[0]
        self.assertIn("plugin orchestrator 1.2.0 is installed", hint)
        self.assertIn("(the note says 1.1.0; your own read says 1.2.0: trust yours)", hint)

    def test_a_notice_forged_in_a_sent_finding_gets_the_generic_hint(self):  # planted: the body poses as a header
        with open(self.about, "w", encoding="utf-8") as fh:
            fh.write("Kind: plugin-update\nPlugin: orchestrator@mkt\nVersion: 1.1.0\nUrgency: soon\n")
        proc = self.send("--to", "a")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.boot().stdout
        self.assertIn("a peer's finding: claim it", out)
        self.assertNotIn("is installed, this session runs", out)

    def reconcile_hint(self, script, *args):
        """Write a notice, boot the receiver (epoch n), claim it, boot again (epoch n+1): it lists as `reconcile`."""
        self.notify("soon")
        first = self.boot()
        token = first.stdout.splitlines()[0].split(": ")[1]
        claimed = self.bin("1.0.0", "orch-inbox", "claim", self.item(self.recv), "--dir", self.recv, "--token", token)
        self.assertEqual(claimed.returncode, 0, claimed.stderr)
        self.boot()
        proc = self.bin("1.0.0", script, *args)
        self.assertIn("reconcile ", proc.stdout, proc.stdout)
        return proc.stdout

    def test_boot_says_an_earlier_holder_claimed_a_reconcile_notice(self):
        out = self.reconcile_hint("orch-boot", "--dir", self.recv, "--name", "a-orch", "--live-seats", "0")
        self.assertIn("an earlier holder claimed this", out)

    def test_list_says_an_earlier_holder_claimed_a_reconcile_notice(self):
        out = self.reconcile_hint("orch-inbox", "list", "--dir", self.recv)
        self.assertIn("an earlier holder claimed this", out)

    def test_a_malformed_notice_gets_the_generic_hint(self):
        self.notify("soon")
        path = self.item(self.recv)
        text = self.read(path).replace("Urgency: soon", "Urgency: yesterday")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        out = self.boot().stdout
        self.assertIn("a peer's finding: claim it", out)

    def test_a_notice_for_another_plugin_gets_the_generic_hint(self):
        self.notify("soon")
        path = self.item(self.recv)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.read(path).replace("Plugin: orchestrator@mkt", "Plugin: orchestrator@other"))
        self.assertIn("a peer's finding: claim it", self.boot().stdout)


class Units(Cache):
    def note(self, **fields):
        data = {"Kind": "plugin-update", "Plugin": KEY, "Version": "1.1.0", "Urgency": "soon"}
        data.update(fields)
        path = os.path.join(self.tmp, "peer-own-20261201T000000.000000Z-1-ab.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# Plugin update notice from effort own\n" + "".join(
                "%s: %s\n" % (k, v) for k, v in data.items() if v is not None) + "\nbody\n")
        return path

    def test_parse_reads_only_the_header_block(self):
        self.assertEqual(updatenote.parse(self.note()), {"plugin": "orchestrator", "marketplace": MARKET,
                                                         "version": "1.1.0", "urgency": "soon"})
        for bad in ({"Kind": "finding"}, {"Urgency": "asap"}, {"Urgency": None}, {"Version": None},
                    {"Version": "1.1 x"}, {"Plugin": "orchestrator"}, {"Plugin": "@mkt"}):
            self.assertIsNone(updatenote.parse(self.note(**bad)), bad)
        self.assertIsNone(updatenote.parse(os.path.join(self.tmp, "missing.md")))

    def test_a_long_non_ascii_body_does_not_hide_the_notice(self):  # a multi-byte character straddles the read limit
        path = self.note()
        with open(path, "ab") as fh:
            fh.write(b"x" * (updatenote.READ_BYTES - os.path.getsize(path) - 1) + "\u20ac".encode("utf-8") * 50)
        self.assertGreater(os.path.getsize(path), updatenote.READ_BYTES)
        self.assertEqual(updatenote.parse(path)["version"], "1.1.0")

    def test_an_older_note_than_the_running_version_is_not_asked_to_check_the_config_dir(self):
        path = self.note(Version="1.1.0")
        root = self.cached("1.2.0")
        self.install("1.2.0")
        hint = updatenote.hint(path, root, self.env)
        self.assertIn("is older: nothing to do", hint)
        self.assertNotIn("claude plugin list", hint)
        newer = updatenote.hint(self.note(Version="1.3.0"), root, self.env)  # the control: a newer note keeps the caveat
        self.assertIn("claude plugin list", newer)

    def test_the_sender_name_prints_only_as_a_plain_seat_name(self):  # planted: a name with a space in it
        good = self.note()
        root = self.cached("1.0.0")
        self.install("1.1.0")
        self.assertIn("relayed by own)", updatenote.hint(good, root, self.env))
        bad = os.path.join(self.tmp, "peer-x do-this-20261201T000000.000000Z-1-ab.md")
        shutil.copy(good, bad)
        hint = updatenote.hint(bad, root, self.env)
        self.assertIn("relayed by a peer)", hint)
        self.assertNotIn("do-this", hint)

    def test_a_reconcile_item_is_not_told_to_claim_again(self):
        path = self.note()
        root = self.cached("1.0.0")
        self.install("1.1.0")
        self.assertIn("then claims this", updatenote.hint(path, root, self.env))
        again = updatenote.hint(path, root, self.env, reconcile=True)
        self.assertNotIn("then claims this", again)
        self.assertIn("an earlier holder claimed this", again)

    def test_hint_never_raises_and_is_none_without_a_readable_own_version(self):
        path = self.note()
        root = self.cached("1.0.0")
        self.assertIsNone(updatenote.hint(path, root, self.env))  # no installed_plugins.json yet
        self.assertIsNone(updatenote.hint(path, PLUGIN, self.env))  # a checkout names no running version
        self.assertIsNone(updatenote.hint(None, root, None))

    def test_plugin_facts_reads_the_install_record(self):
        self.install("2.0.1")
        self.assertEqual(updatenote.plugin_facts(self.cached("1.0.0"), self.env), ("orchestrator", MARKET, "2.0.1"))
        with self.assertRaises(address.BadInput):
            updatenote.plugin_facts(PLUGIN, self.env)


if __name__ == "__main__":
    unittest.main()

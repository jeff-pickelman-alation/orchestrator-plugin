"""Tests for orch-skill-diff: names by default, text on request, the new side resolved from the install record."""
import contextlib
import errno
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-skill-diff")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))

from orchlib import private, skilldiff

BASE = "---\nname: x\n---\n\n# Title\n\n## Alpha\n\nalpha line one\nalpha line two\n\n## Beta\n\nbeta line one\n\n## Gamma\n\ngamma line one\n"


def put(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = os.path.join(self.tmp, "cache", "mkt", "plug")
        self.old = os.path.join(self.cache, "aaa111")
        self.new = os.path.join(self.cache, "bbb222")
        self.config = os.path.join(self.tmp, "config")
        os.makedirs(os.path.join(self.config, "plugins"))
        for root in (self.old, self.new):
            put(root, "skills/one/SKILL.md", BASE)

    def run_cli(self, *args, config=None):
        env = dict(os.environ)
        env["CLAUDE_CONFIG_DIR"] = config or self.config
        return subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, timeout=30, env=env)

    def install(self, path):
        with open(os.path.join(self.config, "plugins", "installed_plugins.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "plugins": {"plug@mkt": [{"scope": "user", "installPath": path}]}}, fh)


class DefaultOutputTests(Case):
    def test_identical_folders_print_unchanged(self):
        proc = self.run_cli(self.old, self.new)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("unchanged: skills/one/SKILL.md", proc.stdout)
        self.assertNotIn("changed §", proc.stdout)

    def test_default_prints_no_section_text(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta line CHANGED"))
        proc = self.run_cli(self.old, self.new)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("changed: skills/one/SKILL.md", proc.stdout)
        self.assertIn("  changed § Beta (+1 -1)", proc.stdout)
        self.assertIn("(3 unchanged sections)", proc.stdout)  # (preamble), Alpha and Gamma
        self.assertNotIn("beta line", proc.stdout)  # no text by default
        # control: the same change printed with --section does show its text
        self.assertIn("beta line CHANGED", self.run_cli(self.old, self.new, "--section", "one:Beta").stdout)

    def test_section_selector_prints_only_that_section(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW").replace("gamma line one", "gamma NEW"))
        out = self.run_cli(self.old, self.new, "--section", "one:Beta").stdout
        self.assertIn("beta NEW", out)
        self.assertNotIn("gamma", out)
        self.assertNotIn("Gamma", out)
        self.assertNotIn("alpha", out)

    def test_selector_is_case_insensitive_and_repeatable(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW").replace("gamma line one", "gamma NEW"))
        out = self.run_cli(self.old, self.new, "--section", "one:beta", "--section", "one:Gamma").stdout
        self.assertIn("beta NEW", out)
        self.assertIn("gamma NEW", out)

    def test_skill_selector_prints_that_skills_changed_sections(self):
        put(self.old, "skills/two/SKILL.md", BASE)
        put(self.new, "skills/two/SKILL.md", BASE.replace("beta line one", "two beta NEW"))
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "one beta NEW"))
        out = self.run_cli(self.old, self.new, "--skill", "two").stdout
        self.assertIn("two beta NEW", out)
        self.assertNotIn("one beta NEW", out)

    def test_all_prints_every_changed_section(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW").replace("gamma line one", "gamma NEW"))
        out = self.run_cli(self.old, self.new, "--all").stdout
        self.assertIn("beta NEW", out)
        self.assertIn("gamma NEW", out)

    def test_context_is_one_line(self):
        put(self.old, "skills/one/SKILL.md", "## S\n" + "\n".join("l%d" % i for i in range(20)) + "\n")
        put(self.new, "skills/one/SKILL.md", "## S\n" + "\n".join(("X" if i == 10 else "l%d" % i) for i in range(20)) + "\n")
        out = self.run_cli(self.old, self.new, "--all").stdout
        self.assertIn("l9", out)
        self.assertIn("l11", out)
        self.assertNotIn("l8", out)
        self.assertNotIn("l12", out)

    def test_added_section_names_bytes_and_text_is_printable(self):
        put(self.new, "skills/one/SKILL.md", BASE + "\n## Delta\n\ndelta brand new text\n")
        default = self.run_cli(self.old, self.new).stdout
        self.assertRegex(default, r"added § Delta \(\d+ bytes\)")
        self.assertNotIn("delta brand new", default)
        self.assertIn("delta brand new text", self.run_cli(self.old, self.new, "--section", "one:Delta").stdout)

    def test_removed_section_named(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("## Gamma\n\ngamma line one\n", ""))
        out = self.run_cli(self.old, self.new).stdout
        self.assertIn("removed § Gamma", out)
        self.assertIn("gamma line one", self.run_cli(self.old, self.new, "--section", "one:Gamma").stdout)

    def test_renamed_heading_is_paired(self):
        long_body = "\n".join("shared rule line number %d about the thing" % i for i in range(12))
        put(self.old, "skills/one/SKILL.md", "## Old name\n\n%s\n" % long_body)
        put(self.new, "skills/one/SKILL.md", "## New name\n\n%s\nand one more line\n" % long_body)
        out = self.run_cli(self.old, self.new).stdout
        self.assertIn("renamed § Old name → New name (+1 -0)", out)
        self.assertNotIn("removed §", out)
        self.assertNotIn("added §", out)
        # control: an unrelated body is not paired
        put(self.new, "skills/one/SKILL.md", "## New name\n\nsomething completely different\n")
        out = self.run_cli(self.old, self.new).stdout
        self.assertIn("removed § Old name", out)
        self.assertIn("added § New name", out)

    def test_preamble_change_is_reported(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("name: x", "name: y"))
        self.assertIn("changed § (preamble)", self.run_cli(self.old, self.new).stdout)

    def test_file_on_one_side_only(self):
        put(self.new, "skills/fresh/SKILL.md", "## A\n\ntext\n")
        put(self.old, "skills/gone/SKILL.md", "## A\n\ntext\n")
        out = self.run_cli(self.old, self.new).stdout
        self.assertRegex(out, r"added file: skills/fresh/SKILL.md \(\d+ bytes\)")
        self.assertIn("removed file: skills/gone/SKILL.md", out)
        self.assertNotIn("text\n", out.replace("changed", ""))  # no body printed for a file on one side

    def test_text_options_print_an_added_file_and_name_a_removed_one(self):
        put(self.new, "skills/fresh/SKILL.md", "## Brand\n\nfresh skill text\n")
        put(self.old, "skills/gone/SKILL.md", "## Old\n\nold text\n")
        for args in (("--all",), ("--skill", "fresh")):
            proc = self.run_cli(self.old, self.new, *args)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertIn("added file: skills/fresh/SKILL.md", proc.stdout)
            self.assertIn("fresh skill text", proc.stdout)
        proc = self.run_cli(self.old, self.new, "--skill", "gone")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("removed file: skills/gone/SKILL.md", proc.stdout)
        # control: a skill that changed on neither side still matches nothing
        self.assertEqual(self.run_cli(self.old, self.new, "--skill", "one").returncode, 1)

    def test_a_skills_base_directory_line_is_accepted_for_a_folder(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW"))
        via_base = self.run_cli(os.path.join(self.old, "skills", "one"), os.path.join(self.new, "skills", "one"))
        direct = self.run_cli(self.old, self.new)
        self.assertEqual(via_base.returncode, 0, via_base.stdout)
        self.assertEqual(via_base.stdout.replace("/skills/one", ""), direct.stdout)
        self.assertIn("changed § Beta", via_base.stdout)
        self.install(self.new)
        self.assertIn("changed § Beta", self.run_cli("--from", os.path.join(self.old, "skills", "one")).stdout)

    def test_other_md_under_a_skill_is_compared(self):
        put(self.old, "skills/one/references/x.md", "## R\n\nref old\n")
        put(self.new, "skills/one/references/x.md", "## R\n\nref new\n")
        out = self.run_cli(self.old, self.new).stdout
        self.assertIn("changed: skills/one/references/x.md", out)
        self.assertIn("ref new", self.run_cli(self.old, self.new, "--section", "one/references/x.md:R").stdout)

    def test_fenced_heading_not_a_section(self):
        fence = chr(96) * 3
        text = "## A\n\n%s\n## not a heading\n%s\n" % (fence, fence)
        sections = skilldiff.split_sections(text)
        self.assertEqual([h for h, _ in sections], ["(preamble)", "A"])
        unfenced = skilldiff.split_sections("## A\n\n## not a heading\n")
        self.assertEqual([h for h, _ in unfenced], ["(preamble)", "A", "not a heading"])

    def test_duplicate_headings_get_distinct_keys(self):
        self.assertEqual([h for h, _ in skilldiff.split_sections("## A\nx\n## A\ny\n")], ["(preamble)", "A", "A (2)"])

    def test_outside_skills_changes_counted(self):
        put(self.old, "bin/tool", "1")
        put(self.new, "bin/tool", "2")
        put(self.new, "lib/a.py", "x")
        put(self.new, "lib/b.py", "x")
        put(self.old, "hooks/h.py", "same")
        put(self.new, "hooks/h.py", "same")
        put(self.new, "lib/__pycache__/c.pyc", "junk")
        put(self.new, "lib/__pycache__/notes.txt", "junk")  # the folder is skipped, not just the extension
        out = self.run_cli(self.old, self.new).stdout
        self.assertIn("also changed outside skills/: 1 bin, 2 lib, 0 hooks", out)


class LinkTests(Case):
    """Nothing is read through a link, and a FIFO is skipped: `orch-skill-diff` runs with no prompt and prints what it
    reads, so a link planted in a version folder would otherwise print a file from anywhere."""

    def setUp(self):
        super().setUp()
        self.secret = os.path.join(self.tmp, "outside", "secret.md")
        put(self.tmp, "outside/secret.md", "## Secret\n\nsecret line\n")

    def statuses(self):
        return {r.path: r.status for r in skilldiff.compare(self.old, self.new)}

    def test_a_linked_md_file_is_skipped(self):
        os.symlink(self.secret, os.path.join(self.new, "skills", "one", "link.md"))
        put(self.new, "skills/one/real.md", "## Real\n\nreal line\n")  # control: a real file beside it is read
        self.assertEqual(self.statuses()["skills/one/real.md"], "added")
        self.assertEqual(self.statuses()["skills/one/link.md"], "skipped")
        proc = self.run_cli("--skill", "one", self.old, self.new)  # prints the text of an added file
        self.assertNotIn("secret line", proc.stdout + proc.stderr)
        self.assertIn("real line", proc.stdout)
        self.assertIn("or anything below it, was compared): skills/one/link.md", proc.stdout)  # said whatever the options

    def test_a_skill_that_became_a_link_is_not_called_removed(self):
        path = os.path.join(self.new, "skills", "one", "SKILL.md")
        os.remove(path)
        os.symlink(self.secret, path)
        self.assertEqual(self.statuses()["skills/one/SKILL.md"], "skipped")
        self.assertNotIn("removed file", self.run_cli(self.old, self.new).stdout)

    def test_a_linked_folder_and_a_linked_skills_folder_are_not_walked(self):
        os.symlink(os.path.dirname(self.secret), os.path.join(self.new, "skills", "linked"))
        self.assertNotIn("skills/linked/secret.md", self.statuses())
        self.assertEqual(self.statuses()["skills/linked"], "skipped")
        shutil.rmtree(os.path.join(self.new, "skills"))
        os.makedirs(os.path.join(self.tmp, "elsewhere", "two"))
        shutil.copy(self.secret, os.path.join(self.tmp, "elsewhere", "two", "SKILL.md"))
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.new, "skills"))
        self.assertEqual(skilldiff._md_files(self.new), {"skills": None})
        self.assertIn("or anything below it, was compared): skills\n", self.run_cli(self.old, self.new).stdout)

    def test_a_folder_that_is_a_link_on_one_side_is_one_skipped_line(self):
        """The files below it on the other side were compared with nothing, so none reads as removed or added."""
        put(self.old, "skills/two/SKILL.md", BASE)  # control: a skill that is really gone is still called removed
        folder = os.path.join(self.new, "skills", "one")
        shutil.rmtree(folder)
        os.symlink(os.path.dirname(self.secret), folder)
        self.assertEqual(self.statuses(), {"skills/one": "skipped", "skills/two/SKILL.md": "removed"})
        self.assertEqual({r.path: r.status for r in skilldiff.compare(self.new, self.old)},
                         {"skills/one": "skipped", "skills/two/SKILL.md": "added"})
        shutil.rmtree(os.path.join(self.new, "skills"))
        os.symlink(os.path.dirname(self.secret), os.path.join(self.new, "skills"))
        self.assertEqual(self.statuses(), {"skills": "skipped"})

    def test_a_skill_folder_that_became_a_link_to_no_folder_is_skipped(self):
        """`os.walk` lists a link that leads to no folder among the files: it is reported all the same."""
        folder = os.path.join(self.new, "skills", "one")
        shutil.rmtree(folder)
        for target in (os.path.join(self.tmp, "nowhere"), self.secret):
            with self.subTest(target=target):
                os.symlink(target, folder)
                self.assertEqual(self.statuses(), {"skills/one": "skipped"})
                os.remove(folder)

    def test_a_name_that_does_not_print_is_escaped(self):
        """A newline in a name would otherwise print a line of its own, such as a forged `unchanged:` one."""
        for root, name in ((self.new, "x\nunchanged: link"), (self.new, "one/y\nunchanged: added.md"),
                           (self.old, "one/z\nunchanged: removed.md")):
            path = os.path.join(root, "skills", name)
            if name.endswith(".md"):
                put(root, "skills/" + name, "text\n")
            else:
                os.symlink(self.secret, path)
        for root, text in ((self.old, "old\n"), (self.new, "new\n")):
            put(root, "skills/one/same\nunchanged: a.md", "text\n")
            put(root, "skills/one/edited\nunchanged: b.md", text)
        out = self.run_cli(self.old, self.new).stdout
        self.assertEqual(sorted(l for l in out.split("\n") if l.startswith("unchanged:")),
                         ["unchanged: 'skills/one/same\\nunchanged: a.md'", "unchanged: skills/one/SKILL.md"])
        for kind, name in (("was compared)", "x\\nunchanged: link"), ("added file", "one/y\\nunchanged: added.md"),
                           ("removed file", "one/z\\nunchanged: removed.md"), ("\nchanged", "one/edited\\nunchanged: b.md")):
            self.assertIn("%s: 'skills/%s'" % (kind, name), out)
        self.assertEqual(skilldiff.shown("skills/a\udc80.md"), "'skills/a\\udc80.md'")  # a byte that is not UTF-8
        for name in ("skills/one/a b.md", "skills/\u65e5\u672c.md"):  # control: a name that prints is left alone
            self.assertEqual(skilldiff.shown(name), name)

    def test_a_selector_naming_something_skipped_is_not_called_unmatched(self):
        path = os.path.join(self.new, "skills", "one", "SKILL.md")
        os.remove(path)
        os.symlink(self.secret, path)
        for args in (("--section", "one:Alpha"), ("--skill", "one")):
            with self.subTest(args=args):
                proc = self.run_cli(self.old, self.new, *args)
                self.assertEqual(proc.returncode, 0, proc.stdout)
                self.assertIn("or anything below it, was compared): skills/one/SKILL.md", proc.stdout)
                self.assertNotIn("no changed section matches", proc.stdout)
        for args in (("--section", "two:Alpha"), ("--skill", "on")):  # control: names nothing on either side
            with self.subTest(args=args):
                proc = self.run_cli(self.old, self.new, *args)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("no changed section matches: %s" % args[1], proc.stdout)

    def test_names_skipped(self):
        for path, name, whole_skill, want in (
                ("skills/one/SKILL.md", "one", False, True), ("skills/one", "one", False, True),
                ("skills", "one", False, True), ("skills/one/references", "one/references/x.md", False, True),
                ("skills/one/link.md", "one", False, False), ("skills/one/link.md", "one", True, True),
                ("skills/one", "one", True, True), ("skills", "one", True, True),
                ("skills/one", "one2", False, False), ("skills/one2", "one", True, False)):
            with self.subTest(path=path, name=name, whole_skill=whole_skill):
                self.assertIs(skilldiff.names_skipped(path, name, whole_skill), want)

    def test_a_fifo_is_skipped_without_waiting(self):
        os.mkfifo(os.path.join(self.new, "skills", "one", "pipe.md"))
        proc = self.run_cli(self.old, self.new)  # run_cli's timeout fails the test if the read waits for a writer
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("or anything below it, was compared): skills/one/pipe.md", proc.stdout)

    def test_outside_counts_compare_a_link_by_its_target_text(self):
        for root in (self.old, self.new):
            os.makedirs(os.path.join(root, "lib"))
            os.symlink(self.secret, os.path.join(root, "lib", "x"))
        self.assertEqual(skilldiff.outside_counts(self.old, self.new)[0]["lib"], 0)
        os.remove(os.path.join(self.new, "lib", "x"))
        os.symlink(self.secret + ".other", os.path.join(self.new, "lib", "x"))  # same name, another target
        self.assertEqual(skilldiff.outside_counts(self.old, self.new)[0]["lib"], 1)
        os.mkfifo(os.path.join(self.new, "lib", "pipe"))
        counts, unread = skilldiff.outside_counts(self.old, self.new)
        self.assertEqual((counts["lib"], unread), (1, 1))  # a FIFO is not read, and is said rather than counted as changed

    def test_outside_counts_compare_a_linked_folder_by_its_target_text(self):
        """`os.walk` lists a linked folder among the folders and walks a linked top folder: neither is read here."""
        folder = os.path.dirname(self.secret)
        for root in (self.old, self.new):
            os.makedirs(os.path.join(root, "lib"))
            os.symlink(folder, os.path.join(root, "lib", "vendor"))
            os.symlink(folder, os.path.join(root, "bin"))
        self.assertEqual(skilldiff.outside_counts(self.old, self.new)[0], {"bin": 0, "lib": 0, "hooks": 0})
        for path in (os.path.join(self.new, "lib", "vendor"), os.path.join(self.new, "bin")):
            os.remove(path)
            os.symlink(folder + "/", path)  # the same files under another target text
        self.assertEqual(skilldiff.outside_counts(self.old, self.new)[0], {"bin": 1, "lib": 1, "hooks": 0})


    def test_a_hard_link_is_skipped_and_never_printed(self):
        os.link(self.secret, os.path.join(self.new, "skills", "one", "hard.md"))
        put(self.new, "skills/one/real.md", "## Real\n\nreal line\n")  # control: a file with one link is read
        proc = self.run_cli("--all", self.old, self.new)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("secret line", proc.stdout + proc.stderr)
        self.assertIn("real line", proc.stdout)
        self.assertIn("or anything below it, was compared): skills/one/hard.md", proc.stdout)

    def test_outside_files_not_compared_are_said(self):
        """Two hard links are read on neither side, so they would otherwise read as the same file."""
        put(self.new, "lib/new.py", "x")
        self.assertIn("1 lib, 0 hooks\n", self.run_cli(self.old, self.new).stdout)  # control: nothing to say
        for root, text in ((self.old, "old"), (self.new, "new")):
            put(root, "lib/x.py", text)
            os.link(os.path.join(root, "lib", "x.py"), os.path.join(root, "x.py"))
        self.assertEqual(skilldiff.outside_counts(self.old, self.new), ({"bin": 0, "lib": 1, "hooks": 0}, 1))
        self.assertIn("1 lib, 0 hooks (1 not compared: a hard link or not a regular file)\n",
                      self.run_cli(self.old, self.new).stdout)

    def test_an_outside_file_linked_on_one_side_is_not_called_changed(self):
        for root in (self.old, self.new):
            put(root, "lib/x.py", "same")
        os.link(os.path.join(self.new, "lib", "x.py"), os.path.join(self.new, "x.py"))
        self.assertEqual(skilldiff.outside_counts(self.old, self.new), ({"bin": 0, "lib": 0, "hooks": 0}, 1))


class UnreadableTests(Case):
    """A file or a folder that cannot be read ends the comparison: read as absent or skipped, a cache of another user's
    would pass as one with nothing to show. Errors are injected, since a root user reads through any mode."""

    def main(self):
        out = io.StringIO()
        loader = importlib.machinery.SourceFileLoader("orch_skill_diff", CLI)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = writes
        with contextlib.redirect_stdout(out):
            code = module.main([self.old, self.new])
        return code, out.getvalue()

    def test_another_users_file_is_one_line_and_exit_1(self):
        for rel in ("skills/one/SKILL.md", "lib/x.py"):
            with self.subTest(rel=rel):
                put(self.old, rel, BASE)
                with mock.patch.object(private.os, "getuid", return_value=os.getuid() + 1):
                    code, out = self.main()
                self.assertEqual((code, len(out.splitlines())), (1, 1), out)
                self.assertTrue(out.startswith("FAIL cannot read "), out)
                self.assertIn("another user's file is refused", out)
        self.assertEqual(self.main()[0], 0)  # control: the real uid owns them

    def test_an_unreadable_folder_is_one_line_and_exit_1(self):
        put(self.new, "lib/sub/x.py", "x")
        real = os.scandir
        for rel in ("skills/one", "lib/sub"):
            folder = os.path.join(self.new, rel)

            def scandir(path, folder=folder):
                if path == folder:
                    raise PermissionError(errno.EACCES, "Permission denied", path)
                return real(path)

            with self.subTest(rel=rel), mock.patch.object(os, "scandir", scandir):
                code, out = self.main()
                self.assertEqual((code, out), (1, "FAIL cannot read %s: Permission denied\n" % folder))


class ExitCodeTests(Case):
    def test_unmatched_selector_exits_1(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW"))
        proc = self.run_cli(self.old, self.new, "--section", "one:Nope")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no changed section matches: one:Nope", proc.stdout)
        self.assertEqual(self.run_cli(self.old, self.new, "--section", "one:Beta").returncode, 0)

    def test_missing_folder_exits_1(self):
        self.assertEqual(self.run_cli(self.old, os.path.join(self.cache, "nope")).returncode, 1)
        os.makedirs(os.path.join(self.cache, "empty"))
        self.assertEqual(self.run_cli(self.old, os.path.join(self.cache, "empty")).returncode, 1)
        self.assertEqual(self.run_cli(self.old, self.new).returncode, 0)

    def test_same_folder_twice_exits_1(self):
        proc = self.run_cli(self.old, self.old)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("same folder", proc.stdout)

    def test_usage_errors_exit_2(self):
        self.assertEqual(self.run_cli(self.old).returncode, 2)
        self.assertEqual(self.run_cli("--from", self.old, self.new).returncode, 2)
        self.assertEqual(self.run_cli(self.old, self.new, "--section", "nocolon").returncode, 2)


class FromTests(Case):
    def test_from_uses_installed_plugins_install_path(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW"))
        third = os.path.join(self.cache, "ccc333")
        put(third, "skills/one/SKILL.md", BASE)
        # the install record, not the folder order or the modification time, names the new side
        os.utime(third, (4102444800, 4102444800))
        self.install(self.new)
        proc = self.run_cli("--from", self.old)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("changed § Beta", proc.stdout)

    def test_from_falls_back_to_the_unorphaned_sibling(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW"))
        for orphan in (self.old,):
            put(orphan, ".orphaned_at", "1")
        proc = self.run_cli("--from", self.old)  # no installed_plugins.json at all
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("changed § Beta", proc.stdout)

    def test_from_with_two_candidates_exits_1(self):
        put(self.cache + "/ccc333", "skills/one/SKILL.md", BASE)  # a second sibling without .orphaned_at
        put(self.old, ".orphaned_at", "1")
        proc = self.run_cli("--from", self.old)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("2 sibling", proc.stdout)

    def test_from_with_two_install_records_beside_old_exits_1(self):
        third = os.path.join(self.cache, "ccc333")
        put(third, "skills/one/SKILL.md", BASE)
        with open(os.path.join(self.config, "plugins", "installed_plugins.json"), "w", encoding="utf-8") as fh:
            json.dump({"plugins": {"plug@mkt": [{"installPath": self.new}, {"installPath": third}]}}, fh)
        proc = self.run_cli("--from", self.old)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("2 install paths", proc.stdout)

    def test_from_ignores_a_record_still_on_the_old_folder(self):
        put(self.new, "skills/one/SKILL.md", BASE.replace("beta line one", "beta NEW"))
        with open(os.path.join(self.config, "plugins", "installed_plugins.json"), "w", encoding="utf-8") as fh:
            json.dump({"plugins": {"plug@mkt": [{"scope": "user", "installPath": self.new},
                                                 {"scope": "project", "installPath": self.old}]}}, fh)
        proc = self.run_cli("--from", self.old)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("changed § Beta", proc.stdout)

    def test_from_resolving_to_old_exits_1(self):
        self.install(self.old)
        proc = self.run_cli("--from", self.old)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("already the installed version", proc.stdout)

    def test_install_record_for_another_plugin_is_ignored(self):
        other = os.path.join(self.tmp, "cache", "mkt", "other", "zzz")
        put(other, "skills/one/SKILL.md", BASE)
        self.install(other)
        put(self.old, ".orphaned_at", "1")
        proc = self.run_cli("--from", self.old)  # falls back to the one unorphaned sibling, self.new
        self.assertEqual(proc.returncode, 0, proc.stdout)


if __name__ == "__main__":
    unittest.main()

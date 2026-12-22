"""tools/release.py: the pure release logic (subject parsing, bump rules, notes, manifest and CHANGELOG edits) and the
`check-title` command. The `run` command, against a local bare repo, is tested in the second half of this file."""
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gitfix import GitCase, git

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
RELEASE = os.path.join(REPO, "tools", "release.py")
LEAK = os.path.join(REPO, "tools", "leak-check.sh")
PLUGINS = ["orchestrator", "orchestrator-nx", "orchestrator-paradev", "orchestrator-superpowers"]
URL = "https://github.com/example/repo"
# Built at run time: the leak check flags a bare PR number and a pull URL, and this file must not carry one.
HASH = "#"
PULL = "pull" + "/"
FULL = "0123456789abcdef0123456789abcdef01234567"


def load_release():
    spec = importlib.util.spec_from_file_location("release_under_test", RELEASE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


release = load_release()


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def cli(*args, cwd=None, env=None):
    return subprocess.run([sys.executable, RELEASE] + list(args), capture_output=True, text=True, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL)


class ParseSubjectTests(unittest.TestCase):
    def test_real_squash_subject(self):
        c = release.parse_subject("fix(paradev): accept the notice (" + HASH + "4)")
        self.assertEqual((c.type, c.scope, c.breaking, c.description, c.pr), ("fix", "paradev", False, "accept the notice", 4))

    def test_case_insensitive_type_and_no_scope(self):
        c = release.parse_subject("Fix: text")
        self.assertEqual((c.type, c.scope, c.breaking, c.description, c.pr), ("fix", None, False, "text", None))

    def test_bang_after_scope(self):
        c = release.parse_subject("feat(core)!: text (" + HASH + "12)")
        self.assertEqual((c.type, c.scope, c.breaking, c.pr), ("feat", "core", True, 12))

    def test_trailing_spaces(self):
        self.assertEqual(release.parse_subject("fix: text   ").description, "text")

    def test_github_default_revert_title_is_unparseable(self):
        self.assertIsNone(release.parse_subject('Revert "feat: x"'))

    def test_unknown_type_and_garbage(self):
        self.assertIsNone(release.parse_subject("wip: x"))
        self.assertIsNone(release.parse_subject("Merge branch 'x'"))
        self.assertIsNone(release.parse_subject("fix:"))
        self.assertIsNone(release.parse_subject(""))

    def test_every_accepted_type_parses(self):
        for t in "feat fix docs chore test ci refactor style build perf revert".split():
            self.assertIsNotNone(release.parse_subject("%s: x" % t), t)


class BumpTests(unittest.TestCase):
    def test_table(self):
        b = release.bump_for
        self.assertEqual(b("Fix: x", ""), "patch")
        self.assertEqual(b("fix(a): x (" + HASH + "1)", ""), "patch")
        self.assertEqual(b("feat: x", ""), "minor")
        self.assertEqual(b("feat(core)!: x (" + HASH + "12)", ""), "major")
        self.assertEqual(b("revert: x", ""), "patch")
        for t in "docs chore test ci refactor style build perf".split():
            self.assertIsNone(b("%s: x" % t, ""), t)
        self.assertIsNone(b("chore(release): v1.0.1", ""))

    def test_unparseable_is_none(self):
        self.assertIsNone(release.bump_for('Revert "feat: x"', ""))
        self.assertIsNone(release.bump_for("wip: x", "BREAKING CHANGE: y"))

    def test_breaking_change_before_trailer_paragraphs(self):
        b = release.bump_for
        trailer = "Co-authored-by: A Person"
        self.assertEqual(b("docs: x", "intro\n\nBREAKING CHANGE: y\n\n" + trailer), "major")
        self.assertEqual(b("docs: x", "intro\n\nBREAKING CHANGE: y\n\n" + trailer + "\n\n" + trailer), "major")
        self.assertIsNone(b("docs: x", "BREAKING CHANGE: y\n\nprose\n\n" + trailer), "prose paragraph stops the walk")

    def test_breaking_change_in_last_paragraph(self):
        self.assertEqual(release.bump_for("docs: x", "intro\n\nBREAKING CHANGE: y"), "major")
        self.assertEqual(release.bump_for("docs: x", "intro\n\nBREAKING-CHANGE: y\n"), "major")
        self.assertEqual(release.bump_for("docs: x", "intro\n\nsome text\nBREAKING CHANGE: y\n\n"), "major")

    def test_breaking_change_negatives(self):
        b = release.bump_for
        self.assertIsNone(b("docs: x", "BREAKING CHANGE: y\n\nlater paragraph"), "mid-body")
        self.assertIsNone(b("docs: x", "intro\n\n```\nBREAKING CHANGE: y\n```"), "inside a code fence")
        self.assertIsNone(b("docs: x", "intro\n\n```\nBREAKING CHANGE: y\n\nmore\n```\n"), "fence with a blank line")
        self.assertIsNone(b("docs: x", "intro\n\n    BREAKING CHANGE: y"), "indented")
        self.assertIsNone(b("docs: x", "intro\n\nbreaking change: y"), "lower case")
        self.assertIsNone(b("docs: x", "intro\n\nBREAKING CHANGE:"), "no text after the token")

    def test_highest_and_next_version(self):
        self.assertEqual(release.highest([None, "patch", "minor"]), "minor")
        self.assertEqual(release.highest([None, "patch", "major", "minor"]), "major")
        self.assertIsNone(release.highest([None, None]))
        self.assertIsNone(release.highest([]))
        self.assertEqual(release.next_version("1.0.0", "patch"), "1.0.1")
        self.assertEqual(release.next_version("1.4.2", "minor"), "1.5.0")
        self.assertEqual(release.next_version("1.4.2", "major"), "2.0.0")
        with self.assertRaises(ValueError):
            release.next_version("1.4", "patch")


class NotesTests(unittest.TestCase):
    def commits(self):
        P = release.parse_subject
        return [(P("feat(core)!: drop the old flag"), FULL), (P("feat: add a thing (" + HASH + "3)"), "a" * 40),
                (P("fix: repair it"), "b" * 40), (P("docs: words"), "c" * 40)]

    def test_sections_lines_and_links(self):
        notes = release.render_notes("1.1.0", "1.0.0", self.commits(), URL)
        self.assertIn("### Breaking changes", notes)
        self.assertIn("### Features", notes)
        self.assertIn("### Fixes", notes)
        self.assertLess(notes.index("### Breaking changes"), notes.index("### Features"))
        self.assertLess(notes.index("### Features"), notes.index("### Fixes"))
        self.assertIn("- drop the old flag ([0123456](%s/commit/%s))" % (URL, FULL), notes)
        self.assertIn("- add a thing ([aaaaaaa](%s/commit/%s))" % (URL, "a" * 40), notes)
        self.assertNotIn("words", notes, "a docs commit is not listed")
        self.assertNotIn("/" + PULL, notes)
        self.assertNotIn(HASH + "3", notes)

    def test_empty_sections_are_left_out(self):
        notes = release.render_notes("1.0.1", "1.0.0", [(release.parse_subject("fix: repair it"), FULL)], URL)
        self.assertIn("### Fixes", notes)
        self.assertNotIn("### Features", notes)
        self.assertNotIn("### Breaking changes", notes)

    def test_exactly_one_compare_line_per_release(self):
        notes = release.render_notes("1.1.0", "1.0.0", self.commits(), URL)
        self.assertEqual(notes.count("/compare/"), 1)
        self.assertIn("%s/compare/v1.0.0...v1.1.0" % URL, notes)

    def test_no_compare_line_at_bootstrap(self):
        notes = release.render_notes("1.0.0", None, self.commits(), URL)
        self.assertNotIn("/compare/", notes)

    def test_breaking_flag_from_the_body_lands_in_breaking(self):
        c = release.parse_subject("fix: repair it")._replace(breaking=True)
        notes = release.render_notes("2.0.0", "1.0.0", [(c, FULL)], URL)
        self.assertIn("### Breaking changes", notes)
        self.assertNotIn("### Fixes", notes)

    def notes_for(self, subject):
        return release.render_notes("1.0.1", "1.0.0", [(release.parse_subject(subject), FULL)], URL)

    def test_rendering_markup_in_a_subject_is_shown_as_code(self):
        # a subject already on main (edited in the merge dialog) cannot be rewritten: the notes show it as text
        for sub, shown in (("fix: see [docs](https://x.example) now", "`see [docs](https://x.example) now`"),
                           ("fix: <img src=x> gone", "`<img src=x> gone`"),
                           ("fix: bare https://x.example/a", "`bare https://x.example/a`"),
                           ("fix: see _www.x.example_", "`see _www.x.example_`")):
            line = [l for l in self.notes_for(sub).splitlines() if l.startswith("- ")][0]
            self.assertTrue(line.startswith("- " + shown + " ("), line)

    def test_markup_already_inside_a_code_span_is_left_alone(self):
        line = [l for l in self.notes_for("fix: quote `<id>` in the hint").splitlines() if l.startswith("- ")][0]
        self.assertTrue(line.startswith("- quote `<id>` in the hint ("), line)

    def test_a_subject_with_backticks_and_markup_gets_a_longer_fence(self):
        self.assertEqual(release.as_inline_code("a `b` [c](d)"), "``a `b` [c](d)``")
        self.assertEqual(release.as_inline_code("`a"), "`` `a ``")

    def test_a_mention_is_wrapped_in_inline_code(self):
        notes = self.notes_for("fix: thanks @some-user for the report")
        self.assertIn("- thanks `@some-user` for the report (", notes)

    def test_a_team_mention_is_wrapped_whole(self):
        notes = self.notes_for("fix: ask @some-org/some-team, then (@other) again")
        self.assertIn("`@some-org/some-team`, then (`@other`) again", notes)

    def test_an_email_address_is_not_altered(self):
        mail = "user" + "@" + "example.com"  # built at run time: the leak check flags an email literal in a tracked file
        notes = self.notes_for("fix: mail %s about it" % mail)
        self.assertIn("- mail %s about it (" % mail, notes)
        self.assertNotIn("`", notes)

    def test_a_mention_inside_inline_code_is_not_wrapped_twice(self):
        notes = self.notes_for("fix: keep `@already` and ``@also`` as they are")
        self.assertIn("- keep `@already` and ``@also`` as they are (", notes)

    def test_a_mention_beside_inline_code_is_still_wrapped(self):
        notes = self.notes_for("fix: `x` by @someone and `@kept`")
        self.assertIn("- `x` by `@someone` and `@kept` (", notes)

    def test_defuse_edge_cases(self):
        d = release.defuse_mentions
        # a mention next to a code span: the wrapper must not fuse with the span's backticks
        self.assertEqual(d("`x`@a"), "`x` `@a`")
        self.assertEqual(d("@a`b`"), "`@a` `b`")
        # a backslash before the @ stays inside the wrapper
        self.assertEqual(d("\\@x"), "`\\@x`")
        # a stray backtick is escaped so it cannot pair with a wrapper; the mention is still wrapped
        self.assertEqual(d("use ` and @user ok"), "use \\` and `@user` ok")
        self.assertEqual(d("`@user"), "\\` `@user`")
        # a closing run of another length does not close a span
        self.assertEqual(d("`a`` @user"), "\\`a\\`\\` `@user`")
        # a mention after punctuation or a slash is still a mention
        for text, want in (("thanks.@user", "thanks.`@user`"), ("x-@user", "x-`@user`"),
                           ("(a/@user)", "(a/`@user`)"), ("_@user", "_`@user`")):
            self.assertEqual(d(text), want)
        # a backslash is a Markdown escape: an escaped backtick is a literal one, never a span delimiter
        self.assertEqual(d("a\\`@u"), "a\\` `@u`")
        self.assertEqual(d("\\\\@u"), "\\\\`@u`")
        self.assertEqual(d("\\`@u\\`"), "\\` `@u`\\`")
        # handles with an underscore or a hyphen are wrapped whole
        self.assertEqual(d("@a_b and @c-d"), "`@a_b` and `@c-d`")
        # more than one line
        self.assertEqual(d("one @a\ntwo `@b`\nthree @c"), "one `@a`\ntwo `@b`\nthree `@c`")

    def test_rendered_notes_pass_the_leak_check_message_mode(self):
        notes = release.render_notes("1.1.0", "1.0.0", self.commits(), URL)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "msg.txt")
        with open(path, "w") as fh:
            fh.write("chore(release): v1.1.0\n\n" + notes)
        ok = subprocess.run(["sh", LEAK, "--message", path], capture_output=True, text=True, cwd=REPO)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        with open(path, "w") as fh:
            fh.write("chore(release): v1.1.0\n\n" + notes + "\n- a link " + HASH + "4 and %s/%s4\n" % (URL, PULL))
        bad = subprocess.run(["sh", LEAK, "--message", path], capture_output=True, text=True, cwd=REPO)
        self.assertEqual(bad.returncode, 1, "control: a PR number must be caught: " + bad.stdout + bad.stderr)


class ManifestEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def plugin_json(self, root, name):
        return os.path.join(root, "plugins", name, ".claude-plugin", "plugin.json")

    def copy_manifests(self, version):
        """A tree holding a copy of each real plugin.json whose top-level version is `version`, whatever the real
        files carry: an existing top-level line is replaced, otherwise one is inserted."""
        top = re.compile(r'^(  "version"\s*:\s*)"[^"\n]*"(,?)$', re.M)
        for name in PLUGINS:
            with open(self.plugin_json(REPO, name), encoding="utf-8") as fh:
                text = fh.read()
            dst = self.plugin_json(self.tmp, name)
            os.makedirs(os.path.dirname(dst))
            if top.search(text):
                text = top.sub(lambda m: '%s"%s"%s' % (m.group(1), version, m.group(2)), text, count=1)
            else:
                text = text.replace('\n  "description"', '\n  "version": "%s",\n  "description"' % version, 1)
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertEqual(json.loads(text)["version"], version, name)

    def test_write_version_changes_only_the_version_line(self):
        self.copy_manifests("1.0.0")
        for name in PLUGINS:
            path = self.plugin_json(self.tmp, name)
            before = slurp(path)
            release.write_version(self.tmp, "1.2.3")
            after = slurp(path)
            self.assertEqual(json.loads(after)["version"], "1.2.3", name)
            a = json.loads(before)
            b = json.loads(after)
            a.pop("version")
            b.pop("version")
            self.assertEqual(a, b, name)
            drop = lambda t: [l for l in t.splitlines() if not l.startswith('  "version"')]
            self.assertEqual(drop(before), drop(after), name)
            self.assertTrue(after.endswith("\n"))
            release.write_version(self.tmp, "1.0.0")

    def test_read_versions(self):
        self.copy_manifests("1.0.0")
        got = release.read_versions(self.tmp)
        self.assertEqual(sorted(got.values()), ["1.0.0"] * 4)
        self.assertEqual(len(got), 4)

    def test_nested_dependency_version_is_never_touched(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        text = ('{\n  "name": "orchestrator-nx",\n  "version": "1.0.0",\n  "dependencies": [\n    {\n'
                '      "name": "orchestrator",\n      "marketplace": "m",\n      "version": "~1.0.0"\n    }\n  ]\n}\n')
        with open(path, "w") as fh:
            fh.write(text)
        release.write_version(self.tmp, "1.0.1")
        got = slurp(path)
        self.assertEqual(got, text.replace('"version": "1.0.0"', '"version": "1.0.1"'))
        self.assertIn('"version": "~1.0.0"', got)

    def test_two_top_level_matches_is_an_error(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write('{\n  "name": "x",\n  "version": "1.0.0",\n  "version": "1.0.0"\n}\n')
        with self.assertRaises(release.ReleaseError):
            release.write_version(self.tmp, "1.0.1")

    def test_no_version_is_an_error_for_write(self):
        path = self.plugin_json(self.tmp, "orchestrator-nx")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            fh.write('{\n  "name": "x"\n}\n')
        with self.assertRaises(release.ReleaseError):
            release.write_version(self.tmp, "1.0.1")

    def test_prepend_changelog_creates_the_file(self):
        release.prepend_changelog(self.tmp, "## 1.0.1 (2026-01-02)\n\n### Fixes\n\n- a\n")
        text = slurp(os.path.join(self.tmp, "CHANGELOG.md"))
        self.assertTrue(text.startswith("# Changelog\n"))
        self.assertIn("## 1.0.1 (2026-01-02)", text)
        self.assertTrue(text.endswith("\n"))

    def test_prepend_changelog_inserts_after_heading_and_seed_line_newest_first(self):
        path = os.path.join(self.tmp, "CHANGELOG.md")
        with open(path, "w") as fh:
            fh.write("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.0.1 (2026-01-02)\n\n- old\n")
        release.prepend_changelog(self.tmp, "## 1.1.0 (2026-02-03)\n\n- new\n")
        text = slurp(path)
        self.assertTrue(text.startswith("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.1.0"))
        self.assertLess(text.index("## 1.1.0"), text.index("## 1.0.1"))
        self.assertEqual(text.count("## 1.0.1"), 1)
        self.assertEqual(release.newest_changelog_version(self.tmp), "1.1.0")

    def test_prepend_changelog_with_no_section_yet(self):
        path = os.path.join(self.tmp, "CHANGELOG.md")
        with open(path, "w") as fh:
            fh.write("# Changelog\n\nVersions start at 1.0.0.\n")
        release.prepend_changelog(self.tmp, "## 1.0.1 (2026-01-02)\n\n- a\n")
        text = slurp(path)
        self.assertTrue(text.startswith("# Changelog\n\nVersions start at 1.0.0.\n\n## 1.0.1"))


class CheckTitleTests(unittest.TestCase):
    def test_prints_the_bump(self):
        for title, want in (("feat: x", "minor"), ("fix: x", "patch"), ("feat!: x", "major"), ("docs: x", "nothing"),
                            ("revert: x", "patch")):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), title + r.stderr)

    def test_a_title_with_a_shell_character_is_refused(self):
        # one case per refused character: a backtick, $, a double quote, a backslash, a newline, a tab, DEL
        for title in ("fix: x `id`", "fix: x $(id)", 'fix: x "a"', "fix: x \\n", "fix: x\nfeat: y", "fix:\tx",
                      "fix: x\x7f", "fix: x\x85y", "fix: x\u2028feat: y"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, repr(title))
            self.assertEqual(r.stdout.strip(), "", repr(title))
            self.assertIn("retitle", r.stderr, repr(title))
            with self.assertRaises(release.ReleaseError, msg=repr(title)):
                release.check_title(title, "")

    def test_a_title_with_rendering_markup_is_refused(self):
        # a link, an image, an HTML tag, an autolink, a bare URL, www
        for title in ("fix: see [docs](x)", "fix: ![i](x)", "fix: <img src=x>", "fix: <https://x.example>",
                      "fix: visit https://x.example", "fix: visit www.x.example", "fix: a </b>",
                      "fix: see _www.x.example_"):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (1, ""), repr(title))
            self.assertIn("markup", r.stderr, repr(title))
            with self.assertRaises(release.ReleaseError, msg=repr(title)):
                release.check_title(title, "")

    def test_plain_brackets_and_comparisons_stay_allowed(self):
        for title in ("fix: handle [x] and x < 3", "fix: a -> b", "fix: keep the [scope] in x <= 3", "fix: accept ssh:// remotes"):
            r = cli("check-title", "--title", title)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "patch"), title + r.stderr)

    def test_the_audits_title_is_refused(self):
        r = cli("check-title", "--title", "fix: x $(touch /nonexistent/pwn) `id`")
        self.assertEqual((r.returncode, r.stdout.strip()), (1, ""))

    def test_parentheses_and_single_quotes_stay_allowed(self):
        r = cli("check-title", "--title", "fix: handle the (scope) and 'quotes'")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "patch"), r.stderr)

    def test_body_file_can_make_it_major(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "body")
        with open(path, "w") as fh:
            fh.write("what\n\nBREAKING CHANGE: it moved\n")
        r = cli("check-title", "--title", "fix: x", "--body-file", path)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "major"))

    def test_a_crlf_body_is_read_like_an_lf_body(self):
        """GitHub's web editor submits a PR body with CRLF line ends; pr-meta writes it to a file for check-title."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        cases = (("what\n\nBREAKING CHANGE: it moved\n", "major"),
                 ("what\n\nBREAKING CHANGE: it moved\n\nCo-authored-by: A B <a" + "@" + "b.example>\n", "major"),
                 ("```\nBREAKING CHANGE: in a fence\n```\n", "nothing"),
                 ("BREAKING CHANGE: it moved\n\nand then more text\n", "nothing"),
                 ("no marker\n", "nothing"))
        for body, want in cases:
            lf, crlf = os.path.join(tmp, "lf"), os.path.join(tmp, "crlf")
            with open(lf, "wb") as fh:
                fh.write(body.encode())
            with open(crlf, "wb") as fh:
                fh.write(body.replace("\n", "\r\n").encode())
            for path in (lf, crlf):
                r = cli("check-title", "--title", "docs: x", "--body-file", path)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, want), "%r via %s" % (body, os.path.basename(path)))
        # and the function itself, for a caller that hands it the raw text (the CLI's text-mode read already folds CRLF)
        for body, want in cases:
            self.assertEqual(release.bump_for("docs: x", body.replace("\n", "\r\n")), release.bump_for("docs: x", body),
                             repr(body))
            self.assertEqual(release.bump_for("docs: x", body.replace("\n", "\r\n")) or "nothing", want, repr(body))

    def test_the_leak_check_reads_a_crlf_message_like_an_lf_one(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        planted = "see " + "/Users/" + "somebody" + "/file"
        for body, want in (("a clean body\n", 0), ("a line\n\n%s\n" % planted, 1)):
            for name, text in (("lf", body), ("crlf", body.replace("\n", "\r\n"))):  # the title stays LF: pr-meta adds it
                path = os.path.join(tmp, name)
                with open(path, "wb") as fh:
                    fh.write(("docs: title\n\n%s" % text).encode())
                r = subprocess.run(["sh", LEAK, "--message", path], cwd=REPO, capture_output=True, text=True,
                                   stdin=subprocess.DEVNULL, env={k: v for k, v in os.environ.items()
                                                                 if k != "LEAK_PATTERNS_PRIVATE"})
                self.assertEqual(r.returncode, want, "%s %r: %s" % (name, body, r.stdout + r.stderr))

    def test_a_release_commit_title_is_refused(self):
        for title in ("chore(release): v1.2.3", "chore(Release): v1.2.3"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, title)
            self.assertIn("release", r.stderr)
        self.assertEqual(cli("check-title", "--title", "chore(deps): x").returncode, 0)

    def test_unknown_type_and_default_revert_title_exit_1(self):
        for title in ('Revert "feat: x"', "wip: x", "just words"):
            r = cli("check-title", "--title", title)
            self.assertEqual(r.returncode, 1, title)
            self.assertEqual(r.stdout.strip(), "", title)
        self.assertIn("revert:", cli("check-title", "--title", 'Revert "feat: x"').stderr)


BOT_NAME = "release-test[bot]"
BOT_EMAIL = "7+release-test[bot]@users.noreply." + "github.com"


class RunCase(GitCase):
    """`release.py run` against a local bare repo standing in for the remote, from a clone of it."""

    def setUp(self):
        GitCase.setUp(self)
        self.remote = os.path.join(self.tmp, "remote.git")
        os.makedirs(self.remote)
        git(self.remote, "init", "-q", "--bare", "-b", "main")
        self.work = os.path.join(self.tmp, "work")
        git(self.tmp, "clone", "-q", self.remote, self.work)
        git(self.work, "checkout", "-q", "-b", "main")
        tools = os.path.join(self.work, "tools")
        os.makedirs(tools)
        for name in ("leak-check.sh", "leak-patterns.txt", "leak-allowlist.txt", "leak-history-accepted.txt"):
            shutil.copy(os.path.join(REPO, "tools", name), tools)
        for name in PLUGINS:
            self.write(self.work, "plugins/%s/.claude-plugin/plugin.json" % name,
                       '{\n  "name": "%s",\n  "version": "1.0.0",\n  "description": "d"\n}\n' % name)
        self.commit("chore: seed")
        self.env = {k: v for k, v in os.environ.items() if k != "RELEASE_DRY_RUN"}

    def commit(self, subject, body="", files=None, push=True):
        for rel, text in (files or {}).items():
            self.write(self.work, rel, text)
        if not files:
            self.counter = getattr(self, "counter", 0) + 1
            n = self.counter
            self.write(self.work, "f%d.txt" % n, "x%d\n" % n)
        git(self.work, "add", "-A")
        msg = subject + ("\n\n" + body if body else "")
        git(self.work, "commit", "-q", "-m", msg)
        if push:
            git(self.work, "push", "-q", "origin", "HEAD:refs/heads/main")
        return git(self.work, "rev-parse", "HEAD").stdout.strip()

    def tag_released(self, version="1.0.0"):
        git(self.work, "tag", "-a", "v" + version, "-m", "v" + version)
        git(self.work, "push", "-q", "origin", "refs/tags/v" + version)

    def head(self):
        return git(self.work, "rev-parse", "HEAD").stdout.strip()

    def remote_main(self):
        return git(self.remote, "rev-parse", "refs/heads/main").stdout.strip()

    def remote_tags(self):
        return sorted(git(self.remote, "tag", "--list").stdout.split())

    def run_release(self, sha=None, dry=False, env=None, notes=None):
        notes = notes or os.path.join(self.tmp, "notes.md")
        args = ["run", "--remote", self.remote, "--sha", sha or self.head(), "--date", "2026-01-02", "--repo-url", URL,
                "--notes-file", notes, "--bot-name", BOT_NAME, "--bot-email", BOT_EMAIL]
        if dry:
            args.append("--dry-run")
        e = dict(self.env)
        e.update(env or {})
        r = cli(*args, cwd=self.work, env=e)
        self.notes_path = notes
        return r

    def manifest_versions(self, ref="HEAD"):
        out = set()
        for name in PLUGINS:
            blob = git(self.work, "show", "%s:plugins/%s/.claude-plugin/plugin.json" % (ref, name)).stdout
            out.add(json.loads(blob)["version"])
        return out


class BootstrapTests(RunCase):
    def test_bootstrap_tags_the_tested_sha_as_is(self):
        sha = self.head()
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])
        self.assertEqual(git(self.remote, "rev-parse", "v1.0.0^{commit}").stdout.strip(), sha)
        self.assertEqual(git(self.remote, "cat-file", "-t", "v1.0.0").stdout.strip(), "tag", "annotated")
        self.assertEqual(self.remote_main(), sha, "no release commit at bootstrap")
        self.assertIn("First versioned release", slurp(self.notes_path))

    def test_bootstrap_needs_every_manifest_at_1_0_0(self):
        for name in PLUGINS:
            self.write(self.work, "plugins/%s/.claude-plugin/plugin.json" % name,
                       '{\n  "name": "%s",\n  "version": "0.9.0"\n}\n' % name)
        self.commit("chore: drift")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("0.9.0", r.stderr)
        self.assertEqual(self.remote_tags(), [])

    def test_dry_run_at_bootstrap_creates_no_tag(self):
        r = self.run_release(dry=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), [])
        self.assertEqual(git(self.work, "tag", "--list").stdout, "")

    def test_a_tag_that_is_not_semver_is_an_error_not_a_bootstrap(self):
        git(self.work, "tag", "-a", "vnext", "-m", "x")
        git(self.work, "push", "-q", "origin", "refs/tags/vnext")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["vnext"])


class BumpRunTests(RunCase):
    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def assert_released(self, version, prev_head):
        r_head = self.remote_main()
        self.assertNotEqual(r_head, prev_head)
        self.assertEqual(git(self.remote, "rev-parse", "v%s^{commit}" % version).stdout.strip(), r_head)
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", r_head).stdout.strip(), "chore(release): v" + version)
        self.assertEqual(git(self.remote, "rev-parse", r_head + "^").stdout.strip(), prev_head, "one release commit on top")
        self.assertEqual(git(self.remote, "log", "-1", "--format=%an|%ae|%cn|%ce", r_head).stdout.strip(),
                         "|".join([BOT_NAME, BOT_EMAIL] * 2))
        git(self.work, "pull", "-q", "origin", "main")
        self.assertEqual(self.manifest_versions(), {version})
        self.assertEqual(release.newest_changelog_version(self.work), version)

    def test_patch(self):
        sha = self.commit("fix(core): repair it (" + HASH + "5)")
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_released("1.0.1", sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])
        body = git(self.remote, "log", "-1", "--format=%b", self.remote_main()).stdout
        self.assertIn("### Fixes", body)
        self.assertIn("- repair it", body)
        self.assertIn("/compare/v1.0.0...v1.0.1", body)

    def test_minor(self):
        sha = self.commit("feat: add a thing")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("1.1.0", sha)

    def test_major_from_the_bang_and_from_the_body(self):
        sha = self.commit("feat(core)!: drop a flag")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("2.0.0", sha)

    def test_major_from_a_body_token(self):
        sha = self.commit("fix: change it", body="why\n\nBREAKING CHANGE: the output moved")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("2.0.0", sha)

    def test_no_bump_pushes_nothing(self):
        sha = self.commit("docs: words")
        self.commit("chore: tidy")
        sha = self.head()
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_one_run_covers_every_commit_since_the_tag(self):
        self.commit("fix: first repair")
        self.commit("feat: a feature")
        sha = self.commit("fix: second repair")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("1.1.0", sha)
        body = git(self.remote, "log", "-1", "--format=%b", self.remote_main()).stdout
        for line in ("first repair", "a feature", "second repair"):
            self.assertIn(line, body)

    def test_stale_tip_releases_nothing(self):
        stale = self.commit("fix: repair it")
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "clone", "-q", self.remote, other)
        self.write(other, "g.txt", "g\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "fix: a newer merge")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/main")
        newer = self.remote_main()
        r = self.run_release(sha=stale)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to release here", r.stdout, "the stale guard, not the refused push, stopped it")
        self.assertEqual(self.remote_main(), newer)
        self.assertEqual(self.remote_tags(), ["v1.0.0"], "an untested sha is never tagged")
        # the later run releases both
        git(self.work, "pull", "-q", "origin", "main")
        self.assertEqual(self.run_release().returncode, 0)
        self.assert_released("1.0.1", newer)

    def test_a_mention_is_defused_in_the_changelog_and_the_notes_file(self):
        self.commit("fix: thanks @some-user")
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("- thanks `@some-user` (", slurp(self.notes_path))
        git(self.work, "pull", "-q", "origin", "main")
        self.assertIn("- thanks `@some-user` (", slurp(os.path.join(self.work, "CHANGELOG.md")))

    def test_second_run_on_one_sha_is_a_no_op(self):
        sha = self.commit("fix: repair it")
        self.assertEqual(self.run_release(sha=sha).returncode, 0)
        after = self.remote_main()
        r = self.run_release(sha=sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), after)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])

    def test_run_over_the_release_commit_plans_no_bump(self):
        self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        git(self.work, "pull", "-q", "origin", "main")
        tip = self.head()
        r = self.run_release(sha=tip)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), tip)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])

    def test_a_rejected_push_leaves_no_tag_behind(self):
        sha = self.commit("fix: repair it")
        # an `update` hook judges each ref alone (pre-receive would refuse the whole push, atomic or not): it refuses
        # only the branch, so the tag would be accepted unless the push is atomic
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = refs/heads/main ] && { echo rejected by the test hook >&2; exit 1; }\nexit 0\n')
        os.chmod(hook, 0o755)
        r = self.run_release()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0"], "the atomic push took the tag with the branch")
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"], "no local tag left to be pushed later")
        self.assertEqual(self.head(), sha)

    def test_a_refused_push_with_main_moved_exits_0_and_leaves_no_tag(self):
        sha = self.commit("fix: repair it")
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = refs/heads/main ] && { echo rejected by the test hook >&2; exit 1; }\nexit 0\n')
        os.chmod(hook, 0o755)
        moved = "9" * 40
        calls = []

        def remote_main(remote, root):
            # the tip check sees the tested sha; main moves before the push is refused and looked at again
            calls.append(1)
            return sha if len(calls) == 1 else moved

        notes = os.path.join(self.tmp, "notes.md")
        argv = ["run", "--root", self.work, "--remote", self.remote, "--sha", sha, "--date", "2026-01-02",
                "--repo-url", URL, "--notes-file", notes, "--bot-name", BOT_NAME, "--bot-email", BOT_EMAIL]
        with mock.patch.object(release, "remote_main", remote_main), mock.patch("sys.stdout", io.StringIO()) as so:
            code = release.main(argv)
        self.assertEqual(len(calls), 2, "one tip check, then one look after the refused push")
        self.assertEqual(code, 0, "a push refused because main moved is the newer run's to release")
        self.assertIn("main has moved to " + moved[:7], so.getvalue())
        self.assertEqual(self.remote_tags(), ["v1.0.0"])
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"], "no local tag left to be pushed later")
        self.assertEqual(self.head(), sha, "the local release commit is rolled back")

    def test_unparsed_subject_in_the_range_exits_non_zero(self):
        sha = self.commit('Revert "feat: x"')
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_range_holding_a_release_commit_exits_non_zero(self):
        self.commit("chore(release): v1.0.1")
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("chore(release)", r.stderr)
        self.assertEqual(self.remote_main(), sha)

    def test_manifest_version_that_differs_from_the_last_tag_exits_non_zero(self):
        for name in PLUGINS:
            self.write(self.work, "plugins/%s/.claude-plugin/plugin.json" % name,
                       '{\n  "name": "%s",\n  "version": "1.0.5"\n}\n' % name)
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("1.0.5", r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_manifests_that_disagree_exit_2_naming_the_files(self):
        self.write(self.work, "plugins/orchestrator-nx/.claude-plugin/plugin.json",
                   '{\n  "name": "orchestrator-nx",\n  "version": "1.0.1"\n}\n')
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("orchestrator-nx", r.stderr)
        self.assertEqual(self.remote_main(), sha)

    def test_a_manifest_without_a_version_exits_2(self):
        self.write(self.work, "plugins/orchestrator-nx/.claude-plugin/plugin.json", '{\n  "name": "orchestrator-nx"\n}\n')
        self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("orchestrator-nx", r.stderr)

    def test_a_leak_check_hit_before_the_push_exits_non_zero_and_pushes_nothing(self):
        sha = self.commit("fix: mention " + "/Users/" + "someone/notes")
        r = self.run_release()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("leak", r.stderr.lower())
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])

    def test_dry_run_flag_pushes_nothing_and_creates_no_tag(self):
        sha = self.commit("fix: repair it")
        r = self.run_release(dry=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1.0.1", r.stdout)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])
        self.assertEqual(git(self.work, "tag", "--list").stdout.split(), ["v1.0.0"], "no local tag either")
        self.assertEqual(self.head(), sha)
        self.assertEqual(git(self.work, "status", "--porcelain").stdout, "")
        self.assertIn("repair it", slurp(self.notes_path))

    def test_dry_run_from_the_environment_pushes_nothing_and_creates_no_tag(self):
        sha = self.commit("fix: repair it")
        r = self.run_release(env={"RELEASE_DRY_RUN": "true"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_main(), sha)
        self.assertEqual(self.remote_tags(), ["v1.0.0"])
        # control: any other value is a real run
        r = self.run_release(env={"RELEASE_DRY_RUN": "false"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), ["v1.0.0", "v1.0.1"])

    def test_dry_run_still_applies_the_planning_exits(self):
        self.commit('Revert "feat: x"')
        self.assertEqual(self.run_release(dry=True).returncode, 1)


class HandReleaseEditTests(RunCase):
    """`check-hand-release`: a pull request must not change a manifest version or add a CHANGELOG version heading,
    because the release job owns both and a hand edit makes every later release run fail."""

    def setUp(self):
        RunCase.setUp(self)
        self.base = self.head()

    def check(self):
        return cli("check-hand-release", "--root", self.work, "--base", self.base)

    def manifest(self, name, version):
        return ("plugins/%s/.claude-plugin/plugin.json" % name,
                '{\n  "name": "%s",\n  "version": "%s",\n  "description": "d"\n}\n' % (name, version))

    def test_a_bumped_manifest_version_fails_naming_the_file_and_the_section(self):
        path, text = self.manifest("orchestrator-nx", "1.0.1")
        self.commit("fix: x", files={path: text}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(path, r.stderr)
        self.assertIn("1.0.0", r.stderr)
        self.assertIn("1.0.1", r.stderr)
        self.assertIn("CONTRIBUTING.md", r.stderr)
        self.assertIn("Releases", r.stderr)

    def test_an_unrelated_manifest_edit_passes(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", push=False, files={
            path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n  "description": "a new description"\n}\n'})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_nested_version_key_is_not_the_manifest_version(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", push=False, files={
            path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n  "dependencies": [{"version": "2"}]\n}\n'})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_new_changelog_version_heading_fails(self):
        self.commit("docs: x", push=False, files={"CHANGELOG.md": "# Changelog\n\n## 1.0.1 (2026-01-01)\n\n- hand\n"})
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("CHANGELOG.md", r.stderr)
        self.assertIn("Releases", r.stderr)

    def test_an_edited_changelog_version_heading_fails(self):
        self.commit("chore: seed log", files={"CHANGELOG.md": "# Changelog\n\n## 1.0.0 (2026-01-01)\n\n- first\n"})
        self.base = self.head()
        self.commit("docs: x", push=False, files={"CHANGELOG.md": "# Changelog\n\n## 1.0.0 (2026-02-02)\n\n- first\n"})
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_a_changelog_edit_that_leaves_every_heading_alone_passes(self):
        self.commit("chore: seed log", files={"CHANGELOG.md": "# Changelog\n\n## 1.0.0 (2026-01-01)\n\n- first\n"})
        self.base = self.head()
        self.commit("docs: x", push=False, files={"CHANGELOG.md": "# Changelog\n\nnew seed text\n\n## 1.0.0 (2026-01-01)\n\n- first\n"})
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_added_manifest_at_another_version_fails(self):
        path, text = self.manifest("orchestrator-new", "0.1.0")
        self.commit("feat: x", files={path: text}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(path, r.stderr)

    def test_an_added_manifest_at_the_shared_version_passes(self):
        path, text = self.manifest("orchestrator-new", "1.0.0")
        self.commit("feat: x", files={path: text}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_manifest_that_does_not_parse_is_reported_as_such(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", files={path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n}\n'}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not valid JSON", r.stderr)

    def test_a_nested_plugin_json_is_not_a_release_manifest(self):
        nested = "plugins/a/b/.claude-plugin/plugin.json"
        self.commit("chore: seed", files={nested: self.manifest("a", "1.0.0")[1]})
        self.base = self.head()
        self.commit("docs: x", files={nested: self.manifest("a", "9.9.9")[1]}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_repairing_a_manifest_that_did_not_parse_at_the_base_passes(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("chore: break it", files={path: '{\n  "name": "orchestrator",\n  "version": "1.0.0",\n}\n'})
        self.base = self.head()
        self.commit("fix: repair it", files={path: '{\n  "name": "orchestrator",\n  "version": "1.0.0"\n}\n'}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_manifest_version_that_is_not_a_string_fails(self):
        path = "plugins/orchestrator/.claude-plugin/plugin.json"
        self.commit("docs: x", files={path: '{\n  "name": "orchestrator",\n  "version": 2\n}\n'}, push=False)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(path, r.stderr)

    def test_a_branch_behind_its_base_is_judged_by_its_own_change_only(self):
        # main moved on with a release commit after the branch point: a local run against main must not blame the branch
        branch_point = self.head()
        git(self.work, "checkout", "-q", "-b", "feature")
        self.commit("docs: mine", push=False)
        git(self.work, "checkout", "-q", "main")
        path, text = self.manifest("orchestrator", "1.0.1")
        self.commit("chore(release): v1.0.1", files={path: text}, push=False)
        git(self.work, "checkout", "-q", "feature")
        self.base = "main"
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(branch_point, self.head())

    def test_a_bad_base_fails_rather_than_passing_over_nothing(self):
        self.base = "0" * 40
        r = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_a_release_commit_is_a_hand_edit_by_this_check(self):
        # the check runs on pull requests only: the release bot pushes to main and never opens one (ci.yml `release`)
        path, text = self.manifest("orchestrator", "1.0.1")
        self.commit("chore(release): v1.0.1", files={path: text}, push=False)
        self.assertEqual(self.check().returncode, 1)


class PlanCliTests(RunCase):
    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def plan(self, rng):
        return cli("plan", "--root", self.work, "--range", rng, "--repo-url", URL, "--date", "2026-01-02")

    def test_plan_prints_json(self):
        self.commit("feat: add a thing")
        self.commit("fix: repair it")
        r = self.plan("v1.0.0..HEAD")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual((got["bump"], got["current"], got["version"], got["unparsed"]), ("minor", "1.0.0", "1.1.0", []))
        self.assertIn("### Features", got["notes"])

    def test_plan_with_nothing_to_release(self):
        self.commit("docs: words")
        got = json.loads(self.plan("v1.0.0..HEAD").stdout)
        self.assertEqual((got["bump"], got["version"]), (None, None))

    def test_plan_exits_hold_for_plan_too(self):
        self.commit("chore(release): v1.0.1")
        self.assertEqual(self.plan("v1.0.0..HEAD").returncode, 1)
        self.commit('Revert "feat: x"')
        r = self.plan("v1.0.0..HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(json.loads(r.stdout)["unparsed"]), 1)

    def test_apply_writes_manifests_and_changelog(self):
        self.commit("fix: repair it")
        r = cli("apply", "--root", self.work, "--range", "v1.0.0..HEAD", "--repo-url", URL, "--date", "2026-01-02",
                "--version", "1.0.1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.manifest_versions("HEAD"), {"1.0.0"}, "committed copy unchanged")
        self.assertEqual(release.read_versions(self.work).popitem()[1], "1.0.1")
        self.assertEqual(release.newest_changelog_version(self.work), "1.0.1")


class ReleaseNotesCliTests(RunCase):
    def test_latest_tag(self):
        self.assertEqual(cli("latest-tag", "--remote", self.remote).stdout.strip(), "")
        self.tag_released("1.0.0")
        self.tag_released("1.0.10")
        self.tag_released("1.0.9")
        self.assertEqual(cli("latest-tag", "--remote", self.remote).stdout.strip(), "v1.0.10")

    def test_release_notes_from_the_changelog_section(self):
        release.prepend_changelog(self.work, "## 1.0.1 (2026-01-02)\n\n### Fixes\n\n- a thing\n")
        out = os.path.join(self.tmp, "n.md")
        r = cli("release-notes", "--root", self.work, "--tag", "v1.0.1", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(slurp(out), "### Fixes\n\n- a thing\n")

    def test_bootstrap_tag_has_no_section_and_gets_the_fixed_text(self):
        out = os.path.join(self.tmp, "n.md")
        r = cli("release-notes", "--root", self.work, "--tag", "v1.0.0", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(slurp(out).strip(), "First versioned release")

    def test_a_later_tag_without_a_section_is_an_error(self):
        out = os.path.join(self.tmp, "n.md")
        self.assertEqual(cli("release-notes", "--root", self.work, "--tag", "v1.0.1", "--out", out).returncode, 1)


class StableBranchTests(RunCase):
    """`run` moves `stable` in the same atomic push as main and the tag; `bump` decides without pushing."""

    def setUp(self):
        RunCase.setUp(self)
        self.tag_released("1.0.0")

    def remote_stable(self):
        out = git(self.remote, "rev-parse", "--verify", "-q", "refs/heads/stable", check=False).stdout.strip()
        return out or None

    def seed_stable(self, ref="v1.0.0^{commit}"):
        git(self.work, "push", "-q", "origin", "%s:refs/heads/stable" % ref)

    def bump(self, sha=None, out=None):
        env = dict(self.env)
        if out:
            env["GITHUB_OUTPUT"] = out
        return cli("bump", "--remote", self.remote, "--sha", sha or self.head(), "--repo-url", URL, cwd=self.work, env=env)

    def test_the_first_release_creates_stable_at_the_release_commit(self):
        self.commit("fix: repair it")
        self.assertIsNone(self.remote_stable())
        self.assertEqual(self.run_release().returncode, 0)
        self.assertEqual(self.remote_stable(), self.remote_main())

    def test_a_later_release_fast_forwards_stable_with_main_and_the_tag(self):
        self.seed_stable()
        old = self.remote_stable()
        self.commit("feat: add a thing")
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(self.remote_stable(), old)
        self.assertEqual(self.remote_stable(), self.remote_main())
        self.assertEqual(git(self.remote, "rev-parse", "v1.1.0^{commit}").stdout.strip(), self.remote_main())

    def test_a_no_bump_run_leaves_stable_alone(self):
        self.seed_stable()
        old = self.remote_stable()
        self.commit("docs: words")
        self.assertEqual(self.run_release().returncode, 0)
        self.assertEqual(self.remote_stable(), old)

    def test_a_refused_stable_update_takes_nothing_with_it(self):
        # planted: the remote refuses stable only; the atomic push must leave main and the tag unmoved
        self.seed_stable()
        sha = self.commit("fix: repair it")
        hook = os.path.join(self.remote, "hooks", "update")
        with open(hook, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = refs/heads/stable ] && { echo rejected by the test hook >&2; exit 1; }\nexit 0\n')
        os.chmod(hook, 0o755)
        r = self.run_release()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.remote_main(), self.remote_tags()), (sha, ["v1.0.0"]))
        self.assertEqual(self.head(), sha)

    def test_a_diverged_stable_fails_the_push_and_names_stable(self):
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "clone", "-q", self.remote, other)
        self.write(other, "s.txt", "s\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "chore: off to the side")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/stable")
        sha = self.commit("fix: repair it")
        r = self.run_release()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("stable", r.stderr)
        self.assertEqual((self.remote_main(), self.remote_tags()), (sha, ["v1.0.0"]))

    def test_a_diverged_stable_is_not_mistaken_for_main_having_moved(self):
        # planted: main also looks moved when the refused push is examined; the diverged stable is the cause and exits 1
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "clone", "-q", self.remote, other)
        self.write(other, "s.txt", "s\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "chore: off to the side")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/stable")
        sha = self.commit("fix: repair it")
        calls = []

        def remote_main(remote, root):
            calls.append(1)
            return sha if len(calls) == 1 else "9" * 40

        argv = ["run", "--root", self.work, "--remote", self.remote, "--sha", sha, "--date", "2026-01-02",
                "--repo-url", URL, "--notes-file", os.path.join(self.tmp, "n.md"), "--bot-name", BOT_NAME,
                "--bot-email", BOT_EMAIL]
        with mock.patch.object(release, "remote_main", remote_main), mock.patch("sys.stderr", io.StringIO()) as se:
            code = release.main(argv)
        self.assertEqual(code, 1)
        self.assertIn("not an ancestor", se.getvalue())

    def test_bump_prints_each_level(self):
        for subject, want in (("fix: a", "patch"), ("feat: b", "minor"), ("feat!: c", "major")):
            self.commit(subject)
            out = os.path.join(self.tmp, "out-" + want)
            r = self.bump(out=out)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)
            self.assertEqual(slurp(out), "bump=%s\n" % want)

    def test_bump_is_empty_for_a_docs_range(self):
        self.commit("docs: words")
        out = os.path.join(self.tmp, "out")
        r = self.bump(out=out)
        self.assertEqual((r.returncode, r.stdout.strip(), slurp(out)), (0, "", "bump=\n"), r.stderr)

    def test_bump_is_empty_over_the_release_commit_itself(self):
        self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        git(self.work, "pull", "-q", "origin", "main")
        out = os.path.join(self.tmp, "out")
        r = self.bump(out=out)
        self.assertEqual((r.returncode, slurp(out)), (0, "bump=\n"), r.stdout + r.stderr)

    def test_bump_is_empty_when_main_has_moved(self):
        stale = self.commit("fix: repair it")
        self.commit("docs: newer")
        out = os.path.join(self.tmp, "out")
        r = self.bump(sha=stale, out=out)
        self.assertEqual((r.returncode, slurp(out)), (0, "bump=\n"), r.stdout + r.stderr)
        self.assertIn("nothing to release here", r.stdout)

    def test_bump_is_initial_before_the_first_tag(self):
        git(self.remote, "tag", "-d", "v1.0.0")
        r = self.bump()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "initial"), r.stderr)

    def test_bump_pushes_and_writes_nothing(self):
        sha = self.commit("fix: repair it")
        before = (self.remote_main(), self.remote_tags(), git(self.work, "status", "--porcelain").stdout)
        self.assertEqual(self.bump().returncode, 0)
        self.assertEqual((self.remote_main(), self.remote_tags(), git(self.work, "status", "--porcelain").stdout), before)
        self.assertIsNone(self.remote_stable())
        self.assertEqual(self.head(), sha)

    def test_bump_fails_on_a_rule_failure_so_release_is_skipped(self):
        self.commit("not a conventional subject")
        r = self.bump()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_bump_fails_when_stable_is_not_an_ancestor(self):
        other = os.path.join(self.tmp, "other")
        git(self.tmp, "clone", "-q", self.remote, other)
        self.write(other, "s.txt", "s\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "chore: off to the side")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/stable")
        self.commit("fix: repair it")
        r = self.bump()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not an ancestor", r.stderr)
        # control: with stable back on the tag's commit the same range plans a patch
        git(self.work, "push", "-q", "-f", "origin", "v1.0.0^{commit}:refs/heads/stable")
        r = self.bump()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "patch"), r.stderr)


class ReleaseNotesFromTagTests(RunCase):
    def test_notes_come_from_the_tag_when_the_tree_is_older(self):
        self.tag_released("1.0.0")
        old = self.commit("chore: before the release")
        self.commit("fix: repair it")
        self.assertEqual(self.run_release().returncode, 0)
        git(self.work, "fetch", "-q", "origin", "--tags")
        git(self.work, "checkout", "-q", old)
        out = os.path.join(self.tmp, "n.md")
        r = cli("release-notes", "--root", self.work, "--tag", "v1.0.1", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("- repair it", slurp(out))
        # control: without the tag in the clone, an older tree has no section
        git(self.work, "tag", "-d", "v1.0.1")
        self.assertEqual(cli("release-notes", "--root", self.work, "--tag", "v1.0.1", "--out", out).returncode, 1)


if __name__ == "__main__":
    unittest.main()

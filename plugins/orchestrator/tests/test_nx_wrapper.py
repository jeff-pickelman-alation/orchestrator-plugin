"""The Nx wait hook's wrapper rule: a shell, ssh or subshell wrapper decides as the command it runs typed on its own.

`nx_wrapper_rows.ROWS` holds the labelled rows, each with its bare form written by hand. The table test is the rule's
measure: a row whose wrapper form stops waiting while its bare form waits is a STOP row, and there are none. Every
no-wait list sits beside wait controls, because `decides` reads any non-zero `names-nx` exit as "no wait".
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import nx_wrapper_rows
from test_nx_wait import HookCase, decides, nxmatch, setUpModule  # noqa: F401 -- setUpModule strips the lane's variables

BUILD = "pnpm nx build web"
SERVE = "pnpm nx run web:serve"


def make_repo(parent, name, hooks_path):
    """A scratch git repo, with `core.hooksPath` set to `hk` when asked."""
    path = os.path.join(parent, name)
    os.makedirs(path)
    subprocess.run(["git", "init", "-q", path], check=True, capture_output=True)
    if hooks_path:
        subprocess.run(["git", "-C", path, "config", "core.hooksPath", hooks_path], check=True, capture_output=True)
    return path


class RepoCase(unittest.TestCase):
    """Two call directories: `hk` (a repo whose `core.hooksPath` is `hk`) and `plain` (none)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.cwds = {"hk": make_repo(cls.tmp, "hk-repo", "hk"), "plain": make_repo(cls.tmp, "plain-repo", None)}


class Table(RepoCase):
    def test_every_row_decides_as_recorded(self):
        failed = []
        for label, cwd, line, _bare, waits, _bare_waits, _head in nx_wrapper_rows.ROWS:
            if decides(line, self.cwds[cwd]) != waits:
                failed.append("%s: expected %s: %r" % (label, "wait" if waits else "no wait", line))
        self.assertEqual(failed, [], "\n" + "\n".join(failed))

    def test_the_bare_forms_decide_as_recorded(self):
        # the rule's other side is today's decision on the hand-written bare form; a drifted bare form hides a STOP row
        failed = []
        for label, cwd, _line, bare, _waits, bare_waits, _head in nx_wrapper_rows.ROWS:
            if decides(bare, self.cwds[cwd]) != bare_waits:
                failed.append("%s: %r" % (label, bare))
        self.assertEqual(failed, [], "\n" + "\n".join(failed))

    def test_no_stop_row(self):
        # STOP: the line waited before, its bare form waits, and the wrapper form no longer does
        stops = [label for label, cwd, line, bare, _w, _bw, head in nx_wrapper_rows.ROWS
                 if head and decides(bare, self.cwds[cwd]) and not decides(line, self.cwds[cwd])]
        self.assertEqual(stops, [])

    def test_the_table_is_not_vacuous(self):
        rows = nx_wrapper_rows.ROWS
        self.assertEqual(len(rows), 163)
        self.assertEqual(len({r[0] for r in rows}), 163)
        self.assertGreater(sum(1 for r in rows if r[4]), 100)  # wait controls: builds, guard rows, the false waits
        self.assertGreater(sum(1 for r in rows if not r[4]), 25)  # the logged dev-server lines and the rest of the class
        # the allow-list reads a wrapper's quoted payload as written, so the unwrap decides only where a payload's
        # Nx words are data: an echo, and a run already under the lane
        self.assertEqual([r[0] for r in rows if r[6] and not r[4]], ["038 48:payload-echo-only", "094 atk:laned"])
        self.assertEqual([r[0] for r in rows if r[4] and not r[6]], [])  # the rule adds no wait

    def test_the_logged_lines_stop_waiting_and_the_builds_beside_them_do_not(self):
        cwd = self.cwds["plain"]
        for line in ('bash -c "true && %s"' % SERVE, 'ssh host "cd app; pnpm nx run-many --projects=web -t serve"',
                     "(%s)" % SERVE):
            self.assertFalse(decides(line, cwd), line)
        for line in ('bash -c "true && %s"' % BUILD, 'ssh host "%s"' % BUILD, "(%s)" % BUILD,
                     'bash -c "%s && %s"' % (BUILD, SERVE)):  # controls
            self.assertTrue(decides(line, cwd), line)

    def test_the_false_waits_are_the_quoted_redirect_targets(self):
        # a quoted `>(...)` or `"nx build web"` after a redirection is a file name, read as an Nx run: the safe side
        false_waits = [r for r in nx_wrapper_rows.ROWS if r[4] and not r[5]]
        self.assertEqual([r[0] for r in false_waits], ["077 atk:redir-procsub", "099 atk:group-trail"])
        for _label, cwd, line, bare, _w, _bw, _head in false_waits:
            self.assertTrue(decides(line, self.cwds[cwd]), line)
            self.assertFalse(decides(bare, self.cwds[cwd]), bare)

    def test_a_listed_target_holds_in_every_wrapper_and_an_off_list_run_in_none(self):
        # one listed target holds the whole run, wherever the off-list words sit; a run naming none is free wrapped or bare
        cwd = self.cwds["plain"]
        mixed = ["pnpm nx run-many -t build --exclude web:serve", "pnpm nx test nx serve",
                 "pnpm nx run-many -t serve -t lint", "pnpm nx build web --configuration a:serve"]
        free = [SERVE, "pnpm nx e2e web-e2e --devServerTarget web:serve", "pnpm nx mcp", "pnpm nx migrate nx@latest"]
        for bare in mixed + [BUILD, "pnpm nx run-many -t build"]:
            for line in (bare, 'bash -c "%s"' % bare, "(%s)" % bare, "sh -c '%s'" % bare, 'ssh host "%s"' % bare):
                self.assertTrue(decides(line, cwd), line)
        for bare in free:
            for line in (bare, 'bash -c "%s"' % bare, "(%s)" % bare, "sh -c '%s'" % bare, 'ssh host "%s"' % bare):
                self.assertFalse(decides(line, cwd), line)


class Unwrap(unittest.TestCase):
    def test_a_wrapper_gives_its_payload(self):
        for line, want in (
            ('bash -c "%s"' % BUILD, [BUILD]),
            ("sh -c '%s'" % BUILD, [BUILD]),
            ('zsh -lc "%s"' % BUILD, [BUILD]),
            ('bash --norc -o pipefail -c "%s"' % BUILD, [BUILD]),
            ("(%s)" % BUILD, [BUILD]),
            ("( ( %s ) )" % BUILD, [BUILD]),
            ('ssh host "%s"' % BUILD, [BUILD]),
            ("ssh -p 22 -i key host %s" % BUILD, [BUILD]),
            ("ssh -tt -- host %s" % BUILD, [BUILD]),
            ("ssh -B eth0 host %s" % BUILD, [BUILD]),  # `B` takes a value: eth0 is not the host
            ('bash -O extglob -c "%s"' % BUILD, [BUILD]),  # `-O` takes a value: extglob is not the command string
            ("ssh -oStrictHostKeyChecking=no host %s" % BUILD, [BUILD]),
            ('ssh host "bash -c \'%s\'"' % BUILD, [BUILD]),
            ('bash -c "%s" 2>&1' % BUILD, [BUILD + " 2>", "1"]),  # the redirections are put back, split at `&` as bare
            ('bash -c "%s" > log' % BUILD, [BUILD + " >log"]),
            ('(%s) >> log 2>&1' % BUILD, [BUILD + " >>log 2>", "1"]),
        ):
            self.assertEqual(nxmatch.unwrap(line), want, line)

    def test_a_non_wrapper_is_left_whole(self):
        for line in (BUILD, "bash script.sh", "bash -c", "ssh host", "ssh", "ssh -p 22", "echo (a)", "x (%s)" % BUILD,
                     "(unbalanced %s" % BUILD, 'bash -c "unterminated %s' % BUILD, "pnpm exec bash -c '%s'" % BUILD,
                     "FOO=1 bash -c '%s'" % BUILD, "nohup bash -c '%s'" % BUILD, "timeout 5 ssh host %s" % BUILD):
            self.assertEqual(nxmatch.unwrap(line), [line], line)

    def test_words_after_the_command_string_are_positional_arguments(self):
        # `bash -c '"$@"' _ cmd` runs its arguments, so the payload is not the whole story
        for line in ("bash -c '\"$@\"' _ %s" % BUILD, 'bash -c "%s" extra' % SERVE, "sh -c '%s' _ a b" % SERVE):
            self.assertEqual(nxmatch.unwrap(line), [line], line)

    def test_a_payload_that_ends_in_a_bare_nx_leaves_the_line_whole(self):
        for line in ('bash -c "nx"', "sh -c 'pnpm nx'", "(nx)", "( pnpm nx )", 'bash -c "cd x && ssh host pnpm nx"'):
            self.assertEqual(nxmatch.unwrap(line), [line], line)

    def test_words_that_run_here_leave_the_wrapper_whole(self):
        inner = '"%s"' % SERVE
        for line in ('ssh -o "ProxyCommand %s" host %s' % (BUILD, inner),  # an option value that runs here
                     'ssh -oProxyCommand="nx build web" host %s' % inner,
                     'ssh -B "$(%s)" host %s' % (BUILD, inner),  # `B` takes a value
                     'ssh -l nx host %s' % inner,
                     'ssh "$(%s)" %s' % (BUILD, inner),  # the host word
                     "ssh `%s` %s" % (BUILD, inner),
                     'bash -O "$(%s)" -c %s' % (BUILD, inner),  # a shell option's value
                     'ssh host -o "ProxyCommand %s" %s' % (BUILD, inner),  # OpenSSH reads options after the host
                     '(%s) > "$(%s)"' % (SERVE, BUILD),  # a redirect target that runs a command
                     '(%s) 2> >(tee >(%s))' % (SERVE, BUILD),
                     'bash -c %s > "`%s`"' % (inner, BUILD),
                     'bash -c %s <<<"nx build web"' % inner,  # an input redirection
                     'bash -c %s < in' % inner):
            self.assertEqual(nxmatch.unwrap(line), [line], line)
        self.assertEqual(nxmatch.unwrap('ssh -l user host %s' % inner), [SERVE])  # control: the same shape, no running word

    def test_a_nesting_deeper_than_four_is_left_whole(self):
        line = BUILD
        for _ in range(4):
            line = 'bash -c "%s"' % line.replace("\\", "\\\\").replace('"', '\\"')
        self.assertEqual(nxmatch.unwrap(line), [BUILD])
        deeper = 'bash -c "%s"' % line.replace("\\", "\\\\").replace('"', '\\"')
        self.assertEqual(nxmatch.unwrap(deeper), ['bash -c "%s"' % BUILD])  # the piece at the bound stays as it is


class NameLines(unittest.TestCase):
    def test_a_wrapper_beside_another_piece_is_left_whole(self):
        # the outer call can run what the payload prints or writes, so the payload is not judged alone
        line = 'bash -c "echo %s"' % BUILD
        for kept in ([line, "sh"], [line, "sh", "1"], ["x", line]):
            self.assertIn(line, nxmatch.name_lines(kept), kept)
        self.assertNotIn(line, nxmatch.name_lines([line]))  # control: alone, it is replaced by its payload's lines

    def test_a_lone_wrapper_beside_the_fragment_a_2_redirect_leaves_is_unwrapped(self):
        line = 'bash -c "%s" 2>' % SERVE  # `... 2>&1` split at `&` leaves this and a `1`
        self.assertNotIn(line, nxmatch.name_lines([line, "1"]))

    def test_a_failing_unwrap_keeps_the_lines_it_was_given(self):
        # an error costs a wait and never removes one: with the unwrap broken the lines go out as written
        line = 'bash -c "%s"' % BUILD
        with mock.patch.object(nxmatch, "unwrap", side_effect=RuntimeError("bug")):
            self.assertIn(line, nxmatch.name_lines([line]))

    def test_without_a_wrapper_the_lines_are_as_before(self):
        self.assertEqual(nxmatch.name_lines([BUILD]), [BUILD, BUILD])
        self.assertEqual(nxmatch.name_lines([BUILD], "/nonexistent"), [BUILD, BUILD])


class ShellReading(RepoCase):
    """Shapes where shlex reads a payload differently from the shell: the wrapper stays whole, so a wait is kept."""

    PAIRS = (
        # a `#` comment ends the payload, so the wrapper's redirection would sit inside it
        ("bash -c \"echo 'nx build web' # c\" > .husky/pre-commit", "echo 'nx build web' > .husky/pre-commit"),
        ("ssh host \"echo 'nx build web' # c\" > .husky/pre-commit", "echo 'nx build web' > .husky/pre-commit"),
        # ANSI-C and locale quoting, which shlex does not know
        ("bash -c $'nx build web'", "nx build web"),
        ("ssh host $'nx build web'", "nx build web"),
        ('bash -c $"nx build web"', "nx build web"),
    )

    def test_a_wrapper_whose_bare_form_waits_keeps_waiting(self):
        cwd = self.cwds["plain"]
        for line, bare in self.PAIRS:
            self.assertTrue(decides(bare, cwd), bare)
            self.assertTrue(decides(line, cwd), line)

    def test_they_are_left_whole_and_a_plain_comment_or_quote_is_not(self):
        for line, _bare in self.PAIRS:
            self.assertEqual(nxmatch.unwrap(line), [line], line)
        # controls: no redirection after a comment, and a plain quoted string, are unwrapped
        self.assertEqual(nxmatch.unwrap("(%s # c)" % SERVE), [SERVE])
        self.assertEqual(nxmatch.unwrap("bash -c 'cost is $5 for %s'" % SERVE), ["cost is $5 for " + SERVE])

    def test_a_redirection_cut_at_an_ampersand_gets_no_invented_target(self):
        self.assertEqual(nxmatch.unwrap("bash -c '%s' 2>" % BUILD), [BUILD + " 2>"])


class CallDirectory(RepoCase):
    """The payload is a command of its own, judged with the call's directory (the hooks folder is the repo's)."""

    WRITE = "bash -c \"echo '%s' > hk/pre-commit; git commit -m x\"" % BUILD

    def test_a_hook_file_written_in_a_wrapper_waits_when_the_call_directory_is_passed(self):
        self.assertTrue(decides(self.WRITE, self.cwds["hk"]))
        self.assertFalse(decides(self.WRITE, self.cwds["plain"]))  # control: a repo with no such hooks folder
        self.assertTrue(decides('bash -c "%s"' % BUILD, self.cwds["plain"]))  # control: a plain build waits either way

    def test_it_reaches_the_payload_pass(self):
        # reverted: `name_lines` not passing `cwd` to `analyse_why` for the payload judges it in the process directory
        with mock.patch.object(nxmatch, "analyse_why", wraps=nxmatch.analyse_why) as spy:
            nxmatch.name_lines(['bash -c "%s"' % BUILD], self.cwds["hk"])
        self.assertIn(self.cwds["hk"], [c.args[1] if len(c.args) > 1 else c.kwargs.get("cwd") for c in spy.call_args_list])


class Hook(HookCase, RepoCase):
    def setUp(self):
        super().setUp()
        self.on()
        self.env["STUB_WAIT"] = "held"

    def test_a_dev_server_in_a_wrapper_is_not_waited_for(self):
        self.assertEqual(self.run_hook('bash -c "true && %s"' % SERVE).returncode, 0)
        self.assertEqual(self.run_hook('bash -c "true && %s"' % BUILD).returncode, 2)  # control: the build waits

    def test_the_hooks_folder_write_in_a_wrapper_waits_with_the_payload_cwd(self):
        self.assertEqual(self.run_hook(CallDirectory.WRITE, cwd=self.cwds["hk"]).returncode, 2)
        self.assertEqual(self.run_hook(CallDirectory.WRITE, cwd=self.cwds["plain"]).returncode, 0)  # control

    def test_a_broken_unwrap_never_breaks_the_session(self):
        # the hook's own failure exits 0 or waits, it never crashes: with `unwrap` raising, the line is decided as written
        shim = os.path.join(self.root, "lib", "nxmatch.py")
        with open(shim, "a") as fh:
            fh.write("\n\ndef unwrap(line, cwd=None, depth=0):\n    raise RuntimeError('planted')\n")
        self.assertEqual(self.run_hook('bash -c "%s"' % BUILD).returncode, 2)  # a wait, which a crash (exit 0) cannot give
        served = self.run_hook('bash -c "%s"' % SERVE)  # decided as written: the payload names no listed target
        self.assertEqual(served.returncode, 0)
        self.assertNotIn("Traceback", served.stderr)


if __name__ == "__main__":
    unittest.main()

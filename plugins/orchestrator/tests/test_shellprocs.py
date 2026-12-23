"""Unit tests of `shellprocs` (the orchestrator-paradev plugin's setup-shell probe): the `ps` parse on macOS and
Linux rows, the start-second window, the worktree containment, the shell names, every idle rule (each a planted
violation of the allowed fixture), the two-sample comparison and the probe's own calls through a fake runner. The rows
copy the shape of a real macOS `ps` run under `LC_ALL=C TZ=UTC` (docs/platform-notes.md § Setup terminal facts).
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PARADEV = os.path.join(os.path.dirname(os.path.dirname(HERE)), "orchestrator-paradev")
sys.path.insert(0, os.path.join(PARADEV, "lib"))

import shellprocs

CREATED = 1797883766349   # the terminal's createdAt: 2026-12-21T20:09:26.349Z
GAP = 5000
OWN = 4242
SHELL = "55090    79262 55090 55090 Ss+  ttys045    0:00.12 Mon Dec 21 20:09:26 2026     /bin/zsh"
DAEMON = "79262        1 79262     0 Ss   ??         1:02.00 Mon Dec 21 08:00:00 2026     /usr/local/bin/node"
OWN_ROW = " 4242    40000 4242  4242 S+   ttys001    0:00.30 Mon Dec 21 21:00:00 2026     /usr/bin/python3"
OLD_SHELL = "40000    79262 40000  4242 Ss   ttys001    0:00.50 Mon Dec 21 10:00:00 2026     /bin/zsh"


def ps_text(*rows):
    return "\n".join((DAEMON, OWN_ROW, OLD_SHELL) + rows) + "\n"


def sample(*rows, **over):
    procs, bad = shellprocs.parse_ps(ps_text(*(rows or (SHELL,))))
    base = dict(procs=procs, unparsed=bad, own_seen=any(p.pid == OWN for p in procs), cwd="/wt/probe",
                holders={55090}, at=10.0)
    base.update(over)
    return shellprocs.Sample(**base)


class ParseTests(unittest.TestCase):

    def test_a_macos_row_parses_with_its_start_in_utc(self):
        procs, bad = shellprocs.parse_ps(SHELL)
        self.assertEqual(bad, 0)
        p = procs[0]
        self.assertEqual((p.pid, p.ppid, p.pgid, p.tpgid, p.stat, p.tty, p.time, p.comm),
                         (55090, 79262, 55090, 55090, "Ss+", "ttys045", "0:00.12", "/bin/zsh"))
        self.assertEqual(p.start, 1797883766)

    def test_a_linux_row_parses_with_a_negative_tpgid_and_a_padded_day(self):
        procs, bad = shellprocs.parse_ps("  812     1   812    -1 Ss   ?        00:00:01 Mon Dec  7 09:05:01 2026 sshd\n"
                                         "  900   812   900   900 Ss+  pts/0    00:00:00 Mon Dec  7 09:05:02 2026 -bash")
        self.assertEqual(bad, 0)
        self.assertEqual([(p.tpgid, p.tty, p.comm) for p in procs], [(-1, "?", "sshd"), (900, "pts/0", "-bash")])

    def test_a_row_that_does_not_parse_is_counted_and_a_blank_line_is_not(self):
        procs, bad = shellprocs.parse_ps(SHELL + "\n\n  garbage row\n")
        self.assertEqual((len(procs), bad), (1, 1))

    def test_a_name_with_a_control_character_is_cleaned(self):
        procs, _ = shellprocs.parse_ps(SHELL.replace("/bin/zsh", "/bin/zsh\x1b[2J\u202e"))
        self.assertEqual(procs[0].comm, "/bin/zsh[2J")


class WindowTests(unittest.TestCase):

    def test_the_start_seconds_whole_span_counts_at_both_edges(self):
        start = (CREATED - GAP) // 1000            # its last ms is inside the window
        self.assertTrue(shellprocs.in_window(start, CREATED, GAP))
        self.assertFalse(shellprocs.in_window(start - 1, CREATED, GAP))
        last = (CREATED + GAP) // 1000
        self.assertTrue(shellprocs.in_window(last, CREATED, GAP))
        self.assertFalse(shellprocs.in_window(last + 1, CREATED, GAP))

    def test_the_pool_takes_session_leaders_on_a_tty_in_the_window_only(self):
        procs, _ = shellprocs.parse_ps(ps_text(SHELL,
                                               SHELL.replace("55090    79262 55090", "55091    79262 55091")
                                               .replace("Ss+", "S+ "),          # not a session leader
                                               SHELL.replace("55090", "55092").replace("ttys045", "??     ")))  # no tty
        self.assertEqual([p.pid for p in shellprocs.pool(procs, CREATED, GAP)], [55090])


class InsideTests(unittest.TestCase):

    def test_containment_is_by_whole_components_and_realpath(self):
        tmp = tempfile.mkdtemp()
        tree = os.path.join(tmp, "a", "b")
        os.makedirs(os.path.join(tree, "sub"))
        os.makedirs(os.path.join(tmp, "a", "bc"))
        link = os.path.join(tmp, "link")
        os.symlink(tree, link)
        self.assertTrue(shellprocs.inside(tree, tree))
        self.assertTrue(shellprocs.inside(os.path.join(tree, "sub"), tree))
        self.assertTrue(shellprocs.inside(os.path.join(link, "sub"), tree))
        self.assertFalse(shellprocs.inside(os.path.join(tmp, "a", "bc"), tree))
        self.assertFalse(shellprocs.inside(os.path.join(tmp, "a"), tree))
        self.assertFalse(shellprocs.inside(None, tree))
        self.assertFalse(shellprocs.inside(tree, None))

    def test_shell_names(self):
        for comm in ("/bin/zsh", "-zsh", "zsh", "/bin/bash", "-bash", "/bin/sh", "/opt/homebrew/bin/fish"):
            self.assertTrue(shellprocs.is_shell(comm), comm)
        for comm in ("/usr/local/bin/node", "python3", "zshx", "", None):
            self.assertFalse(shellprocs.is_shell(comm), comm)


class IdleTests(unittest.TestCase):
    """The allowed fixture, then one planted violation per rule: each must refuse with its own reason."""

    def idle(self, s, worktree="/wt/probe"):
        return shellprocs.idle_reason(s, CREATED, GAP, worktree)

    def refused(self, text, s, **kw):
        shell, why = self.idle(s, **kw)
        self.assertIsNone(shell)
        self.assertIn(text, why)

    def test_the_idle_setup_shell_is_found(self):
        shell, why = self.idle(sample())
        self.assertIsNone(why)
        self.assertEqual(shell.pid, 55090)

    def test_no_sample_or_a_failed_ps_refuses(self):
        self.refused("not read", None)
        self.refused("could not be read (ps: denied)", shellprocs.Sample(error="ps: denied"))

    def test_a_ps_blind_to_the_callers_own_process_refuses(self):
        self.refused("own process", sample(own_seen=False))

    def test_an_unparsed_row_refuses(self):
        self.refused("1 row of the process table did not parse", sample(unparsed=1))

    def test_an_empty_pool_refuses(self):
        self.refused("0 session-leading", sample(SHELL.replace("20:09:26", "20:19:26")))

    def test_a_second_pool_member_refuses_whatever_its_cwd_or_name(self):
        other = "56000    1 56000 56000 Ss+  ttys046    0:00.01 Mon Dec 21 20:09:29 2026     /usr/local/bin/tmux"
        self.refused("2 session-leading", sample(SHELL, other))

    def test_an_unread_cwd_refuses(self):
        self.refused("cwd of process 55090 could not be read", sample(cwd=None))

    def test_a_cwd_outside_the_worktree_refuses_a_prefix_sibling_too(self):
        self.refused("not inside the worktree", sample(cwd="/elsewhere"))
        self.refused("not inside the worktree", sample(cwd="/wt/probe-other"))

    def test_a_process_that_is_not_a_shell_refuses(self):
        self.refused("not a shell", sample(SHELL.replace("/bin/zsh", "/usr/local/bin/node")))

    def test_a_foreground_job_refuses(self):
        self.refused("foreground", sample(SHELL.replace("55090 55090 Ss+", "55090 55100 Ss ")))

    def test_no_tty_foreground_group_refuses(self):
        self.refused("foreground", sample(SHELL.replace("55090 55090 Ss+", "55090     0 Ss+")))

    def test_a_child_process_refuses(self):
        child = "55100    55090 55100 55100 S    ttys099    0:00.00 Mon Dec 21 20:09:40 2026     /bin/sleep"
        self.refused("child processes (55100)", sample(SHELL, child))

    def test_another_process_on_the_shells_tty_refuses(self):
        nohup = "57000        1 57000 55090 S    ttys045    0:00.00 Mon Dec 21 20:30:00 2026     /usr/bin/python3"
        self.refused("other processes run on the shell's tty ttys045 (57000)", sample(SHELL, nohup))

    def test_unread_tty_holders_refuse(self):
        self.refused("holders of the tty ttys045 could not be read", sample(holders=None))

    def test_another_holder_of_the_tty_refuses(self):
        self.refused("held by 61000", sample(holders={55090, 61000}))

    def test_a_tty_the_shell_does_not_hold_refuses(self):
        self.refused("not held by the shell 55090", sample(holders=set()))


class DaemonTests(unittest.TestCase):
    """`daemon_reason`: the shell is the child of the one pty daemon, and anything else refuses, saying what was found."""

    def why(self, daemons, shell=SHELL):
        return shellprocs.daemon_reason(shellprocs.Sample(daemons=daemons), shellprocs.parse_ps(shell)[0][0])

    def test_the_child_of_the_one_daemon_passes(self):
        self.assertIsNone(self.why([79262]))

    def test_none_several_or_unread_refuse(self):
        self.assertIn("0 pty daemons run (none)", self.why([]))
        self.assertIn("2 pty daemons run (79262, 80000)", self.why([79262, 80000]))
        self.assertIn("could not be read", self.why(None))

    def test_another_parent_refuses(self):
        self.assertIn("the parent of the shell 55090 is process 79262, not the pty daemon 80000", self.why([80000]))
        self.assertIn("is process 1, not the pty daemon", self.why([80000], SHELL.replace("79262", "    1", 1)))


class SameIdleTests(unittest.TestCase):

    def shell(self, row=SHELL):
        return shellprocs.parse_ps(row)[0][0]

    def test_the_same_shell_with_unchanged_cpu_time_passes(self):
        self.assertIsNone(shellprocs.same_idle(self.shell(), self.shell()))

    def test_cpu_time_moved_refuses(self):
        why = shellprocs.same_idle(self.shell(), self.shell(SHELL.replace("0:00.12", "0:00.13")))
        self.assertIn("used CPU between the two samples", why)

    def test_another_pid_or_start_refuses(self):
        self.assertIn("changed", shellprocs.same_idle(self.shell(), self.shell(SHELL.replace("55090    79262",
                                                                                          "55091    79262"))))
        self.assertIn("changed", shellprocs.same_idle(self.shell(), self.shell(SHELL.replace("20:09:26", "20:09:27"))))


class FakeCall(object):
    def __init__(self, outputs):
        self.outputs = outputs
        self.cmds = []

    def __call__(self, cmd):
        self.cmds.append(cmd)
        for prefix, result in self.outputs.items():
            if tuple(cmd[:len(prefix)]) == prefix:
                code, out = result[:2]
                err = result[2] if len(result) > 2 else ("denied" if code else "")
                return subprocess.CompletedProcess(cmd, code, out, err)
        raise AssertionError("unexpected call %r" % (cmd,))


class TakeTests(unittest.TestCase):

    def outputs(self, ps=(0, None), cwd=(0, "p55090\nfcwd\nn/wt/probe\n"), holders=(0, "55090\n")):
        return {tuple(shellprocs.PS_CMD): (ps[0], ps_text(SHELL) if ps[1] is None else ps[1]),
                ("lsof", "-b", "-w", "-a", "-p", "55090"): cwd, ("lsof", "-w", "-t", "/dev/ttys045"): holders}

    def take(self, call, proc_dir="/nonexistent-proc"):
        return shellprocs.take(call, CREATED, GAP, own_pid=OWN, proc_dir=proc_dir)

    def test_one_ps_then_the_candidates_cwd_and_tty_holders_by_lsof(self):
        call = FakeCall(self.outputs())
        s = self.take(call)
        self.assertEqual(call.cmds[0][:4], ["env", "LC_ALL=C", "TZ=UTC", "ps"])
        self.assertEqual((s.cwd, s.holders, s.own_seen, s.unparsed), ("/wt/probe", {55090}, True, 0))
        self.assertIsNotNone(s.at)
        self.assertIsNone(shellprocs.idle_reason(s, CREATED, GAP, "/wt/probe")[1])

    def daemons(self, *rows, code=0):
        return self.read_daemons("\n".join(("    1 /sbin/launchd", " 4242 python3 orch-close --archive w") + rows) + "\n", code)

    def read_daemons(self, table, code=0, ps=None):
        outputs = self.outputs() if ps is None else self.outputs(ps=(0, ps))
        outputs[tuple(shellprocs.ARGS_CMD)] = (code, table)
        return shellprocs.take(FakeCall(outputs), CREATED, GAP, own_pid=OWN, proc_dir="/nonexistent-proc",
                               daemons=True).daemons

    def test_the_daemons_are_matched_on_the_script_in_their_arguments(self):
        daemon = "/A B/App.app/Contents/MacOS/App /A B/App.app/app.asar/dist/main/pty-daemon.js --socket=/tmp/s"
        self.assertEqual(self.daemons("79262 " + daemon, "80000 node x/pty-daemon.js"), [79262, 80000])
        self.assertEqual(self.daemons("79262 node not-pty-daemon.js", "80000 vi pty-daemon.jsx", "80001 (App)"), [])

    def test_a_shell_or_claude_that_only_mentions_the_script_is_no_daemon_and_anything_else_is_counted(self):
        def row(pid, comm):
            return SHELL.replace("55090", str(pid)).replace("ttys045", "??     ").replace("20:09:26", "12:00:00").replace(
                "/bin/zsh", comm)
        ps = ps_text(SHELL, row(60001, "/bin/zsh"), row(60002, "claude"), row(60003, "/usr/bin/python3"))
        rows = ["%d x -c node pty-daemon.js" % pid for pid in (60001, 60002, 60003, 60004)]
        table = "\n".join([" 4242 python3 orch-close --archive w"] + rows) + "\n"
        # 60003 names it too, and 60004 is in no first table: a daemon left out could hide the one with the newer shell
        self.assertEqual(self.read_daemons(table, ps=ps), [60003, 60004])

    def test_a_daemon_table_that_failed_or_is_not_whole_is_unread(self):
        self.assertIsNone(self.daemons(code=1))
        self.assertIsNone(self.daemons("garbage"))
        self.assertIsNone(self.read_daemons("    1 /sbin/launchd\n"))

    def test_the_daemons_are_read_only_when_asked(self):
        self.assertIsNone(self.take(FakeCall(self.outputs())).daemons)  # FakeCall raises on a call it does not know

    def test_a_failed_ps_is_an_error_sample(self):
        s = self.take(FakeCall(self.outputs(ps=(1, ""))))
        self.assertEqual(s.error, "denied")

    def test_no_single_candidate_reads_no_cwd(self):
        call = FakeCall(self.outputs(ps=(0, ps_text())))
        s = self.take(call)
        self.assertEqual(len(call.cmds), 1)
        self.assertIsNone(s.cwd)

    def test_an_lsof_failure_or_odd_output_reads_as_unknown(self):
        s = self.take(FakeCall(self.outputs(cwd=(1, ""), holders=(2, ""))))
        self.assertEqual((s.cwd, s.holders), (None, None))
        s = self.take(FakeCall(self.outputs(holders=(0, "55090\nlsof: WARNING\n"))))
        self.assertIsNone(s.holders)

    def test_the_planted_violation_the_tty_holders_are_read_without_b(self):
        # macOS lsof cannot stat a device it is given by name under -b: it prints "status error on /dev/ttysNNN" and
        # its usage, and exits 1 with nothing on stdout (seen on a real setup shell). A call that adds -b fails this.
        call = FakeCall(self.outputs())
        self.take(call)
        holders = [c for c in call.cmds if c[-1] == "/dev/ttys045"]
        self.assertEqual(holders, [["lsof", "-w", "-t", "/dev/ttys045"]])

    def test_an_lsof_exit_1_with_an_error_is_unread_and_without_one_is_nobody(self):
        s = self.take(FakeCall(self.outputs(holders=(1, "", "lsof: status error on /dev/ttys045: Resource "
                                                           "temporarily unavailable\n"))))
        self.assertIsNone(s.holders)
        self.assertIn("could not be read", shellprocs.idle_reason(s, CREATED, GAP, "/wt/probe")[1])
        s = self.take(FakeCall(self.outputs(holders=(1, "", ""))))  # lsof found no process with it open
        self.assertEqual(s.holders, set())
        self.assertIn("is not held by the shell", shellprocs.idle_reason(s, CREATED, GAP, "/wt/probe")[1])

    def test_linux_reads_the_cwd_from_proc(self):
        proc = tempfile.mkdtemp()
        os.makedirs(os.path.join(proc, "self"))
        os.makedirs(os.path.join(proc, "55090"))
        os.symlink("/wt/probe/sub", os.path.join(proc, "55090", "cwd"))
        call = FakeCall(self.outputs())
        s = self.take(call, proc_dir=proc)
        self.assertEqual(s.cwd, "/wt/probe/sub")
        self.assertFalse(any(c[:5] == ["lsof", "-b", "-w", "-a", "-p"] for c in call.cmds))

    def test_a_session_leader_on_an_agents_tty_is_left_out_only_when_asked(self):
        """The seat's own shell starts in the second the setup shell does, in the same folder."""
        seat = SHELL.replace("55090", "55190").replace("ttys045", "ttys046")
        agent = seat.replace("55190    79262", "55191    55190").replace("Ss+", "S+ ").replace("/bin/zsh", "claude")
        rows = ps_text(SHELL, seat, agent)
        call = FakeCall(self.outputs(ps=(0, rows)))
        s = shellprocs.take(call, CREATED, GAP, own_pid=OWN, proc_dir="/nonexistent-proc", skip_agents=True)
        self.assertEqual(shellprocs.idle_reason(s, CREATED, GAP, "/wt/probe")[0].pid, 55090)
        self.assertIn("2 session-leading", shellprocs.idle_reason(self.take(call), CREATED, GAP, "/wt/probe")[1])


class AgentTtyTests(unittest.TestCase):
    """`agent_tty`: the one Claude process with its cwd in the worktree and its tty's foreground; anything else is none."""

    AGENT = "60001    60000 60001 60001 S+   ttys050    0:09.00 Mon Dec 21 20:09:27 2026     claude"
    OTHER = "60011    60010 60011 60011 S+   ttys051    0:09.00 Mon Dec 21 20:09:27 2026     /opt/bin/claude"

    def find(self, *rows, cwds=None, own=OWN, worktree="/a/b", ps=0):
        cwds = {60001: "/a/b/src", 60011: "/a/bc"} if cwds is None else cwds
        text = "".join("p%d\nfcwd\nn%s\n" % kv for kv in cwds.items())
        self.call = FakeCall({("env", "LC_ALL=C", "TZ=UTC", "ps", "-U"): (ps, ps_text(*rows)), ("lsof",): (0, text)})
        return shellprocs.agent_tty(self.call, worktree, own_pid=own, proc_dir="/nonexistent-proc")

    def test_the_one_in_the_worktree_is_found_beside_one_in_a_sibling_folder(self):
        self.assertEqual(self.find(self.AGENT, self.OTHER), ("ttys050", None))
        self.assertNotIn("-E", [arg for cmd in self.call.cmds for arg in cmd])  # no process's environment is read

    def test_none_and_two_refuse(self):
        self.assertIn("0 Claude processes", self.find()[1])
        self.assertIn("0 Claude processes", self.find(self.OTHER)[1])
        both = {60001: "/a/b", 60011: "/a/b"}
        self.assertEqual(self.find(self.AGENT, self.OTHER, cwds=both)[0], None)
        self.assertIn("2 Claude processes", self.find(self.AGENT, self.OTHER, cwds=both)[1])

    def test_a_background_job_or_one_with_no_tty_is_no_candidate(self):
        self.assertIn("0 Claude", self.find(self.AGENT.replace("60001 60001 S+", "60001 60000 S "))[1])
        self.assertIn("0 Claude", self.find(self.AGENT.replace("ttys050", "??     "))[1])

    def test_an_unread_cwd_of_any_candidate_refuses(self):
        self.assertIn("cwd of Claude process 60011", self.find(self.AGENT, self.OTHER, cwds={60001: "/a/b"})[1])

    def test_the_callers_own_terminal_refuses(self):
        agent = self.AGENT.replace("ttys050", "ttys001")  # OWN_ROW's tty
        self.assertIn("this command's own terminal", self.find(agent)[1])

    def test_a_process_table_that_failed_or_is_not_whole_refuses(self):
        self.assertIn("could not be read", self.find(self.AGENT, ps=1)[1])
        self.assertIn("read whole", self.find(self.AGENT, "garbage row")[1])
        self.assertIn("read whole", self.find(self.AGENT, own=999)[1])
        self.assertIn("no worktree", self.find(self.AGENT, worktree=None)[1])


if __name__ == "__main__":
    unittest.main()

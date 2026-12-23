"""Tests for orch-inbox: the disk inbox (write, list, claim, done) and the ORCHESTRATOR address file.

The address file is line-oriented: line 1 is the bare session name, line 2 is `state: online|reseating`, and
further lines are `key: value` (ref, token, epoch, since, bound_minutes, prev_terminal). Every test runs against a
scratch records dir passed as --dir.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
CLI = os.path.join(PLUGIN, "bin", "orch-inbox")
LIB = os.path.join(PLUGIN, "lib")
sys.path.insert(0, LIB)

from orchlib import address, inbox

import envfix

EXIT_REFUSED = 3
EXIT_BOUND = 2


def iso(ts):
    return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


class InboxCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = envfix.isolate(self, self.tmp)
        self.records = os.path.join(self.tmp, "records")
        os.makedirs(self.records)
        self.inbox = os.path.join(self.records, "inbox")
        self.address = os.path.join(self.records, "ORCHESTRATOR")
        self.report = os.path.join(self.records, "report.md")  # `write --file` reads only below --dir or the records root
        with open(self.report, "w", encoding="utf-8") as fh:
            fh.write("# Report\n\nOutcome: fixture.\n")

    # --- helpers -------------------------------------------------------------------------------------------

    def cli(self, *args, expect=None, timeout=30):
        proc = subprocess.run(
            [sys.executable, CLI] + list(args[:1]) + ["--dir", self.records] + list(args[1:]),
            capture_output=True, text=True, timeout=timeout,
        )
        if expect is not None:
            self.assertEqual(proc.returncode, expect, "%r\nstdout:%s\nstderr:%s" % (args, proc.stdout, proc.stderr))
        return proc

    def address_cli(self, *args, expect=None, timeout=30):
        proc = subprocess.run(
            [sys.executable, CLI, "address", args[0], "--dir", self.records] + list(args[1:]),
            capture_output=True, text=True, timeout=timeout,
        )
        if expect is not None:
            self.assertEqual(proc.returncode, expect, "%r\nstdout:%s\nstderr:%s" % (args, proc.stdout, proc.stderr))
        return proc

    def go_online(self, token, epoch, name="orch-01", expect=0):
        return self.address_cli("set", "--token", token, "--epoch", str(epoch), "--state", "online",
                                "--name", name, expect=expect)

    def go_reseating(self, token, epoch, bound="20", expect=0, *extra):
        return self.address_cli("set", "--token", token, "--epoch", str(epoch), "--state", "reseating",
                                "--bound-minutes", bound, *extra, expect=expect)

    def write_item(self, seat="seat-a"):
        proc = self.cli("write", "--from", seat, "--file", self.report, expect=0)
        path = proc.stdout.strip()
        self.assertTrue(os.path.isabs(path), path)
        self.assertTrue(os.path.isfile(path), path)
        return path

    def listing(self):
        """`orch-inbox list` as [(kind, path, rest)]."""
        proc = self.cli("list", expect=0)
        rows = []
        for line in proc.stdout.splitlines():
            parts = line.split(" ", 2)
            rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
        return rows

    def published(self):
        """Regular files directly in inbox/, the only place a pending item lives."""
        if not os.path.isdir(self.inbox):
            return []
        return sorted(n for n in os.listdir(self.inbox)
                      if not n.startswith(".") and os.path.isfile(os.path.join(self.inbox, n)))

    def read_address(self):
        with open(self.address, encoding="utf-8") as fh:
            return fh.read()

    def address_fields(self):
        lines = self.read_address().splitlines()
        fields = {"name": lines[0]}
        for line in lines[1:]:
            key, _, value = line.partition(": ")
            fields[key] = value
        return fields

    def run_workers(self, script, count, timeout=60):
        """Start `count` copies of a Python script that wait on a shared go-file, release them together, and
        return their CompletedProcess-like results in start order."""
        go = os.path.join(self.tmp, "go")
        prelude = textwrap.dedent("""
            import os, sys, time
            sys.path.insert(0, %r)
            RECORDS = %r
            GO = %r
            while not os.path.exists(GO):
                time.sleep(0.001)
        """ % (LIB, self.records, go))
        procs = [
            subprocess.Popen([sys.executable, "-c", prelude + textwrap.dedent(script), str(i)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for i in range(count)
        ]
        time.sleep(0.3)
        with open(go, "w"):
            pass
        results = []
        for p in procs:
            out, err = p.communicate(timeout=timeout)
            results.append((p.returncode, out, err))
        return results


class WriteTests(InboxCase):
    def test_concurrent_writes_unique(self):
        # 5 processes x 10 writes, released together, with the clock frozen so every name shares one timestamp:
        # uniqueness must come from the name scheme and the no-overwrite publish, not from the clock.
        results = self.run_workers("""
            from orchlib import inbox
            inbox._utcnow = lambda: 1794971000.0
            me = sys.argv[1]
            for n in range(10):
                print(inbox.write_item(RECORDS, "seat-" + me, ("from %s #%d\\n" % (me, n)).encode()))
        """, 5)
        paths = []
        for code, out, err in results:
            self.assertEqual(code, 0, err)
            paths.extend(out.split())
        self.assertEqual(len(paths), 50)
        self.assertEqual(len(set(paths)), 50)
        self.assertEqual(len(self.published()), 50)
        bodies = set()
        for name in self.published():
            with open(os.path.join(self.inbox, name), encoding="utf-8") as fh:
                bodies.add(fh.read())
        self.assertEqual(len(bodies), 50)  # no write landed on top of another
        self.assertEqual(os.listdir(os.path.join(self.inbox, ".tmp")), [])

    def test_write_crash_leaves_no_item(self):
        # The fault fires inside the copy, after half the bytes reach the staging file: a real process death.
        results = self.run_workers("""
            from orchlib import inbox
            def dying_copy(data, fh):
                fh.write(data[: len(data) // 2])
                fh.flush()
                os._exit(9)
            inbox._copy = dying_copy
            inbox.write_item(RECORDS, "seat-a", b"0123456789" * 100)
        """, 1)
        self.assertEqual(results[0][0], 9, results[0][2])
        self.assertEqual(self.published(), [])
        self.assertEqual(self.listing(), [])
        staged = os.listdir(os.path.join(self.inbox, ".tmp"))
        self.assertEqual(len(staged), 1)  # positive control: the write really started
        self.assertEqual(os.path.getsize(os.path.join(self.inbox, ".tmp", staged[0])), 500)

    def test_publish_never_overwrites(self):
        from orchlib import inbox

        first = inbox.write_item(self.records, "seat-a", b"ORIGINAL\n")
        name = os.path.basename(first)
        # Force the next write to pick the same name first, then a fresh one.
        stamp, pid_nonce = name[len("seat-a-"):-len(".md")].split("-", 1)
        pid, nonce = pid_nonce.split("-")
        nonces = iter([nonce, "f" * len(nonce)])
        saved = (inbox._utcnow, inbox._nonce, inbox._pid)
        try:
            inbox._utcnow = lambda: inbox.parse_stamp(stamp)
            inbox._nonce = lambda: next(nonces)
            inbox._pid = lambda: int(pid)
            second = inbox.write_item(self.records, "seat-a", b"SECOND\n")
        finally:
            inbox._utcnow, inbox._nonce, inbox._pid = saved
        self.assertNotEqual(first, second)
        with open(first, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "ORIGINAL\n")
        with open(second, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "SECOND\n")
        # The primitive itself refuses an existing name and leaves both files alone.
        staged = os.path.join(self.tmp, "staged")
        with open(staged, "w", encoding="utf-8") as fh:
            fh.write("THIRD\n")
        with self.assertRaises(FileExistsError):
            inbox.publish(staged, first)
        with open(first, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "ORIGINAL\n")
        self.assertTrue(os.path.exists(staged))


class AddressTests(InboxCase):
    def test_address_set_cas_refuses_stale_epoch(self):
        self.go_online("t1", 0)
        fields = self.address_fields()
        self.assertEqual(self.read_address().splitlines()[:2], ["orch-01", "state: online"])
        self.assertEqual((fields["token"], fields["epoch"]), (address.token_hash("t1"), "1"))
        before = self.read_address()
        # Stale expected epoch: refused, file byte-identical.
        self.go_online("t2", 0, name="orch-02", expect=EXIT_REFUSED)
        self.go_reseating("t1", 0, expect=EXIT_REFUSED)
        self.assertEqual(self.read_address(), before)
        # Current epoch: a new token going online increments it.
        self.go_online("t2", 1, name="orch-02")
        self.assertEqual(self.address_fields()["epoch"], "2")
        # Two setters racing on the same expected epoch: exactly one wins.
        results = self.run_workers("""
            from orchlib import address
            me = sys.argv[1]
            try:
                address.set_state(RECORDS, token="race-" + me, expected_epoch=2, state="online", name="orch-" + me)
                print("won")
            except address.Refused:
                print("refused")
        """, 6)
        outcomes = sorted(out.strip() for code, out, err in results)
        self.assertEqual(outcomes, ["refused"] * 5 + ["won"], [r[2] for r in results])
        self.assertEqual(self.address_fields()["epoch"], "3")

    def test_get_omits_the_token_and_holder_answers_for_one_you_present(self):
        # `get` is what every seat runs before a send, so it never prints the fencing token. A caller that holds a
        # token asks `get --token <t>` and reads `holder: yes|no`.
        self.address_cli("set", "--token", "secret-t1", "--epoch", "0", "--state", "online", "--name", "orch-01",
                         "--ref", "a1b2c3", expect=0)
        out = self.address_cli("get", expect=0).stdout
        self.assertNotIn("token", out)
        self.assertNotIn("secret-t1", out)
        self.assertNotIn("holder", out)
        for line in ("name: orch-01", "state: online", "ref: a1b2c3", "epoch: 1"):
            self.assertIn(line, out)
        yes = self.address_cli("get", "--token", "secret-t1", expect=0).stdout
        self.assertIn("holder: yes", yes.splitlines())
        self.assertNotIn("secret-t1", yes)
        no = self.address_cli("get", "--token", "someone-else", expect=0).stdout
        self.assertIn("holder: no", no.splitlines())
        for text in (yes, no):  # the rest of the output is the same either way
            for line in ("name: orch-01", "state: online", "ref: a1b2c3", "epoch: 1"):
                self.assertIn(line, text)
        self.assertNotIn("someone-else", no)
        # Still the holder while reseating: `holder` is about the token, `state` says what it may do.
        self.go_reseating("secret-t1", 1)
        both = self.address_cli("get", "--token", "secret-t1", expect=0).stdout
        self.assertIn("holder: yes", both.splitlines())
        self.assertIn("state: reseating", both.splitlines())

    def test_a_holder_line_smuggled_into_the_file_cannot_be_the_last_one(self):
        self.address_cli("set", "--token", "t1", "--epoch", "0", "--state", "online", "--name", "orch-01", expect=0)
        with open(self.address, "a", encoding="utf-8") as fh:
            fh.write("holder: yes\n")
        lines = self.address_cli("get", "--token", "not-t1", expect=0).stdout.splitlines()
        self.assertEqual([l for l in lines if l.startswith("holder:")][-1], "holder: no")

    def test_wait_online_never_sleeps_past_the_bound(self):
        from orchlib import address
        self.address_cli("set", "--token", "t1", "--epoch", "0", "--state", "online", "--name", "orch-01", expect=0)
        self.address_cli("set", "--token", "t1", "--epoch", "1", "--state", "reseating", "--bound-minutes", "1",
                         expect=0)
        now = [time.time()]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds
        self.assertEqual(address.wait_online(self.records, interval=86400, clock=lambda: now[0], sleep=sleep), 2)
        self.assertLessEqual(max(slept), 61)  # one interval of 86400 s would be a day past the bound
        self.assertLess(sum(slept), 120)

    def test_get_token_on_a_tokenless_or_missing_address(self):
        self.address_cli("get", "--token", "t1", expect=1)  # no file: still exit 1
        with open(self.address, "w", encoding="utf-8") as fh:
            fh.write("orchestrator-old\n")
        out = self.address_cli("get", "--token", "t1", expect=0).stdout
        self.assertIn("holder: no", out.splitlines())
        self.assertIn("legacy: true", out.splitlines())

    def test_legacy_one_line_file_upgrades(self):
        with open(self.address, "w", encoding="utf-8") as fh:
            fh.write("orchestrator-old\n")
        out = self.address_cli("get", expect=0).stdout
        self.assertIn("name: orchestrator-old", out)
        self.assertIn("legacy: true", out)
        self.go_reseating("t1", 0, expect=EXIT_REFUSED)  # no token to match yet
        self.go_online("t1", 0, name="orchestrator-new")
        lines = self.read_address().splitlines()
        self.assertEqual(lines[:2], ["orchestrator-new", "state: online"])
        self.assertEqual(self.address_fields()["epoch"], "1")
        self.assertNotIn("legacy: true", self.address_cli("get", expect=0).stdout)

    def test_ref_line_pins_the_session(self):
        # Set with a ref: it lands on its own line, `get` prints it, and the name stays on line 1.
        self.address_cli("set", "--token", "t1", "--epoch", "0", "--state", "online", "--name", "orch-01",
                         "--ref", "a1b2c3", expect=0)
        self.assertEqual(self.read_address().splitlines()[0], "orch-01")
        self.assertEqual(self.address_fields()["ref"], "a1b2c3")
        self.assertIn("ref: a1b2c3", self.address_cli("get", expect=0).stdout)
        # The holder's own later sets keep it.
        self.go_reseating("t1", 1)
        self.assertEqual(self.address_fields()["ref"], "a1b2c3")
        # A new holder going online without a ref drops the old one: a ref names one session, never its successor.
        self.go_online("t2", 1, name="orch-02")
        self.assertNotIn("ref", self.address_fields())
        self.assertNotIn("ref:", self.address_cli("get", expect=0).stdout)
        self.address_cli("set", "--token", "t3", "--epoch", "2", "--state", "online", "--name", "orch-03",
                         "--ref", "d4e5f6", expect=0)
        self.assertEqual(self.address_fields()["ref"], "d4e5f6")
        # A ref is one bare token: no brackets, no spaces. Refused as bad input, file byte-identical.
        before = self.read_address()
        for bad in ("[d4e5f6]", "d4 e5", ""):
            with self.subTest(ref=bad):
                self.address_cli("set", "--token", "t3", "--epoch", "3", "--state", "online", "--ref", bad,
                                 expect=2)
                self.assertEqual(self.read_address(), before)

    def test_wait_online_exit_codes(self):
        # Online: returns at once.
        self.go_online("t1", 0)
        self.address_cli("wait-online", "--interval", "0.05", expect=0, timeout=10)
        # Reseating past its bound: exit 2 (the seat escalates to its human).
        self.go_reseating("t1", 1, "1")
        lines = [l for l in self.read_address().splitlines() if not l.startswith("since: ")]
        with open(self.address, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines + ["since: " + iso(time.time() - 120)]) + "\n")
        self.address_cli("wait-online", "--interval", "0.05", expect=EXIT_BOUND, timeout=10)
        # Reseating within its bound, then a successor goes online: exit 0, and only after the change.
        self.go_reseating("t1", 1, "5")
        waiter = subprocess.Popen(
            [sys.executable, CLI, "address", "wait-online", "--dir", self.records, "--interval", "0.05"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        time.sleep(0.5)
        self.assertIsNone(waiter.poll(), "wait-online returned while still reseating")
        self.go_online("t2", 1, name="orch-02")
        _, err = waiter.communicate(timeout=10)
        self.assertEqual(waiter.returncode, 0, err)
        # No address file at all: nobody to wait for, so escalate.
        os.remove(self.address)
        self.address_cli("wait-online", "--interval", "0.05", expect=EXIT_BOUND, timeout=10)

    def test_wait_online_interval_must_be_a_positive_number(self):
        # Under reseating the interval is slept between reads: a negative or non-finite one crashed with a traceback,
        # and 0 spun the CPU without end. Each is a usage error (exit 2) that names the option.
        self.go_online("t1", 0)
        self.go_reseating("t1", 1, "5")
        for bad in ("0", "-1", "nan", "inf", "86401", "abc"):
            with self.subTest(interval=bad):
                proc = self.address_cli("wait-online", "--interval", bad, expect=2, timeout=5)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn("--interval", proc.stderr)
        # The check is on the input, not on the state: online returns at once, yet a bad interval is still refused.
        self.go_online("t2", 1, name="orch-02")
        proc = self.address_cli("wait-online", "--interval", "0", expect=2, timeout=5)
        self.assertIn("--interval", proc.stderr)
        self.address_cli("wait-online", "--interval", "0.05", expect=0, timeout=5)
        self.go_reseating("t2", 2, "5")
        # Control: a positive interval, up to a day, is accepted and still waits while reseating.
        for good in ("0.05", "86400"):
            with self.subTest(interval=good):
                waiter = subprocess.Popen(
                    [sys.executable, CLI, "address", "wait-online", "--dir", self.records, "--interval", good],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                time.sleep(0.5)
                self.assertIsNone(waiter.poll(), "wait-online returned while still reseating")
                waiter.kill()
                waiter.communicate(timeout=10)


class ClaimTests(InboxCase):
    def test_claim_moves_once(self):
        self.go_online("t1", 0)
        item = self.write_item()
        results = self.run_workers("""
            from orchlib import inbox
            try:
                print(inbox.claim(RECORDS, %r, "t1"))
            except inbox.address.Refused as exc:
                print("refused")
        """ % item, 8)
        winners = [out.strip() for code, out, err in results if out.strip() != "refused"]
        self.assertEqual(len(winners), 1, [r[2] for r in results])
        self.assertEqual(winners[0], os.path.join(self.inbox, "claimed", "1", os.path.basename(item)))
        self.assertEqual(self.published(), [])
        found = [os.path.join(d, n) for d, _, ns in os.walk(self.inbox) for n in ns if n == os.path.basename(item)]
        self.assertEqual(found, [winners[0]])

    def test_claiming_a_peer_item_prints_its_origin(self):
        self.go_online("t1", 0)
        item = inbox.write_item(self.records, "peer-some-domain", b"# Finding\n")
        lines = self.cli("claim", item, "--token", "t1", expect=0).stdout.splitlines()
        self.assertEqual(lines[0], os.path.join(self.inbox, "claimed", "1", os.path.basename(item)))
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[1].startswith("origin: peer item named as from some-domain "), lines[1])

    def test_claiming_a_seat_item_prints_only_the_path(self):
        self.go_online("t1", 0)
        item = self.write_item()
        out = self.cli("claim", item, "--token", "t1", expect=0).stdout
        self.assertEqual(out.splitlines(), [os.path.join(self.inbox, "claimed", "1", os.path.basename(item))])

    def test_claim_refused_for_stale_token(self):
        self.go_online("t1", 0)
        item = self.write_item()
        # Under reseating, no token may claim, not even the holder's own.
        self.go_reseating("t1", 1)
        self.cli("claim", item, "--token", "t1", expect=EXIT_REFUSED)
        # A successor goes online: the old token is stale.
        self.go_online("t2", 1, name="orch-02")
        self.cli("claim", item, "--token", "t1", expect=EXIT_REFUSED)
        self.cli("claim", item, "--token", "nobody", expect=EXIT_REFUSED)
        self.assertEqual(self.published(), [os.path.basename(item)])  # refusals moved nothing
        claimed = self.cli("claim", item, "--token", "t2", expect=0).stdout.strip()
        self.assertEqual(claimed, os.path.join(self.inbox, "claimed", "2", os.path.basename(item)))
        # done is gated the same way.
        self.cli("done", claimed, "--token", "t1", expect=EXIT_REFUSED)
        done = self.cli("done", claimed, "--token", "t2", expect=0).stdout.strip()
        self.assertEqual(done, os.path.join(self.inbox, "done", os.path.basename(item)))

    def test_claimed_item_not_relisted(self):
        self.go_online("t1", 0)
        first = self.write_item("seat-a")
        second = self.write_item("seat-b")
        self.assertEqual([r[1] for r in self.listing()], [first, second])  # oldest first
        self.assertEqual({r[0] for r in self.listing()}, {"pending"})
        self.cli("claim", first, "--token", "t1", expect=0)
        rows = self.listing()
        self.assertEqual(rows, [("pending", second, "")])
        # A second claimer with the same view gets nothing for the claimed item.
        self.cli("claim", first, "--token", "t1", expect=EXIT_REFUSED)
        # A done item never comes back either.
        self.cli("done", first, "--token", "t1", expect=0)
        self.assertEqual(self.listing(), [("pending", second, "")])
        self.cli("claim", first, "--token", "t1", expect=EXIT_REFUSED)

    def test_crash_after_claim_resurfaces_for_reconcile(self):
        self.go_online("t1", 0)
        item = self.write_item()
        claimed = self.cli("claim", item, "--token", "t1", expect=0).stdout.strip()
        # The holder dies here, without `done`. Its own epoch doesn't relist the item...
        self.assertEqual(self.listing(), [])
        # ...but once a successor is online, the item comes back flagged for reconciliation.
        self.go_online("t2", 1, name="orch-02")
        self.assertEqual(self.listing(), [("reconcile", claimed, "epoch=1")])
        # The successor can take it over (re-claim into its epoch) and finish it.
        reclaimed = self.cli("claim", claimed, "--token", "t2", expect=0).stdout.strip()
        self.assertEqual(reclaimed, os.path.join(self.inbox, "claimed", "2", os.path.basename(item)))
        self.assertEqual(self.listing(), [])
        self.cli("done", reclaimed, "--token", "t2", expect=0)
        self.assertEqual(os.listdir(os.path.join(self.inbox, "done")), [os.path.basename(item)])

    def test_interleaved_sets_and_claims_under_lock(self):
        # One process walks the address through 10 successive tokens (online, reseating, next online...), one
        # seat keeps writing fresh items, and 5 claimers keep claiming whatever `list` shows with every token.
        # Invariants: nothing reaches claimed/ or done/ while the address is reseating (writes may go on; a claim
        # checked against the address outside the lock would still land then); an item claimed with token k lands in claimed/k;
        # nothing is lost or duplicated; the CAS chain ends at epoch 10.
        self.go_online("tok-1", 0)
        stop = os.path.join(self.tmp, "stop")
        script = """
            import json
            from orchlib import address, inbox
            me = int(sys.argv[1])
            STOP = %r
            def tree():
                with address.locked(RECORDS, shared=True):
                    return sorted(os.path.relpath(os.path.join(d, n), RECORDS)
                                  for sub in ("claimed", "done")
                                  for d, _, ns in os.walk(os.path.join(RECORDS, "inbox", sub)) for n in ns)
            if me == 0:
                moved = 0
                for k in range(1, 10):
                    time.sleep(0.05)
                    address.set_state(RECORDS, token="tok-%%d" %% k, expected_epoch=k, state="reseating",
                                      bound_minutes=5)
                    before = tree()
                    time.sleep(0.05)
                    moved += before != tree()
                    address.set_state(RECORDS, token="tok-%%d" %% (k + 1), expected_epoch=k, state="online",
                                      name="orch-%%d" %% (k + 1))
                time.sleep(0.05)
                open(STOP, "w").close()
                print("setter-done moved-during-reseating=%%d" %% moved)
            elif me == 1:
                written = []
                while not os.path.exists(STOP):
                    written.append(inbox.write_item(RECORDS, "seat-w", b"report\\n"))
                    time.sleep(0.002)
                print(json.dumps(written))
            else:
                wins = []
                while not os.path.exists(STOP):
                    for kind, path, _ in inbox.list_items(RECORDS):
                        for k in range(10, 0, -1):
                            try:
                                wins.append([k, inbox.claim(RECORDS, path, "tok-%%d" %% k)])
                                break
                            except address.Refused:
                                pass
                print(json.dumps(wins))
        """ % stop
        results = self.run_workers(script, 7, timeout=120)
        for code, _out, err in results:
            self.assertEqual(code, 0, err)
        self.assertEqual(results[0][1].strip(), "setter-done moved-during-reseating=0")
        import json
        written = json.loads(results[1][1])
        wins = [w for _, out, _ in results[2:] for w in json.loads(out)]
        for k, path in wins:
            self.assertEqual(os.path.basename(os.path.dirname(path)), str(k), (k, path))
        names = sorted(os.path.basename(i) for i in written)
        found = sorted(n for d, _, ns in os.walk(self.inbox) if os.sep + ".tmp" not in d + os.sep for n in ns)
        self.assertEqual(found, names)  # every item exists exactly once
        # Positive control: claims really interleaved with the walk, so the lock had something to order.
        self.assertGreater(len({k for k, _ in wins}), 5, sorted({k for k, _ in wins}))
        self.assertEqual(self.address_fields()["epoch"], "10")
        self.assertEqual(self.address_fields()["token"], address.token_hash("tok-10"))

    def test_done_refuses_an_older_epochs_claim_until_reclaimed(self):
        # A `reconcile` row is claimed into the current epoch before it is marked done, as the skill says.
        self.go_online("t1", 0)
        item = self.write_item()
        old_claim = self.cli("claim", item, "--token", "t1", expect=0).stdout.strip()
        self.go_online("t2", 1, name="orch-02")
        proc = self.cli("done", old_claim, "--token", "t2", expect=EXIT_REFUSED)
        self.assertIn("claim it", proc.stderr)
        self.assertTrue(os.path.isfile(old_claim))  # the refusal moved nothing
        reclaimed = self.cli("claim", old_claim, "--token", "t2", expect=0).stdout.strip()
        self.cli("done", reclaimed, "--token", "t2", expect=0)  # positive control: the claimed path finishes
        self.assertEqual(os.listdir(os.path.join(self.inbox, "done")), [os.path.basename(item)])


class ReviewFixTests(InboxCase):
    def test_new_holder_must_name_itself(self):
        # A name names one session, like a ref: a new token going online never inherits its predecessor's name.
        self.go_online("t1", 0)
        before = self.read_address()
        proc = self.address_cli("set", "--token", "t2", "--epoch", "1", "--state", "online", expect=2)
        self.assertIn("--name", proc.stderr)
        self.assertEqual(self.read_address(), before)
        # The holder's own sets may still leave it off.
        self.address_cli("set", "--token", "t1", "--epoch", "1", "--state", "online", expect=0)
        self.assertEqual(self.read_address().splitlines()[0], "orch-01")

    def test_reseating_holder_never_goes_back_online(self):
        # Once `reseating` is written, a successor may be booting: the old token can't reclaim `online` (that would
        # leave two sessions acting at one epoch), and nor can a successor that reused it. Only a new token can.
        self.go_online("t1", 0)
        self.go_reseating("t1", 1)
        before = self.read_address()
        proc = self.address_cli("set", "--token", "t1", "--epoch", "1", "--state", "online", expect=EXIT_REFUSED)
        self.assertIn("new token", proc.stderr)
        self.assertEqual(self.read_address(), before)
        self.go_online("t2", 1, name="orch-02")  # positive control: a new token goes online at the next epoch
        self.assertEqual((self.address_fields()["token"], self.address_fields()["epoch"]), (address.token_hash("t2"), "2"))
        # The holder's own online -> online set is unaffected.
        self.address_cli("set", "--token", "t2", "--epoch", "2", "--state", "online", expect=0)

    def test_reseating_replaces_prev_terminal(self):
        # prev_terminal names the terminal of the session that set this reseating, never an earlier one.
        self.go_online("t1", 0)
        self.go_reseating("t1", 1, "20", 0, "--prev-terminal", "term-1")
        self.assertEqual(self.address_fields()["prev_terminal"], "term-1")
        self.go_online("t2", 1, name="orch-02")
        self.assertEqual(self.address_fields()["prev_terminal"], "term-1")  # the successor can still re-read it
        self.go_reseating("t2", 2)  # the human path: no --prev-terminal
        self.assertNotIn("prev_terminal", self.address_fields())
        self.assertNotIn("prev_terminal", self.address_cli("get", expect=0).stdout)

    def test_new_token_online_over_online_clears_prev_terminal(self):
        # A boot over `online` (a clear or a restart) is not a hand-over: the earlier reseating's terminal must not
        # outlive the hand-over it was written for (orch-own-workspace's hand-over path reads it).
        self.go_online("t1", 0)
        self.go_reseating("t1", 1, "20", 0, "--prev-terminal", "term-1")
        self.go_online("t2", 1, name="orch-02")  # over reseating: kept (the hand-over itself)
        self.assertEqual(self.address_fields()["prev_terminal"], "term-1")
        self.address_cli("set", "--token", "t2", "--epoch", "2", "--state", "online", "--name", "orch-02", expect=0)
        self.assertEqual(self.address_fields()["prev_terminal"], "term-1")  # the holder's own set keeps it
        self.go_online("t3", 2, name="orch-03")  # a new token over online
        self.assertNotIn("prev_terminal", self.address_cli("get", expect=0).stdout)
        self.go_online("t4", 3, name="orch-04")
        self.assertNotIn("prev_terminal", self.address_cli("get", expect=0).stdout)

    def test_new_token_online_over_online_keeps_an_explicit_prev_terminal(self):
        self.go_online("t1", 0)
        self.address_cli("set", "--token", "t2", "--epoch", "1", "--state", "online", "--name", "orch-02",
                         "--prev-terminal", "term-9", expect=0)
        self.assertEqual(self.address_fields()["prev_terminal"], "term-9")

    def backdate_handover(self, value="2020-01-01T00:00:00Z"):
        """Rewrite the address file's handover_since line in place (a stand-in for time passing)."""
        path = os.path.join(self.records, "ORCHESTRATOR")
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        self.assertTrue([l for l in lines if l.startswith("handover_since:")], lines)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join("handover_since: %s" % value if l.startswith("handover_since:") else l for l in lines))

    def test_handover_since_is_stamped_by_a_new_token_online_over_a_reseating(self):
        self.go_online("t1", 0)
        self.assertNotIn("handover_since", self.address_fields())
        self.go_reseating("t1", 1, "20", 0, "--prev-terminal", "term-1")
        self.assertNotIn("handover_since", self.address_fields())  # the reseating write does not stamp it
        self.go_online("t2", 1, name="orch-02")
        fields = self.address_fields()
        self.assertEqual(fields["handover_since"], fields["since"])
        self.assertRegex(fields["handover_since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIn("handover_since: %s" % fields["since"], self.address_cli("get", expect=0).stdout)

    def test_handover_since_is_stamped_over_a_reseating_with_no_prev_terminal_too(self):
        self.go_online("t1", 0)
        self.go_reseating("t1", 1)
        self.go_online("t2", 1, name="orch-02")
        self.assertIn("handover_since", self.address_fields())

    def test_handover_since_is_moved_by_no_other_write(self):
        self.go_online("t1", 0)
        self.go_reseating("t1", 1, "20", 0, "--prev-terminal", "term-1")
        self.go_online("t2", 1, name="orch-02")
        self.backdate_handover()
        old = self.address_fields()["since"]
        # the holder's own online set, its rename, and a later reseating set
        self.address_cli("set", "--token", "t2", "--epoch", "2", "--state", "online", "--bound-minutes", "30", expect=0)
        self.assertEqual(self.address_fields()["handover_since"], "2020-01-01T00:00:00Z")
        self.address_cli("rename", "--token", "t2", "--name", "orch-02b", expect=0)
        self.assertEqual(self.address_fields()["handover_since"], "2020-01-01T00:00:00Z")
        self.go_reseating("t2", 2, "20", 0, "--prev-terminal", "term-2")
        fields = self.address_fields()
        self.assertEqual(fields["handover_since"], "2020-01-01T00:00:00Z")
        self.assertEqual(fields["prev_terminal"], "term-2")
        self.assertNotEqual(fields["since"], "2020-01-01T00:00:00Z")
        self.assertTrue(old)

    def test_handover_since_is_dropped_with_prev_terminal_by_a_boot_over_a_non_reseating_address(self):
        self.go_online("t1", 0)
        self.go_reseating("t1", 1, "20", 0, "--prev-terminal", "term-1")
        self.go_online("t2", 1, name="orch-02")
        self.assertIn("handover_since", self.address_fields())
        self.go_online("t3", 2, name="orch-03")  # a clear: a new token over online
        fields = self.address_fields()
        self.assertNotIn("handover_since", fields)
        self.assertNotIn("prev_terminal", fields)

    def test_handover_since_is_dropped_by_a_boot_that_passes_its_own_prev_terminal(self):
        """An explicit prev_terminal over a non-reseating address is kept, but no hand-over time backs it."""
        self.go_online("t1", 0)
        self.go_reseating("t1", 1)
        self.go_online("t2", 1, name="orch-02")
        self.address_cli("set", "--token", "t3", "--epoch", "2", "--state", "online", "--name", "orch-03",
                         "--prev-terminal", "term-9", expect=0)
        fields = self.address_fields()
        self.assertEqual(fields["prev_terminal"], "term-9")
        self.assertNotIn("handover_since", fields)

    def test_handover_since_survives_a_file_without_it(self):
        """An address file written before the field parses, renders and takes sets unchanged."""
        self.go_online("t1", 0)
        self.assertNotIn("handover_since", self.address_fields())
        self.address_cli("set", "--token", "t1", "--epoch", "1", "--state", "online", expect=0)
        self.assertNotIn("handover_since", self.address_fields())

    def test_write_reads_a_file_only_below_the_folder_or_the_records_root(self):
        outside = os.path.join(self.tmp, "outside.md")
        with open(outside, "w") as fh:
            fh.write("not for the inbox\n")
        link = os.path.join(self.records, "link.md")
        os.symlink(outside, link)
        self.cli("write", "--from", "seat-a", "--file", self.report, expect=2)  # no address yet: no records folder
        self.go_online("t1", 0)
        for path in (outside, link, os.path.join(self.records, "..", "outside.md")):
            with self.subTest(path=path):
                proc = self.cli("write", "--from", "seat-a", "--file", path, expect=2)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
                self.assertIn("records folder or under the records root", proc.stderr)
        self.assertEqual(self.published(), [])
        self.write_item("seat-a")  # control: the report inside the folder publishes
        self.assertEqual(len(self.published()), 1)

    def test_seat_name_with_a_trailing_newline_is_refused(self):
        for bad in ("seat-a\n", "seat-a\r\n", ""):
            with self.subTest(seat=bad):
                proc = self.cli("write", "--from", bad, "--file", self.report, expect=2)
                self.assertIn("--from must be letters", proc.stderr)  # refused for the name, before the file is read
        self.assertEqual(self.published(), [])
        self.go_online("t1", 0)
        self.write_item("seat-a")  # positive control: the same name without the newline publishes
        self.assertEqual(len(self.published()), 1)

    def test_failed_publish_removes_the_staged_file(self):
        from orchlib import inbox

        def refuse(staged, final):
            raise PermissionError(1, "Operation not permitted")

        saved = inbox.publish
        inbox.publish = refuse
        try:
            with self.assertRaises(PermissionError):
                inbox.write_item(self.records, "seat-a", b"report\n")
        finally:
            inbox.publish = saved
        self.assertEqual(os.listdir(os.path.join(self.inbox, ".tmp")), [])
        self.assertEqual(self.published(), [])
        # Name exhaustion cleans up too.
        saved = inbox.publish, inbox.PUBLISH_ATTEMPTS

        def taken(staged, final):
            raise FileExistsError(17, "File exists")

        inbox.publish, inbox.PUBLISH_ATTEMPTS = taken, 3
        try:
            with self.assertRaises(inbox.address.BadInput):
                inbox.write_item(self.records, "seat-a", b"report\n")
        finally:
            inbox.publish, inbox.PUBLISH_ATTEMPTS = saved
        self.assertEqual(os.listdir(os.path.join(self.inbox, ".tmp")), [])
        self.assertEqual(len(inbox.write_item(self.records, "seat-a", b"ok\n")) > 0, True)  # control: still writes


    # --- the session key and the shared bound check (open questions) ---------------------------------

    def set_with_session(self, token, epoch, name="orch-01", session="abc-123", state="online", expect=0):
        args = ["set", "--token", token, "--epoch", str(epoch), "--state", state, "--name", name]
        if session is not None:
            args += ["--session", session]
        return self.address_cli(*args, expect=expect)

    def test_set_online_records_session(self):
        self.set_with_session("t1", 0)
        self.assertEqual(self.address_fields()["session"], "abc-123")
        self.assertIn("session: abc-123", self.address_cli("get", expect=0).stdout)
        # control: a set without --session writes no session line
        self.set_with_session("t2", 1, name="orch-02", session=None)
        self.assertNotIn("session", self.address_fields())

    def test_new_holder_drops_old_session(self):
        self.set_with_session("t1", 0)
        self.set_with_session("t2", 1, name="orch-02", session=None)
        # line-wise: the outgoing session is kept as `prev_session:`, which holds the substring
        for text in (self.read_address(), self.address_cli("get", expect=0).stdout):
            self.assertFalse([l for l in text.splitlines() if l.startswith("session:")])
            self.assertIn("prev_session: abc-123", text.splitlines())

    def test_hand_over_by_a_holder_with_no_session_drops_the_old_prev_session(self):
        # Y (abc-123) hands over to S, who goes online with no --session; S hands over to B. B's predecessor is S,
        # who named no session, so Y's id must not stay as B's prev_session.
        self.set_with_session("t1", 0)
        self.go_reseating("t1", 1)
        self.set_with_session("t2", 1, name="orch-02", session=None)
        self.assertEqual(self.address_fields()["prev_session"], "abc-123")  # control: S's predecessor is Y
        self.go_reseating("t2", 2)
        self.set_with_session("t3", 2, name="orch-03", session="ghi-789")
        self.assertNotIn("prev_session", self.address_fields())
        # control: a hand-over by a holder that named a session records that session
        self.go_reseating("t3", 3)
        self.set_with_session("t4", 3, name="orch-04", session="jkl-000")
        self.assertEqual(self.address_fields()["prev_session"], "ghi-789")

    def test_holder_reset_keeps_session(self):
        self.set_with_session("t1", 0)
        self.address_cli("set", "--token", "t1", "--epoch", "1", "--state", "online", expect=0)
        self.assertEqual(self.address_fields()["session"], "abc-123")
        self.set_with_session("t1", 1, session="def-456")  # control: a new value replaces it
        self.assertEqual(self.address_fields()["session"], "def-456")

    def test_reseating_keeps_session(self):
        self.set_with_session("t1", 0)
        self.go_reseating("t1", 1)
        self.assertEqual(self.address_fields()["session"], "abc-123")

    def test_session_with_space_is_bad_input(self):
        self.set_with_session("t1", 0, session="a b", expect=2)
        self.assertFalse(os.path.exists(self.address))
        self.set_with_session("t1", 0, session="ab")  # control: a bare token is accepted
        self.assertEqual(self.address_fields()["session"], "ab")

    def test_old_holder_unknown_session_line_dropped_by_new_holder(self):
        # A holder at an older version kept `session:` as an unknown key; a new holder passing none drops it.
        self.go_online("t1", 0)
        with open(self.address, "a", encoding="utf-8") as fh:
            fh.write("session: OLD-SESSION\n")
        self.assertIn("session: OLD-SESSION", self.address_cli("get", expect=0).stdout)
        self.go_online("t2", 1, name="orch-02")
        lines = self.read_address().splitlines()
        self.assertNotIn("session: OLD-SESSION", lines)  # the holder's session is dropped...
        self.assertIn("prev_session: OLD-SESSION", lines)  # ...and kept as the outgoing holder's

    def test_bound_passed(self):
        from orchlib import address

        self.go_online("t1", 0)
        self.go_reseating("t1", 1, bound="10")
        addr = address.read(self.records)
        since = address.parse_since(addr["since"])
        self.assertIs(address.bound_passed(addr, self.records, clock=lambda: since + 9 * 60), False)
        self.assertIs(address.bound_passed(addr, self.records, clock=lambda: since + 10 * 60 + 1), True)
        addr["bound_minutes"] = None
        self.assertIsNone(address.bound_passed(addr, self.records))  # no bound to judge
        self.assertIs(address.bound_passed(addr, self.records, bound_minutes=1, clock=lambda: since + 120), True)
        addr["since"] = None  # falls back to the file's mtime
        mtime = os.path.getmtime(self.address)
        self.assertIs(address.bound_passed(addr, self.records, bound_minutes=1, clock=lambda: mtime + 61), True)

    def test_stalled_only_for_a_reseating_past_its_bound(self):
        from orchlib import address

        self.go_online("t1", 0)
        self.go_reseating("t1", 1, bound="10")
        addr = address.read(self.records)
        since = address.parse_since(addr["since"])
        self.assertIsNone(address.stalled(addr, self.records, clock=lambda: since + 10 * 60))  # at the bound: not past
        self.assertEqual(address.stalled(addr, self.records, clock=lambda: since + 10 * 60 + 1), (since, 10))
        online = dict(addr, state="online")  # the same times on another state: nobody is reseating
        self.assertIsNone(address.stalled(online, self.records, clock=lambda: since + 86400))
        self.assertIsNone(address.stalled(dict(addr, bound_minutes=None), self.records, clock=lambda: since + 86400))
        mtime = os.path.getmtime(self.address)  # no `since`: the file's mtime, as the bound arithmetic reads it
        self.assertEqual(address.stalled({"state": "reseating", "since": None, "bound_minutes": 1}, self.records,
                                         clock=lambda: mtime + 61), (mtime, 1))

    def test_stalled_never_judges_a_bound_that_is_not_a_sane_minute_count(self):
        from orchlib import address

        self.go_online("t1", 0)
        self.go_reseating("t1", 1, bound="10")
        addr = address.read(self.records)
        later = address.parse_since(addr["since"]) + 86400
        for bound in (0, -5, 10 ** 400):  # another effort's file: a hand edit, or a value too large to add to a time
            with self.subTest(bound=bound if bound < 10 ** 6 else "huge"):
                self.assertIsNone(address.stalled(dict(addr, bound_minutes=bound), self.records, clock=lambda: later))
        self.assertIsNotNone(address.stalled(addr, self.records, clock=lambda: later))  # control: the sane bound

    def test_past_bound_text_shows_only_a_since_that_parses(self):
        from orchlib import address

        self.assertEqual(address.past_bound_text("2026-12-03T10:00:00Z", 20),
                         "reseating since 2026-12-03T10:00:00Z, past its 20-minute bound")
        for unparsed in (None, "", "yesterday \x1b[31m"):  # another effort's raw text is never printed
            self.assertEqual(address.past_bound_text(unparsed, 20), "reseating since (file mtime), past its 20-minute bound")

    def test_publish_data_stages_publishes_and_cleans_up(self):
        from orchlib import inbox

        tmp, final = os.path.join(self.tmp, "t"), os.path.join(self.tmp, "f")
        os.makedirs(final)
        path = inbox.publish_data(tmp, final, b"one", lambda: "x.json", "tag")
        self.assertEqual(path, os.path.join(final, "x.json"))
        self.assertEqual(os.listdir(tmp), [])
        with self.assertRaises(FileExistsError):  # a fixed name is never overwritten
            inbox.publish_data(tmp, final, b"two", lambda: "x.json", "tag", attempts=1)
        self.assertEqual(os.listdir(tmp), [])
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"one")


class RefusalNextStepTests(InboxCase):
    """On exit 3, `claim` and `done` print one `->` line naming what to do, chosen from the refusal's own cause (the
    same lock and the same address read that refused), on stderr after the refusal line."""

    def refused(self, *args):
        proc = self.cli(*args, expect=EXIT_REFUSED)
        lines = proc.stderr.splitlines()
        self.assertEqual(len(lines), 2, proc.stderr)
        self.assertTrue(lines[0].startswith("orch-inbox: refused: "), proc.stderr)
        self.assertTrue(lines[1].startswith("-> "), proc.stderr)
        self.assertNotIn("->", proc.stdout)
        return lines[1]

    def test_claim_not_holder_says_stop(self):
        self.go_online("t1", 0)
        item = self.write_item()
        self.go_online("t2", 1, name="orch-02")
        nxt = self.refused("claim", item, "--token", "t1")
        self.assertIn("-> stop:", nxt)
        self.assertIn("a successor holds the address", nxt)
        self.assertIn("leave the item", nxt)
        # a wrong token refuses the same way: the step says to check it first (review: a typo is not a successor)
        self.assertIn("not the token your own boot printed", nxt)

    def test_done_not_holder_says_stop(self):
        self.go_online("t1", 0)
        claimed = self.cli("claim", self.write_item(), "--token", "t1", expect=0).stdout.strip()
        self.go_online("t2", 1, name="orch-02")
        self.assertIn("-> stop:", self.refused("done", claimed, "--token", "t1"))

    def test_claim_not_online_says_stop_for_both_readings(self):
        self.go_online("t1", 0)
        item = self.write_item()
        self.go_reseating("t1", 1)
        nxt = self.refused("claim", item, "--token", "t1")
        self.assertIn("-> stop:", nxt)
        self.assertIn("reseating", nxt)
        self.assertIn("you or your own `orch-reseat` set it", nxt)  # the caller's own re-seat, by hand or not
        self.assertIn("successor", nxt)               # or someone else's

    def test_claim_no_address_says_stop(self):
        self.go_online("t1", 0)
        item = self.write_item()
        os.remove(self.address)
        nxt = self.refused("claim", item, "--token", "t1")
        self.assertIn("-> stop:", nxt)
        self.assertIn("orch-boot", nxt)

    def test_claim_already_claimed_says_skip(self):
        self.go_online("t1", 0)
        item = self.write_item()
        claimed = self.cli("claim", item, "--token", "t1", expect=0).stdout.strip()
        nxt = self.refused("claim", claimed, "--token", "t1")
        self.assertIn("-> skip:", nxt)
        self.assertIn("already claimed", nxt)

    def test_claim_already_done_says_skip(self):
        self.go_online("t1", 0)
        claimed = self.cli("claim", self.write_item(), "--token", "t1", expect=0).stdout.strip()
        done = self.cli("done", claimed, "--token", "t1", expect=0).stdout.strip()
        nxt = self.refused("claim", done, "--token", "t1")
        self.assertIn("-> skip:", nxt)
        self.assertIn("already done", nxt)

    def test_done_already_done_says_skip(self):
        self.go_online("t1", 0)
        claimed = self.cli("claim", self.write_item(), "--token", "t1", expect=0).stdout.strip()
        done = self.cli("done", claimed, "--token", "t1", expect=0).stdout.strip()
        self.assertIn("-> skip:", self.refused("done", done, "--token", "t1"))

    def test_claim_no_such_item_says_check_the_path(self):
        self.go_online("t1", 0)
        nxt = self.refused("claim", os.path.join(self.inbox, "no-such-item.md"), "--token", "t1")
        self.assertIn("-> check the path:", nxt)
        self.assertIn("orch-inbox list", nxt)
        self.assertNotIn("skip", nxt)

    def test_done_no_such_item_says_check_the_path(self):
        self.go_online("t1", 0)
        self.assertIn("-> check the path:", self.refused("done", "no-such-item.md", "--token", "t1"))

    def test_done_pending_says_claim_first(self):
        self.go_online("t1", 0)
        nxt = self.refused("done", self.write_item(), "--token", "t1")
        self.assertIn("-> claim first:", nxt)
        self.assertNotIn("skip", nxt)

    def test_done_older_epoch_says_claim_the_reconcile_item(self):
        self.go_online("t1", 0)
        old_claim = self.cli("claim", self.write_item(), "--token", "t1", expect=0).stdout.strip()
        self.go_online("t2", 1, name="orch-02")
        nxt = self.refused("done", old_claim, "--token", "t2")
        self.assertIn("-> claim first:", nxt)
        self.assertIn("reconcile", nxt)
        self.assertIn("check whether", nxt)
        self.assertNotIn("skip", nxt)

    def test_target_exists_says_report(self):
        self.go_online("t1", 0)
        item = self.write_item()
        os.makedirs(os.path.join(self.inbox, "claimed", "1"), exist_ok=True)
        with open(os.path.join(self.inbox, "claimed", "1", os.path.basename(item)), "w") as fh:
            fh.write("squatter\n")
        # The squatter is itself a claimed item of this epoch, so the claim of the pending copy finds the target taken.
        nxt = self.refused("claim", item, "--token", "t1")
        self.assertIn("-> report:", nxt)

    def test_the_cause_comes_from_the_refusing_read_not_a_second_one(self):
        # The address becomes unreadable right after the refusal is decided: a second read would turn exit 3 into
        # exit 2 and lose the cause. Run the CLI in-process with address.read counting its calls.
        self.go_online("t1", 0)
        item = self.write_item()
        self.go_online("t2", 1, name="orch-02")
        code = textwrap.dedent("""
            import importlib.machinery, importlib.util, sys
            sys.path.insert(0, %(lib)r)
            from orchlib import address
            real, calls = address.read, []
            def read(records):
                calls.append(records)
                if len(calls) > 1:
                    raise address.BadInput("unreadable on a second read")
                return real(records)
            address.read = read
            loader = importlib.machinery.SourceFileLoader("orch_inbox_cli", %(cli)r)
            spec = importlib.util.spec_from_loader("orch_inbox_cli", loader)
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
            rc = mod.main(["claim", %(item)r, "--dir", %(records)r, "--token", "t1"])
            sys.stderr.write("calls=%%d\\n" %% len(calls))
            sys.exit(rc)
        """) % {"lib": LIB, "cli": CLI, "item": item, "records": self.records}
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, EXIT_REFUSED, proc.stderr)
        self.assertIn("-> stop:", proc.stderr)
        self.assertIn("calls=1", proc.stderr)

    def test_an_address_unreadable_at_the_one_read_exits_2_with_no_next_step(self):
        self.go_online("t1", 0)
        item = self.write_item()
        with open(self.address, "w", encoding="utf-8") as fh:
            fh.write("")  # an empty address file is BadInput
        proc = self.cli("claim", item, "--token", "t1", expect=2)
        self.assertNotIn("->", proc.stdout + proc.stderr)

    def test_success_prints_no_next_step(self):  # control: the line is for refusals only
        self.go_online("t1", 0)
        proc = self.cli("claim", self.write_item(), "--token", "t1", expect=0)
        self.assertNotIn("->", proc.stdout + proc.stderr)


class ItemDirsTests(InboxCase):
    def test_item_dirs_lists_pending_every_claimed_epoch_and_done(self):
        sys.path.insert(0, LIB)
        from orchlib import inbox
        for sub in ("claimed/3", "claimed/12", "done"):
            os.makedirs(os.path.join(self.inbox, sub))
        os.makedirs(os.path.join(self.inbox, "claimed", "notanumber"))
        self.assertEqual(inbox.item_dirs(self.records), [
            self.inbox, os.path.join(self.inbox, "claimed", "3"), os.path.join(self.inbox, "claimed", "12"),
            os.path.join(self.inbox, "done")])

    def test_item_dirs_with_no_inbox_is_pending_and_done_only(self):
        sys.path.insert(0, LIB)
        from orchlib import inbox
        self.assertEqual(inbox.item_dirs(self.records), [self.inbox, os.path.join(self.inbox, "done")])

class LaunchFenceTests(InboxCase):
    """`reseating` with --launching (orch-reseat's fence), --reclaim (its one way back online), the human path's
    recorded prev_terminal and its refusal when the policy grants reseat-self."""
    NONCE = "nonce-of-this-run"

    def set_env(self, *args, expect=None, **env):
        full = dict(os.environ)
        full.update(env)
        proc = subprocess.run([sys.executable, CLI, "address", "set", "--dir", self.records] + list(args),
                              capture_output=True, text=True, timeout=30, env=full)
        if expect is not None:
            self.assertEqual(proc.returncode, expect, "%r\nstdout:%s\nstderr:%s" % (args, proc.stdout, proc.stderr))
        return proc

    def reseating(self, epoch, *extra, expect=0, **env):
        return self.set_env("--token", "t1", "--epoch", str(epoch), "--state", "reseating", "--bound-minutes", "20",
                            *extra, expect=expect, **env)

    def launch(self, epoch, expect=0, nonce=NONCE):
        return self.reseating(epoch, "--launching", "--prev-terminal", "T-old", expect=expect,
                              ORCH_LAUNCH_NONCE=nonce)

    def reclaim(self, epoch, *extra, token="t1", expect=None, **env):
        env.setdefault("ORCH_LAUNCH_NONCE", self.NONCE)
        return self.set_env("--token", token, "--epoch", str(epoch), "--state", "online", "--reclaim", *extra,
                            expect=expect, **env)

    def grant(self, policy="- reseat-self: yes, via orchestrator-paradev\n", installed=True):
        with open(os.path.join(self.config, "orchestrator-policy.md"), "w") as fh:
            fh.write(policy)
        listing = os.path.join(self.config, "plugins", "installed_plugins.json")
        if os.path.exists(listing):
            os.remove(listing)
        if installed:
            root = os.path.join(self.tmp, "install", "orchestrator-paradev")
            os.makedirs(os.path.join(root, "skills", "orchestrator-reseat"), exist_ok=True)
            with open(os.path.join(root, "skills", "orchestrator-reseat", "SKILL.md"), "w") as fh:
                fh.write("---\nname: orchestrator-reseat\n---\n")
            os.makedirs(os.path.join(self.config, "plugins"), exist_ok=True)
            with open(os.path.join(self.config, "plugins", "installed_plugins.json"), "w") as fh:
                fh.write('{"plugins": {"orchestrator-paradev@m": [{"scope": "user", "installPath": %s}]}}'
                         % json.dumps(root))

    # --- the human path records prev_terminal -----------------------------------------------------------------

    def test_reseating_records_the_sessions_own_terminal(self):
        for env, want in (({"SUPERSET_TERMINAL_ID": "T-s", "PARADEV_TERMINAL_ID": "T-p"}, "T-s"),
                          ({"PARADEV_TERMINAL_ID": "T-p"}, "T-p"), ({}, None)):
            with self.subTest(env=env):
                os.remove(self.address) if os.path.exists(self.address) else None
                self.go_online("t1", 0)
                self.reseating(1, **env)
                self.assertEqual(self.address_fields().get("prev_terminal"), want)
        self.reseating(1, "--prev-terminal", "T-given", SUPERSET_TERMINAL_ID="T-s")
        self.assertEqual(self.address_fields()["prev_terminal"], "T-given")

    # --- the reseat-self guard (planted violation: the grant and a bare reseating) ----------------------------

    def test_reseating_by_hand_is_refused_while_the_policy_grants_reseat_self(self):
        self.go_online("t1", 0)
        self.grant()
        before = self.read_address()
        proc = self.reseating(1, expect=EXIT_REFUSED)
        self.assertIn("orch-reseat", proc.stderr)
        self.assertIn("--human-clear", proc.stderr)
        self.assertEqual(self.read_address(), before)
        self.reseating(1, "--human-clear", SUPERSET_TERMINAL_ID="T-own")
        self.assertEqual(self.address_fields()["state"], "reseating")
        self.assertEqual(self.address_fields()["prev_terminal"], "T-own")

    def test_reseating_by_hand_goes_ahead_without_the_grant(self):
        for policy, installed in (("- reseat-self: no\n", True), ("- reseat-self: yes\n", False),
                                  ("- merge: you\n", True), ("- reseat-self: yesterday\n", True)):
            with self.subTest(policy=policy, installed=installed):
                os.remove(self.address) if os.path.exists(self.address) else None
                self.go_online("t1", 0)
                self.grant(policy, installed)
                self.reseating(1)
                self.assertEqual(self.address_fields()["state"], "reseating")

    def test_a_prev_terminal_passes_the_guard(self):
        # every orch-reseat, an older one included, passes --prev-terminal
        self.go_online("t1", 0)
        self.grant()
        self.reseating(1, "--prev-terminal", "T-old")
        self.assertEqual(self.address_fields()["state"], "reseating")

    def test_human_clear_goes_with_reseating_only(self):
        self.go_online("t1", 0)
        self.set_env("--token", "t1", "--epoch", "1", "--state", "online", "--human-clear", expect=2)

    # --- launching ------------------------------------------------------------------------------------------

    def test_launching_goes_with_reseating_only(self):
        self.go_online("t1", 0)
        before = self.read_address()
        proc = self.set_env("--token", "t1", "--epoch", "1", "--state", "online", "--launching", expect=2,
                            ORCH_LAUNCH_NONCE=self.NONCE)
        self.assertIn("--launching goes with --state reseating only", proc.stderr)
        self.assertEqual(self.read_address(), before)

    def test_reclaim_is_refused_on_an_address_that_is_not_reseating_even_with_this_launch_on_file(self):
        # planted: only a reseating carries `launch` through the CLI, so the file is edited by hand to an online one
        self.go_online("t1", 0)
        self.launch(1)
        edited = self.read_address().replace("state: reseating", "state: online")
        with open(self.address, "w", encoding="utf-8") as fh:
            fh.write(edited)
        before = self.read_address()
        self.assertIn("not reseating", self.reclaim(1, expect=EXIT_REFUSED).stderr)
        self.assertEqual(self.read_address(), before)

    def test_launching_stores_a_hash_and_get_prints_only_yes(self):
        self.go_online("t1", 0)
        self.launch(1)
        fields = self.address_fields()
        self.assertEqual(fields["launch"], address.token_hash(self.NONCE))
        out = self.address_cli("get", expect=0).stdout
        self.assertIn("launch: yes\n", out)
        self.assertNotIn(self.NONCE, out)
        self.assertNotIn(fields["launch"], out)

    def test_launching_needs_its_nonce_in_the_environment(self):
        self.go_online("t1", 0)
        before = self.read_address()
        proc = self.reseating(1, "--launching", "--prev-terminal", "T-old", expect=2)
        self.assertIn("ORCH_LAUNCH_NONCE", proc.stderr)
        self.assertEqual(self.read_address(), before)
        self.set_env("--token", "t1", "--epoch", "1", "--state", "online", "--launching", expect=2,
                     ORCH_LAUNCH_NONCE=self.NONCE)

    def test_a_launch_is_never_written_twice_and_outlives_a_set_by_hand(self):
        # planted violation for the fence: a second launch over a reseating that carries one
        self.go_online("t1", 0)
        self.launch(1)
        launch = self.address_fields()["launch"]
        before = self.read_address()
        proc = self.launch(1, expect=EXIT_REFUSED, nonce="another-run")
        self.assertIn("booting", proc.stderr)
        self.assertEqual(self.read_address(), before)
        self.reseating(1, "--prev-terminal", "T-other")  # a set by hand keeps the fence
        self.assertEqual(self.address_fields()["launch"], launch)

    def test_with_the_grant_a_set_by_hand_over_a_launch_never_offers_human_clear(self):
        self.go_online("t1", 0)
        self.launch(1)
        self.grant()
        proc = self.reseating(1, expect=EXIT_REFUSED)
        self.assertIn("booting", proc.stderr)
        self.assertNotIn("--human-clear", proc.stderr)

    # --- the hand-over records who launched the successor --------------------------------------------------

    def test_handover_by_names_command_or_hand(self):
        for launched, want in ((True, "command"), (False, "hand")):
            with self.subTest(launched=launched):
                os.remove(self.address) if os.path.exists(self.address) else None
                self.go_online("t1", 0)
                self.launch(1) if launched else self.reseating(1, "--prev-terminal", "T-old")
                self.go_online("t2", 1, name="orch-02")
                fields = self.address_fields()
                self.assertEqual(fields["handover_by"], want)
                self.assertNotIn("launch", fields)
                self.assertIn("handover_by: %s\n" % want, self.address_cli("get", expect=0).stdout)
        self.go_online("t3", 2, name="orch-03")  # online over online: no hand-over, so neither field
        self.assertNotIn("handover_by", self.address_fields())

    # --- reclaim (planted violations: no launch, another nonce, a stale epoch, another token) ----------------

    def test_reclaim_takes_the_holder_back_online_at_the_next_epoch(self):
        self.go_online("t1", 0)
        self.launch(1)
        self.reclaim(1, expect=0)
        fields = self.address_fields()
        self.assertEqual((fields["state"], fields["epoch"], fields["token"]), ("online", "2", address.token_hash("t1")))
        self.assertNotIn("launch", fields)
        self.assertNotIn("prev_terminal", fields)
        self.assertEqual(fields["name"] if "name" in fields else self.read_address().splitlines()[0], "orch-01")
        # a stale boot of the closed successor, which read epoch 1, is refused
        self.go_online("t-successor", 1, name="orch-02", expect=EXIT_REFUSED)
        self.reclaim(2, expect=EXIT_REFUSED)  # online now: nothing to reclaim

    def test_reclaim_is_refused_unless_the_command_launched(self):
        self.go_online("t1", 0)
        self.reseating(1, "--prev-terminal", "T-old")  # no launch: the human path's reseating
        before = self.read_address()
        self.assertIn("no launch", self.reclaim(1, expect=EXIT_REFUSED).stderr)
        self.assertEqual(self.read_address(), before)

    def test_reclaim_is_refused_for_another_nonce_token_or_epoch(self):
        self.go_online("t1", 0)
        self.launch(1)
        before = self.read_address()
        for kwargs, code in (({"ORCH_LAUNCH_NONCE": "another-run"}, EXIT_REFUSED), ({"token": "t2"}, EXIT_REFUSED),
                             ({"ORCH_LAUNCH_NONCE": ""}, 2)):
            with self.subTest(kwargs=kwargs):
                self.reclaim(1, expect=code, **kwargs)
                self.assertEqual(self.read_address(), before)
        self.reclaim(0, expect=EXIT_REFUSED)
        self.assertEqual(self.read_address(), before)

    def test_reclaim_takes_no_other_flags(self):
        self.go_online("t1", 0)
        self.launch(1)
        before = self.read_address()
        for extra in (("--name", "x"), ("--prev-terminal", "T"), ("--session", "s"), ("--reopen",)):
            with self.subTest(extra=extra):
                self.reclaim(1, *extra, expect=2)
        self.set_env("--token", "t1", "--epoch", "1", "--state", "reseating", "--reclaim", expect=2,
                     ORCH_LAUNCH_NONCE=self.NONCE)
        self.assertEqual(self.read_address(), before)


if __name__ == "__main__":
    unittest.main()

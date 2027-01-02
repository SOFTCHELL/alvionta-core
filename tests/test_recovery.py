"""Crash-recovery regressions using only synthetic, local SQLite workloads."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from alvionta_core import Claim, Queue, TaskSpec


# The worker exits only after claim() and, for paid tasks, the admission
# marker have committed. It does not execute any external request.
_WORKER = """
from dataclasses import asdict
import json, os, sys
from alvionta_core import Queue
queue = Queue(sys.argv[1], clock=lambda: float(sys.argv[3]))
claim = queue.claim(sys.argv[2], lease_seconds=1)
assert claim is not None
if claim.reserve:
    assert queue.begin_external(claim)
print(json.dumps(asdict(claim)), flush=True)
os._exit(17)
"""


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "queue.sqlite"
        self.now = 100.0
        self.queue = Queue(self.path, clock=lambda: self.now)

    def crash(self, run):
        worker = subprocess.run(
            [sys.executable, "-c", _WORKER, str(self.path), run, str(self.now)],
            capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(worker.returncode, 17, worker.stderr)
        return Claim(**json.loads(worker.stdout))

    def test_only_one_worker_can_reclaim_and_unblock_dependents(self):
        run = self.queue.create_run(
            [TaskSpec("local", max_attempts=2), TaskSpec("dependent", ("local",))],
            budget=0,
        )
        old = self.crash(run)
        self.assertEqual(old.attempt, 1)
        self.now += 0.5
        self.assertIsNone(self.queue.claim(run))
        self.now += 0.5
        barrier = Barrier(8)

        def reclaim(_):
            queue = Queue(self.path, clock=lambda: self.now)
            barrier.wait(timeout=15)
            return queue.claim(run)

        with ThreadPoolExecutor(max_workers=8) as workers:
            claims = [claim for claim in workers.map(reclaim, range(8)) if claim]
        self.assertEqual(len(claims), 1)
        new, = claims
        self.assertEqual((new.key, new.attempt), ("local", 2))
        self.assertNotEqual(old.token, new.token)
        self.assertFalse(self.queue.heartbeat(old))
        self.assertFalse(self.queue.finish(old, "stale"))
        self.assertIsNone(self.queue.claim(run))
        self.assertTrue(self.queue.finish(new, {"result": "recovered"}))
        self.assertFalse(self.queue.finish(new, "duplicate"))
        dependent = self.queue.claim(run)
        self.assertEqual(dependent.key, "dependent")
        self.assertEqual(dependent.inputs, {"local": {"result": "recovered"}})
        self.assertTrue(self.queue.finish(dependent))
        events = self.queue.events(run)
        self.assertEqual(sum(e["kind"] == "lease_expired" for e in events), 1)
        self.assertNotIn(old.token, json.dumps(events))
        self.assertNotIn(new.token, json.dumps(events))
        self.assertEqual(self.queue.snapshot(run)["allocated"], 0)

    def test_repeated_crashes_exhaust_attempts_and_block_dependency(self):
        run = self.queue.create_run(
            [TaskSpec("local", max_attempts=2), TaskSpec("dependent", ("local",))],
            budget=0,
        )
        first = self.crash(run)
        self.now += 1
        second = self.crash(run)
        self.assertEqual((first.attempt, second.attempt), (1, 2))
        self.now += 1
        reopened = Queue(self.path, clock=lambda: self.now)
        self.assertIsNone(reopened.claim(run))
        self.assertFalse(reopened.finish(first))
        self.assertFalse(reopened.finish(second))
        self.assertIsNone(reopened.claim(run))
        snapshot = reopened.snapshot(run)
        self.assertEqual(snapshot["tasks"][0]["status"], "failed")
        self.assertEqual(snapshot["tasks"][0]["attempt"], 2)
        self.assertEqual(snapshot["tasks"][1]["dispatch_state"], "dependency_failed")
        self.assertEqual(snapshot["allocated"], 0)
        expired = [e["status"] for e in reopened.events(run) if e["kind"] == "lease_expired"]
        self.assertEqual(expired, ["pending", "failed"])

    def test_crash_after_paid_admission_is_never_replayed(self):
        run = self.queue.create_run(
            [TaskSpec("paid", reserve=2), TaskSpec("dependent", ("paid",))],
            budget=2,
        )
        old = self.crash(run)
        self.now += 1
        reopened = Queue(self.path, clock=lambda: self.now)
        self.assertIsNone(reopened.claim(run))
        self.assertFalse(reopened.begin_external(old))
        self.assertFalse(reopened.finish(old))
        snapshot = reopened.snapshot(run)
        self.assertEqual(snapshot["tasks"][0]["status"], "needs_review")
        self.assertEqual(snapshot["tasks"][0]["attempt"], 1)
        self.assertEqual(snapshot["allocated"], 2)
        self.assertTrue(reopened.resolve_review(run, "paid", completed=True, result="verified"))
        dependent = reopened.claim(run)
        self.assertEqual(dependent.key, "dependent")
        self.assertEqual(dependent.inputs, {"paid": "verified"})
        self.assertTrue(reopened.finish(dependent))
        self.assertIsNone(reopened.claim(run))
        self.assertEqual(reopened.snapshot(run)["allocated"], 2)
        self.assertEqual(sum(e["kind"] == "external_dispatch_started"
                             for e in reopened.events(run)), 1)


if __name__ == "__main__":
    unittest.main()

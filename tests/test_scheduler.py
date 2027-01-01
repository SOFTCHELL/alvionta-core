from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from alvionta_core import Queue, TaskSpec


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "queue.sqlite"
        self.now = 100.0
        self.q = Queue(self.path, clock=lambda: self.now)

    def create(self, *tasks, budget=0):
        return self.q.create_run(tasks, budget=budget)

    def status(self, run, index=0):
        return self.q.snapshot(run)["tasks"][index]["status"]

    def test_graph_and_results(self):
        run = self.create(TaskSpec("second", ("first",)), TaskSpec("first"))
        a = self.q.claim(run)
        self.assertEqual(a.key, "first")
        self.assertIsNone(self.q.claim(run))
        self.assertTrue(self.q.finish(a, {"x": 42}))
        b = self.q.claim(run)
        self.assertEqual(b.inputs, {"first": {"x": 42}})
        self.assertTrue(self.q.finish(b))
        self.assertIsNone(self.q.claim(run))

    def test_invalid_graphs(self):
        cases = [[], [TaskSpec("a"), TaskSpec("a")],
                 [TaskSpec("a", ("missing",))],
                 [TaskSpec("a", ("b",)), TaskSpec("b", ("a",))],
                 [TaskSpec("a", ("a",))], [TaskSpec("a", reserve=-1)],
                 [TaskSpec("a", max_attempts=0)], [TaskSpec("a", reserve=True)]]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.q.create_run(case, budget=0)

    def test_budget_and_atomic_claim(self):
        run = self.create(TaskSpec("a", reserve=6), TaskSpec("b", reserve=6), budget=10)
        with ThreadPoolExecutor(max_workers=8) as workers:
            results = list(workers.map(lambda _: self.q.claim(run), range(8)))
        claims = [x for x in results if x]
        self.assertEqual(len(claims), 1)
        self.assertEqual(self.q.snapshot(run)["allocated"], 6)
        self.assertTrue(self.q.finish(claims[0]))
        self.assertIsNone(self.q.claim(run))

    def test_paid_expiry_stops_dispatch(self):
        run = self.create(TaskSpec("paid", reserve=3), TaskSpec("other"), budget=3)
        claim = self.q.claim(run, lease_seconds=1)
        self.now += 1
        self.assertIsNone(self.q.claim(run))
        self.assertEqual(self.status(run), "needs_review")
        self.assertFalse(self.q.finish(claim))
        self.assertTrue(self.q.resolve_review(run, "paid", completed=True, result="verified"))
        self.assertFalse(self.q.resolve_review(run, "paid", completed=True))
        self.assertEqual(self.q.claim(run).key, "other")
        self.assertEqual(self.q.snapshot(run)["allocated"], 3)

    def test_paid_failure_never_retries(self):
        run = self.create(TaskSpec("paid", reserve=1, max_attempts=9), budget=1)
        claim = self.q.claim(run)
        self.assertTrue(self.q.finish(claim, success=False))
        self.assertIsNone(self.q.claim(run))
        self.assertEqual(self.status(run), "needs_review")
        self.assertTrue(self.q.resolve_review(run, "paid", completed=False))
        self.assertEqual(self.status(run), "failed")

    def test_local_retry_and_fencing(self):
        run = self.create(TaskSpec("local", max_attempts=2))
        old = self.q.claim(run, lease_seconds=1)
        self.now += 1
        new = self.q.claim(run)
        self.assertEqual(new.attempt, 2)
        self.assertNotEqual(new.token, old.token)
        self.assertFalse(self.q.heartbeat(old))
        self.assertFalse(self.q.finish(old, "stale"))
        self.assertTrue(self.q.finish(new, success=False))
        self.assertEqual(self.status(run), "failed")
        self.assertIsNone(self.q.claim(run))

    def test_heartbeat_and_pause(self):
        run = self.create(TaskSpec("a"), TaskSpec("b"))
        a = self.q.claim(run, lease_seconds=2)
        self.now += 1
        self.assertTrue(self.q.heartbeat(a, lease_seconds=3))
        self.q.pause(run)
        self.assertIsNone(self.q.claim(run))
        self.now += 2
        self.assertTrue(self.q.finish(a))
        self.q.pause(run, False)
        self.assertEqual(self.q.claim(run).key, "b")

    def test_persistence(self):
        run = self.create(TaskSpec("a"))
        claim = self.q.claim(run)
        reopened = Queue(self.path, clock=lambda: self.now)
        self.assertTrue(reopened.finish(claim, "persisted"))
        self.assertEqual(self.status(run), "done")

    def test_expired_finish_is_rejected_before_reclaim(self):
        run = self.create(TaskSpec("a"))
        a = self.q.claim(run, lease_seconds=1)
        self.now += 1
        self.assertFalse(self.q.finish(a))
        self.assertEqual(self.status(run), "pending")

    def test_no_external_requests(self):
        with self.assertRaises(ValueError):
            self.q.create_run([TaskSpec("a", payload=float("nan"))], budget=0)
        run = self.create(TaskSpec("a"))
        for lease in (0, -1, float("inf"), True):
            with self.assertRaises(ValueError):
                self.q.claim(run, lease_seconds=lease)
        self.assertEqual(self.q.snapshot(run)["tasks"][0]["attempt"], 0)


if __name__ == "__main__":
    unittest.main()

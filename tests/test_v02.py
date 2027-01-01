from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from alvionta_core import Claim, Queue, TaskSpec
from alvionta_core.__main__ import demo


class SafetyTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "queue.sqlite"
        self.now = 100.0
        self.q = Queue(self.path, clock=lambda: self.now)

    def test_gate_waits_for_dependencies_and_reserves_after_approval(self):
        run = self.q.create_run([
            TaskSpec("local", payload="private"),
            TaskSpec("paid", ("local",), reserve=4, requires_approval=True),
        ], budget=4)
        self.assertIsNone(self.q.approval_context(run, "paid"))
        self.assertFalse(self.q.decide_approval(run, "paid", approved=True))
        self.q.finish(self.q.claim(run), {"private": "input"})
        self.assertIsNone(self.q.claim(run))
        self.assertEqual(self.q.snapshot(run)["allocated"], 0)
        self.assertEqual(self.q.snapshot(run)["tasks"][1]["dispatch_state"], "approval_required")
        self.assertEqual(self.q.approval_context(run, "paid")["inputs"]["local"], {"private": "input"})
        self.assertTrue(self.q.decide_approval(run, "paid", approved=True))
        self.assertFalse(self.q.decide_approval(run, "paid", approved=True))
        self.assertIsNone(self.q.approval_context(run, "paid"))
        claim = self.q.claim(run)
        self.assertEqual(claim.key, "paid")
        self.assertEqual(self.q.snapshot(run)["remaining"], 0)
        self.assertTrue(self.q.finish(claim))
        self.assertNotIn("private", json.dumps(self.q.events(run)))
        self.assertNotIn(claim.token, json.dumps(self.q.events(run)))

    def test_rejection_is_terminal_and_never_costs_budget(self):
        run = self.q.create_run([
            TaskSpec("paid", reserve=1, requires_approval=True),
            TaskSpec("dependent", ("paid",))
        ], budget=1)
        self.assertTrue(self.q.decide_approval(run, "paid", approved=False))
        self.assertFalse(self.q.decide_approval(run, "paid", approved=True))
        self.assertIsNone(self.q.claim(run))
        snap = self.q.snapshot(run)
        self.assertEqual(snap["allocated"], 0)
        self.assertEqual(snap["tasks"][1]["dispatch_state"], "dependency_failed")

    def test_approval_validation_and_no_bypass_via_legacy_sql(self):
        with self.assertRaises(ValueError):
            self.q.create_run([TaskSpec("a", requires_approval=1)], budget=0)
        run = self.q.create_run([TaskSpec("a", requires_approval=True)], budget=0)
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE tasks SET status='running' WHERE run_id=?", (run,))
        with self.assertRaises(ValueError):
            self.q.decide_approval(run, "a", approved=1)

    def test_concurrent_approval_is_single_decision(self):
        run = self.q.create_run([TaskSpec("a", requires_approval=True)], budget=0)
        with ThreadPoolExecutor(max_workers=8) as pool:
            decisions = list(pool.map(lambda _: self.q.decide_approval(run, "a", approved=True), range(8)))
        self.assertEqual(sum(decisions), 1)
        self.assertEqual(sum(e["kind"] == "approval_approved" for e in self.q.events(run)), 1)

    def test_event_order_and_pagination(self):
        run = self.q.create_run([TaskSpec("a", reserve=2)], budget=2)
        claim = self.q.claim(run, lease_seconds=1)
        self.q.pause(run)
        self.q.pause(run)
        self.now += 1
        self.q.recover(run)
        self.q.recover(run)
        self.assertFalse(self.q.finish(claim))
        self.q.resolve_review(run, "a", completed=False)
        self.q.pause(run, False)
        q = Queue(self.path, clock=lambda: self.now)
        first = q.events(run, limit=2)
        rest = q.events(run, after=first[-1]["id"])
        kinds = [e["kind"] for e in first + rest]
        self.assertEqual(kinds, ["run_created", "task_claimed", "run_paused",
                                "lease_expired", "review_resolved", "run_resumed"])
        self.assertEqual(first + rest, q.events(run))
        self.assertEqual(rest[1]["status"], "needs_review")
        for kwargs in ({"after": -1}, {"limit": 0}, {"limit": 1001}, {"limit": True}):
            with self.assertRaises(ValueError):
                q.events(run, **kwargs)

    def test_dispatch_state_budget_pause_review(self):
        run = self.q.create_run([TaskSpec("a", reserve=2), TaskSpec("b", reserve=1)], budget=2)
        self.q.pause(run)
        self.assertEqual(self.q.snapshot(run)["tasks"][0]["dispatch_state"], "paused")
        self.q.pause(run, False)
        claim = self.q.claim(run)
        self.assertEqual(self.q.snapshot(run)["tasks"][1]["dispatch_state"], "budget_exhausted")
        self.q.finish(claim, success=False)
        self.assertEqual(self.q.snapshot(run)["tasks"][1]["dispatch_state"], "review_required")

    def test_real_worker_exit_does_not_replay_paid_request(self):
        run = self.q.create_run([TaskSpec("paid", reserve=2), TaskSpec("other")], budget=2)
        code = """
import os, sys
from alvionta_core import Queue
q = Queue(sys.argv[1], clock=lambda: 100.0)
job = q.claim(sys.argv[2], lease_seconds=1)
if job is None or job.key != "paid":
    sys.exit(99)
os._exit(17)
"""
        completed = subprocess.run([sys.executable, "-c", code, str(self.path), run],
                                   timeout=15, check=False)
        self.assertEqual(completed.returncode, 17)
        self.now += 1
        reopened = Queue(self.path, clock=lambda: self.now)
        self.assertIsNone(reopened.claim(run))
        self.assertEqual(reopened.snapshot(run)["tasks"][0]["status"], "needs_review")
        self.assertEqual(reopened.snapshot(run)["allocated"], 2)
        self.assertEqual(reopened.snapshot(run)["tasks"][0]["attempt"], 1)

    def test_real_worker_exit_retries_local_task_with_new_ownership(self):
        run = self.q.create_run([TaskSpec("local", max_attempts=2)], budget=0)
        code = """
from dataclasses import asdict
import json, os, sys
from alvionta_core import Queue
q = Queue(sys.argv[1], clock=lambda: 100.0)
job = q.claim(sys.argv[2], lease_seconds=1)
if job is None or job.key != "local" or job.attempt != 1:
    sys.exit(99)
print(json.dumps(asdict(job)), flush=True)
os._exit(17)
"""
        completed = subprocess.run([sys.executable, "-c", code, str(self.path), run],
                                   timeout=15, check=False, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 17)
        # Carry only the synthetic claim back to this test, not to the journal.
        old = Claim(**json.loads(completed.stdout))
        reopened = Queue(self.path, clock=lambda: self.now)
        self.assertIsNone(reopened.claim(run))

        self.now += 1
        new = reopened.claim(run)
        self.assertIsNotNone(new)
        self.assertEqual((new.key, new.attempt), ("local", 2))
        self.assertNotEqual(new.token, old.token)
        self.assertFalse(reopened.finish(old, "stale"))
        self.assertTrue(reopened.finish(new, "recovered"))
        task, = reopened.snapshot(run)["tasks"]
        self.assertEqual((task["status"], task["attempt"]), ("done", 2))
        self.assertEqual(reopened.snapshot(run)["allocated"], 0)

    def test_migration_from_v01(self):
        old_path = self.path.with_name("v01.sqlite")
        with sqlite3.connect(old_path) as db:
            db.executescript("""
                CREATE TABLE runs (id TEXT PRIMARY KEY, budget INTEGER NOT NULL,
                    allocated INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE tasks (run_id TEXT NOT NULL REFERENCES runs(id), key TEXT NOT NULL,
                    position INTEGER NOT NULL, deps TEXT NOT NULL, payload TEXT NOT NULL,
                    reserve INTEGER NOT NULL, max_attempts INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', attempt INTEGER NOT NULL DEFAULT 0,
                    token TEXT, lease_until REAL, result TEXT, PRIMARY KEY (run_id,key));
                INSERT INTO runs(id,budget) VALUES ('old',1);
                INSERT INTO tasks(run_id,key,position,deps,payload,reserve,max_attempts)
                    VALUES ('old','a',0,'[]','null',1,1);
            """)
        q = Queue(old_path, clock=lambda: self.now)
        self.assertEqual(q.events("old")[0]["kind"], "journal_started")
        self.assertTrue(q.finish(q.claim("old"), "preserved"))
        q = Queue(old_path, clock=lambda: self.now)
        self.assertEqual([e["kind"] for e in q.events("old")],
                         ["journal_started", "task_claimed", "task_finished"])

    def test_demo_is_offline_and_completes(self):
        result = demo()
        self.assertTrue(result["simulation"])
        self.assertEqual(result["external_requests"], 0)
        self.assertTrue(all(t["status"] == "done" for t in result["steps"][-1]["state"]["tasks"]))
        self.assertEqual(result["steps"][1]["state"]["tasks"][1]["status"], "needs_review")


if __name__ == "__main__":
    unittest.main()

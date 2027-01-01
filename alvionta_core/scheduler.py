"""Portable scheduler extracted and reimplemented from ALVIONTA's queue policy.

SQLite transactions serialize claims. Cost is a reservation in caller-defined
integer units, not a guarantee about external provider billing. All task and
result data are local JSON. This package makes no external requests.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable, Iterable
from uuid import uuid4


@dataclass(frozen=True)
class TaskSpec:
    key: str
    deps: tuple[str, ...] = ()
    payload: Any = None
    reserve: int = 0
    max_attempts: int = 3
    requires_approval: bool = False


@dataclass(frozen=True)
class Claim:
    run_id: str
    key: str
    token: str
    attempt: int
    reserve: int
    lease_until: float
    payload: Any
    inputs: dict[str, Any]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def _uint(value: Any, name: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError(f"{name} must be a nonnegative SQLite integer")
    return value


def _validate(specs: Iterable[TaskSpec]) -> list[TaskSpec]:
    items = list(specs)
    if not items:
        raise ValueError("at least one task is required")
    keys = set()
    for s in items:
        if not isinstance(s, TaskSpec) or not isinstance(s.key, str) or not s.key.strip():
            raise ValueError("task keys must be nonempty strings")
        if s.key in keys:
            raise ValueError("duplicate task key")
        keys.add(s.key)
        if type(s.requires_approval) is not bool:
            raise ValueError("requires_approval must be boolean")
        _uint(s.reserve, "reserve")
        if _uint(s.max_attempts, "max_attempts") < 1:
            raise ValueError("max_attempts must be positive")
        if not isinstance(s.deps, tuple) or not all(isinstance(d, str) for d in s.deps):
            raise ValueError("deps must be a tuple of string keys")
        if len(set(s.deps)) != len(s.deps):
            raise ValueError("duplicate dependency")
        _json(s.payload)
    remaining = {s.key: set(s.deps) for s in items}
    if any(not deps <= keys for deps in remaining.values()):
        raise ValueError("unknown dependency")
    while remaining:
        ready = {k for k, deps in remaining.items() if not deps}
        if not ready:
            raise ValueError("dependency cycle")
        remaining = {k: deps - ready for k, deps in remaining.items() if k not in ready}
    return items


class Queue:
    """Persistent, single-database scheduler, safe for cooperating local workers."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time):
        if str(path) == ":memory:":
            raise ValueError("use a file-backed database")
        self.path = str(path)
        self.clock = clock
        with self._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, budget INTEGER NOT NULL, allocated INTEGER NOT NULL DEFAULT 0,
                paused INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                run_id TEXT NOT NULL REFERENCES runs(id), key TEXT NOT NULL,
                position INTEGER NOT NULL, deps TEXT NOT NULL, payload TEXT NOT NULL,
                reserve INTEGER NOT NULL, max_attempts INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', attempt INTEGER NOT NULL DEFAULT 0,
                token TEXT, lease_until REAL, result TEXT,
                approval TEXT NOT NULL DEFAULT 'not_required',
                dispatch_started INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (run_id, key))""")
            # In-place, transactional migration from the v0.1 schema.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
            if "approval" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN approval TEXT NOT NULL DEFAULT 'not_required'")
            if "dispatch_started" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN dispatch_started INTEGER NOT NULL DEFAULT 0")
                # A legacy in-flight paid claim may already have reached its provider.
                db.execute("UPDATE tasks SET dispatch_started=1 WHERE reserve>0 AND attempt>0")
            # Also block an accidental legacy worker from dispatching an unapproved task.
            db.execute("""CREATE TRIGGER IF NOT EXISTS reject_unapproved_claim
                BEFORE UPDATE OF status ON tasks
                WHEN NEW.status='running' AND OLD.approval IN ('pending','rejected')
                BEGIN SELECT RAISE(ABORT, 'task approval required'); END""")
            existing = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
            ).fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                timestamp REAL NOT NULL, task_key TEXT, kind TEXT NOT NULL,
                status TEXT, attempt INTEGER)""")
            db.execute("CREATE INDEX IF NOT EXISTS events_run_id ON events(run_id,id)")
            if existing is None:
                now = self._now()
                for run in db.execute("SELECT id FROM runs").fetchall():
                    self._event(db, run["id"], now, "journal_started")

    @staticmethod
    def _event(db, rid, now, kind, *, key=None, status=None, attempt=None):
        db.execute("""INSERT INTO events(run_id,timestamp,task_key,kind,status,attempt)
            VALUES (?,?,?,?,?,?)""", (rid, now, key, kind, status, attempt))

    @contextmanager
    def _tx(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _now(self) -> float:
        now = float(self.clock())
        if not math.isfinite(now):
            raise ValueError("clock must return finite time")
        return now

    @staticmethod
    def _duration(seconds: float) -> float:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError("lease duration must be numeric")
        if not math.isfinite(seconds) or not 0 < seconds <= 86400:
            raise ValueError("lease duration must be in (0, 86400]")
        return float(seconds)

    def create_run(self, specs: Iterable[TaskSpec], *, budget: int) -> str:
        items = _validate(specs)
        _uint(budget, "budget")
        rid = str(uuid4())
        with self._tx() as db:
            db.execute("INSERT INTO runs(id,budget) VALUES (?,?)", (rid, budget))
            db.executemany("""INSERT INTO tasks
                (run_id,key,position,deps,payload,reserve,max_attempts,approval)
                VALUES (?,?,?,?,?,?,?,?)""",
                [(rid, s.key, i, _json(s.deps), _json(s.payload), s.reserve,
                  1 if s.reserve else s.max_attempts,
                  "pending" if s.requires_approval else "not_required") for i, s in enumerate(items)])
            self._event(db, rid, self._now(), "run_created")
        return rid

    def _recover(self, db, rid: str, now: float) -> None:
        expired = db.execute("""SELECT * FROM tasks WHERE run_id=?
            AND status='running' AND lease_until<=? ORDER BY position""", (rid, now)).fetchall()
        for task in expired:
            status = ("needs_review" if task["reserve"] else
                      "pending" if task["attempt"] < task["max_attempts"] else "failed")
            db.execute("""UPDATE tasks SET status=?,token=NULL,lease_until=NULL
                WHERE run_id=? AND key=?""", (status, rid, task["key"]))
            self._event(db, rid, now, "lease_expired", key=task["key"],
                        status=status, attempt=task["attempt"])

    def recover(self, run_id: str) -> None:
        with self._tx() as db:
            self._recover(db, run_id, self._now())

    def pause(self, run_id: str, paused: bool = True) -> None:
        if type(paused) is not bool:
            raise ValueError("paused must be boolean")
        with self._tx() as db:
            row = db.execute("SELECT paused FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if bool(row["paused"]) != paused:
                db.execute("UPDATE runs SET paused=? WHERE id=?", (paused, run_id))
                self._event(db, run_id, self._now(), "run_paused" if paused else "run_resumed")

    def approval_context(self, run_id: str, key: str) -> dict[str, Any] | None:
        """Return local payload and completed inputs for a trusted reviewer.

        Unlike snapshots and events, this may contain sensitive task data.
        """
        with self._tx() as db:
            rows = {row["key"]: row for row in db.execute(
                "SELECT * FROM tasks WHERE run_id=?", (run_id,))}
            task = rows.get(key)
            if task is None or task["status"] != "pending" or task["approval"] != "pending":
                return None
            deps = json.loads(task["deps"])
            if any(rows[d]["status"] != "done" for d in deps):
                return None
            return {"key": key, "reserve": task["reserve"], "payload": json.loads(task["payload"]),
                    "inputs": {d: json.loads(rows[d]["result"]) for d in deps}}

    def decide_approval(self, run_id: str, key: str, *, approved: bool) -> bool:
        """A trusted operator approves or rejects an explicitly gated task.

        Approval is per task (including safe local retries), not per attempt.
        Dependencies must be complete before approval so inputs can be reviewed.
        Rejection is terminal; it does not reserve the budget.
        """
        if type(approved) is not bool:
            raise ValueError("approved must be boolean")
        with self._tx() as db:
            rows = {row["key"]: row for row in db.execute(
                "SELECT * FROM tasks WHERE run_id=?", (run_id,))}
            task = rows.get(key)
            if task is None or task["status"] != "pending" or task["approval"] != "pending":
                return False
            if approved and any(rows[d]["status"] != "done" for d in json.loads(task["deps"])):
                return False
            approval = "approved" if approved else "rejected"
            status = "pending" if approved else "failed"
            db.execute("UPDATE tasks SET approval=?,status=? WHERE run_id=? AND key=?",
                       (approval, status, run_id, key))
            self._event(db, run_id, self._now(), "approval_" + approval, key=key,
                        status=status, attempt=task["attempt"])
            return True

    def claim(self, run_id: str, *, lease_seconds: float = 60) -> Claim | None:
        duration = self._duration(lease_seconds)
        with self._tx() as db:
            now = self._now()
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(run_id)
            self._recover(db, run_id, now)
            rows = db.execute(
                "SELECT * FROM tasks WHERE run_id=? ORDER BY position", (run_id,)).fetchall()
            # Unknown paid outcomes stop further dispatch until explicitly reconciled.
            if run["paused"] or any(t["status"] == "needs_review" for t in rows):
                return None
            by_key = {t["key"]: t for t in rows}
            for t in rows:
                deps = json.loads(t["deps"])
                if t["status"] != "pending" or any(by_key[d]["status"] != "done" for d in deps):
                    continue
                if t["approval"] == "pending":
                    continue
                if t["reserve"] > run["budget"] - run["allocated"]:
                    continue
                token, until = str(uuid4()), now + duration
                db.execute("""UPDATE tasks SET status='running',attempt=attempt+1,
                    token=?,lease_until=? WHERE run_id=? AND key=?""",
                    (token, until, run_id, t["key"]))
                db.execute("UPDATE runs SET allocated=allocated+? WHERE id=?", (t["reserve"], run_id))
                self._event(db, run_id, now, "task_claimed", key=t["key"],
                            status="running", attempt=t["attempt"] + 1)
                return Claim(run_id, t["key"], token, t["attempt"] + 1, t["reserve"], until,
                             json.loads(t["payload"]),
                             {d: json.loads(by_key[d]["result"]) for d in deps})
        return None

    def begin_external(self, claim: Claim) -> bool:
        """Atomically admit one external dispatch for this paid claim.

        This is a local one-shot marker, not proof that bytes reached a provider
        or a fence for remote side effects. On uncertainty, do not replay.
        """
        with self._tx() as db:
            now = self._now()
            self._recover(db, claim.run_id, now)
            run = db.execute("SELECT paused FROM runs WHERE id=?", (claim.run_id,)).fetchone()
            if run is None or run["paused"]:
                return False
            if db.execute("SELECT 1 FROM tasks WHERE run_id=? AND status='needs_review'",
                          (claim.run_id,)).fetchone():
                return False
            task = db.execute("""SELECT attempt,reserve,payload FROM tasks WHERE run_id=? AND key=? AND token=?
                AND status='running' AND lease_until>? AND reserve>0 AND dispatch_started=0
                AND approval IN ('not_required','approved')""",
                (claim.run_id, claim.key, claim.token, now)).fetchone()
            if (task is None or task["attempt"] != claim.attempt or task["reserve"] != claim.reserve
                    or task["payload"] != _json(claim.payload)):
                return False
            db.execute("UPDATE tasks SET dispatch_started=1 WHERE run_id=? AND key=?",
                       (claim.run_id, claim.key))
            self._event(db, claim.run_id, now, "external_dispatch_started", key=claim.key,
                        status="running", attempt=task["attempt"])
            return True

    def heartbeat(self, claim: Claim, *, lease_seconds: float = 60) -> bool:
        duration = self._duration(lease_seconds)
        with self._tx() as db:
            now = self._now()
            return db.execute("""UPDATE tasks SET lease_until=? WHERE run_id=? AND key=?
                AND token=? AND status='running' AND lease_until>?""",
                (now + duration, claim.run_id, claim.key, claim.token, now)).rowcount == 1

    def finish(self, claim: Claim, result: Any = None, *, success: bool = True) -> bool:
        if type(success) is not bool:
            raise ValueError("success must be boolean")
        encoded = _json(result) if success else None
        with self._tx() as db:
            now = self._now()
            self._recover(db, claim.run_id, now)
            t = db.execute("""SELECT * FROM tasks WHERE run_id=? AND key=?
                AND token=? AND status='running' AND lease_until>?""",
                (claim.run_id, claim.key, claim.token, now)).fetchone()
            if t is None:
                return False
            status = ("done" if success else "needs_review" if t["reserve"]
                      else "pending" if t["attempt"] < t["max_attempts"] else "failed")
            db.execute("""UPDATE tasks SET status=?,result=?,token=NULL,lease_until=NULL
                WHERE run_id=? AND key=?""", (status, encoded, claim.run_id, claim.key))
            self._event(db, claim.run_id, now, "task_finished" if success else "task_failed",
                        key=claim.key, status=status, attempt=t["attempt"])
            return True

    def resolve_review(self, run_id: str, key: str, *, completed: bool, result: Any = None) -> bool:
        """Authorized caller confirms a paid outcome; no retry or refund is implied."""
        if type(completed) is not bool:
            raise ValueError("completed must be boolean")
        with self._tx() as db:
            encoded = _json(result) if completed else None
            status = "done" if completed else "failed"
            task = db.execute("""SELECT attempt FROM tasks WHERE run_id=? AND key=?
                AND status='needs_review'""", (run_id, key)).fetchone()
            if task is None:
                return False
            db.execute("UPDATE tasks SET status=?,result=? WHERE run_id=? AND key=?",
                       (status, encoded, run_id, key))
            self._event(db, run_id, self._now(), "review_resolved", key=key,
                        status=status, attempt=task["attempt"])
            return True

    def events(self, run_id: str, *, after: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        """Read the metadata-only transition journal in event-ID order without recovery writes."""
        _uint(after, "after")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer in [1, 1000]")
        with self._tx() as db:
            if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
                raise KeyError(run_id)
            return [dict(row) for row in db.execute(
                """SELECT id,timestamp,task_key,kind,status,attempt FROM events
                WHERE run_id=? AND id>? ORDER BY id LIMIT ?""", (run_id, after, limit))]

    def snapshot(self, run_id: str) -> dict[str, Any]:
        with self._tx() as db:
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(run_id)
            self._recover(db, run_id, self._now())
            rows = db.execute("""SELECT key,status,attempt,reserve,lease_until,approval,deps,dispatch_started
                FROM tasks WHERE run_id=? ORDER BY position""", (run_id,)).fetchall()
            by_key = {row["key"]: row for row in rows}
            blocked = any(row["status"] == "needs_review" for row in rows)
            remaining = run["budget"] - run["allocated"]
            tasks = []
            for row in rows:
                task = dict(row)
                deps = json.loads(task.pop("deps"))
                task["dispatch_started"] = bool(task["dispatch_started"])
                if row["status"] == "pending":
                    if blocked:
                        reason = "review_required"
                    elif run["paused"]:
                        reason = "paused"
                    elif any(by_key[d]["status"] == "failed" for d in deps):
                        reason = "dependency_failed"
                    elif any(by_key[d]["status"] != "done" for d in deps):
                        reason = "waiting_dependencies"
                    elif row["approval"] == "pending":
                        reason = "approval_required"
                    elif row["reserve"] > remaining:
                        reason = "budget_exhausted"
                    else:
                        reason = "ready"
                else:
                    reason = row["status"]
                task["dispatch_state"] = reason
                tasks.append(task)
            return {"run_id": run_id, "budget": run["budget"], "allocated": run["allocated"],
                    "remaining": remaining, "paused": bool(run["paused"]), "tasks": tasks}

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
                PRIMARY KEY (run_id, key))""")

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
                (run_id,key,position,deps,payload,reserve,max_attempts) VALUES (?,?,?,?,?,?,?)""",
                [(rid, s.key, i, _json(s.deps), _json(s.payload), s.reserve,
                  1 if s.reserve else s.max_attempts) for i, s in enumerate(items)])
        return rid

    def _recover(self, db, rid: str, now: float) -> None:
        db.execute("""UPDATE tasks SET status=CASE
            WHEN reserve>0 THEN 'needs_review'
            WHEN attempt<max_attempts THEN 'pending' ELSE 'failed' END,
            token=NULL, lease_until=NULL
            WHERE run_id=? AND status='running' AND lease_until<=?""", (rid, now))

    def recover(self, run_id: str) -> None:
        with self._tx() as db:
            self._recover(db, run_id, self._now())

    def pause(self, run_id: str, paused: bool = True) -> None:
        if type(paused) is not bool:
            raise ValueError("paused must be boolean")
        with self._tx() as db:
            if db.execute("UPDATE runs SET paused=? WHERE id=?", (paused, run_id)).rowcount != 1:
                raise KeyError(run_id)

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
                if t["reserve"] > run["budget"] - run["allocated"]:
                    continue
                token, until = str(uuid4()), now + duration
                db.execute("""UPDATE tasks SET status='running',attempt=attempt+1,
                    token=?,lease_until=? WHERE run_id=? AND key=?""",
                    (token, until, run_id, t["key"]))
                db.execute("UPDATE runs SET allocated=allocated+? WHERE id=?", (t["reserve"], run_id))
                return Claim(run_id, t["key"], token, t["attempt"] + 1, t["reserve"], until,
                             json.loads(t["payload"]),
                             {d: json.loads(by_key[d]["result"]) for d in deps})
        return None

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
            return True

    def resolve_review(self, run_id: str, key: str, *, completed: bool, result: Any = None) -> bool:
        """Authorized caller confirms a paid outcome; no retry or refund is implied."""
        if type(completed) is not bool:
            raise ValueError("completed must be boolean")
        with self._tx() as db:
            encoded = _json(result) if completed else None
            return db.execute("""UPDATE tasks SET status=?,result=? WHERE run_id=? AND key=?
                AND status='needs_review'""",
                ("done" if completed else "failed", encoded, run_id, key)).rowcount == 1

    def snapshot(self, run_id: str) -> dict[str, Any]:
        with self._tx() as db:
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(run_id)
            self._recover(db, run_id, self._now())
            rows = db.execute("""SELECT key,status,attempt,reserve,lease_until
                FROM tasks WHERE run_id=? ORDER BY position""", (run_id,)).fetchall()
            return {"run_id": run_id, "budget": run["budget"], "allocated": run["allocated"],
                    "paused": bool(run["paused"]), "tasks": [dict(row) for row in rows]}

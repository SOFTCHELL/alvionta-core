"""Reproducible local contention workload; no providers, no actual spend."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from time import perf_counter

from alvionta_core import Queue, TaskSpec


def run_benchmark(tasks: int, workers: int, budget: int):
    if not 1 <= tasks <= 2000 or not 1 <= workers <= 32 or not 0 <= budget <= tasks:
        raise ValueError("use 1–2000 tasks, 1–32 workers, 0 <= budget <= tasks")
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "bench.sqlite"
        q = Queue(path)
        run = q.create_run([TaskSpec(f"task-{i}", reserve=1) for i in range(tasks)], budget=budget)

        def worker():
            seen = []
            while job := q.claim(run, lease_seconds=300):
                seen.append(job.key)
                if not q.finish(job, "simulated"):
                    raise RuntimeError("unexpected expired claim")
            return seen

        start = perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            seen = [key for group in pool.map(lambda _: worker(), range(workers)) for key in group]
        elapsed = perf_counter() - start
        snapshot = q.snapshot(run)
        statuses = dict(Counter(t["status"] for t in snapshot["tasks"]))
        duplicates = len(seen) - len(set(seen))
        if duplicates or len(seen) != budget or snapshot["allocated"] != budget:
            raise RuntimeError("admission invariant failed")
        if statuses.get("done", 0) != budget or statuses.get("pending", 0) != tasks - budget:
            raise RuntimeError("task state invariant failed")
        return {
            "mode": "local simulation, integer reservation units, no provider calls",
            "python": platform.python_version(), "os": platform.system(),
            "arch": platform.machine(), "tasks": tasks, "workers": workers,
            "budget": budget, "allocated": snapshot["allocated"], "completed": len(seen),
            "duplicates": duplicates, "statuses": statuses,
            "elapsed_seconds": round(elapsed, 4),
            "completed_per_second": round(len(seen) / max(elapsed, 1e-9), 2),
        }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tasks", type=int, default=100)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--budget", type=int, default=70)
    args = p.parse_args()
    print(json.dumps(run_benchmark(args.tasks, args.workers, args.budget), indent=2))

"""Local CLI: offline demo and metadata-only inspection."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import Queue, TaskSpec, __version__


def demo():
    """Deterministic fault simulation; no network calls and no real spend."""
    with TemporaryDirectory() as directory:
        path = Path(directory) / "demo.sqlite"
        clock = [100.0]
        q = Queue(path, clock=lambda: clock[0])
        run = q.create_run([
            TaskSpec("draft"),
            TaskSpec("paid-review", ("draft",), reserve=5, requires_approval=True),
            TaskSpec("publish-preview", ("paid-review",)),
        ], budget=5)
        steps = []
        draft = q.claim(run)
        if not draft or not q.finish(draft, "Example draft"):
            raise RuntimeError("draft failed")
        if q.claim(run) is not None or q.approval_context(run, "paid-review") is None:
            raise RuntimeError("approval gate failed")
        steps.append({"step": "before_approval", "state": q.snapshot(run)})
        if not q.decide_approval(run, "paid-review", approved=True):
            raise RuntimeError("approval failed")
        paid = q.claim(run, lease_seconds=1)
        if not paid or paid.key != "paid-review":
            raise RuntimeError("claim failed")
        # Lose the worker after its reservation, without recording the remote result.
        clock[0] += 1
        q = Queue(path, clock=lambda: clock[0])
        if q.claim(run) is not None or q.finish(paid, "stale"):
            raise RuntimeError("ambiguous paid task was replayed")
        steps.append({"step": "after_lease_expiry", "state": q.snapshot(run)})
        # The demo simulates independent evidence of completion. Real operators
        # must consult the provider before resolving an uncertain request.
        if not q.resolve_review(run, "paid-review", completed=True, result="Mock verified result"):
            raise RuntimeError("review failed")
        final = q.claim(run)
        if not final or not q.finish(final):
            raise RuntimeError("workflow failed")
        steps.append({"step": "after_reconciliation", "state": q.snapshot(run)})
        return {"simulation": True, "external_requests": 0, "steps": steps, "events": q.events(run)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run a free offline recovery demonstration")
    for command in ("status", "events"):
        p = sub.add_parser(command, help=f"show local run {command}")
        p.add_argument("database", type=Path)
        p.add_argument("run_id")
        if command == "events":
            p.add_argument("--after", type=int, default=0)
            p.add_argument("--limit", type=int, default=100)
    monitor = sub.add_parser("monitor", help="serve local read-only run dashboard")
    monitor.add_argument("database", type=Path, nargs="?")
    monitor.add_argument("run_id", nargs="?")
    monitor.add_argument("--demo", action="store_true", help="use temporary synthetic sample data")
    monitor.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.command == "monitor":
        from .monitor import serve_monitor
        if args.demo and (args.database is not None or args.run_id is not None):
            parser.error("--demo does not take a database or run ID")
        if not args.demo and (args.database is None or args.run_id is None):
            parser.error("monitor requires database and run ID, or --demo")
        if not 0 <= args.port <= 65535:
            parser.error("port must be between 0 and 65535")
        serve_monitor(args.database, args.run_id, demo=args.demo, port=args.port)
        return
    if args.command == "demo":
        data = demo()
    else:
        if not args.database.is_file():
            parser.error("database file does not exist")
        try:
            q = Queue(args.database)
            data = (q.snapshot(args.run_id) if args.command == "status" else
                    q.events(args.run_id, after=args.after, limit=args.limit))
        except (ValueError, KeyError) as exc:
            parser.error(str(exc))
    print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""Read-only, loopback-only workflow dashboard. No external assets or telemetry."""
from collections import Counter
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from typing import Any

from .scheduler import Queue, TaskSpec


def inspect_run(database: str | Path, run_id: str, *, now: float | None = None) -> dict[str, Any]:
    """Read persisted metadata in a consistent read-only transaction.

    Does not instantiate Queue, migrate the database or recover expired leases.
    Displays expiry as a warning until an actual scheduler operation records it.
    """
    path = Path(database).resolve(strict=True)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        run = db.execute("SELECT id,budget,allocated,paused FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise KeyError(run_id)
        rows = db.execute("""SELECT key,status,attempt,reserve,lease_until,approval,deps,dispatch_started
            FROM tasks WHERE run_id=? ORDER BY position""", (run_id,)).fetchall()
        events = [dict(row) for row in db.execute("""SELECT id,timestamp,task_key,kind,status,attempt
            FROM events WHERE run_id=? ORDER BY id DESC LIMIT 100""", (run_id,))]
        remaining = run["budget"] - run["allocated"]
        current = time.time() if now is None else now
        expired = {row["key"] for row in rows if row["status"] == "running"
                   and row["lease_until"] is not None and row["lease_until"] <= current}
        possible_review = any(row["status"] == "needs_review" or
                              (row["key"] in expired and row["reserve"] > 0) for row in rows)
        by_key = {row["key"]: row for row in rows}
        tasks = []
        for row in rows:
            deps = json.loads(row["deps"])
            status = row["status"]
            if row["key"] in expired:
                reason = "lease_expired"
            elif status != "pending":
                reason = status
            elif possible_review:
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
            tasks.append({"key": row["key"], "status": status, "reason": reason,
                          "attempt": row["attempt"], "reserve": row["reserve"],
                          "approval": row["approval"], "dispatch_started": bool(row["dispatch_started"])})
        return {"run_id": run_id, "budget": run["budget"], "allocated": run["allocated"],
                "remaining": remaining, "paused": bool(run["paused"]),
                "possible_review": possible_review, "expired_count": len(expired),
                "tasks": tasks, "events": events}
    finally:
        db.close()


_LABELS = {
    "done": "Done", "running": "Running", "pending": "Pending", "failed": "Failed",
    "needs_review": "Needs review", "review_required": "Review required",
    "approval_required": "Approval required", "waiting_dependencies": "Waiting for dependencies",
    "dependency_failed": "Dependency failed", "budget_exhausted": "Budget exhausted",
    "lease_expired": "Lease expired — recovery pending", "paused": "Paused", "ready": "Ready",
}

_CSS = """
:root{color-scheme:light;--ink:#172432;--muted:#586779;--border:#dbe3ea;--paper:#fff;--teal:#176d69}
*{box-sizing:border-box} body{margin:0;background:#f3f6f8;color:var(--ink);font:15px/1.5 system-ui,sans-serif}
header{background:#132736;color:#f7fafc;padding:25px 0} .wrap{max-width:1120px;margin:auto;padding:0 24px}
.top{display:flex;justify-content:space-between;align-items:center;gap:16px} h1{font-size:24px;margin:0;letter-spacing:-.6px}
h2{font-size:18px;margin:0 0 12px} h3{font-size:13px;color:var(--muted);font-weight:600;margin:0}
.sub{color:#b8cbd6;font-size:13px;margin:3px 0 0} a{color:#176d69;text-decoration:none}
.refresh{background:#244456;color:white;padding:9px 15px;border:1px solid #577383;border-radius:6px}
main{padding:24px 0 44px!important}.badge{font-size:12px;font-weight:650;padding:4px 8px;background:#edf0f3;border-radius:4px;display:inline-block}
.done{background:#e4f3ed;color:#166044}.running,.ready{background:#e2edf9;color:#1d5d94}
.needs_review,.review_required,.lease_expired,.approval_required,.paused,.budget_exhausted{background:#fff0d2;color:#83520c}
.failed,.dependency_failed{background:#fbe4e4;color:#963733}
.alert{padding:12px 16px;border:1px solid #e7c67d;background:#fff7e5;color:#78501c;border-radius:8px;margin:0 0 20px}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin:0 0 20px}
.card,section{background:var(--paper);border:1px solid var(--border);border-radius:9px;padding:17px}
.metric{font-size:28px;font-weight:700;letter-spacing:-1px;margin:4px 0 0;font-variant-numeric:tabular-nums}
small,.muted{color:var(--muted);font-size:12px} section{margin:0 0 20px}
.bar{height:9px;background:#e8edf1;border-radius:8px;overflow:hidden;margin:12px 0 7px}.bar>span{height:100%;display:block;background:var(--teal)}
table{border-collapse:collapse;width:100%;font-size:13px}th{font-weight:600;color:var(--muted);text-align:left;background:#f5f7f9}
td,th{padding:10px 12px;border-bottom:1px solid #e8edf1;text-align:left;vertical-align:top}td:first-child{overflow-wrap:anywhere}
tr:last-child td{border-bottom:0}.table-scroll{overflow-x:auto}.timeline td{white-space:normal}
code{font-size:12px;overflow-wrap:anywhere}.foot{font-size:12px;color:var(--muted)}
@media(max-width:720px){.wrap{padding:0 14px}.cards{grid-template-columns:repeat(2,minmax(0,1fr))}h1{font-size:21px}td,th{padding:9px}.metric{font-size:24px}}
"""


def _esc(value: Any) -> str:
    return escape(str(value), quote=True)


def _badge(state: str) -> str:
    safe = state if state in _LABELS else "pending"
    return f'<span class="badge {safe}">{_esc(_LABELS.get(state, state))}</span>'


def _timestamp(value: float) -> str:
    try:
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return "Unavailable"


def render_dashboard(data: dict[str, Any]) -> str:
    statuses = Counter(t["status"] for t in data["tasks"])
    count = len(data["tasks"])
    ratio = round(data["allocated"] / data["budget"] * 100) if data["budget"] else 0
    ratio = max(0, min(100, ratio))
    alerts = []
    if data["possible_review"]:
        alerts.append("Paid outcome requires review or recovery. Do not replay uncertain work.")
    if data["expired_count"]:
        alerts.append("Expired leases are displayed, not recovered by this read-only monitor.")
    if data["paused"]:
        alerts.append("Run is paused.")
    alert_html = "".join(f'<div class="alert">{_esc(a)}</div>' for a in alerts)
    task_rows = "".join(
        f'<tr><td><strong>{_esc(t["key"])}</strong></td><td>{_badge(t["reason"])}</td>'
        f'<td>{_esc(_LABELS.get(t["status"], t["status"]))}</td><td>{_esc(t["attempt"])}</td>'
        f'<td>{_esc(t["reserve"])}</td><td>{_esc(t["approval"].replace("_", " "))}</td>'
        f'<td>{"Started" if t["dispatch_started"] else "—"}</td></tr>' for t in data["tasks"]
    ) or '<tr><td colspan="7">No tasks</td></tr>'
    event_rows = "".join(
        f'<tr><td>#{_esc(e["id"])}</td><td>{_esc(_timestamp(e["timestamp"]))}</td>'
        f'<td>{_esc(e["kind"].replace("_", " "))}</td><td>{_esc(e["task_key"] or "—")}</td>'
        f'<td>{_esc(e["status"] or "—")}</td></tr>' for e in data["events"]
    ) or '<tr><td colspan="5">No recorded events</td></tr>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="5"><title>ALVIONTA Core · Run monitor</title><style>{_CSS}</style></head>
<body><header><div class="wrap top"><div><h1>ALVIONTA Core</h1><p class="sub">Local run monitor · read-only</p></div><a class="refresh" href="/">Refresh</a></div></header>
<main class="wrap">
<div class="top" style="margin-bottom:14px"><div><h2 style="margin:0">Workflow overview</h2><small>Run <code>{_esc(data["run_id"])}</code></small></div><small>Refreshes every 5 seconds</small></div>
{alert_html}
<div class="cards">
<div class="card"><h3>Completed</h3><p class="metric">{statuses["done"]} / {count}</p><small>Persisted tasks</small></div>
<div class="card"><h3>Running</h3><p class="metric">{statuses["running"]}</p><small>Recorded leases</small></div>
<div class="card"><h3>Pending</h3><p class="metric">{statuses["pending"]}</p><small>Waiting or ready</small></div>
<div class="card"><h3>Needs review</h3><p class="metric">{statuses["needs_review"]}</p><small>Recorded uncertain outcomes</small></div>
</div>
<section><h2>Budget reservations</h2><p class="metric">{_esc(data["allocated"])} / {_esc(data["budget"])} <small>units</small></p>
<div class="bar" role="progressbar" aria-label="Reserved budget" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{ratio}"><span style="width:{ratio}%"></span></div>
<small>{_esc(data["remaining"])} units remaining · reservations are not actual provider charges</small></section>
<section><h2>Tasks</h2><div class="table-scroll"><table><thead><tr><th>Task</th><th>Dispatch state</th><th>Stored status</th><th>Attempt</th><th>Reserve</th><th>Approval</th><th>External dispatch</th></tr></thead><tbody>{task_rows}</tbody></table></div></section>
<section><h2>Recent events</h2><small>Last 100 recorded transitions · UTC</small><div class="table-scroll"><table class="timeline"><thead><tr><th>ID</th><th>Time</th><th>Event</th><th>Task</th><th>Status</th></tr></thead><tbody>{event_rows}</tbody></table></div></section>
<p class="foot">This monitor has no state-changing actions. Task identifiers are visible; prompts, results and lease tokens are not displayed. Local access only.</p></main></body></html>"""


def make_server(database: str | Path, run_id: str, port: int = 8765) -> ThreadingHTTPServer:
    # Only bind IPv4 loopback and accept its Host header, not arbitrary origins.
    # This is not a user authentication boundary; any local process can connect.
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def _response(self, status, content):
            body = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self._response(403, "Forbidden host")
                return
            if self.path != "/":
                self._response(404, "Not found")
                return
            try:
                page = render_dashboard(inspect_run(database, run_id))
            except (sqlite3.Error, KeyError, OSError, ValueError, TypeError):
                self._response(503, "Run unavailable. Check database and schema locally.")
                return
            self._response(200, page)
        def do_POST(self):
            self._response(405, "Read-only monitor")
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def demo_database(database: Path) -> str:
    """Create synthetic state; no provider call and no real user information."""
    q = Queue(database)
    run = q.create_run([
        TaskSpec("prepare brief"),
        TaskSpec("model review", ("prepare brief",), reserve=6),
        TaskSpec("format report", ("model review",)),
        TaskSpec("optional translation", reserve=5),
        TaskSpec("publish preview", requires_approval=True, reserve=2),
    ], budget=8)
    q.finish(q.claim(run), {"synthetic": True})
    claim = q.claim(run)
    q.begin_external(claim)
    q.finish(claim, success=False)
    return run


def serve_monitor(database: Path | None, run_id: str | None, *, port: int = 8765, demo: bool = False):
    with TemporaryDirectory() as directory:
        if demo:
            database = Path(directory) / "demo.sqlite"
            run_id = demo_database(database)
        if database is None or run_id is None:
            raise ValueError("database and run ID required")
        inspect_run(database, run_id)  # Fail before binding if missing/incompatible.
        with make_server(database, run_id, port) as server:
            print(f"Read-only monitor: http://127.0.0.1:{server.server_port}/ (Ctrl+C to stop)", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass

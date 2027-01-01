from http.client import HTTPConnection
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from alvionta_core import Queue, TaskSpec
from alvionta_core.monitor import inspect_run, render_dashboard, make_server, demo_database


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "queue.sqlite"

    def test_read_only_expired_lease_and_privacy(self):
        q = Queue(self.path, clock=lambda: 100.0)
        run = q.create_run([TaskSpec("<script>alert(1)</script>", payload="private-prompt", reserve=3),
                            TaskSpec("other", payload="private-prompt")], budget=3)
        job = q.claim(run, lease_seconds=1)
        before = self.path.read_bytes()
        view = inspect_run(self.path, run, now=102.0)
        page = render_dashboard(view)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(view["tasks"][0]["status"], "running")
        self.assertEqual(view["tasks"][0]["reason"], "lease_expired")
        self.assertEqual(view["tasks"][1]["reason"], "review_required")
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("private-prompt", page)
        self.assertNotIn(job.token, page)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM tasks WHERE key=?", (job.key,)).fetchone()[0], "running")

    def test_http_local_host_readonly_and_headers(self):
        run = demo_database(self.path)
        with make_server(self.path, run, port=0) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for method, url, headers, expected in [
                    ("GET", "/", {}, 200),
                    ("GET", "/", {"Host": "untrusted.test"}, 403),
                    ("GET", "/private", {}, 404),
                    ("POST", "/", {}, 405),
                ]:
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        conn.request(method, url, headers=headers)
                        with conn.getresponse() as response:
                            body = response.read().decode()
                            self.assertEqual(response.status, expected)
                            self.assertEqual(response.getheader("Cache-Control"), "no-store")
                            self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
                            if expected == 200:
                                self.assertIn("Workflow overview", body)
                                self.assertIn("Needs review", body)
                                self.assertNotIn("synthetic", body)
                    finally:
                        conn.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_missing_database_is_not_created(self):
        with self.assertRaises(FileNotFoundError):
            inspect_run(self.path, "missing")
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()

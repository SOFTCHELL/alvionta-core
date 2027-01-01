from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from alvionta_core import Queue, TaskSpec
from alvionta_core.providers import (
    ChatAdapter, ClaudeAdapter, MockAdapter, ModelRequest, ModelResult,
    ModelRoute, OpenAIAdapter, ProviderError, dispatch_model,
)


class TransportFixture:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "queue.sqlite"
        self.now = 100.0
        self.q = Queue(self.path, clock=lambda: self.now)
        self.request = ModelRequest("test-model", "Synthetic prompt", 32)

    def claim(self):
        run = self.q.create_run([TaskSpec("model", payload={"route": "chosen", "prompt": "Synthetic prompt"},
                                         reserve=2, requires_approval=True)], budget=2)
        self.q.decide_approval(run, "model", approved=True)
        return self.q.claim(run, lease_seconds=10)

    def test_openai_responses_shape_and_usage(self):
        t = TransportFixture({"status": "completed", "id": "resp-fixture", "output": [
            {"type": "reasoning"},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": "Hello"}]},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": " world"}]},
        ], "usage": {"input_tokens": 5, "output_tokens": 9}})
        result = OpenAIAdapter("fixture-key", transport=t).generate(self.request)
        self.assertEqual(result, ModelResult("Hello world", "resp-fixture", 5, 9))
        scheme, host, path, port, headers, body, timeout = t.calls[0]
        self.assertEqual((scheme, host, path, port), ("https", "api.openai.com", "/v1/responses", 443))
        self.assertEqual(headers["Authorization"], "Bearer fixture-key")
        self.assertEqual(body, {"model": "test-model", "input": "Synthetic prompt",
                                "max_output_tokens": 32, "store": False, "stream": False})

    def test_claude_messages_shape_and_usage(self):
        t = TransportFixture({"id": "msg-fixture", "type": "message", "role": "assistant",
                              "stop_reason": "end_turn", "content": [
                                  {"type": "thinking", "thinking": "ignored"},
                                  {"type": "text", "text": "Hello"},
                                  {"type": "text", "text": " Claude"},
                              ], "usage": {"input_tokens": 7, "output_tokens": 11}})
        result = ClaudeAdapter("fixture-key", transport=t).generate(self.request)
        self.assertEqual(result, ModelResult("Hello Claude", "msg-fixture", 7, 11))
        scheme, host, path, port, headers, body, timeout = t.calls[0]
        self.assertEqual((scheme, host, path, port), ("https", "api.anthropic.com", "/v1/messages", 443))
        self.assertEqual(headers["x-api-key"], "fixture-key")
        self.assertEqual(headers["anthropic-version"], "2026-10-21")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(body["messages"], [{"role": "user", "content": "Synthetic prompt"}])
        self.assertEqual(body["max_tokens"], 32)
        self.assertIs(body["stream"], False)

    def test_chat_deepseek_and_ollama(self):
        response = {"id": "chat-fixture", "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": "Output"}}
        ], "usage": {"prompt_tokens": 2, "completion_tokens": 3}}
        for provider, key, endpoint in [
            ("deepseek", "fixture-key", ("https", "api.deepseek.com", "/chat/completions", 443)),
            ("ollama", None, ("http", "127.0.0.1", "/v1/chat/completions", 11434)),
        ]:
            t = TransportFixture(response)
            self.assertEqual(ChatAdapter(provider, api_key=key, transport=t).generate(self.request),
                             ModelResult("Output", "chat-fixture", 2, 3))
            self.assertEqual(t.calls[0][:4], endpoint)
            self.assertEqual(t.calls[0][5]["max_tokens"], 32)
            self.assertEqual("Authorization" in t.calls[0][4], key is not None)

    def test_incomplete_and_refusal_are_not_success(self):
        cases = [
            (OpenAIAdapter, {"status": "incomplete", "output": []}),
            (OpenAIAdapter, {"status": "completed", "output": [
                {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}]}),
            (ClaudeAdapter, {"type": "message", "role": "assistant", "stop_reason": "max_tokens", "content": []}),
            (ClaudeAdapter, {"type": "message", "role": "assistant", "stop_reason": "refusal", "content": []}),
        ]
        for cls, response in cases:
            with self.subTest(cls=cls, response=response):
                t = TransportFixture(response)
                with self.assertRaises(ProviderError):
                    cls("fixture-key", transport=t).generate(self.request)
                self.assertEqual(len(t.calls), 1)

    def test_error_sanitization_and_no_retry_or_fallback(self):
        claim = self.claim()
        t = TransportFixture(TimeoutError("sensitive fixture body"))
        fallback = TransportFixture({})
        routes = {"chosen": ModelRoute(ClaudeAdapter("fixture-key", transport=t), "model"),
                  "other": ModelRoute(OpenAIAdapter("fixture-key", transport=fallback), "other")}
        self.assertEqual(dispatch_model(self.q, claim, routes).state, "needs_review")
        self.assertEqual(dispatch_model(self.q, claim, routes).state, "not_dispatched")
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(len(fallback.calls), 0)
        self.assertEqual(self.q.snapshot(claim.run_id)["tasks"][0]["status"], "needs_review")
        self.assertNotIn("sensitive fixture body", json.dumps(self.q.events(claim.run_id)))

    def test_concurrent_dispatch_same_claim_only_once(self):
        claim = self.claim()
        calls = []
        class Adapter:
            def generate(self, req):
                calls.append(req)
                return ModelResult("done")
        routes = {"chosen": ModelRoute(Adapter(), "model")}
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: dispatch_model(self.q, claim, routes), range(8)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(o.state == "completed" for o in outcomes), 1)
        self.assertEqual(self.q.snapshot(claim.run_id)["allocated"], 2)
        self.assertEqual(sum(e["kind"] == "external_dispatch_started" for e in self.q.events(claim.run_id)), 1)

    def test_no_dispatch_if_expired_paused_unreserved_or_tampered(self):
        claim = self.claim()
        routes = {"chosen": ModelRoute(MockAdapter(), "model")}
        tampered = replace(claim, payload={"route": "chosen", "prompt": "other"})
        self.assertEqual(dispatch_model(self.q, tampered, routes).state, "not_dispatched")
        self.q.pause(claim.run_id)
        self.assertEqual(dispatch_model(self.q, claim, routes).state, "not_dispatched")
        self.q.pause(claim.run_id, False)
        self.now += 10
        self.assertEqual(dispatch_model(self.q, claim, routes).state, "not_dispatched")
        run = self.q.create_run([TaskSpec("free", payload={"route": "chosen", "prompt": "x"})], budget=0)
        with self.assertRaises(ValueError):
            dispatch_model(self.q, self.q.claim(run), routes)

    def test_stale_success_never_replays(self):
        claim = self.claim()
        parent = self
        calls = []
        class Adapter:
            def generate(self, req):
                calls.append(req)
                parent.now += 11
                return ModelResult("late")
        routes = {"chosen": ModelRoute(Adapter(), "model")}
        self.assertEqual(dispatch_model(self.q, claim, routes).state, "stale")
        self.assertEqual(dispatch_model(self.q, claim, routes).state, "not_dispatched")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.q.snapshot(claim.run_id)["tasks"][0]["status"], "needs_review")

    def test_live_example_rejects_missing_opt_in(self):
        p = subprocess.run([sys.executable, "-m", "examples.model_workflow", "--provider", "claude"],
                           capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 2)
        self.assertIn("requires --live", p.stderr)

    def test_v02_migration_blocks_legacy_paid_dispatch(self):
        # Downgrade a disposable current database schema to v0.2's columns.
        claim = self.claim()
        with sqlite3.connect(self.path) as db:
            db.execute("ALTER TABLE tasks DROP COLUMN dispatch_started")
        q = Queue(self.path, clock=lambda: self.now)
        self.assertFalse(q.begin_external(claim))
        self.assertTrue(q.snapshot(claim.run_id)["tasks"][0]["dispatch_started"])

    def test_local_http_transport_and_redirect_not_followed(self):
        requests = []
        response = {"id": "local-fixture", "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": "local test"}}]}
        state = {"redirect": False}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                if state["redirect"]:
                    self.send_response(307)
                    self.send_header("Location", "/should-not-follow")
                    self.end_headers()
                else:
                    b = json.dumps(response).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                adapter = ChatAdapter("ollama", port=server.server_port)
                self.assertEqual(adapter.generate(self.request).text, "local test")
                state["redirect"] = True
                with self.assertRaises(ProviderError):
                    adapter.generate(self.request)
                self.assertEqual([p for p, _ in requests], ["/v1/chat/completions"] * 2)
            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()

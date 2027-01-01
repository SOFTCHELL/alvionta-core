"""Explicit single-request text adapters; no provider calls on import or construction."""
from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
import math
from typing import Any, Callable, Mapping, Protocol

from .scheduler import Claim, Queue

_MAX_RESPONSE = 2 * 1024 * 1024
_MAX_PROMPT = 256 * 1024


class ProviderError(RuntimeError):
    """Sanitized failure; whether the provider processed a request may be unknown."""


@dataclass(frozen=True)
class ModelRequest:
    model: str
    prompt: str
    max_output_tokens: int

    def __post_init__(self):
        if not isinstance(self.model, str) or not self.model.strip() or len(self.model) > 256:
            raise ValueError("model must be a nonempty identifier (max 256 characters)")
        if not isinstance(self.prompt, str) or not self.prompt or len(self.prompt.encode("utf-8")) > _MAX_PROMPT:
            raise ValueError("prompt must be nonempty and at most 256 KiB")
        if type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens <= 65536:
            raise ValueError("max_output_tokens must be an integer from 1 to 65536")


@dataclass(frozen=True)
class ModelResult:
    text: str
    response_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    def __post_init__(self):
        if not isinstance(self.text, str) or not self.text or len(self.text.encode("utf-8")) > _MAX_RESPONSE:
            raise ValueError("provider text is missing or too large")
        if self.response_id is not None and (not isinstance(self.response_id, str)
                                             or len(self.response_id) > 256):
            raise ValueError("invalid response identifier")
        for val in (self.input_tokens, self.output_tokens):
            if val is not None and (type(val) is not int or val < 0 or val > 2**63 - 1):
                raise ValueError("invalid usage count")

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "response_id": self.response_id,
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


class Adapter(Protocol):
    def generate(self, request: ModelRequest) -> ModelResult: ...


@dataclass(frozen=True)
class ModelRoute:
    adapter: Adapter
    model: str
    max_output_tokens: int = 256

    def __post_init__(self):
        ModelRequest(self.model, "validation", self.max_output_tokens)


@dataclass(frozen=True)
class DispatchOutcome:
    state: str
    result: ModelResult | None = None


# Trusted, injectable transport for tests. A route is application configuration,
# never a URL/model or credential selected by untrusted task content.
Transport = Callable[[str, str, str, int, dict[str, str], dict[str, Any], float], dict[str, Any]]


def _timeout(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= 120:
        raise ValueError("timeout must be in (0, 120] seconds")
    return float(value)


def _post_json(scheme: str, host: str, path: str, port: int,
               headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    """One HTTP POST, no redirects, retry loop, proxy or streaming.

    Timeout is a socket I/O timeout, not a guaranteed whole-request deadline.
    All failures are reported without raw body, headers, prompt or URL.
    """
    connection = None
    try:
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        connection = cls(host, port, timeout=timeout)
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        connection.request("POST", path, body=data, headers=headers)
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise ProviderError("provider returned a non-success HTTP status")
            raw = response.read(_MAX_RESPONSE + 1)
        if len(raw) > _MAX_RESPONSE:
            raise ProviderError("provider response exceeded the size limit")
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ProviderError("provider response was not a JSON object")
        return obj
    except ProviderError:
        raise
    except Exception:
        raise ProviderError("provider request or response failed; outcome uncertain") from None
    finally:
        if connection is not None:
            connection.close()


def _headers(key: str | None) -> dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    if key is not None:
        if not isinstance(key, str) or not key.strip() or any(not 33 <= ord(c) <= 126 for c in key):
            raise ValueError("API key must be a nonempty ASCII token")
        h["Authorization"] = "Bearer " + key
    return h


def _usage(response: dict[str, Any], input_key: str, output_key: str) -> tuple[int | None, int | None]:
    usage = response.get("usage")
    if usage is None:
        return None, None
    if not isinstance(usage, dict):
        raise ValueError("invalid usage")
    return usage.get(input_key), usage.get(output_key)


class MockAdapter:
    """Offline fixture adapter: never transmits the prompt or opens a socket."""
    def generate(self, request: ModelRequest) -> ModelResult:
        return ModelResult("Offline mock response", "mock-response")


class OpenAIAdapter:
    """OpenAI Responses API, text-only and no tool execution."""
    def __init__(self, api_key: str, *, timeout: float = 30, transport: Transport = _post_json):
        if api_key is None:
            raise ValueError("OpenAI API key required")
        self._headers = _headers(api_key)
        self.timeout = _timeout(timeout)
        self._transport = transport

    def generate(self, request: ModelRequest) -> ModelResult:
        try:
            obj = self._transport("https", "api.openai.com", "/v1/responses", 443, self._headers,
                                  {"model": request.model, "input": request.prompt,
                                   "max_output_tokens": request.max_output_tokens, "store": False,
                                   "stream": False}, self.timeout)
            if obj.get("status") != "completed" or not isinstance(obj.get("output"), list):
                raise ValueError("incomplete response")
            parts = []
            for item in obj["output"]:
                if item.get("type") == "reasoning":
                    continue
                if item.get("type") != "message":
                    raise ValueError("unexpected nontext output")
                if item.get("role") != "assistant" or item.get("status", "completed") != "completed":
                    raise ValueError("unexpected message")
                for part in item["content"]:
                    if part.get("type") == "refusal":
                        raise ValueError("model refusal")
                    if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                        parts.append(part["text"])
            return ModelResult("".join(parts), obj.get("id"), *_usage(obj, "input_tokens", "output_tokens"))
        except Exception:
            raise ProviderError("OpenAI outcome or response could not be verified") from None


class ClaudeAdapter:
    """Anthropic Messages API, text-only, with explicit API version."""
    def __init__(self, api_key: str, *, timeout: float = 30, transport: Transport = _post_json):
        if api_key is None:
            raise ValueError("Anthropic API key required")
        headers = _headers(api_key)
        headers["x-api-key"] = headers.pop("Authorization").removeprefix("Bearer ")
        headers["anthropic-version"] = "2026-10-21"
        self._headers = headers
        self.timeout = _timeout(timeout)
        self._transport = transport

    def generate(self, request: ModelRequest) -> ModelResult:
        try:
            obj = self._transport("https", "api.anthropic.com", "/v1/messages", 443, self._headers,
                                  {"model": request.model, "max_tokens": request.max_output_tokens,
                                   "messages": [{"role": "user", "content": request.prompt}],
                                   "stream": False}, self.timeout)
            if (obj.get("type") != "message" or obj.get("role") != "assistant"
                    or obj.get("stop_reason") != "end_turn" or not isinstance(obj.get("content"), list)):
                raise ValueError("incomplete or nontext response")
            parts = []
            for block in obj["content"]:
                if block.get("type") in ("thinking", "redacted_thinking"):
                    continue
                if block.get("type") != "text" or not isinstance(block.get("text"), str):
                    raise ValueError("unexpected content")
                parts.append(block["text"])
            return ModelResult("".join(parts), obj.get("id"), *_usage(obj, "input_tokens", "output_tokens"))
        except Exception:
            raise ProviderError("Claude outcome or response could not be verified") from None


class ChatAdapter:
    """Explicit DeepSeek or localhost Ollama Chat Completions adapter.

    Hosts are fixed by the implementation; external URLs and redirects are not
    accepted. Custom providers can implement Adapter with their own policy.
    """
    def __init__(self, provider: str, *, api_key: str | None = None,
                 port: int = 11434, timeout: float = 30, transport: Transport = _post_json):
        if provider == "deepseek":
            if api_key is None:
                raise ValueError("DeepSeek API key required")
            self._endpoint = ("https", "api.deepseek.com", "/chat/completions", 443)
        elif provider == "ollama":
            if api_key is not None:
                raise ValueError("local Ollama does not use a remote API key")
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("invalid local Ollama port")
            self._endpoint = ("http", "127.0.0.1", "/v1/chat/completions", port)
        else:
            raise ValueError("provider must be deepseek or ollama")
        self._headers = _headers(api_key)
        self.timeout = _timeout(timeout)
        self._transport = transport

    def generate(self, request: ModelRequest) -> ModelResult:
        try:
            obj = self._transport(*self._endpoint, self._headers,
                                  {"model": request.model, "messages": [{"role": "user", "content": request.prompt}],
                                   "max_tokens": request.max_output_tokens, "stream": False}, self.timeout)
            choices = obj["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError("unexpected choices")
            choice = choices[0]
            message = choice["message"]
            if (choice.get("finish_reason") != "stop" or message.get("role") != "assistant"
                    or message.get("tool_calls") or message.get("refusal")):
                raise ValueError("nontext or incomplete response")
            return ModelResult(message["content"], obj.get("id"),
                               *_usage(obj, "prompt_tokens", "completion_tokens"))
        except Exception:
            raise ProviderError("chat provider outcome or response could not be verified") from None


def dispatch_model(queue: Queue, claim: Claim, routes: Mapping[str, ModelRoute]) -> DispatchOutcome:
    """Dispatch an explicitly reserved claim once, through a configured route.

    Task payload must be {"route": name, "prompt": text}; model, provider and
    credentials are trusted route configuration. Dependency outputs are NOT
    forwarded implicitly. No fallback or retries. Never call with an old worker's
    copied claim in another process; the local marker is additional protection.
    """
    if claim.reserve <= 0:
        raise ValueError("model tasks require a positive reservation, even on localhost")
    payload = claim.payload
    if not isinstance(payload, dict) or set(payload) != {"route", "prompt"} or not isinstance(payload["route"], str):
        raise ValueError("model task payload must contain route and prompt only")
    route = routes.get(payload["route"])
    if not isinstance(route, ModelRoute):
        raise ValueError("route is not configured")
    request = ModelRequest(route.model, payload["prompt"], route.max_output_tokens)
    if not queue.begin_external(claim):
        return DispatchOutcome("not_dispatched")
    try:
        result = route.adapter.generate(request)
        if not isinstance(result, ModelResult):
            raise ProviderError("invalid provider result")
    except Exception:
        # Deliberately discard provider exception details (could contain secrets).
        try:
            accepted = queue.finish(claim, success=False)
        except Exception:
            return DispatchOutcome("uncertain")
        return DispatchOutcome("needs_review" if accepted else "stale")
    # If persistence fails after remote success, never retry the request. The
    # durable dispatch marker survives; the expired claim enters review.
    try:
        accepted = queue.finish(claim, result.as_dict())
    except Exception:
        return DispatchOutcome("uncertain")
    return DispatchOutcome("completed", result) if accepted else DispatchOutcome("stale")

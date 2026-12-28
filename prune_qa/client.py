"""Thin httpx wrapper for testing Prune with auth styles, SSE streaming, throttling, and redaction."""

from __future__ import annotations

import json
import re
import shlex
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx

from prune_qa.throttle import RouteThrottle

REDACTED = "<REDACTED>"

_SECRET_PATTERNS = [
    re.compile(r"prune_[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]{10,}", re.IGNORECASE),
]

_SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "x-prune-key",
        "x-api-key",
        "x-admin-secret",
        "cookie",
        "set-cookie",
    }
)


class AuthStyle(StrEnum):
    BEARER = "bearer"
    X_PRUNE_KEY = "x-prune-key"
    X_API_KEY = "x-api-key"
    NONE = "none"


def redact_text(text: str, extra_secrets: list[str] | None = None) -> str:
    """Scrub API keys and bearer tokens from arbitrary strings."""
    result = text
    for secret in extra_secrets or []:
        if secret and len(secret) >= 4:
            result = result.replace(secret, REDACTED)
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(
            lambda m: "Bearer " + REDACTED if m.group(0).lower().startswith("bearer ") else REDACTED,
            result,
        )
    return result


def redact_headers(
    headers: dict[str, str],
    extra_secrets: list[str] | None = None,
) -> dict[str, str]:
    """Return a copy of headers with auth credentials replaced by placeholders."""
    clean: dict[str, str] = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk == "authorization":
            clean[k] = f"Bearer {REDACTED}" if v.lower().startswith("bearer ") else REDACTED
        elif lk in _SENSITIVE_HEADER_NAMES:
            clean[k] = REDACTED
        else:
            clean[k] = redact_text(v, extra_secrets)
    return clean


@dataclass
class RecordedExchange:
    """Redacted snapshot of a single HTTP request/response for reports and triage."""

    method: str
    url: str
    request_headers: dict[str, str]
    request_body: Any
    status_code: int
    response_headers: dict[str, str]
    response_body: str
    elapsed_ms: float
    run_id: str | None = None
    receipt: dict[str, Any] | None = None
    sse_events: list[str] = field(default_factory=list)
    finished_at: float = field(default_factory=time.monotonic)

    def to_curl(self) -> str:
        """Build a copy-paste curl command with secrets replaced by $PRUNE_API_KEY."""
        parts = ["curl", "-i", "-X", self.method, shlex.quote(self.url)]
        for k, v in self.request_headers.items():
            lk = k.lower()
            if lk == "authorization":
                val = "Bearer $PRUNE_API_KEY"
            elif lk in ("x-prune-key", "x-api-key"):
                val = "$PRUNE_API_KEY"
            else:
                val = v
            parts.extend(["-H", shlex.quote(f"{k}: {val}")])
        if self.request_body is not None:
            if isinstance(self.request_body, (dict, list)):
                payload = json.dumps(self.request_body, separators=(",", ":"))
            else:
                payload = str(self.request_body)
            parts.extend(["-d", shlex.quote(payload)])
        return " \\\n  ".join(parts)


@dataclass
class SSEStreamResult:
    """Result of consuming an SSE streaming endpoint."""

    status_code: int
    headers: dict[str, str]
    events: list[str]
    parsed_chunks: list[dict[str, Any]]
    saw_done: bool
    elapsed_ms: float
    raw_text: str
    text: str = ""
    usage: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None
    finish_reasons: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, str]] = field(default_factory=list)
    bad_lines: list[str] = field(default_factory=list)  # lines that are not valid SSE data
    first_text_ms: float | None = None
    cut_off: str = ""  # set if the connection broke before the response ended

    def add_line(self, line: str) -> None:
        """Read one line of the stream."""
        if not line or line.startswith((":", "event:", "id:", "retry:")):
            return
        if not line.startswith("data:"):
            self.bad_lines.append(line)
            return
        payload = line[5:].strip()
        self.events.append(payload)
        if payload == "[DONE]":
            self.saw_done = True
            return
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            chunk = None
        if not isinstance(chunk, dict):
            self.bad_lines.append(line)
            return
        self.parsed_chunks.append(chunk)
        self.usage = chunk.get("usage") or self.usage
        if isinstance(chunk.get("prune_metadata"), dict):
            self.receipt = chunk["prune_metadata"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            self.text += delta.get("content") or ""
            for part in delta.get("tool_calls") or []:
                self._merge_tool_call(part)
            if choice.get("finish_reason"):
                self.finish_reasons.append(choice["finish_reason"])

    def _merge_tool_call(self, part: dict[str, Any]) -> None:
        """A tool call can arrive in pieces that share an index. Join them into name and arguments."""
        index = part.get("index", 0)
        while len(self.tool_calls) <= index:
            self.tool_calls.append({"name": "", "arguments": ""})
        function = part.get("function") or {}
        for name in ("name", "arguments"):
            self.tool_calls[index][name] += function.get(name) or ""


class PruneClient:
    """Thin, production-safe HTTP client for Prune black-box testing."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        auth_style: AuthStyle = AuthStyle.BEARER,
        timeout_s: float = 45.0,
        throttle: RouteThrottle | None = None,
        extra_secrets: list[str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.auth_style = auth_style
        self.throttle = throttle or RouteThrottle(enabled=True)
        self._extra_secrets = list(extra_secrets or [])
        if api_key:
            self._extra_secrets.append(api_key)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_s,
            transport=transport,
        )
        self.history: list[RecordedExchange] = []

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PruneClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def build_auth_headers(
        self,
        api_key: str | None = None,
        auth_style: AuthStyle | None = None,
    ) -> dict[str, str]:
        key = self._api_key if api_key is None else api_key
        style = self.auth_style if auth_style is None else auth_style
        if not key or style == AuthStyle.NONE:
            return {}
        if style == AuthStyle.BEARER:
            return {"Authorization": f"Bearer {key}"}
        if style == AuthStyle.X_PRUNE_KEY:
            return {"X-Prune-Key": key}
        if style == AuthStyle.X_API_KEY:
            return {"x-api-key": key}
        return {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        content: bytes | str | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        api_key: str | None = None,
        auth_style: AuthStyle | None = None,
        run_id: str | None = None,
        auto_run_id: bool = True,
        skip_throttle: bool = False,
    ) -> httpx.Response:
        """Send an HTTP request, enforce rate limits, and record a redacted exchange."""
        if not skip_throttle:
            self.throttle.acquire(path)

        req_headers: dict[str, str] = {}
        req_headers.update(self.build_auth_headers(api_key=api_key, auth_style=auth_style))
        effective_run_id = run_id
        if effective_run_id is None and auto_run_id and path.startswith("/v1/"):
            effective_run_id = f"qa-{uuid.uuid4().hex[:12]}"
        if effective_run_id:
            req_headers["X-Prune-Run-Id"] = effective_run_id
        if headers:
            req_headers.update(headers)
        if json_body is not None and not any(k.lower() == "content-type" for k in req_headers):
            req_headers["Content-Type"] = "application/json"

        start = time.perf_counter()
        try:
            response = self._client.request(
                method=method.upper(),
                url=path,
                json=json_body,
                content=content,
                params=params,
                headers=req_headers,
            )
        except httpx.TransportError as exc:
            self._record_no_response(method.upper(), path, req_headers, json_body, start, effective_run_id, exc)
            raise
        elapsed_ms = (time.perf_counter() - start) * 1000.0

        receipt = None
        try:
            data = response.json()
            if isinstance(data, dict) and isinstance(data.get("prune_metadata"), dict):
                receipt = data["prune_metadata"]
        except Exception:
            pass

        redacted_body = redact_text(response.text[:8000], self._extra_secrets)
        recorded_req_body: Any = json_body if json_body is not None else (
            redact_text(content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content, self._extra_secrets)
            if content is not None
            else None
        )
        exchange = RecordedExchange(
            method=method.upper(),
            url=str(response.request.url),
            request_headers=redact_headers(req_headers, self._extra_secrets),
            request_body=recorded_req_body,
            status_code=response.status_code,
            response_headers=redact_headers(dict(response.headers), self._extra_secrets),
            response_body=redacted_body,
            elapsed_ms=round(elapsed_ms, 2),
            run_id=effective_run_id,
            receipt=receipt,
        )
        self.history.append(exchange)
        return response

    def _record_no_response(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        json_body: Any,
        start: float,
        run_id: str | None,
        exc: httpx.TransportError,
    ) -> None:
        """Keep a failed request for the report too. Status 0 means that no full response arrived."""
        self.history.append(
            RecordedExchange(
                method=method,
                url=f"{self.base_url}{path}",
                request_headers=redact_headers(headers, self._extra_secrets),
                request_body=json_body,
                status_code=0,
                response_headers={},
                response_body=redact_text(f"no response: {type(exc).__name__}: {exc}", self._extra_secrets),
                elapsed_ms=round((time.perf_counter() - start) * 1000.0, 2),
                run_id=run_id,
            )
        )

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", path, **kwargs)

    @staticmethod
    def _chat_body(model: str, prompt: str, extra: dict[str, Any]) -> dict[str, Any]:
        messages = [{"role": "user", "content": prompt}]
        return {"model": model, "messages": messages, "max_tokens": 32, "temperature": 0, **extra}

    def chat(
        self,
        model: str,
        prompt: str,
        *,
        path: str = "/v1/chat/completions",
        headers: dict[str, str] | None = None,
        **extra: Any,
    ) -> httpx.Response:
        """Send one user message. Extra keyword arguments go into the request body."""
        return self.post(path, json_body=self._chat_body(model, prompt, extra), headers=headers)

    def chat_stream(
        self,
        model: str,
        prompt: str,
        *,
        path: str = "/v1/chat/completions",
        headers: dict[str, str] | None = None,
        max_events: int | None = None,
        **extra: Any,
    ) -> SSEStreamResult:
        """Like ``chat``, but streamed, and asking for token counts at the end."""
        body = self._chat_body(model, prompt, {"stream": True, "stream_options": {"include_usage": True}, **extra})
        return self.stream_post(path, json_body=body, headers=headers, max_events=max_events)

    def stream_post(
        self,
        path: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
        run_id: str | None = None,
        max_events: int | None = None,
    ) -> SSEStreamResult:
        """POST to an SSE streaming endpoint and parse ``data: ...`` frames."""
        self.throttle.acquire(path)

        req_headers = self.build_auth_headers()
        effective_run_id = run_id or f"qa-stream-{uuid.uuid4().hex[:12]}"
        req_headers["X-Prune-Run-Id"] = effective_run_id
        req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)

        raw_lines: list[str] = []
        start = time.perf_counter()
        try:
            with self._client.stream("POST", path, json=json_body, headers=req_headers) as resp:
                result = SSEStreamResult(
                    status_code=resp.status_code,
                    headers=dict(resp.headers),
                    events=[],
                    parsed_chunks=[],
                    saw_done=False,
                    elapsed_ms=0.0,
                    raw_text="",
                )
                try:
                    for line in resp.iter_lines():
                        raw_lines.append(line)
                        if not resp.is_success:
                            continue  # an error body, kept in raw_text
                        result.add_line(line)
                        if result.text and result.first_text_ms is None:
                            result.first_text_ms = (time.perf_counter() - start) * 1000.0
                        if max_events is not None and len(result.events) >= max_events:
                            break
                except httpx.RemoteProtocolError as exc:
                    # The gateway hung up mid-stream. The test decides whether that is right.
                    result.cut_off = redact_text(str(exc), self._extra_secrets)
        except httpx.TransportError as exc:
            self._record_no_response("POST", path, req_headers, json_body, start, effective_run_id, exc)
            raise
        result.elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        result.raw_text = "\n".join(raw_lines)

        self.history.append(
            RecordedExchange(
                method="POST",
                url=f"{self.base_url}{path}",
                request_headers=redact_headers(req_headers, self._extra_secrets),
                request_body=json_body,
                status_code=result.status_code,
                response_headers=redact_headers(result.headers, self._extra_secrets),
                response_body=redact_text(result.raw_text[:8000], self._extra_secrets),
                elapsed_ms=result.elapsed_ms,
                run_id=effective_run_id,
                receipt=result.receipt,
                sse_events=result.events[:50],
            )
        )
        return result

    def iter_history(self) -> Iterator[RecordedExchange]:
        return iter(self.history)

    @property
    def last_exchange(self) -> RecordedExchange | None:
        return self.history[-1] if self.history else None

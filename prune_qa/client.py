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
        response = self._client.request(
            method=method.upper(),
            url=path,
            json=json_body,
            content=content,
            params=params,
            headers=req_headers,
        )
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

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", path, **kwargs)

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

        events: list[str] = []
        parsed_chunks: list[dict[str, Any]] = []
        saw_done = False
        raw_lines: list[str] = []

        start = time.perf_counter()
        with self._client.stream("POST", path, json=json_body, headers=req_headers) as resp:
            status_code = resp.status_code
            resp_headers = dict(resp.headers)
            for line in resp.iter_lines():
                raw_lines.append(line)
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    events.append(payload)
                    if payload == "[DONE]":
                        saw_done = True
                    else:
                        try:
                            obj = json.loads(payload)
                            if isinstance(obj, dict):
                                parsed_chunks.append(obj)
                        except json.JSONDecodeError:
                            pass
                    if max_events is not None and len(events) >= max_events:
                        break
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        raw_text = "\n".join(raw_lines)

        receipt = None
        for chunk in reversed(parsed_chunks):
            if isinstance(chunk.get("prune_metadata"), dict):
                receipt = chunk["prune_metadata"]
                break

        self.history.append(
            RecordedExchange(
                method="POST",
                url=f"{self.base_url}{path}",
                request_headers=redact_headers(req_headers, self._extra_secrets),
                request_body=json_body,
                status_code=status_code,
                response_headers=redact_headers(resp_headers, self._extra_secrets),
                response_body=redact_text(raw_text[:8000], self._extra_secrets),
                elapsed_ms=round(elapsed_ms, 2),
                run_id=effective_run_id,
                receipt=receipt,
                sse_events=events[:50],
            )
        )
        return SSEStreamResult(
            status_code=status_code,
            headers=resp_headers,
            events=events,
            parsed_chunks=parsed_chunks,
            saw_done=saw_done,
            elapsed_ms=round(elapsed_ms, 2),
            raw_text=raw_text,
        )

    def iter_history(self) -> Iterator[RecordedExchange]:
        return iter(self.history)

    @property
    def last_exchange(self) -> RecordedExchange | None:
        return self.history[-1] if self.history else None

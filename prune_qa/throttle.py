"""Production-safe client-side rate limiter.

Prune production rate limits per IP:
- Proxy routes (/v1/chat/completions, /v1/messages, /v1/embeddings, /v1/proxy/*): 2,000 req/hr
- Account routes (/v1/auth/*, /v1/keys*, /v1/audit/*, /v1/runs/*, /v1/batches/*,
  /v1/waste-report, usage/analytics): 10 req/min combined

This module enforces sliding-window limits strictly below production ceilings so the
suite never triggers IP-level throttling or looks abusive.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Literal

RouteBucket = Literal["public", "proxy", "account"]

_PROXY_PREFIXES = (
    "/v1/chat/completions",
    "/v1/messages",
    "/v1/embeddings",
    "/v1/proxy/",
)

_PUBLIC_PREFIXES = (
    "/health",
    "/healthz",
    "/version",
    "/openapi.json",
    "/v1/public-key",
    "/v1/models",
)


def classify_route(path: str) -> RouteBucket:
    """Determine which rate-limit bucket an API path belongs to."""
    clean = path.split("?", 1)[0]
    if any(clean.startswith(p) for p in _PROXY_PREFIXES):
        return "proxy"
    if any(clean.startswith(p) for p in _PUBLIC_PREFIXES):
        return "public"
    return "account"


class SlidingWindowLimiter:
    """Thread-safe sliding window limiter."""

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def _compute_wait(self, now: float) -> float:
        cutoff = now - self.window_seconds
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) < self.max_requests:
            self._timestamps.append(now)
            return 0.0
        oldest = self._timestamps[0]
        return max(0.0, (oldest + self.window_seconds) - now + 0.02)

    def acquire(self) -> float:
        """Block until a request slot is available. Returns total seconds slept."""
        slept = 0.0
        while True:
            with self._lock:
                wait = self._compute_wait(time.monotonic())
            if wait <= 0:
                return slept
            time.sleep(wait)
            slept += wait

    async def acquire_async(self) -> float:
        """Async wait until a request slot is available. Returns total seconds slept."""
        slept = 0.0
        while True:
            with self._lock:
                wait = self._compute_wait(time.monotonic())
            if wait <= 0:
                return slept
            await asyncio.sleep(wait)
            slept += wait


class RouteThrottle:
    """Enforces separate rate ceilings for proxy and account endpoints."""

    def __init__(
        self,
        proxy_rpm: int = 30,
        account_rpm: int = 9,
        enabled: bool = True,
    ) -> None:
        self.enabled = enabled
        self._proxy = SlidingWindowLimiter(max_requests=proxy_rpm, window_seconds=60.0)
        self._account = SlidingWindowLimiter(max_requests=account_rpm, window_seconds=60.0)

    def acquire(self, path: str) -> float:
        if not self.enabled:
            return 0.0
        bucket = classify_route(path)
        if bucket == "proxy":
            return self._proxy.acquire()
        if bucket == "account":
            return self._account.acquire()
        return 0.0

    async def acquire_async(self, path: str) -> float:
        if not self.enabled:
            return 0.0
        bucket = classify_route(path)
        if bucket == "proxy":
            return await self._proxy.acquire_async()
        if bucket == "account":
            return await self._account.acquire_async()
        return 0.0


class FuzzThrottle(RouteThrottle):
    """At most 1 request a second, on top of the limits shared with every other client."""

    def __init__(self, shared: RouteThrottle) -> None:
        super().__init__(enabled=shared.enabled)
        self._shared = shared
        self._per_second = SlidingWindowLimiter(max_requests=1, window_seconds=1.0)

    def acquire(self, path: str) -> float:
        if not self.enabled:
            return 0.0
        return self._shared.acquire(path) + self._per_second.acquire()

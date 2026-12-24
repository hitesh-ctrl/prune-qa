"""Automated failure triage: prune vs upstream vs test vs environment."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import httpx

from prune_qa.client import RecordedExchange


class FailureCategory(StrEnum):
    PRUNE = "prune"
    UPSTREAM = "upstream"
    TEST = "test"
    ENVIRONMENT = "environment"


@dataclass(frozen=True)
class TriageResult:
    category: FailureCategory
    reason: str


_UPSTREAM_HINTS = (
    "overloaded",
    "rate_limit_exceeded",
    "insufficient_quota",
    "capacity",
    "high demand",
    "service_unavailable",
    "bad gateway",
    "upstream",
)

_ENV_EXCEPTIONS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.NetworkError,
    ConnectionError,
    TimeoutError,
    OSError,
)


def classify_failure(
    exc: BaseException | None,
    exchange: RecordedExchange | None,
    *,
    health_ok: bool | None = None,
) -> TriageResult:
    """Classify a test failure into prune / upstream / test / environment.

    Heuristic decision tree:
    1. Network/DNS/timeout exceptions or missing local config -> ``environment``.
    2. HTTP 502/503/504/529 or 429 with an upstream provider header and no Prune shield
       code, while Prune ``/health`` is healthy -> ``upstream``.
    3. HTTP 500 or unexpected 4xx on Prune-owned routes (auth/keys/audit/receipts/shield)
       or assertion failures on Prune headers/receipts/cost math -> ``prune``.
    4. Programming errors inside the test itself (TypeError, KeyError, AttributeError) -> ``test``.
    """
    if exc is not None and isinstance(exc, _ENV_EXCEPTIONS):
        return TriageResult(
            FailureCategory.ENVIRONMENT,
            f"Network or timeout error ({type(exc).__name__}): {exc}",
        )

    if exchange is not None:
        status = exchange.status_code
        headers = {k.lower(): v for k, v in exchange.response_headers.items()}
        body_lower = exchange.response_body.lower()
        provider = headers.get("x-prune-provider")
        shield_code = headers.get("x-prune-shield-code")
        upstream_status = headers.get("x-prune-upstream-status")

        # Explicit upstream status passthrough or provider overload/outage
        if upstream_status and upstream_status.isdigit() and int(upstream_status) in (429, 500, 502, 503, 504, 529):
            return TriageResult(
                FailureCategory.UPSTREAM,
                f"Upstream provider ({provider or 'unknown'}) returned {upstream_status}",
            )

        if status in (502, 503, 504, 529) and not shield_code:
            if health_ok is False:
                return TriageResult(
                    FailureCategory.PRUNE,
                    f"Gateway returned {status} and /health is unhealthy",
                )
            if provider or any(h in body_lower for h in _UPSTREAM_HINTS):
                return TriageResult(
                    FailureCategory.UPSTREAM,
                    f"Upstream provider error (HTTP {status}, provider={provider or 'unknown'})",
                )

        if status == 429 and not shield_code and any(h in body_lower for h in _UPSTREAM_HINTS):
            return TriageResult(
                FailureCategory.UPSTREAM,
                f"Upstream provider rate limit/quota error (provider={provider or 'unknown'})",
            )

        if status >= 500:
            return TriageResult(
                FailureCategory.PRUNE,
                f"Prune returned HTTP {status} on {exchange.method} {exchange.url}",
            )

    if exc is not None:
        if isinstance(exc, AssertionError):
            return TriageResult(
                FailureCategory.PRUNE,
                f"Contract/behavior assertion failed: {str(exc)[:240]}",
            )
        if isinstance(exc, (TypeError, KeyError, ValueError, AttributeError, NameError)):
            return TriageResult(
                FailureCategory.TEST,
                f"Test code error ({type(exc).__name__}): {exc}",
            )

    return TriageResult(
        FailureCategory.PRUNE,
        "Unhandled failure with HTTP exchange recorded",
    )

"""Offline unit tests for prune_qa core modules (no Prune API keys required)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from prune_qa.classify import FailureCategory, classify_failure
from prune_qa.client import (
    AuthStyle,
    PruneClient,
    RecordedExchange,
    redact_headers,
    redact_text,
)
from prune_qa.pricing import cost_within_tolerance, count_tokens_tiktoken, expected_cost_usd
from prune_qa.receipts import canonical_json_bytes, tamper_receipt, verify_receipt_offline
from prune_qa.reporting import (
    RunReport,
    TestOutcomeRecord,
    render_html_report,
    render_markdown_summary,
    write_reports,
)
from prune_qa.throttle import RouteThrottle, classify_route

pytestmark = pytest.mark.unit


def test_secret_redaction_in_text_headers_and_curl() -> None:
    secret = "prune_live_supersecret1234567890"
    assert secret not in redact_text(f"token={secret} and sk-abcdefghijklmnop", [secret])

    headers = redact_headers(
        {
            "Authorization": f"Bearer {secret}",
            "X-Prune-Key": secret,
            "x-api-key": secret,
            "X-Prune-Run-Id": "qa-123",
        },
        [secret],
    )
    assert secret not in str(headers)
    assert headers["Authorization"] == "Bearer <REDACTED>"
    assert headers["X-Prune-Key"] == "<REDACTED>"
    assert headers["x-api-key"] == "<REDACTED>"
    assert headers["X-Prune-Run-Id"] == "qa-123"

    ex = RecordedExchange(
        method="POST",
        url="https://api.withprune.com/v1/chat/completions",
        request_headers=headers,
        request_body={"model": "gpt-4o-mini"},
        status_code=500,
        response_headers={},
        response_body="error",
        elapsed_ms=42.0,
    )
    curl = ex.to_curl()
    assert secret not in curl
    assert "$PRUNE_API_KEY" in curl


def test_route_classification_and_throttle() -> None:
    assert classify_route("/v1/chat/completions") == "proxy"
    assert classify_route("/v1/messages") == "proxy"
    assert classify_route("/v1/proxy/openai/chat/completions") == "proxy"
    assert classify_route("/v1/keys") == "account"
    assert classify_route("/v1/audit/events?limit=10") == "account"
    assert classify_route("/health") == "public"
    assert classify_route("/v1/public-key.pem") == "public"

    throttle = RouteThrottle(proxy_rpm=100, account_rpm=100, enabled=True)
    assert throttle.acquire("/health") == 0.0
    assert throttle.acquire("/v1/chat/completions") == 0.0
    assert throttle.acquire("/v1/keys") == 0.0


def test_ed25519_offline_receipt_verification_and_tampering() -> None:
    priv = Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()

    payload = {
        "model": "gpt-4o-mini",
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": 0.0000045,
        "run_id": "qa-receipt-1",
    }
    sig = base64.b64encode(priv.sign(canonical_json_bytes(payload))).decode()
    receipt = {**payload, "signature": sig}

    ok = verify_receipt_offline(receipt, pub_pem)
    assert ok.valid is True

    tampered = tamper_receipt(receipt)
    bad = verify_receipt_offline(tampered, pub_pem)
    assert bad.valid is False


def test_pricing_math_and_tiktoken() -> None:
    cost = expected_cost_usd("gpt-4o-mini", input_tokens=1000, output_tokens=500)
    assert cost is not None
    # 1000 * 0.15/1M + 500 * 0.60/1M = 0.00015 + 0.00030 = 0.00045
    assert cost_within_tolerance(0.00045, cost)
    assert cost_within_tolerance(0.00046, cost)
    assert not cost_within_tolerance(0.01, cost)
    assert count_tokens_tiktoken("hello world", "gpt-4o-mini") >= 2


def test_failure_classification_categories() -> None:
    # Network timeout -> environment
    env_res = classify_failure(httpx.ReadTimeout("timed out"), None)
    assert env_res.category == FailureCategory.ENVIRONMENT

    # Upstream 503 with X-Prune-Provider and healthy Prune -> upstream
    upstream_ex = RecordedExchange(
        method="POST",
        url="https://api.withprune.com/v1/chat/completions",
        request_headers={},
        request_body={},
        status_code=503,
        response_headers={"X-Prune-Provider": "gemini"},
        response_body='{"error": "high demand"}',
        elapsed_ms=100.0,
    )
    up_res = classify_failure(AssertionError("expected 200"), upstream_ex, health_ok=True)
    assert up_res.category == FailureCategory.UPSTREAM

    # Gateway 500 -> prune
    prune_ex = RecordedExchange(
        method="GET",
        url="https://api.withprune.com/v1/keys",
        request_headers={},
        request_body=None,
        status_code=500,
        response_headers={},
        response_body='{"detail": "internal error"}',
        elapsed_ms=20.0,
    )
    pr_res = classify_failure(AssertionError("expected 200"), prune_ex, health_ok=True)
    assert pr_res.category == FailureCategory.PRUNE

    # Test code bug -> test
    test_res = classify_failure(KeyError("missing_fixture_key"), None)
    assert test_res.category == FailureCategory.TEST


def test_client_records_and_redacts_via_mock_transport() -> None:
    secret = "prune_test_secret_987654321"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {secret}"
        return httpx.Response(
            200,
            json={"ok": True, "prune_metadata": {"cost_usd": 0.0}},
            headers={"X-Prune-Provider": "mock"},
        )

    transport = httpx.MockTransport(handler)
    with PruneClient(
        base_url="https://api.withprune.com",
        api_key=secret,
        auth_style=AuthStyle.BEARER,
        throttle=RouteThrottle(enabled=False),
        transport=transport,
    ) as client:
        resp = client.get("/v1/auth/whoami")
        assert resp.status_code == 200
        assert client.last_exchange is not None
        assert secret not in json.dumps(client.last_exchange.request_headers)
        assert client.last_exchange.receipt == {"cost_usd": 0.0}


def test_html_and_markdown_reporting(tmp_path: Path) -> None:
    report = RunReport(target_url="https://api.withprune.com", prune_commit="abc123")
    report.records.append(
        TestOutcomeRecord(
            nodeid="tests/smoke/test_smoke.py::test_health",
            area="smoke",
            outcome="passed",
            duration_s=0.12,
        )
    )
    report.records.append(
        TestOutcomeRecord(
            nodeid="tests/auth/test_auth.py::test_invalid_key",
            area="auth",
            outcome="failed",
            duration_s=0.25,
            failure_message="AssertionError: expected 401",
            category=FailureCategory.PRUNE,
            category_reason="Unexpected 500",
        )
    )

    html_out = render_html_report(report)
    assert "Prune QA Release Diff Report" in html_out
    assert "badge-prune" in html_out

    md_out = render_markdown_summary(report, previous_failures=set())
    assert "Broken / New Regressions" in md_out
    assert "tests/auth/test_auth.py::test_invalid_key" in md_out

    html_path, md_path = write_reports(report, tmp_path)
    assert html_path.exists()
    assert md_path.exists()

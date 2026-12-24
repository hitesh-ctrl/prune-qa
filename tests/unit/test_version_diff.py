"""Unit tests for version-to-version diffing, deltas, OpenAPI spec diff, and reporting."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from prune_qa.classify import FailureCategory
from prune_qa.diff import (
    RunSnapshot,
    TestSnapshot,
    compare_runs,
    extract_openapi_operations,
    load_recent_history,
    save_snapshot,
)
from prune_qa.reporting import (
    RunReport,
    TestOutcomeRecord,
    render_diff_markdown,
    render_html_report,
    write_reports,
)

pytestmark = pytest.mark.unit


def _sample_prev_and_curr() -> tuple[RunSnapshot, RunSnapshot]:
    prev = RunSnapshot(
        started_at="2026-12-20T02:00:00+00:00",
        prune_commit="aaa111",
        openapi_operations=["GET /health", "POST /v1/chat/completions", "GET /v1/legacy"],
        tests=[
            # Will break (regression)
            TestSnapshot(
                nodeid="tests/caching/test_caching.py::test_exact_hit",
                area="caching",
                outcome="passed",
                duration_s=0.30,
                http_elapsed_ms=120.0,
                http_status=200,
                cost_usd=0.0010,
            ),
            # Will be fixed
            TestSnapshot(
                nodeid="tests/auth/test_auth.py::test_x_api_key",
                area="auth",
                outcome="failed",
                duration_s=0.25,
                http_elapsed_ms=90.0,
                http_status=500,
                category="prune",
                failure_summary="Expected 200, got 500",
            ),
            # Will stay broken
            TestSnapshot(
                nodeid="tests/shield/test_shield.py::test_pii",
                area="shield",
                outcome="failed",
                duration_s=0.20,
                http_elapsed_ms=80.0,
                http_status=200,
                category="prune",
                failure_summary="Missing X-Prune-Shield-Code",
            ),
            # Will become faster and cheaper
            TestSnapshot(
                nodeid="tests/proxy/test_openai_shape.py::test_chat",
                area="proxy",
                outcome="passed",
                duration_s=0.50,
                http_elapsed_ms=400.0,
                http_status=200,
                cost_usd=0.0020,
            ),
            # Will become slower and costlier
            TestSnapshot(
                nodeid="tests/routing/test_routing.py::test_balanced",
                area="routing",
                outcome="passed",
                duration_s=0.40,
                http_elapsed_ms=200.0,
                http_status=200,
                cost_usd=0.0010,
            ),
        ],
    )

    curr = RunSnapshot(
        started_at="2026-12-21T02:00:00+00:00",
        prune_commit="bbb222",
        openapi_operations=["GET /health", "POST /v1/chat/completions", "GET /v1/new-feature"],
        tests=[
            TestSnapshot(
                nodeid="tests/caching/test_caching.py::test_exact_hit",
                area="caching",
                outcome="failed",
                duration_s=0.35,
                http_elapsed_ms=150.0,
                http_status=500,
                cost_usd=0.0010,
                category="prune",
                failure_summary="Expected 200, got 500",
            ),
            TestSnapshot(
                nodeid="tests/auth/test_auth.py::test_x_api_key",
                area="auth",
                outcome="passed",
                duration_s=0.18,
                http_elapsed_ms=65.0,
                http_status=200,
            ),
            TestSnapshot(
                nodeid="tests/shield/test_shield.py::test_pii",
                area="shield",
                outcome="failed",
                duration_s=0.22,
                http_elapsed_ms=85.0,
                http_status=200,
                category="prune",
                failure_summary="Missing X-Prune-Shield-Code",
            ),
            TestSnapshot(
                nodeid="tests/proxy/test_openai_shape.py::test_chat",
                area="proxy",
                outcome="passed",
                duration_s=0.30,
                http_elapsed_ms=200.0,  # -200ms (-50%)
                http_status=200,
                cost_usd=0.0010,  # -$0.001 (-50%)
            ),
            TestSnapshot(
                nodeid="tests/routing/test_routing.py::test_balanced",
                area="routing",
                outcome="passed",
                duration_s=0.60,
                http_elapsed_ms=350.0,  # +150ms (+75%)
                http_status=200,
                cost_usd=0.0025,  # +$0.0015 (+150%)
            ),
        ],
    )
    return prev, curr


def test_compare_runs_detects_all_change_categories() -> None:
    prev, curr = _sample_prev_and_curr()
    diff = compare_runs(prev, curr)

    assert diff.has_baseline is True
    assert diff.verdict == "REGRESSION"
    assert [t.nodeid for t in diff.broken] == ["tests/caching/test_caching.py::test_exact_hit"]
    assert [t.nodeid for t in diff.fixed] == ["tests/auth/test_auth.py::test_x_api_key"]
    assert [t.nodeid for t in diff.still_broken] == ["tests/shield/test_shield.py::test_pii"]

    # Latency deltas
    assert len(diff.faster) == 1
    assert diff.faster[0].delta_ms == pytest.approx(-200.0)
    assert diff.faster[0].delta_ms_pct == pytest.approx(-50.0)

    assert len(diff.slower) == 1
    assert diff.slower[0].delta_ms == pytest.approx(150.0)
    assert diff.slower[0].delta_ms_pct == pytest.approx(75.0)

    # Cost deltas
    assert len(diff.cheaper) == 1
    assert diff.cheaper[0].delta_cost == pytest.approx(-0.001)
    assert diff.cheaper[0].delta_cost_pct == pytest.approx(-50.0)

    assert len(diff.costlier) == 1
    assert diff.costlier[0].delta_cost == pytest.approx(0.0015)
    assert diff.costlier[0].delta_cost_pct == pytest.approx(150.0)

    # OpenAPI diff
    assert diff.openapi_diff.added == ["GET /v1/new-feature"]
    assert diff.openapi_diff.removed == ["GET /v1/legacy"]


def test_extract_openapi_operations() -> None:
    spec = {
        "paths": {
            "/health": {"get": {}},
            "/v1/keys": {"get": {}, "post": {}},
        }
    }
    assert extract_openapi_operations(spec) == ["GET /health", "GET /v1/keys", "POST /v1/keys"]


def test_html_markdown_and_history_persistence(tmp_path: Path) -> None:
    prev, curr = _sample_prev_and_curr()
    save_snapshot(prev, tmp_path)

    # Second run via write_reports diffs automatically against last_run.json
    report = RunReport(
        target_url="https://api.withprune.com",
        prune_commit="bbb222",
        openapi_operations=curr.openapi_operations,
        records=[
            TestOutcomeRecord(
                nodeid="tests/caching/test_caching.py::test_exact_hit",
                area="caching",
                outcome="failed",
                duration_s=0.35,
                estimated_cost_usd=0.0010,
                failure_message="AssertionError: expected 200, got 500",
                category=FailureCategory.PRUNE,
                category_reason="Gateway returned 500",
            ),
            TestOutcomeRecord(
                nodeid="tests/auth/test_auth.py::test_x_api_key",
                area="auth",
                outcome="passed",
                duration_s=0.18,
            ),
        ],
    )

    html_path, md_path = write_reports(report, tmp_path)
    assert html_path.exists()
    assert md_path.exists()
    assert (tmp_path / "diff.json").exists()

    diff_json = json.loads((tmp_path / "diff.json").read_text(encoding="utf-8"))
    assert diff_json["verdict"] == "REGRESSION"
    assert diff_json["prev_commit"] == "aaa111"
    assert diff_json["curr_commit"] == "bbb222"
    assert "tests/caching/test_caching.py::test_exact_hit" in diff_json["broken"]
    assert "tests/auth/test_auth.py::test_x_api_key" in diff_json["fixed"]

    html_text = html_path.read_text(encoding="utf-8")
    assert "aaa111" in html_text and "bbb222" in html_text
    assert "NEW REGRESSION" in html_text
    assert "Fixed Since Previous Version" in html_text
    assert "Performance Improvements" in html_text

    md_text = render_diff_markdown(compare_runs(prev, curr))
    assert "REGRESSION" in md_text
    assert "-200.0 ms / -50.0%" in md_text
    assert "+150.0 ms / +75.0%" in md_text
    assert "GET /v1/new-feature" in md_text
    assert "GET /v1/legacy" in md_text

    history = load_recent_history(tmp_path)
    assert len(history) >= 2
    rendered_with_hist = render_html_report(report, diff=compare_runs(prev, curr), history=history)
    assert "Recent Version History" in rendered_with_hist

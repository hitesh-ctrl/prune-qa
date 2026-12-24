"""Super-detailed HTML report and GitHub Actions markdown summary with version-to-version diffs."""

from __future__ import annotations

import html
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prune_qa.classify import FailureCategory
from prune_qa.client import RecordedExchange
from prune_qa.diff import (
    MetricDelta,
    RunSnapshot,
    TestDelta,
    TestSnapshot,
    VersionDiff,
    compare_runs,
    load_recent_history,
    load_snapshot,
    save_snapshot,
)


@dataclass
class TestOutcomeRecord:
    __test__ = False

    nodeid: str
    area: str
    outcome: str  # "passed" | "failed" | "skipped"
    duration_s: float
    estimated_cost_usd: float = 0.0
    failure_message: str = ""
    category: FailureCategory | None = None
    category_reason: str = ""
    exchange: RecordedExchange | None = None

    def to_snapshot(self) -> TestSnapshot:
        ex = self.exchange
        cache_hit: bool | None = None
        provider: str | None = None
        actual_cost = self.estimated_cost_usd
        if ex is not None:
            hdrs = {k.lower(): v for k, v in ex.response_headers.items()}
            if "x-prune-cache-hit" in hdrs:
                cache_hit = hdrs["x-prune-cache-hit"].lower() == "true"
            provider = hdrs.get("x-prune-provider")
            if isinstance(ex.receipt, dict):
                raw_cost = ex.receipt.get("cost_usd", ex.receipt.get("upstream_cost_usd"))
                if isinstance(raw_cost, (int, float)):
                    actual_cost = float(raw_cost)

        return TestSnapshot(
            nodeid=self.nodeid,
            area=self.area,
            outcome=self.outcome,
            duration_s=round(self.duration_s, 4),
            http_elapsed_ms=ex.elapsed_ms if ex is not None else None,
            http_status=ex.status_code if ex is not None else None,
            cost_usd=actual_cost,
            category=self.category.value if self.category else None,
            category_reason=self.category_reason,
            failure_summary=self.failure_message.splitlines()[-1][:220] if self.failure_message else "",
            cache_hit=cache_hit,
            provider=provider,
        )


@dataclass
class RunReport:
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    target_url: str = "https://api.withprune.com"
    prune_commit: str = "unknown"
    openapi_operations: list[str] = field(default_factory=list)
    records: list[TestOutcomeRecord] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.records if r.outcome == "passed")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.records if r.outcome == "failed")

    @property
    def skipped(self) -> int:
        return sum(1 for r in self.records if r.outcome == "skipped")

    @property
    def total_spend_usd(self) -> float:
        return sum(r.estimated_cost_usd for r in self.records)

    def counts_by_area(self) -> dict[str, dict[str, int]]:
        areas: dict[str, dict[str, int]] = defaultdict(
            lambda: {"passed": 0, "failed": 0, "skipped": 0}
        )
        for rec in self.records:
            areas[rec.area][rec.outcome] = areas[rec.area].get(rec.outcome, 0) + 1
        return dict(sorted(areas.items()))

    def failed_nodeids(self) -> set[str]:
        return {r.nodeid for r in self.records if r.outcome == "failed"}

    def to_snapshot(self) -> RunSnapshot:
        return RunSnapshot(
            started_at=self.started_at,
            target_url=self.target_url,
            prune_commit=self.prune_commit,
            tests=[r.to_snapshot() for r in self.records],
            openapi_operations=list(self.openapi_operations),
        )


def _esc(val: Any) -> str:
    return html.escape(str(val))


def _fmt_signed(val: float, suffix: str = "", precision: int = 1) -> str:
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.{precision}f}{suffix}"


def _fmt_pct(pct: float | None) -> str:
    if pct is None:
        return "n/a"
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.1f}%"


def _fmt_metric_delta(
    m: MetricDelta,
    *,
    unit: str = "",
    precision: int = 1,
    higher_is_better: bool = True,
    show_pct: bool = True,
) -> tuple[str, str]:
    """Return (formatted_delta_text, css_class) for a MetricDelta."""
    if abs(m.delta) < (10 ** -(precision + 1)):
        return "no change", "delta-flat"
    is_good = (m.delta > 0) if higher_is_better else (m.delta < 0)
    css = "delta-good" if is_good else "delta-bad"
    text = _fmt_signed(m.delta, unit, precision)
    if show_pct and m.pct is not None:
        text += f" ({_fmt_pct(m.pct)})"
    return text, css


def _render_exchange_html(rec: TestOutcomeRecord) -> str:
    ex = rec.exchange
    if ex is None:
        return ""
    req_headers = json.dumps(ex.request_headers, indent=2)
    req_body = (
        json.dumps(ex.request_body, indent=2)
        if isinstance(ex.request_body, (dict, list))
        else str(ex.request_body or "")
    )
    resp_headers = json.dumps(ex.response_headers, indent=2)
    receipt_json = json.dumps(ex.receipt, indent=2) if ex.receipt else "None"
    curl_cmd = ex.to_curl()
    return f"""
    <div class='grid'>
      <div>
        <h4>Request (redacted)</h4>
        <pre>{_esc(ex.method)} {_esc(ex.url)}\nHeaders:\n{_esc(req_headers)}\nBody:\n{_esc(req_body)}</pre>
      </div>
      <div>
        <h4>Response (HTTP {_esc(ex.status_code)} in {_esc(ex.elapsed_ms)} ms)</h4>
        <pre>Headers:\n{_esc(resp_headers)}\nBody:\n{_esc(ex.response_body)}</pre>
      </div>
    </div>
    <h4>Receipt</h4>
    <pre>{_esc(receipt_json)}</pre>
    <h4>Reproduce with curl</h4>
    <pre class='curl'>{_esc(curl_cmd)}</pre>
    """


def _render_perf_rows(items: list[TestDelta], *, good: bool) -> str:
    if not items:
        return "<tr><td colspan='5' class='muted'>None</td></tr>"
    cls = "delta-good" if good else "delta-bad"
    rows = []
    for td in items:
        prev_s = f"{td.prev_ms:.1f} ms" if td.prev_ms is not None else "n/a"
        curr_s = f"{td.curr_ms:.1f} ms" if td.curr_ms is not None else "n/a"
        delta_s = (
            f"{_fmt_signed(td.delta_ms, ' ms', 1)} ({_fmt_pct(td.delta_ms_pct)})"
            if td.delta_ms is not None
            else "n/a"
        )
        rows.append(
            f"<tr><td><code>{_esc(td.nodeid)}</code></td>"
            f"<td>{_esc(td.area)}</td>"
            f"<td>{prev_s}</td><td>{curr_s}</td>"
            f"<td class='{cls}'><strong>{delta_s}</strong></td></tr>"
        )
    return "\n".join(rows)


def _render_cost_rows(items: list[TestDelta], *, good: bool) -> str:
    if not items:
        return "<tr><td colspan='5' class='muted'>None</td></tr>"
    cls = "delta-good" if good else "delta-bad"
    rows = []
    for td in items:
        delta_s = f"{_fmt_signed(td.delta_cost, '', 6)} ({_fmt_pct(td.delta_cost_pct)})"
        rows.append(
            f"<tr><td><code>{_esc(td.nodeid)}</code></td>"
            f"<td>{_esc(td.area)}</td>"
            f"<td>${td.prev_cost:.6f}</td><td>${td.curr_cost:.6f}</td>"
            f"<td class='{cls}'><strong>${delta_s}</strong></td></tr>"
        )
    return "\n".join(rows)


def render_html_report(
    report: RunReport,
    diff: VersionDiff | None = None,
    history: list[RunSnapshot] | None = None,
) -> str:
    """Render a standalone HTML report with version-to-version diffing, deltas, and repro curls."""
    if diff is None:
        diff = compare_runs(None, report.to_snapshot())

    rec_by_id = {r.nodeid: r for r in report.records}
    verdict_cls = f"verdict-{diff.verdict.lower()}"
    version_banner = (
        f"Comparing <code>{_esc(diff.prev_commit)}</code> → <code>{_esc(diff.curr_commit)}</code>"
        if diff.has_baseline
        else f"First baseline run on commit <code>{_esc(diff.curr_commit)}</code>"
    )

    pr_delta, pr_cls = _fmt_metric_delta(diff.pass_rate, unit="%", precision=1, higher_is_better=True, show_pct=False)
    pass_delta, pass_cls = _fmt_metric_delta(diff.passed, precision=0, higher_is_better=True, show_pct=False)
    fail_delta, fail_cls = _fmt_metric_delta(diff.failed, precision=0, higher_is_better=False, show_pct=False)
    lat_delta, lat_cls = _fmt_metric_delta(diff.avg_latency_ms, unit=" ms", precision=1, higher_is_better=False)
    p95_delta, p95_cls = _fmt_metric_delta(diff.p95_latency_ms, unit=" ms", precision=1, higher_is_better=False)
    cost_delta, cost_cls = _fmt_metric_delta(diff.total_cost_usd, unit=" USD", precision=5, higher_is_better=False)

    # OpenAPI diff block
    openapi_html = ""
    if diff.openapi_diff.has_changes:
        added_li = "".join(f"<li class='delta-good'>+ <code>{_esc(op)}</code></li>" for op in diff.openapi_diff.added)
        removed_li = "".join(f"<li class='delta-bad'>- <code>{_esc(op)}</code></li>" for op in diff.openapi_diff.removed)
        openapi_html = f"""
        <h2>OpenAPI Contract Changes ({len(diff.openapi_diff.added)} added, {len(diff.openapi_diff.removed)} removed)</h2>
        <div class="panel"><ul>{added_li}{removed_li}</ul></div>
        """

    # Broken (new regressions)
    broken_blocks: list[str] = []
    for td in diff.broken:
        rec = rec_by_id.get(td.nodeid)
        cat = td.curr_category or (rec.category.value if rec and rec.category else "prune")
        status_shift = f"HTTP {td.prev_status} → HTTP {td.curr_status}" if td.prev_status or td.curr_status else ""
        exchange_html = _render_exchange_html(rec) if rec else ""
        err_msg = rec.failure_message if rec else td.curr_failure
        reason = rec.category_reason if rec else ""
        broken_blocks.append(
            f"""
            <section class='failure'>
              <h3>{_esc(td.nodeid)} <span class='badge badge-{_esc(cat)}'>{_esc(cat)}</span>
                  <span class='badge badge-reg'>NEW REGRESSION</span></h3>
              <p><strong>Transition:</strong> {_esc(td.prev_outcome or 'new')} → failed
                 {(' · ' + _esc(status_shift)) if status_shift else ''}
                 {(' · <strong>Triage:</strong> ' + _esc(reason)) if reason else ''}</p>
              <pre class='err'>{_esc(err_msg)}</pre>
              {exchange_html}
            </section>
            """
        )

    # If no baseline, still show all current failures
    if not diff.has_baseline:
        for rec in report.records:
            if rec.outcome != "failed":
                continue
            cat = rec.category.value if rec.category else "prune"
            broken_blocks.append(
                f"""
                <section class='failure'>
                  <h3>{_esc(rec.nodeid)} <span class='badge badge-{_esc(cat)}'>{_esc(cat)}</span></h3>
                  <p><strong>Triage:</strong> {_esc(rec.category_reason)}</p>
                  <pre class='err'>{_esc(rec.failure_message)}</pre>
                  {_render_exchange_html(rec)}
                </section>
                """
            )

    broken_section = (
        "\n".join(broken_blocks)
        if broken_blocks
        else "<p class='all-green'>No new regressions in this version.</p>"
    )

    # Fixed tests table
    fixed_rows = []
    for td in diff.fixed:
        lat = f"{td.curr_ms:.1f} ms" if td.curr_ms is not None else "n/a"
        fixed_rows.append(
            f"<tr><td><code>{_esc(td.nodeid)}</code></td>"
            f"<td>{_esc(td.area)}</td>"
            f"<td>{_esc(td.prev_category or 'unknown')}</td>"
            f"<td>{_esc(td.prev_failure or '—')}</td>"
            f"<td class='delta-good'><strong>PASSED</strong> ({lat})</td></tr>"
        )
    fixed_table = (
        "\n".join(fixed_rows)
        if fixed_rows
        else "<tr><td colspan='5' class='muted'>No newly fixed tests since previous run.</td></tr>"
    )

    # Persistent failures table
    still_rows = []
    for td in diff.still_broken:
        still_rows.append(
            f"<tr><td><code>{_esc(td.nodeid)}</code></td>"
            f"<td>{_esc(td.area)}</td>"
            f"<td>{_esc(td.prev_category or '?')} → {_esc(td.curr_category or '?')}</td>"
            f"<td>{_esc(td.curr_failure or '—')}</td></tr>"
        )
    still_table = (
        "\n".join(still_rows)
        if still_rows
        else "<tr><td colspan='4' class='muted'>No persistent failures.</td></tr>"
    )

    # Area-by-area delta table
    area_rows = []
    for ad in diff.area_deltas:
        p_diff = ad.curr_passed - ad.prev_passed
        f_diff = ad.curr_failed - ad.prev_failed
        lat_str = (
            f"{ad.prev_avg_ms:.1f} → {ad.curr_avg_ms:.1f} ms "
            f"({_fmt_signed(ad.delta_avg_ms, ' ms', 1)} / {_fmt_pct(ad.delta_avg_ms_pct)})"
            if diff.has_baseline and (ad.prev_avg_ms > 0 or ad.curr_avg_ms > 0)
            else f"{ad.curr_avg_ms:.1f} ms"
        )
        cost_str = (
            f"${ad.prev_cost_usd:.5f} → ${ad.curr_cost_usd:.5f} ({_fmt_signed(ad.delta_cost_usd, '', 5)})"
            if diff.has_baseline
            else f"${ad.curr_cost_usd:.5f}"
        )
        area_rows.append(
            f"<tr>"
            f"<td><strong>{_esc(ad.area)}</strong></td>"
            f"<td class='pass'>{ad.curr_passed} {f'({_fmt_signed(p_diff, precision=0)})' if diff.has_baseline and p_diff else ''}</td>"
            f"<td class='fail'>{ad.curr_failed} {f'({_fmt_signed(f_diff, precision=0)})' if diff.has_baseline and f_diff else ''}</td>"
            f"<td class='skip'>{ad.curr_skipped}</td>"
            f"<td>{lat_str}</td>"
            f"<td>{cost_str}</td>"
            f"</tr>"
        )

    # History trend table
    hist_rows = []
    for snap in reversed(history or []):
        hist_rows.append(
            f"<tr><td>{_esc(snap.started_at[:19])}</td>"
            f"<td><code>{_esc(snap.prune_commit)}</code></td>"
            f"<td>{snap.pass_rate_pct:.1f}%</td>"
            f"<td class='pass'>{snap.passed}</td>"
            f"<td class='fail'>{snap.failed}</td>"
            f"<td>{snap.avg_latency_ms:.1f} ms</td>"
            f"<td>${snap.total_cost_usd:.5f}</td></tr>"
        )
    history_section = (
        f"""
        <h2>Recent Version History</h2>
        <table>
          <thead><tr><th>Timestamp (UTC)</th><th>Commit</th><th>Pass Rate</th><th>Passed</th><th>Failed</th><th>Avg Latency</th><th>Spend</th></tr></thead>
          <tbody>{"".join(hist_rows)}</tbody>
        </table>
        """
        if hist_rows
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Prune QA Release Diff Report — {_esc(diff.curr_commit)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 2rem; color: #111827; background: #f9fafb; line-height: 1.45; }}
  h1, h2, h3, h4 {{ margin-top: 1.5rem; }}
  .banner {{ padding: 1rem 1.25rem; border-radius: 10px; margin-bottom: 1.25rem; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 0.75rem; }}
  .verdict-regression {{ background: #fef2f2; border: 2px solid #dc2626; }}
  .verdict-degraded {{ background: #fffbeb; border: 2px solid #d97706; }}
  .verdict-improved {{ background: #ecfdf5; border: 2px solid #059669; }}
  .verdict-stable, .verdict-first_baseline {{ background: #eff6ff; border: 2px solid #2563eb; }}
  .verdict-pill {{ font-weight: 700; font-size: 0.9rem; padding: 0.3rem 0.75rem; border-radius: 999px; color: #fff; background: #111827; }}
  .verdict-regression .verdict-pill {{ background: #dc2626; }}
  .verdict-degraded .verdict-pill {{ background: #d97706; }}
  .verdict-improved .verdict-pill {{ background: #059669; }}
  .verdict-stable .verdict-pill, .verdict-first_baseline .verdict-pill {{ background: #2563eb; }}
  .summary {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 0.85rem; margin: 1rem 0; }}
  .card {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 0.85rem 1rem; }}
  .card .label {{ font-size: 0.8rem; color: #6b7280; text-transform: uppercase; letter-spacing: 0.03em; }}
  .card strong {{ display: block; font-size: 1.45rem; margin: 0.15rem 0; }}
  .card .sub {{ font-size: 0.82rem; }}
  .delta-good {{ color: #059669; }}
  .delta-bad {{ color: #dc2626; }}
  .delta-flat, .muted {{ color: #6b7280; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff; border: 1px solid #e5e7eb; margin: 0.75rem 0; font-size: 0.9rem; }}
  th, td {{ padding: 0.55rem 0.75rem; border-bottom: 1px solid #e5e7eb; text-align: left; vertical-align: top; }}
  th {{ background: #f3f4f6; font-weight: 600; }}
  .pass {{ color: #059669; font-weight: 600; }}
  .fail {{ color: #dc2626; font-weight: 600; }}
  .skip {{ color: #d97706; font-weight: 600; }}
  .panel {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 0.75rem 1.25rem; }}
  .failure {{ background: #fff; border: 1px solid #fecaca; border-radius: 8px; padding: 1rem; margin: 1rem 0; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }}
  pre {{ background: #111827; color: #f3f4f6; padding: 0.75rem; border-radius: 6px; overflow-x: auto; font-size: 0.82rem; }}
  pre.err {{ background: #fef2f2; color: #991b1b; border: 1px solid #fecaca; }}
  .badge {{ display: inline-block; padding: 0.15rem 0.5rem; border-radius: 999px; font-size: 0.72rem; text-transform: uppercase; margin-left: 0.4rem; color: #fff; }}
  .badge-prune {{ background: #dc2626; }}
  .badge-upstream {{ background: #d97706; }}
  .badge-test {{ background: #7c3aed; }}
  .badge-environment {{ background: #2563eb; }}
  .badge-reg {{ background: #991b1b; }}
  .all-green {{ color: #059669; font-weight: 600; }}
</style>
</head>
<body>
  <div class="banner {verdict_cls}">
    <div>
      <h1 style="margin:0;">Prune QA Release Diff Report</h1>
      <div>{version_banner} · Target: <code>{_esc(report.target_url)}</code> · {_esc(report.started_at)}</div>
    </div>
    <span class="verdict-pill">{_esc(diff.verdict.replace('_', ' '))}</span>
  </div>

  <div class="summary">
    <div class="card">
      <span class="label">Pass Rate</span>
      <strong>{diff.pass_rate.curr:.1f}%</strong>
      <span class="sub {pr_cls}">{pr_delta if diff.has_baseline else 'baseline'}</span>
    </div>
    <div class="card">
      <span class="label">Passed</span>
      <strong class="pass">{int(diff.passed.curr)}</strong>
      <span class="sub {pass_cls}">{pass_delta if diff.has_baseline else 'baseline'}</span>
    </div>
    <div class="card">
      <span class="label">Failed</span>
      <strong class="fail">{int(diff.failed.curr)}</strong>
      <span class="sub {fail_cls}">{fail_delta if diff.has_baseline else 'baseline'}</span>
    </div>
    <div class="card">
      <span class="label">Avg HTTP Latency</span>
      <strong>{diff.avg_latency_ms.curr:.1f} ms</strong>
      <span class="sub {lat_cls}">{lat_delta if diff.has_baseline else 'baseline'}</span>
    </div>
    <div class="card">
      <span class="label">P95 HTTP Latency</span>
      <strong>{diff.p95_latency_ms.curr:.1f} ms</strong>
      <span class="sub {p95_cls}">{p95_delta if diff.has_baseline else 'baseline'}</span>
    </div>
    <div class="card">
      <span class="label">Total Spend</span>
      <strong>${diff.total_cost_usd.curr:.5f}</strong>
      <span class="sub {cost_cls}">{cost_delta if diff.has_baseline else 'baseline'}</span>
    </div>
  </div>

  {openapi_html}

  <h2>Broken / New Regressions ({len(diff.broken)})</h2>
  {broken_section}

  <h2>Fixed Since Previous Version ({len(diff.fixed)})</h2>
  <table>
    <thead><tr><th>Test</th><th>Area</th><th>Prev Category</th><th>Prev Failure</th><th>Now</th></tr></thead>
    <tbody>{fixed_table}</tbody>
  </table>

  <h2>Still Failing / Persistent ({len(diff.still_broken)})</h2>
  <table>
    <thead><tr><th>Test</th><th>Area</th><th>Category Shift</th><th>Current Failure</th></tr></thead>
    <tbody>{still_table}</tbody>
  </table>

  <h2>Performance Improvements — Faster ({len(diff.faster)})</h2>
  <table>
    <thead><tr><th>Test</th><th>Area</th><th>Previous</th><th>Current</th><th>Improvement</th></tr></thead>
    <tbody>{_render_perf_rows(diff.faster, good=True)}</tbody>
  </table>

  <h2>Performance Regressions — Slower ({len(diff.slower)})</h2>
  <table>
    <thead><tr><th>Test</th><th>Area</th><th>Previous</th><th>Current</th><th>Slowdown</th></tr></thead>
    <tbody>{_render_perf_rows(diff.slower, good=False)}</tbody>
  </table>

  <h2>Cost Changes — Cheaper ({len(diff.cheaper)}) &amp; Costlier ({len(diff.costlier)})</h2>
  <div class="grid">
    <div>
      <h4>Cheaper</h4>
      <table>
        <thead><tr><th>Test</th><th>Area</th><th>Previous</th><th>Current</th><th>Savings</th></tr></thead>
        <tbody>{_render_cost_rows(diff.cheaper, good=True)}</tbody>
      </table>
    </div>
    <div>
      <h4>Costlier</h4>
      <table>
        <thead><tr><th>Test</th><th>Area</th><th>Previous</th><th>Current</th><th>Increase</th></tr></thead>
        <tbody>{_render_cost_rows(diff.costlier, good=False)}</tbody>
      </table>
    </div>
  </div>

  <h2>Area-by-Area Comparison</h2>
  <table>
    <thead><tr><th>Area</th><th>Passed</th><th>Failed</th><th>Skipped</th><th>Avg HTTP Latency</th><th>Spend</th></tr></thead>
    <tbody>{"".join(area_rows)}</tbody>
  </table>

  {history_section}
</body>
</html>
"""


def render_diff_markdown(diff: VersionDiff) -> str:
    """Render a detailed version-to-version diff in Markdown (for GitHub Actions & CLI)."""
    header_cmp = (
        f"`{diff.prev_commit}` → `{diff.curr_commit}`"
        if diff.has_baseline
        else f"`{diff.curr_commit}` (first baseline)"
    )
    lines = [
        f"## Prune QA Release Diff — **{diff.verdict.replace('_', ' ')}**",
        "",
        f"- **Version comparison:** {header_cmp}",
        "",
        "### Key Metrics (Previous → Current)",
        "",
        "| Metric | Previous | Current | Change |",
        "|--------|---------:|--------:|-------:|",
        f"| Pass Rate | {diff.pass_rate.prev:.1f}% | {diff.pass_rate.curr:.1f}% | {_fmt_signed(diff.pass_rate.delta, '%', 1)} |",
        f"| Passed | {int(diff.passed.prev)} | {int(diff.passed.curr)} | {_fmt_signed(diff.passed.delta, '', 0)} |",
        f"| Failed | {int(diff.failed.prev)} | {int(diff.failed.curr)} | {_fmt_signed(diff.failed.delta, '', 0)} |",
        f"| Avg HTTP Latency | {diff.avg_latency_ms.prev:.1f} ms | {diff.avg_latency_ms.curr:.1f} ms | {_fmt_signed(diff.avg_latency_ms.delta, ' ms', 1)} ({_fmt_pct(diff.avg_latency_ms.pct)}) |",
        f"| P95 HTTP Latency | {diff.p95_latency_ms.prev:.1f} ms | {diff.p95_latency_ms.curr:.1f} ms | {_fmt_signed(diff.p95_latency_ms.delta, ' ms', 1)} ({_fmt_pct(diff.p95_latency_ms.pct)}) |",
        f"| Total Spend | ${diff.total_cost_usd.prev:.5f} | ${diff.total_cost_usd.curr:.5f} | {_fmt_signed(diff.total_cost_usd.delta, ' USD', 5)} ({_fmt_pct(diff.total_cost_usd.pct)}) |",
    ]

    if diff.openapi_diff.has_changes:
        lines.extend(["", "### OpenAPI Spec Changes"])
        for op in diff.openapi_diff.added:
            lines.append(f"- **Added:** `{op}`")
        for op in diff.openapi_diff.removed:
            lines.append(f"- **Removed (breaking):** `{op}`")

    if diff.broken:
        lines.extend(["", f"### Broken / New Regressions ({len(diff.broken)})"])
        for td in diff.broken:
            cat = td.curr_category or "prune"
            lines.append(
                f"- `{td.nodeid}` (`{cat}`): `{td.prev_outcome or 'new'}` → `failed` — {td.curr_failure}"
            )

    if diff.fixed:
        lines.extend(["", f"### Fixed Since Previous Version ({len(diff.fixed)})"])
        for td in diff.fixed:
            lat = f" ({td.curr_ms:.1f} ms)" if td.curr_ms is not None else ""
            lines.append(f"- `{td.nodeid}`: `failed` → `passed`{lat}")

    if diff.still_broken:
        lines.extend(["", f"### Still Failing ({len(diff.still_broken)})"])
        for td in diff.still_broken:
            lines.append(f"- `{td.nodeid}` (`{td.curr_category or 'prune'}`)")

    if diff.faster:
        lines.extend(["", f"### Performance Improvements ({len(diff.faster)})"])
        for td in diff.faster:
            lines.append(
                f"- `{td.nodeid}`: {td.prev_ms:.1f} ms → {td.curr_ms:.1f} ms "
                f"(**{_fmt_signed(td.delta_ms or 0.0, ' ms', 1)} / {_fmt_pct(td.delta_ms_pct)}**)"
            )

    if diff.slower:
        lines.extend(["", f"### Performance Regressions ({len(diff.slower)})"])
        for td in diff.slower:
            lines.append(
                f"- `{td.nodeid}`: {td.prev_ms:.1f} ms → {td.curr_ms:.1f} ms "
                f"(**{_fmt_signed(td.delta_ms or 0.0, ' ms', 1)} / {_fmt_pct(td.delta_ms_pct)}**)"
            )

    if diff.cheaper:
        lines.extend(["", f"### Cost Improvements ({len(diff.cheaper)})"])
        for td in diff.cheaper:
            lines.append(
                f"- `{td.nodeid}`: ${td.prev_cost:.6f} → ${td.curr_cost:.6f} "
                f"(**${_fmt_signed(td.delta_cost, '', 6)} / {_fmt_pct(td.delta_cost_pct)}**)"
            )

    if diff.costlier:
        lines.extend(["", f"### Cost Increases ({len(diff.costlier)})"])
        for td in diff.costlier:
            lines.append(
                f"- `{td.nodeid}`: ${td.prev_cost:.6f} → ${td.curr_cost:.6f} "
                f"(**${_fmt_signed(td.delta_cost, '', 6)} / {_fmt_pct(td.delta_cost_pct)}**)"
            )

    if diff.area_deltas:
        lines.extend(
            [
                "",
                "### Area Breakdown",
                "",
                "| Area | Passed | Failed | Skipped | Avg Latency | Spend |",
                "|------|-------:|-------:|--------:|------------:|------:|",
            ]
        )
        for ad in diff.area_deltas:
            lat_s = (
                f"{ad.curr_avg_ms:.1f} ms ({_fmt_signed(ad.delta_avg_ms, ' ms', 1)})"
                if diff.has_baseline and (ad.prev_avg_ms > 0 or ad.curr_avg_ms > 0)
                else f"{ad.curr_avg_ms:.1f} ms"
            )
            lines.append(
                f"| {ad.area} | {ad.curr_passed} | {ad.curr_failed} | {ad.curr_skipped} "
                f"| {lat_s} | ${ad.curr_cost_usd:.5f} |"
            )

    return "\n".join(lines) + "\n"


def render_markdown_summary(
    report: RunReport,
    previous_failures: set[str] | None = None,
    diff: VersionDiff | None = None,
) -> str:
    """Render markdown summary using the full VersionDiff when available."""
    if diff is not None:
        return render_diff_markdown(diff)
    if previous_failures is not None:
        # Backward-compatible lightweight diff when only failure nodeids are supplied
        prev_snap = RunSnapshot(
            prune_commit="previous",
            tests=[
                TestSnapshot(
                    nodeid=r.nodeid,
                    area=r.area,
                    outcome="failed" if r.nodeid in previous_failures else "passed",
                    duration_s=r.duration_s,
                )
                for r in report.records
            ],
        )
        return render_diff_markdown(compare_runs(prev_snap, report.to_snapshot()))
    return render_diff_markdown(compare_runs(None, report.to_snapshot()))


def write_reports(report: RunReport, output_dir: Path) -> tuple[Path, Path]:
    """Compare against ``reports/last_run.json``, save new snapshot/history, and write HTML + MD."""
    output_dir.mkdir(parents=True, exist_ok=True)
    prev_snapshot = load_snapshot(output_dir / "last_run.json")
    curr_snapshot = report.to_snapshot()
    diff = compare_runs(prev_snapshot, curr_snapshot)

    save_snapshot(curr_snapshot, output_dir)
    history = load_recent_history(output_dir, limit=10)

    html_path = output_dir / "report.html"
    html_path.write_text(render_html_report(report, diff=diff, history=history), encoding="utf-8")

    md = render_diff_markdown(diff)
    md_path = output_dir / "summary.md"
    md_path.write_text(md, encoding="utf-8")

    diff_json_path = output_dir / "diff.json"
    diff_json_path.write_text(
        json.dumps(
            {
                "verdict": diff.verdict,
                "prev_commit": diff.prev_commit,
                "curr_commit": diff.curr_commit,
                "broken": [td.nodeid for td in diff.broken],
                "fixed": [td.nodeid for td in diff.fixed],
                "still_broken": [td.nodeid for td in diff.still_broken],
                "faster_count": len(diff.faster),
                "slower_count": len(diff.slower),
                "cheaper_count": len(diff.cheaper),
                "costlier_count": len(diff.costlier),
                "openapi_added": diff.openapi_diff.added,
                "openapi_removed": diff.openapi_diff.removed,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(md)

    return html_path, md_path

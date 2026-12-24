"""Version-to-version run snapshot persistence, diffing, and OpenAPI spec comparison.

Computes exact deltas between a previous run/version and the current run:
- Regressions (passed -> failed)
- Fixes (failed -> passed)
- Persistent failures (failed -> failed)
- Performance improvements & regressions (ms and % delta, avg & p95)
- Cost improvements & regressions ($ and % delta)
- Area-by-area deltas
- Added/removed tests
- OpenAPI operation diffs (added / removed / changed paths & methods)
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _pct_delta(prev: float, curr: float) -> float | None:
    """Return percentage change from prev to curr, or None if prev == 0."""
    if prev == 0:
        return None if curr == 0 else 100.0
    return ((curr - prev) / abs(prev)) * 100.0


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (p / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)


@dataclass
class TestSnapshot:
    """Serializable per-test telemetry saved after every run."""

    __test__ = False

    nodeid: str
    area: str
    outcome: str  # "passed" | "failed" | "skipped"
    duration_s: float
    http_elapsed_ms: float | None = None
    http_status: int | None = None
    cost_usd: float = 0.0
    category: str | None = None
    category_reason: str = ""
    failure_summary: str = ""
    cache_hit: bool | None = None
    provider: str | None = None


@dataclass
class RunSnapshot:
    """Full serializable snapshot of one QA run against a specific Prune commit."""

    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    target_url: str = "https://api.withprune.com"
    prune_commit: str = "unknown"
    tests: list[TestSnapshot] = field(default_factory=list)
    openapi_operations: list[str] = field(default_factory=list)  # e.g. ["GET /health", ...]

    @property
    def passed(self) -> int:
        return sum(1 for t in self.tests if t.outcome == "passed")

    @property
    def failed(self) -> int:
        return sum(1 for t in self.tests if t.outcome == "failed")

    @property
    def skipped(self) -> int:
        return sum(1 for t in self.tests if t.outcome == "skipped")

    @property
    def executed(self) -> int:
        return self.passed + self.failed

    @property
    def pass_rate_pct(self) -> float:
        return (self.passed / self.executed * 100.0) if self.executed else 100.0

    @property
    def total_duration_s(self) -> float:
        return sum(t.duration_s for t in self.tests)

    @property
    def total_cost_usd(self) -> float:
        return sum(t.cost_usd for t in self.tests)

    @property
    def latencies_ms(self) -> list[float]:
        return [
            t.http_elapsed_ms
            for t in self.tests
            if t.http_elapsed_ms is not None and t.outcome != "skipped"
        ]

    @property
    def avg_latency_ms(self) -> float:
        vals = self.latencies_ms
        return (sum(vals) / len(vals)) if vals else 0.0

    @property
    def p95_latency_ms(self) -> float:
        return _percentile(self.latencies_ms, 95.0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunSnapshot:
        return cls(
            started_at=data.get("started_at", ""),
            target_url=data.get("target_url", "https://api.withprune.com"),
            prune_commit=data.get("prune_commit", "unknown"),
            tests=[TestSnapshot(**t) for t in data.get("tests", [])],
            openapi_operations=list(data.get("openapi_operations", [])),
        )


def extract_openapi_operations(spec: dict[str, Any]) -> list[str]:
    """Extract sorted ``METHOD /path`` strings from an OpenAPI JSON spec."""
    ops: list[str] = []
    for path, methods in spec.get("paths", {}).items():
        if not isinstance(methods, dict):
            continue
        for method in methods:
            if method.lower() in ("get", "post", "put", "patch", "delete", "head", "options"):
                ops.append(f"{method.upper()} {path}")
    return sorted(ops)


@dataclass
class MetricDelta:
    prev: float
    curr: float
    delta: float
    pct: float | None


@dataclass
class TestDelta:
    __test__ = False

    nodeid: str
    area: str
    prev_outcome: str | None
    curr_outcome: str | None
    prev_ms: float | None
    curr_ms: float | None
    delta_ms: float | None
    delta_ms_pct: float | None
    prev_cost: float
    curr_cost: float
    delta_cost: float
    delta_cost_pct: float | None
    prev_status: int | None = None
    curr_status: int | None = None
    prev_category: str | None = None
    curr_category: str | None = None
    prev_failure: str = ""
    curr_failure: str = ""


@dataclass
class AreaDelta:
    area: str
    prev_passed: int
    curr_passed: int
    prev_failed: int
    curr_failed: int
    prev_skipped: int
    curr_skipped: int
    prev_avg_ms: float
    curr_avg_ms: float
    delta_avg_ms: float
    delta_avg_ms_pct: float | None
    prev_cost_usd: float
    curr_cost_usd: float
    delta_cost_usd: float


@dataclass
class OpenAPIDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.removed)


@dataclass
class VersionDiff:
    """Comprehensive diff between a previous RunSnapshot and the current RunSnapshot."""

    has_baseline: bool
    prev_commit: str | None
    curr_commit: str
    prev_started_at: str | None
    curr_started_at: str

    verdict: str  # "REGRESSION" | "IMPROVED" | "STABLE" | "DEGRADED" | "FIRST_BASELINE"

    pass_rate: MetricDelta
    passed: MetricDelta
    failed: MetricDelta
    avg_latency_ms: MetricDelta
    p95_latency_ms: MetricDelta
    total_cost_usd: MetricDelta
    total_duration_s: MetricDelta

    broken: list[TestDelta] = field(default_factory=list)  # passed -> failed
    fixed: list[TestDelta] = field(default_factory=list)  # failed -> passed
    still_broken: list[TestDelta] = field(default_factory=list)  # failed -> failed
    new_tests: list[TestDelta] = field(default_factory=list)
    removed_tests: list[TestDelta] = field(default_factory=list)

    faster: list[TestDelta] = field(default_factory=list)  # latency improved beyond threshold
    slower: list[TestDelta] = field(default_factory=list)  # latency regressed beyond threshold
    cheaper: list[TestDelta] = field(default_factory=list)  # cost improved
    costlier: list[TestDelta] = field(default_factory=list)  # cost regressed

    area_deltas: list[AreaDelta] = field(default_factory=list)
    openapi_diff: OpenAPIDiff = field(default_factory=OpenAPIDiff)


def _make_metric_delta(prev: float, curr: float) -> MetricDelta:
    return MetricDelta(
        prev=prev,
        curr=curr,
        delta=curr - prev,
        pct=_pct_delta(prev, curr),
    )


def compare_runs(
    prev: RunSnapshot | None,
    curr: RunSnapshot,
    *,
    latency_pct_threshold: float = 15.0,
    latency_abs_ms_threshold: float = 20.0,
    cost_abs_threshold: float = 0.00001,
) -> VersionDiff:
    """Compare ``prev`` and ``curr`` snapshots and classify every regression, fix, and delta."""
    if prev is None:
        return VersionDiff(
            has_baseline=False,
            prev_commit=None,
            curr_commit=curr.prune_commit,
            prev_started_at=None,
            curr_started_at=curr.started_at,
            verdict="REGRESSION" if curr.failed > 0 else "FIRST_BASELINE",
            pass_rate=_make_metric_delta(curr.pass_rate_pct, curr.pass_rate_pct),
            passed=_make_metric_delta(curr.passed, curr.passed),
            failed=_make_metric_delta(curr.failed, curr.failed),
            avg_latency_ms=_make_metric_delta(curr.avg_latency_ms, curr.avg_latency_ms),
            p95_latency_ms=_make_metric_delta(curr.p95_latency_ms, curr.p95_latency_ms),
            total_cost_usd=_make_metric_delta(curr.total_cost_usd, curr.total_cost_usd),
            total_duration_s=_make_metric_delta(curr.total_duration_s, curr.total_duration_s),
            area_deltas=_compute_area_deltas(None, curr),
            openapi_diff=OpenAPIDiff(),
        )

    prev_map = {t.nodeid: t for t in prev.tests}
    curr_map = {t.nodeid: t for t in curr.tests}
    all_ids = sorted(set(prev_map) | set(curr_map))

    broken: list[TestDelta] = []
    fixed: list[TestDelta] = []
    still_broken: list[TestDelta] = []
    new_tests: list[TestDelta] = []
    removed_tests: list[TestDelta] = []
    faster: list[TestDelta] = []
    slower: list[TestDelta] = []
    cheaper: list[TestDelta] = []
    costlier: list[TestDelta] = []

    for nid in all_ids:
        pt = prev_map.get(nid)
        ct = curr_map.get(nid)

        if pt is None and ct is not None:
            td = TestDelta(
                nodeid=nid,
                area=ct.area,
                prev_outcome=None,
                curr_outcome=ct.outcome,
                prev_ms=None,
                curr_ms=ct.http_elapsed_ms,
                delta_ms=None,
                delta_ms_pct=None,
                prev_cost=0.0,
                curr_cost=ct.cost_usd,
                delta_cost=ct.cost_usd,
                delta_cost_pct=None,
                curr_status=ct.http_status,
                curr_category=ct.category,
                curr_failure=ct.failure_summary,
            )
            new_tests.append(td)
            if ct.outcome == "failed":
                broken.append(td)
            continue

        if ct is None and pt is not None:
            removed_tests.append(
                TestDelta(
                    nodeid=nid,
                    area=pt.area,
                    prev_outcome=pt.outcome,
                    curr_outcome=None,
                    prev_ms=pt.http_elapsed_ms,
                    curr_ms=None,
                    delta_ms=None,
                    delta_ms_pct=None,
                    prev_cost=pt.cost_usd,
                    curr_cost=0.0,
                    delta_cost=-pt.cost_usd,
                    delta_cost_pct=-100.0 if pt.cost_usd > 0 else None,
                    prev_status=pt.http_status,
                    prev_category=pt.category,
                    prev_failure=pt.failure_summary,
                )
            )
            continue

        assert pt is not None and ct is not None
        p_ms = pt.http_elapsed_ms
        c_ms = ct.http_elapsed_ms
        d_ms = (c_ms - p_ms) if (p_ms is not None and c_ms is not None) else None
        d_ms_pct = _pct_delta(p_ms, c_ms) if (p_ms is not None and c_ms is not None) else None
        d_cost = ct.cost_usd - pt.cost_usd
        d_cost_pct = _pct_delta(pt.cost_usd, ct.cost_usd)

        td = TestDelta(
            nodeid=nid,
            area=ct.area,
            prev_outcome=pt.outcome,
            curr_outcome=ct.outcome,
            prev_ms=p_ms,
            curr_ms=c_ms,
            delta_ms=d_ms,
            delta_ms_pct=d_ms_pct,
            prev_cost=pt.cost_usd,
            curr_cost=ct.cost_usd,
            delta_cost=d_cost,
            delta_cost_pct=d_cost_pct,
            prev_status=pt.http_status,
            curr_status=ct.http_status,
            prev_category=pt.category,
            curr_category=ct.category,
            prev_failure=pt.failure_summary,
            curr_failure=ct.failure_summary,
        )

        # Outcome transitions
        if pt.outcome != "failed" and ct.outcome == "failed":
            broken.append(td)
        elif pt.outcome == "failed" and ct.outcome == "passed":
            fixed.append(td)
        elif pt.outcome == "failed" and ct.outcome == "failed":
            still_broken.append(td)

        # Latency deltas (only on passing tests with measured HTTP timings)
        if (
            pt.outcome == "passed"
            and ct.outcome == "passed"
            and d_ms is not None
            and d_ms_pct is not None
            and abs(d_ms) >= latency_abs_ms_threshold
            and abs(d_ms_pct) >= latency_pct_threshold
        ):
            if d_ms < 0:
                faster.append(td)
            else:
                slower.append(td)

        # Cost deltas
        if pt.outcome == "passed" and ct.outcome == "passed" and abs(d_cost) >= cost_abs_threshold:
            if d_cost < 0:
                cheaper.append(td)
            else:
                costlier.append(td)

    # Sort performance & cost lists by largest magnitude first
    faster.sort(key=lambda x: x.delta_ms or 0.0)
    slower.sort(key=lambda x: -(x.delta_ms or 0.0))
    cheaper.sort(key=lambda x: x.delta_cost)
    costlier.sort(key=lambda x: -x.delta_cost)

    # OpenAPI diff
    prev_ops = set(prev.openapi_operations)
    curr_ops = set(curr.openapi_operations)
    openapi_diff = (
        OpenAPIDiff(
            added=sorted(curr_ops - prev_ops),
            removed=sorted(prev_ops - curr_ops),
        )
        if (prev_ops and curr_ops)
        else OpenAPIDiff()
    )

    # Overall release verdict
    if broken or openapi_diff.removed:
        verdict = "REGRESSION"
    elif slower or costlier:
        verdict = "DEGRADED"
    elif fixed or faster or cheaper or openapi_diff.added:
        verdict = "IMPROVED"
    else:
        verdict = "STABLE"

    return VersionDiff(
        has_baseline=True,
        prev_commit=prev.prune_commit,
        curr_commit=curr.prune_commit,
        prev_started_at=prev.started_at,
        curr_started_at=curr.started_at,
        verdict=verdict,
        pass_rate=_make_metric_delta(prev.pass_rate_pct, curr.pass_rate_pct),
        passed=_make_metric_delta(prev.passed, curr.passed),
        failed=_make_metric_delta(prev.failed, curr.failed),
        avg_latency_ms=_make_metric_delta(prev.avg_latency_ms, curr.avg_latency_ms),
        p95_latency_ms=_make_metric_delta(prev.p95_latency_ms, curr.p95_latency_ms),
        total_cost_usd=_make_metric_delta(prev.total_cost_usd, curr.total_cost_usd),
        total_duration_s=_make_metric_delta(prev.total_duration_s, curr.total_duration_s),
        broken=broken,
        fixed=fixed,
        still_broken=still_broken,
        new_tests=new_tests,
        removed_tests=removed_tests,
        faster=faster,
        slower=slower,
        cheaper=cheaper,
        costlier=costlier,
        area_deltas=_compute_area_deltas(prev, curr),
        openapi_diff=openapi_diff,
    )


def _compute_area_deltas(prev: RunSnapshot | None, curr: RunSnapshot) -> list[AreaDelta]:
    def _group(snap: RunSnapshot | None) -> dict[str, list[TestSnapshot]]:
        grouped: dict[str, list[TestSnapshot]] = defaultdict(list)
        if snap is not None:
            for t in snap.tests:
                grouped[t.area].append(t)
        return grouped

    p_groups = _group(prev)
    c_groups = _group(curr)
    areas = sorted(set(p_groups) | set(c_groups))
    result: list[AreaDelta] = []

    for area in areas:
        p_list = p_groups.get(area, [])
        c_list = c_groups.get(area, [])

        p_lat = [t.http_elapsed_ms for t in p_list if t.http_elapsed_ms is not None]
        c_lat = [t.http_elapsed_ms for t in c_list if t.http_elapsed_ms is not None]
        p_avg = sum(p_lat) / len(p_lat) if p_lat else 0.0
        c_avg = sum(c_lat) / len(c_lat) if c_lat else 0.0
        p_cost = sum(t.cost_usd for t in p_list)
        c_cost = sum(t.cost_usd for t in c_list)

        result.append(
            AreaDelta(
                area=area,
                prev_passed=sum(1 for t in p_list if t.outcome == "passed"),
                curr_passed=sum(1 for t in c_list if t.outcome == "passed"),
                prev_failed=sum(1 for t in p_list if t.outcome == "failed"),
                curr_failed=sum(1 for t in c_list if t.outcome == "failed"),
                prev_skipped=sum(1 for t in p_list if t.outcome == "skipped"),
                curr_skipped=sum(1 for t in c_list if t.outcome == "skipped"),
                prev_avg_ms=p_avg,
                curr_avg_ms=c_avg,
                delta_avg_ms=c_avg - p_avg,
                delta_avg_ms_pct=_pct_delta(p_avg, c_avg) if prev is not None else None,
                prev_cost_usd=p_cost,
                curr_cost_usd=c_cost,
                delta_cost_usd=c_cost - p_cost,
            )
        )
    return result


def save_snapshot(snapshot: RunSnapshot, output_dir: Path) -> Path:
    """Save snapshot to ``reports/last_run.json`` and ``reports/history/<ts>_<commit>.json``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    history_dir = output_dir / "history"
    history_dir.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(snapshot.to_dict(), indent=2)
    last_path = output_dir / "last_run.json"
    last_path.write_text(payload, encoding="utf-8")

    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    safe_commit = "".join(c for c in snapshot.prune_commit if c.isalnum() or c in ("-", "_"))[:16] or "unknown"
    hist_path = history_dir / f"{ts}_{safe_commit}.json"
    hist_path.write_text(payload, encoding="utf-8")
    return hist_path


def load_snapshot(path: Path) -> RunSnapshot | None:
    if not path.exists():
        return None
    try:
        return RunSnapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return None


def load_recent_history(output_dir: Path, limit: int = 10) -> list[RunSnapshot]:
    """Load the most recent historical snapshots sorted oldest -> newest."""
    history_dir = output_dir / "history"
    if not history_dir.exists():
        return []
    files = sorted(history_dir.glob("*.json"))[-limit:]
    snaps: list[RunSnapshot] = []
    for f in files:
        snap = load_snapshot(f)
        if snap is not None:
            snaps.append(snap)
    return snaps


def _main(argv: list[str]) -> int:
    """CLI entrypoint: ``python -m prune_qa.diff <prev.json> <curr.json>``."""
    from prune_qa.reporting import render_diff_markdown

    if len(argv) != 3:
        print("Usage: python -m prune_qa.diff <prev_snapshot.json> <curr_snapshot.json>", file=sys.stderr)
        return 2
    prev = load_snapshot(Path(argv[1]))
    curr = load_snapshot(Path(argv[2]))
    if prev is None or curr is None:
        print("Failed to load one or both snapshot files.", file=sys.stderr)
        return 1
    diff = compare_runs(prev, curr)
    print(render_diff_markdown(diff))
    return 1 if diff.broken else 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))

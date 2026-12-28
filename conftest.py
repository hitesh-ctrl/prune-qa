"""Pytest configuration, shared fixtures, run-cost guard, failure triage, and report generation."""

from __future__ import annotations

import contextlib
import random
import string
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from prune_qa.classify import classify_failure
from prune_qa.client import AuthStyle, PruneClient, RecordedExchange
from prune_qa.config import PROVIDERS, PruneConfig, load_config
from prune_qa.diff import extract_openapi_operations
from prune_qa.reporting import RunReport, TestOutcomeRecord, write_reports
from prune_qa.setup_checks import SetupError, mock_problem
from prune_qa.throttle import FuzzThrottle, RouteThrottle

DEFAULT_PAID_TEST_COST_USD = 0.002


class CostGuard:
    """Tracks estimated spend across a pytest session and aborts before exceeding budget."""

    def __init__(self, max_cost_usd: float) -> None:
        self.max_cost_usd = max_cost_usd
        self.spent_usd: float = 0.0

    def reserve(self, estimated_usd: float, nodeid: str) -> None:
        if estimated_usd <= 0:
            return
        if self.spent_usd + estimated_usd > self.max_cost_usd:
            pytest.exit(
                f"Run cost guard triggered before {nodeid}: "
                f"projected ${self.spent_usd + estimated_usd:.4f} > "
                f"limit ${self.max_cost_usd:.4f}",
                returncode=3,
            )
        self.spent_usd += estimated_usd

    def settle(self, estimated_usd: float, receipts_usd: float) -> None:
        """After a test: if its receipts add up to more than the estimate, count what they say."""
        self.spent_usd += max(0.0, receipts_usd - estimated_usd)


def _estimate_item_cost(item: pytest.Item) -> float:
    cost_marker = item.get_closest_marker("cost")
    if cost_marker and cost_marker.args:
        return float(cost_marker.args[0])
    if item.get_closest_marker("costs_money") is not None:
        return DEFAULT_PAID_TEST_COST_USD
    return 0.0


def _receipts_usd(exchanges: list[RecordedExchange]) -> float:
    costs = ((e.receipt or {}).get("cost_with_prune_usd") for e in exchanges)
    return sum(float(cost) for cost in costs if isinstance(cost, int | float))


def _area_from_nodeid(nodeid: str) -> str:
    parts = nodeid.split("/")
    if len(parts) >= 2 and parts[0] == "tests":
        return parts[1]
    return parts[0]


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "cost(usd): Declared estimated USD cost for the session cost guard",
    )
    cfg = load_config()
    config._prune_cfg = cfg  # type: ignore[attr-defined]
    config._prune_cost_guard = CostGuard(cfg.max_run_cost_usd)  # type: ignore[attr-defined]
    config._prune_report = RunReport(target_url=cfg.base_url)  # type: ignore[attr-defined]
    config._prune_active_clients = []  # type: ignore[attr-defined]
    config._prune_health_ok = None  # type: ignore[attr-defined]

    # Best-effort fetch of live Prune commit SHA & OpenAPI operations for version diffing
    marker_expr = str(getattr(config.option, "markexpr", "") or "")
    config._prune_is_unit_only = marker_expr.strip() == "unit"  # type: ignore[attr-defined]
    if not config._prune_is_unit_only:  # type: ignore[attr-defined]
        try:
            resp = httpx.get(f"{cfg.base_url}/version", timeout=15.0)
            if resp.status_code == 200:
                config._prune_report.prune_commit = resp.json().get("commit", "unknown")  # type: ignore[attr-defined]
            health = httpx.get(f"{cfg.base_url}/health", timeout=15.0)
            config._prune_health_ok = health.status_code == 200  # type: ignore[attr-defined]
            spec = httpx.get(f"{cfg.base_url}/openapi.json", timeout=15.0)
            if spec.status_code == 200:
                config._prune_report.openapi_operations = extract_openapi_operations(spec.json())  # type: ignore[attr-defined]
        except Exception:
            pass


@pytest.hookimpl(trylast=True)  # after -m and -k have removed the tests that won't run
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Leave out tests for providers that are switched off in PRUNE_PROVIDERS."""
    switched_off = set(PROVIDERS) - config._prune_cfg.providers  # type: ignore[attr-defined]
    dropped = [item for item in items if any(item.get_closest_marker(name) for name in switched_off)]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = [item for item in items if item not in dropped]


def pytest_runtest_setup(item: pytest.Item) -> None:
    est = _estimate_item_cost(item)
    item._prune_estimated_cost = est  # type: ignore[attr-defined]
    item._prune_history_watermark = {}  # type: ignore[attr-defined]
    for c in item.config._prune_active_clients:  # type: ignore[attr-defined]
        item._prune_history_watermark[id(c)] = len(c.history)  # type: ignore[attr-defined]
    item.config._prune_cost_guard.reserve(est, item.nodeid)  # type: ignore[attr-defined]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Iterator[None]:
    outcome = yield
    rep = outcome.get_result()
    if rep.when != "call" and not (rep.when == "setup" and not rep.passed):
        return

    report: RunReport = item.config._prune_report  # type: ignore[attr-defined]
    est_cost = float(getattr(item, "_prune_estimated_cost", 0.0))

    if rep.skipped:
        report.records.append(
            TestOutcomeRecord(
                nodeid=item.nodeid,
                area=_area_from_nodeid(item.nodeid),
                outcome="skipped",
                duration_s=rep.duration,
                estimated_cost_usd=0.0,
            )
        )
        return

    # Find the most recent HTTP exchange recorded during this test
    last_exchange: RecordedExchange | None = None
    receipts_usd = 0.0
    watermarks: dict[int, int] = getattr(item, "_prune_history_watermark", {})
    for c in item.config._prune_active_clients:  # type: ignore[attr-defined]
        wm = watermarks.get(id(c), 0)
        if len(c.history) > wm:
            if last_exchange is None or c.history[-1].finished_at > last_exchange.finished_at:
                last_exchange = c.history[-1]
            receipts_usd += _receipts_usd(c.history[wm:])
    item.config._prune_cost_guard.settle(est_cost, receipts_usd)  # type: ignore[attr-defined]

    if rep.passed:
        report.records.append(
            TestOutcomeRecord(
                nodeid=item.nodeid,
                area=_area_from_nodeid(item.nodeid),
                outcome="passed",
                duration_s=rep.duration,
                estimated_cost_usd=est_cost,
                exchange=last_exchange,
            )
        )
    elif rep.failed:
        exc = call.excinfo.value if call.excinfo else None
        triage = classify_failure(
            exc,
            last_exchange,
            health_ok=getattr(item.config, "_prune_health_ok", None),
        )
        report.records.append(
            TestOutcomeRecord(
                nodeid=item.nodeid,
                area=_area_from_nodeid(item.nodeid),
                outcome="failed",
                duration_s=rep.duration,
                estimated_cost_usd=est_cost,
                failure_message=str(rep.longrepr)[:4000],
                category=triage.category,
                category_reason=triage.reason,
                exchange=last_exchange,
            )
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    cfg: PruneConfig = session.config._prune_cfg  # type: ignore[attr-defined]
    report: RunReport = session.config._prune_report  # type: ignore[attr-defined]
    is_unit_only = bool(getattr(session.config, "_prune_is_unit_only", False))
    if report.records and not is_unit_only:
        write_reports(report, cfg.report_dir)


# ---------------------------------------------------------------------------
# Core Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def config(pytestconfig: pytest.Config) -> PruneConfig:
    return pytestconfig._prune_cfg  # type: ignore[attr-defined]


@pytest.fixture(scope="session")
def throttle(config: PruneConfig) -> RouteThrottle:
    return RouteThrottle(
        proxy_rpm=config.proxy_rpm_limit,
        account_rpm=config.account_rpm_limit,
        # A gateway on this machine has no per-IP limits to respect.
        enabled=httpx.URL(config.base_url).host not in ("127.0.0.1", "localhost"),
    )


def _register_client(pytestconfig: pytest.Config, client: PruneClient) -> PruneClient:
    pytestconfig._prune_active_clients.append(client)  # type: ignore[attr-defined]
    return client


@pytest.fixture(scope="session")
def public_client(
    pytestconfig: pytest.Config,
    config: PruneConfig,
    throttle: RouteThrottle,
) -> Iterator[PruneClient]:
    client = _register_client(
        pytestconfig,
        PruneClient(
            base_url=config.base_url,
            api_key="",
            auth_style=AuthStyle.NONE,
            timeout_s=config.request_timeout_s,
            throttle=throttle,
            extra_secrets=config.all_secrets,
        ),
    )
    yield client
    client.close()


@pytest.fixture(scope="session")
def client_a(
    pytestconfig: pytest.Config,
    config: PruneConfig,
    throttle: RouteThrottle,
) -> Iterator[PruneClient]:
    key = config.effective_a_ci_key()
    if not key:
        pytest.skip("PRUNE_ACCOUNT_A_CI_KEY not set")
    client = _register_client(
        pytestconfig,
        PruneClient(
            base_url=config.base_url,
            api_key=key,
            auth_style=AuthStyle.BEARER,
            timeout_s=config.request_timeout_s,
            throttle=throttle,
            extra_secrets=config.all_secrets,
        ),
    )
    yield client
    client.close()


@pytest.fixture(scope="session")
def client_a_admin(
    pytestconfig: pytest.Config,
    config: PruneConfig,
    throttle: RouteThrottle,
) -> Iterator[PruneClient]:
    if not config.account_a_unrestricted_key:
        pytest.skip("PRUNE_ACCOUNT_A_UNRESTRICTED_KEY not set")
    client = _register_client(
        pytestconfig,
        PruneClient(
            base_url=config.base_url,
            api_key=config.account_a_unrestricted_key,
            auth_style=AuthStyle.BEARER,
            timeout_s=config.request_timeout_s,
            throttle=throttle,
            extra_secrets=config.all_secrets,
        ),
    )
    yield client
    client.close()


@pytest.fixture(scope="session")
def client_b(
    pytestconfig: pytest.Config,
    config: PruneConfig,
    throttle: RouteThrottle,
) -> Iterator[PruneClient]:
    key = config.effective_b_ci_key()
    if not key:
        pytest.skip("PRUNE_ACCOUNT_B_CI_KEY not set")
    client = _register_client(
        pytestconfig,
        PruneClient(
            base_url=config.base_url,
            api_key=key,
            auth_style=AuthStyle.BEARER,
            timeout_s=config.request_timeout_s,
            throttle=throttle,
            extra_secrets=config.all_secrets,
        ),
    )
    yield client
    client.close()


@pytest.fixture(scope="session")
def client_b_admin(
    pytestconfig: pytest.Config,
    config: PruneConfig,
    throttle: RouteThrottle,
) -> Iterator[PruneClient]:
    if not config.account_b_unrestricted_key:
        pytest.skip("PRUNE_ACCOUNT_B_UNRESTRICTED_KEY not set")
    client = _register_client(
        pytestconfig,
        PruneClient(
            base_url=config.base_url,
            api_key=config.account_b_unrestricted_key,
            auth_style=AuthStyle.BEARER,
            timeout_s=config.request_timeout_s,
            throttle=throttle,
            extra_secrets=config.all_secrets,
        ),
    )
    yield client
    client.close()


@pytest.fixture()
def run_id() -> str:
    # Letters only: Shield masks things that look like phone or card numbers, which would break lookups in the mock.
    return "qa-" + "".join(random.choices(string.ascii_lowercase, k=16))


@pytest.fixture()
def nonce() -> str:
    return uuid.uuid4().hex[:10]


@pytest.fixture(scope="session")
def public_key_pem(public_client: PruneClient) -> str:
    resp = public_client.get("/v1/public-key.pem", auto_run_id=False)
    assert resp.status_code == 200, f"Failed to fetch /v1/public-key.pem: {resp.status_code}"
    return resp.text


@pytest.fixture()
def mint_temp_key(client_a_admin: PruneClient) -> Iterator[Callable[..., dict[str, Any]]]:
    """Mint a temporary scoped key on Account A and guarantee revocation in teardown."""
    created_ids: list[str] = []

    def _mint(**payload: Any) -> dict[str, Any]:
        body = {"expires_in_days": 1, **payload}
        resp = client_a_admin.post("/v1/keys", json_body=body)
        assert resp.status_code in (200, 201), (
            f"Failed to mint scoped key: {resp.status_code} {resp.text[:300]}"
        )
        data = resp.json()
        key_id = data.get("id") or data.get("key_id")
        if key_id:
            created_ids.append(str(key_id))
        return data

    yield _mint

    for kid in reversed(created_ids):
        with contextlib.suppress(Exception):
            client_a_admin.delete(f"/v1/keys/{kid}")


@pytest.fixture(scope="session")
def mock_status(config: PruneConfig) -> str:
    return mock_problem(config)


@pytest.fixture(autouse=True)
def mock_is_up(request: pytest.FixtureRequest, config: PruneConfig) -> None:
    """Check the mock once per run, so a closed tunnel doesn't look like many Prune failures."""
    if request.node.get_closest_marker("ollama") is None:
        return
    if not (config.mock_upstream_url and config.mock_admin_token):
        pytest.skip("PRUNE_MOCK_UPSTREAM_URL or PRUNE_MOCK_ADMIN_TOKEN not set")
    if problem := request.getfixturevalue("mock_status"):
        raise SetupError(f"Mock server: {problem}")


@pytest.fixture()
def mock_calls(config: PruneConfig) -> Callable[[str], int]:
    """mock_calls(text) = how many calls containing that text reached Account B's mock provider."""

    def _count(text: str) -> int:
        resp = httpx.get(
            f"{config.mock_upstream_url}/_mock/requests",
            params={"contains": text},
            headers={"Authorization": f"Bearer {config.mock_admin_token}"},
            timeout=30.0,
        )
        resp.raise_for_status()
        return int(resp.json()["count"])

    return _count


@pytest.fixture(scope="session")
def fuzz_client(
    pytestconfig: pytest.Config,
    config: PruneConfig,
    throttle: RouteThrottle,
) -> Iterator[PruneClient]:
    """Account B's limited key, at most 1 request a second. Never falls back to the unrestricted key."""
    if not config.account_b_ci_key:
        pytest.skip("PRUNE_ACCOUNT_B_CI_KEY not set")
    if config.account_b_ci_key == config.account_b_unrestricted_key:
        raise SetupError("PRUNE_ACCOUNT_B_CI_KEY is the unrestricted key. Fuzzing must use the limited one.")
    client = _register_client(
        pytestconfig,
        PruneClient(
            base_url=config.base_url,
            api_key=config.account_b_ci_key,
            timeout_s=config.request_timeout_s,
            throttle=FuzzThrottle(throttle),
            extra_secrets=config.all_secrets,
        ),
    )
    yield client
    client.close()

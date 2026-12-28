"""Run the live tests against the fake gateway, in a separate pytest, and check what gets reported."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_gateway import FakeGateway

from mock_upstream import server as mock

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
KEYS = {
    f"PRUNE_ACCOUNT_{name}_KEY": f"prune_test_{name.lower()}_0123456789abcdef"
    for name in ("A_UNRESTRICTED", "A_CI", "B_UNRESTRICTED", "B_CI")
}


@pytest.fixture
def gateway() -> Iterator[FakeGateway]:
    server, mock_url = mock.start(admin_token="mock-token")
    a, b = ({key for name, key in KEYS.items() if f"ACCOUNT_{account}" in name} for account in "AB")
    fake = FakeGateway(a, b, mock_url)
    yield fake
    fake.shutdown()
    server.shutdown()


def categories(reports: Path) -> set[str]:
    """The triage label of every failed test in the saved report."""
    tests = json.loads((reports / "last_run.json").read_text())["tests"]
    return {t["category"] for t in tests if t["outcome"] == "failed"}


def calls(gateway: FakeGateway) -> list[str]:
    """Requests the tests sent, without the version and health checks at the start of a run."""
    return [seen for seen in gateway.paths_seen if seen not in ("GET /version", "GET /health", "GET /openapi.json")]


def run(gateway: FakeGateway, reports: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    settings = {
        "PRUNE_BASE_URL": gateway.url,
        "PRUNE_MOCK_UPSTREAM_URL": gateway.mock_url,
        "PRUNE_MOCK_ADMIN_TOKEN": "mock-token",
        "PRUNE_CACHE_SAVE_DELAY": "0.01",
        "PRUNE_REPORT_DIR": str(reports),
        # Set even when empty, so a developer's own .env can't change these tests.
        "PRUNE_PROVIDERS": "",
        "PRUNE_FUZZ_OK": "",
        "PRUNE_MAX_RUN_COST_USD": "1",
        **KEYS,
        **env,
    }
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args], cwd=ROOT, env={**os.environ, **settings},
        capture_output=True, text=True, timeout=110,
    )


def test_closed_tunnel_stops_mock_tests_before_they_reach_prune(gateway: FakeGateway, tmp_path: Path) -> None:
    result = run(gateway, tmp_path, "tests/providers", "-m", "ollama", PRUNE_MOCK_UPSTREAM_URL="http://127.0.0.1:9")
    assert result.returncode == 1 and "tunnel address is old" in result.stdout
    assert calls(gateway) == []
    assert categories(tmp_path) == {"environment"}


@pytest.mark.parametrize("area", ["providers", "streaming", "caching"])
def test_area_passes(gateway: FakeGateway, tmp_path: Path, area: str) -> None:
    result = run(gateway, tmp_path, f"tests/{area}")
    assert result.returncode == 0, result.stdout


def test_busy_provider_is_skipped_not_failed(gateway: FakeGateway, tmp_path: Path) -> None:
    gateway.busy = True
    result = run(gateway, tmp_path, "tests/providers", "tests/streaming", "-k",
                 "test_chat or test_real_tool_call or test_stream")
    assert result.returncode == 0 and "8 skipped" in result.stdout, result.stdout


def test_paid_providers_are_off_unless_named(gateway: FakeGateway, tmp_path: Path) -> None:
    listing = ("tests/providers", "tests/streaming", "--collect-only", "-q")
    free = run(gateway, tmp_path, *listing).stdout
    assert "test_chat[gemini]" in free and "test_anthropic_style_stream[openrouter]" in free
    assert "[openai]" not in free and "[anthropic]" not in free
    result = run(gateway, tmp_path, "tests/providers", "tests/streaming", "-k", "openai or anthropic",
                 PRUNE_PROVIDERS="openai, anthropic")
    assert result.returncode == 0, result.stdout
    assert "[openai]" in run(gateway, tmp_path, *listing, PRUNE_PROVIDERS="openai").stdout


@pytest.mark.parametrize("bug, area, caught_by", [
    ("zero_stream_receipt", "streaming", "test_stream"),
    ("buffers_streams", "streaming", "test_text_arrives_before_the_stream_ends"),
    ("ignores_cache_off", "caching", "test_cache_off_never_hits"),
    ("replay_changes_finish", "caching", "test_replayed_stream_is_the_same"),
    ("crash", "contract", "test_operation"),
])
def test_planted_faults_are_noticed(gateway: FakeGateway, tmp_path: Path, bug: str, area: str, caught_by: str) -> None:
    gateway.bugs = {bug}
    result = run(gateway, tmp_path, f"tests/{area}", "-k", caught_by, PRUNE_FUZZ_OK="1")
    assert result.returncode == 1, result.stdout
    assert categories(tmp_path) == {"prune"}


def test_fuzzing_runs_only_when_allowed_and_leaves_the_vault_alone(gateway: FakeGateway, tmp_path: Path) -> None:
    result = run(gateway, tmp_path, "tests/contract")
    assert "Tell your mentor first" in result.stdout and calls(gateway) == []
    result = run(gateway, tmp_path, "tests/contract", PRUNE_FUZZ_OK="1")
    assert result.returncode == 0, result.stdout
    assert gateway.paths_seen.count("POST /v1/things") >= 5
    assert "PUT /v1/auth/provider-keys" not in gateway.paths_seen


def test_fuzzing_refuses_an_account_with_real_provider_keys(gateway: FakeGateway, tmp_path: Path) -> None:
    gateway.b_provider_keys = ["ollama", "openai"]
    result = run(gateway, tmp_path, "tests/contract", PRUNE_FUZZ_OK="1")
    assert result.returncode == 1
    assert "real provider keys (openai)" in result.stdout
    assert "POST /v1/things" not in gateway.paths_seen


def test_failure_report_is_labelled_and_has_no_keys(gateway: FakeGateway, tmp_path: Path) -> None:
    gateway.fail_chat_with = (503, {"X-Prune-Provider": "gemini"})
    result = run(gateway, tmp_path, "tests/providers", "-k", "test_chat and gemini", "--showlocals")
    assert result.returncode == 1
    assert categories(tmp_path) == {"upstream"}
    saved = result.stdout + "".join(f.read_text() for f in tmp_path.rglob("*") if f.is_file())
    assert "curl" in saved
    for key in KEYS.values():
        assert key not in saved


def test_run_stops_when_receipts_show_overspending(gateway: FakeGateway, tmp_path: Path) -> None:
    gateway.cost_usd = 5.0
    result = run(gateway, tmp_path, "tests/providers", "-k", "test_chat")
    assert result.returncode == 3
    assert "cost guard" in result.stdout + result.stderr

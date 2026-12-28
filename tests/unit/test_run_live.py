"""scripts/run_live.py with a stand-in for cloudflared, so nothing leaves this machine."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from prune_qa.config import PruneConfig
from scripts import run_live, setup_accounts

pytestmark = pytest.mark.unit

URL = "https://quiet-river-1.trycloudflare.com"


@pytest.fixture
def cloudflared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str], None]:
    def install(script: str) -> None:
        program = tmp_path / "cloudflared"
        program.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\n{script}\n")
        program.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return install


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    config = PruneConfig(account_b_unrestricted_key="admin-key", mock_admin_token="token")
    monkeypatch.setattr(run_live, "load_config", lambda: config)
    monkeypatch.setattr(run_live, "RESULTS", tmp_path / "results.txt")
    monkeypatch.setattr(run_live, "REPORTS", tmp_path / "reports")
    connected: list[str] = []
    problems = ["too new", ""]
    monkeypatch.setattr(setup_accounts, "mock_problem", lambda config: problems.pop(0))
    monkeypatch.setattr(setup_accounts, "connect_mock", lambda config, address: connected.append(address))
    answers = [{"Status": 3}, {"Status": 0, "Answer": [{"data": "192.0.2.1"}]}]
    monkeypatch.setattr(httpx, "get", lambda url, **kwargs: httpx.Response(200, json=answers.pop(0)))
    monkeypatch.setattr(run_live.time, "sleep", lambda s, sleep=run_live.time.sleep: sleep(min(s, 0.05)))
    return connected


def test_connects_runs_saves_and_cleans_up(
    cloudflared: Callable[[str], None], live: list[str], tmp_path: Path
) -> None:
    cloudflared(f"echo 'https://api.trycloudflare.com'; echo '| {URL} |' >&2; echo 'INF Registered tunnel connection'; exec sleep 60")
    assert run_live.main(["tests/unit/test_mock_upstream.py", "-q", "-p", "no:cacheprovider"]) == 0
    assert live == [URL]
    assert " passed" in run_live.RESULTS.read_text()
    assert [f.read_text() for f in run_live.REPORTS.iterdir()] == [run_live.RESULTS.read_text()]
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "pid").read_text()), 0)


def test_tunnel_that_fails_is_explained(cloudflared: Callable[[str], None], live: list[str]) -> None:
    cloudflared("echo 'ERR no internet'; exit 1")
    with pytest.raises(SystemExit, match="no internet"):
        run_live.main([])
    assert live == []

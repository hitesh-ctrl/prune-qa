"""scripts/setup_accounts.py and the mock check, with no network."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import httpx
import pytest

from mock_upstream import server as mock
from prune_qa.config import PruneConfig
from prune_qa.setup_checks import mock_problem
from scripts import setup_accounts

pytestmark = pytest.mark.unit


def test_failure_names_the_account_and_reason_but_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "secret-key-of-account-b"
    config = PruneConfig(base_url="https://gateway.test", account_a_unrestricted_key="other-key", account_b_unrestricted_key=key)
    body = {"code": "free_trial_ended", "message": f"Choose a plan. Key: {key}"}
    monkeypatch.setattr(httpx, "request", lambda *args, **kwargs: httpx.Response(402, json=body))
    with pytest.raises(SystemExit) as stopped:
        setup_accounts.call(config, key, "POST", "/v1/keys", {})
    message = str(stopped.value)
    assert "Account B" in message and "HTTP 402" in message and "free_trial_ended" in message
    assert key not in message


def test_mock_check_says_what_is_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    server, url = mock.start(admin_token="right")
    config = PruneConfig(mock_upstream_url=url, mock_admin_token="right")
    assert mock_problem(config) == ""
    assert "PRUNE_MOCK_ADMIN_TOKEN differs" in mock_problem(dataclasses.replace(config, mock_admin_token="wrong"))
    server.shutdown()
    server.server_close()
    assert "no answer" in mock_problem(config)
    for status, words in [(502, "isn't running"), (530, "tunnel is closed"), (403, "isn't our mock")]:
        monkeypatch.setattr(httpx, "get", lambda *a, status=status, **k: httpx.Response(status, text="error"))
        assert words in mock_problem(config)


def test_connect_mock_saves_the_address_in_both_places(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("PRUNE_MOCK_UPSTREAM_URL=https://old.test\nPRUNE_MOCK_ADMIN_TOKEN=keep\n")
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(setup_accounts, "ENV_FILE", env_file)
    monkeypatch.setattr(setup_accounts, "mock_problem", lambda config: "")
    monkeypatch.setattr(setup_accounts, "call", lambda config, key, method, path, body: sent.append(body))
    setup_accounts.connect_mock(PruneConfig(account_b_unrestricted_key="admin"), "https://new.test/")
    assert sent == [{"provider": "ollama", "api_key": "https://new.test"}]
    assert env_file.read_text().splitlines() == ["PRUNE_MOCK_ADMIN_TOKEN=keep", "PRUNE_MOCK_UPSTREAM_URL=https://new.test"]

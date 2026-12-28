"""Stream reading, settings, receipt checks, assertions and the cost guard."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import CostGuard
from prune_qa.assertions import assert_token_counts, skip_if_provider_is_busy
from prune_qa.classify import FailureCategory, classify_failure
from prune_qa.client import PruneClient, SSEStreamResult
from prune_qa.config import load_config, load_dotenv
from prune_qa.setup_checks import SetupError, real_providers

pytestmark = pytest.mark.unit


def read(*lines: str) -> SSEStreamResult:
    result = SSEStreamResult(200, {}, [], [], False, 0.0, "")
    for line in lines:
        result.add_line(line)
    return result


def chunk(finish: str | None = None, **delta: Any) -> str:
    return "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]})


def test_stream_joins_text_and_tool_call_pieces() -> None:
    pieces = [{"index": 0, "function": {"name": "get_weather", "arguments": '{"city":'}}, {"index": 0, "function": {"arguments": ' "Paris"}'}}]
    result = read(": ping", "event: x", chunk(content="a"), chunk(content="b"), chunk(tool_calls=pieces[:1]),
                  chunk("tool_calls", tool_calls=pieces[1:]), "data: [DONE]")
    assert (result.text, result.finish_reasons, result.saw_done, result.bad_lines) == ("ab", ["tool_calls"], True, [])
    assert result.tool_calls == [{"name": "get_weather", "arguments": '{"city": "Paris"}'}]


def test_stream_keeps_malformed_lines() -> None:
    assert read("data: {oops", "garbage", "data: [1]").bad_lines == ["data: {oops", "garbage", "data: [1]"]


def test_request_without_an_answer_is_still_recorded() -> None:
    client = PruneClient(base_url="http://127.0.0.1:9", api_key="k")
    with pytest.raises(httpx.ConnectError):
        client.get("/health")
    with pytest.raises(httpx.ConnectError):
        client.chat_stream("m", "hi")
    assert [e.status_code for e in client.history] == [0, 0]


def test_dotenv_does_not_replace_real_variables(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("QA_SET", "shell")
    monkeypatch.setenv("QA_NEW", "x")
    monkeypatch.delenv("QA_NEW")
    file = tmp_path / ".env"
    file.write_text("# note\nQA_SET=file\nQA_NEW='quoted'\n")
    load_dotenv(file)
    assert (os.environ["QA_SET"], os.environ["QA_NEW"]) == ("shell", "quoted")


def test_only_free_providers_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRUNE_PROVIDERS", "")
    assert load_config().providers == {"gemini", "openrouter"}
    monkeypatch.setenv("PRUNE_PROVIDERS", "gemni")
    with pytest.raises(ValueError, match="gemni"):
        load_config()


def test_token_check_names_every_problem() -> None:
    good = {"upstream_prompt_tokens": 100, "completion_tokens": 20, "cost_with_prune_usd": 0, "cost_without_prune_usd": 0}
    usage = {"prompt_tokens": 100, "completion_tokens": 20}
    assert_token_counts(usage, good, 100, 20)
    with pytest.raises(AssertionError, match=r"no `usage`.*receipt says \(1, 20\).*should cost \$0"):
        assert_token_counts(None, {**good, "upstream_prompt_tokens": 1, "cost_with_prune_usd": 0.1}, 100, 20)


def test_only_the_providers_own_429_is_skipped() -> None:
    skip_if_provider_is_busy(429, '{"code": "rate_limited"}')
    with pytest.raises(pytest.skip.Exception):
        skip_if_provider_is_busy(429, '{"upstream_status": 429}')


def test_setup_problems_are_not_blamed_on_prune() -> None:
    assert classify_failure(SetupError("tunnel closed"), None).category is FailureCategory.ENVIRONMENT
    listing = {"providers": [{"provider": "ollama", "is_configured": True}, {"provider": "openai", "is_configured": True}]}
    assert real_providers(listing) == ["openai"]


def test_cost_guard_counts_receipts_above_the_estimate() -> None:
    guard = CostGuard(1.0)
    guard.reserve(0.1, "a")
    guard.settle(0.1, 0.05)
    assert guard.spent_usd == pytest.approx(0.1)
    guard.settle(0.1, 0.95)
    with pytest.raises(pytest.exit.Exception):
        guard.reserve(0.1, "b")

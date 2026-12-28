"""Repeat calls are served from the cache, and nothing else is.

Most of these run on account B, where the mock provider counts calls. A real cache hit means the second call never
reached the provider, which is stronger proof than Prune's own header.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest

from data.tools import GET_WEATHER
from prune_qa.assertions import assert_usage
from prune_qa.client import PruneClient, SSEStreamResult
from prune_qa.config import PruneConfig
from prune_qa.providers import OLLAMA_PATH
from prune_qa.receipts import extract_receipt, verify_receipt_offline

SAVE_DELAY = float(os.getenv("PRUNE_CACHE_SAVE_DELAY") or 1.5)  # seconds for Prune to store an answer before we ask again


def is_hit(headers: Mapping[str, str]) -> bool:
    return headers.get("x-prune-cache-hit", "").lower() == "true"


@pytest.fixture
def ask(client_b: PruneClient, run_id: str) -> Callable[..., httpx.Response]:
    """ask() sends the same request every time. Keyword arguments change one thing."""
    def send(model: str = "mock-ok", prompt: str = "hello", cache: str = "exact", **extra: Any) -> httpx.Response:
        response = client_b.chat(model, f"{prompt} ({run_id})", path=OLLAMA_PATH, headers={"X-Prune-Cache": cache}, **extra)
        time.sleep(SAVE_DELAY)
        return response
    return send


@pytest.mark.ollama
def test_identical_call_is_a_hit(ask: Callable[..., httpx.Response], mock_calls: Callable[[str], int], run_id: str) -> None:
    first, second = ask("tokens-100-20"), ask("tokens-100-20")
    assert (first.status_code, second.status_code) == (200, 200)
    assert not is_hit(first.headers), "a prompt nobody sent before was a cache hit"
    assert is_hit(second.headers)
    assert second.headers.get("x-prune-cache-type") == "exact"
    assert mock_calls(run_id) == 1, "Prune reported a hit but still called the provider"
    assert second.json()["choices"][0]["message"]["content"] == first.json()["choices"][0]["message"]["content"]
    assert extract_receipt(second.json())["cache_hit"] is True


@pytest.mark.ollama
def test_hit_is_faster(ask: Callable[..., httpx.Response], client_b: PruneClient) -> None:
    ask("slow-4000")
    assert is_hit(ask("slow-4000").headers)
    miss, hit = [e.elapsed_ms for e in client_b.history[-2:]]
    assert hit < miss / 2, f"the hit took {hit:.0f} ms and the miss {miss:.0f} ms"


@pytest.mark.ollama
def test_cache_off_never_hits(ask: Callable[..., httpx.Response], mock_calls: Callable[[str], int], run_id: str) -> None:
    ask()  # stored, so a hit would be possible
    before = mock_calls(run_id)
    for _ in range(2):
        assert not is_hit(ask(cache="off").headers)
    assert mock_calls(run_id) == before + 2


@pytest.mark.ollama
@pytest.mark.parametrize("change", [
    {"prompt": "goodbye"},
    {"model": "tokens-12-4"},
    {"temperature": 1},
    {"tools": [GET_WEATHER]},
], ids=lambda change: next(iter(change)))
def test_different_request_is_not_a_hit(ask: Callable[..., httpx.Response], mock_calls: Callable[[str], int], run_id: str, change: dict[str, Any]) -> None:
    assert ask().status_code == 200
    response = ask(**change)
    assert response.status_code == 200
    assert not is_hit(response.headers), f"changing {next(iter(change))} still gave the old answer"
    assert mock_calls(run_id) == 2


@pytest.mark.ollama
@pytest.mark.parametrize("cache", ["normalized", "semantic"])
def test_looser_modes_never_mix_up_numbers(ask: Callable[..., httpx.Response], mock_calls: Callable[[str], int], run_id: str, cache: str) -> None:
    """Prune says near matches must agree on every number."""
    ask(prompt="What is the status of order 481?", cache=cache)
    response = ask(prompt="What is the status of order 482?", cache=cache)
    assert response.status_code == 200
    assert not is_hit(response.headers), "order 482 got the answer for order 481"
    assert mock_calls(run_id) == 2


@pytest.mark.ollama
def test_errors_are_not_cached(ask: Callable[..., httpx.Response], mock_calls: Callable[[str], int], run_id: str) -> None:
    ask("error-503")
    before = mock_calls(run_id)
    assert before >= 1
    try:
        second = ask("error-503")
    except httpx.ReadTimeout:
        pytest.fail("no answer to a repeat of a call that failed")
    assert not is_hit(second.headers)
    assert mock_calls(run_id) > before, "the error was replayed without asking the provider again"


@pytest.fixture
def ask_stream(client_b: PruneClient, run_id: str) -> Callable[..., SSEStreamResult]:
    def send(model: str, **extra: Any) -> SSEStreamResult:
        result = client_b.chat_stream(model, f"hello ({run_id})", path=OLLAMA_PATH, headers={"X-Prune-Cache": "exact"}, **extra)
        time.sleep(SAVE_DELAY)
        return result
    return send


@pytest.mark.ollama
@pytest.mark.parametrize("model, extra", [("mock-ok", {}), ("tool", {"tools": [GET_WEATHER]})], ids=["text", "tool"])
def test_replayed_stream_is_the_same(ask_stream: Callable[..., SSEStreamResult], mock_calls: Callable[[str], int], run_id: str, model: str, extra: dict[str, Any]) -> None:
    """A replay has the same text, tool calls and finish_reason, and its own receipt."""
    first, second = ask_stream(model, **extra), ask_stream(model, **extra)
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.text or first.tool_calls, "the first stream came back empty, so there is nothing to compare a replay with"
    assert is_hit(second.headers)
    assert mock_calls(run_id) == 1
    assert second.saw_done and not second.bad_lines
    assert (second.text, second.tool_calls) == (first.text, first.tool_calls)
    assert second.finish_reasons[-1:] == first.finish_reasons[-1:]
    assert second.receipt, "the replayed stream has no receipt"
    assert second.receipt["cache_hit"] is True


@pytest.mark.ollama
def test_cut_off_stream_is_not_cached(ask_stream: Callable[..., SSEStreamResult], mock_calls: Callable[[str], int], run_id: str) -> None:
    first = ask_stream("drop")
    before = mock_calls(run_id)
    second = ask_stream("drop")
    new_calls = mock_calls(run_id) - before
    assert not is_hit(second.headers) and new_calls, (
        f"half an answer was saved and served again. Second reply: text {second.text!r}, finish_reason {second.finish_reasons}, "
        f"[DONE] {second.saw_done}, new provider calls {new_calls}. First reply: text {first.text!r}, "
        f"finish_reason {first.finish_reasons}, [DONE] {first.saw_done}")


@pytest.mark.gemini
@pytest.mark.costs_money
@pytest.mark.cost(0.0015)
def test_paid_hit_costs_nothing(config: PruneConfig, client_a: PruneClient, public_key_pem: str, run_id: str) -> None:
    def send() -> httpx.Response:
        response = client_a.chat(config.models.gemini, f"Reply with one word. ({run_id})", headers={"X-Prune-Cache": "exact"})
        assert response.status_code == 200
        time.sleep(SAVE_DELAY)
        return response
    first, second = extract_receipt(send().json()), send()
    assert is_hit(second.headers)
    receipt = extract_receipt(second.json())
    assert_usage(second.json().get("usage"))
    assert verify_receipt_offline(receipt, public_key_pem).valid
    assert first["cost_with_prune_usd"] > 0
    assert receipt["cost_with_prune_usd"] == 0
    assert receipt["cost_without_prune_usd"] > 0, "the hit reports no saving"

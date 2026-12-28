"""Each provider works, and a provider's error reaches the caller as it was."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from data.tools import GET_WEATHER, weather_tool
from prune_qa.assertions import (
    assert_error_envelope,
    assert_token_counts,
    assert_usage,
    skip_if_provider_is_busy,
)
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig
from prune_qa.providers import OLLAMA_PATH, all_providers
from prune_qa.receipts import extract_receipt, verify_receipt_offline

NO_FALLBACK = {"X-Prune-Model-Fallback": "off"}


@all_providers()
def test_chat(config: PruneConfig, client_a: PruneClient, public_key_pem: str, run_id: str, provider: str) -> None:
    response = client_a.chat(getattr(config.models, provider), f"Reply with one word. ({run_id})", headers=NO_FALLBACK)
    skip_if_provider_is_busy(response.status_code, response.text)
    assert response.status_code == 200
    assert response.headers.get("x-prune-provider") == provider
    body = response.json()
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert body["choices"][0]["finish_reason"]
    assert_usage(body.get("usage"))
    receipt = extract_receipt(body)
    assert receipt, "no receipt in the response"
    assert verify_receipt_offline(receipt, public_key_pem).valid


@all_providers()
@pytest.mark.parametrize("stream", [False, True], ids=["normal", "stream"])
def test_real_tool_call(config: PruneConfig, client_a: PruneClient, run_id: str, provider: str, stream: bool) -> None:
    """A real model decides for itself, but with this question and one matching tool it should always call it."""
    send = client_a.chat_stream if stream else client_a.chat
    result = send(getattr(config.models, provider), f"Use the tool to get the weather in Paris. ({run_id})", headers=NO_FALLBACK,
                  tools=[GET_WEATHER], max_tokens=512)
    if stream:
        skip_if_provider_is_busy(result.status_code, result.raw_text)
        assert result.status_code == 200
        calls, finish = result.tool_calls, result.finish_reasons[-1]
    else:
        skip_if_provider_is_busy(result.status_code, result.text)
        assert result.status_code == 200
        choice = result.json()["choices"][0]
        calls, finish = [c["function"] for c in choice["message"].get("tool_calls") or []], choice["finish_reason"]
    assert [call["name"] for call in calls] == ["get_weather"], f"no tool call came back, finish_reason {finish!r}"
    assert "Paris" in calls[0]["arguments"]
    assert finish == "tool_calls"


@all_providers("anthropic", "openrouter")
def test_anthropic_style_message(config: PruneConfig, client_a: PruneClient, run_id: str, provider: str) -> None:
    """The spec says /v1/messages answers in Anthropic's format, whichever provider served it."""
    body = {"model": getattr(config.models, provider).removeprefix("openrouter/"), "max_tokens": 512,
            "messages": [{"role": "user", "content": f"Reply with one word. ({run_id})"}]}
    response = client_a.post("/v1/messages", json_body=body)
    skip_if_provider_is_busy(response.status_code, response.text)
    assert response.status_code == 200
    answer = response.json()
    assert answer.get("type") == "message", f"not in Anthropic's format: it has the fields {sorted(answer)}"
    assert "text" in [block["type"] for block in answer["content"]]
    assert answer["stop_reason"]
    assert answer["usage"]["input_tokens"] > 0 and answer["usage"]["output_tokens"] > 0


@all_providers()
def test_unknown_model_gives_the_providers_4xx(config: PruneConfig, client_a: PruneClient, run_id: str, provider: str) -> None:
    prefix = getattr(config.models, provider).rpartition("/")[0]
    # Bare names pick the provider by how they start, so keep that part.
    name = {"openai": "gpt-", "anthropic": "claude-"}.get(provider, "") + "prune-qa-no-such-model"
    model = f"{prefix}/{name}" if prefix else name
    response = client_a.chat(model, f"hello ({run_id})", headers=NO_FALLBACK)
    assert 400 <= response.status_code < 500, f"expected a 4xx, got HTTP {response.status_code}"
    assert_error_envelope(response, response.status_code)
    assert not response.headers.get("x-prune-shield-code"), "Prune blocked the call, so this is not the provider's error"


@pytest.mark.ollama
@pytest.mark.parametrize("status", [400, 404, 429, 500, 503])
def test_provider_status_is_visible(client_b: PruneClient, mock_calls: Callable[[str], int], run_id: str, status: int) -> None:
    response = client_b.chat(f"error-{status}", f"hello ({run_id})", path=OLLAMA_PATH, headers=NO_FALLBACK)
    assert mock_calls(run_id) >= 1, "the call never reached the provider"
    assert_error_envelope(response, status)
    assert not response.headers.get("x-prune-shield-code"), "a provider error is labelled as a Prune block"


@pytest.mark.ollama
def test_provider_works_again_after_an_error(client_b: PruneClient, run_id: str) -> None:
    assert_error_envelope(client_b.chat("error-500", f"hello ({run_id})", path=OLLAMA_PATH, headers=NO_FALLBACK), 500)
    assert client_b.chat("mock-ok", f"hello again ({run_id})", path=OLLAMA_PATH).status_code == 200


@pytest.mark.ollama
@pytest.mark.slow
def test_slow_provider_is_waited_for(client_b: PruneClient, run_id: str) -> None:
    response = client_b.chat("slow-10000", f"hello ({run_id})", path=OLLAMA_PATH)
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "mock reply"


@pytest.mark.ollama
def test_tool_call_comes_through(client_b: PruneClient, mock_calls: Callable[[str], int], run_id: str) -> None:
    response = client_b.chat("tool", f"Weather in Paris? ({run_id})", path=OLLAMA_PATH, tools=[weather_tool(f"tool-{run_id}")])
    assert response.status_code == 200
    choice = response.json()["choices"][0]
    forwarded = mock_calls(f"tool-{run_id}") > 0
    assert choice["message"].get("tool_calls"), (
        f"the provider's tool call is missing. Tools reached the provider: {forwarded}. Got {choice}")
    call = choice["message"]["tool_calls"][0]["function"]
    assert call["name"] == "get_weather"
    assert "Paris" in call["arguments"]


def test_account_without_a_provider_key_gets_a_clear_error(config: PruneConfig, client_b: PruneClient, run_id: str) -> None:
    """Account B has no real keys. A 200 here would mean someone else's key paid for the call."""
    response = client_b.chat(config.models.gemini, f"hello ({run_id})", headers=NO_FALLBACK)
    assert 400 <= response.status_code < 500, f"expected a 4xx, got HTTP {response.status_code}"
    assert_error_envelope(response, response.status_code)


@pytest.mark.ollama
def test_mock_round_trip_has_exact_token_counts(
    client_b: PruneClient, mock_calls: Callable[[str], int], run_id: str
) -> None:
    response = client_b.chat("tokens-100-20", f"hello ({run_id})", path=OLLAMA_PATH)
    assert response.status_code == 200
    assert mock_calls(run_id) == 1
    body = response.json()
    assert_token_counts(body.get("usage"), extract_receipt(body), 100, 20)

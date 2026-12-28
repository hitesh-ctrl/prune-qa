"""Streams are well formed, arrive as they are written, and end with real numbers."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from data.tools import weather_tool
from prune_qa.assertions import assert_token_counts, assert_usage, skip_if_provider_is_busy
from prune_qa.client import PruneClient, SSEStreamResult
from prune_qa.config import PruneConfig
from prune_qa.providers import OLLAMA_PATH, all_providers
from prune_qa.receipts import verify_receipt_offline


def assert_complete(result: SSEStreamResult) -> None:
    assert result.status_code == 200
    assert "text/event-stream" in result.headers["content-type"]
    assert not result.bad_lines, f"lines that are not valid SSE data: {result.bad_lines[:3]}"
    assert not result.cut_off, f"the connection broke: {result.cut_off}"
    assert result.saw_done, "the stream did not end with [DONE]"
    assert result.finish_reasons, "no finish_reason in the stream"


def assert_receipt_matches_usage(result: SSEStreamResult) -> None:
    """The signed token counts are the ones the caller sees."""
    assert result.receipt, "no receipt in the stream"
    billed = (result.receipt.get("upstream_prompt_tokens"), result.receipt.get("completion_tokens"))
    assert billed == (result.usage["prompt_tokens"], result.usage["completion_tokens"])


@all_providers()
def test_stream(config: PruneConfig, client_a: PruneClient, public_key_pem: str, run_id: str, provider: str) -> None:
    result = client_a.chat_stream(getattr(config.models, provider), f"Count from one to five. ({run_id})", max_tokens=512)
    skip_if_provider_is_busy(result.status_code, result.raw_text)
    assert_complete(result)
    assert result.text
    # The official OpenAI SDKs crash on a chunk with no `choices` list.
    assert all(isinstance(chunk.get("choices"), list) for chunk in result.parsed_chunks)
    assert_usage(result.usage)
    assert_receipt_matches_usage(result)
    # Prune can't see that a Gemini key is on Google's free tier, so it should still report the list price.
    if getattr(config.models, provider).endswith(":free"):
        assert result.receipt["cost_with_prune_usd"] == 0, "a free model has a receipt with a cost"
    else:
        assert result.receipt["cost_with_prune_usd"] > 0, "a priced model has a receipt for $0"
    assert verify_receipt_offline(result.receipt, public_key_pem).valid


@all_providers("anthropic", "openrouter")
def test_anthropic_style_stream(config: PruneConfig, client_a: PruneClient, run_id: str, provider: str) -> None:
    """Prune also answers /v1/messages from OpenRouter, so Anthropic's format can be tested for free."""
    model = getattr(config.models, provider).removeprefix("openrouter/")
    body = {"model": model, "max_tokens": 512, "stream": True,
            "messages": [{"role": "user", "content": f"Count from one to five. ({run_id})"}]}
    result = client_a.stream_post("/v1/messages", json_body=body)
    skip_if_provider_is_busy(result.status_code, result.raw_text)
    assert result.status_code == 200
    kind = result.headers["content-type"]
    assert "text/event-stream" in kind, f"asked for a stream, got one {kind} answer: {result.bad_lines[0][:150]}"
    assert not result.bad_lines and not result.cut_off
    events = [chunk.get("type") for chunk in result.parsed_chunks]
    assert events[0] == "message_start"
    assert "content_block_delta" in events
    assert "message_stop" in events, "the stream never said it was finished"
    ends = [chunk for chunk in result.parsed_chunks if chunk.get("type") == "message_delta"]
    assert ends and ends[-1]["delta"]["stop_reason"]
    assert ends[-1]["usage"]["output_tokens"] > 0
    assert result.receipt, "no receipt in the stream"


@pytest.mark.ollama
def test_text_and_token_counts_are_exact(client_b: PruneClient, run_id: str) -> None:
    result = client_b.chat_stream("tokens-100-20", f"hello ({run_id})", path=OLLAMA_PATH)
    assert_complete(result)
    assert result.text == "mock reply"
    assert_token_counts(result.usage, result.receipt, 100, 20)


@pytest.mark.ollama
def test_tool_call_comes_through(client_b: PruneClient, mock_calls: Callable[[str], int], run_id: str) -> None:
    result = client_b.chat_stream("tool", f"Weather in Paris? ({run_id})", path=OLLAMA_PATH, tools=[weather_tool(f"tool-{run_id}")])
    assert_complete(result)
    forwarded = mock_calls(f"tool-{run_id}") > 0
    assert result.tool_calls, (f"the provider's tool call is missing. Tools reached the provider: {forwarded}. "
                               f"Got text {result.text!r} and finish_reason {result.finish_reasons}")
    assert [call["name"] for call in result.tool_calls] == ["get_weather"]
    assert "Paris" in result.tool_calls[0]["arguments"]
    assert result.finish_reasons[-1] == "tool_calls"


@pytest.mark.ollama
def test_text_arrives_before_the_stream_ends(client_b: PruneClient, run_id: str) -> None:
    """The mock pauses 3 seconds between its two words. If Prune collects the answer first, both come at once."""
    result = client_b.chat_stream("trickle-3000", f"hello ({run_id})", path=OLLAMA_PATH)
    assert_complete(result)
    assert result.elapsed_ms - result.first_text_ms > 1500, "the text arrived all at once, so it was not streamed"


@pytest.mark.ollama
@pytest.mark.parametrize("status", [429, 503])
def test_error_before_the_stream_starts_keeps_its_status(client_b: PruneClient, run_id: str, status: int) -> None:
    result = client_b.chat_stream(f"error-{status}", f"hello ({run_id})", path=OLLAMA_PATH,
                                  headers={"X-Prune-Model-Fallback": "off"})
    assert result.status_code == status, f"expected HTTP {status}, got {result.status_code}"


@pytest.mark.ollama
def test_provider_cut_off_is_not_shown_as_a_finished_answer(client_b: PruneClient, run_id: str) -> None:
    result = client_b.chat_stream("drop", f"hello ({run_id})", path=OLLAMA_PATH)
    assert "stop" not in result.finish_reasons, "half an answer is marked as complete"
    assert client_b.chat("mock-ok", f"next call ({run_id})", path=OLLAMA_PATH).status_code == 200


@pytest.mark.ollama
def test_next_call_works_after_the_client_hangs_up(client_b: PruneClient, run_id: str) -> None:
    result = client_b.chat_stream("trickle-3000", f"hello ({run_id})", path=OLLAMA_PATH, max_events=1)
    assert result.status_code == 200 and not result.saw_done
    after = client_b.chat_stream("mock-ok", f"next call ({run_id})", path=OLLAMA_PATH)
    assert_complete(after)
    assert after.text == "mock reply"


def test_bad_stream_request_is_refused(client_b: PruneClient) -> None:
    result = client_b.stream_post("/v1/chat/completions", json_body={"model": "gpt-4o-mini", "stream": True})
    assert result.status_code in (400, 422), f"a request without messages returned HTTP {result.status_code}"
    assert "text/event-stream" not in result.headers.get("content-type", ""), "the error came back as a stream"

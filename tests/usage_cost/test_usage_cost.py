"""Usage, token accounting, cost math tolerance, cached zero-cost, and stream parity tests."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import (
    assert_openai_chat_shape,
    assert_usage_matches_receipt,
    header_ci,
)
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig
from prune_qa.pricing import cost_within_tolerance, count_tokens_tiktoken, expected_cost_usd
from prune_qa.receipts import extract_receipt


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_usage_matches_receipt_and_published_price(
    client_a: PruneClient,
    config: PruneConfig,
) -> None:
    prompt = unique_prompt("Reply with the word OK.")
    resp = client_a.post(
        "/v1/chat/completions",
        headers={"X-Prune-Cache": "off"},
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    body = assert_openai_chat_shape(resp)
    assert_usage_matches_receipt(body)

    usage = body["usage"]
    prompt_tokens = usage["prompt_tokens"]
    completion_tokens = usage["completion_tokens"]

    # Cross-check prompt tokens with tiktoken (provider framing adds ~7-15 overhead tokens)
    local_tokens = count_tokens_tiktoken(prompt, config.models.openai)
    assert prompt_tokens >= local_tokens

    receipt = extract_receipt(body) or {}
    reported_cost = receipt.get("cost_usd", receipt.get("upstream_cost_usd"))
    expected = expected_cost_usd(config.models.openai, prompt_tokens, completion_tokens)
    if isinstance(reported_cost, (int, float)) and expected is not None:
        assert cost_within_tolerance(float(reported_cost), expected), (
            f"Reported cost ${reported_cost:.6f} outside tolerance of expected ${expected:.6f}"
        )


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_cached_response_reports_zero_upstream_cost(
    client_a: PruneClient,
    config: PruneConfig,
) -> None:
    prompt = unique_prompt("Zero cost cache check.")
    payload = {
        "model": config.models.openai,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 8,
    }
    first = client_a.post("/v1/chat/completions", headers={"X-Prune-Cache": "exact"}, json_body=payload)
    assert_openai_chat_shape(first)

    second = client_a.post("/v1/chat/completions", headers={"X-Prune-Cache": "exact"}, json_body=payload)
    body = assert_openai_chat_shape(second)
    assert (header_ci(second.headers, "X-Prune-Cache-Hit") or "").lower() == "true"

    receipt = extract_receipt(body) or {}
    upstream_cost = receipt.get("cost_usd", receipt.get("upstream_cost_usd"))
    if isinstance(upstream_cost, (int, float)):
        assert float(upstream_cost) == 0.0, f"Expected 0 upstream cost on cache hit, got {upstream_cost}"


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.002)
def test_streamed_and_non_streamed_report_same_prompt_usage(
    client_a: PruneClient,
    config: PruneConfig,
) -> None:
    prompt = unique_prompt("Reply with the single letter A.")
    base_payload = {
        "model": config.models.openai,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 4,
    }
    non_stream = client_a.post(
        "/v1/chat/completions",
        headers={"X-Prune-Cache": "off"},
        json_body=base_payload,
    )
    ns_body = assert_openai_chat_shape(non_stream)
    ns_prompt_tokens = ns_body["usage"]["prompt_tokens"]

    stream = client_a.stream_post(
        "/v1/chat/completions",
        headers={"X-Prune-Cache": "off"},
        json_body={
            **base_payload,
            "stream": True,
            "stream_options": {"include_usage": True},
        },
    )
    assert stream.status_code == 200
    usage_chunks = [c["usage"] for c in stream.parsed_chunks if isinstance(c.get("usage"), dict)]
    assert usage_chunks, "No usage chunk found in streamed response"
    assert usage_chunks[-1]["prompt_tokens"] == ns_prompt_tokens

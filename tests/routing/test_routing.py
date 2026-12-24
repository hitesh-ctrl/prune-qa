"""Model routing policy and fallback-control tests."""

from __future__ import annotations

import pytest

from data.prompts import SIMPLE_ROUTABLE_PROMPT
from prune_qa.assertions import assert_openai_chat_shape, header_ci
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.002)
def test_balanced_policy_sets_route_headers(
    client_a: PruneClient,
    nonce: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        headers={
            "X-Prune-Model-Policy": "balanced",
            "X-Prune-Cache": "off",
        },
        json_body={
            "model": "gpt-4o",
            "messages": [{"role": "user", "content": f"{SIMPLE_ROUTABLE_PROMPT} [{nonce}]"}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    assert_openai_chat_shape(resp)
    route_applied = header_ci(resp.headers, "X-Prune-Route-Applied")
    assert route_applied is not None, "Expected X-Prune-Route-Applied header with balanced policy"
    if route_applied.lower() == "true":
        assert header_ci(resp.headers, "X-Prune-Original-Model") is not None
        assert header_ci(resp.headers, "X-Prune-Routed-Model") is not None


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_routing_not_applied_when_off(
    client_a: PruneClient,
    config: PruneConfig,
    nonce: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        headers={
            "X-Prune-Model-Policy": "off",
            "X-Prune-Model-Fallback": "off",
            "X-Prune-Cache": "off",
        },
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": f"{SIMPLE_ROUTABLE_PROMPT} [{nonce}]"}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    assert_openai_chat_shape(resp)
    route_applied = (header_ci(resp.headers, "X-Prune-Route-Applied") or "false").lower()
    assert route_applied != "true", "Routing was applied despite X-Prune-Model-Policy: off"

"""Anthropic /v1/messages shape tests (expected & negative cases)."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_anthropic_message_shape, assert_error_envelope
from prune_qa.client import AuthStyle, PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.costs_money
@pytest.mark.anthropic
@pytest.mark.cost(0.002)
def test_anthropic_messages_non_stream(client_a: PruneClient, config: PruneConfig) -> None:
    resp = client_a.post(
        "/v1/messages",
        auth_style=AuthStyle.X_API_KEY,
        headers={"anthropic-version": "2023-06-01"},
        json_body={
            "model": config.models.anthropic,
            "max_tokens": 16,
            "temperature": 0,
            "messages": [{"role": "user", "content": unique_prompt()}],
        },
    )
    assert_anthropic_message_shape(resp)


@pytest.mark.costs_money
@pytest.mark.anthropic
@pytest.mark.cost(0.002)
def test_anthropic_messages_stream(client_a: PruneClient, config: PruneConfig) -> None:
    stream = client_a.stream_post(
        "/v1/messages",
        headers={
            "x-api-key": config.effective_a_ci_key(),
            "anthropic-version": "2023-06-01",
        },
        json_body={
            "model": config.models.anthropic,
            "max_tokens": 16,
            "temperature": 0,
            "stream": True,
            "messages": [{"role": "user", "content": unique_prompt()}],
        },
    )
    assert stream.status_code == 200
    assert len(stream.events) >= 1


def test_anthropic_bad_json_rejected(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/messages",
        auth_style=AuthStyle.X_API_KEY,
        content="{broken json",
        headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01"},
    )
    assert_error_envelope(resp, (400, 422))


def test_anthropic_missing_messages_rejected(client_a: PruneClient, config: PruneConfig) -> None:
    resp = client_a.post(
        "/v1/messages",
        auth_style=AuthStyle.X_API_KEY,
        headers={"anthropic-version": "2023-06-01"},
        json_body={"model": config.models.anthropic, "max_tokens": 16},
    )
    assert_error_envelope(resp, (400, 422))


def test_anthropic_unknown_model_rejected(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/messages",
        auth_style=AuthStyle.X_API_KEY,
        headers={"anthropic-version": "2023-06-01"},
        json_body={
            "model": "claude-nonexistent-model-qa-999",
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "ping"}],
        },
    )
    assert_error_envelope(resp, (400, 404, 422))


def test_anthropic_wrong_content_type_rejected(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/messages",
        auth_style=AuthStyle.X_API_KEY,
        content="model=claude",
        headers={"Content-Type": "text/plain", "anthropic-version": "2023-06-01"},
    )
    assert_error_envelope(resp, (400, 415, 422))

"""OpenAI /v1/chat/completions shape tests (expected & negative cases)."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_error_envelope, assert_openai_chat_shape
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_openai_chat_non_stream(client_a: PruneClient, config: PruneConfig) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": unique_prompt()}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    assert_openai_chat_shape(resp)


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_openai_chat_stream(client_a: PruneClient, config: PruneConfig) -> None:
    stream = client_a.stream_post(
        "/v1/chat/completions",
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": unique_prompt()}],
            "temperature": 0,
            "max_tokens": 8,
            "stream": True,
            "stream_options": {"include_usage": True},
        },
    )
    assert stream.status_code == 200
    assert len(stream.parsed_chunks) >= 1
    assert stream.saw_done is True


def test_openai_bad_json_rejected(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        content="{not valid json",
        headers={"Content-Type": "application/json"},
    )
    assert_error_envelope(resp, (400, 422))


def test_openai_missing_messages_rejected(client_a: PruneClient, config: PruneConfig) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        json_body={"model": config.models.openai},
    )
    assert_error_envelope(resp, (400, 422))


def test_openai_unknown_model_rejected(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        json_body={
            "model": "definitely-not-a-real-model-qa-404",
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 4,
        },
    )
    assert_error_envelope(resp, (400, 404, 422))


def test_openai_empty_messages_rejected(client_a: PruneClient, config: PruneConfig) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        json_body={"model": config.models.openai, "messages": []},
    )
    assert_error_envelope(resp, (400, 422))


def test_openai_huge_max_tokens_rejected(client_a: PruneClient, config: PruneConfig) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 99_999_999,
        },
    )
    assert_error_envelope(resp, (400, 422))


def test_openai_wrong_content_type_rejected(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        content="model=gpt-4o-mini",
        headers={"Content-Type": "text/plain"},
    )
    assert_error_envelope(resp, (400, 415, 422))

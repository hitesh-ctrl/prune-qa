"""Coverage for remaining OpenAPI proxy, modality, batch, and waste-report operations."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_error_envelope
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.0005)
def test_openai_embeddings_compat(client_a: PruneClient) -> None:
    resp = client_a.post(
        "/v1/embeddings",
        json_body={"model": "text-embedding-3-small", "input": "prune qa embedding check"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body.get("data"), list) and len(body["data"]) >= 1


def test_embeddings_invalid_payload_rejected(client_a: PruneClient) -> None:
    resp = client_a.post("/v1/embeddings", json_body={"model": "text-embedding-3-small"})
    assert_error_envelope(resp, (400, 422))


@pytest.mark.parametrize(
    "path",
    [
        "/v1/proxy/openai/chat/completions",
        "/v1/proxy/anthropic/messages",
        "/v1/proxy/ollama/chat/completions",
        "/v1/proxy/chat/completions",
        "/v1/proxy/openai/embeddings",
        "/v1/proxy/openai/images/generations",
        "/v1/proxy/openai/audio/speech",
        "/v1/proxy/openai/audio/transcriptions",
        "/v1/proxy/openai/videos/generations",
    ],
)
def test_proxy_and_modality_routes_reject_empty_payload_cleanly(
    client_b: PruneClient,
    path: str,
) -> None:
    """Verify every proxy/modality route validates input cleanly without returning 500."""
    resp = client_b.post(path, json_body={})
    assert resp.status_code < 500, f"{path} returned {resp.status_code}: {resp.text[:300]}"
    assert resp.status_code in (400, 401, 403, 404, 415, 422)


def test_waste_report_expected_and_invalid(client_a: PruneClient, config: PruneConfig) -> None:
    ok = client_a.post(
        "/v1/waste-report",
        json_body={
            "model": config.models.openai,
            "messages": [
                {"role": "system", "content": "You are a helpful assistant. " * 20},
                {"role": "user", "content": unique_prompt("waste report check")},
            ],
        },
    )
    assert ok.status_code == 200
    assert isinstance(ok.json(), dict)

    bad = client_a.post(
        "/v1/waste-report",
        content="{bad",
        headers={"Content-Type": "application/json"},
    )
    assert_error_envelope(bad, (400, 422))


def test_batch_poll_unknown_id_returns_404(client_a: PruneClient) -> None:
    resp = client_a.get("/v1/batches/batch_nonexistent_qa_0000")
    assert_error_envelope(resp, (400, 404))

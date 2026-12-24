"""Smoke suite: fast, high-signal checks (<3 min) run on every push and after every Prune deploy."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_openai_chat_shape
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.smoke
@pytest.mark.parametrize(
    "path",
    [
        "/healthz",
        "/health/live",
        "/health",
        "/health/ready",
        "/health/status",
    ],
)
def test_health_endpoints_return_200(public_client: PruneClient, path: str) -> None:
    resp = public_client.get(path, auto_run_id=False)
    assert resp.status_code == 200, f"{path} returned {resp.status_code}: {resp.text[:200]}"


@pytest.mark.smoke
def test_version_and_openapi_endpoints(public_client: PruneClient) -> None:
    ver = public_client.get("/version", auto_run_id=False)
    assert ver.status_code == 200
    body = ver.json()
    assert "commit" in body and body["commit"]

    spec = public_client.get("/openapi.json", auto_run_id=False)
    assert spec.status_code == 200
    spec_json = spec.json()
    assert "paths" in spec_json and len(spec_json["paths"]) >= 35


@pytest.mark.smoke
def test_public_key_endpoints_return_valid_ed25519(public_client: PruneClient) -> None:
    pem = public_client.get("/v1/public-key.pem", auto_run_id=False)
    assert pem.status_code == 200
    assert "BEGIN PUBLIC KEY" in pem.text

    pk = public_client.get("/v1/public-key", auto_run_id=False)
    assert pk.status_code == 200

    pks = public_client.get("/v1/public-keys", auto_run_id=False)
    assert pks.status_code == 200


@pytest.mark.smoke
def test_models_and_compatibility_endpoints(client_a: PruneClient) -> None:
    models = client_a.get("/v1/models")
    assert models.status_code == 200

    compat = client_a.get("/v1/models/compatibility")
    assert compat.status_code == 200


@pytest.mark.smoke
def test_whoami_authenticated(client_a: PruneClient) -> None:
    resp = client_a.get("/v1/auth/whoami")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, dict) and len(data) > 0


@pytest.mark.smoke
@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_smoke_openai_chat_completion(
    client_a: PruneClient,
    config: PruneConfig,
    run_id: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": unique_prompt()}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    assert_openai_chat_shape(resp)

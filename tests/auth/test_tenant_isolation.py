"""Tenant isolation tests between Account A and Account B.

Any cross-account read or cache hit is a critical security bug.
"""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_error_envelope, header_ci
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


def test_account_a_cannot_see_account_b_keys(
    client_a_admin: PruneClient,
    client_b_admin: PruneClient,
) -> None:
    keys_a = client_a_admin.get("/v1/keys")
    keys_b = client_b_admin.get("/v1/keys")
    assert keys_a.status_code == 200
    assert keys_b.status_code == 200

    def _extract_ids(payload: object) -> set[str]:
        items = payload if isinstance(payload, list) else (
            payload.get("keys", payload.get("items", [])) if isinstance(payload, dict) else []
        )
        return {str(k.get("id") or k.get("key_id")) for k in items if isinstance(k, dict)}

    ids_a = _extract_ids(keys_a.json())
    ids_b = _extract_ids(keys_b.json())
    assert ids_a.isdisjoint(ids_b), f"CRITICAL: Account A and B share key IDs: {ids_a & ids_b}"

    # Account A attempting to revoke a key belonging to B must fail
    if ids_b:
        victim_id = next(iter(ids_b))
        resp = client_a_admin.delete(f"/v1/keys/{victim_id}")
        assert_error_envelope(resp, (403, 404))


def test_account_a_cannot_read_account_b_run_receipt(
    client_a: PruneClient,
    client_b: PruneClient,
    config: PruneConfig,
    run_id: str,
) -> None:
    # Trigger a run under Account B (even a mock/failed call creates or scopes the run_id)
    b_run_id = f"b-iso-{run_id}"
    client_b.post(
        "/v1/chat/completions",
        run_id=b_run_id,
        json_body={
            "model": config.models.ollama,
            "messages": [{"role": "user", "content": unique_prompt("isolation")}],
            "max_tokens": 4,
        },
    )
    resp = client_a.get(f"/v1/runs/{b_run_id}/receipt")
    assert resp.status_code in (403, 404), (
        f"CRITICAL: Account A read Account B run receipt ({resp.status_code}): {resp.text[:300]}"
    )


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.002)
def test_no_cross_account_cache_hit(
    client_a: PruneClient,
    client_b: PruneClient,
    config: PruneConfig,
) -> None:
    prompt = unique_prompt("cross-tenant cache isolation check")
    payload = {
        "model": config.models.openai,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 8,
    }
    resp_a = client_a.post(
        "/v1/chat/completions",
        headers={"X-Prune-Cache": "exact"},
        json_body=payload,
    )
    assert resp_a.status_code == 200

    # Account B has no OpenAI provider key; if it ever gets a 200 cache hit from A, that is a critical leak!
    resp_b = client_b.post(
        "/v1/chat/completions",
        headers={"X-Prune-Cache": "exact"},
        json_body=payload,
    )
    hit_b = (header_ci(resp_b.headers, "X-Prune-Cache-Hit") or "").lower()
    assert hit_b != "true", "CRITICAL: Account B received a cache hit from Account A's prompt!"
    assert resp_b.status_code != 200 or hit_b != "true"

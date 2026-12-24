"""Signed receipt verification (online /v1/receipts/verify, /v1/verify, offline Ed25519, tampering)."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_openai_chat_shape
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig
from prune_qa.receipts import extract_receipt, tamper_receipt, verify_receipt_offline


@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.001)
def test_receipt_online_and_offline_verification_and_tamper_detection(
    client_a: PruneClient,
    public_client: PruneClient,
    public_key_pem: str,
    config: PruneConfig,
    run_id: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        headers={"X-Prune-Cache": "off"},
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": unique_prompt("Receipt test.")}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    body = assert_openai_chat_shape(resp)
    receipt = extract_receipt(body)
    assert receipt is not None, f"No receipt found in response: {body!r}"

    # 1. Online verification via /v1/receipts/verify and /v1/verify
    for verify_path in ("/v1/receipts/verify", "/v1/verify"):
        v_resp = public_client.post(verify_path, json_body={"receipt": receipt})
        assert v_resp.status_code == 200, (
            f"{verify_path} rejected real receipt ({v_resp.status_code}): {v_resp.text[:300]}"
        )
        v_json = v_resp.json()
        assert v_json.get("valid") is True or v_json.get("verified") is True, (
            f"Expected valid=True from {verify_path}, got {v_json!r}"
        )

    # 2. Offline Ed25519 verification using /v1/public-key.pem (when receipt is signed)
    if any(k in receipt for k in ("signature", "ed25519_signature", "sig")):
        offline = verify_receipt_offline(receipt, public_key_pem)
        assert offline.valid is True, f"Offline Ed25519 check failed: {offline.reason}"

    # 3. One changed field must make verification fail
    tampered = tamper_receipt(receipt)
    t_resp = public_client.post("/v1/receipts/verify", json_body={"receipt": tampered})
    if t_resp.status_code == 200:
        t_json = t_resp.json()
        assert t_json.get("valid") is False or t_json.get("verified") is False, (
            f"Tampered receipt unexpectedly verified as valid: {t_json!r}"
        )
    else:
        assert t_resp.status_code in (400, 422)

    if any(k in tampered for k in ("signature", "ed25519_signature", "sig")):
        offline_bad = verify_receipt_offline(tampered, public_key_pem)
        assert offline_bad.valid is False

    # 4. Run receipt endpoint
    run_rec = client_a.get(f"/v1/runs/{run_id}/receipt")
    assert run_rec.status_code in (200, 404)


def test_receipt_verify_rejects_malformed_payload(public_client: PruneClient) -> None:
    resp = public_client.post("/v1/receipts/verify", json_body={"receipt": {"invalid": True}})
    if resp.status_code == 200:
        data = resp.json()
        assert data.get("valid") is False or data.get("verified") is False
    else:
        assert resp.status_code in (400, 422)

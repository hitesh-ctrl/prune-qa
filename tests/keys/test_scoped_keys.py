"""Scoped key lifecycle, model/IP restrictions, and privilege-escalation rejection."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_error_envelope
from prune_qa.client import AuthStyle, PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.destructive
def test_unrestricted_key_can_mint_list_and_revoke(
    client_a_admin: PruneClient,
    mint_temp_key,
) -> None:
    minted = mint_temp_key(
        allowed_models=["gpt-4o-mini"],
        daily_spend_limit_usd=1.0,
        rate_limit_per_minute=20,
    )
    key_id = str(minted.get("id") or minted.get("key_id"))
    assert key_id

    listed = client_a_admin.get("/v1/keys")
    assert listed.status_code == 200
    assert key_id in listed.text

    revoked = client_a_admin.delete(f"/v1/keys/{key_id}")
    assert revoked.status_code in (200, 204)


@pytest.mark.destructive
def test_scoped_key_model_not_allowed(
    public_client: PruneClient,
    mint_temp_key,
) -> None:
    minted = mint_temp_key(allowed_models=["gpt-4o-mini"])
    raw_key = minted.get("api_key") or minted.get("key")
    assert raw_key

    resp = public_client.post(
        "/v1/chat/completions",
        api_key=raw_key,
        auth_style=AuthStyle.BEARER,
        json_body={
            "model": "gpt-4o",
            "messages": [{"role": "user", "content": unique_prompt()}],
            "max_tokens": 4,
        },
    )
    assert_error_envelope(resp, 403, expected_code="model_not_allowed", secret_to_check=raw_key)


@pytest.mark.destructive
def test_scoped_key_wrong_ip_rejected(
    public_client: PruneClient,
    mint_temp_key,
) -> None:
    # TEST-NET-1 (RFC 5737) will never match the runner's public egress IP
    minted = mint_temp_key(allowed_ips=["192.0.2.1/32"])
    raw_key = minted.get("api_key") or minted.get("key")
    assert raw_key

    resp = public_client.post(
        "/v1/chat/completions",
        api_key=raw_key,
        auth_style=AuthStyle.BEARER,
        json_body={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": unique_prompt()}],
            "max_tokens": 4,
        },
    )
    assert_error_envelope(resp, 403, expected_code="ip_not_allowed", secret_to_check=raw_key)


@pytest.mark.destructive
def test_scoped_key_cannot_mint_keys_or_modify_vault(
    public_client: PruneClient,
    mint_temp_key,
) -> None:
    minted = mint_temp_key(rate_limit_per_minute=10)
    raw_key = minted.get("api_key") or minted.get("key")
    assert raw_key

    # Attempting to mint another key
    mint_attempt = public_client.post(
        "/v1/keys",
        api_key=raw_key,
        auth_style=AuthStyle.BEARER,
        json_body={"expires_in_days": 1},
    )
    assert_error_envelope(
        mint_attempt, 403, expected_code="scoped_key_forbidden", secret_to_check=raw_key
    )

    # Attempting to touch the Vault
    vault_attempt = public_client.put(
        "/v1/auth/provider-keys",
        api_key=raw_key,
        auth_style=AuthStyle.BEARER,
        json_body={"provider": "openai", "api_key": "sk-dummy-not-allowed"},
    )
    assert_error_envelope(
        vault_attempt, 403, expected_code="scoped_key_forbidden", secret_to_check=raw_key
    )


def test_ci_key_cannot_revoke_keys(
    client_a: PruneClient,
    config: PruneConfig,
) -> None:
    if not config.account_a_ci_key:
        pytest.skip("Requires a dedicated scoped PRUNE_ACCOUNT_A_CI_KEY")
    resp = client_a.delete("/v1/keys/nonexistent-key-id")
    assert_error_envelope(resp, 403, expected_code="scoped_key_forbidden")

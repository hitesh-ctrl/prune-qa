"""Provider key Vault operations (/v1/auth/provider-keys/*)."""

from __future__ import annotations

import pytest

from prune_qa.assertions import assert_error_envelope
from prune_qa.client import PruneClient


def test_list_provider_key_statuses(client_a_admin: PruneClient) -> None:
    resp = client_a_admin.get("/v1/auth/provider-keys")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, (dict, list))


def test_get_single_provider_status_and_unknown_provider(client_a_admin: PruneClient) -> None:
    ok = client_a_admin.get("/v1/auth/provider-keys/openai")
    assert ok.status_code in (200, 404)

    bad = client_a_admin.get("/v1/auth/provider-keys/nonexistent_provider_xyz")
    assert_error_envelope(bad, (400, 404, 422))


@pytest.mark.destructive
def test_vault_upsert_verify_rotate_delete_on_account_b(client_b_admin: PruneClient) -> None:
    """Exercise Vault CRUD on Account B using a fake provider key (never touches Account A)."""
    provider = "openrouter"
    try:
        up = client_b_admin.put(
            "/v1/auth/provider-keys",
            json_body={"provider": provider, "api_key": "sk-or-v1-dummy-qa-test-key-0001"},
        )
        assert up.status_code in (200, 201)

        status = client_b_admin.get(f"/v1/auth/provider-keys/{provider}")
        assert status.status_code == 200

        # Verify against upstream should fail cleanly (not 500) since key is dummy
        ver = client_b_admin.post(f"/v1/auth/provider-keys/{provider}/verify")
        assert ver.status_code < 500

        rot = client_b_admin.post(
            f"/v1/auth/provider-keys/{provider}/rotate",
            json_body={"provider": provider, "api_key": "sk-or-v1-dummy-qa-test-key-0002"},
        )
        assert rot.status_code in (200, 201)
    finally:
        client_b_admin.delete(f"/v1/auth/provider-keys/{provider}")

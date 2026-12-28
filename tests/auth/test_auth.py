"""Authentication tests: 3 auth styles + invalid/missing/revoked keys + non-echoing."""

from __future__ import annotations

import pytest

from prune_qa.assertions import assert_error_envelope
from prune_qa.client import AuthStyle, PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.parametrize(
    "auth_style",
    [AuthStyle.BEARER, AuthStyle.X_PRUNE_KEY, AuthStyle.X_API_KEY],
)
def test_all_three_auth_styles_work(
    client_a: PruneClient,
    config: PruneConfig,
    auth_style: AuthStyle,
) -> None:
    resp = client_a.get(
        "/v1/auth/whoami",
        api_key=config.effective_a_ci_key(),
        auth_style=auth_style,
    )
    assert resp.status_code == 200, (
        f"Auth style {auth_style} failed: {resp.status_code} {resp.text[:200]}"
    )


def test_missing_key_rejected(public_client: PruneClient) -> None:
    resp = public_client.get("/v1/auth/whoami", auth_style=AuthStyle.NONE)
    assert_error_envelope(resp, (401, 403))


@pytest.mark.parametrize(
    "bad_key",
    [
        "not-a-prune-key",
        "prune_invalid_00000000000000000000",
        "prune_",  # the prefix with nothing after it. Only spaces is not a valid header, so it can't be sent
    ],
)
def test_malformed_or_unknown_key_rejected_and_not_echoed(
    public_client: PruneClient,
    bad_key: str,
) -> None:
    resp = public_client.get(
        "/v1/auth/whoami",
        api_key=bad_key,
        auth_style=AuthStyle.BEARER,
    )
    assert_error_envelope(resp, (401, 403), secret_to_check=bad_key if len(bad_key) > 6 else None)


@pytest.mark.destructive
def test_revoked_key_rejected(
    client_a_admin: PruneClient,
    public_client: PruneClient,
    mint_temp_key,
) -> None:
    minted = mint_temp_key(rate_limit_per_minute=10)
    raw_key = minted.get("api_key") or minted.get("key")
    key_id = minted.get("id") or minted.get("key_id")
    assert raw_key and key_id, f"Unexpected mint response: {minted!r}"

    # Works before revocation
    ok = public_client.get("/v1/auth/whoami", api_key=raw_key, auth_style=AuthStyle.BEARER)
    assert ok.status_code == 200

    # Revoke
    rev = client_a_admin.delete(f"/v1/keys/{key_id}")
    assert rev.status_code in (200, 204)

    # Rejected after revocation and never echoed
    after = public_client.get("/v1/auth/whoami", api_key=raw_key, auth_style=AuthStyle.BEARER)
    assert_error_envelope(after, (401, 403), secret_to_check=raw_key)

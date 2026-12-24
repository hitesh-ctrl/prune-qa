"""Operator-only endpoints must reject normal customer and unauthenticated callers."""

from __future__ import annotations

import pytest

from prune_qa.assertions import assert_error_envelope
from prune_qa.client import AuthStyle, PruneClient


@pytest.mark.smoke
def test_operator_create_api_key_rejects_customer(client_a_admin: PruneClient) -> None:
    resp = client_a_admin.post(
        "/v1/auth/keys",
        headers={"X-Admin-Secret": "not-a-valid-admin-secret"},
        json_body={"email": "qa-unauth@example.com", "label": "should-fail"},
    )
    assert_error_envelope(resp, (401, 403))


@pytest.mark.smoke
def test_operator_create_api_key_rejects_unauthenticated(public_client: PruneClient) -> None:
    resp = public_client.post(
        "/v1/auth/keys",
        auth_style=AuthStyle.NONE,
        json_body={"email": "qa-unauth@example.com"},
    )
    assert_error_envelope(resp, (401, 403))


@pytest.mark.smoke
def test_batch_webhook_rejects_unsigned_caller(public_client: PruneClient) -> None:
    resp = public_client.post(
        "/v1/batches/webhook",
        auth_style=AuthStyle.NONE,
        json_body={"id": "batch_fake_123", "status": "completed"},
    )
    assert_error_envelope(resp, (400, 401, 403))

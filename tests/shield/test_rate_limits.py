"""Per-key rate limit enforcement, isolation across keys, and window reset."""

from __future__ import annotations

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_error_envelope, header_ci
from prune_qa.client import AuthStyle, PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.destructive
@pytest.mark.slow
def test_key_rate_limit_returns_429_without_affecting_other_keys(
    public_client: PruneClient,
    client_a: PruneClient,
    config: PruneConfig,
    mint_temp_key,
) -> None:
    """Mint a key with rate_limit_per_minute=2, trigger 429, and verify client_a is unaffected."""
    minted = mint_temp_key(rate_limit_per_minute=2)
    raw_key = minted.get("api_key") or minted.get("key")
    assert raw_key

    saw_429 = False
    for i in range(5):
        resp = public_client.post(
            "/v1/chat/completions",
            api_key=raw_key,
            auth_style=AuthStyle.BEARER,
            headers={"X-Prune-Run-Budget-Usd": "0"},
            json_body={
                "model": config.models.openai,
                "messages": [{"role": "user", "content": unique_prompt(f"rl-{i}")}],
                "max_tokens": 4,
            },
            skip_throttle=True,
        )
        if resp.status_code == 429 and (
            (header_ci(resp.headers, "X-Prune-Shield-Code") or "").lower() == "rate_limit"
            or "rate_limit" in resp.text.lower()
        ):
            assert_error_envelope(resp, 429, expected_code="rate_limit", secret_to_check=raw_key)
            saw_429 = True
            break

    assert saw_429, "Expected 429 with X-Prune-Shield-Code: rate_limit after exceeding key RPM=2"

    # Another key on the same account must remain unaffected
    healthy = client_a.get("/v1/auth/whoami")
    assert healthy.status_code == 200

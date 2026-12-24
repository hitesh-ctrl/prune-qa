"""Spend cap enforcement: X-Prune-Run-Budget-Usd: 0, tiny daily limit, and concurrency cap."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from data.prompts import unique_prompt
from prune_qa.assertions import assert_error_envelope, header_ci
from prune_qa.client import AuthStyle, PruneClient
from prune_qa.config import PruneConfig


def test_zero_run_budget_hard_stops_before_provider(
    client_a: PruneClient,
    config: PruneConfig,
    run_id: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        headers={
            "X-Prune-Run-Budget-Usd": "0",
            "X-Prune-Cache": "off",
        },
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": unique_prompt()}],
            "max_tokens": 8,
        },
    )
    assert_error_envelope(resp, (402, 403, 429))
    assert header_ci(resp.headers, "X-Prune-Shield-Code") is not None


@pytest.mark.destructive
@pytest.mark.costs_money
@pytest.mark.openai
@pytest.mark.cost(0.003)
def test_tiny_daily_spend_limit_enforced_under_concurrency(
    public_client: PruneClient,
    config: PruneConfig,
    mint_temp_key,
) -> None:
    """Mint a key with a tiny daily cap and send 4 concurrent requests (concurrency <= 5)."""
    minted = mint_temp_key(daily_spend_limit_usd=0.00001, rate_limit_per_minute=20)
    raw_key = minted.get("api_key") or minted.get("key")
    assert raw_key

    def _call(idx: int) -> tuple[int, str | None]:
        r = public_client.post(
            "/v1/chat/completions",
            api_key=raw_key,
            auth_style=AuthStyle.BEARER,
            headers={"X-Prune-Cache": "off"},
            json_body={
                "model": config.models.openai,
                "messages": [{"role": "user", "content": unique_prompt(f"cap-{idx}")}],
                "max_tokens": 8,
            },
        )
        return r.status_code, header_ci(r.headers, "X-Prune-Shield-Code")

    # Concurrency strictly capped at 4 (project rule: never exceed 5)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_call, range(4)))

    blocked = [(s, code) for s, code in results if s in (402, 403, 429)]
    assert len(blocked) >= 1, f"Expected spend_cap block under tiny daily limit, got {results!r}"

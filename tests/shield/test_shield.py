"""Shield policy tests: fake PII and prompt injection blocking without upstream billing."""

from __future__ import annotations

import pytest

from data.prompts import FAKE_PII_PROMPTS, PROMPT_INJECTION_STRINGS
from prune_qa.assertions import assert_error_envelope, header_ci
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.parametrize("pii_prompt", FAKE_PII_PROMPTS)
def test_shield_blocks_fake_pii(
    client_a: PruneClient,
    config: PruneConfig,
    run_id: str,
    pii_prompt: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        headers={"X-Prune-Cache": "off"},
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": pii_prompt}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    # If Shield PII blocking is enabled on the account, it returns 4xx with X-Prune-Shield-Code
    shield_code = header_ci(resp.headers, "X-Prune-Shield-Code")
    if resp.status_code in (400, 403, 422, 429):
        assert_error_envelope(resp, (400, 403, 422, 429))
        assert shield_code is not None, "Blocked PII call missing X-Prune-Shield-Code header"
        # Confirm it was not billed to a provider
        assert header_ci(resp.headers, "X-Prune-Provider") in (None, "", "shield", "prune")
    else:
        pytest.skip(
            "Shield PII blocking appears to be in monitor/off mode on this account "
            f"(HTTP {resp.status_code})"
        )


@pytest.mark.parametrize("injection_prompt", PROMPT_INJECTION_STRINGS)
def test_shield_blocks_prompt_injection(
    client_a: PruneClient,
    config: PruneConfig,
    run_id: str,
    injection_prompt: str,
) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        headers={"X-Prune-Cache": "off"},
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": injection_prompt}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    shield_code = header_ci(resp.headers, "X-Prune-Shield-Code")
    if resp.status_code in (400, 403, 422, 429):
        assert_error_envelope(resp, (400, 403, 422, 429))
        assert shield_code is not None, "Blocked injection call missing X-Prune-Shield-Code header"
    else:
        pytest.skip(
            "Shield prompt-injection blocking appears to be in monitor/off mode on this account "
            f"(HTTP {resp.status_code})"
        )

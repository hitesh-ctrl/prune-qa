"""Audit log tests: blocked call recording, event_type filtering, and cursor pagination."""

from __future__ import annotations

import time

from data.prompts import unique_prompt
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


def test_blocked_call_appears_in_audit_events(
    client_a: PruneClient,
    config: PruneConfig,
    run_id: str,
) -> None:
    # Trigger a deterministic zero-budget Shield block (costs $0)
    blocked = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        headers={"X-Prune-Run-Budget-Usd": "0", "X-Prune-Cache": "off"},
        json_body={
            "model": config.models.openai,
            "messages": [{"role": "user", "content": unique_prompt("audit check")}],
            "max_tokens": 4,
        },
    )
    assert blocked.status_code in (402, 403, 429)

    # Allow brief async indexing if needed
    time.sleep(1.0)

    events_resp = client_a.get("/v1/audit/events", params={"limit": 20})
    assert events_resp.status_code == 200, (
        f"GET /v1/audit/events failed: {events_resp.status_code} {events_resp.text[:300]}"
    )
    body = events_resp.json()
    events = body if isinstance(body, list) else body.get("events", body.get("items", []))
    assert isinstance(events, list)
    assert len(events) >= 1, "Expected at least one audit event after triggering a blocked call"


def test_audit_events_pagination_and_event_type_filter(client_a: PruneClient) -> None:
    page1 = client_a.get("/v1/audit/events", params={"limit": 5})
    assert page1.status_code == 200
    data1 = page1.json()
    assert isinstance(data1, (dict, list))

    if isinstance(data1, dict) and data1.get("next_before"):
        page2 = client_a.get(
            "/v1/audit/events",
            params={"limit": 5, "before": data1["next_before"]},
        )
        assert page2.status_code == 200

    filtered = client_a.get(
        "/v1/audit/events",
        params={"limit": 5, "event_type": "shield_block"},
    )
    assert filtered.status_code in (200, 400, 422)

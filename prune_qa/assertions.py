"""Reusable structural assertions for Prune gateway responses."""

from __future__ import annotations

from typing import Any

import httpx
import pytest


def header_ci(headers: httpx.Headers | dict[str, str], name: str) -> str | None:
    """Case-insensitive header lookup."""
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


def assert_secret_not_echoed(response: httpx.Response, secret: str) -> None:
    """Assert that a secret key never appears in the response body or headers."""
    if not secret:
        return
    assert secret not in response.text, "Secret key was echoed in response body!"
    for k, v in response.headers.items():
        assert secret not in v, f"Secret key was echoed in response header {k}!"


def assert_error_envelope(
    response: httpx.Response,
    expected_statuses: int | tuple[int, ...],
    *,
    expected_code: str | None = None,
    secret_to_check: str | None = None,
) -> dict[str, Any]:
    """Verify HTTP error status and structured JSON error envelope (OpenAI or FastAPI style)."""
    allowed = (expected_statuses,) if isinstance(expected_statuses, int) else expected_statuses
    assert response.status_code in allowed, (
        f"Expected status in {allowed}, got {response.status_code}: {response.text[:400]}"
    )
    if secret_to_check:
        assert_secret_not_echoed(response, secret_to_check)

    data = response.json()
    assert isinstance(data, dict), f"Error body is not a JSON object: {data!r}"
    has_envelope = any(k in data for k in ("error", "detail", "message", "code"))
    assert has_envelope, f"Error response missing standard envelope keys: {data!r}"

    if expected_code:
        serialized = str(data).lower()
        shield_hdr = (header_ci(response.headers, "X-Prune-Shield-Code") or "").lower()
        assert expected_code.lower() in serialized or expected_code.lower() == shield_hdr, (
            f"Expected error code {expected_code!r} in body or X-Prune-Shield-Code, "
            f"got header={shield_hdr!r} body={data!r}"
        )
    return data


def assert_openai_chat_shape(response: httpx.Response) -> dict[str, Any]:
    """Assert structural validity of a non-streaming OpenAI chat completion via Prune."""
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.text[:400]}"
    body = response.json()
    assert isinstance(body, dict)
    assert isinstance(body.get("choices"), list) and len(body["choices"]) >= 1, (
        f"Missing choices in OpenAI response: {body!r}"
    )
    first = body["choices"][0]
    assert isinstance(first.get("message"), dict), f"Missing message in choice[0]: {first!r}"
    assert "content" in first["message"], f"Missing content in message: {first!r}"

    usage = body.get("usage")
    assert isinstance(usage, dict), f"Missing usage object: {body!r}"
    assert isinstance(usage.get("prompt_tokens"), int) and usage["prompt_tokens"] >= 0
    assert isinstance(usage.get("completion_tokens"), int) and usage["completion_tokens"] >= 0

    assert header_ci(response.headers, "X-Prune-Provider") is not None, (
        "Missing X-Prune-Provider response header"
    )
    assert isinstance(body.get("prune_metadata"), dict), (
        f"Missing prune_metadata in response body: {list(body.keys())}"
    )
    return body


def assert_anthropic_message_shape(response: httpx.Response) -> dict[str, Any]:
    """Assert structural validity of a non-streaming Anthropic /v1/messages response via Prune."""
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.text[:400]}"
    body = response.json()
    assert isinstance(body, dict)
    assert body.get("type") == "message" or isinstance(body.get("content"), list), (
        f"Unexpected Anthropic response shape: {body!r}"
    )
    assert isinstance(body.get("content"), list) and len(body["content"]) >= 1
    usage = body.get("usage")
    assert isinstance(usage, dict), f"Missing usage in Anthropic response: {body!r}"
    assert isinstance(usage.get("input_tokens"), int) and usage["input_tokens"] >= 0
    assert isinstance(usage.get("output_tokens"), int) and usage["output_tokens"] >= 0
    return body


def assert_usage_matches_receipt(body: dict[str, Any]) -> None:
    """Assert token counts in provider ``usage`` match Prune's ``prune_metadata`` receipt."""
    usage = body.get("usage") or {}
    meta = body.get("prune_metadata") or {}
    receipt = meta.get("receipt") if isinstance(meta.get("receipt"), dict) else meta

    prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    if prompt_tokens is None or completion_tokens is None:
        return

    r_in = receipt.get("input_tokens", receipt.get("prompt_tokens"))
    r_out = receipt.get("output_tokens", receipt.get("completion_tokens"))
    if isinstance(r_in, int):
        assert r_in == prompt_tokens, f"Input token mismatch: usage={prompt_tokens} receipt={r_in}"
    if isinstance(r_out, int):
        assert r_out == completion_tokens, (
            f"Output token mismatch: usage={completion_tokens} receipt={r_out}"
        )


def assert_usage(usage: dict[str, Any] | None) -> None:
    """Assert that a usage block is there and both counts are above zero."""
    assert usage, "no usage block in the response"
    assert usage["prompt_tokens"] > 0, f"prompt_tokens is {usage['prompt_tokens']}"
    assert usage["completion_tokens"] > 0, f"completion_tokens is {usage['completion_tokens']}"


def assert_token_counts(usage: dict[str, Any] | None, receipt: dict[str, Any] | None, prompt: int, completion: int) -> None:
    """For the mock on the Ollama route: usage and receipt both show what the provider reported, and the cost is $0,
    because people run Ollama on their own machines. Names everything that is wrong at once."""
    problems = []
    if not usage:
        problems.append("the response has no `usage` block")
    elif (seen := (usage.get("prompt_tokens"), usage.get("completion_tokens"))) != (prompt, completion):
        problems.append(f"`usage` says {seen}")
    if not receipt:
        problems.append("there is no receipt")
    elif (seen := (receipt.get("upstream_prompt_tokens"), receipt.get("completion_tokens"))) != (prompt, completion):
        problems.append(f"the receipt says {seen}")
    if receipt:
        costs = {name: receipt.get(name) for name in ("cost_with_prune_usd", "cost_without_prune_usd")}
        if any(cost != 0 for cost in costs.values()):
            problems.append(f"an Ollama call should cost $0, but the receipt says {costs}")
    assert not problems, f"the provider reported {(prompt, completion)} tokens (input, output), but " + "; ".join(problems)


def skip_if_provider_is_busy(status: int, body: str) -> None:
    """Free models share a limit between all their users. When the provider itself says 429, there is nothing to test."""
    if status == 429 and '"upstream_status":429' in body.replace(" ", ""):
        pytest.skip("the provider is busy (429 from the provider, passed on by Prune). Try again later")

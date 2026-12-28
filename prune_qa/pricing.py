"""Published per-model pricing table, cost math, tolerance checks, and tiktoken helpers."""

from __future__ import annotations

from dataclasses import dataclass

import tiktoken


@dataclass(frozen=True)
class ModelPrice:
    """Published USD price per 1,000,000 tokens."""

    input_per_1m: float
    output_per_1m: float


# Published provider list prices (USD per 1M tokens).
# Update when providers change published pricing; tolerance absorbs minor rounding.
PUBLISHED_PRICES: dict[str, ModelPrice] = {
    # OpenAI
    "gpt-4o-mini": ModelPrice(input_per_1m=0.15, output_per_1m=0.60),
    "gpt-4o": ModelPrice(input_per_1m=2.50, output_per_1m=10.00),
    "gpt-4.1-mini": ModelPrice(input_per_1m=0.40, output_per_1m=1.60),
    "gpt-4.1-nano": ModelPrice(input_per_1m=0.10, output_per_1m=0.40),
    "text-embedding-3-small": ModelPrice(input_per_1m=0.02, output_per_1m=0.00),
    # Anthropic
    "claude-3-5-haiku-latest": ModelPrice(input_per_1m=0.80, output_per_1m=4.00),
    "claude-3-5-haiku-20241022": ModelPrice(input_per_1m=0.80, output_per_1m=4.00),
    "claude-haiku-4-5-20251001": ModelPrice(input_per_1m=1.00, output_per_1m=5.00),
    "claude-3-haiku-20240307": ModelPrice(input_per_1m=0.25, output_per_1m=1.25),
    "claude-sonnet-4-20250514": ModelPrice(input_per_1m=3.00, output_per_1m=15.00),
    # Google Gemini
    "gemini/gemini-3.5-flash-lite": ModelPrice(input_per_1m=0.30, output_per_1m=2.50),
    "gemini-2.0-flash-lite": ModelPrice(input_per_1m=0.075, output_per_1m=0.30),
    "gemini-2.0-flash": ModelPrice(input_per_1m=0.10, output_per_1m=0.40),
    "gemini-2.5-flash": ModelPrice(input_per_1m=0.15, output_per_1m=0.60),
    # OpenRouter aliases
    "openai/gpt-4o-mini": ModelPrice(input_per_1m=0.15, output_per_1m=0.60),
    # Local / Mock Ollama
    "mock-ok": ModelPrice(input_per_1m=0.0, output_per_1m=0.0),
}


def lookup_price(model: str) -> ModelPrice | None:
    """Look up published pricing by exact model name or normalized suffix."""
    if model in PUBLISHED_PRICES:
        return PUBLISHED_PRICES[model]
    # Strip date suffixes like gpt-4o-mini-2024-07-18
    for known, price in PUBLISHED_PRICES.items():
        if model.startswith(known):
            return price
    return None


def expected_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Calculate expected upstream USD cost from token counts and published prices."""
    price = lookup_price(model)
    if price is None:
        return None
    return (input_tokens * price.input_per_1m + output_tokens * price.output_per_1m) / 1_000_000.0


def cost_within_tolerance(
    reported_usd: float,
    expected_usd: float,
    *,
    relative_tol: float = 0.15,
    absolute_tol: float = 0.00005,
) -> bool:
    """Check whether reported cost matches expected cost within documented tolerance.

    Uses ``max(abs(expected) * relative_tol, absolute_tol)`` so tiny 5-token calls
    ($0.000003) do not fail due to floating-point or 6-decimal rounding.
    """
    diff = abs(reported_usd - expected_usd)
    allowed = max(abs(expected_usd) * relative_tol, absolute_tol)
    return diff <= allowed


def count_tokens_tiktoken(text: str, model: str = "gpt-4o-mini") -> int:
    """Estimate token count locally with tiktoken for cross-checking provider usage."""
    try:
        enc = tiktoken.encoding_for_model(model)
    except KeyError:
        enc = tiktoken.get_encoding("o200k_base")
    return len(enc.encode(text))

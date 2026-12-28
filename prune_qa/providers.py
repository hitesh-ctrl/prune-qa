"""The provider list for parametrized tests, with each provider's own marker so `-m openai` works."""
from __future__ import annotations

import pytest

from prune_qa.config import PROVIDERS

# Highest cost of one small call at list prices, for the budget guard. Haiku 4.5 costs $1 / $5 per million tokens.
COST_PER_CALL = 0.003


def all_providers(*names: str) -> pytest.MarkDecorator:
    """Run a test once per provider on account A. Providers that are switched off in the settings are left out."""
    params = [
        pytest.param(name, marks=[getattr(pytest.mark, name), pytest.mark.costs_money,
                                  pytest.mark.cost(COST_PER_CALL)])
        for name in names or PROVIDERS
    ]
    return pytest.mark.parametrize("provider", params)


OLLAMA_PATH = "/v1/proxy/ollama/chat/completions"

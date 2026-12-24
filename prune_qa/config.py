"""Environment-driven configuration for prune-qa."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    return int(raw)


@dataclass(frozen=True)
class ModelMatrix:
    """Cheap default models per provider (small max_tokens, temperature=0)."""

    openai: str = "gpt-4o-mini"
    anthropic: str = "claude-3-5-haiku-latest"
    gemini: str = "gemini-2.0-flash-lite"
    openrouter: str = "openai/gpt-4o-mini"
    ollama: str = "mock-ok"


@dataclass(frozen=True)
class PruneConfig:
    """Runtime settings loaded from environment variables.

    Secrets are masked in ``__repr__`` so they never leak into pytest tracebacks.
    """

    base_url: str = "https://api.withprune.com"
    account_a_ci_key: str = field(default="", repr=False)
    account_a_unrestricted_key: str = field(default="", repr=False)
    account_b_ci_key: str = field(default="", repr=False)
    account_b_unrestricted_key: str = field(default="", repr=False)
    mock_upstream_url: str = ""
    max_run_cost_usd: float = 1.00
    request_timeout_s: float = 45.0
    proxy_rpm_limit: int = 30
    account_rpm_limit: int = 9
    report_dir: Path = Path("reports")
    models: ModelMatrix = field(default_factory=ModelMatrix)

    @property
    def all_secrets(self) -> list[str]:
        """Non-empty secret values to scrub from logs, reports, and curl commands."""
        return [
            s
            for s in (
                self.account_a_ci_key,
                self.account_a_unrestricted_key,
                self.account_b_ci_key,
                self.account_b_unrestricted_key,
            )
            if s
        ]

    @property
    def has_account_a(self) -> bool:
        return bool(self.account_a_ci_key or self.account_a_unrestricted_key)

    @property
    def has_account_b(self) -> bool:
        return bool(self.account_b_ci_key or self.account_b_unrestricted_key)

    def effective_a_ci_key(self) -> str:
        return self.account_a_ci_key or self.account_a_unrestricted_key

    def effective_b_ci_key(self) -> str:
        return self.account_b_ci_key or self.account_b_unrestricted_key


def load_config() -> PruneConfig:
    """Load PruneConfig from environment variables."""
    return PruneConfig(
        base_url=_env("PRUNE_BASE_URL", "https://api.withprune.com").rstrip("/"),
        account_a_ci_key=_env("PRUNE_ACCOUNT_A_CI_KEY"),
        account_a_unrestricted_key=_env("PRUNE_ACCOUNT_A_UNRESTRICTED_KEY"),
        account_b_ci_key=_env("PRUNE_ACCOUNT_B_CI_KEY"),
        account_b_unrestricted_key=_env("PRUNE_ACCOUNT_B_UNRESTRICTED_KEY"),
        mock_upstream_url=_env("PRUNE_MOCK_UPSTREAM_URL").rstrip("/"),
        max_run_cost_usd=_env_float("PRUNE_MAX_RUN_COST_USD", 1.00),
        request_timeout_s=_env_float("PRUNE_REQUEST_TIMEOUT_S", 45.0),
        proxy_rpm_limit=_env_int("PRUNE_PROXY_RPM_LIMIT", 30),
        account_rpm_limit=_env_int("PRUNE_ACCOUNT_RPM_LIMIT", 9),
        report_dir=Path(_env("PRUNE_REPORT_DIR", "reports")),
        models=ModelMatrix(
            openai=_env("PRUNE_MODEL_OPENAI", "gpt-4o-mini"),
            anthropic=_env("PRUNE_MODEL_ANTHROPIC", "claude-3-5-haiku-latest"),
            gemini=_env("PRUNE_MODEL_GEMINI", "gemini-2.0-flash-lite"),
            openrouter=_env("PRUNE_MODEL_OPENROUTER", "openai/gpt-4o-mini"),
            ollama=_env("PRUNE_MODEL_OLLAMA", "mock-ok"),
        ),
    )

"""Checks on our own setup, shared by the tests and scripts/setup_accounts.py."""

from __future__ import annotations

from typing import Any

import httpx

from prune_qa.config import PruneConfig


class SetupError(OSError):
    """Our own setup is not ready, so the result would say nothing about Prune. Triaged as ``environment``."""


def real_providers(listing: dict[str, Any]) -> list[str]:
    """Configured providers other than Ollama (the mock), from GET /v1/auth/provider-keys."""
    return sorted(p["provider"] for p in listing["providers"] if p.get("is_configured") and p["provider"] != "ollama")


def mock_problem(config: PruneConfig) -> str:
    """What is wrong with the mock server's public address, or an empty string."""
    if not config.mock_upstream_url:
        return "PRUNE_MOCK_UPSTREAM_URL is not set"
    try:
        version = httpx.get(config.mock_upstream_url + "/api/version", timeout=20)
    except httpx.HTTPError as exc:
        return (f"no answer ({type(exc).__name__}). The tunnel address is old or mistyped, or too new to "
                "be found yet. Restart the tunnel if it stopped, then run connect-mock with its address")
    if version.status_code == 502:
        return "HTTP 502. The tunnel works, but the mock server isn't running on the port the tunnel points to"
    if version.status_code == 530:
        return "HTTP 530. The tunnel is closed. Restart it, then run connect-mock with its new address"
    if "prune-qa-mock" not in version.text:
        return (f"HTTP {version.status_code} from something that isn't our mock. Check that PRUNE_MOCK_UPSTREAM_URL is only the "
                "https:// address, and that the real Ollama app isn't using the same port")
    log = httpx.get(config.mock_upstream_url + "/_mock/requests", headers={"Authorization": f"Bearer {config.mock_admin_token}"}, timeout=20)
    if log.status_code == 401:
        return "running, but its PRUNE_MOCK_ADMIN_TOKEN differs from .env. Restart it after `set -a; source .env; set +a`"
    return "" if log.is_success else f"its request log returned HTTP {log.status_code}"

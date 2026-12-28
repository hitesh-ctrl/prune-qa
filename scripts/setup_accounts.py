"""One-time account setup. Run it on your own machine: it reads and writes .env and never prints a key.

  python scripts/setup_accounts.py check                          test every key in .env and check that B has no real provider keys
  python scripts/setup_accounts.py mint-ci --account A --days 60  create the limited `ci` key and save it to .env
  python scripts/setup_accounts.py connect-mock https://...       save the mock server's address to .env and as account B's Ollama address
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from prune_qa.client import redact_text  # noqa: E402
from prune_qa.config import ROOT, PruneConfig, load_config  # noqa: E402
from prune_qa.setup_checks import mock_problem, real_providers  # noqa: E402

ENV_FILE = ROOT / ".env"


def reason(config: PruneConfig, response: httpx.Response) -> str:
    """Prune's own explanation, with every key we know or recognise removed."""
    text = redact_text(response.text, config.all_secrets).strip()
    code = response.headers.get("x-prune-shield-code")
    return (f"[{code}] " if code else "") + (text[:600] or "no explanation given")


def call(config: PruneConfig, key: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    response = httpx.request(method, config.base_url + path, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=60)
    if not response.is_success:
        account = "A" if key in (config.account_a_unrestricted_key, config.account_a_ci_key) else "B"
        sys.exit(f"Account {account}: {method} {path} returned HTTP {response.status_code}\nPrune says: {reason(config, response)}")
    return response.json()


def save_to_env(name: str, value: str) -> None:
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    lines = [line for line in lines if not line.startswith(f"{name}=")] + [f"{name}={value}"]
    ENV_FILE.touch()
    ENV_FILE.chmod(0o600)  # readable only by you, before the key goes in
    ENV_FILE.write_text("\n".join(lines) + "\n")


def check(config: PruneConfig) -> None:
    ok = True
    for name, key in [("PRUNE_ACCOUNT_A_UNRESTRICTED_KEY", config.account_a_unrestricted_key), ("PRUNE_ACCOUNT_A_CI_KEY", config.account_a_ci_key),
                      ("PRUNE_ACCOUNT_B_UNRESTRICTED_KEY", config.account_b_unrestricted_key), ("PRUNE_ACCOUNT_B_CI_KEY", config.account_b_ci_key)]:
        if not key:
            result = "not set"
        else:
            response = httpx.get(config.base_url + "/v1/auth/whoami", headers={"Authorization": f"Bearer {key}"}, timeout=60)
            result = "works" if response.is_success else f"refused (HTTP {response.status_code}). Prune says: {reason(config, response)}"
        ok &= result == "works"
        print(f"{name}: {result}")
    if config.account_b_unrestricted_key:
        real = real_providers(call(config, config.account_b_unrestricted_key, "GET", "/v1/auth/provider-keys"))
        ok &= not real
        print(f"Account B real provider keys: {', '.join(real) + '. REMOVE THESE' if real else 'none, good'}")
    problem = mock_problem(config)
    ok &= not problem
    print(f"Mock server: {problem or 'reachable'}")
    sys.exit(0 if ok else 1)


def mint_ci(config: PruneConfig, account: str, days: float) -> None:
    admin_key = config.account_a_unrestricted_key if account == "A" else config.account_b_unrestricted_key
    if not admin_key:
        sys.exit(f"Set PRUNE_ACCOUNT_{account}_UNRESTRICTED_KEY in .env first")
    if config.account_a_ci_key if account == "A" else config.account_b_ci_key:
        sys.exit(f"PRUNE_ACCOUNT_{account}_CI_KEY is already set. Clear it first if you want a new one.")
    minted = call(config, admin_key, "POST", "/v1/keys",
                  {"daily_spend_limit_usd": 5, "rate_limit_per_minute": 60, "expires_in_days": days})
    save_to_env(f"PRUNE_ACCOUNT_{account}_CI_KEY", minted["api_key"])
    print(f"Saved PRUNE_ACCOUNT_{account}_CI_KEY to .env ($5 a day, 60 requests a minute, expires in {days:g} days)")


def connect_mock(config: PruneConfig, address: str | None = None) -> None:
    if address:
        config = dataclasses.replace(config, mock_upstream_url=address.rstrip("/"))
    if not config.account_b_unrestricted_key or not config.mock_upstream_url.startswith("https://"):
        sys.exit("Set PRUNE_ACCOUNT_B_UNRESTRICTED_KEY in .env and give an https:// address")
    if problem := mock_problem(config):
        sys.exit(f"Mock server: {problem}")
    # Prune's API spec says the Ollama Vault entry holds a base URL instead of a key.
    call(config, config.account_b_unrestricted_key, "PUT", "/v1/auth/provider-keys", {"provider": "ollama", "api_key": config.mock_upstream_url})
    if address:
        save_to_env("PRUNE_MOCK_UPSTREAM_URL", config.mock_upstream_url)
    print("Account B's Ollama address now points at the mock server")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    mint = commands.add_parser("mint-ci")
    mint.add_argument("--account", choices=["A", "B"], required=True)
    mint.add_argument("--days", type=float, required=True, help="until the end of the internship")
    connect = commands.add_parser("connect-mock")
    connect.add_argument("address", nargs="?", help="the tunnel's https:// address (default: PRUNE_MOCK_UPSTREAM_URL in .env)")
    args = parser.parse_args()
    settings = load_config()
    if args.command == "check":
        check(settings)
    elif args.command == "mint-ci":
        mint_ci(settings, args.account, args.days)
    else:
        connect_mock(settings, args.address)

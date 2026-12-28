# Account and key setup

Do this on your own machine. Keys go in `.env`, which is gitignored. Never paste them into chat, an issue or a commit.

## 1. Free provider keys

We only use providers with free access for now. Neither needs a card, so neither can charge you.

| Provider | How to keep it free | Limit |
|---|---|---|
| Google Gemini | Make the key in Google AI Studio, in a new project with **no billing account**. | About 15 calls a minute and 500 a day. Google doesn't publish this; your real limit is at aistudio.google.com/rate-limit |
| OpenRouter | Make a key on an account with **no credits**. In its privacy settings, allow free models that may train on prompts, or few will work. | 20 calls a minute and 50 a day |

Account B's tests use our own mock and are always free.

Google uses free-tier prompts to improve its products, and some free OpenRouter models do the same. Send only made-up
text, never real customer data.

OpenAI and Anthropic have no free access we can rely on, so their tests are switched off. To add them later, save their
keys in the Vault, set a hard spending limit at the provider, and set `PRUNE_PROVIDERS=gemini,openrouter,openai,anthropic`.

## 2. Account A (real provider keys)

1. Sign in to your Prune Pro account and save the Gemini and OpenRouter keys in its Vault. Save no paid ones.
2. Copy `.env.example` to `.env`, then put A's unrestricted key in `PRUNE_ACCOUNT_A_UNRESTRICTED_KEY`.
3. `uv run python scripts/setup_accounts.py mint-ci --account A --days <days left in the internship>`

## 3. Account B (no real provider keys)

1. Sign up with a different email. Save no real provider keys in it, ever: fuzzing runs here.
2. Put its unrestricted key in `PRUNE_ACCOUNT_B_UNRESTRICTED_KEY`.
3. `uv run python scripts/setup_accounts.py mint-ci --account B --days <days left in the internship>`

`mint-ci` makes a key limited to $5 a day and 60 requests a minute, and saves it to `.env` without printing it.

## 4. Mock AI server

Put a random token in `PRUNE_MOCK_ADMIN_TOKEN` in `.env` (the first command below makes one). Then `uv run python scripts/run_live.py`
starts the mock server and a tunnel, points account B at them, runs the mock tests and closes everything again.

To do the same by hand, for example to keep the mock running between test runs. Prune has to reach it over public HTTPS:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"     # put this in PRUNE_MOCK_ADMIN_TOKEN in .env
set -a; source .env; set +a
uv run python -m mock_upstream.server                                   # terminal 1
cloudflared tunnel --url http://localhost:11434                  # terminal 2, prints an https:// address
```

Keep both terminals open. If the first says `Address already in use`, the real Ollama app is probably running. Use another
port in both: `PORT=8099 uv run python -m mock_upstream.server` and `cloudflared tunnel --url http://localhost:8099`.

Then run `uv run python scripts/setup_accounts.py connect-mock https://...` with that address. It saves the address to `.env` too.

The tunnel address changes at each restart, so repeat that step each time. Nightly runs need a fixed address:
`mock_upstream/Dockerfile` runs on any container host. Keep it to one instance, because the request log is in memory.

The mock is public but only returns fixed text. Its request log needs the token.

## 5. Check

```bash
uv run python scripts/setup_accounts.py check
uv run pytest -m "smoke and not costs_money"
uv run pytest -m smoke
```

`check` tests all four keys, confirms account B has no real provider keys, and confirms the mock is reachable.

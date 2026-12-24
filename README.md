# prune-qa

Automated black-box QA, regression, and contract testing framework for the [Prune](https://www.withprune.com) LLM gateway (`https://api.withprune.com`).

Tests Prune strictly from the outside — like a real customer — using the public API, the live OpenAPI spec (41 operations across 38 paths), and two isolated Prune accounts (Account A with vaulted provider keys, Account B with zero real provider keys and a deterministic mock Ollama upstream).

## Quick Start

### 1. Install dependencies

```bash
uv sync --extra dev
```

### 2. Run offline self-tests (no API keys required)

```bash
uv run pytest -m unit
```

### 3. Configure environment variables

Copy `.env.example` to `.env` (never commit `.env` or paste keys into chat/issues):

```bash
cp .env.example .env
```

Set at minimum:
- `PRUNE_ACCOUNT_A_CI_KEY` — scoped CI key on Account A (`daily_spend_limit_usd: 5`, `rate_limit_per_minute: 60`)
- `PRUNE_ACCOUNT_A_UNRESTRICTED_KEY` — unrestricted key on Account A (only used by `destructive` key/vault tests)
- `PRUNE_ACCOUNT_B_CI_KEY` / `PRUNE_ACCOUNT_B_UNRESTRICTED_KEY` — second isolated Prune account with **no real provider keys**

### 4. Run suites

```bash
# Fast smoke suite (<3 min)
uv run pytest -m smoke

# Free smoke checks only (no paid provider calls)
uv run pytest -m "smoke and not costs_money"

# Full regression suite (excluding fuzzing)
uv run pytest -m "not unit and not fuzz" --junitxml=reports/junit.xml

# Single provider
uv run pytest -m openai

# OpenAPI contract / fuzz suite (Account B ONLY, rate-limited <= 1 req/s)
uv run pytest -m fuzz
```

## Architecture

```
prune_qa/
  config.py      # Env-driven config, masked repr, provider model matrix
  throttle.py    # Sliding-window client throttle (<= 30 rpm proxy, <= 9 rpm account)
  client.py      # Thin httpx wrapper: 3 auth styles, SSE streaming, X-Prune-Run-Id, redaction
  receipts.py    # prune_metadata extraction & offline Ed25519 verification
  pricing.py     # Published per-model prices, tolerance math, tiktoken cross-check
  assertions.py  # Reusable structural checks (headers, error envelope, usage/receipt parity)
  classify.py    # Automated triage: prune / upstream / test / environment
  diff.py        # Version-to-version snapshot diff & regression analytics
  reporting.py   # Standalone HTML report + GitHub Actions markdown summary + curl repro
tests/
  unit/  smoke/  auth/  keys/  proxy/
  routing/  usage_cost/  shield/  receipts/  audit/
data/
  prompts.py            # Nonce prompts, synthetic PII, prompt injection, paraphrases
  openapi.snapshot.json # Snapshot of https://api.withprune.com/openapi.json (41 ops)
```

## Safety & Production Guardrails

- **Cost guard:** Every paid test declares an estimated cost (`@pytest.mark.cost(...)` or `@pytest.mark.costs_money`). The session aborts automatically before projected spend exceeds `PRUNE_MAX_RUN_COST_USD` (default `$1.00`).
- **Rate-limit throttle:** Built into `PruneClient` so proxy calls stay well below 2,000 req/hr and account routes (`/v1/auth/*`, `/v1/keys*`, `/v1/audit/*`) stay at `<= 9 req/min`.
- **Secret redaction:** Keys are scrubbed from logs, HTML reports, and copy-paste `curl` repro commands (`$PRUNE_API_KEY`).
- **Fuzz isolation:** Schemathesis runs strictly against Account B at `<= 1 req/s` with `X-Prune-Run-Budget-Usd: 0` and capped examples.

## Reading Reports & Version-to-Version Diffs

Every pytest run automatically compares against `reports/last_run.json`, saves a timestamped snapshot into `reports/history/<timestamp>_<commit>.json`, and writes:
- `reports/report.html` — executive release diff report showing:
  - **Release Verdict** (`REGRESSION`, `DEGRADED`, `IMPROVED`, `STABLE`, `FIRST_BASELINE`) for `prev_commit → curr_commit`
  - **KPI Delta Cards**: Pass Rate (`Δ%`), Passed/Failed (`Δ`), Avg & P95 HTTP Latency (`Δms` & `Δ%`), Total Spend (`Δ$` & `Δ%`)
  - **Broken (New Regressions)** with failure category badge (`prune`, `upstream`, `test`, `environment`), redacted request/response, receipt JSON, and copy-paste `curl` command
  - **Fixed Since Previous Version** (`failed → passed`) and **Still Failing (Persistent)**
  - **Performance Improvements & Regressions** (`prev_ms → curr_ms`, `Δms`, `Δ%`)
  - **Cost Improvements & Increases** (`prev_cost → curr_cost`, `Δ$`, `Δ%`)
  - **OpenAPI Spec Changes** (added/removed endpoints between Prune versions)
  - **Area-by-Area Comparison** and **Recent Version Trend History**
- `reports/summary.md` — full markdown release diff (also appended to `$GITHUB_STEP_SUMMARY` in Actions).
- `reports/diff.json` — machine-readable diff summary for alerts/dashboards.
- `reports/junit-*.xml` — JUnit XML for GitHub Actions test reporting.

You can also diff any two historical snapshots directly from the CLI:

```bash
uv run python -m prune_qa.diff reports/history/<prev>.json reports/history/<curr>.json
```

## Further Docs

- [Week 1 Research Note](docs/research-note.md)
- [41-Operation OpenAPI Inventory & Test Plan](docs/operation-inventory.md)
- [Adding a New Test (under 30 minutes)](docs/adding-a-test.md)
- [Findings Log](docs/findings-log.md)

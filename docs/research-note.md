# Week 1 Research Note — Prune QA Framework

## 1. Tooling Evaluation & Picks

| Need | Evaluated Options | Pick | Rationale |
|------|-------------------|------|-----------|
| **Test runner** | `pytest`, Playwright API testing, Postman/Newman, Karate | **pytest** | Native Python ecosystem matches `httpx`, `tiktoken`, `cryptography`, and `schemathesis` in one runtime. Markers (`-m "smoke and not costs_money"`), session hooks (run-cost guard, automatic failure triage), and fixtures (`mint_temp_key` with guaranteed teardown) require zero boilerplate compared to Postman/Karate. |
| **HTTP client** | `httpx`, `requests`, `aiohttp` | **httpx** | Single API for sync, async, HTTP/2, and SSE line streaming (`client.stream(...)`), plus first-class `MockTransport` and `ASGITransport` for offline unit tests. `requests` lacks native async; `aiohttp` forces async everywhere. |
| **OpenAPI contract & fuzzing** | `Schemathesis`, Dredd, RESTler | **Schemathesis** | Consumes `https://api.withprune.com/openapi.json` directly inside pytest, understands all 3 security schemes, validates response schemas and status codes automatically, and allows strict per-case throttling (`<= 1 req/s`) and example caps. Dredd is JS-centric and less maintained for OpenAPI 3.1; RESTler is heavier to run in short CI windows. |
| **Reports** | `pytest-html`, Allure, JUnit XML | **JUnit XML + custom standalone HTML + Actions Markdown** | JUnit XML integrates natively with GitHub Actions. A lightweight custom HTML generator (`prune_qa/reporting.py`) embeds redacted requests, receipts, failure triage badges (`prune` / `upstream` / `test` / `environment`), and copy-paste `curl` commands without needing Allure's Java/server pipeline. |
| **Token counting** | `tiktoken`, provider `usage` endpoints | **Both** | Provider `usage` is the billing source of truth; `tiktoken` provides a fast local sanity lower-bound cross-check (`prompt_tokens >= tiktoken(prompt)`) and catches gross tokenizer/counting regressions without extra API calls. |
| **CI** | GitHub Actions | **GitHub Actions** | Native to the `prune-qa` repo, supports secrets, cron schedules (nightly + 15-min post-deploy `/version` poller), artifact uploads, and `$GITHUB_STEP_SUMMARY`. |

## 2. How to Test Nondeterministic LLM Output

Never assert on prose or exact sentences. Instead:
1. **Minimize variance:** Pass `temperature: 0` and tiny `max_tokens` (4–16) with short, unambiguous prompts.
2. **Assert on gateway invariants (structure, headers, math, crypto):**
   - HTTP status code and JSON schema (`choices[0].message.content`, `usage`, `prune_metadata`).
   - Gateway headers (`X-Prune-Provider`, `X-Prune-Cache-Hit`, `X-Prune-Route-Applied`, `X-Prune-Shield-Code`).
   - Token accounting (`usage` equals receipt tokens; streamed prompt tokens equal non-streamed prompt tokens).
   - Cost math (`cost_usd` within `max(15% relative, $0.00005 absolute)` of `tokens * published_price`; cache hits report `$0` upstream cost).
   - Cryptographic proof (Ed25519 receipt verification passes on real receipts and fails when any field is mutated).
3. **Isolate every test:** Inject a unique `X-Prune-Run-Id` and a random prompt nonce so caches and run budgets never leak across tests.

## 3. Distinguishing a Prune Bug from an Upstream Outage

`prune_qa/classify.py` applies a deterministic triage tree on every failure:
1. **Environment (`environment`):** DNS, socket, TLS, or client timeout exceptions before a gateway response arrives.
2. **Upstream (`upstream`):** HTTP `502`/`503`/`504`/`529` or `429` where:
   - `X-Prune-Shield-Code` is absent (not blocked by Prune policy), AND
   - `X-Prune-Provider` or `X-Prune-Upstream-Status` indicates the upstream provider failed (or response body contains provider overload/quota hints), AND
   - Prune's own `GET /health` is green (`200`).
3. **Prune (`prune`):** HTTP `500` on any route, any failure on Prune-owned control-plane endpoints (`/v1/auth/*`, `/v1/keys*`, `/v1/audit/*`, `/v1/receipts/verify`), missing/invalid Prune headers, receipt signature mismatch, cost math error, or tenant isolation failure.
4. **Test (`test`):** Local Python errors (`KeyError`, `TypeError`, `AttributeError`) inside test code or fixtures.

## 4. Safe vs. State-Mutating Operations (41 Operations)

- **Safe / Read-only (14 operations):** `/healthz`, `/health/live`, `/health`, `/health/ready`, `/health/status`, `/v1/models`, `/v1/models/compatibility`, `/v1/auth/whoami`, `/v1/auth/provider-keys` (GET), `/v1/auth/provider-keys/{provider}` (GET), `/v1/public-key`, `/v1/public-keys`, `/v1/public-key.pem`, `/v1/runs/{run_id}/receipt`, `/v1/batches/{batch_id}`, `/v1/keys` (GET), `/v1/audit/events`.
- **Stateless POST / Read-only compute (3 operations):** `/v1/verify`, `/v1/receipts/verify`, `/v1/waste-report`.
- **Proxy / Modality POST (12 operations):** Append cache entries, usage counters, and audit events; safe to repeat with unique `X-Prune-Run-Id` and prompt nonces, subject to spend caps and rate limits.
- **State-mutating account/vault (8 operations):** `PUT /v1/auth/provider-keys`, `DELETE /v1/auth/provider-keys/{provider}`, `POST /v1/auth/provider-keys/{provider}/verify`, `POST /v1/auth/provider-keys/{provider}/rotate`, `DELETE /v1/auth/keys/{key_id}`, `POST /v1/keys`, `DELETE /v1/keys/{key_id}`. Marked `@pytest.mark.destructive` and always clean up in `finally` / fixture teardown (Vault CRUD runs on Account B only).
- **Operator-only (2 operations):** `POST /v1/auth/keys` (requires `X-Admin-Secret`) and `POST /v1/batches/webhook` (provider-signed). Tested only to confirm rejection of unauthorized callers.

# OpenAPI Operation Inventory (41 Operations across 38 Paths)

Snapshot source: `https://api.withprune.com/openapi.json` (saved in `data/openapi.snapshot.json`).

| # | Method | Path | Bucket | Mutates State? | Expected Test | Unexpected Test | Test File |
|---|--------|------|--------|----------------|---------------|-----------------|-----------|
| 1 | `GET` | `/healthz` | public | No | 200 OK | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 2 | `GET` | `/health/live` | public | No | 200 OK | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 3 | `GET` | `/health` | public | No | 200 OK + healthy JSON | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 4 | `GET` | `/health/ready` | public | No | 200 OK | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 5 | `GET` | `/health/status` | public | No | 200 OK | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 6 | `GET` | `/v1/models` | public | No | 200 model list | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 7 | `POST` | `/v1/chat/completions` | proxy | Cache/usage | Non-stream, stream, cache, routing, receipts | Bad JSON, missing messages, unknown model, huge max_tokens, wrong Content-Type, Shield blocks | `tests/proxy/test_openai_shape.py`, `tests/streaming/`, `tests/caching/`, `tests/routing/`, `tests/shield/` |
| 8 | `POST` | `/v1/embeddings` | proxy | Usage | Valid OpenAI embedding | Missing `input` -> 4xx | `tests/proxy/test_other_proxy_routes.py` |
| 9 | `POST` | `/v1/messages` | proxy | Cache/usage | Anthropic non-stream & stream | Bad JSON, missing messages, unknown model, wrong Content-Type | `tests/proxy/test_anthropic_shape.py` |
| 10 | `POST` | `/v1/proxy/anthropic/messages` | proxy | Cache/usage | Contract check (Account B) | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 11 | `POST` | `/v1/proxy/openai/chat/completions` | proxy | Cache/usage | Contract check (Account B) | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 12 | `POST` | `/v1/proxy/ollama/chat/completions` | proxy | Cache/usage | Mock upstream `mock-ok` (Account B) | Empty payload -> 4xx; mock `error-429`, `error-500`, `error-503` passthrough | `tests/providers/test_providers.py`, `tests/proxy/test_other_proxy_routes.py` |
| 13 | `POST` | `/v1/proxy/chat/completions` | proxy | Cache/usage | Contract check (Account B) | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 14 | `POST` | `/v1/proxy/openai/embeddings` | proxy | Usage | Contract check (Account B) | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 15 | `POST` | `/v1/proxy/openai/images/generations` | proxy | Usage | Skipped paid image gen (cost); contract checked | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 16 | `POST` | `/v1/proxy/openai/audio/speech` | proxy | Usage | Skipped paid TTS (cost); contract checked | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 17 | `POST` | `/v1/proxy/openai/audio/transcriptions` | proxy | Usage | Skipped paid STT (cost); contract checked | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 18 | `POST` | `/v1/proxy/openai/videos/generations` | proxy | Usage | Skipped paid video gen (cost); contract checked | Empty payload -> 4xx (not 500) | `tests/proxy/test_other_proxy_routes.py` |
| 19 | `GET` | `/v1/auth/whoami` | account | No | All 3 auth styles return 200 | Missing, malformed, unknown, revoked key -> 401/403 (never echoed) | `tests/auth/test_auth.py` |
| 20 | `POST` | `/v1/auth/keys` | account | Operator-only | N/A (operator-only admin secret) | Customer & unauthenticated callers rejected (401/403) | `tests/auth/test_operator_endpoints.py` |
| 21 | `PUT` | `/v1/auth/provider-keys` | account | Yes | Account B dummy key upsert | Scoped key -> 403 `scoped_key_forbidden` | `tests/keys/test_provider_vault.py`, `tests/keys/test_scoped_keys.py` |
| 22 | `GET` | `/v1/auth/provider-keys` | account | No | Account A admin lists provider statuses | Unauthenticated -> 401/403 | `tests/keys/test_provider_vault.py` |
| 23 | `GET` | `/v1/auth/provider-keys/{provider}` | account | No | Known provider status | Unknown provider -> 400/404/422 | `tests/keys/test_provider_vault.py` |
| 24 | `DELETE` | `/v1/auth/provider-keys/{provider}` | account | Yes | Account B dummy key cleanup | Scoped key rejected | `tests/keys/test_provider_vault.py` |
| 25 | `POST` | `/v1/auth/provider-keys/{provider}/verify` | account | No | Account B dummy key returns clean non-500 | Invalid provider -> 4xx | `tests/keys/test_provider_vault.py` |
| 26 | `POST` | `/v1/auth/provider-keys/{provider}/rotate` | account | Yes | Account B dummy key rotation | Scoped key rejected | `tests/keys/test_provider_vault.py` |
| 27 | `DELETE` | `/v1/auth/keys/{key_id}` | account | Yes | Covered via `/v1/keys/{key_id}` lifecycle | Cross-tenant / scoped key rejected | `tests/keys/test_scoped_keys.py` |
| 28 | `GET` | `/v1/models/compatibility` | public | No | 200 compatibility matrix | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 29 | `GET` | `/v1/public-key` | public | No | 200 public key JSON | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 30 | `GET` | `/v1/public-keys` | public | No | 200 public key set | Contract fuzzing | `tests/smoke/test_smoke.py` |
| 31 | `GET` | `/v1/public-key.pem` | public | No | Valid Ed25519 PEM | Offline verification test | `tests/smoke/test_smoke.py`, `tests/receipts/test_receipts.py` |
| 32 | `POST` | `/v1/verify` | account | No | Accepts real receipt | Rejects tampered/malformed receipt | `tests/receipts/test_receipts.py` |
| 33 | `POST` | `/v1/receipts/verify` | account | No | Accepts real receipt | Rejects tampered/malformed receipt | `tests/receipts/test_receipts.py` |
| 34 | `GET` | `/v1/runs/{run_id}/receipt` | account | No | Account A reads own run receipt | Account A reading Account B's run_id -> 403/404 | `tests/receipts/test_receipts.py`, `tests/auth/test_tenant_isolation.py` |
| 35 | `GET` | `/v1/batches/{batch_id}` | account | No | Skipped live batch creation (slow/cost) | Unknown batch ID -> 404 | `tests/proxy/test_other_proxy_routes.py` |
| 36 | `POST` | `/v1/batches/webhook` | account | Operator-only | N/A (provider-signed webhook) | Unsigned caller rejected (400/401/403) | `tests/auth/test_operator_endpoints.py` |
| 37 | `POST` | `/v1/waste-report` | account | No | Valid message list returns 200 | Bad JSON -> 400/422 | `tests/proxy/test_other_proxy_routes.py` |
| 38 | `POST` | `/v1/keys` | account | Yes | Unrestricted key mints scoped key | Scoped key -> 403 `scoped_key_forbidden` | `tests/keys/test_scoped_keys.py` |
| 39 | `GET` | `/v1/keys` | account | No | Lists own keys; disjoint from Account B | Unauthenticated -> 401/403 | `tests/keys/test_scoped_keys.py`, `tests/auth/test_tenant_isolation.py` |
| 40 | `DELETE` | `/v1/keys/{key_id}` | account | Yes | Revokes key; subsequent auth fails | Cross-tenant revoke -> 403/404; scoped key -> 403 | `tests/keys/test_scoped_keys.py`, `tests/auth/test_tenant_isolation.py` |
| 41 | `GET` | `/v1/audit/events` | account | No | Blocked call appears; filter by `event_type`; `next_before` pagination | Contract fuzzing | `tests/audit/test_audit.py` |

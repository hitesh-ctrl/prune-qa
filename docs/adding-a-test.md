# Adding a New Test (Under 30 Minutes)

Adding coverage for a new Prune feature requires **only one new test file** — no edits to `prune_qa/` or `conftest.py`.

## Step 1: Pick the right directory

Place your file under `tests/<area>/test_<feature>.py` (e.g., `tests/shield/test_custom_rule.py`). The directory name becomes the area row in `reports/report.html` and `reports/summary.md`.

## Step 2: Use the built-in fixtures

- `client_a` — Account A CI key (use this for almost every test).
- `client_a_admin` — Account A unrestricted key (only for key/vault mutations).
- `client_b` / `client_b_admin` — Account B (tenant isolation, mock Ollama, fuzzing).
- `public_client` — Unauthenticated client (also accepts `api_key=...` and `auth_style=...` overrides).
- `config` — `PruneConfig` with cheap models (`config.models.openai`, `config.models.anthropic`, etc.).
- `run_id` / `nonce` — Per-test unique IDs to prevent cache or counter leakage.
- `mock_calls(text)` — How many calls containing `text` reached Account B's mock provider. For a blocked or cached call it must not go up. Mark the test `ollama`.
- `client.chat(model, prompt)` / `client.chat_stream(...)` — One-line chat calls. The stream result has `text`, `usage`, `receipt`, `tool_calls` and `finish_reasons`.
- `mint_temp_key` — Mints a temporary scoped key on Account A and revokes it automatically in teardown.

## Step 3: Apply markers and cost estimates

```python
import pytest
from data.prompts import unique_prompt
from prune_qa.assertions import assert_openai_chat_shape
from prune_qa.client import PruneClient
from prune_qa.config import PruneConfig


@pytest.mark.costs_money
@pytest.mark.gemini
@pytest.mark.cost(0.001)
def test_my_new_feature(client_a: PruneClient, config: PruneConfig, run_id: str) -> None:
    resp = client_a.post(
        "/v1/chat/completions",
        run_id=run_id,
        headers={"X-Prune-Cache": "off"},
        json_body={
            "model": config.models.gemini,
            "messages": [{"role": "user", "content": unique_prompt()}],
            "temperature": 0,
            "max_tokens": 8,
        },
    )
    assert_openai_chat_shape(resp)
```

## Checklist before pushing

- [ ] Both an **expected-path** and an **unexpected-path** test are included.
- [ ] Every LLM prompt uses `unique_prompt()` or `nonce`, `temperature: 0`, and small `max_tokens`.
- [ ] Paid tests have `@pytest.mark.costs_money`, a provider marker, and `@pytest.mark.cost(...)`.
- [ ] State-mutating tests have `@pytest.mark.destructive` and clean up in `finally` or `mint_temp_key`.
- [ ] No secrets are printed or hard-coded.
- [ ] `uv run ruff check .` and `uv run pytest -m unit` pass locally.

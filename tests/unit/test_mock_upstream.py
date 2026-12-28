"""The mock provider itself."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from mock_upstream import server as mock

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    server, base = mock.start(admin_token="test-token")
    yield base
    server.shutdown()


def body(model: str, **extra: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}


def test_ollama_json(url: str) -> None:
    r = httpx.post(url + "/api/chat", json=body("tokens-100-20", stream=False)).json()
    assert r["message"]["content"] == "mock reply"
    assert (r["done"], r["prompt_eval_count"], r["eval_count"]) == (True, 100, 20)


def test_ollama_streams_by_default(url: str) -> None:
    r = httpx.post(url + "/api/chat", json=body("mock-ok"))
    assert r.headers["content-type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in r.text.splitlines()]
    assert "".join(x["message"]["content"] for x in lines) == "mock reply"
    assert [x["done"] for x in lines] == [False, False, True]


def test_openai_stream(url: str) -> None:
    r = httpx.post(url + "/v1/chat/completions", json=body("mock-ok", stream=True))
    assert r.text.endswith("data: [DONE]\n\n")
    assert '"prompt_tokens": 12' in r.text


@pytest.mark.parametrize("path", ["/api/chat", "/v1/chat/completions"])
@pytest.mark.parametrize("status", [400, 429, 503])
def test_requested_status(url: str, path: str, status: int) -> None:
    assert httpx.post(url + path, json=body(f"error-{status}")).status_code == status


def test_drop_ends_early(url: str) -> None:
    assert "[DONE]" not in httpx.post(url + "/v1/chat/completions", json=body("drop", stream=True)).text


def test_trickle_pauses_between_words(url: str) -> None:
    assert httpx.post(url + "/api/chat", json=body("trickle-200")).elapsed.total_seconds() >= 0.2


@pytest.mark.parametrize("stream", [False, True])
def test_tool_call_in_both_styles(url: str, stream: bool) -> None:
    ollama = httpx.post(url + "/api/chat", json=body("tool", stream=stream)).text.splitlines()[0]
    assert json.loads(ollama)["message"]["tool_calls"][0]["function"]["arguments"] == {"city": "Paris"}
    openai = httpx.post(url + "/v1/chat/completions", json=body("tool", stream=stream)).text
    assert '"finish_reason": "tool_calls"' in openai


def test_slow(url: str) -> None:
    assert httpx.post(url + "/api/chat", json=body("slow-200", stream=False)).elapsed.total_seconds() >= 0.2


def test_chunked_request_body(url: str) -> None:
    data = json.dumps(body("mock-ok", stream=False)).encode()
    assert httpx.post(url + "/api/chat", content=iter([data[:9], data[9:]])).status_code == 200


@pytest.mark.parametrize("junk", [b"", b"[]", b"{", b'{"model": 5}', b"\xff"])
def test_junk_is_refused(url: str, junk: Any) -> None:
    assert httpx.post(url + "/api/chat", content=junk).status_code == 400


def test_request_log_needs_the_token(url: str) -> None:
    httpx.post(url + "/api/chat", json=body("mock-ok", nonce="naïve-123", stream=False))
    log = url + "/_mock/requests?contains=naïve-123"
    assert httpx.get(log).status_code == 401
    assert httpx.get(log, headers={"Authorization": "Bearer test-token"}).json()["count"] == 1

"""A small stand-in for Prune, so the test suite can be tested with no keys and no network.

It copies only what our tests use, and is based on the public docs. Passing here says the tests run correctly.
It says nothing about the real gateway.

`bugs` switches on faults on purpose, so we can check that the tests notice them.
"""

from __future__ import annotations

import base64
import contextlib
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from prune.verify import _canonical_bytes

REAL_PROVIDERS = ("openai", "anthropic", "gemini", "openrouter")
OLLAMA = "/v1/proxy/ollama/chat/completions"
USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
SPEC = {
    "openapi": "3.1.0", "info": {"title": "fake", "version": "1"},
    "paths": {
        "/healthz": {"get": {"responses": {"200": {"description": "ok"}}}},
        "/v1/auth/provider-keys": {"put": {"responses": {"200": {"description": "must never be called"}}}},
        "/v1/things": {"post": {
            "requestBody": {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}}}}},
            "responses": {"200": {"description": "ok", "content": {"application/json": {"schema": {
                "type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}}}}}}},
    },
}


class FakeGateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, a_keys: set[str], b_keys: set[str], mock_url: str):
        super().__init__(("127.0.0.1", 0), Handler)
        self.keys = {**{k: "A" for k in a_keys}, **{k: "B" for k in b_keys}}
        self.mock_url, self.ids, self.cache = mock_url, {}, {}
        self.signing_key = Ed25519PrivateKey.generate()
        self.cost_usd = 0.0000111
        self.fail_chat_with: tuple[int, dict] | None = None  # (status, extra headers)
        self.b_provider_keys = ["ollama"]
        self.bugs: set[str] = set()
        self.busy = False
        self.paths_seen: list[str] = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"

    def receipt(self, usage, hit=False, cost=None):
        cost = self.cost_usd if cost is None else cost
        zero = "zero_stream_receipt" in self.bugs
        r = {"receipt_fields_version": "v3", "receipt_request_id": uuid.uuid4().hex, "cache_hit": hit,
             "cache_type": "exact" if hit else "miss", "cost_without_prune_usd": cost,
             "cost_with_prune_usd": 0 if hit else cost,
             "upstream_prompt_tokens": 0 if zero else usage["prompt_tokens"],
             "completion_tokens": 0 if zero else usage["completion_tokens"]}
        return {**r, "receipt_signature": base64.b64encode(self.signing_key.sign(_canonical_bytes(r))).decode()}


class Handler(BaseHTTPRequestHandler):
    server: FakeGateway

    def log_message(self, *args):
        pass

    def _reply(self, status, body, content_type="application/json", headers=None):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": content_type, "Content-Length": str(len(data)), **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _key(self):
        bearer = self.headers.get("Authorization", "").removeprefix("Bearer ")
        return bearer or self.headers.get("X-Prune-Key") or self.headers.get("x-api-key") or ""

    def _handle(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            return self._reply(422, {"detail": []})
        self.server.paths_seen.append(f"{self.command} {self.path}")
        if self.path in ("/health", "/healthz"):
            return self._reply(200, {"status": "ok"})
        if self.path == "/version":
            return self._reply(200, {"commit": "fake"})
        if self.path == "/openapi.json":
            return self._reply(200, SPEC)
        if self.path == "/v1/public-key.pem":
            pem = self.server.signing_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
            return self._reply(200, pem.decode(), "application/x-pem-file")
        account = self.server.keys.get(self._key())
        if not account:
            return self._reply(401, {"code": "invalid_api_key", "error": "Unknown key"})
        if self.path == "/v1/auth/whoami":
            return self._reply(200, {"ok": True})
        if self.path == "/v1/auth/provider-keys" and self.command == "GET":
            return self._reply(200, {"providers": [{"provider": p, "is_configured": True} for p in self.server.b_provider_keys]})
        if self.path == "/v1/keys" and self.command == "POST":
            key, key_id = f"prune_{uuid.uuid4().hex}", uuid.uuid4().hex
            self.server.keys[key] = account
            self.server.ids[key_id] = key
            return self._reply(201, {"key_id": key_id, "api_key": key})
        if self.path.startswith("/v1/keys/") and self.command == "DELETE":
            self.server.keys.pop(self.server.ids.get(self.path.rsplit("/", 1)[1]), None)
            return self._reply(200, {"revoked": True})
        if self.path == "/v1/things":
            if "crash" in self.server.bugs:
                return self._reply(500, {"error": "boom"})
            valid = isinstance(body, dict) and type(body.get("n")) is int
            return self._reply(200, {"ok": True}) if valid else self._reply(422, {"detail": []})
        if self.path == "/v1/messages":
            return self._anthropic_stream() if body.get("stream") else self._reply(200, {
                "type": "message", "role": "assistant", "content": [{"type": "text", "text": "Hi"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 12, "output_tokens": 3}, "prune_metadata": self.server.receipt(USAGE)})
        if self.path in ("/v1/chat/completions", OLLAMA):
            return self._chat(account, body)
        self._reply(404, {"code": "not_found", "error": "No such route"})

    do_GET = do_POST = do_DELETE = do_PUT = _handle

    # --- chat, with an exact cache

    def _chat(self, account, body):
        if self.server.fail_chat_with:
            status, headers = self.server.fail_chat_with
            return self._reply(status, {"error": "failed", "sent_with": self._key()}, headers=headers)
        if not (isinstance(body, dict) and body.get("messages") and isinstance(body.get("model", ""), str)):
            return self._reply(422, {"detail": []})
        mode = self.headers.get("X-Prune-Cache", "exact")
        cache_key = (account, self.path, json.dumps(body, sort_keys=True))
        hit = self.server.cache.get(cache_key) if mode != "off" or "ignores_cache_off" in self.server.bugs else None
        if hit:
            return self._send_answer(body, *hit, hit=True)
        if self.path == OLLAMA:
            return self._ollama(body, cache_key)
        model = body.get("model", "")
        provider = model.split("/")[0] if "/" in model else "anthropic" if model.startswith("claude") else "openai"
        if account == "B":
            return self._reply(400, {"code": "provider_key_missing", "error": "No key saved for this provider"})
        if "no-such-model" in model or provider not in REAL_PROVIDERS:
            return self._reply(404, {"error": {"message": "model not found", "type": "not_found"}},
                               headers={"X-Prune-Provider": provider})
        if self.server.busy:
            return self._reply(429, {"error": {"code": "provider_upstream_4xx"}, "upstream_status": 429})
        message, finish = {"role": "assistant", "content": "Hi"}, "stop"
        if body.get("tools"):
            call = {"id": "c", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'}}
            message, finish = {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"
        self.server.cache[cache_key] = (provider, message, finish, USAGE)
        self._send_answer(body, provider, message, finish, USAGE)

    def _headers(self, provider, hit):
        return {"X-Prune-Provider": provider, "X-Prune-Cache-Hit": str(hit).lower(),
                "X-Prune-Cache-Type": "exact" if hit else "miss"}

    def _send_answer(self, body, provider, message, finish, usage, hit=False):
        free = provider == "ollama" or body["model"].endswith(":free")
        receipt = {"prune_metadata": self.server.receipt(usage, hit, 0 if free else None)}
        if not body.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            return self._reply(200, {"choices": [choice], "usage": usage, **receipt}, headers=self._headers(provider, hit))
        if hit and "replay_changes_finish" in self.server.bugs:
            finish = "tool_calls" if finish == "stop" else "stop"
        delta = dict(message)
        if delta.get("tool_calls"):
            delta["tool_calls"] = [{"index": i, **call} for i, call in enumerate(delta["tool_calls"])]
        chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                  {"choices": [], "usage": usage, **receipt}]
        text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        self._reply(200, text, "text/event-stream", self._headers(provider, hit))

    def _ollama(self, body, cache_key):
        url = self.server.mock_url + "/v1/chat/completions"
        if not body.get("stream"):
            upstream = httpx.post(url, json=body, timeout=30)
            if upstream.status_code != 200:
                return self._reply(upstream.status_code, upstream.json(), headers={"X-Prune-Provider": "ollama"})
            answer = upstream.json()
            choice = answer["choices"][0]
            stored = ("ollama", choice["message"], choice["finish_reason"], answer["usage"])
            self.server.cache[cache_key] = stored
            return self._send_answer(body, *stored)
        with httpx.stream("POST", url, json=body, timeout=30) as upstream:
            if upstream.status_code != 200:
                upstream.read()
                return self._reply(upstream.status_code, upstream.json(), headers={"X-Prune-Provider": "ollama"})
            self.send_response(200)
            for name, value in {"Content-Type": "text/event-stream", **self._headers("ollama", False)}.items():
                self.send_header(name, value)
            self.end_headers()
            text, calls, finish, usage, held = "", [], None, None, []
            for line in upstream.iter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[6:])
                for choice in chunk["choices"]:
                    text += choice["delta"].get("content") or ""
                    calls += [{k: v for k, v in c.items() if k != "index"} for c in choice["delta"].get("tool_calls", [])]
                    finish = choice["finish_reason"] or finish
                if chunk.get("usage"):
                    usage = chunk["usage"]
                    chunk["prune_metadata"] = self.server.receipt(usage, cost=0)
                held.append(f"data: {json.dumps(chunk)}\n\n".encode())
                if "buffers_streams" not in self.server.bugs:
                    self._flush(held)
            self._flush(held)
            if finish:
                self.wfile.write(b"data: [DONE]\n\n")
                message = {"role": "assistant", "content": text or None, **({"tool_calls": calls} if calls else {})}
                self.server.cache[cache_key] = ("ollama", message, finish, usage)

    def _flush(self, held):
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # the client may hang up
            for piece in held:
                self.wfile.write(piece)
            self.wfile.flush()
        held.clear()

    def _anthropic_stream(self):
        events = [{"type": "message_start", "message": {"usage": {"input_tokens": 12}}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}},
                  {"type": "message_stop"}, {"type": "prune.receipt", "prune_metadata": self.server.receipt(USAGE)}]
        self._reply(200, "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events), "text/event-stream")

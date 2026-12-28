"""A fake Ollama server with fixed answers. Account B's Vault points at it, so B's calls cost nothing.

The model name decides the answer:
  mock-ok              "mock reply", 12 input tokens, 3 output tokens
  tokens-100-20        same text, but reports 100 input and 20 output tokens
  error-429            returns that HTTP status (any 4xx or 5xx)
  slow-3000            waits 3000 ms first (30 s at most)
  trickle-1500         streaming only: waits 1500 ms between the two pieces of text
  drop                 streaming only: sends one piece, then cuts the connection
  tool                 calls the tool get_weather with {"city": "Paris"} instead of answering
They combine, for example `slow-500-error-503`.

It speaks Ollama's own API (/api/chat) and Ollama's OpenAI-style one (/v1/chat/completions).

GET /_mock/requests?contains=TEXT (needs `Authorization: Bearer $PRUNE_MOCK_ADMIN_TOKEN`) counts recent model calls
whose body contains TEXT. Shield tests use it to prove that a blocked prompt never reached a provider.

Run: PRUNE_MOCK_ADMIN_TOKEN=... python -m mock_upstream.server      (port 11434, or $PORT)
Only the Python standard library is used, so it runs anywhere.
"""
import contextlib
import hmac
import json
import os
import re
import threading
import time
from collections import deque
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

REPLY = ["mock ", "reply"]
MAX_BODY = 2_000_000
TOOL_NAME, TOOL_ARGS = "get_weather", {"city": "Paris"}
MODELS = ["mock-ok", "tokens-100-20", "error-429", "error-500", "error-503", "slow-3000", "trickle-1500", "drop", "tool"]


def parse_model(model: str) -> dict:
    tokens = re.search(r"tokens-(\d{1,7})-(\d{1,7})", model)
    error = re.search(r"error-([45]\d\d)", model)
    slow = re.search(r"slow-(\d{1,6})", model)
    trickle = re.search(r"trickle-(\d{1,6})", model)
    return {
        "input": int(tokens[1]) if tokens else 12,
        "output": int(tokens[2]) if tokens else 3,
        "error": int(error[1]) if error else None,
        "delay": min(int(slow[1]) / 1000, 30) if slow else 0,
        "gap": min(int(trickle[1]) / 1000, 30) if trickle else 0,
        "drop": bool(re.search(r"\bdrop\b", model)),
        "tool": bool(re.search(r"\btool\b", model)),
    }


class MockServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, admin_token: str = ""):
        super().__init__(address, Handler)
        self.admin_token = admin_token
        self.seen: deque[tuple[str, str]] = deque(maxlen=500)  # (model, raw body)


class Handler(BaseHTTPRequestHandler):
    timeout = 60  # drop idle connections
    server: MockServer

    def log_message(self, *args):
        pass  # request lines and bodies stay out of the host's logs

    def _json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/_mock/requests":
            return self._requests(parse_qs(url.query))
        if url.path == "/api/tags":
            return self._json(200, {"models": [{"name": m, "model": m} for m in MODELS]})
        if url.path == "/api/version":
            return self._json(200, {"version": "0.0.0-prune-qa-mock"})
        if url.path == "/v1/models":
            return self._json(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in MODELS]})
        if url.path == "/":
            return self._json(200, {"status": "prune-qa mock upstream is running"})
        self._json(404, {"error": "not found"})

    do_HEAD = do_GET

    def _requests(self, query: dict) -> None:
        token = self.server.admin_token
        given = self.headers.get("Authorization", "")
        if not token or not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
            return self._json(401, {"error": "admin token required"})
        needle = query.get("contains", [""])[0]
        models = [model for model, body in list(self.server.seen) if needle in body]
        self._json(200, {"count": len(models), "models": models})

    def _read_body(self) -> bytes | None:
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            data = b""
            while size := int(self.rfile.readline(100).split(b";")[0], 16):
                if size < 0 or len(data) + size > MAX_BODY:
                    return None
                data += self.rfile.read(size)
                self.rfile.readline(10)
            return data
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if 0 <= length <= MAX_BODY else None

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/api/chat", "/v1/chat/completions"):
            return self._json(404, {"error": "not found"})
        try:
            raw = self._read_body()
        except ValueError:
            return self._json(400, {"error": "bad request framing"})
        if raw is None:
            return self._json(413, {"error": "request body too large"})
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("model"), str):
            return self._json(400, {"error": "expected a JSON object with a model name"})

        model = body["model"]
        # Stored re-encoded, so that a search for non-ASCII text works however the caller escaped it.
        self.server.seen.append((model, json.dumps(body, ensure_ascii=False)))
        plan = parse_model(model)
        time.sleep(plan["delay"])
        openai_style = path.startswith("/v1/")
        if plan["error"]:
            message = f"mock error {plan['error']}"
            return self._json(plan["error"], {"error": {"message": message, "type": "mock_error"} if openai_style else message})
        # Ollama's own API streams unless told not to; the OpenAI-style one is the other way round.
        stream = body.get("stream", not openai_style)
        # Some tests hang up on purpose.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            (self._openai if openai_style else self._ollama)(model, plan, stream)

    def _start_stream(self, content_type: str) -> None:
        # HTTP/1.0 style: no length, the end of the connection ends the body.
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()

    def _ollama(self, model: str, plan: dict, stream: bool) -> None:
        def message(content, done, **extra):
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            return {"model": model, "created_at": now, "message": {"role": "assistant", "content": content},
                    "done": done, **extra}

        final = {"done_reason": "stop", "total_duration": 5_000_000, "load_duration": 1_000_000,
                 "prompt_eval_count": plan["input"], "prompt_eval_duration": 1_000_000,
                 "eval_count": plan["output"], "eval_duration": 3_000_000}
        tool_message = message("", False)
        tool_message["message"]["tool_calls"] = [{"function": {"name": TOOL_NAME, "arguments": TOOL_ARGS}}]
        if not stream:
            if plan["tool"]:
                return self._json(200, {**tool_message, "done": True, **final})
            return self._json(200, message("".join(REPLY), True, **final))
        self._start_stream("application/x-ndjson")
        if plan["tool"]:
            self.wfile.write(json.dumps(tool_message).encode() + b"\n")
        for i, part in enumerate([] if plan["tool"] else REPLY):
            time.sleep(plan["gap"] if i else 0)
            self.wfile.write(json.dumps(message(part, False)).encode() + b"\n")
            self.wfile.flush()
            if plan["drop"]:
                return
        self.wfile.write(json.dumps(message("", True, **final)).encode() + b"\n")

    def _openai(self, model: str, plan: dict, stream: bool) -> None:
        base = {"id": "chatcmpl-mock", "created": int(time.time()), "model": model}
        usage = {"prompt_tokens": plan["input"], "completion_tokens": plan["output"],
                 "total_tokens": plan["input"] + plan["output"]}
        call = {"id": "call_mock", "type": "function",
                "function": {"name": TOOL_NAME, "arguments": json.dumps(TOOL_ARGS)}}
        finish = "tool_calls" if plan["tool"] else "stop"
        if not stream:
            reply = {"role": "assistant", "content": "".join(REPLY)}
            if plan["tool"]:
                reply = {"role": "assistant", "content": None, "tool_calls": [call]}
            choice = {"index": 0, "message": reply, "finish_reason": finish}
            return self._json(200, {**base, "object": "chat.completion", "choices": [choice], "usage": usage})

        def send(choices, **extra):
            chunk = {**base, "object": "chat.completion.chunk", "choices": choices, **extra}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()

        self._start_stream("text/event-stream")
        if plan["tool"]:
            delta = {"role": "assistant", "content": None, "tool_calls": [{"index": 0, **call}]}
            send([{"index": 0, "delta": delta, "finish_reason": None}])
        for i, part in enumerate([] if plan["tool"] else REPLY):
            time.sleep(plan["gap"] if i else 0)
            send([{"index": 0, "delta": {"role": "assistant", "content": part}, "finish_reason": None}])
            if plan["drop"]:
                return
        send([{"index": 0, "delta": {}, "finish_reason": finish}])
        send([], usage=usage)
        self.wfile.write(b"data: [DONE]\n\n")


def start(port: int = 0, admin_token: str = "", host: str = "127.0.0.1") -> tuple[MockServer, str]:
    """Run in a background thread, for the offline tests."""
    server = MockServer((host, port), admin_token)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://{host}:{server.server_address[1]}"


if __name__ == "__main__":
    port = int(os.getenv("PORT", "11434"))
    token = os.getenv("PRUNE_MOCK_ADMIN_TOKEN", "")
    print(f"Mock upstream on port {port}. Request log is {'on' if token else 'off (set PRUNE_MOCK_ADMIN_TOKEN)'}.", flush=True)
    MockServer(("0.0.0.0", port), token).serve_forever()

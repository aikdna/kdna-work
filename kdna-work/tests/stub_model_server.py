"""A deterministic, offline OpenAI-compatible model endpoint (test/evidence helper).

Why: proving the managed/standalone server really *runs* a scheduled task must not depend on a
real model, a network call, or a credential. This stub answers `/v1/chat/completions` (streaming
and non-streaming) with a canned assistant message, so the engine completes a turn with a
known result while everything stays local.

Use as a library (`StubModelServer().start()` → port) or as a script:

    python tests/stub_model_server.py --port 18999     # prints one JSON line, then serves
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

DEFAULT_REPLY = "stub-model: scheduled run completed (offline, deterministic)"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "kdna-work-stub-model"

    def log_message(self, *args: Any) -> None:  # keep pytest output clean
        pass

    # -- requests ---------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
        if self.path.rstrip("/") in {"/v1/health", "/health"}:
            self._json(200, {"status": "ok", "stub": True})
        else:
            self._json(404, {"error": {"message": f"unknown path {self.path}"}})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}
        stub = self.server.stub  # type: ignore[attr-defined]
        stub.requests.append({"path": self.path, "body": payload})

        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json(404, {"error": {"message": f"unsupported path {self.path}"}})
            return

        model = str(payload.get("model") or "stub-model")
        reply = stub.reply(payload) if callable(stub.reply) else stub.reply
        if payload.get("stream"):
            self._sse(model, reply, payload)
        else:
            self._json(
                200,
                {
                    "id": "chatcmpl-stub",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 11,
                        "completion_tokens": 7,
                        "total_tokens": 18,
                    },
                },
            )

    # -- helpers ---------------------------------------------------------------
    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, model: str, reply: str, payload: dict[str, Any]) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("connection", "keep-alive")
        self.end_headers()

        def chunk(payload_chunk: dict[str, Any]) -> None:
            self.wfile.write(f"data: {json.dumps(payload_chunk)}\n\n".encode("utf-8"))
            self.wfile.flush()

        base = {
            "id": "chatcmpl-stub",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
        }
        chunk({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": reply}, "finish_reason": None}]})
        chunk({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        if (payload.get("stream_options") or {}).get("include_usage"):
            # Usage arrives on a final chunk with an empty `choices` list.
            chunk({
                **base,
                "choices": [],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            })
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class StubModelServer:
    """A thread-hosted stub endpoint; `start()` returns the bound port."""

    def __init__(self, *, reply: str = DEFAULT_REPLY, port: int = 0) -> None:
        self.reply = reply
        self.requests: list[dict[str, Any]] = []
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port = int(port)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def start(self) -> int:
        server = ThreadingHTTPServer(("127.0.0.1", self.port), _Handler)
        server.daemon_threads = True
        server.stub = self  # type: ignore[attr-defined]
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(target=server.serve_forever, name="stub-model", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> "StubModelServer":
        self.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.stop()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="tests/stub_model_server.py")
    parser.add_argument("--port", type=int, default=0, help="0 = pick a free port")
    parser.add_argument("--reply", default=DEFAULT_REPLY)
    args = parser.parse_args(argv)
    stub = StubModelServer(reply=args.reply, port=args.port)
    port = stub.start()
    print(json.dumps({"stub_model_port": port, "base_url": stub.base_url}), flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stub.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

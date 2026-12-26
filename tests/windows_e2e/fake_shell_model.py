#!/usr/bin/env python3
"""A scripted OpenAI-compatible model for driving Quark end to end with no real model.

The user's message must start with "RUN: "; the rest is the command. The first answer calls
run_shell with it; once the tool result is back, the answer repeats it between markers, so a
script can read what the command printed from `quark chat --json`'s output either way.

    python tests/windows_e2e/fake_shell_model.py --port 8765
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _text(content) -> str:
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def answer(messages: list[dict]) -> dict:
    last = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    user = _text(messages[last].get("content")) if last >= 0 else ""
    command = user.split("RUN:", 1)[1].strip() if "RUN:" in user else "echo no command"
    results = [m for m in messages[last + 1:] if m.get("role") == "tool"]
    if results:
        return {"role": "assistant", "content": "RESULT<<<" + _text(results[-1].get("content")) + ">>>RESULT"}
    call = {"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
            "function": {"name": "run_shell", "arguments": json.dumps({"command": command})}}
    return {"role": "assistant", "content": None, "tool_calls": [call]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _json(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "fake", "object": "model", "owned_by": "test"}]})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        message = answer(request.get("messages") or [])
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if not request.get("stream"):
            self._json({"id": "x", "object": "chat.completion", "created": int(time.time()), "model": "fake",
                        "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def chunk(delta: dict, reason=None) -> None:
            payload = {"id": "x", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake",
                       "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())

        chunk({"role": "assistant", "content": ""})
        if message.get("tool_calls"):
            call = message["tool_calls"][0]
            chunk({"tool_calls": [{"index": 0, "id": call["id"], "type": "function",
                                   "function": {"name": "run_shell", "arguments": call["function"]["arguments"]}}]})
        else:
            chunk({"content": message["content"]})
        chunk({}, finish)
        payload = {"id": "x", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake", "choices": [], "usage": usage}
        self.wfile.write(f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n".encode())
        self.wfile.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()

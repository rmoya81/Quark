"""A scripted OpenAI-compatible endpoint for the extension's end-to-end test (no API key).

    python test/e2e/mock_provider.py 8767

Every request is answered from the conversation so far:
1. read hello.py
2. edit it ("Hello" -> "Hello, world")
3. if the user mentioned "run": ask for the shell tool if hidden, then run `python3 hello.py`
4. a short Markdown answer.
"""

from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8767

ANSWER = """Done. I changed the greeting in **`hello.py`**:

```python
print("Hello, world")
```

| File | Change |
| --- | --- |
| hello.py | greeting |
"""


def chunk(delta: dict, finish: str | None = None) -> bytes:
    return f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]})}\n\n".encode()


def call(name: str, arguments: dict, call_id: str) -> bytes:
    return chunk({"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                  "function": {"name": name, "arguments": json.dumps(arguments)}}]})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps({"data": [{"id": "mock-large"}, {"id": "mock-small"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request["messages"]
        start = max(i for i, m in enumerate(messages) if m["role"] == "user")
        user = messages[start]
        text = user["content"] if isinstance(user["content"], str) else " ".join(
            p.get("text", "") for p in user["content"] if isinstance(p, dict))
        done = [m for m in messages[start:] if m["role"] == "assistant" for c in (m.get("tool_calls") or [])]
        names = [c["function"]["name"] for m in messages[start:] if m["role"] == "assistant" for c in (m.get("tool_calls") or [])]
        tools = {t["function"]["name"] for t in request.get("tools", [])}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def write(data: bytes, pause: float = 0.0):
            self.wfile.write(data)
            self.wfile.flush()
            if pause:
                time.sleep(pause)

        n = len(done)
        if "read_file" not in names:
            for word in "I'll read the file before changing it.".split():
                write(chunk({"reasoning_content": word + " "}), 0.02)
            write(call("read_file", {"path": "hello.py"}, f"c{n}"))
            write(chunk({}, "tool_calls"))
        elif "edit_file" not in names:
            write(call("edit_file", {"path": "hello.py", "old_text": 'print("Hello")', "new_text": 'print("Hello, world")'}, f"c{n}"))
            write(chunk({}, "tool_calls"))
        elif "run" in text.lower() and "run_shell" not in names and "run_shell" not in tools and "request_tools" in tools and "request_tools" not in names:
            write(call("request_tools", {"topics": ["shell"]}, f"c{n}"))
            write(chunk({}, "tool_calls"))
        elif "run" in text.lower() and "run_shell" not in names and "run_shell" in tools:
            write(call("run_shell", {"command": "python3 hello.py"}, f"c{n}"))
            write(chunk({}, "tool_calls"))
        else:
            for i in range(0, len(ANSWER), 8):
                write(chunk({"content": ANSWER[i:i + 8]}), 0.01)
            write(chunk({}, "stop"))
        write(f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 3000 + 500 * len(messages), 'completion_tokens': 80}})}\n\ndata: [DONE]\n\n".encode())


if __name__ == "__main__":
    print(f"Mock provider on http://127.0.0.1:{PORT}/v1", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

"""A scripted OpenAI-compatible endpoint, for trying the desktop UI without an API key.

    python desktop/scripts/mock_provider.py &
    QUARK_PROVIDER=custom QUARK_BASE_URL=http://127.0.0.1:8766/v1 CUSTOM_API_KEY=x ...

Each user message gets: some reasoning, a list_dir and a read_file call, then a streamed
Markdown answer with a code block. Messages containing "shell" also run `git status` through
run_shell, so approvals can be tried. Messages containing "long" think and answer slowly and at
length (about 10 s of reasoning, then 30 s of answer), to watch the chat follow a live answer.
Standard library only.
"""

from __future__ import annotations

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("QUARK_MOCK_PORT", "8766"))

DOWNLOAD_TEXT = "# Informe\n\nDescargado desde Quark en el móvil.\n"

ANSWER = """Here's how this project is laid out:

- **`quark/agent.py`** runs a turn: it calls the model, executes the tools it asks for and loops until there's a final answer.
- **`quark/tools/`** holds the tools (`read_file`, `edit_file`, `run_shell`, …), each confined to the workspace.
- **`quark/server.py`** is what this window talks to.

A minimal turn looks like this:

```python
agent = build_agent(args)
answer = agent.step("Explain this repo", on_delta=print)
```

| Part | Lines |
| --- | ---: |
| agent | 381 |
| tools | 2,100 |

Want me to go deeper into any of them?"""


def chunk(delta: dict, finish: str | None = None) -> bytes:
    payload = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return f"data: {json.dumps(payload)}\n\n".encode()


def tool_call(index: int, name: str, arguments: dict, call_id: str) -> bytes:
    return chunk(
        {"tool_calls": [{"index": index, "id": call_id, "type": "function",
                         "function": {"name": name, "arguments": json.dumps(arguments)}}]}
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps({"data": [{"id": "mock-large", "context_window": 200000}, {"id": "mock-small", "context_window": 32000}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request["messages"]
        last = messages[-1]
        user = next(m for m in reversed(messages) if m["role"] == "user")
        user_text = user["content"] if isinstance(user["content"], str) else user["content"][0]["text"]
        tools_done = sum(1 for m in messages[messages.index(user):] if m["role"] == "tool")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        out = self.wfile
        tool_names = {t["function"]["name"] for t in request.get("tools", [])}

        def write(data: bytes, pause: float = 0.0):
            out.write(data)
            out.flush()
            if pause:
                time.sleep(pause)

        slow = "long" in user_text
        if "file to download" in user_text and tools_done == 0:
            # The Android app's download test (DownloadTest.kt): one file written, then the answer.
            write(tool_call(0, "write_file", {"path": "docs/informe-descarga.md", "content": DOWNLOAD_TEXT}, "c5"))
            write(chunk({}, "tool_calls"))
        elif last["role"] == "user" and slow:
            for n in range(1, 61):
                write(chunk({"reasoning_content": f"Step {n}: looking at another part of the project before answering.\n"}), 0.18)
            write(tool_call(0, "list_dir", {"path": "."}, "c1"))
            write(chunk({}, "tool_calls"))
        elif last["role"] == "user":
            for word in "The user wants an overview. I'll look at the layout first, then the core loop.".split(" "):
                write(chunk({"reasoning_content": word + " "}), 0.03)
            write(tool_call(0, "list_dir", {"path": "."}, "c1"))
            write(tool_call(1, "read_file", {"path": "README.md"}, "c2"))
            write(chunk({}, "tool_calls"))
        elif "shell" in user_text and tools_done < 3 and "run_shell" in tool_names:
            write(tool_call(0, "run_shell", {"command": "git status --short"}, "c3"))
            write(chunk({}, "tool_calls"))
        elif "shell" in user_text and tools_done < 3 and "request_tools" in tool_names:
            write(tool_call(0, "request_tools", {"topics": ["shell"]}, "c4"))
            write(chunk({}, "tool_calls"))
        elif slow:
            text = "\n\n".join([ANSWER] * 5)
            for i in range(0, len(text), 12):
                write(chunk({"content": text[i : i + 12]}), 0.1)
            write(chunk({}, "stop"))
        else:
            for i in range(0, len(ANSWER), 6):
                write(chunk({"content": ANSWER[i : i + 6]}), 0.012)
            write(chunk({}, "stop"))
        usage = {"choices": [], "usage": {"prompt_tokens": 5200 + 900 * len(messages), "completion_tokens": 240}}
        write(f"data: {json.dumps(usage)}\n\ndata: [DONE]\n\n".encode())


if __name__ == "__main__":
    print(f"Mock provider on http://127.0.0.1:{PORT}/v1")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

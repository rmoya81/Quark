#!/usr/bin/env python3
"""A scripted, OpenAI-compatible model server for testing the benchmark harness.

It costs nothing and needs no GPU: instead of thinking, it recognises which task the agent
was given (by the task's prompt), applies that task's reference solution with the agent's own
shell tool, runs the tests, and answers. So a harness run against it should solve every task,
for every agent, which checks the whole chain end to end: each agent's command line, its
config for a custom OpenAI-compatible endpoint, the metrics the runner reads, and the grader.

    python bench/fake_model.py --port 8765 --log /tmp/fake-requests.jsonl

Every request is logged (one JSON line: the model name the agent asked for, how many messages
and tools it sent, and its size). Give each agent a different model name, such as fake-quark,
fake-pi and fake-opencode, to tell their requests apart; `bench/estimate.py` reads the log.

It speaks `POST /v1/chat/completions` (streaming or not) and `GET /v1/models`.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import tarfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
TASKS_DIR = BENCH_DIR / "tasks"
SHELL_TOOLS = ("run_shell", "bash", "shell", "exec_command", "execute_command")
GOAL_TOOL = "goal"  # Quark's Momentum mode
TEST_COMMAND = "python -m pytest -q"


def load_tasks() -> dict[str, dict]:
    tasks = {}
    for folder in sorted(TASKS_DIR.iterdir()):
        prompt = folder / "prompt.md"
        solution = folder / "solution"
        if prompt.is_file() and solution.is_dir():
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
                for path in sorted(solution.rglob("*")):
                    if path.is_file():
                        tar.add(path, arcname=str(path.relative_to(solution)))
            tasks[folder.name] = {
                "prompt": prompt.read_text(encoding="utf-8").strip(),
                "archive": base64.b64encode(buffer.getvalue()).decode(),
            }
    return tasks


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def find_task(messages: list[dict], tasks: dict[str, dict]) -> str | None:
    for message in messages:
        if message.get("role") != "user":
            continue
        text = _text(message.get("content"))
        for name, task in tasks.items():
            if task["prompt"][:120] in text:
                return name
    return None


def tool_index(tools: list[dict]) -> dict[str, dict]:
    index = {}
    for tool in tools or []:
        function = tool.get("function") or tool
        if function.get("name"):
            index[function["name"]] = function.get("parameters") or {}
    return index


def shell_arguments(schema: dict, command: str) -> dict:
    """`command` plus a placeholder for any other required field (OpenCode wants a description)."""
    properties = schema.get("properties") or {}
    key = next((k for k in ("command", "cmd", "script") if k in properties), "command")
    arguments: dict = {key: command}
    for name in schema.get("required") or []:
        if name in arguments:
            continue
        kind = (properties.get(name) or {}).get("type")
        arguments[name] = 120000 if kind in ("integer", "number") else ("Run a benchmark step" if kind == "string" else None)
    return {k: v for k, v in arguments.items() if v is not None}


def apply_command(archive: str) -> str:
    return (
        'python -c "import base64,io,tarfile;'
        f"tarfile.open(fileobj=io.BytesIO(base64.b64decode('{archive}'))).extractall('.')\""
    )


def plan(task: str | None, tools: dict[str, dict], tasks: dict[str, dict]) -> list[tuple[str, dict] | str]:
    """The scripted steps: (tool, arguments) for a call, a string for the final answer."""
    if task is None:
        # A side agent (subagent) or something we don't know: answer without tools.
        return ["Done. The parent agent's task is handled there."]
    shell = next((name for name in SHELL_TOOLS if name in tools), None)
    if shell is None:
        return [f"I can't work on {task}: no shell tool among {sorted(tools)}."]
    steps: list[tuple[str, dict] | str] = []
    if GOAL_TOOL in tools:
        steps.append((GOAL_TOOL, {"criteria": ["The reported problems are fixed", "Every test passes"], "check": TEST_COMMAND}))
    steps.append((shell, shell_arguments(tools[shell], apply_command(tasks[task]["archive"]))))
    steps.append((shell, shell_arguments(tools[shell], TEST_COMMAND)))
    if GOAL_TOOL in tools:
        steps.append((GOAL_TOOL, {"done": [1, 2]}))
    steps.append(f"Fixed {task} and ran the tests: everything passes.")
    return steps


def calls_made(messages: list[dict]) -> int:
    return sum(len(m.get("tool_calls") or []) for m in messages if m.get("role") == "assistant")


def prompt_text(request: dict) -> str:
    """The request as a prompt cache sees it: tools first, then the messages, in order."""
    tools = json.dumps(request.get("tools") or [], sort_keys=True)
    return tools + "".join(json.dumps(m, sort_keys=True) for m in request.get("messages") or [])


def common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    step = 4096
    while i < n and a[i : i + step] == b[i : i + step]:
        i += step
    while i < n and a[i] == b[i]:
        i += 1
    return min(i, n)


class Handler(BaseHTTPRequestHandler):
    server_version = "fake-model/1"
    tasks: dict[str, dict] = {}
    # Previous request of each conversation (model + first user message), to act like a prompt
    # cache: the part of a request that repeats the previous one exactly is reported as cached.
    previous: dict[str, str] = {}
    log_path: Path | None = None
    lock = threading.Lock()

    def log_message(self, format, *args):  # quiet
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            names = ["fake", "fake-quark", "fake-quark-momentum", "fake-pi", "fake-opencode"]
            self._json(200, {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "bench"} for n in names]})
        elif self.path.rstrip("/").endswith("/health"):
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": {"message": f"no route {self.path}"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._log({"path": self.path, "unsupported": True, "bytes": len(raw)})
            self._json(404, {"error": {"message": f"only /v1/chat/completions is supported, not {self.path}"}})
            return
        request = json.loads(raw or b"{}")
        messages = request.get("messages") or []
        tools = tool_index(request.get("tools") or [])
        task = find_task(messages, self.tasks)
        steps = plan(task, tools, self.tasks)
        made = calls_made(messages)
        # Each tool step is one call; once they're all made, answer with the final text.
        tool_steps = [s for s in steps if not isinstance(s, str)]
        step = tool_steps[made] if made < len(tool_steps) else next(s for s in steps if isinstance(s, str))

        system = sum(len(_text(m.get("content"))) for m in messages if m.get("role") in ("system", "developer"))
        prompt_tokens = max(1, len(raw) // 4)
        first_user = next((_text(m.get("content"))[:200] for m in messages if m.get("role") == "user"), "")
        key = f"{request.get('model')}|{len(tools)}|{first_user}"
        text_now = prompt_text(request)
        with self.lock:
            before = self.previous.get(key)
            self.previous[key] = text_now
        kept = common_prefix(before, text_now) if before else 0
        cached_tokens = min(prompt_tokens, kept // 4)
        completion_tokens = 20 if isinstance(step, str) else max(5, len(json.dumps(step[1])) // 4)
        self._log(
            {
                "model": request.get("model"),
                "task": task,
                "messages": len(messages),
                "tools": len(tools),
                "tool_names": sorted(tools),
                "bytes": len(raw),
                "system_chars": system,
                "tools_chars": len(json.dumps(request.get("tools") or [])),
                "stream": bool(request.get("stream")),
                "max_tokens": request.get("max_tokens") or request.get("max_completion_tokens"),
                "answer": "text" if isinstance(step, str) else step[0],
                # Share of the previous request this one repeats from the start (1.0 = a prompt
                # cache can reuse all of it; lower = something early in the prompt changed).
                "prefix_kept": round(kept / len(before), 3) if before else None,
            }
        )

        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "prompt_tokens_details": {"cached_tokens": cached_tokens},
        }
        if isinstance(step, str):
            message = {"role": "assistant", "content": step}
            finish = "stop"
        else:
            call = {"id": "call_" + uuid.uuid4().hex[:12], "type": "function", "function": {"name": step[0], "arguments": json.dumps(step[1])}}
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
            finish = "tool_calls"
        model = request.get("model") or "fake"
        if request.get("stream"):
            self._stream(model, message, finish, usage)
        else:
            self._json(
                200,
                {
                    "id": "chatcmpl-" + uuid.uuid4().hex[:12],
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                },
            )

    def _stream(self, model: str, message: dict, finish: str, usage: dict) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        ident, created = "chatcmpl-" + uuid.uuid4().hex[:12], int(time.time())

        def chunk(delta: dict, finish_reason=None, extra: dict | None = None) -> None:
            payload = {
                "id": ident,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
                **(extra or {}),
            }
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())

        chunk({"role": "assistant", "content": ""})
        if message.get("tool_calls"):
            for i, call in enumerate(message["tool_calls"]):
                chunk({"tool_calls": [{"index": i, "id": call["id"], "type": "function", "function": {"name": call["function"]["name"], "arguments": ""}}]})
                chunk({"tool_calls": [{"index": i, "function": {"arguments": call["function"]["arguments"]}}]})
        else:
            chunk({"content": message["content"]})
        chunk({}, finish)
        # Usage last, with no choices, as OpenAI sends it for stream_options.include_usage.
        payload = {"id": ident, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [], "usage": usage}
        self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _log(self, entry: dict) -> None:
        if not self.log_path:
            return
        entry = {"time": round(time.time(), 3), **entry}
        with self.lock, open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--log", default=None, help="Append one JSON line per request to this file.")
    args = parser.parse_args()
    Handler.tasks = load_tasks()
    Handler.log_path = Path(args.log) if args.log else None
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"fake model on http://{args.host}:{args.port}/v1 with {len(Handler.tasks)} tasks", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

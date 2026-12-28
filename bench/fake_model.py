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

It speaks the three APIs the agents use, streaming or not: OpenAI chat completions
(`POST /v1/chat/completions`: Quark, pi, OpenCode), OpenAI responses (`POST /v1/responses`:
Codex) and Anthropic messages (`POST /v1/messages`: Claude Code), plus `GET /v1/models`.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import tarfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
TASKS_DIR = BENCH_DIR / "tasks"
SHELL_TOOLS = ("run_shell", "bash", "Bash", "shell", "exec_command", "execute_command")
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
        steps.append((GOAL_TOOL, {"check": TEST_COMMAND}))
    steps.append((shell, shell_arguments(tools[shell], apply_command(tasks[task]["archive"]))))
    steps.append((shell, shell_arguments(tools[shell], TEST_COMMAND)))
    if "done" in (tools.get(GOAL_TOOL) or {}).get("properties", {}):
        # Momentum's default: say it's done; Quark checks and ends the task with these words.
        steps.append((GOAL_TOOL, {"done": f"Fixed {task} and ran the tests: everything passes."}))
    steps.append(f"Fixed {task} and ran the tests: everything passes.")
    return steps


def proof_asked(messages: list[dict]) -> dict | None:
    """Momentum's list of requirements still without proof, if the last message is one: the
    arguments of a goal call that answers each. A script can't write a test per rule, so it says
    so with n/a; Quark accepts that (the check still has to pass), which is all the harness needs."""
    last = messages[-1] if messages else {}
    content = _text(last.get("content")) if last.get("role") == "user" else ""
    if not content.startswith("[Momentum]") or "proof" not in content:
        return None
    numbers = re.findall(r"(?m)^R?(\d+)\. ", content)
    return {"proof": {f"R{n}": "n/a: scripted model, the reference solution's tests cover it" for n in numbers}} if numbers else None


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


def normalize(api: str, request: dict) -> tuple[list[dict], list[dict], int]:
    """(messages, tools, tool calls already made) in chat-completions terms, whatever the API.

    Only what the script needs: user/system text to find the task, the tool schemas, and how
    many tool calls the assistant has made so far in this conversation."""
    if api == "chat":
        messages = request.get("messages") or []
        return messages, request.get("tools") or [], calls_made(messages)
    if api == "responses":
        messages, made = [], 0
        if request.get("instructions"):
            messages.append({"role": "system", "content": request["instructions"]})
        items = request.get("input") or []
        if isinstance(items, str):
            items = [{"type": "message", "role": "user", "content": items}]
        for item in items:
            kind = item.get("type") or ("message" if item.get("role") else "")
            if kind == "message":
                role = "system" if item.get("role") == "developer" else item.get("role")
                messages.append({"role": role, "content": _text(item.get("content"))})
            elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
                made += 1
        tools = [t for t in request.get("tools") or [] if t.get("type") == "function"]
        return messages, tools, made
    # Anthropic messages: system apart, tool_use blocks in assistant turns.
    system = request.get("system")
    messages = [{"role": "system", "content": _text(system)}] if system else []
    made = 0
    for message in request.get("messages") or []:
        content = message.get("content")
        if message.get("role") == "assistant" and isinstance(content, list):
            made += sum(1 for block in content if isinstance(block, dict) and block.get("type") == "tool_use")
        messages.append({"role": message.get("role"), "content": _text(content)})
    tools = [{"name": t.get("name"), "parameters": t.get("input_schema") or {}} for t in request.get("tools") or [] if t.get("name")]
    return messages, tools, made


def api_of(path: str) -> str | None:
    path = path.split("?", 1)[0].rstrip("/")
    if path.endswith("/chat/completions"):
        return "chat"
    if path.endswith("/responses"):
        return "responses"
    if path.endswith("/messages"):
        return "messages"
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "fake-model/1"
    tasks: dict[str, dict] = {}
    # Previous request of each conversation (model + first user message), to act like a prompt
    # cache: the part of a request that repeats the previous one exactly is reported as cached.
    previous: dict[str, str] = {}
    log_path: Path | None = None
    lock = threading.Lock()
    limit_after: int | None = None  # answer 429 after this many model requests, like a plan's usage limit
    served = 0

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
            names = ["fake", "fake-quark", "fake-quark-momentum", "fake-pi", "fake-opencode", "fake-codex", "fake-claude-code"]
            self._json(200, {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "bench"} for n in names]})
        elif self.path.rstrip("/").endswith("/health"):
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": {"message": f"no route {self.path}"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        api = api_of(self.path)
        if self.path.split("?", 1)[0].rstrip("/").endswith("/count_tokens"):
            self._json(200, {"input_tokens": max(1, len(raw) // 4)})
            return
        if api is None:
            self._log({"path": self.path, "unsupported": True, "bytes": len(raw)})
            self._json(404, {"error": {"message": f"no route {self.path}"}})
            return
        with self.lock:
            Handler.served += 1
            over = self.limit_after is not None and Handler.served > self.limit_after
        if over:
            self._json(429, {"error": {"message": "you have reached your session usage limit"}})
            return
        request = json.loads(raw or b"{}")
        messages, tool_list, made = normalize(api, request)
        tools = tool_index(tool_list)
        task = find_task(messages, self.tasks)
        steps = plan(task, tools, self.tasks)
        # Each tool step is one call; once they're all made, answer with the final text.
        tool_steps = [s for s in steps if not isinstance(s, str)]
        step = tool_steps[made] if made < len(tool_steps) else next(s for s in steps if isinstance(s, str))
        asked = proof_asked(messages) if GOAL_TOOL in tools and task is not None else None
        if asked is not None:
            step = (GOAL_TOOL, asked)

        system = sum(len(_text(m.get("content"))) for m in messages if m.get("role") in ("system", "developer"))
        prompt_tokens = max(1, len(raw) // 4)
        first_user = next((_text(m.get("content"))[:200] for m in messages if m.get("role") == "user"), "")
        key = f"{request.get('model')}|{len(tools)}|{first_user}"
        text_now = prompt_text({"tools": tool_list, "messages": messages}) if api != "chat" else prompt_text(request)
        with self.lock:
            before = self.previous.get(key)
            self.previous[key] = text_now
        kept = common_prefix(before, text_now) if before else 0
        cached_tokens = min(prompt_tokens, kept // 4)
        completion_tokens = 20 if isinstance(step, str) else max(5, len(json.dumps(step[1])) // 4)
        self._log(
            {
                "model": request.get("model"),
                "api": api,
                "task": task,
                "messages": len(messages),
                "tools": len(tools),
                "tool_names": sorted(tools),
                "bytes": len(raw),
                "system_chars": system,
                "tools_chars": len(json.dumps(request.get("tools") or [])),
                "stream": bool(request.get("stream")),
                "max_tokens": request.get("max_tokens") or request.get("max_completion_tokens") or request.get("max_output_tokens"),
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
        if api == "responses":
            self._responses(model, step, prompt_tokens, cached_tokens, completion_tokens, bool(request.get("stream")))
            return
        if api == "messages":
            self._messages(model, step, prompt_tokens, cached_tokens, completion_tokens, bool(request.get("stream")))
            return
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

    def _sse(self, events: list[tuple[str | None, dict]]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for name, payload in events:
            head = f"event: {name}\n" if name else ""
            self.wfile.write(f"{head}data: {json.dumps(payload)}\n\n".encode())
        self.wfile.flush()

    def _responses(self, model: str, step, prompt: int, cached: int, output: int, stream: bool) -> None:
        """OpenAI responses API (Codex)."""
        ident = "resp_" + uuid.uuid4().hex[:16]
        if isinstance(step, str):
            item = {"type": "message", "id": "msg_" + uuid.uuid4().hex[:12], "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": step, "annotations": []}]}
        else:
            item = {"type": "function_call", "id": "fc_" + uuid.uuid4().hex[:12], "call_id": "call_" + uuid.uuid4().hex[:12],
                    "name": step[0], "arguments": json.dumps(step[1]), "status": "completed"}
        usage = {"input_tokens": prompt, "input_tokens_details": {"cached_tokens": cached}, "output_tokens": output,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": prompt + output}
        response = {"id": ident, "object": "response", "created_at": int(time.time()), "model": model, "status": "completed",
                    "output": [item], "usage": usage}
        if not stream:
            self._json(200, response)
            return
        started = {**response, "status": "in_progress", "output": [], "usage": None}
        events: list[tuple[str | None, dict]] = [
            ("response.created", {"type": "response.created", "response": started}),
            ("response.output_item.added", {"type": "response.output_item.added", "output_index": 0, "item": {**item, "status": "in_progress"}}),
        ]
        if item["type"] == "message":
            events.append(("response.output_text.delta", {"type": "response.output_text.delta", "item_id": item["id"], "output_index": 0, "content_index": 0, "delta": step}))
        else:
            events.append(("response.function_call_arguments.delta", {"type": "response.function_call_arguments.delta", "item_id": item["id"], "output_index": 0, "delta": item["arguments"]}))
        events.append(("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}))
        events.append(("response.completed", {"type": "response.completed", "response": response}))
        self._sse(events)

    def _messages(self, model: str, step, prompt: int, cached: int, output: int, stream: bool) -> None:
        """Anthropic messages API (Claude Code). input_tokens there excludes the cache hits."""
        ident = "msg_" + uuid.uuid4().hex[:16]
        if isinstance(step, str):
            block = {"type": "text", "text": step}
            stop = "end_turn"
        else:
            block = {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:16], "name": step[0], "input": step[1]}
            stop = "tool_use"
        usage = {"input_tokens": prompt - cached, "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0, "output_tokens": output}
        message = {"id": ident, "type": "message", "role": "assistant", "model": model, "content": [block],
                   "stop_reason": stop, "stop_sequence": None, "usage": usage}
        if not stream:
            self._json(200, message)
            return
        start = {**message, "content": [], "stop_reason": None, "usage": {**usage, "output_tokens": 1}}
        if block["type"] == "text":
            opening, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": step}
        else:
            opening = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(step[1])}
        self._sse([
            ("message_start", {"type": "message_start", "message": start}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": opening}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": output}}),
            ("message_stop", {"type": "message_stop"}),
        ])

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
    parser.add_argument("--limit-after", type=int, default=None, help="Answer 429 after this many model requests (to test stopping at a usage limit).")
    args = parser.parse_args()
    Handler.tasks = load_tasks()
    Handler.log_path = Path(args.log) if args.log else None
    Handler.limit_after = args.limit_after
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"fake model on http://{args.host}:{args.port}/v1 with {len(Handler.tasks)} tasks", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

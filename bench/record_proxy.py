#!/usr/bin/env python3
"""Record every request an agent sends to the model server, and what it used.

Sits between the agents and the real server and forwards everything (streaming too). It
understands the three APIs the benchmark's agents use: OpenAI chat completions (Quark, pi,
OpenCode), OpenAI responses (Codex) and Anthropic messages (Claude Code). For each model
request it appends one JSON line with the usage the server reported, read the same way for
every agent, so the benchmark can count requests and tokens from one place:

    python bench/record_proxy.py --upstream http://localhost:11434/v1 --port 8790 --log requests.jsonl
    # point the agents at http://127.0.0.1:8790/v1 (Claude Code: http://127.0.0.1:8790)
    python bench/record_proxy.py --analyze requests.jsonl

`--max-output N` gives every request the same output limit, whatever the agent asked for
(Codex has no setting for it), so no agent gets more room to think than another.
`--bodies` also logs each full request (whole conversations: keep that log private; it is
what `--analyze` needs). API keys are never logged.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "content-length", "host", "accept-encoding"}


def api_of(path: str) -> str | None:
    path = path.split("?", 1)[0].rstrip("/")
    if path.endswith("/chat/completions"):
        return "chat"
    if path.endswith("/responses"):
        return "responses"
    if path.endswith("/messages"):
        return "messages"
    return None


def cap_output(api: str, payload: dict, limit: int) -> dict:
    """The same output limit for every request, in each API's own field."""
    if api == "chat":
        payload.pop("max_completion_tokens", None)
        payload["max_tokens"] = limit
    elif api == "responses":
        payload["max_output_tokens"] = limit
    elif api == "messages":
        payload["max_tokens"] = limit
        thinking = payload.get("thinking")
        if isinstance(thinking, dict) and int(thinking.get("budget_tokens") or 0) >= limit:
            thinking["budget_tokens"] = max(1024, limit - 1024)
    return payload


class Usage:
    """Reads usage and stop reason from a response or its stream events, in any of the APIs.

    input = every prompt token (cache hits included); cached = the part served from the cache."""

    def __init__(self, api: str):
        self.api = api
        self.input = self.cached = self.output = None
        self.stop = None
        self.seen = False

    def feed(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        if self.api == "chat":
            usage = event.get("usage")
            if usage:
                self.seen = True
                self.input = int(usage.get("prompt_tokens") or 0)
                details = usage.get("prompt_tokens_details") or {}
                self.cached = int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0)
                self.output = int(usage.get("completion_tokens") or 0)
            for choice in event.get("choices") or []:
                self.stop = choice.get("finish_reason") or self.stop
        elif self.api == "responses":
            response = event.get("response") if "response" in event else event
            if not isinstance(response, dict):
                return
            usage = response.get("usage")
            if usage:
                self.seen = True
                self.input = int(usage.get("input_tokens") or 0)
                self.cached = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
                self.output = int(usage.get("output_tokens") or 0)
            status = response.get("status")
            if status in ("completed", "incomplete", "failed"):
                reason = (response.get("incomplete_details") or {}).get("reason")
                self.stop = "length" if reason == "max_output_tokens" else (reason or status)
        else:
            message = event.get("message") if event.get("type") == "message_start" else event
            usage = (message or {}).get("usage")
            if usage:
                self.seen = True
                fresh = usage.get("input_tokens")
                read = usage.get("cache_read_input_tokens")
                created = usage.get("cache_creation_input_tokens")
                if fresh is not None or read is not None:
                    self.cached = int(read or 0)
                    self.input = int(fresh or 0) + self.cached + int(created or 0)
                if usage.get("output_tokens") is not None:
                    self.output = int(usage["output_tokens"])
            reason = (event.get("delta") or {}).get("stop_reason") or (message or {}).get("stop_reason")
            if reason:
                self.stop = "length" if reason == "max_tokens" else reason


class Proxy(BaseHTTPRequestHandler):
    upstream = ""
    log_path: Path | None = None
    bodies = False
    max_output: int | None = None
    lock = threading.Lock()
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # quiet
        pass

    def _forward(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        path = self.path
        api = api_of(path) if method == "POST" else None
        payload = None
        if api and body:
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            if payload is not None and self.max_output:
                body = json.dumps(cap_output(api, payload, self.max_output)).encode()
        # The agents call <base>/chat/completions with base = our /v1: map onto the upstream base.
        # Other paths (Ollama's native /api/...) go to the server's root.
        base = self.upstream.rstrip("/")
        if path.startswith("/v1"):
            url = base + path[len("/v1") :]
        else:
            url = (base[: -len("/v1")] if base.endswith("/v1") else base) + path
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        started = time.time()
        error = None
        try:
            response = urllib.request.urlopen(request, timeout=3600)
        except urllib.error.HTTPError as exc:
            response = exc
        except (urllib.error.URLError, OSError) as exc:
            error = str(exc)
            response = None
        if response is None:
            message = json.dumps({"error": {"message": f"proxy: upstream unreachable: {error}"}}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)
            status = 502
            usage = Usage(api or "chat")
        else:
            status = response.status if hasattr(response, "status") else response.code
            self.send_response(status)
            for key, value in response.headers.items():
                if key.lower() not in HOP_HEADERS:
                    self.send_header(key, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            usage = Usage(api or "chat")
            tail = b""
            streaming = "event-stream" in (response.headers.get("Content-Type") or "")
            try:
                while True:
                    chunk = response.readline() if streaming else response.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
                    if chunk.startswith(b"data:"):
                        data = chunk[5:].strip()
                        if data and data != b"[DONE]":
                            try:
                                usage.feed(json.loads(data))
                            except ValueError:
                                pass
                    elif not streaming:
                        tail += chunk
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError) as exc:
                error = f"agent hung up: {exc}"
            if not usage.seen and tail:
                try:
                    usage.feed(json.loads(tail))
                except ValueError:
                    pass
            if status >= 400 and tail:
                error = tail[:500].decode("utf-8", "replace")
        if api and self.log_path:
            entry = {
                "time": round(started, 3),
                "seconds": round(time.time() - started, 2),
                "api": api,
                "model": (payload or {}).get("model"),
                "status": status,
                "input": usage.input,
                "cached": usage.cached,
                "output": usage.output,
                "stop": usage.stop,
                "bytes": len(body or b""),
                **({"error": error} if error else {}),
                **({"request": payload} if self.bodies else {}),
            }
            with self.lock, open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def do_POST(self):
        self._forward("POST")

    def do_GET(self):
        self._forward("GET")


# --- analysis -----------------------------------------------------------------------


def _first_user(messages: list[dict]) -> str:
    for m in messages:
        if m.get("role") == "user":
            content = m.get("content")
            return (content if isinstance(content, str) else json.dumps(content))[:200]
    return ""


def _parts(request: dict) -> list[tuple[str, str]]:
    """The request in prompt order, as (label, text): what a prefix cache compares."""
    parts = [("tools", json.dumps(request.get("tools") or [], sort_keys=True))]
    for i, m in enumerate(request.get("messages") or []):
        parts.append((f"message {i} ({m.get('role')})", json.dumps(m, sort_keys=True)))
    return parts


def _diff_field(before: str, after: str) -> str:
    """Which keys of a message differ (for a short explanation)."""
    try:
        a, b = json.loads(before), json.loads(after)
    except ValueError:
        return ""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return ""
    keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    return ", ".join(keys)


def analyze(path: Path) -> int:
    conversations: dict[str, list[dict]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        request = entry.get("request")
        if not request:
            continue
        messages = request.get("messages") or []
        names = sorted((t.get("function") or t).get("name", "") for t in request.get("tools") or [])
        key = f"{request.get('model')} | {len(names)} tools | {_first_user(messages)[:60]!r}"
        conversations[key].append(entry)
    for key, entries in conversations.items():
        print(f"\n== {key}: {len(entries)} requests")
        prompt_total = cached_total = 0
        previous = None
        for n, entry in enumerate(entries, 1):
            request = entry["request"]
            usage = entry.get("usage") or {}
            prompt = int(entry.get("input") or usage.get("prompt_tokens") or 0)
            cached = int(entry.get("cached") or ((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
            prompt_total += prompt
            cached_total += cached
            parts = _parts(request)
            note = ""
            if previous is not None:
                for i, (label, text) in enumerate(previous):
                    if i >= len(parts) or parts[i][1] != text:
                        if i < len(parts):
                            changed = _diff_field(text, parts[i][1])
                            note = f"first change: {label}" + (f" [{changed}]" if changed else "")
                        else:
                            note = f"shorter: {label} dropped"
                        break
                else:
                    note = "repeats all of the previous request"
            print(f"  {n:3}. msgs={len(request.get('messages') or []):3} prompt={prompt:7,} cached={cached:7,}  {note}")
            previous = parts
        share = cached_total / prompt_total if prompt_total else 0
        print(f"  total prompt {prompt_total:,}, cached {cached_total:,} ({share:.0%})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--upstream", help="The real server's base URL, e.g. http://localhost:11434/v1")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--log", default="requests.jsonl")
    parser.add_argument("--max-output", type=int, default=None, help="Give every request this output limit (tokens).")
    parser.add_argument("--bodies", action="store_true", help="Also log each full request (needed by --analyze).")
    parser.add_argument("--analyze", metavar="LOG", help="Print, per conversation, what changed between requests and the cache hits.")
    args = parser.parse_args()
    if args.analyze:
        return analyze(Path(args.analyze))
    if not args.upstream:
        parser.error("--upstream is required (or --analyze LOG)")
    Proxy.upstream = args.upstream
    Proxy.log_path = Path(args.log)
    Proxy.bodies = args.bodies
    Proxy.max_output = args.max_output
    server = ThreadingHTTPServer((args.host, args.port), Proxy)
    cap = f", output limit {args.max_output}" if args.max_output else ""
    print(f"recording proxy on http://{args.host}:{args.port}/v1 -> {args.upstream}, log {args.log}{cap}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

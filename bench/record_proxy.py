#!/usr/bin/env python3
"""Record every request an agent sends to an OpenAI-compatible server, and what it used.

Sits between the agents and the real server and forwards everything unchanged (streaming
too). For each chat request it appends one JSON line with the full request body and the
usage the server reported (including prompt-cache hits), so you can see exactly what changes
from one request to the next and whether the server's prompt cache could reuse it:

    python bench/record_proxy.py --upstream http://localhost:11434/v1 --port 8790 --log requests.jsonl
    # point the agent at http://127.0.0.1:8790/v1 instead of the server
    python bench/record_proxy.py --analyze requests.jsonl

The log holds whole conversations (code, prompts): keep it private. API keys are not logged.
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


class Proxy(BaseHTTPRequestHandler):
    upstream = ""
    log_path: Path | None = None
    lock = threading.Lock()
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # quiet
        pass

    def _forward(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        path = self.path
        # The agents call <base>/chat/completions with base = our /v1: map onto the upstream base.
        suffix = path[len("/v1") :] if path.startswith("/v1") else path
        url = self.upstream.rstrip("/") + suffix
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        started = time.time()
        try:
            response = urllib.request.urlopen(request, timeout=3600)
        except urllib.error.HTTPError as exc:
            response = exc
        status = response.status if hasattr(response, "status") else response.code
        self.send_response(status)
        for key, value in response.headers.items():
            if key.lower() not in HOP_HEADERS:
                self.send_header(key, value)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        usage = None
        finish = None
        tail = b""
        while True:
            chunk = response.readline() if "event-stream" in (response.headers.get("Content-Type") or "") else response.read(65536)
            if not chunk:
                break
            self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
            self.wfile.flush()
            if chunk.startswith(b"data:"):
                data = chunk[5:].strip()
                if data and data != b"[DONE]":
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    usage = event.get("usage") or usage
                    for choice in event.get("choices") or []:
                        finish = choice.get("finish_reason") or finish
            else:
                tail += chunk
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
        if usage is None and tail:
            try:
                parsed = json.loads(tail)
                usage = parsed.get("usage")
                finish = ((parsed.get("choices") or [{}])[0]).get("finish_reason")
            except ValueError:
                pass
        if body and path.rstrip("/").endswith("/chat/completions") and self.log_path:
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            entry = {
                "time": round(started, 3),
                "seconds": round(time.time() - started, 2),
                "status": status,
                "usage": usage,
                "finish": finish,
                "request": payload,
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
        request = entry.get("request") or {}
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
            prompt = int(usage.get("prompt_tokens") or 0)
            cached = int(((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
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
    parser.add_argument("--analyze", metavar="LOG", help="Print, per conversation, what changed between requests and the cache hits.")
    args = parser.parse_args()
    if args.analyze:
        return analyze(Path(args.analyze))
    if not args.upstream:
        parser.error("--upstream is required (or --analyze LOG)")
    Proxy.upstream = args.upstream
    Proxy.log_path = Path(args.log)
    server = ThreadingHTTPServer((args.host, args.port), Proxy)
    print(f"recording proxy on http://{args.host}:{args.port}/v1 -> {args.upstream}, log {args.log}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

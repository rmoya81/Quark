from __future__ import annotations

import json

import httpx

from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from .base import CompletionResult, OnDelta, Provider

API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
MAX_TOKENS = 4096


def _to_anthropic_messages(messages: list[Message]) -> list[dict]:
    # Anthropic requires strict user/assistant alternation, so all tool_result
    # blocks from one assistant turn must be batched into a single user message
    # rather than emitted as one user message per tool call.
    out: list[dict] = []
    pending_tool_results: list[dict] = []

    def flush_tool_results() -> None:
        if pending_tool_results:
            out.append({"role": "user", "content": list(pending_tool_results)})
            pending_tool_results.clear()

    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role == "tool":
            pending_tool_results.append(
                {"type": "tool_result", "tool_use_id": msg.tool_call_id, "content": msg.content}
            )
            continue

        flush_tool_results()

        if msg.role == "user":
            blocks = [
                {"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                for i in msg.images
            ]
            out.append({"role": "user", "content": blocks + [{"type": "text", "text": msg.content}]})
        elif msg.role == "assistant":
            blocks: list[dict] = []
            if msg.content:
                blocks.append({"type": "text", "text": msg.content})
            for tc in msg.tool_calls:
                blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
            out.append({"role": "assistant", "content": blocks})

    flush_tool_results()
    return out


class AnthropicProvider(Provider):
    name = "anthropic"

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        payload: dict = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": _to_anthropic_messages(messages),
            "stream": True,
        }
        if tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]

        text_parts: list[str] = []
        tool_blocks: dict[int, dict] = {}
        stop_reason = "end_turn"
        usage = {"input": 0, "output": 0}

        with httpx.stream(
            "POST",
            API_URL,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            },
            json=payload,
            timeout=httpx.Timeout(self.timeout, connect=30),
        ) as response:
            if response.is_error:
                response.read()  # surface the error body (e.g. JSON message) to callers
            response.raise_for_status()
            event_name = None
            for line in response.iter_lines():
                if not line:
                    event_name = None
                    continue
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                data = json.loads(line[len("data:") :].strip())

                if event_name == "message_start":
                    reported = (data.get("message") or {}).get("usage") or {}
                    usage["input"] = sum(
                        int(reported.get(k) or 0)
                        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
                    )
                    usage["output"] = int(reported.get("output_tokens") or 0)
                elif event_name == "content_block_start":
                    block = data["content_block"]
                    if block["type"] == "tool_use":
                        tool_blocks[data["index"]] = {"id": block["id"], "name": block["name"], "json": ""}
                elif event_name == "content_block_delta":
                    delta = data["delta"]
                    if delta["type"] == "text_delta":
                        text_parts.append(delta["text"])
                        if on_delta:
                            on_delta(delta["text"])
                    elif delta["type"] == "thinking_delta" and self.on_reasoning:
                        self.on_reasoning(delta.get("thinking", ""))
                    elif delta["type"] == "input_json_delta":
                        tool_blocks[data["index"]]["json"] += delta.get("partial_json", "")
                elif event_name == "message_delta":
                    stop_reason = data["delta"].get("stop_reason") or stop_reason
                    usage["output"] = int((data.get("usage") or {}).get("output_tokens") or usage["output"])

        tool_calls = [
            ToolCall.from_json(tb["id"], tb["name"], tb["json"])
            for tb in tool_blocks.values()
        ]

        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            usage=usage if usage["input"] or usage["output"] else None,
        )

    def list_models(self) -> list[dict]:
        response = httpx.get(
            "https://api.anthropic.com/v1/models?limit=100",
            headers={"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION},
            timeout=httpx.Timeout(30),
        )
        response.raise_for_status()
        models = []
        for item in response.json().get("data", []):
            entry: dict = {"id": item["id"], "images": True}
            window = item.get("max_input_tokens")
            if isinstance(window, int) and window > 0:
                entry["context_window"] = window
            models.append(entry)
        return models

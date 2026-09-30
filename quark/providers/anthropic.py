from __future__ import annotations

import httpx

from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from .base import CompletionResult, Provider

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
            out.append({"role": "user", "content": [{"type": "text", "text": msg.content}]})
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

    def complete(self, messages: list[Message], tools: list[ToolSpec], system: str) -> CompletionResult:
        payload: dict = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": _to_anthropic_messages(messages),
        }
        if tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]

        response = httpx.post(
            API_URL,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            },
            json=payload,
            timeout=120,
        )
        response.raise_for_status()
        data = response.json()

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in data.get("content", []):
            if block["type"] == "text":
                text_parts.append(block["text"])
            elif block["type"] == "tool_use":
                tool_calls.append(ToolCall(id=block["id"], name=block["name"], arguments=block.get("input", {})))

        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=data.get("stop_reason", "end_turn"),
        )

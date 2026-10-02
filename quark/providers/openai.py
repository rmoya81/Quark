from __future__ import annotations

import json

import httpx

from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from .base import CompletionResult, OnDelta, Provider

DEFAULT_BASE_URL = "https://api.openai.com/v1"


def _to_openai_messages(messages: list[Message], system: str) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role == "user":
            out.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            entry: dict = {"role": "assistant", "content": msg.content or None}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in msg.tool_calls
                ]
            out.append(entry)
        elif msg.role == "tool":
            out.append({"role": "tool", "tool_call_id": msg.tool_call_id, "content": msg.content})
    return out


class OpenAIProvider(Provider):
    """Targets OpenAI's Chat Completions API by default, but works against any
    OpenAI-compatible endpoint (Ollama, vLLM, LM Studio, ...) via base_url."""

    name = "openai"

    def __init__(self, api_key: str, model: str, base_url: str = DEFAULT_BASE_URL):
        super().__init__(api_key=api_key, model=model)
        self.base_url = base_url.rstrip("/")

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        payload: dict = {
            "model": self.model,
            "messages": _to_openai_messages(messages, system),
            "stream": True,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ]

        text_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}
        finish_reason = "stop"

        with httpx.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=httpx.Timeout(self.timeout, connect=30),
        ) as response:
            if response.is_error:
                response.read()  # surface the error body (e.g. JSON message) to callers
            response.raise_for_status()
            for line in response.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[len("data:") :].strip()
                if chunk == "[DONE]":
                    break
                data = json.loads(chunk)
                choice = data["choices"][0]
                delta = choice.get("delta", {})

                if delta.get("content"):
                    text_parts.append(delta["content"])
                    if on_delta:
                        on_delta(delta["content"])

                for tc_delta in delta.get("tool_calls") or []:
                    acc = tool_calls_acc.setdefault(tc_delta["index"], {"id": None, "name": None, "arguments": ""})
                    if tc_delta.get("id"):
                        acc["id"] = tc_delta["id"]
                    func = tc_delta.get("function") or {}
                    if func.get("name"):
                        acc["name"] = func["name"]
                    if func.get("arguments"):
                        acc["arguments"] += func["arguments"]

                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

        tool_calls = [
            ToolCall.from_json(tc["id"], tc["name"], tc["arguments"])
            for tc in tool_calls_acc.values()
        ]

        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=finish_reason,
        )

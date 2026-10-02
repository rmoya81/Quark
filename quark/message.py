from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    # Set when the streamed arguments weren't valid JSON; the call is never run.
    invalid_arguments: str | None = None

    @classmethod
    def from_json(cls, id: str, name: str, raw: str) -> "ToolCall":
        try:
            arguments = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return cls(id=id, name=name, invalid_arguments=raw)
        if not isinstance(arguments, dict):
            return cls(id=id, name=name, invalid_arguments=raw)
        return cls(id=id, name=name, arguments=arguments)


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    # Images attached to a user message: {"media_type": "image/png", "data": <base64>}.
    images: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        tool_calls = [ToolCall(**tc) for tc in data.get("tool_calls", [])]
        return cls(
            role=data["role"],
            content=data.get("content", ""),
            tool_calls=tool_calls,
            tool_call_id=data.get("tool_call_id"),
            name=data.get("name"),
            images=list(data.get("images", [])),
        )

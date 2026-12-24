from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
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
    # Audio a tool returned (MCP), for models that hear it: {"media_type": "audio/wav", "data": <base64>}.
    audio: list[dict[str, str]] = field(default_factory=list)
    # On an assistant message whose tool calls could change files: the snapshot of the
    # workspace taken just before they ran (see quark/checkpoints.py).
    checkpoint: str | None = None
    # On the last message of a turn that took a checkpoint: the snapshot taken when it ended.
    checkpoint_after: str | None = None
    # When it was said (Unix seconds); set by Session.append. Older sessions have none.
    at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # Leave out unset optional fields so older Quark versions can still read the session.
        for tc in data["tool_calls"]:
            if tc.get("invalid_arguments") is None:
                tc.pop("invalid_arguments", None)
        if not data.get("audio"):
            data.pop("audio", None)
        for key in ("checkpoint", "checkpoint_after", "at"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        # Ignore fields this version doesn't know, e.g. from a session saved by a newer Quark.
        known = {f.name for f in fields(ToolCall)}
        tool_calls = [ToolCall(**{k: v for k, v in tc.items() if k in known}) for tc in data.get("tool_calls", [])]
        return cls(
            role=data["role"],
            content=data.get("content", ""),
            tool_calls=tool_calls,
            tool_call_id=data.get("tool_call_id"),
            name=data.get("name"),
            images=list(data.get("images", [])),
            audio=list(data.get("audio", [])),
            checkpoint=data.get("checkpoint"),
            checkpoint_after=data.get("checkpoint_after"),
            at=data.get("at") if isinstance(data.get("at"), (int, float)) else None,
        )

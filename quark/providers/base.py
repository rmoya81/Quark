from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable

from ..message import Message, ToolCall
from ..tools.base import ToolSpec

OnDelta = Callable[[str], None]


@dataclass
class CompletionResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"


class Provider(ABC):
    name: str = ""

    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model
        self.timeout: float = 3600

    @abstractmethod
    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        """Stream a completion, calling on_delta(text) for each text chunk as it arrives."""

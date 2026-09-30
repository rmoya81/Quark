from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..message import Message, ToolCall
from ..tools.base import ToolSpec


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

    @abstractmethod
    def complete(self, messages: list[Message], tools: list[ToolSpec], system: str) -> CompletionResult:
        ...

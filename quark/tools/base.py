from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from .evidence import FileEvidence
from .workspace import ReadRoots


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


class ToolOutput(str):
    """A tool's text result plus any images it returned (e.g. an MCP screenshot).
    Plain string handling keeps working; the agent reads `.images` to attach them
    to the tool result for models that accept images."""

    images: list[dict[str, str]]

    def __new__(cls, text: str, images: list[dict[str, str]] | None = None) -> "ToolOutput":
        obj = super().__new__(cls, text)
        obj.images = list(images or [])
        return obj


def output_images(output: object) -> list[dict[str, str]]:
    """Images carried by a tool's output, if any ({"media_type", "data" base64})."""
    return list(getattr(output, "images", None) or [])


class Tool(ABC):
    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    @abstractmethod
    def run(self, **kwargs: Any) -> str:
        ...

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)


class ToolRegistry:
    def __init__(
        self,
        tools: list[Tool] | None = None,
        evidence: FileEvidence | None = None,
        read_roots: ReadRoots | None = None,
    ):
        self.evidence = evidence if evidence is not None else FileEvidence()
        self.read_roots = read_roots if read_roots is not None else ReadRoots()
        # Populated by default_registry()/_register_extensions() when plugins_mode
        # isn't "off", so a caller building the system prompt can read each loaded
        # plugin's system_prompt() without importing/approving plugins again.
        self.plugins: list = []
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def specs(self) -> list[ToolSpec]:
        return [tool.spec() for tool in self._tools.values()]

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'"
        try:
            return tool.run(**arguments)
        except Exception as exc:  # noqa: BLE001 - surface tool failures to the model
            return f"Error running tool '{name}': {exc}"

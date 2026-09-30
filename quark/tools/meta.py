from __future__ import annotations

from typing import Callable

from .base import Tool, ToolRegistry


class RequestMoreToolsTool(Tool):
    """Lets the model unlock write/edit/delete tools on demand instead of paying for
    their schemas on every turn. Removes itself from the registry once used."""

    name = "request_more_tools"
    description = "Call this if you need to write, edit, or delete files. Unlocks those tools."
    parameters = {"type": "object", "properties": {}}

    def __init__(self, registry: ToolRegistry, build_extra_tools: Callable[[], list[Tool]]):
        self._registry = registry
        self._build_extra_tools = build_extra_tools

    def run(self) -> str:
        extra_tools = self._build_extra_tools()
        for tool in extra_tools:
            self._registry.register(tool)
        self._registry.unregister(self.name)
        names = ", ".join(tool.name for tool in extra_tools)
        return f"Unlocked: {names}. They're available now — proceed with the task."

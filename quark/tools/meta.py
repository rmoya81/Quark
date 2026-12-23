from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .base import Tool, ToolRegistry


@dataclass
class ToolTopic:
    """One group of tools `--progressive-tools` can unlock together, e.g. every file-mutating
    tool, or every shell tool. `summary` is one line (name, bundled tools, when to use it) —
    that's the whole "index" the model sees before unlocking anything, so keep it short."""

    name: str
    summary: str
    build: Callable[[], list[Tool]]


class RequestToolsTool(Tool):
    """The index itself: one line per topic instead of every tool's full schema up front. The
    model reads the index in this tool's own description, picks a topic, and Quark registers
    just that topic's tools — so the per-turn cost of an unused topic is one line, not a full
    parameter schema. Removes a topic from its own index once unlocked; removes itself once
    every topic has been."""

    name = "request_tools"
    parameters = {
        "type": "object",
        "properties": {"topic": {"type": "string", "description": "One of the topics listed in this tool's description."}},
        "required": ["topic"],
    }

    def __init__(self, registry: ToolRegistry, topics: list[ToolTopic]):
        self._registry = registry
        self._topics = {topic.name: topic for topic in topics}
        self._refresh_description()

    def _refresh_description(self) -> None:
        index = "\n".join(f"- {topic.name}: {topic.summary}" for topic in self._topics.values())
        self.description = f"Unlock a group of tools by topic, instead of loading them all upfront. Topics:\n{index}"

    def add_topic(self, topic: ToolTopic) -> None:
        self._topics[topic.name] = topic
        self._refresh_description()

    def offers(self, topic: str) -> bool:
        return topic in self._topics

    def run(self, topic: str) -> str:
        tools = self.unlock(topic)
        if tools is None:
            return f"Unknown topic '{topic}'. Available: {', '.join(self._topics) or '(none left — everything is unlocked)'}"
        names = ", ".join(tool.name for tool in tools)
        return f"Unlocked ({topic}): {names}. They're available now — proceed with the task."

    def unlock(self, topic: str) -> list[Tool] | None:
        """Registers the topic's tools and returns them; None if it isn't in the index."""
        found = self._topics.pop(topic, None)
        if found is None:
            return None
        tools = found.build()
        for tool in tools:
            self._registry.register(tool)
        if self._topics:
            self._refresh_description()
        else:
            self._registry.unregister(self.name)
        return tools

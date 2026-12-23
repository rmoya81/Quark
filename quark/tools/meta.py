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
    # The tools it registers, when known before building them: a call to one of them while the
    # topic is still locked unlocks it on the spot (see RequestToolsTool.prepare_call).
    tools: tuple[str, ...] = ()


class RequestToolsTool(Tool):
    """The index itself: one line per topic instead of every tool's full schema up front. The
    model reads the index in this tool's own description, picks a topic, and Quark registers
    just that topic's tools — so the per-turn cost of an unused topic is one line, not a full
    parameter schema. Removes a topic from its own index once unlocked; removes itself once
    every topic has been."""

    name = "request_tools"
    parameters = {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "description": "One of the topics listed in this tool's description."},
            "topics": {"type": "array", "items": {"type": "string"}, "description": "Several topics at once."},
        },
    }

    def __init__(self, registry: ToolRegistry, topics: list[ToolTopic]):
        self._registry = registry
        self._topics = {topic.name: topic for topic in topics}
        # Topic -> the tools it registered: they stay unlocked for this process, and asking
        # for one of them again says so instead of "Unknown topic".
        self.unlocked: dict[str, list[str]] = {}
        # The registry keeps the index even after it removes itself from the tool list, so a
        # late request_tools call, or a call to a still-locked tool, is still understood.
        registry.tool_index = self
        self._refresh_description()

    def _refresh_description(self) -> None:
        index = "\n".join(f"- {topic.name}: {topic.summary}" for topic in self._topics.values())
        self.description = f"Unlock a group of tools by topic, instead of loading them all upfront. Topics:\n{index}"

    def add_topic(self, topic: ToolTopic) -> None:
        self._topics[topic.name] = topic
        self._refresh_description()

    def offers(self, topic: str) -> bool:
        return topic in self._topics

    def topic_for_tool(self, name: str) -> str | None:
        """The locked topic that registers the tool `name`, if any."""
        return next((topic.name for topic in self._topics.values() if name in topic.tools), None)

    def run(self, topic: str | None = None, topics: list[str] | None = None) -> str:
        wanted = [*(topics if isinstance(topics, list) else [topics] if isinstance(topics, str) else []), *([topic] if topic else [])]
        if not wanted:
            return "Error: give a topic. " + self._available()
        lines = []
        for name in dict.fromkeys(str(t).strip() for t in wanted):
            if name in self.unlocked:
                lines.append(f"Already unlocked ({name}): {', '.join(self.unlocked[name])}. Call them directly.")
                continue
            # A tool's name instead of its topic ("run_shell" for "shell") is understood too.
            target = name if name in self._topics else self.topic_for_tool(name)
            if target is None and any(name in tools for tools in self.unlocked.values()):
                lines.append(f"{name} is already available. Call it directly.")
                continue
            tools = self.unlock(target) if target else None
            if tools is None:
                lines.append(f"Unknown topic '{name}'. {self._available()}")
                continue
            names = ", ".join(tool.name for tool in tools)
            lines.append(f"Unlocked ({target}): {names}. They're available now — proceed with the task.")
        return "\n".join(lines)

    def _available(self) -> str:
        locked = ", ".join(self._topics) or "(none left — everything is unlocked)"
        ready = sorted({tool for tools in self.unlocked.values() for tool in tools})
        return f"Topics to unlock: {locked}." + (f" Already available: {', '.join(ready)}." if ready else "")

    def unlock(self, topic: str) -> list[Tool] | None:
        """Registers the topic's tools and returns them; None if it isn't in the index."""
        found = self._topics.pop(topic, None)
        if found is None:
            return None
        tools = found.build()
        for tool in tools:
            self._registry.register(tool)
        self.unlocked[topic] = [tool.name for tool in tools]
        if self._topics:
            self._refresh_description()
        else:
            self._registry.unregister(self.name)
        return tools

    def prepare_call(self, name: str) -> bool:
        """Before a call to a tool that isn't registered: unlocks the topic that has it, if the
        index offers it (so only tools this run allows: shell_mode off never offers "shell").
        True when `name` is available afterwards."""
        topic = self.topic_for_tool(name)
        if topic is None:
            return False
        self.unlock(topic)
        return self._registry.get(name) is not None

    def restore(self, messages) -> list[str]:
        """Unlocks again the topics an earlier process unlocked in this conversation (a request
        for them, or a call to one of their tools), so reopening it, from another front end
        too, doesn't take tools away from the model. Returns the topics unlocked now."""
        wanted: list[str] = []
        for message in messages:
            for call in getattr(message, "tool_calls", None) or []:
                if call.name == self.name and isinstance(call.arguments, dict):
                    asked = call.arguments.get("topics") or []
                    asked = asked if isinstance(asked, list) else [asked]
                    for topic in [call.arguments.get("topic"), *asked]:
                        if isinstance(topic, str) and topic.strip():
                            wanted.append(topic.strip())
                else:
                    owner = self.topic_for_tool(call.name)
                    if owner:
                        wanted.append(owner)
        done = []
        for topic in dict.fromkeys(wanted):
            if topic not in self._topics:
                topic = self.topic_for_tool(topic) or topic
            if topic in self._topics and self.unlock(topic) is not None:
                done.append(topic)
        return done

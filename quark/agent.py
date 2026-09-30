from __future__ import annotations

from .compact import DEFAULT_COMPACT_THRESHOLD, maybe_compact
from .message import Message
from .providers.base import OnDelta, Provider
from .session import Session
from .tools.base import ToolRegistry

DEFAULT_SYSTEM_PROMPT = (
    "You are Quark, a lightweight AI agent. Use the available tools when they "
    "help you complete the user's request, then reply concisely."
)

MAX_TOOL_ITERATIONS = 10


class Agent:
    def __init__(
        self,
        provider: Provider,
        tools: ToolRegistry,
        session: Session,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        compact_threshold: int = DEFAULT_COMPACT_THRESHOLD,
    ):
        self.provider = provider
        self.tools = tools
        self.session = session
        self.system_prompt = system_prompt
        self.compact_threshold = compact_threshold

    def step(self, user_input: str, on_delta: OnDelta | None = None) -> str:
        if self.compact_threshold > 0:
            self.session.messages = maybe_compact(
                self.session.messages, self.provider, self.compact_threshold
            )

        self.session.append(Message(role="user", content=user_input))

        for _ in range(MAX_TOOL_ITERATIONS):
            result = self.provider.complete(
                messages=self.session.messages,
                tools=self.tools.specs(),
                system=self.system_prompt,
                on_delta=on_delta,
            )
            self.session.append(
                Message(role="assistant", content=result.content, tool_calls=result.tool_calls)
            )

            if not result.tool_calls:
                self.session.save()
                return result.content

            for tool_call in result.tool_calls:
                output = self.tools.execute(tool_call.name, tool_call.arguments)
                self.session.append(
                    Message(role="tool", content=output, tool_call_id=tool_call.id, name=tool_call.name)
                )

        self.session.save()
        return "Reached the maximum number of tool iterations without a final answer."

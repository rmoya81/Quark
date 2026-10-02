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

PLAN_PROMPT = (
    "Plan mode: you can only read, list and search files. Investigate what's relevant, "
    "then answer or propose changes: steps, affected files, interfaces and expected "
    "behavior. Don't write complete implementations or full patches; nothing is changed "
    "until the user switches to Build mode."
)

READ_ONLY_TOOLS = frozenset({"read_file", "list_dir", "search_files"})
MODES = ("build", "plan")

MAX_TOOL_ITERATIONS = 10


class Agent:
    def __init__(
        self,
        provider: Provider,
        tools: ToolRegistry,
        session: Session,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        compact_threshold: int = DEFAULT_COMPACT_THRESHOLD,
        mode: str = "build",
    ):
        self.provider = provider
        self.tools = tools
        self.session = session
        self.system_prompt = system_prompt
        self.compact_threshold = compact_threshold
        self.mode = mode

    def toggle_mode(self) -> str:
        self.mode = "plan" if self.mode == "build" else "build"
        return self.mode

    def step(self, user_input: str, on_delta: OnDelta | None = None) -> str:
        if self.compact_threshold > 0:
            self.session.messages = maybe_compact(
                self.session.messages, self.provider, self.compact_threshold
            )

        self.session.append(Message(role="user", content=user_input))

        # Captured once so switching modes mid-turn only affects the next message.
        plan = self.mode == "plan"
        system = f"{self.system_prompt}\n\n{PLAN_PROMPT}" if plan else self.system_prompt

        for _ in range(MAX_TOOL_ITERATIONS):
            specs = self.tools.specs()
            if plan:
                specs = [spec for spec in specs if spec.name in READ_ONLY_TOOLS]
            result = self.provider.complete(
                messages=self.session.messages,
                tools=specs,
                system=system,
                on_delta=on_delta,
            )
            self.session.append(
                Message(role="assistant", content=result.content, tool_calls=result.tool_calls)
            )

            if not result.tool_calls:
                self.session.save()
                return result.content

            for tool_call in result.tool_calls:
                if plan and tool_call.name not in READ_ONLY_TOOLS:
                    output = f"Error: {tool_call.name} is not available in Plan mode"
                else:
                    output = self.tools.execute(tool_call.name, tool_call.arguments)
                self.session.append(
                    Message(role="tool", content=output, tool_call_id=tool_call.id, name=tool_call.name)
                )

        self.session.save()
        return "Reached the maximum number of tool iterations without a final answer."

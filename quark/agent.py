from __future__ import annotations

import json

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

MAX_TOOL_ITERATIONS = 32
MAX_TOOL_CALLS_PER_RESPONSE = 16
MAX_INVALID_ROUNDS = 2
MAX_IDENTICAL_RESULTS = 3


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

        invalid_rounds = 0
        seen_results: dict[str, int] = {}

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

            calls = result.tool_calls
            too_many = len(calls) > MAX_TOOL_CALLS_PER_RESPONSE
            if too_many or any(tc.invalid_arguments is not None for tc in calls):
                invalid_rounds += 1
            stop_reason = None

            for tool_call in calls:
                if too_many:
                    output = (
                        f"Error: {len(calls)} tool calls in one response; at most "
                        f"{MAX_TOOL_CALLS_PER_RESPONSE} are allowed, so none were run"
                    )
                elif tool_call.invalid_arguments is not None:
                    output = (
                        f"Error: the arguments for {tool_call.name} were not a valid JSON "
                        "object, so it was not run; send the call again with valid arguments"
                    )
                elif plan and tool_call.name not in READ_ONLY_TOOLS:
                    output = f"Error: {tool_call.name} is not available in Plan mode"
                else:
                    output = self.tools.execute(tool_call.name, tool_call.arguments)
                    key = json.dumps([tool_call.name, tool_call.arguments, output], sort_keys=True)
                    seen_results[key] = seen_results.get(key, 0) + 1
                    if seen_results[key] == MAX_IDENTICAL_RESULTS:
                        stop_reason = (
                            f"Stopped: {tool_call.name} was called {MAX_IDENTICAL_RESULTS} times "
                            "with the same arguments and got the same result."
                        )
                    elif seen_results[key] > 1:
                        output += (
                            "\n[repeated: this exact call already returned this result; "
                            "use it instead of calling again]"
                        )
                self.session.append(
                    Message(role="tool", content=output, tool_call_id=tool_call.id, name=tool_call.name)
                )

            if invalid_rounds > MAX_INVALID_ROUNDS:
                stop_reason = "Stopped: the model kept sending invalid tool calls."
            if stop_reason:
                self.session.save()
                return stop_reason

        self.session.save()
        return "Reached the maximum number of tool iterations without a final answer."

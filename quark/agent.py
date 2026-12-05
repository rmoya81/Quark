from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .checkpoints import CheckpointStore
    from .user_commands import UserCommand

from .compact import (
    CHARS_PER_TOKEN,
    DEFAULT_COMPACT_THRESHOLD,
    MAX_TOOL_OUTPUT_CHARS,
    collapse_superseded_tool_outputs,
    estimate_tokens,
    head_and_tail,
    keep_recent_tokens_for,
    threshold_for_window,
    maybe_compact,
    trim_old_tool_outputs,
)
from .attachments import expand_with_images
from .message import Message
from .plugins import fire_hook, run_before_request_hooks, run_before_tool_call_hooks
from .pricing import session_usage_cost
from .secrets import redact_secrets
from .providers.base import OnDelta, Provider
from .session import Session
from .tools.base import ToolRegistry
from .tools.cancel import current_cancel

DEFAULT_SYSTEM_PROMPT = (
    "You are Quark, a lightweight AI agent. Use the available tools when they "
    "help you complete the user's request, then reply concisely. Work in as few "
    "turns as possible: issue every independent tool call you can right now "
    "(unrelated reads, edits to different files, a request to unlock a tool "
    "topic) in this same response instead of spreading them one per turn; trust "
    "file paths the user already gave you instead of re-listing directories to "
    "rediscover them; and verify with one check near the end rather than after "
    "every small change."
)

PLAN_PROMPT = (
    "Plan mode: you can only read, list and search files. Investigate what's relevant, "
    "then answer or propose changes: steps, affected files, interfaces and expected "
    "behavior. Don't write complete implementations or full patches; nothing is changed "
    "until the user switches to Build mode."
)

READ_ONLY_TOOLS = frozenset({"read_file", "list_dir", "search_files"})
# Tools that never change files: no checkpoint is taken before a response that only uses these.
NO_CHECKPOINT_TOOLS = READ_ONLY_TOOLS | {"web_search", "web_fetch", "request_tools", "load_skill"}
MODES = ("build", "plan")

MAX_TOOL_ITERATIONS = 32
MAX_TOOL_CALLS_PER_RESPONSE = 16
MAX_INVALID_ROUNDS = 2
MAX_IDENTICAL_RESULTS = 3

CANCELLED_TEXT = "[stopped by the user]"
TRUNCATED_TEXT = "[truncated: the reply reached the output token limit (--max-tokens)]"
TRUNCATED_STOP_REASONS = frozenset({"max_tokens", "length"})

# Called before (output=None) and after each tool call runs.
OnTool = Callable[[str, dict, "str | None"], None]


class Cancelled(Exception):
    pass


class Agent:
    def __init__(
        self,
        provider: Provider,
        tools: ToolRegistry,
        session: Session,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        compact_threshold: int = DEFAULT_COMPACT_THRESHOLD,
        mode: str = "build",
        context_loader: Callable[[], str | None] | None = None,
        max_tool_iterations: int = MAX_TOOL_ITERATIONS,
        user_commands: dict[str, "UserCommand"] | None = None,
        checkpoints: "CheckpointStore | None" = None,
    ):
        self.provider = provider
        self.tools = tools
        self.session = session
        self.system_prompt = system_prompt
        self.compact_threshold = compact_threshold
        self.mode = mode
        self.max_tool_iterations = max_tool_iterations
        self.context_loader = context_loader
        # Markdown slash commands discovered from .claude/commands, .cursor/commands,
        # .agents/commands or ~/.quark/commands; see user_commands.py. Keyed by name,
        # without the leading '/'.
        self.user_commands = user_commands or {}
        # Snapshots of the workspace's files before each response that could change them,
        # so /rewind and /undo can restore them; None turns that off (side agents, tests).
        self.checkpoints = checkpoints
        self._checkpoint_warned = False
        self.running_mode: str | None = None
        # Messages for the user (not the model), e.g. a context window mismatch; see pop_notices().
        self.notices: list[str] = []
        self._checked_server_context = False
        # Tokens the provider reported for the last request, and how many messages it covered.
        self._reported_tokens: int | None = None
        self._reported_len = 0

    def toggle_mode(self) -> str:
        self.mode = "plan" if self.mode == "build" else "build"
        return self.mode

    def full_system_prompt(self) -> str:
        """The system prompt plus the project guide, reread so edits (or /init) apply at once."""
        prompt = self.system_prompt + self._model_line()
        roots = list(self.tools.read_roots)
        if roots:
            listing = "\n".join(f"- {root}" for root in roots)
            prompt += (
                "\n\nRead-only directories outside the workspace (read_file, list_dir and "
                f"search_files only; use absolute paths):\n{listing}"
            )
        context = self.context_loader() if self.context_loader else None
        if context:
            prompt += f"\n\nProject context:\n{context}"
        return prompt

    def _model_line(self) -> str:
        """Which provider and model are answering, read on every request so a /model switch
        shows up in the next turn. Lets the model answer "which model are you?" directly
        instead of hunting through config files for it."""
        model = getattr(self.provider, "model", "") or ""
        if not model:
            return ""
        name = getattr(self.provider, "name", "") or ""
        where = f" via the {name} provider" if name else ""
        return (
            f"\n\nYou are running on the model {model}{where}. If the user asks which model "
            "you are, say so directly without using tools."
        )

    def overhead_tokens(self) -> int:
        """System prompt plus tool schemas, sent with every request."""
        specs = json.dumps([[s.name, s.description, s.parameters] for s in self.tools.specs()])
        return (len(self.full_system_prompt()) + len(specs)) // CHARS_PER_TOKEN

    def context_tokens(self) -> int:
        """Provider-reported usage for the last request plus an estimate for what was added since."""
        messages = self.session.messages
        if self._reported_tokens is not None and len(messages) >= self._reported_len:
            return self._reported_tokens + estimate_tokens(messages[self._reported_len :])
        return estimate_tokens(messages) + self.overhead_tokens()

    def context_is_estimated(self) -> bool:
        return self._reported_tokens is None or len(self.session.messages) < self._reported_len

    def context_fraction(self) -> float | None:
        """context_tokens() as a fraction of compact_threshold, or None when
        compaction (and so a known budget) is disabled."""
        if self.compact_threshold <= 0:
            return None
        return self.context_tokens() / self.compact_threshold

    def session_cost(self) -> float | None:
        """Estimated total dollar cost of this session's recorded usage so far, or
        None if no model in it has a known price (see quark.pricing)."""
        return session_usage_cost(self.session.usage)

    def pop_notices(self) -> list[str]:
        notices, self.notices = self.notices, []
        return notices

    def _check_server_context(self) -> None:
        """Once per model: if the server runs it with less context than Quark plans to use,
        compact earlier and tell the user, instead of letting the server silently drop history."""
        if self._checked_server_context:
            return
        self._checked_server_context = True
        window = getattr(self.provider, "server_context_window", lambda: None)()
        if not window:
            return
        if self.compact_threshold <= 0:
            return  # explicitly disabled (--compact-threshold 0); leave it alone
        threshold = threshold_for_window(window)
        if threshold < self.compact_threshold:
            self.compact_threshold = threshold
            self.notices.append(
                f"The server runs {self.provider.model} with a {window:,}-token context, so Quark now "
                f"compacts history at ~{threshold:,} tokens. For more room, start Ollama with "
                "OLLAMA_CONTEXT_LENGTH=32768 (or larger) if your memory allows."
            )

    def has_images(self) -> bool:
        return any(m.images for m in self.session.messages)

    def invalidate_usage(self) -> None:
        self._reported_tokens = None

    def _finish(self, text: str) -> str:
        # Ending on an assistant message keeps user/assistant alternation valid for the next turn.
        self.session.append(Message(role="assistant", content=text))
        self.session.save()
        return text

    def _checkpoint(self, calls: list) -> None:
        """Snapshots the workspace before a response's tool calls run, if any of them could
        change files, and records it on that response (the last message) for /rewind and /undo."""
        if self.checkpoints is None or not self.checkpoints.enabled:
            return
        if all(tc.name in NO_CHECKPOINT_TOOLS or tc.invalid_arguments is not None for tc in calls):
            return
        try:
            self.session.messages[-1].checkpoint = self.checkpoints.snapshot()
            self._turn_checkpointed = True
        except Exception as exc:  # noqa: BLE001 - never stop a turn for this
            if not self._checkpoint_warned:
                self._checkpoint_warned = True
                self.notices.append(f"File checkpoints are off for this workspace ({exc}); /rewind and /undo will only rewind the conversation.")

    def _checkpoint_after(self) -> None:
        """At the end of a turn that took a checkpoint, snapshots the result too, so a later
        /undo can tell the agent's changes apart from ones made afterwards by hand."""
        if not getattr(self, "_turn_checkpointed", False) or not self.session.messages:
            return
        try:
            self.session.messages[-1].checkpoint_after = self.checkpoints.snapshot("after turn")
            self.session.save()
        except Exception:  # noqa: BLE001 - without it, /undo just restores every changed file
            pass

    def step(
        self,
        user_input: str,
        on_delta: OnDelta | None = None,
        on_tool: OnTool | None = None,
        cancel: threading.Event | None = None,
        on_reasoning: OnDelta | None = None,
        mode: str | None = None,
    ) -> str:
        """Runs one user turn. `mode` overrides the current mode for this turn only, so a queued
        message keeps the mode it was sent in."""
        # Reload messages added to the on-disk session by other Quark instances
        # (e.g. the Telegram bridge) so self.session.save() doesn't overwrite them.
        self.session.load()
        token = current_cancel.set(cancel)
        self.provider.on_reasoning = on_reasoning
        self.running_mode = mode or self.mode
        fire_hook(self.tools.plugins, "on_turn_start", self.session)
        self._turn_checkpointed = False
        try:
            result = self._step(user_input, on_delta, on_tool, cancel)
            self._checkpoint_after()
            fire_hook(self.tools.plugins, "on_turn_end", self.session, result)
            return result
        finally:
            current_cancel.reset(token)
            self.provider.on_reasoning = None
            self.running_mode = None

    def _step(
        self,
        user_input: str,
        on_delta: OnDelta | None,
        on_tool: OnTool | None,
        cancel: threading.Event | None,
    ) -> str:
        # A huge QUARK.md shouldn't leave history with no room at all.
        budget = max(self.compact_threshold - self.overhead_tokens(), self.compact_threshold // 4)
        if self.compact_threshold > 0:
            compacted = maybe_compact(
                self.session.messages,
                self.provider,
                budget,
                keep_recent_tokens=keep_recent_tokens_for(budget),
            )
            if compacted is not self.session.messages:
                self.invalidate_usage()
            self.session.messages = compacted

        text, images = expand_with_images(
            user_input, self.tools, images_ok=getattr(self.provider, "supports_images", True)
        )
        self.session.append(Message(role="user", content=text, images=images))

        # Captured once so switching modes mid-turn only affects the next message.
        plan = (self.running_mode or self.mode) == "plan"
        system = self.full_system_prompt()
        if plan:
            system = f"{system}\n\n{PLAN_PROMPT}"

        invalid_rounds = 0
        seen_results: dict[str, int] = {}
        partial: list[str] = []

        def on_chunk(text: str) -> None:
            if cancel is not None and cancel.is_set():
                raise Cancelled
            partial.append(text)
            if on_delta:
                on_delta(text)

        for _ in range(self.max_tool_iterations):
            if cancel is not None and cancel.is_set():
                return self._finish(CANCELLED_TEXT)
            if self.compact_threshold > 0:
                last_assistant = max(
                    i for i, m in enumerate(self.session.messages) if m.role != "tool"
                )
                keep_last = len(self.session.messages) - last_assistant
                # Semantic first: drop stale repeats of the same read_file/list_dir call
                # outright, before falling back to token-threshold head-and-tail trimming.
                collapsed = collapse_superseded_tool_outputs(self.session.messages, budget, keep_last)
                trimmed = trim_old_tool_outputs(collapsed, budget, keep_last)
                if trimmed is not self.session.messages and trimmed != self.session.messages:
                    self.invalidate_usage()
                self.session.messages = trimmed
            specs = self.tools.specs()
            if plan:
                specs = [spec for spec in specs if spec.name in READ_ONLY_TOOLS]
            partial.clear()
            request = run_before_request_hooks(self.tools.plugins, self.session.messages, specs, system)
            try:
                result = self.provider.complete(
                    messages=request["messages"],
                    tools=request["tools"],
                    system=request["system"],
                    on_delta=on_chunk,
                )
            except Cancelled:
                return self._finish(f"{''.join(partial).rstrip()}\n{CANCELLED_TEXT}".lstrip())
            self.session.append(
                Message(role="assistant", content=result.content, tool_calls=result.tool_calls)
            )
            self._check_server_context()
            usage = getattr(result, "usage", None)
            if usage:
                self._reported_tokens = usage["input"] + usage["output"]
                self._reported_len = len(self.session.messages)
                self.session.record_usage(
                    f"{self.provider.name}/{self.provider.model}", usage["input"], usage["output"]
                )

            truncated = getattr(result, "stop_reason", None) in TRUNCATED_STOP_REASONS
            if not result.tool_calls:
                if truncated:
                    self.session.messages[-1].content = f"{result.content.rstrip()}\n{TRUNCATED_TEXT}".lstrip()
                    self.session.save()
                    return self.session.messages[-1].content
                self.session.save()
                return result.content

            calls = result.tool_calls
            if truncated:
                # The last call's arguments were cut off; running any of them could act on half a request.
                invalid_rounds += 1
                for tool_call in calls:
                    self.session.append(
                        Message(
                            role="tool",
                            content=(
                                "Error: your reply hit the output token limit before this call was complete, "
                                "so no call in it was run. Send smaller calls (e.g. write a short file, then "
                                "add to it with edit_file)."
                            ),
                            tool_call_id=tool_call.id,
                            name=tool_call.name,
                        )
                    )
                self.session.save()
                if invalid_rounds > MAX_INVALID_ROUNDS:
                    return self._finish("Stopped: the model's replies kept hitting the output token limit.")
                continue
            too_many = len(calls) > MAX_TOOL_CALLS_PER_RESPONSE
            if not too_many and not plan:
                self._checkpoint(calls)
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
                    if on_tool:
                        on_tool(tool_call.name, tool_call.arguments, None)
                    intercepted = run_before_tool_call_hooks(self.tools.plugins, tool_call.name, tool_call.arguments)
                    fire_hook(self.tools.plugins, "on_tool_call", tool_call.name, tool_call.arguments)
                    if intercepted.get("block"):
                        output = f"Error: {intercepted['reason']}"
                    else:
                        output = head_and_tail(
                            self.tools.execute(tool_call.name, intercepted["arguments"]), MAX_TOOL_OUTPUT_CHARS
                        )
                    redacted = redact_secrets(output)
                    if on_tool:
                        on_tool(tool_call.name, tool_call.arguments, redacted)
                    fire_hook(self.tools.plugins, "on_tool_result", tool_call.name, tool_call.arguments, redacted)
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

            # Saved every round, so a failure later in the turn doesn't lose the record of edits made.
            self.session.save()
            if invalid_rounds > MAX_INVALID_ROUNDS:
                stop_reason = "Stopped: the model kept sending invalid tool calls."
            if stop_reason:
                return self._finish(stop_reason)

        return self._finish("Reached the maximum number of tool iterations without a final answer.")

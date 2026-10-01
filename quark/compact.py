from __future__ import annotations

from .message import Message
from .providers.base import Provider

DEFAULT_COMPACT_THRESHOLD = 20_000
KEEP_RECENT_TURNS = 3
CHARS_PER_TOKEN = 4

SUMMARY_SYSTEM_PROMPT = (
    "Summarize the following conversation between a user and an AI coding agent in a few "
    "sentences. Keep any decisions, file paths, names, or facts that matter for continuing "
    "the conversation. Be concise."
)


def estimate_tokens(messages: list[Message]) -> int:
    """Rough token estimate (~4 chars/token). Avoids a tokenizer dependency."""
    total_chars = 0
    for msg in messages:
        total_chars += len(msg.content)
        for tc in msg.tool_calls:
            total_chars += len(tc.name) + len(str(tc.arguments))
    return total_chars // CHARS_PER_TOKEN


def _turn_boundaries(messages: list[Message]) -> list[int]:
    """Indices right after each assistant message that ends a turn (no pending tool calls).

    Cutting only at these boundaries guarantees the kept tail starts with a fresh
    user message, never mid-tool-call — required for providers like Anthropic that
    enforce strict user/assistant alternation.
    """
    return [i + 1 for i, m in enumerate(messages) if m.role == "assistant" and not m.tool_calls]


def _render_for_summary(messages: list[Message]) -> str:
    lines: list[str] = []
    for m in messages:
        if m.role == "user":
            lines.append(f"User: {m.content}")
        elif m.role == "assistant":
            if m.content:
                lines.append(f"Assistant: {m.content}")
            for tc in m.tool_calls:
                lines.append(f"Assistant called {tc.name}({tc.arguments})")
        elif m.role == "tool":
            lines.append(f"Tool {m.name} returned: {m.content}")
    return "\n".join(lines)


def maybe_compact(
    messages: list[Message],
    provider: Provider,
    threshold: int = DEFAULT_COMPACT_THRESHOLD,
    keep_recent_turns: int = KEEP_RECENT_TURNS,
) -> list[Message]:
    """Summarize older turns into the first kept message once history exceeds `threshold`.

    Only fires once there are more than `keep_recent_turns` complete turns, so there's
    always something safe to cut. Returns `messages` unchanged otherwise.
    """
    if estimate_tokens(messages) <= threshold:
        return messages

    boundaries = _turn_boundaries(messages)
    if len(boundaries) <= keep_recent_turns:
        return messages

    # boundaries[-1] is the end of the last turn; to keep the last `keep_recent_turns`
    # turns we cut right where the turn before those ends.
    cut = boundaries[-(keep_recent_turns + 1)]
    to_summarize, recent = messages[:cut], messages[cut:]

    transcript = _render_for_summary(to_summarize)
    if not transcript or not recent:
        return messages

    result = provider.complete(
        messages=[Message(role="user", content=transcript)],
        tools=[],
        system=SUMMARY_SYSTEM_PROMPT,
    )

    # Fold the summary into the first kept message's content rather than inserting a
    # new one, so the role sequence (and alternation) is exactly unchanged.
    first = recent[0]
    merged_first = Message(
        role=first.role,
        content=f"[Earlier conversation summary]\n{result.content}\n\n---\n\n{first.content}",
        tool_calls=first.tool_calls,
        tool_call_id=first.tool_call_id,
        name=first.name,
    )
    return [merged_first, *recent[1:]]


def compact_now(messages: list[Message], provider: Provider) -> list[Message]:
    """Force-summarize the whole conversation immediately, regardless of threshold.

    Used by the TUI's /compact command. Unlike `maybe_compact`, which only folds
    older turns to keep a safe recent tail, this collapses everything into a
    single summary message so a user can reclaim context on demand. The summary
    is given role="assistant" (rather than "user") so the next user message
    still alternates correctly for providers like Anthropic that enforce it.
    """
    if not messages:
        return messages

    transcript = _render_for_summary(messages)
    if not transcript:
        return messages

    result = provider.complete(
        messages=[Message(role="user", content=transcript)],
        tools=[],
        system=SUMMARY_SYSTEM_PROMPT,
    )
    return [Message(role="assistant", content=f"[Conversation summary]\n{result.content}")]

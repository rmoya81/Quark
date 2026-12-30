from __future__ import annotations

from dataclasses import replace

from .message import SUMMARY_HEADING, SUMMARY_SEPARATOR, Message, said_by_user, without_summary
from .providers.base import Provider

DEFAULT_COMPACT_THRESHOLD = 20_000
KEEP_RECENT_TURNS = 3
KEEP_RECENT_TOKENS = 20_000
MAX_OUTPUT_RESERVE = 16_384
CHARS_PER_TOKEN = 4
MAX_TOOL_OUTPUT_CHARS = 64_000
SUMMARY_TOOL_OUTPUT_CHARS = 2_000
TRIMMED_TOOL_OUTPUT_CHARS = 1_000

SUMMARY_SYSTEM_PROMPT = (
    "Summarize the following conversation between a user and an AI coding agent so the "
    "agent can continue the work from the summary alone. Keep: file paths and what was "
    "learned or changed in each, decisions and their reasons, the user's preferences and "
    "instructions, unfinished work and next steps, and what was verified (tests run, "
    "results) versus only assumed. Be concise; use short bullet points. Write it in the "
    "language the user wrote in, and keep their words when quoting them."
)


# Images cost roughly this many tokens each, whatever their file size.
IMAGE_TOKENS = 1500
AUDIO_TOKENS = 1500  # a clip of a minute or so, roughly what audio models charge for it


def threshold_for_window(context_window: int) -> int:
    """History budget for a model's context window: leave room for the reply."""
    return context_window - min(MAX_OUTPUT_RESERVE, context_window // 4)


def keep_recent_tokens_for(threshold: int) -> int:
    return min(KEEP_RECENT_TOKENS, max(threshold // 4, 1))


def head_and_tail(text: str, limit: int) -> str:
    """Keeps the beginning and end of `text` within `limit` characters, marking the cut."""
    if len(text) <= limit:
        return text
    half = limit // 2
    omitted = len(text) - 2 * half
    return f"{text[:half]}\n[... {omitted} characters omitted ...]\n{text[-half:]}"


def trim_old_tool_outputs(messages: list[Message], threshold: int, keep_last: int) -> list[Message]:
    """Under context pressure, shortens tool results older than the last `keep_last`
    messages to their beginning and end. Pairing with tool calls is untouched."""
    if estimate_tokens(messages) <= threshold:
        return messages
    cutoff = len(messages) - keep_last
    trimmed: list[Message] = []
    changed = False
    for i, m in enumerate(messages):
        if i < cutoff and m.role == "tool" and len(m.content) > TRIMMED_TOOL_OUTPUT_CHARS:
            shorter = head_and_tail(m.content, TRIMMED_TOOL_OUTPUT_CHARS)
            # Already-trimmed outputs stay byte-identical, which keeps the provider's prompt cache valid.
            if len(shorter) < len(m.content) - 200:
                m = Message(role=m.role, content=shorter, tool_call_id=m.tool_call_id, name=m.name)
                changed = True
        trimmed.append(m)
    return trimmed if changed else messages


# A later call with the same tool and path makes an earlier one's content stale (the
# file or directory could have changed since) as well as redundant, so only the last
# one is worth keeping in full. edit_file/write_file are actions, not a snapshot to
# compare against, and search_files' match depends on the query too, so none of those
# three are included here.
SUPERSEDABLE_TOOLS = frozenset({"read_file", "list_dir"})


def collapse_superseded_tool_outputs(messages: list[Message], threshold: int, keep_last: int) -> list[Message]:
    """Under context pressure, replaces an older read_file/list_dir result with a short
    placeholder once a later call repeats the same tool and path (see SUPERSEDABLE_TOOLS).
    Leaves the last `keep_last` messages untouched, same as trim_old_tool_outputs, so a
    call still within the active window always keeps its real content."""
    if estimate_tokens(messages) <= threshold:
        return messages

    call_path: dict[str, tuple[str, str]] = {}
    for m in messages:
        if m.role == "assistant":
            for tc in m.tool_calls:
                path = tc.arguments.get("path")
                if tc.name in SUPERSEDABLE_TOOLS and isinstance(path, str):
                    call_path[tc.id] = (tc.name, path)

    last_index: dict[tuple[str, str], int] = {}
    for i, m in enumerate(messages):
        if m.role == "tool" and m.tool_call_id in call_path:
            last_index[call_path[m.tool_call_id]] = i

    cutoff = len(messages) - keep_last
    changed = False
    collapsed: list[Message] = []
    for i, m in enumerate(messages):
        key = call_path.get(m.tool_call_id) if m.role == "tool" else None
        if key is not None and i < cutoff and last_index[key] != i:
            placeholder = f"[superseded: {key[0]} was called again later for {key[1]!r}]"
            if len(placeholder) < len(m.content):
                m = Message(role=m.role, content=placeholder, tool_call_id=m.tool_call_id, name=m.name)
                changed = True
        collapsed.append(m)
    return collapsed if changed else messages


def estimate_tokens(messages: list[Message]) -> int:
    """Rough token estimate (~4 chars/token). Avoids a tokenizer dependency."""
    total_chars = 0
    for msg in messages:
        total_chars += len(msg.content) + IMAGE_TOKENS * CHARS_PER_TOKEN * len(msg.images)
        total_chars += AUDIO_TOKENS * CHARS_PER_TOKEN * len(msg.audio)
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
            lines.append(f"Tool {m.name} returned: {head_and_tail(m.content, SUMMARY_TOOL_OUTPUT_CHARS)}")
    return "\n".join(lines)


def _summarize(messages: list[Message], provider: Provider, focus: str = "") -> str:
    transcript = _render_for_summary(messages)
    if focus:
        transcript += f"\n\nThe user asks the summary to focus on: {focus}"
    result = provider.complete(
        messages=[Message(role="user", content=transcript)],
        tools=[],
        system=SUMMARY_SYSTEM_PROMPT,
    )
    return result.content


def maybe_compact(
    messages: list[Message],
    provider: Provider,
    threshold: int = DEFAULT_COMPACT_THRESHOLD,
    keep_recent_turns: int = KEEP_RECENT_TURNS,
    keep_recent_tokens: int | None = None,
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
    if keep_recent_tokens is not None:
        # Large recent turns shouldn't survive just because they're recent: move the
        # cut later until the kept tail fits, always keeping the last turn.
        for boundary in boundaries[:-1]:
            if boundary > cut and estimate_tokens(messages[cut:]) > keep_recent_tokens:
                cut = boundary
    to_summarize, recent = messages[:cut], messages[cut:]

    if not _render_for_summary(to_summarize) or not recent:
        return messages

    summary = _summarize(to_summarize, provider)

    # Fold the summary into the first kept message's content rather than inserting a
    # new one, so the role sequence (and alternation) is exactly unchanged.
    first = recent[0]
    merged_first = Message(
        role=first.role,
        content=f"{SUMMARY_HEADING}{summary}{SUMMARY_SEPARATOR}{first.content}",
        tool_calls=first.tool_calls,
        tool_call_id=first.tool_call_id,
        name=first.name,
        images=first.images,
        checkpoint=first.checkpoint,
        checkpoint_after=first.checkpoint_after,
    )
    return [merged_first, *recent[1:]]


def compact_now(messages: list[Message], provider: Provider, focus: str = "") -> list[Message]:
    """Force-summarize the whole conversation immediately, regardless of threshold.

    Used by the TUI's /compact command. Unlike `maybe_compact`, which only folds
    older turns to keep a safe recent tail, this collapses everything into a
    single summary message so a user can reclaim context on demand. The summary
    is given role="assistant" (rather than "user") so the next user message
    still alternates correctly for providers like Anthropic that enforce it.
    """
    if not messages:
        return messages

    if not _render_for_summary(messages):
        return messages

    summary = _summarize(messages, provider, focus)
    return [Message(role="assistant", content=f"[Conversation summary]\n{summary}")]


# Arguments of old tool calls (a whole file given to write_file, a script in a heredoc) are kept
# to this many characters once the history no longer fits: the model sees what it did, the file
# on disk keeps the rest.
TRIMMED_ARGUMENT_CHARS = 600
LONG_ARGUMENT_CHARS = 1_500

TURN_SUMMARY_PROMPT = (
    "An AI coding agent is in the middle of a long task and its context is full. Below is the "
    "request and the steps it took so far. Summarize those steps so it can continue from the "
    "summary alone. Keep: files created or changed and what is in them now; what it tried that "
    "failed or proved nothing, so it isn't tried again; what the evidence showed (error "
    "messages, values, the likely cause); what is verified versus assumed; and the next step. "
    "Be concise; use short bullet points. Write it in the language of the request."
)
TURN_SUMMARY_LABEL = "Steps taken so far on the request below (summarized to free context):\n"


def trim_old_tool_arguments(messages: list[Message], threshold: int, keep_last: int) -> list[Message]:
    """Under context pressure, shortens long string arguments of tool calls older than the last
    `keep_last` messages (a file's whole content, a long script) to their beginning and end.
    Ids and names stay, so every call still pairs with its result."""
    if estimate_tokens(messages) <= threshold:
        return messages
    cutoff = len(messages) - keep_last
    changed = False
    out: list[Message] = []
    for i, m in enumerate(messages):
        if i < cutoff and m.role == "assistant" and m.tool_calls:
            calls = []
            for tc in m.tool_calls:
                arguments = tc.arguments
                if isinstance(arguments, dict) and any(
                    isinstance(v, str) and len(v) > LONG_ARGUMENT_CHARS for v in arguments.values()
                ):
                    arguments = {
                        k: head_and_tail(v, TRIMMED_ARGUMENT_CHARS) if isinstance(v, str) and len(v) > LONG_ARGUMENT_CHARS else v
                        for k, v in arguments.items()
                    }
                    tc = replace(tc, arguments=arguments)
                    changed = True
                calls.append(tc)
            m = replace(m, tool_calls=calls)
        out.append(m)
    return out if changed else messages


def compact_within_turn(
    messages: list[Message], provider: Provider, threshold: int, keep_recent_tokens: int
) -> list[Message]:
    """For a turn that outgrew the context by itself (maybe_compact only runs between turns):
    summarizes this turn's earlier steps into its request, keeping the most recent steps as
    they are. The request stays word for word (after the summary, as maybe_compact leaves it),
    the kept steps start with an assistant message whose calls all have their results, and the
    first file snapshot of the dropped steps moves onto it, so /undo and /rewind still restore
    the whole turn. Returns `messages` unchanged when there's nothing safe to fold."""
    if estimate_tokens(messages) <= threshold:
        return messages
    start = next((i for i in range(len(messages) - 1, -1, -1) if said_by_user(messages[i])), None)
    if start is None:
        return messages
    assistants = [i for i in range(start + 1, len(messages)) if messages[i].role == "assistant"]
    if len(assistants) < 3:
        return messages
    # Keep at least the last two steps; more while they fit in keep_recent_tokens.
    cut = assistants[-2]
    for i in reversed(assistants[1:-2]):
        if estimate_tokens(messages[i:]) > keep_recent_tokens:
            break
        cut = i
    steps, recent = messages[start + 1 : cut], messages[cut:]
    request = messages[start]
    # What came before: a summary of earlier turns (maybe_compact) and/or of this turn's earlier
    # steps (an earlier call of this function). The first is kept; the second goes into the new one.
    earlier, previous = "", ""
    if request.content.startswith(SUMMARY_HEADING) and SUMMARY_SEPARATOR in request.content:
        earlier = request.content[len(SUMMARY_HEADING) :].rpartition(SUMMARY_SEPARATOR)[0]
        earlier, _, previous = earlier.partition(TURN_SUMMARY_LABEL)
    asked = without_summary(request.content)
    lead = f"{asked}\n\n(Summary of the earlier steps on it:\n{previous.strip()})" if previous.strip() else asked
    text = _render_for_summary([Message(role="user", content=lead), *steps])
    if not text:
        return messages
    # The summary request has to fit in the same window: drop the middle if it wouldn't.
    text = head_and_tail(text, max(8_000, threshold * CHARS_PER_TOKEN * 3 // 4))
    result = provider.complete(
        messages=[Message(role="user", content=text)],
        tools=[],
        system=TURN_SUMMARY_PROMPT,
    )
    summary = (result.content or "").strip()
    if not summary:
        return messages
    earlier = f"{earlier.strip()}\n\n" if earlier.strip() else ""
    merged = replace(
        request,
        content=f"{SUMMARY_HEADING}{earlier}{TURN_SUMMARY_LABEL}{summary}{SUMMARY_SEPARATOR}{asked}",
    )
    first_snapshot = next((m.checkpoint for m in steps if m.checkpoint), None)
    if first_snapshot and recent:
        recent = [replace(recent[0], checkpoint=first_snapshot), *recent[1:]]
    return [*messages[:start], merged, *recent]


ABANDONED_BRANCH_SYSTEM_PROMPT = (
    "The user just rewound their conversation with an AI coding agent to an earlier point "
    "and is continuing down a different path; the messages below are what they're leaving "
    "behind. In 1-3 short sentences, say what that abandoned branch was trying to do and "
    "how far it got, so someone skimming a list of sessions later can tell whether it's "
    "worth coming back to. No preamble."
)


def summarize_abandoned_branch(messages: list[Message], provider: Provider) -> str | None:
    """A short description of a branch `Session.rewind()` just archived, for
    `Session.set_abandoned_summary()` — e.g. "Was adding CSV export to the reports
    page; got as far as a failing test for empty files." None if there was nothing
    to summarize (an empty or tool-output-only branch)."""
    transcript = _render_for_summary(messages)
    if not transcript:
        return None
    result = provider.complete(
        messages=[Message(role="user", content=transcript)],
        tools=[],
        system=ABANDONED_BRANCH_SYSTEM_PROMPT,
    )
    return result.content or None

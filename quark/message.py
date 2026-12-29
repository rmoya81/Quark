from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any


TRUNCATED_TEXT = "[truncated: the reply reached the output token limit (--max-tokens)]"
# Asked of the model after a reply that spent its whole output budget on reasoning (quark/agent.py).
OVERTHINKING_NUDGE = (
    "Your last reply used the whole output budget on reasoning and did nothing. Don't start "
    "over: act now with the next tool call (make the edit, or run the check), and keep any "
    "further reasoning short."
)
# Other turns Quark writes in the user's place: Momentum's reminders (quark/momentum.py NAME) and
# a Stop hook's reason.
QUARK_TURN_PREFIXES = ("[Momentum] ", "[Stop hook] ")


# Compaction folds its summary into the first message it keeps (quark/compact.py): that message
# reads "[Earlier conversation summary]\n<summary>\n\n---\n\n<what was said>".
SUMMARY_HEADING = "[Earlier conversation summary]\n"
SUMMARY_SEPARATOR = "\n\n---\n\n"


def without_summary(text: str) -> str:
    """A message's own text, without the summary compaction put in front of it. The summary is
    written by a model and may hold a "---" line of its own, so the text is what follows the last
    separator."""
    if isinstance(text, str) and text.startswith(SUMMARY_HEADING) and SUMMARY_SEPARATOR in text:
        return text.rpartition(SUMMARY_SEPARATOR)[2]
    return text


def written_by_quark(role: str | None, content: object) -> bool:
    """A user turn that Quark wrote to steer the model, not something the person said. The
    model needs it; titles, the history people see, exports and "go back to this message" leave
    it out. Told by its text, so conversations saved by earlier versions read the same."""
    if role != "user" or not isinstance(content, str):
        return False
    content = without_summary(content)
    return content == OVERTHINKING_NUDGE or content.startswith(QUARK_TURN_PREFIXES)


def from_a_person(text: str) -> str:
    """What someone sent (the user, a webhook, a scheduled task) as it is saved: unchanged,
    unless it reads like a turn Quark writes. Such text gets an invisible mark in front, so it
    is never taken for one and hidden from the history, the exports or the share page (a
    webhook could otherwise slip in an instruction nobody would see afterwards)."""
    if isinstance(text, str) and written_by_quark("user", text):
        return "\u200b" + text
    return text


def as_people_see_it(messages: list) -> list:
    """The conversation as it was shown while it happened: without the turns Quark wrote, and
    without the "[truncated…]" mark of a reply that only thought before Quark asked it to act
    (shown live as its reasoning only). Copies the messages it changes."""
    from dataclasses import replace

    shown = []
    for i, message in enumerate(messages):
        if written_by_quark(message.role, message.content):
            continue
        after = messages[i + 1] if i + 1 < len(messages) else None
        if (
            message.role == "assistant"
            and message.content.endswith(TRUNCATED_TEXT)
            and after is not None
            and written_by_quark(after.role, after.content)
        ):
            message = replace(message, content=message.content[: -len(TRUNCATED_TEXT)].rstrip())
        shown.append(message)
    return shown


def said_by_user(message) -> bool:
    """A user message the person wrote (a Message, or one as saved: a dict)."""
    if isinstance(message, dict):
        role, content = message.get("role"), message.get("content")
    else:
        role, content = message.role, message.content
    return role == "user" and not written_by_quark(role, content)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    # Set when the streamed arguments weren't valid JSON; the call is never run.
    invalid_arguments: str | None = None

    @classmethod
    def from_json(cls, id: str, name: str, raw: str) -> "ToolCall":
        try:
            arguments = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return cls(id=id, name=name, invalid_arguments=raw)
        if not isinstance(arguments, dict):
            return cls(id=id, name=name, invalid_arguments=raw)
        return cls(id=id, name=name, arguments=arguments)


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    # Images attached to a user message: {"media_type": "image/png", "data": <base64>}.
    images: list[dict[str, str]] = field(default_factory=list)
    # Audio a tool returned (MCP), for models that hear it: {"media_type": "audio/wav", "data": <base64>}.
    audio: list[dict[str, str]] = field(default_factory=list)
    # On an assistant message whose tool calls could change files: the snapshot of the
    # workspace taken just before they ran (see quark/checkpoints.py).
    checkpoint: str | None = None
    # On the last message of a turn that took a checkpoint: the snapshot taken when it ended.
    checkpoint_after: str | None = None
    # When it was said (Unix seconds); set by Session.append. Older sessions have none.
    at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # Leave out unset optional fields so older Quark versions can still read the session.
        for tc in data["tool_calls"]:
            if tc.get("invalid_arguments") is None:
                tc.pop("invalid_arguments", None)
        if not data.get("audio"):
            data.pop("audio", None)
        for key in ("checkpoint", "checkpoint_after", "at"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        # Ignore fields this version doesn't know, e.g. from a session saved by a newer Quark.
        known = {f.name for f in fields(ToolCall)}
        tool_calls = [ToolCall(**{k: v for k, v in tc.items() if k in known}) for tc in data.get("tool_calls", [])]
        return cls(
            role=data["role"],
            content=data.get("content", ""),
            tool_calls=tool_calls,
            tool_call_id=data.get("tool_call_id"),
            name=data.get("name"),
            images=list(data.get("images", [])),
            audio=list(data.get("audio", [])),
            checkpoint=data.get("checkpoint"),
            checkpoint_after=data.get("checkpoint_after"),
            at=data.get("at") if isinstance(data.get("at"), (int, float)) else None,
        )

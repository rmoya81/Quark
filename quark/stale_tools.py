"""Old tool failures that are no longer true, taken out of what the model reads.

A conversation can carry results such as "Error: unknown tool 'run_shell'" or "Unknown topic
'shell'" from a time when a tool really was missing (a bug in progressive tools, a run
without the shell). Once the tool is there again, some models keep believing the old error,
and their own refusals after it ("the shell is disabled in this session"), over the tool
list they are given, and refuse without even trying. A note in the system prompt was not
enough for every model, so the copy of the history sent to the model is repaired instead:

- each stale failure becomes a short result saying it was a fixed Quark problem and the tool
  works now;
- the user's latest message carries a note with the tools available now, saying that what
  was said earlier about missing tools is outdated.

The conversation file is never changed: only the request.
"""

from __future__ import annotations

import re
from dataclasses import replace

from .message import Message

_UNKNOWN_TOOL = re.compile(r"^Error: unknown tool '([^']+)'")
_UNKNOWN_TOPIC = re.compile(r"Unknown topic '([^']+)'")
# Words that, next to a tool's name, mean "I can't use it" (English and Spanish, the
# languages Quark's users write in).
_REFUSAL = re.compile(
    r"desactivad|deshabilitad|no est[aá] disponible|no tengo|no puedo (ejecutar|correr|usar)|no hay forma"
    r"|not available|unavailable|disabled|don't have|do not have|can't run|cannot run|no access to",
    re.I,
)
_TOOL_WORDS = {"run_shell": ("run_shell", "shell", "terminal", "comando", "command")}

NOTE = (
    "[Note from Quark, not from the user: {doubted} {verb} available now. Anything said earlier "
    "in this conversation about {them} being unknown, locked, disabled or unavailable is "
    "outdated: that was a problem in Quark, and it is fixed. If this message asks for "
    "something {them_short} can do, call {it}.]\n\n"
)


def _tools_of_topic(topic: str, available: set[str], topics: dict[str, list[str]]) -> list[str]:
    if topic in available:  # a tool's name given as the topic
        return [topic]
    return [name for name in topics.get(topic, []) if name in available]


def _refused_tools(content: str, available: set[str]) -> set[str]:
    """The available tools an assistant message says it can't use."""
    if not content or not _REFUSAL.search(content):
        return set()
    lowered = content.lower()
    return {name for name in available if any(word in lowered for word in _TOOL_WORDS.get(name, (name,)))}


def repair_history(
    messages: list[Message], available: set[str], topics: dict[str, list[str]] | None = None
) -> list[Message]:
    """The messages to send: `messages` itself when nothing is stale, otherwise a copy with
    stale failures replaced and a note on the last user message. `available` is the names of
    the tools offered in this request; `topics` maps a progressive topic to its tools."""
    topics = topics or {}
    last_user = max((i for i, m in enumerate(messages) if m.role == "user"), default=None)
    if last_user is None:
        return messages
    repaired = list(messages)
    replaced = False
    # Tools the model may still believe it lacks: failed or refused, and not used since.
    doubted: set[str] = set()
    last_doubt = -1  # where the latest failure or refusal is
    last_success = -1  # where the latest tool result that worked is
    for index, message in enumerate(messages):
        if message.role == "tool":
            content = message.content or ""
            match = _UNKNOWN_TOOL.match(content)
            if match and match.group(1) in available:
                replaced = True
                doubted.add(match.group(1))
                last_doubt = index
                repaired[index] = replace(
                    message,
                    content=(
                        f"This call failed earlier because of a problem in Quark, since fixed: "
                        f"{match.group(1)} is available now. Call it again if it's still needed."
                    ),
                )
                continue
            missing = [m.group(1) for m in _UNKNOWN_TOPIC.finditer(content)]
            now = [tool for topic in missing for tool in _tools_of_topic(topic, available, topics)]
            if now:
                replaced = True
                doubted.update(now)
                last_doubt = index
                repaired[index] = replace(
                    message,
                    content=f"Unlocked: {', '.join(dict.fromkeys(now))}. They're available now.",
                )
            elif not content.startswith("Error"):
                doubted.discard(message.name)  # it worked since: nothing left to doubt
                if message.name != "request_tools":
                    last_success = index
        elif message.role == "assistant" and index < last_user:
            refused = _refused_tools(message.content, available)
            if refused:
                doubted |= refused
                last_doubt = index
    if not replaced and not doubted:
        return messages
    # Once a tool has worked after the last failure or refusal, the model knows it has tools
    # again: the note would only repeat itself on every turn (an old failure of a tool nobody
    # needed since, such as web_fetch, would keep it forever).
    if not doubted or last_success > last_doubt:
        return repaired
    user = repaired[last_user]
    names = sorted(doubted)
    several = len(names) > 1
    note = NOTE.format(
        doubted=", ".join(names),
        verb="are" if several else "is",
        them="them" if several else "it",
        them_short="they" if several else "it",
        it="them" if several else "it",
    )
    repaired[last_user] = replace(user, content=note + (user.content or ""))
    return repaired

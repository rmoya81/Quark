"""/export and `quark sessions export|import`: a conversation as Markdown (to read or share) or
as JSON (to keep, move to another machine and import again exactly as it was)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .commands import readable_command_output
from .message import Message
from .session import Session, first_words, validate_name

FORMAT = "quark-session"
VERSION = 1
FORMATS = ("md", "json")
MAX_TOOL_OUTPUT = 2000  # characters of each tool result kept in the Markdown version


def export_json(session: Session) -> str:
    """The whole conversation, with everything Quark needs to open it again: messages (tool
    calls, images and checkpoints included), token usage and where it was branched from."""
    return json.dumps(
        {
            "format": FORMAT,
            "version": VERSION,
            "name": session.name,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "messages": [m.to_dict() for m in session.messages],
            "usage": session.usage,
            "parent": session.parent,
        },
        indent=2,
        ensure_ascii=False,
    ) + "\n"


def _fence(text: str) -> str:
    """A code fence longer than any run of backticks inside `text`."""
    longest = run = 0
    for char in text:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


def _call_line(call) -> str:
    try:
        arguments = json.loads(call.arguments) if isinstance(call.arguments, str) else call.arguments
    except (TypeError, ValueError):
        arguments = call.arguments
    shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items()) if isinstance(arguments, dict) else str(arguments)
    if len(shown) > 200:
        shown = shown[:197] + "..."
    return f"`{call.name}({shown})`"


def export_markdown(session: Session) -> str:
    """The conversation for a person to read: what each side said, the tools Quark used and
    the start of what they returned (long results are cut)."""
    title = first_words([m.to_dict() for m in session.messages]) or session.name
    lines = [f"# {title}", "", f"_Quark conversation `{session.name}`, exported {time.strftime('%Y-%m-%d %H:%M')}._", ""]
    names = {}
    for message in session.messages:
        if message.role == "system":
            continue
        if message.role == "user":
            lines += ["## You", "", readable_command_output(message.content).strip()]
            if message.images:
                lines += ["", f"_({len(message.images)} image(s) attached)_"]
            lines.append("")
        elif message.role == "assistant":
            if message.content.strip():
                lines += ["## Quark", "", message.content.strip(), ""]
            for call in message.tool_calls:
                names[call.id] = call.name
                lines += [f"- Tool: {_call_line(call)}"]
            if message.tool_calls:
                lines.append("")
        elif message.role == "tool":
            output = message.content
            cut = len(output) > MAX_TOOL_OUTPUT
            if cut:
                output = output[:MAX_TOOL_OUTPUT]
            fence = _fence(output)
            name = message.name or names.get(message.tool_call_id or "", "tool")
            lines += [
                "<details><summary>Result of " + name + ("" if not cut else " (cut)") + "</summary>",
                "",
                fence,
                output.rstrip(),
                fence,
                "",
                "</details>",
                "",
            ]
    return "\n".join(lines).rstrip() + "\n"


def export_text(session: Session, fmt: str) -> str:
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format {fmt!r}: use md or json")
    return export_markdown(session) if fmt == "md" else export_json(session)


def export_filename(session: Session, fmt: str) -> str:
    return f"{session.name}.{fmt}"


def parse_export(text: str) -> dict:
    """Checks an exported JSON file and returns its data. Also takes a session file copied
    straight from ~/.quark/sessions (no "format" key)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"not a JSON file ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise ValueError("not a Quark conversation (no message list)")
    if data.get("format", FORMAT) != FORMAT:
        raise ValueError(f"unknown format {data.get('format')!r}")
    if int(data.get("version", VERSION)) > VERSION:
        raise ValueError("exported by a newer Quark: update Quark to import it")
    try:
        [Message.from_dict(m) for m in data["messages"]]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"a message is malformed ({exc})") from exc
    return data


def import_session(text: str, directory: Path, name: str | None = None, force: bool = False) -> Session:
    """Saves an exported conversation as a session in `directory` (a sessions directory) and
    returns it. Keeps the exported name unless `name` is given; refuses to overwrite an
    existing conversation unless `force`."""
    data = parse_export(text)
    name = validate_name(name or data.get("name") or Session.unused_name(directory, "imported"))
    path = directory / f"{name}.json"
    if path.exists() and not force:
        raise FileExistsError(f"there is already a conversation '{name}' here: pick another name or force it")
    directory.mkdir(parents=True, exist_ok=True)
    session = Session.__new__(Session)
    session.name, session.directory, session.path = name, directory, path
    session.messages = [Message.from_dict(m) for m in data["messages"]]
    session.usage = data.get("usage") or {}
    parent = data.get("parent")
    session.parent = parent if isinstance(parent, dict) else None
    session._write()
    return session


def export_command(session: Session, argument: str, default_dir: Path) -> str:
    """/export [md|json] [PATH]: writes the conversation to a file (Markdown by default, in
    the workspace unless PATH says otherwise) and says where."""
    words = argument.split()
    fmt = None
    if words and words[0].lower().lstrip(".") in FORMATS:
        fmt = words.pop(0).lower().lstrip(".")
    if not session.messages:
        return "Nothing to export: the conversation is empty."
    target = Path(" ".join(words)).expanduser() if words else None
    if fmt is None:
        suffix = target.suffix.lower().lstrip(".") if target is not None else ""
        fmt = suffix if suffix in FORMATS else "md"
    if target is None:
        target = default_dir / export_filename(session, fmt)
    elif not target.is_absolute():
        target = default_dir / target
    if target.is_dir():
        target = target / export_filename(session, fmt)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(export_text(session, fmt), encoding="utf-8")
    except OSError as exc:
        return f"Error: couldn't write {target}: {exc}"
    return f"Exported {len(session.messages)} message(s) to {target}" + (
        " (import it elsewhere with `quark sessions import FILE`)." if fmt == "json" else "."
    )

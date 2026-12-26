"""/export, /share and `quark sessions export|import`: a conversation as a web page (one HTML
file to share, see export_html.py), as Markdown (to read or share), or as JSON (to keep, move to
another machine and import again exactly as it was). The page and the Markdown hide keys,
tokens and private addresses; the JSON keeps everything, so it is for you, not for sharing."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .commands import readable_command_output
from .message import Message, as_people_see_it
from .secrets import ShareRedactor
from .session import Session, first_words, validate_name

FORMAT = "quark-session"
VERSION = 1
FORMATS = ("html", "md", "json")
SHARE_FORMATS = ("html", "md")  # the ones that hide secrets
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


def _call_line(call, hide=lambda text: text) -> str:
    try:
        arguments = json.loads(call.arguments) if isinstance(call.arguments, str) else call.arguments
    except (TypeError, ValueError):
        arguments = call.arguments
    shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items()) if isinstance(arguments, dict) else str(arguments)
    shown = hide(shown)  # before cutting it, or half a key could stay
    if len(shown) > 200:
        shown = shown[:197] + "..."
    return f"`{call.name}({shown})`"


def export_markdown(session: Session, redactor: ShareRedactor | None = None, lang: str | None = None, tools: bool = True) -> str:
    """The conversation for a person to read, in `lang`: what each side said, the tools Quark
    used and the start of what they returned (long results are cut; none without `tools`).
    Secrets are hidden (see ShareRedactor)."""
    from .export_html import words

    w = words(lang)
    hide = redactor if redactor is not None else ShareRedactor.for_machine(getattr(session, "workspace", None))
    counted = getattr(hide, "hidden", 0)
    title = hide(first_words([m.to_dict() for m in session.messages]) or session.name)
    if isinstance(hide, ShareRedactor):
        hide.hidden = counted  # the title repeats the first message: count what's hidden once
    lines = [f"# {title}", "", f"_{w('conversation')} `{hide(session.name)}`, {w('exported', when=time.strftime('%Y-%m-%d %H:%M'))}._", ""]
    if not tools:
        lines += [f"_{w('no_tools')}_", ""]
    names = {}
    for message in as_people_see_it(session.messages):
        if message.role == "system":
            continue
        if message.role == "user":
            lines += [f"## {w('you')}", "", hide(readable_command_output(message.content).strip())]
            if message.images:
                lines += ["", f"_{w('images', n=len(message.images))}_"]
            lines.append("")
        elif message.role == "assistant":
            if message.content.strip():
                lines += ["## Quark", "", hide(message.content.strip()), ""]
            for call in message.tool_calls if tools else ():
                names[call.id] = call.name
                lines += [f"- {w('tool')}: {_call_line(call, hide)}"]
            if message.tool_calls and tools:
                lines.append("")
        elif message.role == "tool" and tools:
            output = hide(message.content)
            cut = len(output) > MAX_TOOL_OUTPUT
            if cut:
                output = output[:MAX_TOOL_OUTPUT]
            fence = _fence(output)
            name = message.name or names.get(message.tool_call_id or "", "tool")
            lines += [
                "<details><summary>" + w("result_of", name=name) + (w("result_cut") if cut else "") + "</summary>",
                "",
                fence,
                output.rstrip(),
                fence,
                "",
                "</details>",
                "",
            ]
    return "\n".join(lines).rstrip() + "\n"


def export_text(
    session: Session, fmt: str, redactor: ShareRedactor | None = None, lang: str | None = None, tools: bool = True
) -> str:
    """The conversation in `fmt`. For html and md, `redactor` (by default one for this
    machine) hides the secrets, and counts them in its `hidden`; `lang` is the language of the
    page's own words and without `tools` only what each side said goes in. JSON is always all."""
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format {fmt!r}: use html, md or json")
    if fmt == "html":
        from .export_html import export_html

        return export_html(session, redactor, lang, tools)
    return export_markdown(session, redactor, lang, tools) if fmt == "md" else export_json(session)


def hidden_note(redactor: ShareRedactor, fmt: str) -> str:
    """One sentence on what was hidden, for the person who exported."""
    if fmt == "json":
        return "The JSON keeps everything, keys included: it is for you, not for sharing (use /share)."
    if redactor.hidden:
        return f"Hid {redactor.hidden} key(s), token(s) or private address(es); review it before sharing."
    return "No keys or tokens found to hide; review it before sharing."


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


def saved_session(directory: Path, name: str):
    """A saved conversation of `directory`, read only to export it (it is not opened: whoever
    has it open keeps it as it is)."""
    from types import SimpleNamespace

    validate_name(name)
    path = directory / f"{name}.json"
    if not path.is_file():
        raise FileNotFoundError(f"No session named '{name}'.")
    data = json.loads(path.read_text(encoding="utf-8"))
    return SimpleNamespace(
        name=name,
        messages=[Message.from_dict(m) for m in data.get("messages", [])],
        usage=data.get("usage") or {},
        parent=data.get("parent"),
    )


# "/share only" (or solo, només): just what each side said, easy to type on a phone.
NO_TOOLS = ("--no-tools", "--sin-herramientas", "--sense-eines", "only", "solo", "només", "nomes")


def split_share_options(argument: str) -> tuple[list[str], bool, str | None]:
    """The words of /export or /share without its options: --no-tools (only what each side
    said) and --lang CODE (the page's own words). Returns (words, tools, lang)."""
    words, tools, lang = [], True, None
    items = argument.split()
    while items:
        word = items.pop(0)
        if word.lower() in NO_TOOLS:
            tools = False
        elif word.lower() == "--lang" and items:
            lang = items.pop(0).lower()
        elif word.lower().startswith("--lang="):
            lang = word.split("=", 1)[1].lower()
        else:
            words.append(word)
    return words, tools, lang


def export_command(session: Session, argument: str, default_dir: Path, default_format: str = "md") -> str:
    """/export [html|md|json] [--no-tools] [--lang en|es|ca] [PATH]: writes the conversation
    to a file (Markdown by default, in the workspace unless PATH says otherwise) and says where.
    /share is the same with the web page as default."""
    words, tools, lang = split_share_options(argument)
    fmt = None
    if words and words[0].lower().lstrip(".") in FORMATS:
        fmt = words.pop(0).lower().lstrip(".")
    if not session.messages:
        return "Nothing to export: the conversation is empty."
    target = Path(" ".join(words)).expanduser() if words else None
    if fmt is None:
        suffix = target.suffix.lower().lstrip(".") if target is not None else ""
        fmt = suffix if suffix in FORMATS else default_format
    if target is None:
        target = default_dir / export_filename(session, fmt)
    elif not target.is_absolute():
        target = default_dir / target
    if target.is_dir():
        target = target / export_filename(session, fmt)
    redactor = ShareRedactor.for_machine(default_dir)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(export_text(session, fmt, redactor, lang, tools), encoding="utf-8")
    except OSError as exc:
        return f"Error: couldn't write {target}: {exc}"
    done = f"Exported {len(session.messages)} message(s) to {target}"
    if fmt == "json":
        return done + " (import it elsewhere with `quark sessions import FILE`). " + hidden_note(redactor, fmt)
    if fmt == "html":
        done += " (opens in any browser, nothing to install)"
    return done + ". " + hidden_note(redactor, fmt)

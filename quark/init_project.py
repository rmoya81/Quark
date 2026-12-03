from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from .agent import Agent, OnTool
from .message import Message
from .session import MemorySession
from .tools.base import ToolRegistry

GUIDE_NAMES = ("QUARK.md", "AGENTS.md")

INIT_PROMPT = """Investigate this project to write {name}, a guide for AI coding agents working in it.

Start by listing the root. Read the existing {name} if there is one, the README, the manifests
(pyproject.toml, package.json, Cargo.toml, go.mod, ...) and configuration files that exist, then
explore the main source and test directories and read their important files.

Then reply with ONLY the complete Markdown content of {name}, with no preamble: what the project
is, how it is laid out, how to install, run and test it, its conventions, and its gotchas. Every
statement must come from a file you read; leave out what you couldn't confirm. Keep it short."""

EMPTY_GUIDE = "# {project}\n\nThis repository is empty so far. Update this guide as the project takes shape.\n"


class InitError(Exception):
    pass


def guide_path(workspace: Path) -> Path:
    """The existing QUARK.md, else an existing AGENTS.md, else a new QUARK.md."""
    for name in GUIDE_NAMES:
        if (workspace / name).is_file():
            return workspace / name
    return workspace / GUIDE_NAMES[0]


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _strip_fence(text: str) -> str:
    text = text.strip()
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        text = "\n".join(lines[1:-1]).strip()
    return text


def generate_guide(
    agent: Agent,
    focus: str = "",
    on_tool: OnTool | None = None,
    cancel: threading.Event | None = None,
    messages_out: list[Message] | None = None,
) -> Path:
    """Has the model investigate the workspace with read-only tools and writes the guide.
    Nothing is saved if the investigation read nothing, the output is empty, the run was
    cancelled, or the guide changed on disk meanwhile."""
    read_file = agent.tools.get("read_file")
    workspace = read_file.workspace
    target = guide_path(workspace)
    before = _digest(target)

    entries = [p for p in workspace.iterdir() if p.name not in {".git"}]
    if not entries:
        target.write_text(EMPTY_GUIDE.format(project=workspace.name), encoding="utf-8")
        return target

    tools = ToolRegistry(
        [agent.tools.get(name) for name in ("read_file", "list_dir", "search_files")],
        agent.tools.evidence,
        agent.tools.read_roots,
    )
    investigator = Agent(
        provider=agent.provider,
        tools=tools,
        session=MemorySession(),
        compact_threshold=agent.compact_threshold,
    )
    reads: list[str] = []

    def track(name: str, arguments: dict, output: str | None) -> None:
        if name == "read_file" and output is not None and not output.startswith("Error"):
            reads.append(arguments.get("path", ""))
        if on_tool:
            on_tool(name, arguments, output)

    prompt = INIT_PROMPT.format(name=target.name)
    if focus:
        prompt += f"\n\nPay special attention to: {focus}"
    reply = investigator.step(prompt, on_tool=track, cancel=cancel)
    if messages_out is not None:
        messages_out.extend(investigator.session.messages)

    if cancel is not None and cancel.is_set():
        raise InitError(f"Cancelled; {target.name} was not changed.")
    if not reads:
        raise InitError(f"The model didn't read any files, so {target.name} was not written.")
    content = _strip_fence(reply)
    if not content or content.startswith(("Stopped:", "Reached the maximum")):
        raise InitError(f"No usable guide was produced, so {target.name} was not written.")
    if _digest(target) != before:
        raise InitError(f"{target.name} changed while it was being generated; it was left as is.")

    target.write_text(content + "\n", encoding="utf-8")
    agent.tools.evidence.forget(target.resolve())
    return target

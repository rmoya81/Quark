"""Markdown slash commands, written for another agent or for Quark itself: Claude
Code's `.claude/commands/*.md` and Cursor's `.cursor/commands/*.md` use the same
shape, so Quark reads them too, alongside its own `.agents/commands/` (workspace)
and `~/.quark/commands/` (user-wide).

A command is a `<name>.md` file, optionally with frontmatter:

    ---
    description: Review this diff for security issues
    ---
    Review the current diff for security issues. Focus on: $ARGUMENTS

Typing `/review-security auth,payments` sends the body to the model as the next
message, with `$ARGUMENTS` replaced by everything typed after the command name
and `$1`, `$2`, ... by its whitespace-split parts (`$1` = "auth,payments" here,
since it's one word; quote to keep spaces together). A file in a subdirectory is
namespaced with ':' to match Claude Code, e.g. `review/security.md` becomes
`/review:security`.

Unlike a skill, there's no approval gate: a custom command is just a stored
prompt, no different from typing it out by hand, so it loads unconditionally
wherever one of these directories exists."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

MAX_COMMANDS = 50
MAX_COMMAND_BYTES = 32 * 1024
MAX_POSITIONAL_ARGS = 9


@dataclass
class UserCommand:
    name: str
    description: str
    body: str


def command_roots(workspace: Path, user_dir: Path) -> list[Path]:
    return [
        user_dir / "commands",
        workspace / ".agents" / "commands",
        workspace / ".claude" / "commands",
        workspace / ".cursor" / "commands",
    ]


def _parse(text: str) -> tuple[str, str]:
    """(description, body): the frontmatter's `description` (if any) and the
    rest of the file with that frontmatter block removed."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return "", text
    description = ""
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return description, "".join(lines[index + 1 :])
        key, sep, value = line.partition(":")
        if sep and key.strip() == "description":
            description = value.strip().strip("'\"")
    return "", text


def _namespaced_name(root: Path, path: Path) -> str:
    return ":".join(path.relative_to(root).with_suffix("").parts)


def discover_commands(roots: list[Path]) -> list[UserCommand]:
    """Valid commands from `roots` (including their subdirectories), first match
    per name wins, at most MAX_COMMANDS."""
    commands: dict[str, UserCommand] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            if not path.is_file() or path.stat().st_size > MAX_COMMAND_BYTES:
                continue
            name = _namespaced_name(root, path)
            if not name or name in commands:
                continue
            description, body = _parse(path.read_text(encoding="utf-8", errors="replace"))
            commands[name] = UserCommand(name=name, description=description, body=body.strip())
            if len(commands) >= MAX_COMMANDS:
                return list(commands.values())
    return list(commands.values())


def render_command(command: UserCommand, argument: str) -> str:
    """Substitutes `$ARGUMENTS` (the whole argument string) and `$1`, `$2`, ...
    (its whitespace-split parts, quotes respected) into the command's body."""
    text = command.body.replace("$ARGUMENTS", argument)
    try:
        parts = shlex.split(argument)
    except ValueError:
        parts = argument.split()
    for index in range(MAX_POSITIONAL_ARGS, 0, -1):  # 9 down to 1, so "$10" can't match "$1" + "0"
        text = text.replace(f"${index}", parts[index - 1] if index <= len(parts) else "")
    return text

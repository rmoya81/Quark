"""Tool names for people, for the terminal: the same words the page uses in English
(desktop/src/i18n/en.json, "toolname.*"), so a step reads alike everywhere."""

from __future__ import annotations

TOOL_NAMES = {
    'delete_directory': 'Delete a folder',
    'delete_file': 'Delete a file',
    'edit_file': 'Edit a file',
    'find_definition': 'Find a definition',
    'find_references': 'Find uses',
    'forget': 'Forget',
    'goal': 'Goal',
    'install_language_server': 'Install a language server',
    'list_dir': 'Look in a folder',
    'load_skill': 'Load a skill',
    'read_file': 'Read a file',
    'remember': 'Remember',
    'request_tools': 'Ask for more tools',
    'run_mcp_code': 'Run MCP code',
    'run_shell': 'Run a command',
    'search_files': 'Search the files',
    'spawn_agent': 'Helper agent',
    'web_fetch': 'Read a web page',
    'web_search': 'Search the web',
    'write_file': 'Write a file',
}

_ARGUMENT_KEYS = ("path", "command", "query", "pattern", "url", "task", "name", "topics")


def tool_name(name: str, translate: bool = False) -> str:
    """'run_shell' -> 'Run a command'; an MCP or plugin tool keeps its own name. `translate`:
    in the terminal's language (quark/i18n.py), for the terminal only."""
    if translate and name in TOOL_NAMES:
        from .i18n import tr

        return tr(TOOL_NAMES[name])
    return TOOL_NAMES.get(name, name)


def describe_step(name: str, arguments: dict, width: int = 100, translate: bool = False) -> str:
    """'Read a file README.md': the tool as people say it and its main argument."""
    for key in _ARGUMENT_KEYS:
        value = arguments.get(key)
        if value:
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            text = " ".join(str(value).split())
            if text in (".", "./"):  # the project itself: the tool's name already says it
                break
            if len(text) > width:
                text = text[: width - 1] + "…"
            return f"{tool_name(name, translate)}: {text}"
    return tool_name(name, translate)


def describe_outcome(output: str) -> str:
    """'✓ 12 lines' or '✗ the first line of the error'."""
    text = output.strip()
    if output.startswith("Error"):
        return f"✗ {text.splitlines()[0][:120] if text else output}"
    lines = len(text.splitlines()) if text else 0
    return "✓ no output" if not lines else f"✓ {lines:,} line{'' if lines == 1 else 's'}"

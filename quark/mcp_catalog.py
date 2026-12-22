"""A short catalog of well-known, standard MCP servers (from the official
modelcontextprotocol/servers reference collection), so adding one doesn't mean
hand-writing JSON and guessing a package name. `quark mcp add <name>` resolves
an entry here into `~/.quark/mcp.json`; the servers it starts are the same
stdio processes `--mcp-mode` already knows how to run."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import MCP_CONFIG_PATH


@dataclass(frozen=True)
class CatalogServer:
    name: str
    description: str
    command: str
    args: list[str]
    needs_path: bool = False  # True: a directory/repository path is appended to args


CATALOG: list[CatalogServer] = [
    CatalogServer(
        "filesystem",
        "Read/write files under one given directory (sandboxed to it).",
        "npx",
        ["-y", "@modelcontextprotocol/server-filesystem"],
        needs_path=True,
    ),
    CatalogServer(
        "fetch",
        "Fetch a web page and convert it to Markdown.",
        "uvx",
        ["mcp-server-fetch"],
    ),
    CatalogServer(
        "git",
        "Read commits, diffs, branches and status of a git repository.",
        "uvx",
        ["mcp-server-git", "--repository"],
        needs_path=True,
    ),
    CatalogServer(
        "memory",
        "A simple persistent knowledge-graph memory store.",
        "npx",
        ["-y", "@modelcontextprotocol/server-memory"],
    ),
    CatalogServer(
        "time",
        "Current time and timezone conversions.",
        "uvx",
        ["mcp-server-time"],
    ),
    CatalogServer(
        "ocr",
        "Quark's own OCR for scanned PDFs and images (needs Tesseract and Poppler installed).",
        "quark",
        ["ocr-server"],
    ),
    CatalogServer(
        "sequential-thinking",
        "A structured, step-by-step reasoning scratchpad.",
        "npx",
        ["-y", "@modelcontextprotocol/server-sequential-thinking"],
    ),
]


def find(name: str) -> CatalogServer | None:
    return next((server for server in CATALOG if server.name == name), None)


def build_entry(server: CatalogServer, path: str | None) -> dict:
    args = list(server.args)
    if server.needs_path:
        if not path:
            raise ValueError(
                f"'{server.name}' needs a directory path: quark mcp add {server.name} <path>"
            )
        args.append(path)
    return {"command": server.command, "args": args}


def load_configured(config_path: Path = MCP_CONFIG_PATH) -> dict:
    if not config_path.is_file():
        return {}
    try:
        return json.loads(config_path.read_text(encoding="utf-8")).get("mcpServers", {})
    except (json.JSONDecodeError, AttributeError):
        return {}


def add_server(
    key: str, entry: dict, config_path: Path = MCP_CONFIG_PATH, force: bool = False
) -> bool:
    """Adds `entry` under `key` in the saved MCP config. Returns False (no write)
    if `key` is already configured and `force` is False."""
    servers = load_configured(config_path)
    if key in servers and not force:
        return False
    servers[key] = entry
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")
    return True


def remove_server(key: str, config_path: Path = MCP_CONFIG_PATH) -> bool:
    """Removes `key` from the saved MCP config, keeping every other key of the file. Returns
    False (no write) when it isn't there."""
    if not config_path.is_file():
        return False
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict) or key not in servers:
        return False
    del servers[key]
    config_path.write_text(json.dumps(data, indent=2) + "\n")
    return True


# Other tools save their MCP server list under their own top-level key, but each
# individual entry already has the same shape Quark understands: "command"/"args"
# (+ optional "cwd"/"env") for a local process, or "url" (+ optional "headers") for
# a remote one. An extra key such as VS Code's "type" is simply ignored.
IMPORT_KEYS = ("mcpServers", "servers")


def _is_importable(entry: Any) -> bool:
    return isinstance(entry, dict) and ("command" in entry or "url" in entry)


def read_importable(source_path: Path) -> dict[str, dict]:
    """The server entries found in `source_path` (a Claude Desktop/Code, Cursor or
    VS Code MCP config file) that Quark can run as they are. Raises ValueError if
    the file isn't readable JSON or has neither a 'mcpServers' nor a 'servers' table."""
    try:
        data = json.loads(source_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"can't read {source_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source_path} isn't valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{source_path} isn't a JSON object")
    for key in IMPORT_KEYS:
        table = data.get(key)
        if isinstance(table, dict):
            return {name: entry for name, entry in table.items() if _is_importable(entry)}
    raise ValueError(f"{source_path} has neither 'mcpServers' nor 'servers'")


def import_servers(
    source_path: Path, config_path: Path = MCP_CONFIG_PATH, force: bool = False
) -> tuple[list[str], list[str]]:
    """Merges every importable entry from `source_path` into `config_path`. Returns
    (added, skipped) names; a name already configured is skipped unless `force`."""
    incoming = read_importable(source_path)
    servers = load_configured(config_path)
    added, skipped = [], []
    for name, entry in incoming.items():
        if name in servers and not force:
            skipped.append(name)
            continue
        servers[name] = entry
        added.append(name)
    if added:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")
    return added, skipped

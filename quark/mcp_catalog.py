"""A short catalog of well-known, standard MCP servers (from the official
modelcontextprotocol/servers reference collection), so adding one doesn't mean
hand-writing JSON and guessing a package name. `quark mcp add <name>` resolves
an entry here into `~/.quark/mcp.json`; the servers it starts are the same
stdio processes `--mcp-mode` already knows how to run."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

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

"""Language servers for Quark: diagnostics after every edit, plus find_definition and
find_references. See attach_lsp()."""

from __future__ import annotations

import atexit
import json
import threading
from pathlib import Path
from typing import Any

from ..tools.base import ToolRegistry
from ..tools.workspace import WorkspaceError, resolve_within
from .client import LspClient, LspError
from .manager import LspManager, format_diagnostics
from .servers import DEFAULT_SERVERS, LSP_MODES, ServerSpec, configured_servers, resolve_lsp_mode
from .tools import FindDefinitionTool, FindReferencesTool

EDIT_TOOLS = ("write_file", "edit_file")

# One manager (so one process per language server) per workspace and server setup, shared
# by every agent in this process: `quark web` and Telegram build one agent per conversation.
_MANAGERS: dict[tuple, LspManager] = {}
_MANAGERS_LOCK = threading.Lock()


def shared_manager(workspace: Path, saved_config: dict) -> LspManager:
    servers = configured_servers(saved_config)
    timeout = saved_config.get("lsp_timeout")
    key = (str(workspace), json.dumps(saved_config.get("lsp_servers") or {}, sort_keys=True, default=str), str(timeout))
    with _MANAGERS_LOCK:
        manager = _MANAGERS.get(key)
        if manager is None:
            manager = LspManager(workspace, servers)
            if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0:
                manager.timeout = float(timeout)
                manager.first_timeout = max(float(timeout), manager.first_timeout)
            if not _MANAGERS:
                atexit.register(close_all)
            _MANAGERS[key] = manager
        return manager


def close_all() -> None:
    with _MANAGERS_LOCK:
        managers = list(_MANAGERS.values())
        _MANAGERS.clear()
    for manager in managers:
        manager.close()



def attach_lsp(
    registry: ToolRegistry,
    workspace: Path,
    saved_config: dict,
    mode: str | None = None,
    progressive: bool = False,
) -> LspManager | None:
    """Wires language servers into `registry`: every successful write_file/edit_file gets
    the server's diagnostics for that file appended, and find_definition/find_references
    are added (behind a "code" topic with --progressive-tools). Returns the manager, shared
    per workspace and closed at exit, or None when LSP is off or no server is installed. Servers start lazily,
    on the first edit or lookup of a file they handle."""
    if resolve_lsp_mode(mode, saved_config) == "off":
        return None
    resolved = workspace.expanduser().resolve()
    manager = shared_manager(resolved, saved_config)
    if not manager.available():
        return None

    def after(name: str, arguments: dict[str, Any], result: str) -> str:
        if name not in EDIT_TOOLS or not isinstance(result, str) or not result.startswith(("Wrote ", "Edited ")):
            return result
        path = arguments.get("path")
        if not isinstance(path, str):
            return result
        try:
            target = resolve_within(resolved, path)
        except WorkspaceError:
            return result
        report = manager.diagnostics(target, path)
        return f"{result}\n\n{report}" if report else result

    registry.after_run.append(after)
    tools = [FindDefinitionTool(resolved, manager), FindReferencesTool(resolved, manager)]
    request_tools = registry.get("request_tools") if progressive else None
    if request_tools is not None and hasattr(request_tools, "add_topic"):
        from ..tools.meta import ToolTopic

        request_tools.add_topic(
            ToolTopic("code", "find_definition, find_references — jump to a symbol's definition or its uses.", lambda: tools, ("find_definition", "find_references"))
        )
    else:
        for tool in tools:
            registry.register(tool)
    return manager


__all__ = [
    "DEFAULT_SERVERS",
    "LSP_MODES",
    "LspClient",
    "LspError",
    "LspManager",
    "ServerSpec",
    "attach_lsp",
    "close_all",
    "shared_manager",
    "configured_servers",
    "format_diagnostics",
    "resolve_lsp_mode",
]

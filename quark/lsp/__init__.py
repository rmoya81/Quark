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
from .install import detect_languages
from .tools import FindDefinitionTool, FindReferencesTool, InstallServerTool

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
    missing = missing_languages(manager, resolved) if saved_config.get("lsp_offer_install", True) is not False else []
    if not manager.available() and not missing:
        return None
    offered: set[str] = set()
    navigation: dict[str, bool] = {"registered": False}

    def register_navigation() -> None:
        if navigation["registered"] or not manager.available():
            return
        navigation["registered"] = True
        tools = [FindDefinitionTool(resolved, manager), FindReferencesTool(resolved, manager)]
        request_tools = registry.get("request_tools") if progressive else None
        if request_tools is not None and hasattr(request_tools, "add_topic"):
            from ..tools.meta import ToolTopic

            request_tools.add_topic(
                ToolTopic(
                    "code",
                    "find_definition, find_references — jump to a symbol's definition or its uses.",
                    lambda: tools,
                    ("find_definition", "find_references"),
                )
            )
        else:
            for tool in tools:
                registry.register(tool)

    from .install import recipe_for

    installable = [language for language in missing if recipe_for(language) is not None]
    unchecked = set(missing)
    installer: InstallServerTool | None = None
    if installable:
        def installed(tool: InstallServerTool) -> None:
            register_navigation()
            if not tool.languages:
                registry.unregister(tool.name)

        installer = InstallServerTool(manager, installable, on_installed=installed)
        registry.register(installer)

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
        if report is None and unchecked:
            report = _offer(installer, unchecked, target, offered)
        return f"{result}\n\n{report}" if report else result

    registry.after_run.append(after)
    register_navigation()
    return manager


def missing_languages(manager: LspManager, workspace: Path) -> list[str]:
    """Languages the project uses for which no server is installed."""
    from .install import EXTENSIONS

    missing = []
    for language in detect_languages(workspace):
        extensions = [ext for ext, key in EXTENSIONS.items() if key == language]
        if not any(manager.candidates(Path(f"x{ext}")) for ext in extensions):
            missing.append(language)
    return missing


def _offer(installer: InstallServerTool | None, unchecked: set[str], target: Path, offered: set[str]) -> str | None:
    """Once per language and conversation: tell the model this edit went unchecked and how to
    fix that. The user is still asked before anything is installed."""
    from .install import EXTENSIONS, LANGUAGE_LABELS, MANUAL, recipe_for

    language = EXTENSIONS.get(target.suffix.lower())
    if language is None or language not in unchecked or language in offered:
        return None
    offered.add(language)
    label = LANGUAGE_LABELS.get(language, language)
    recipe = recipe_for(language) if installer is not None and language in installer.languages else None
    if recipe is None:
        return f"[No language server for {label} is installed, so this edit wasn't checked for errors. The user could install {MANUAL.get(language, 'one')}.]"
    return (
        f"[No language server for {label} is installed, so this edit wasn't checked for errors. "
        f'If the user would like errors shown after each edit, call install_language_server with language "{language}": '
        f"it asks them before running `{recipe.text()}`.]"
    )


__all__ = [
    "DEFAULT_SERVERS",
    "LSP_MODES",
    "LspClient",
    "LspError",
    "LspManager",
    "ServerSpec",
    "attach_lsp",
    "detect_languages",
    "missing_languages",
    "close_all",
    "shared_manager",
    "configured_servers",
    "format_diagnostics",
    "resolve_lsp_mode",
]

from __future__ import annotations

from pathlib import Path

from .base import Tool, ToolRegistry, ToolSpec
from .fs import DeleteFileTool, EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from .meta import RequestMoreToolsTool
from .search import SearchFilesTool
from .shell import ApprovalCallback, RunShellTool
from .workspace import WorkspaceError


def _mutating_tools(workspace: Path) -> list[Tool]:
    return [WriteFileTool(workspace), EditFileTool(workspace), DeleteFileTool(workspace)]


def _read_only_tools(workspace: Path) -> list[Tool]:
    return [ReadFileTool(workspace), ListDirTool(workspace), SearchFilesTool(workspace)]


def default_registry(
    workspace: Path | None = None,
    allow_shell: bool = False,
    minimal: bool = False,
    progressive: bool = False,
    shell_confirm: ApprovalCallback | None = None,
) -> ToolRegistry:
    workspace = (workspace or Path.cwd()).expanduser().resolve()

    if minimal:
        # Read-only subset, no escape hatch: cheapest footprint, no mutation risk at all.
        tools: list[Tool] = _read_only_tools(workspace)
    elif progressive:
        # Start cheap; the model can unlock write/edit/delete itself if it needs them.
        tools = _read_only_tools(workspace)
        registry = ToolRegistry(tools)
        registry.register(
            RequestMoreToolsTool(registry, build_extra_tools=lambda: _mutating_tools(workspace))
        )
        if allow_shell:
            registry.register(RunShellTool(workspace, confirm=shell_confirm))
        return registry
    else:
        tools = [*_read_only_tools(workspace), *_mutating_tools(workspace)]

    if allow_shell:
        tools.append(RunShellTool(workspace, confirm=shell_confirm))
    return ToolRegistry(tools)


__all__ = [
    "Tool",
    "ToolRegistry",
    "ToolSpec",
    "WorkspaceError",
    "ApprovalCallback",
    "ReadFileTool",
    "WriteFileTool",
    "EditFileTool",
    "DeleteFileTool",
    "ListDirTool",
    "SearchFilesTool",
    "RunShellTool",
    "RequestMoreToolsTool",
    "default_registry",
]

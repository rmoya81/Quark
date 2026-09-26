from __future__ import annotations

from pathlib import Path

from .base import Tool, ToolRegistry, ToolSpec
from .fs import DeleteFileTool, EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from .shell import RunShellTool
from .workspace import WorkspaceError


def default_registry(
    workspace: Path | None = None, allow_shell: bool = False, minimal: bool = False
) -> ToolRegistry:
    workspace = (workspace or Path.cwd()).expanduser().resolve()

    if minimal:
        # Read-only subset: cheapest tool-schema footprint, no mutation risk.
        tools: list[Tool] = [ReadFileTool(workspace), ListDirTool(workspace)]
    else:
        tools = [
            ReadFileTool(workspace),
            WriteFileTool(workspace),
            EditFileTool(workspace),
            DeleteFileTool(workspace),
            ListDirTool(workspace),
        ]

    if allow_shell:
        tools.append(RunShellTool())
    return ToolRegistry(tools)


__all__ = [
    "Tool",
    "ToolRegistry",
    "ToolSpec",
    "WorkspaceError",
    "ReadFileTool",
    "WriteFileTool",
    "EditFileTool",
    "DeleteFileTool",
    "ListDirTool",
    "RunShellTool",
    "default_registry",
]

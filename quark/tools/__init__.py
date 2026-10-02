from __future__ import annotations

from pathlib import Path

from .base import Tool, ToolRegistry, ToolSpec
from .evidence import FileEvidence
from .fs import DeleteFileTool, EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from .meta import RequestMoreToolsTool
from .search import SearchFilesTool
from .shell import ApprovalCallback, RunShellTool, approve_all
from .workspace import WorkspaceError


def _mutating_tools(workspace: Path, evidence: FileEvidence) -> list[Tool]:
    return [
        WriteFileTool(workspace, evidence),
        EditFileTool(workspace, evidence),
        DeleteFileTool(workspace, evidence),
    ]


def _read_only_tools(workspace: Path, evidence: FileEvidence) -> list[Tool]:
    return [ReadFileTool(workspace, evidence), ListDirTool(workspace), SearchFilesTool(workspace)]


def default_registry(
    workspace: Path | None = None,
    allow_shell: bool = False,
    shell_auto: bool = False,
    minimal: bool = False,
    progressive: bool = False,
    shell_confirm: ApprovalCallback | None = None,
) -> ToolRegistry:
    workspace = (workspace or Path.cwd()).expanduser().resolve()
    evidence = FileEvidence()
    if shell_auto:
        shell_confirm = approve_all

    if minimal:
        # Read-only subset, no escape hatch: cheapest footprint, no mutation risk at all.
        tools: list[Tool] = _read_only_tools(workspace, evidence)
    elif progressive:
        # Start cheap; the model can unlock write/edit/delete itself if it needs them.
        tools = _read_only_tools(workspace, evidence)
        registry = ToolRegistry(tools, evidence)
        registry.register(
            RequestMoreToolsTool(
                registry, build_extra_tools=lambda: _mutating_tools(workspace, evidence)
            )
        )
        if allow_shell:
            registry.register(RunShellTool(workspace, confirm=shell_confirm, evidence=evidence))
        return registry
    else:
        tools = [*_read_only_tools(workspace, evidence), *_mutating_tools(workspace, evidence)]

    if allow_shell:
        tools.append(RunShellTool(workspace, confirm=shell_confirm, evidence=evidence))
    return ToolRegistry(tools, evidence)


__all__ = [
    "Tool",
    "ToolRegistry",
    "ToolSpec",
    "WorkspaceError",
    "FileEvidence",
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

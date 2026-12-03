from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .base import Tool, ToolRegistry, ToolSpec
from .evidence import FileEvidence
from .fs import DeleteDirectoryTool, DeleteFileTool, EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from .meta import RequestMoreToolsTool
from .search import SearchFilesTool
from .web import WebSearchTool
from .approval import ApprovalCallback, approve_all
from .shell import RunShellTool
from .skills import LoadSkillTool, build_skill_tool
from .subagent import SpawnAgentTool, build_subagent_tool
from .workspace import ReadRoots, WorkspaceError

if TYPE_CHECKING:
    from ..providers.base import Provider


def _mutating_tools(workspace: Path, evidence: FileEvidence) -> list[Tool]:
    return [
        WriteFileTool(workspace, evidence),
        EditFileTool(workspace, evidence),
        DeleteFileTool(workspace, evidence),
        DeleteDirectoryTool(workspace, evidence),
    ]


def _read_only_tools(workspace: Path, evidence: FileEvidence, roots: ReadRoots) -> list[Tool]:
    return [
        ReadFileTool(workspace, evidence, roots),
        ListDirTool(workspace, roots),
        SearchFilesTool(workspace, roots),
    ]


def default_registry(
    workspace: Path | None = None,
    allow_shell: bool = False,
    shell_auto: bool = False,
    minimal: bool = False,
    progressive: bool = False,
    shell_confirm: ApprovalCallback | None = None,
    skills_mode: str = "off",
    user_dir: Path | None = None,
    read_dirs: list[Path] | None = None,
    subagents_mode: str = "off",
    subagent_confirm: ApprovalCallback | None = None,
    provider: Provider | None = None,
    plugins_mode: str = "off",
    plugin_confirm: ApprovalCallback | None = None,
    shell_sandbox: bool = False,
    plugins: list | None = None,
) -> ToolRegistry:
    workspace = (workspace or Path.cwd()).expanduser().resolve()
    evidence = FileEvidence()
    roots = ReadRoots(read_dirs)
    if shell_auto:
        shell_confirm = approve_all

    if minimal:
        # Read-only subset, no escape hatch: cheapest footprint, no mutation risk at all.
        tools: list[Tool] = _read_only_tools(workspace, evidence, roots)
    elif progressive:
        # Start cheap; the model can unlock write/edit/delete itself if it needs them.
        tools = [*_read_only_tools(workspace, evidence, roots), WebSearchTool()]
        registry = ToolRegistry(tools, evidence, roots)
        registry.register(
            RequestMoreToolsTool(
                registry, build_extra_tools=lambda: _mutating_tools(workspace, evidence)
            )
        )
        if allow_shell:
            registry.register(
                RunShellTool(workspace, confirm=shell_confirm, evidence=evidence, sandbox=shell_sandbox)
            )
        _register_extensions(
            registry,
            workspace,
            skills_mode,
            user_dir,
            subagents_mode,
            subagent_confirm,
            provider,
            plugins_mode,
            plugin_confirm,
            plugins,
        )
        return registry
    else:
        tools = [
            *_read_only_tools(workspace, evidence, roots),
            *_mutating_tools(workspace, evidence),
            WebSearchTool(),
        ]

    if allow_shell:
        tools.append(RunShellTool(workspace, confirm=shell_confirm, evidence=evidence, sandbox=shell_sandbox))
    registry = ToolRegistry(tools, evidence, roots)
    _register_extensions(
        registry,
        workspace,
        skills_mode,
        user_dir,
        subagents_mode,
        subagent_confirm,
        provider,
        plugins_mode,
        plugin_confirm,
        plugins,
    )
    return registry


def _register_extensions(
    registry: ToolRegistry,
    workspace: Path,
    skills_mode: str,
    user_dir: Path | None,
    subagents_mode: str = "off",
    subagent_confirm: ApprovalCallback | None = None,
    provider: Provider | None = None,
    plugins_mode: str = "off",
    plugin_confirm: ApprovalCallback | None = None,
    plugins: list | None = None,
) -> None:
    skill_tool = build_skill_tool(workspace, user_dir or Path.home() / ".quark", skills_mode)
    if skill_tool is not None:
        registry.register(skill_tool)
    subagent_tool = build_subagent_tool(workspace, provider, subagents_mode, confirm=subagent_confirm)
    if subagent_tool is not None:
        registry.register(subagent_tool)
    # Deferred: quark.plugins imports quark.tools.approval/base, which would otherwise
    # cycle with this module (quark.tools) when quark.plugins is imported first.
    from ..plugins import load_plugins, tools_from_plugins

    # A caller that already loaded plugins itself (e.g. cli.build_agent, to resolve a
    # plugin-contributed provider before this registry exists) passes them in here
    # instead — importing a plugin file a second time would run its top-level code
    # twice, which is exactly the side effect `load_plugins()` warns about.
    if plugins is None:
        plugins = load_plugins(workspace, user_dir or Path.home() / ".quark", plugins_mode, confirm=plugin_confirm)
    for plugin_tool in tools_from_plugins(plugins, workspace):
        registry.register(plugin_tool)
    # Exposed so a caller building the system prompt (e.g. cli.build_agent) can add
    # each plugin's system_prompt() without importing/approving plugins a second time.
    registry.plugins = plugins


__all__ = [
    "Tool",
    "ToolRegistry",
    "ToolSpec",
    "WorkspaceError",
    "ReadRoots",
    "FileEvidence",
    "ApprovalCallback",
    "ReadFileTool",
    "WriteFileTool",
    "EditFileTool",
    "DeleteDirectoryTool",
    "DeleteFileTool",
    "ListDirTool",
    "SearchFilesTool",
    "RunShellTool",
    "LoadSkillTool",
    "SpawnAgentTool",
    "RequestMoreToolsTool",
    "default_registry",
]

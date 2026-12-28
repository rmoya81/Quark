from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable

from ..permissions import Rules
from .base import Tool, ToolRegistry, ToolSpec
from .evidence import FileEvidence
from .fs import DeleteDirectoryTool, DeleteFileTool, EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from .meta import RequestToolsTool, ToolTopic
from .search import SearchFilesTool
from .web import WebFetchTool, WebSearchTool
from .approval import ApprovalCallback, approve_all, stdin_approver
from .shell import SHELL_QUESTION, RunShellTool
from .skills import LoadSkillTool, build_skill_tool
from .subagent import SpawnAgentTool, build_subagent_tool
from .workspace import ReadRoots, WorkspaceError

if TYPE_CHECKING:
    from ..providers.base import Provider


def _mutating_tools(workspace: Path, evidence: FileEvidence, edit_mode: str = "auto") -> list[Tool]:
    tools = [
        WriteFileTool(workspace, evidence),
        EditFileTool(workspace, evidence),
        DeleteFileTool(workspace, evidence),
        DeleteDirectoryTool(workspace, evidence),
    ]
    if edit_mode == "ask":
        from .fs import EDIT_QUESTION

        confirm = stdin_approver(EDIT_QUESTION, "--edit-mode auto")
        for tool in tools:
            tool.confirm = confirm
    return tools


def _read_only_tools(workspace: Path, evidence: FileEvidence, roots: ReadRoots) -> list[Tool]:
    return [
        ReadFileTool(workspace, evidence, roots),
        ListDirTool(workspace, roots),
        SearchFilesTool(workspace, roots),
    ]


def _as_list(tool: Tool | None) -> list[Tool]:
    return [tool] if tool is not None else []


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
    shell_network: bool = True,
    shell_allow_domains: list[str] | None = None,
    shell_allow_paths: list[str] | None = None,
    plugins: list | None = None,
    edit_mode: str = "auto",
) -> ToolRegistry:
    workspace = (workspace or Path.cwd()).expanduser().resolve()
    evidence = FileEvidence()
    roots = ReadRoots(read_dirs)
    if shell_auto:
        shell_confirm = approve_all

    def adopt(found: list[Tool]) -> list[Tool]:
        """A plugin tool with `runs_commands = True` runs commands as run_shell does: it's
        offered only when run_shell is, asks with run_shell's question and mode, and gets
        run_shell's sandbox settings in `shell_settings` (see quark.plugins)."""
        kept = []
        for tool in found:
            if getattr(tool, "runs_commands", False):
                if not allow_shell:
                    continue
                tool.approval_question = SHELL_QUESTION
                tool.confirm = shell_confirm or stdin_approver(SHELL_QUESTION, "--shell-mode auto")
                tool.shell_settings = {
                    "sandbox": shell_sandbox,
                    "network": shell_network,
                    "allow_domains": list(shell_allow_domains or []),
                    "allow_paths": list(shell_allow_paths or []),
                }
            kept.append(tool)
        return kept

    if minimal:
        # Read-only subset, no escape hatch: cheapest footprint, no mutation risk at all.
        tools: list[Tool] = _read_only_tools(workspace, evidence, roots)
    elif progressive:
        # Start with just navigation, grouped by topic, and an index tool listing them (one
        # line each) instead of every tool's full schema — the model unlocks a topic itself
        # once it actually needs it. Each topic is built lazily (build_skill_tool/
        # build_subagent_tool/build_plugin_tools run only when their topic is unlocked), so an
        # unused skill/subagent/plugin is never even loaded, not just hidden.
        tools = _read_only_tools(workspace, evidence, roots)
        registry = ToolRegistry(tools, evidence, roots)
        registry.rules = Rules(workspace)
        registry.edit_mode = edit_mode
        # cli.build_agent() always loads plugins eagerly now (a plugin can contribute a
        # provider, resolved before the registry even exists — see _register_extensions()'s
        # own note), so exposing them here costs nothing extra; only registering their
        # *tools* stays lazy, behind the "plugins" topic below.
        registry.plugins = plugins if plugins is not None else []
        topics = [
            ToolTopic(
                "files",
                "write_file, edit_file, delete_file, delete_directory — create, change or delete files/directories.",
                lambda: _mutating_tools(workspace, evidence, edit_mode),
                ("write_file", "edit_file", "delete_file", "delete_directory"),
            ),
            ToolTopic(
                "web",
                "web_search, web_fetch — search the web and read a page.",
                lambda: [WebSearchTool(), WebFetchTool()],
                ("web_search", "web_fetch"),
            ),
        ]
        if allow_shell:
            topics.append(
                ToolTopic(
                    "shell",
                    "run_shell — run a shell command.",
                    lambda: [RunShellTool(workspace, confirm=shell_confirm, evidence=evidence, sandbox=shell_sandbox, network=shell_network, allow_domains=shell_allow_domains, allow_paths=shell_allow_paths)],
                    ("run_shell",),
                )
            )
        if subagents_mode != "off":
            topics.append(
                ToolTopic(
                    "agents",
                    "spawn_agent — delegate a sub-task to an isolated side agent.",
                    lambda: _as_list(
                        build_subagent_tool(
                            workspace, provider, subagents_mode, confirm=subagent_confirm, user_dir=user_dir
                        )
                    ),
                    ("spawn_agent",),
                )
            )
        if skills_mode != "off":
            topics.append(
                ToolTopic(
                    "skills",
                    "load_skill — load a bundled skill's own instructions/files.",
                    lambda: _as_list(build_skill_tool(workspace, user_dir or Path.home() / ".quark", skills_mode)),
                    ("load_skill",),
                )
            )
        if plugins_mode != "off":
            # Deferred import: see _register_extensions()'s own note on the same cycle.
            from ..plugins import build_plugin_tools, tools_from_plugins

            topics.append(
                ToolTopic(
                    "plugins",
                    "Tools contributed by your own ~/.quark/plugins/ or .agents/plugins/ plugins.",
                    (
                        (lambda: adopt(tools_from_plugins(plugins, workspace)))
                        if plugins is not None
                        else (
                            lambda: adopt(build_plugin_tools(
                                workspace, user_dir or Path.home() / ".quark", plugins_mode, confirm=plugin_confirm
                            ))
                        )
                    ),
                )
            )
        registry.register(RequestToolsTool(registry, topics))
        return registry
    else:
        tools = [
            *_read_only_tools(workspace, evidence, roots),
            *_mutating_tools(workspace, evidence, edit_mode),
            WebSearchTool(),
            WebFetchTool(),
        ]

    if allow_shell:
        tools.append(RunShellTool(workspace, confirm=shell_confirm, evidence=evidence, sandbox=shell_sandbox, network=shell_network, allow_domains=shell_allow_domains, allow_paths=shell_allow_paths))
    registry = ToolRegistry(tools, evidence, roots)
    registry.rules = Rules(workspace)
    registry.edit_mode = edit_mode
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
        adopt,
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
    adopt: Callable[[list[Tool]], list[Tool]] | None = None,
) -> None:
    skill_tool = build_skill_tool(workspace, user_dir or Path.home() / ".quark", skills_mode)
    if skill_tool is not None:
        registry.register(skill_tool)
    subagent_tool = build_subagent_tool(
        workspace, provider, subagents_mode, confirm=subagent_confirm, user_dir=user_dir
    )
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
    found = tools_from_plugins(plugins, workspace)
    for plugin_tool in adopt(found) if adopt is not None else found:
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
    "RequestToolsTool",
    "ToolTopic",
    "default_registry",
]

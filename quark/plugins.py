"""Typed Python plugins: the extension point for someone who needs more than a skill
(text) or an MCP server (a separate process) and is willing to write Python that runs
inside Quark's own process.

A plugin is a `*.py` file directly under `~/.quark/plugins/` or the workspace's
`.agents/plugins/`, defining one module-level `PLUGIN = MyPlugin()`:

    from quark.plugins import Plugin
    from quark.tools.base import Tool

    class WordCountTool(Tool):
        name = "word_count"
        description = "Count words in a string."
        parameters = {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        }

        def run(self, text: str) -> str:
            return str(len(text.split()))

    class MyPlugin(Plugin):
        name = "word-count"

        def tools(self, workspace):
            return [WordCountTool()]

    PLUGIN = MyPlugin()

A plugin's code runs in Quark's own process with its full permissions the instant the
file is imported — unlike a skill or an MCP call, there's no per-call approval the
model can be asked for, since importing *is* running it. That's why --plugins-mode is
off by default, and why `ask` mode asks before importing anything, naming the files it
found: only enable plugins you wrote yourself or fully trust.
"""

from __future__ import annotations

import importlib.util
import sys
from abc import ABC, abstractmethod
from pathlib import Path

from .tools.approval import ApprovalCallback, stdin_approver
from .tools.base import Tool

PLUGIN_QUESTION = "Load plugins?"
MAX_PLUGINS = 16


class Plugin(ABC):
    """Base class for a Quark plugin. See the module docstring for a minimal example."""

    name: str = ""

    @abstractmethod
    def tools(self, workspace: Path) -> list[Tool]:
        """Additional Tool instances this plugin contributes."""


def plugin_roots(workspace: Path, user_dir: Path) -> list[Path]:
    return [user_dir / "plugins", workspace / ".agents" / "plugins"]


def list_plugin_files(roots: list[Path]) -> list[Path]:
    """Candidate plugin files under `roots` (not recursive, not yet imported), first
    match per filename stem wins, at most MAX_PLUGINS."""
    files: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.py")):
            if path.stem not in files:
                files[path.stem] = path
                if len(files) >= MAX_PLUGINS:
                    return list(files.values())
    return list(files.values())


def load_plugin(path: Path) -> Plugin | None:
    """Imports `path` and returns its module-level `PLUGIN`. None (with a warning on
    stderr, never an exception) if it fails to import or doesn't define a valid one —
    one broken plugin file must not stop Quark from starting."""
    module_name = f"quark._plugin_{path.stem}_{abs(hash(str(path)))}"
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError("could not load this file as a Python module")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(module_name, None)
        plugin = getattr(module, "PLUGIN", None)
        if not isinstance(plugin, Plugin):
            print(f"Skipped plugin '{path.name}': no module-level `PLUGIN = YourPlugin()` instance", file=sys.stderr)
            return None
        return plugin
    except Exception as exc:  # noqa: BLE001 - a broken plugin must not crash Quark
        print(f"Skipped plugin '{path.name}': {exc}", file=sys.stderr)
        return None


def build_plugin_tools(
    workspace: Path, user_dir: Path, mode: str, confirm: ApprovalCallback | None = None
) -> list[Tool]:
    """off: nothing is even looked for. ask/auto: finds candidate files first (safe,
    no import yet); `ask` then asks for approval by filename before importing any of
    them; `auto` imports them directly. Each plugin's `tools()` is called inside its
    own try/except, so one plugin failing to provide tools doesn't drop the rest."""
    if mode == "off":
        return []
    files = list_plugin_files(plugin_roots(workspace, user_dir))
    if not files:
        return []
    if mode == "ask":
        confirm = confirm or stdin_approver(PLUGIN_QUESTION, "--plugins-mode auto")
        if not confirm(", ".join(path.name for path in files)):
            return []

    tools: list[Tool] = []
    for path in files:
        plugin = load_plugin(path)
        if plugin is None:
            continue
        try:
            tools.extend(plugin.tools(workspace))
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash Quark
            print(f"Plugin '{plugin.name or path.stem}' failed to provide tools: {exc}", file=sys.stderr)
    return tools

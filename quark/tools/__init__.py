from .base import Tool, ToolRegistry, ToolSpec
from .fs import ListDirTool, ReadFileTool, WriteFileTool
from .shell import RunShellTool


def default_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            ReadFileTool(),
            WriteFileTool(),
            ListDirTool(),
            RunShellTool(),
        ]
    )


__all__ = [
    "Tool",
    "ToolRegistry",
    "ToolSpec",
    "ReadFileTool",
    "WriteFileTool",
    "ListDirTool",
    "RunShellTool",
    "default_registry",
]

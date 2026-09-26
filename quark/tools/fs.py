from __future__ import annotations

from pathlib import Path

from .base import Tool


class ReadFileTool(Tool):
    name = "read_file"
    description = "Read and return the text contents of a file."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "Path to the file to read."}},
        "required": ["path"],
    }

    def run(self, path: str) -> str:
        target = Path(path).expanduser()
        if not target.is_file():
            return f"Error: {path} is not a file"
        return target.read_text(errors="replace")


class WriteFileTool(Tool):
    name = "write_file"
    description = "Write text content to a file, creating parent directories if needed."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file to write."},
            "content": {"type": "string", "description": "Text content to write."},
        },
        "required": ["path", "content"],
    }

    def run(self, path: str, content: str) -> str:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return f"Wrote {len(content)} characters to {path}"


class ListDirTool(Tool):
    name = "list_dir"
    description = "List files and directories at the given path."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "Directory path to list."}},
        "required": [],
    }

    def run(self, path: str = ".") -> str:
        target = Path(path).expanduser()
        if not target.is_dir():
            return f"Error: {path} is not a directory"
        entries = sorted(target.iterdir())
        if not entries:
            return "(empty)"
        return "\n".join(f"{'d' if e.is_dir() else 'f'} {e.name}" for e in entries)

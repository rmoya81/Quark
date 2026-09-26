from __future__ import annotations

from pathlib import Path

from .base import Tool
from .workspace import resolve_within

MAX_READ_BYTES = 64 * 1024
MAX_READ_LINES = 500
MAX_LIST_ENTRIES = 200


class ReadFileTool(Tool):
    name = "read_file"
    description = "Read a file in the workspace. Truncates large files."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "File path."}},
        "required": ["path"],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str) -> str:
        target = resolve_within(self.workspace, path)
        if not target.is_file():
            return f"Error: {path} is not a file"

        data = target.read_bytes()
        bytes_truncated = len(data) > MAX_READ_BYTES
        text = data[:MAX_READ_BYTES].decode("utf-8", errors="replace")

        lines = text.splitlines()
        lines_truncated = len(lines) > MAX_READ_LINES
        if lines_truncated:
            text = "\n".join(lines[:MAX_READ_LINES])

        if bytes_truncated or lines_truncated:
            text += f"\n[truncated: showing at most {MAX_READ_LINES} lines / {MAX_READ_BYTES} bytes]"
        return text


class WriteFileTool(Tool):
    name = "write_file"
    description = "Overwrite a file in the workspace, creating dirs as needed. Use edit_file for small changes."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path."},
            "content": {"type": "string", "description": "New file content."},
        },
        "required": ["path", "content"],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str, content: str) -> str:
        target = resolve_within(self.workspace, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return f"Wrote {len(content)} characters to {path}"


class EditFileTool(Tool):
    name = "edit_file"
    description = "Replace one exact, unique text match in a file. For small targeted changes."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path."},
            "old_text": {"type": "string", "description": "Exact text to find (must be unique)."},
            "new_text": {"type": "string", "description": "Replacement text."},
        },
        "required": ["path", "old_text", "new_text"],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str, old_text: str, new_text: str) -> str:
        target = resolve_within(self.workspace, path)
        if not target.is_file():
            return f"Error: {path} is not a file"

        original = target.read_text()
        occurrences = original.count(old_text)
        if occurrences == 0:
            return f"Error: old_text not found in {path}"
        if occurrences > 1:
            return f"Error: old_text matches {occurrences} times in {path}; must be unique"

        target.write_text(original.replace(old_text, new_text, 1))
        return f"Edited {path}"


class DeleteFileTool(Tool):
    name = "delete_file"
    description = "Delete a file in the workspace."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "File path."}},
        "required": ["path"],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str) -> str:
        target = resolve_within(self.workspace, path)
        if not target.is_file():
            return f"Error: {path} is not a file"
        target.unlink()
        return f"Deleted {path}"


class ListDirTool(Tool):
    name = "list_dir"
    description = "List a directory's contents (non-recursive)."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "Directory path."}},
        "required": [],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str = ".") -> str:
        target = resolve_within(self.workspace, path)
        if not target.is_dir():
            return f"Error: {path} is not a directory"

        entries = sorted(target.iterdir())
        if not entries:
            return "(empty)"

        truncated = len(entries) > MAX_LIST_ENTRIES
        shown = entries[:MAX_LIST_ENTRIES]
        lines = [f"{'d' if e.is_dir() else 'f'} {e.name}" for e in shown]
        if truncated:
            lines.append(f"... ({len(entries) - MAX_LIST_ENTRIES} more)")
        return "\n".join(lines)

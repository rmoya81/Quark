from __future__ import annotations

from pathlib import Path

from ..secrets import redact_secrets
from .base import Tool
from .workspace import ReadRoots, resolve_readable

MAX_RESULTS = 200
MAX_CONTENT_FILE_BYTES = 2 * 1024 * 1024  # skip larger files for content search
MAX_SNIPPET_CHARS = 200
MAX_FILES_SCANNED = 20_000

# Common generated/vendor directories excluded from both filename and content search.
SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".idea",
        ".vscode",
        "target",
        ".next",
        ".cache",
    }
)


def _is_skipped_dir(name: str) -> bool:
    return name in SKIP_DIRS or name.endswith(".egg-info")


def _iter_files(root: Path):
    scanned = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if not _is_skipped_dir(entry.name):
                    stack.append(entry)
                continue
            if entry.is_file():
                scanned += 1
                if scanned > MAX_FILES_SCANNED:
                    return
                yield entry


def _read_text_for_search(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_CONTENT_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None  # binary or unreadable; skip rather than error the whole search


class SearchFilesTool(Tool):
    name = "search_files"
    description = "Search for a literal substring in file names and/or contents. Skips .git, node_modules, etc."
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Literal substring to search for."},
            "path": {"type": "string", "description": "Directory to search (default: workspace root)."},
            "mode": {
                "type": "string",
                "enum": ["filename", "content", "both"],
                "description": "What to match against (default: both).",
            },
            "case_sensitive": {"type": "boolean", "description": "Default: false."},
        },
        "required": ["query"],
    }

    def __init__(self, workspace: Path, read_roots: ReadRoots | None = None):
        self.workspace = workspace
        self.read_roots = read_roots

    def run(
        self,
        query: str,
        path: str = ".",
        mode: str = "both",
        case_sensitive: bool = False,
    ) -> str:
        if not query or "\n" in query:
            return "Error: query must be a non-empty, single-line string"
        if mode not in {"filename", "content", "both"}:
            return f"Error: invalid mode '{mode}'; use filename, content, or both"

        root = resolve_readable(self.workspace, self.read_roots, path)
        if not root.is_dir():
            return f"Error: {path} is not a directory"

        needle = query if case_sensitive else query.lower()
        want_filename = mode in {"filename", "both"}
        want_content = mode in {"content", "both"}

        results: list[str] = []
        filename_hits = 0
        content_hits = 0
        truncated = False

        for file_path in _iter_files(root):
            if len(results) >= MAX_RESULTS:
                truncated = True
                break

            rel = file_path.relative_to(self.workspace) if file_path.is_relative_to(self.workspace) else file_path

            if want_filename:
                haystack = file_path.name if case_sensitive else file_path.name.lower()
                if needle in haystack:
                    results.append(f"name  {rel}")
                    filename_hits += 1
                    if len(results) >= MAX_RESULTS:
                        truncated = True
                        break

            if want_content:
                text = _read_text_for_search(file_path)
                if text is None:
                    continue
                for lineno, line in enumerate(text.splitlines(), start=1):
                    haystack = line if case_sensitive else line.lower()
                    if needle in haystack:
                        snippet = redact_secrets(line.strip())
                        if len(snippet) > MAX_SNIPPET_CHARS:
                            snippet = snippet[:MAX_SNIPPET_CHARS] + "…"
                        results.append(f"{rel}:{lineno}: {snippet}")
                        content_hits += 1
                        if len(results) >= MAX_RESULTS:
                            truncated = True
                            break

        if not results:
            return f"No matches for '{query}' in {path}"

        header = f"{len(results)} match(es) ({filename_hits} filename, {content_hits} content) for '{query}' in {path}"
        if truncated:
            header += f" (truncated at {MAX_RESULTS})"
        return header + "\n" + "\n".join(results)

from __future__ import annotations

import time
from pathlib import Path

from ..secrets import redact_secrets
from .base import Tool
from .cancel import is_cancelled
from .workspace import ReadRoots, resolve_readable

MAX_RESULTS = 100
MAX_RESULTS_LIMIT = 500
MAX_CONTENT_FILE_BYTES = 10 * 1024 * 1024  # skip larger files for content search
MAX_TOTAL_READ_BYTES = 64 * 1024 * 1024
MAX_SEARCH_SECONDS = 15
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
            "path": {"type": "string", "description": "Directory or file to search (default: workspace root)."},
            "mode": {
                "type": "string",
                "enum": ["filename", "content", "both"],
                "description": "What to match against (default: both).",
            },
            "case_sensitive": {"type": "boolean", "description": "Default: false."},
            "limit": {"type": "integer", "description": f"Maximum results (default {MAX_RESULTS}, max {MAX_RESULTS_LIMIT})."},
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
        limit: int | None = None,
    ) -> str:
        if not query or "\n" in query:
            return "Error: query must be a non-empty, single-line string"
        if mode not in {"filename", "content", "both"}:
            return f"Error: invalid mode '{mode}'; use filename, content, or both"

        root = resolve_readable(self.workspace, self.read_roots, path)
        if root.is_file():
            files = iter([root])  # one file: models often narrow a search to the file they mean
        elif root.is_dir():
            files = _iter_files(root)
        else:
            return f"Error: {path} is not a file or directory"

        needle = query if case_sensitive else query.lower()
        want_filename = mode in {"filename", "both"}
        want_content = mode in {"content", "both"}
        max_results = min(max(limit or MAX_RESULTS, 1), MAX_RESULTS_LIMIT)
        deadline = time.monotonic() + MAX_SEARCH_SECONDS

        results: list[str] = []
        filename_hits = 0
        content_hits = 0
        skipped = 0
        read_bytes = 0
        stop = ""

        for file_path in files:
            if len(results) >= max_results:
                stop = f"truncated at {max_results} results"
                break
            if is_cancelled():
                stop = "stopped by the user; partial results"
                break
            if time.monotonic() > deadline:
                stop = f"stopped after {MAX_SEARCH_SECONDS}s; partial results, narrow the path or query"
                break

            # Inside the workspace: always forward slashes, even on Windows, so
            # callers (and the model) see one path style regardless of host OS.
            # Outside it (a read_dir elsewhere on disk): keep the native path as
            # given, since that's what the caller would pass back to another
            # tool to act on it.
            if file_path.is_relative_to(self.workspace):
                rel = file_path.relative_to(self.workspace).as_posix()
            else:
                rel = str(file_path)

            if want_filename:
                haystack = file_path.name if case_sensitive else file_path.name.lower()
                if needle in haystack:
                    results.append(f"name  {rel}")
                    filename_hits += 1
                    if len(results) >= max_results:
                        stop = f"truncated at {max_results} results"
                        break

            if want_content:
                if read_bytes > MAX_TOTAL_READ_BYTES:
                    stop = f"stopped after reading {MAX_TOTAL_READ_BYTES // 1024 // 1024} MiB; narrow the path"
                    break
                text = _read_text_for_search(file_path)
                if text is None:
                    skipped += 1
                    continue
                read_bytes += len(text)
                for lineno, line in enumerate(text.splitlines(), start=1):
                    haystack = line if case_sensitive else line.lower()
                    col = haystack.find(needle)
                    if col >= 0:
                        snippet = redact_secrets(line.strip())
                        if len(snippet) > MAX_SNIPPET_CHARS:
                            snippet = snippet[:MAX_SNIPPET_CHARS] + "…"
                        results.append(f"{rel}:{lineno}:{col + 1}: {snippet}")
                        content_hits += 1
                        if len(results) >= max_results:
                            stop = f"truncated at {max_results} results"
                            break
                if stop:
                    break

        if not results:
            message = f"No matches for '{query}' in {path}"
            return message + (f" ({stop})" if stop else "")

        header = f"{len(results)} match(es) ({filename_hits} filename, {content_hits} content) for '{query}' in {path}"
        notes = [stop] if stop else []
        if skipped:
            notes.append(f"{skipped} binary, unreadable or >10 MiB file(s) skipped")
        if notes:
            header += f" ({'; '.join(notes)})"
        return header + "\n" + "\n".join(results)

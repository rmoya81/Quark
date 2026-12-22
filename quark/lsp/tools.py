"""find_definition and find_references: ask the language server instead of grepping."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..tools.base import Tool
from ..tools.workspace import WorkspaceError, resolve_within
from .client import LspError, char_column, path_to_uri, uri_to_path, utf16_column
from .manager import LspManager

MAX_LOCATIONS = 50

_PARAMETERS = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "File where the symbol appears."},
        "line": {"type": "integer", "description": "1-based line where the symbol appears."},
        "symbol": {"type": "string", "description": "The name as written on that line, e.g. parse_args."},
        "column": {"type": "integer", "description": "1-based column of the symbol; only needed if the name appears twice on the line."},
    },
    "required": ["path", "line", "symbol"],
}


class _LspTool(Tool):
    method = ""

    def __init__(self, workspace: Path, manager: LspManager):
        self.workspace = workspace.resolve()
        self.manager = manager
        kinds = ", ".join(manager.extensions())
        self.description = f"{self._what} Uses the language server; works for {kinds} files."

    _what = ""
    parameters = _PARAMETERS

    def _params(self, uri: str, line: int, character: int) -> dict[str, Any]:
        return {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}}

    def run(self, path: str, line: int, symbol: str = "", column: int | None = None) -> str:
        try:
            target = resolve_within(self.workspace, path)
        except WorkspaceError as exc:
            return f"Error: {exc}"
        if not target.is_file():
            return f"Error: {path} is not a file"
        try:
            found = self.manager.client_for(target)
        except LspError as exc:
            return f"Error: {exc}"
        if found is None:
            return f"Error: no language server installed for {target.suffix or 'this kind of'} files"
        spec, client = found
        text = target.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        try:
            line = int(line)
        except (TypeError, ValueError):
            return "Error: line must be a number"
        if not 1 <= line <= len(lines):
            return f"Error: line {line} is outside {path} ({len(lines)} lines)"
        line_text = lines[line - 1]
        if column:
            index = int(column) - 1
        elif symbol:
            index = line_text.find(symbol)
            if index < 0:
                return f"Error: '{symbol}' is not on line {line} of {path}: {line_text.strip()}"
        else:
            return "Error: give the symbol (its name as written on that line)"
        try:
            client.refresh_open(self.manager.language_for)
            client.sync(target, text, spec.languages[target.suffix.lower()], save=False)
            result = client.request(self.method, self._request(path_to_uri(target), line - 1, utf16_column(line_text, index)))
        except LspError as exc:
            return f"Error: {exc}"
        locations = _locations(result)
        if not locations:
            return f"No {self._none} found for '{symbol or line_text.strip()}' ({spec.name})."
        return self._format(locations)

    _none = ""

    def _request(self, uri: str, line: int, character: int) -> dict[str, Any]:
        return self._params(uri, line, character)

    def _format(self, locations: list[tuple[Path, int, int]]) -> str:
        out: list[str] = []
        cache: dict[Path, list[str]] = {}
        for file, line, character in locations[:MAX_LOCATIONS]:
            if file not in cache:
                try:
                    cache[file] = file.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    cache[file] = []
            file_lines = cache[file]
            source = file_lines[line] if 0 <= line < len(file_lines) else ""
            try:
                shown = file.resolve().relative_to(self.workspace).as_posix()
            except ValueError:
                shown = str(file)
            out.append(f"{shown}:{line + 1}:{char_column(source, character) + 1}: {source.strip()}")
        if len(locations) > MAX_LOCATIONS:
            out.append(f"... and {len(locations) - MAX_LOCATIONS} more")
        return "\n".join(out)


class FindDefinitionTool(_LspTool):
    name = "find_definition"
    method = "textDocument/definition"
    _what = "Find where a function, class or variable is defined."
    _none = "definition"


class FindReferencesTool(_LspTool):
    name = "find_references"
    method = "textDocument/references"
    _what = "Find every place a function, class or variable is used (including its definition)."
    _none = "references"

    def _request(self, uri: str, line: int, character: int) -> dict[str, Any]:
        params = self._params(uri, line, character)
        params["context"] = {"includeDeclaration": True}
        return params


def _locations(result: Any) -> list[tuple[Path, int, int]]:
    if not result:
        return []
    items = result if isinstance(result, list) else [result]
    seen: set[tuple[Path, int, int]] = set()
    out: list[tuple[Path, int, int]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        uri = item.get("targetUri") or item.get("uri")
        span = item.get("targetSelectionRange") or item.get("targetRange") or item.get("range") or {}
        start = span.get("start") or {}
        if not uri:
            continue
        key = (uri_to_path(uri), int(start.get("line", 0)), int(start.get("character", 0)))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out

"""find_definition and find_references: ask the language server instead of grepping."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..tools.base import Tool, timed_ask
from ..tools.workspace import WorkspaceError, resolve_within
from .client import LspError, char_column, path_to_uri, uri_to_path, utf16_column
from .manager import LspManager

MAX_LOCATIONS = 50

_PARAMETERS = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "File path."},
        "line": {"type": "integer", "description": "1-based line where the name appears (else the nearest is used)."},
        "symbol": {"type": "string", "description": "The name as written on that line."},
        "column": {"type": "integer", "description": "1-based column, if the name is twice on the line."},
    },
    "required": ["path", "symbol"],
}


class _LspTool(Tool):
    method = ""

    def __init__(self, workspace: Path, manager: LspManager):
        self.workspace = workspace.resolve()
        self.manager = manager
        self.description = f"{self._what} ({', '.join(manager.language_names())} files)."

    _what = ""
    parameters = _PARAMETERS

    def _params(self, uri: str, line: int, character: int) -> dict[str, Any]:
        return {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}}

    def run(self, path: str, symbol: str = "", line: int | None = None, column: int | None = None) -> str:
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
            line = int(line) if line not in (None, "") else 0
        except (TypeError, ValueError):
            return "Error: line must be a number"
        note = ""
        if column and 1 <= line <= len(lines):
            index = int(column) - 1
        elif symbol:
            found = _locate(lines, symbol, line)
            if found is None:
                return f"Error: '{symbol}' does not appear in {path}"
            if found[0] != line:
                # Small models often guess the line: take the nearest one with the name.
                note = f"('{symbol}' is not on line {line}; used line {found[0]})\n" if line else ""
            line, index = found
        else:
            return "Error: give the symbol (its name as written on that line)"
        if not 1 <= line <= len(lines):
            return f"Error: line {line} is outside {path} ({len(lines)} lines)"
        line_text = lines[line - 1]
        try:
            with client.exchange:
                client.refresh_open(self.manager.language_for)
                client.sync(target, text, spec.languages[target.suffix.lower()], save=False)
                result = client.request(
                    self.method, self._request(path_to_uri(target), line - 1, utf16_column(line_text, index))
                )
        except LspError as exc:
            return f"Error: {exc}"
        locations = _locations(result)
        if not locations:
            return f"{note}No {self._none} found for '{symbol or line_text.strip()}' ({spec.name})."
        return note + self._format(locations)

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
    _what = "Find where a function, class or variable is defined, via the language server"
    _none = "definition"


class FindReferencesTool(_LspTool):
    name = "find_references"
    method = "textDocument/references"
    _what = "Find every use of a function, class or variable, via the language server"
    _none = "references"

    def _request(self, uri: str, line: int, character: int) -> dict[str, Any]:
        params = self._params(uri, line, character)
        params["context"] = {"includeDeclaration": True}
        return params


def _locate(lines: list[str], symbol: str, near: int) -> tuple[int, int] | None:
    """(1-based line, 0-based column) of `symbol` as a whole word on line `near`, else on the
    closest line that has it (earlier line on a tie). None if it isn't in the file."""
    pattern = re.compile(rf"(?<![\w$]){re.escape(symbol)}(?![\w$])")
    best: tuple[int, int, int] | None = None
    for number, text in enumerate(lines, start=1):
        match = pattern.search(text)
        if match is None:
            continue
        distance = abs(number - near) if near else number
        if best is None or distance < best[0]:
            best = (distance, number, match.start())
    return (best[1], best[2]) if best else None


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


class InstallServerTool(Tool):
    """Installs a language server for the user with their own package manager, after asking.
    Only offered for languages the project uses that have no server installed."""

    name = "install_language_server"
    approval_question = "Install this language server for your user?"
    parameters = {
        "type": "object",
        "properties": {"language": {"type": "string", "description": "One of the languages listed above."}},
        "required": ["language"],
    }

    def __init__(self, manager: LspManager, languages: list[str], on_installed=None):
        from ..tools.approval import stdin_approver

        self.manager = manager
        self.languages = languages
        self.on_installed = on_installed
        self.confirm = stdin_approver(self.approval_question, "quark lsp install")
        self._refresh()

    def _refresh(self) -> None:
        from .install import LANGUAGE_LABELS

        names = ", ".join(f"{key} ({LANGUAGE_LABELS.get(key, key)})" for key in self.languages)
        self.description = (
            "Install a language server so edits get checked for errors. The user is asked first. "
            f"Languages: {names}."
        )

    def run(self, language: str) -> str:
        from .install import LANGUAGE_LABELS, MANUAL, recipe_for, run_install

        key = str(language).strip().lower()
        aliases = {"py": "python", "ts": "typescript", "js": "typescript", "javascript": "typescript", "rs": "rust", "golang": "go", "cpp": "c", "c++": "c"}
        key = aliases.get(key, key)
        if key not in self.languages:
            return f"Error: no server to install for '{language}' here; choose one of: {', '.join(self.languages) or 'none'}"
        recipe = recipe_for(key)
        if recipe is None:
            return f"Quark can't install one for {LANGUAGE_LABELS.get(key, key)} by itself. Tell the user to install {MANUAL.get(key, 'a language server')}."
        if not timed_ask(self.confirm, recipe.text()):
            return "The user declined; nothing was installed. Don't offer it again in this conversation."
        ok, output = run_install(recipe)
        if not ok:
            return f"Installing failed ({recipe.text()}):\n{output}\nTell the user; they can also install {MANUAL.get(key, recipe.server)} themselves."
        self.languages = [other for other in self.languages if other != key]
        self._refresh()
        self.manager.forget_failures()
        if self.on_installed is not None:
            self.on_installed(self)
        return f"Installed {recipe.server} ({recipe.text()}). Edits to {LANGUAGE_LABELS.get(key, key)} files are checked from now on."

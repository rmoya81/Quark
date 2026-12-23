"""Starts language servers on demand and turns what they say into short text for the model."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .client import LspClient, LspError, char_column
from .servers import ServerSpec, initialization_options, project_code_note

LANGUAGE_NAMES = {
    "python": "Python",
    "typescript": "TypeScript/JavaScript",
    "typescriptreact": "TypeScript/JavaScript",
    "javascript": "TypeScript/JavaScript",
    "javascriptreact": "TypeScript/JavaScript",
    "rust": "Rust",
    "go": "Go",
    "c": "C/C++",
    "cpp": "C/C++",
}
SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
MAX_SHOWN = 20
# The first answer includes the server's start-up and a first look at the project.
FIRST_TIMEOUT = 25.0
TIMEOUT = 8.0


class LspManager:
    def __init__(
        self,
        workspace: Path,
        servers: list[ServerSpec],
        first_timeout: float = FIRST_TIMEOUT,
        timeout: float = TIMEOUT,
    ):
        self.workspace = workspace.resolve()
        self.servers = servers
        self.first_timeout = first_timeout
        self.timeout = timeout
        self._clients: dict[str, LspClient] = {}
        self._failed: dict[str, str] = {}
        self._answered: set[str] = set()
        self._restarted: set[str] = set()
        self._lock = threading.RLock()

    # -- which server ------------------------------------------------------------------

    def candidates(self, path: Path) -> list[ServerSpec]:
        """Installed servers for this kind of file, in order of preference."""
        suffix = path.suffix.lower()
        return [spec for spec in self.servers if suffix in spec.languages and spec.executable()]

    def spec_for(self, path: Path) -> ServerSpec | None:
        """The server that handles `path`: the running one, else the first that hasn't failed."""
        candidates = self.candidates(path)
        for spec in candidates:
            if spec.name in self._clients:
                return spec
        for spec in candidates:
            if spec.name not in self._failed:
                return spec
        return candidates[0] if candidates else None

    def available(self) -> list[ServerSpec]:
        """Installed servers, at most one per extension (the one that would be used)."""
        seen: set[str] = set()
        chosen: list[ServerSpec] = []
        for spec in self.servers:
            extensions = set(spec.languages) - seen
            if extensions and spec.executable():
                seen |= extensions
                chosen.append(spec)
        return chosen

    def extensions(self) -> list[str]:
        return sorted({ext for spec in self.available() for ext in spec.languages})

    def language_names(self) -> list[str]:
        """Short names of the languages covered, e.g. ["Python", "TypeScript/JavaScript"]."""
        names: list[str] = []
        for spec in self.available():
            for language in spec.languages.values():
                name = LANGUAGE_NAMES.get(language, language)
                if name not in names:
                    names.append(name)
        return names

    def language_for(self, path: Path) -> str | None:
        for spec in self.candidates(path):
            return spec.languages[path.suffix.lower()]
        return None

    def client_for(self, path: Path) -> tuple[ServerSpec, LspClient] | None:
        """The running server for `path`, starting one if needed. When a server fails to
        start, the next installed one for that kind of file is tried; a server that fails
        is not tried again this session (a dead one is restarted once)."""
        candidates = self.candidates(path)
        if not candidates:
            return None
        with self._lock:
            error: LspError | None = None
            for spec in candidates:
                client = self._clients.get(spec.name)
                if client is not None and client.alive:
                    return spec, client
                if client is not None:
                    self._clients.pop(spec.name, None)
                    client.close()
                    if spec.name in self._restarted:
                        self._failed[spec.name] = f"{spec.name} stopped twice"
                    self._restarted.add(spec.name)
                if spec.name in self._failed:
                    error = error or LspError(self._failed[spec.name])
                    continue
                command = spec.resolved_command()
                if command is None:
                    continue
                refused = project_code_note(spec, self.workspace)
                if refused:
                    self._failed[spec.name] = refused
                    error = error or LspError(refused)
                    continue
                client = LspClient(
                    spec.name,
                    command,
                    self.workspace,
                    initialization_options=initialization_options(spec, self.workspace),
                    settings=spec.settings,
                )
                try:
                    client.start()
                except LspError as exc:
                    client.close()
                    self._failed[spec.name] = str(exc)
                    error = exc
                    continue
                self._clients[spec.name] = client
                return spec, client
            if error is not None:
                raise error
            return None

    def forget_failures(self) -> None:
        """After installing a server: let every server be tried again."""
        with self._lock:
            self._failed.clear()

    def has_server_for(self, path: Path) -> bool:
        return bool(self.candidates(path))

    def close(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            client.close()

    # -- diagnostics -------------------------------------------------------------------

    def diagnostics(self, path: Path, label: str) -> str | None:
        """Text to append to a successful write/edit of `path`, or None when no server
        handles that kind of file."""
        try:
            found = self.client_for(path)
        except LspError as exc:
            return f"[code check unavailable: {exc}]"
        if found is None:
            return None
        spec, client = found
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        language = spec.languages[path.suffix.lower()]
        timeout = self.timeout if spec.name in self._answered else self.first_timeout
        started = time.monotonic()
        with client.exchange:
            try:
                client.refresh_open(self.language_for)
                marker = client.publish_marker()
                version = client.sync(path, text, language)
                first = spec.name not in self._answered
                client.wait_ready(timeout, grace=1.0 if first else 0.0)
                remaining = max(timeout - (time.monotonic() - started), 1.0)
                if client.pulls_diagnostics:
                    diagnostics = client.pull_diagnostics(path, remaining)
                else:
                    diagnostics = client.wait_diagnostics(path, version, marker, remaining)
            except LspError as exc:
                return f"[code check by {spec.name} failed: {exc}]"
        if diagnostics is None:
            return f"[{spec.name} gave no diagnostics for {label} within {time.monotonic() - started:.0f}s]"
        self._answered.add(spec.name)
        return format_diagnostics(spec.name, label, text, diagnostics)


def format_diagnostics(server: str, label: str, text: str, diagnostics: list[dict]) -> str:
    """Errors and warnings only (hints and infos are mostly style noise), errors first."""
    lines = text.splitlines()
    relevant = [d for d in diagnostics if (d.get("severity") or 1) <= 2]
    if not relevant:
        return f"{server}: no errors in {label}."
    relevant.sort(key=lambda d: (d.get("severity") or 1, _start(d)))
    errors = sum(1 for d in relevant if (d.get("severity") or 1) == 1)
    warnings = len(relevant) - errors
    counts = ", ".join(
        part
        for part in (
            f"{errors} error{'s' if errors != 1 else ''}" if errors else "",
            f"{warnings} warning{'s' if warnings != 1 else ''}" if warnings else "",
        )
        if part
    )
    out = [f"{server} found {counts} in {label}:"]
    for diag in relevant[:MAX_SHOWN]:
        line, column = _start(diag)
        line_text = lines[line] if 0 <= line < len(lines) else ""
        message = " ".join(str(diag.get("message", "")).split())
        code = diag.get("code")
        suffix = f" [{code}]" if code not in (None, "") else ""
        out.append(
            f"  line {line + 1}, col {char_column(line_text, column) + 1}: "
            f"{SEVERITY.get(diag.get('severity') or 1, 'error')}: {message}{suffix}"
        )
    if len(relevant) > MAX_SHOWN:
        out.append(f"  ... and {len(relevant) - MAX_SHOWN} more")
    return "\n".join(out)


def _start(diag: dict) -> tuple[int, int]:
    start = (diag.get("range") or {}).get("start") or {}
    return int(start.get("line", 0)), int(start.get("character", 0))

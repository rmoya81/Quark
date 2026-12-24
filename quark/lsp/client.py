"""A minimal Language Server Protocol client: JSON-RPC over a server's stdin/stdout.

Only what Quark needs: open/change/save a document, collect the diagnostics the server
publishes for it, and ask for definitions and references. Synchronous on the outside (tools
are synchronous), with one reader thread per server underneath.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from ..tools.cancel import is_cancelled


class LspError(Exception):
    """The server failed to start, died, answered with an error, or didn't answer in time."""


def path_to_uri(path: Path) -> str:
    return path.resolve().as_uri()


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return Path(uri)
    return Path(url2pathname(unquote(parsed.path)))


def utf16_column(line_text: str, column: int) -> int:
    """LSP counts columns in UTF-16 code units; `column` is a 0-based character index."""
    prefix = line_text[:column]
    return len(prefix.encode("utf-16-le")) // 2


def char_column(line_text: str, utf16: int) -> int:
    """Inverse of utf16_column: a UTF-16 offset back to a 0-based character index."""
    units = 0
    for index, char in enumerate(line_text):
        if units >= utf16:
            return index
        units += 2 if ord(char) > 0xFFFF else 1
    return len(line_text)


class LspClient:
    """One running language server, rooted at the workspace."""

    def __init__(
        self,
        name: str,
        command: list[str],
        root: Path,
        initialization_options: dict | None = None,
        settings: dict | None = None,
        start_timeout: float = 30.0,
    ):
        self.name = name
        self.command = command
        self.root = root
        self.initialization_options = initialization_options
        self.settings = settings or {}
        self.start_timeout = start_timeout
        self.capabilities: dict = {}
        self._process: subprocess.Popen | None = None
        self._write_lock = threading.Lock()
        # Held by a caller for a whole sync-then-ask exchange, so two conversations sharing
        # this server (quark web) don't interleave versions of the same document.
        self.exchange = threading.RLock()
        self._next_id = 0
        self._pending: dict[int, dict] = {}
        self._state = threading.Condition()
        # uri -> (publish counter, version the server says it's for, diagnostics)
        self._diagnostics: dict[str, tuple[int, int | None, list[dict]]] = {}
        self._publish_count = 0
        # uri -> (version we last sent, (st_mtime_ns, st_size) of the text we sent)
        self._open: dict[str, tuple[int, tuple[int, int] | None]] = {}
        self._dead: str | None = None
        self._progress: set = set()
        self._quiescent: bool | None = None
        self._heard = False
        # uri -> (resultId, items) of the last pulled diagnostics
        self._pulled: dict[str, tuple[str | None, list[dict]]] = {}

    # -- lifecycle -------------------------------------------------------------------

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None and self._dead is None

    def start(self) -> None:
        try:
            self._process = subprocess.Popen(
                self.command,
                cwd=self.root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                # Its own process group: Ctrl+C in the terminal must not kill it mid-reply.
                start_new_session=os.name != "nt",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise LspError(f"could not start {self.name} ({self.command[0]}): {exc}") from None
        threading.Thread(target=self._read_loop, name=f"lsp-{self.name}", daemon=True).start()
        params = {
            "processId": os.getpid(),
            "clientInfo": {"name": "quark"},
            "rootUri": path_to_uri(self.root),
            "rootPath": str(self.root),
            "workspaceFolders": [{"uri": path_to_uri(self.root), "name": self.root.name}],
            "capabilities": {
                "general": {"positionEncodings": ["utf-16"]},
                "workspace": {"configuration": True, "workspaceFolders": True},
                "textDocument": {
                    "synchronization": {"didSave": True, "dynamicRegistration": False},
                    "publishDiagnostics": {"relatedInformation": False, "versionSupport": True},
                    "diagnostic": {"dynamicRegistration": False, "relatedDocumentSupport": False},
                    "definition": {"linkSupport": True},
                    "references": {},
                },
                # So a server can say when it is still loading the project (indexing,
                # `cargo metadata`...): diagnostics before that are empty or partial.
                "window": {"workDoneProgress": True},
                "experimental": {"serverStatusNotification": True},
            },
        }
        if self.initialization_options is not None:
            params["initializationOptions"] = self.initialization_options
        result = self.request("initialize", params, timeout=self.start_timeout)
        self.capabilities = (result or {}).get("capabilities") or {}
        self.notify("initialized", {})
        if self.settings:
            self.notify("workspace/didChangeConfiguration", {"settings": self.settings})

    def close(self) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is None and self._dead is None:
            try:
                self.request("shutdown", None, timeout=2.0)
                self.notify("exit", None)
                process.wait(timeout=2.0)
            except (LspError, subprocess.TimeoutExpired, OSError):
                pass
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        for stream in (process.stdin, process.stdout):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
        self._dead = self._dead or "closed"
        with self._state:
            self._state.notify_all()

    # -- JSON-RPC ----------------------------------------------------------------------

    def _send(self, message: dict) -> None:
        if not self.alive:
            raise LspError(f"{self.name} is not running ({self._dead or 'exited'})")
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        try:
            with self._write_lock:
                assert self._process is not None and self._process.stdin is not None
                self._process.stdin.write(header + body)
                self._process.stdin.flush()
        except (OSError, ValueError) as exc:
            self._dead = f"write failed: {exc}"
            raise LspError(f"{self.name} stopped responding ({exc})") from None

    def notify(self, method: str, params: Any) -> None:
        message: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def request(self, method: str, params: Any, timeout: float = 10.0) -> Any:
        with self._state:
            self._next_id += 1
            request_id = self._next_id
            slot: dict = {}
            self._pending[request_id] = slot
        message: dict = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        try:
            self._send(message)
            deadline = time.monotonic() + timeout
            with self._state:
                while "response" not in slot:
                    if self._dead:
                        raise LspError(f"{self.name} exited ({self._dead})")
                    if is_cancelled():
                        raise LspError("cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise LspError(f"{self.name} did not answer {method} within {timeout:g}s")
                    self._state.wait(min(remaining, 0.2))
        finally:
            with self._state:
                self._pending.pop(request_id, None)
        response = slot["response"]
        if "error" in response:
            error = response["error"] or {}
            raise LspError(f"{self.name}: {method} failed: {error.get('message', error)}")
        return response.get("result")

    def _read_loop(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        stream = self._process.stdout
        try:
            while True:
                length = None
                while True:
                    line = stream.readline()
                    if not line:
                        raise EOFError
                    line = line.strip()
                    if not line:
                        break
                    name, _, value = line.decode("ascii", errors="replace").partition(":")
                    if name.strip().lower() == "content-length":
                        length = int(value.strip())
                if length is None:
                    continue
                body = stream.read(length)
                if len(body) < length:
                    raise EOFError
                try:
                    message = json.loads(body.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                self._dispatch(message)
        except (EOFError, OSError, ValueError) as exc:
            reason = "exited" if isinstance(exc, EOFError) else str(exc)
            if self._dead is None:
                self._dead = reason
            with self._state:
                self._state.notify_all()

    def _dispatch(self, message: dict) -> None:
        if "id" in message and "method" not in message:
            with self._state:
                slot = self._pending.get(message["id"])
                if slot is not None:
                    slot["response"] = message
                self._state.notify_all()
            return
        method = message.get("method")
        params = message.get("params") or {}
        if not self._heard:
            with self._state:
                self._heard = True
                self._state.notify_all()
        if "id" in message:
            # A request from the server: answer the few we understand, decline the rest
            # (an unanswered request can stall some servers).
            result: Any = None
            if method == "workspace/configuration":
                result = [self._setting(item.get("section")) for item in params.get("items", [])]
            elif method == "workspace/workspaceFolders":
                result = [{"uri": path_to_uri(self.root), "name": self.root.name}]
            try:
                self._send({"jsonrpc": "2.0", "id": message["id"], "result": result})
            except LspError:
                pass
            return
        if method == "$/progress":
            kind = (params.get("value") or {}).get("kind")
            token = params.get("token")
            with self._state:
                if kind == "begin":
                    self._progress.add(json.dumps(token))
                elif kind == "end":
                    self._progress.discard(json.dumps(token))
                self._state.notify_all()
            return
        if method == "experimental/serverStatus":
            with self._state:
                self._quiescent = bool(params.get("quiescent", True))
                self._state.notify_all()
            return
        if method == "textDocument/publishDiagnostics":
            uri = params.get("uri", "")
            with self._state:
                self._publish_count += 1
                self._diagnostics[_normal_uri(uri)] = (
                    self._publish_count,
                    params.get("version"),
                    list(params.get("diagnostics") or []),
                )
                self._state.notify_all()

    def _setting(self, section: str | None) -> Any:
        if not section:
            return self.settings or None
        value: Any = self.settings
        for part in section.split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    # -- documents ---------------------------------------------------------------------

    def sync(self, path: Path, text: str, language_id: str, save: bool = True) -> int:
        """Tell the server the document's current text. Returns the version sent."""
        uri = path_to_uri(path)
        try:
            info = path.stat()
            stamp: tuple[int, int] | None = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        previous = self._open.get(uri)
        if previous is None:
            version = 1
            self.notify(
                "textDocument/didOpen",
                {"textDocument": {"uri": uri, "languageId": language_id, "version": version, "text": text}},
            )
        else:
            version = previous[0] + 1
            self.notify(
                "textDocument/didChange",
                {"textDocument": {"uri": uri, "version": version}, "contentChanges": [{"text": text}]},
            )
        self._open[uri] = (version, stamp)
        if save:
            self.notify("textDocument/didSave", {"textDocument": {"uri": uri}, "text": text})
        return version

    def refresh_open(self, language_for: Callable[[Path], str | None]) -> None:
        """Re-send any open document that changed on disk since we last sent it (the shell,
        a formatter or the user may have changed it), so positions match the real file."""
        for uri, (_, stamp) in list(self._open.items()):
            path = uri_to_path(uri)
            try:
                info = path.stat()
            except OSError:
                continue
            if stamp == (info.st_mtime_ns, info.st_size):
                continue
            language = language_for(path)
            if language is None:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            self.sync(path, text, language, save=False)

    @property
    def busy(self) -> bool:
        return bool(self._progress) or self._quiescent is False

    def wait_ready(self, timeout: float, grace: float = 0.0) -> bool:
        """Wait until the server has no work-in-progress reported (or `timeout`). `grace`:
        right after start, give it that long to say anything (e.g. that it is loading)."""
        deadline = time.monotonic() + timeout
        grace_until = time.monotonic() + grace
        with self._state:
            while True:
                now = time.monotonic()
                waiting_grace = not self._heard and now < grace_until
                if not (self.busy or waiting_grace) or now >= deadline or self._dead or is_cancelled():
                    return not self.busy
                self._state.wait(min(deadline - now, 0.1))

    def publish_marker(self) -> int:
        with self._state:
            return self._publish_count

    def wait_diagnostics(
        self, path: Path, version: int, after: int, timeout: float, settle: float = 0.4
    ) -> list[dict] | None:
        """Diagnostics for `path` published after marker `after` (and, when the server says
        which version they're for, not older than `version`). Once one arrives, waits
        `settle` seconds for a newer one (servers often publish twice: syntax, then types).
        None if nothing arrived within `timeout`."""
        uri = _normal_uri(path_to_uri(path))
        deadline = time.monotonic() + timeout
        found: tuple[int, int | None, list[dict]] | None = None
        settle_until: float | None = None
        was_busy = False
        with self._state:
            while True:
                entry = self._diagnostics.get(uri)
                if entry is not None and entry[0] > after and (entry[1] is None or entry[1] >= version):
                    if found is None or entry[0] > found[0]:
                        found = entry
                        settle_until = time.monotonic() + settle
                now = time.monotonic()
                end = min(deadline, settle_until) if settle_until is not None else deadline
                # A server still reporting work in progress may yet send newer ones: keep waiting
                # past `settle` (not past `timeout`), and once it's done, `settle` more for the
                # answer it usually sends right after.
                busy = self.busy
                if was_busy and not busy and settle_until is not None:
                    settle_until = max(settle_until, now + settle)
                    end = min(deadline, settle_until)
                was_busy = busy
                if (now >= end and (now >= deadline or not busy)) or self._dead or is_cancelled():
                    break
                self._state.wait(max(min(end - now, 0.1), 0.01))
        return found[2] if found is not None else None

    @property
    def pulls_diagnostics(self) -> bool:
        return bool(self.capabilities.get("diagnosticProvider"))

    def pull_diagnostics(self, path: Path, timeout: float) -> list[dict]:
        """LSP 3.17 pull model (textDocument/diagnostic): ask instead of waiting for a push.
        Used when the server offers it, e.g. TypeScript 7's own server."""
        uri = path_to_uri(path)
        params: dict = {"textDocument": {"uri": uri}}
        previous = self._pulled.get(uri)
        if previous is not None and previous[0]:
            params["previousResultId"] = previous[0]
        result = self.request("textDocument/diagnostic", params, timeout=timeout) or {}
        if result.get("kind") == "unchanged" and previous is not None:
            return previous[1]
        items = list(result.get("items") or [])
        self._pulled[uri] = (result.get("resultId"), items)
        return items

    def current_diagnostics(self, path: Path) -> list[dict] | None:
        entry = self._diagnostics.get(_normal_uri(path_to_uri(path)))
        return entry[2] if entry is not None else None


def _normal_uri(uri: str) -> str:
    """Servers re-encode URIs their own way (e.g. %3A for a Windows drive colon): compare
    them as paths."""
    try:
        return str(uri_to_path(uri)).lower() if os.name == "nt" else str(uri_to_path(uri))
    except (ValueError, OSError):
        return uri

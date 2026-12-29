from __future__ import annotations

import builtins as _builtins_module
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from ..lazy import lazy_import
from ..config import subprocess_env
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import RULE_REFUSED, Tool, ToolOutput, active_rules, output_audio, output_images, timed_ask
from .evidence import FileEvidence

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

PROTOCOL_VERSION = "2025-06-18"
MAX_TOOLS = 32
MAX_SCHEMA_CHARS = 8 * 1024
MAX_TOTAL_DEFINITION_CHARS = 64 * 1024
MAX_INSTRUCTIONS_CHARS = 8 * 1024
MAX_RESULT_CHARS = 48_000
# Images an MCP tool returns (screenshots, charts...) go to the model as images, within
# the same limits as images attached to a message (quark/attachments.py).
MAX_RESULT_IMAGES = 4
MAX_RESULT_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
# Audio (a recording, a text-to-speech clip) goes to models that hear it, or is transcribed.
MAX_RESULT_AUDIO = 2
MAX_RESULT_AUDIO_BYTES = 20 * 1024 * 1024
AUDIO_ALIASES = {"audio/x-wav": "audio/wav", "audio/wave": "audio/wav", "audio/mp3": "audio/mpeg"}
STARTUP_TIMEOUT = 30
CALL_TIMEOUT = 120

MCP_QUESTION = "Call MCP tool?"
CODE_MODE_QUESTION = "Call MCP tool?"
MAX_CODE_CHARS = 8 * 1024
MAX_CODE_OUTPUT_CHARS = 48_000


class McpError(Exception):
    pass


class _StdioTransport:
    """Newline-delimited JSON-RPC over a child process's stdin/stdout."""

    def __init__(self, command: str, args: list[str], cwd: str | None, env: dict[str, str] | None):
        self.process = subprocess.Popen(
            [command, *args],
            cwd=cwd,
            env=subprocess_env(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self._lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def request(self, message: dict, timeout: float) -> dict:
        self.send(message)
        while True:
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty:
                raise McpError(f"no response within {timeout:.0f}s") from None
            if line is None:
                raise McpError("the server exited")
            try:
                incoming = json.loads(line)
            except json.JSONDecodeError:
                continue
            if incoming.get("id") == message["id"] and "method" not in incoming:
                return incoming
            if "method" in incoming and "id" in incoming:
                # A request from the server (e.g. ping); answer so it doesn't wait on us.
                reply = {"jsonrpc": "2.0", "id": incoming["id"]}
                if incoming["method"] == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {"code": -32601, "message": "Method not supported by Quark"}
                self.send(reply)

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()


class _HttpTransport:
    """Streamable HTTP: each JSON-RPC message is a POST answered with JSON or SSE.
    With `auth` (an OAuth login from `quark mcp login`), every request carries the
    bearer token, refreshed when it expires or the server answers 401."""

    def __init__(self, url: str, headers: dict[str, str] | None, auth: Any = None):
        self.url = url
        self.headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            **(headers or {}),
        }
        # A hand-written Authorization header in mcp.json wins over a stored login.
        has_own_auth = any(key.lower() == "authorization" for key in self.headers)
        self.auth = None if has_own_auth else auth

    def _request_headers(self) -> dict[str, str]:
        headers = dict(self.headers)
        if self.auth is not None:
            token = self.auth.access_token()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def _auth_error(self, response: httpx.Response) -> McpError | None:
        from ..mcp_oauth import parse_www_authenticate

        challenge = parse_www_authenticate(response.headers.get("www-authenticate"))
        hint = self.auth.login_hint() if self.auth is not None else "run `quark mcp login <name>`"
        if response.status_code == 401:
            return McpError(f"the server needs authorization; {hint}")
        if response.status_code == 403 and challenge.get("error") == "insufficient_scope":
            if self.auth is not None:
                self.auth.note_needed_scope(challenge.get("scope", ""))
            needed = f" ({challenge['scope']})" if challenge.get("scope") else ""
            return McpError(f"the server needs more permissions{needed}; {hint} again")
        return None

    def send(self, message: dict) -> None:
        httpx.post(self.url, json=message, headers=self._request_headers(), timeout=STARTUP_TIMEOUT)

    def request(self, message: dict, timeout: float) -> dict:
        for attempt in range(2):
            with httpx.stream(
                "POST", self.url, json=message, headers=self._request_headers(), timeout=timeout
            ) as response:
                if response.status_code in (401, 403):
                    response.read()
                    if response.status_code == 401 and attempt == 0 and self.auth is not None and self.auth.refresh():
                        continue
                    error = self._auth_error(response)
                    if error is not None:
                        raise error
                response.raise_for_status()
                session_id = response.headers.get("mcp-session-id")
                if session_id:
                    self.headers["Mcp-Session-Id"] = session_id
                if response.headers.get("content-type", "").startswith("text/event-stream"):
                    for line in response.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        incoming = json.loads(line[len("data:"):].strip())
                        if incoming.get("id") == message["id"] and "method" not in incoming:
                            return incoming
                    raise McpError("the server's event stream ended without a response")
                response.read()
                return response.json()
        raise McpError("the server keeps refusing authorization")

    def close(self) -> None:
        pass


class McpServer:
    def __init__(self, name: str, settings: dict[str, Any]):
        self.name = name
        if "command" in settings:
            self.transport = _StdioTransport(
                settings["command"], settings.get("args", []), settings.get("cwd"), settings.get("env")
            )
        elif "url" in settings:
            from ..mcp_oauth import McpOAuth

            self.transport = _HttpTransport(
                settings["url"], settings.get("headers"), auth=McpOAuth(name, settings["url"])
            )
        else:
            raise McpError("needs either 'command' or 'url'")
        self._next_id = 0
        self._lock = threading.Lock()
        self.instructions = ""

    def call(self, method: str, params: dict | None = None, timeout: float = CALL_TIMEOUT) -> dict:
        with self._lock:
            self._next_id += 1
            message = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or {}}
            response = self.transport.request(message, timeout)
        if "error" in response:
            raise McpError(response["error"].get("message", str(response["error"])))
        return response.get("result", {})

    def start(self) -> list[dict]:
        result = self.call(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "quark", "version": "1"},
            },
            timeout=STARTUP_TIMEOUT,
        )
        self.instructions = result.get("instructions") or ""
        if isinstance(self.transport, _HttpTransport):
            self.transport.headers["MCP-Protocol-Version"] = result.get("protocolVersion", PROTOCOL_VERSION)
        self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools: list[dict] = []
        cursor = None
        while True:
            page = self.call("tools/list", {"cursor": cursor} if cursor else {}, timeout=STARTUP_TIMEOUT)
            tools.extend(page.get("tools", []))
            cursor = page.get("nextCursor")
            if not cursor or len(tools) >= MAX_TOOLS:
                return tools

    def close(self) -> None:
        self.transport.close()


def _tool_name(server: str, tool: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]", "_", f"mcp__{server}__{tool}")
    return name[:64]


def _result_image(item: dict, images: list[dict]) -> str:
    """Keeps an MCP image (an `image` item, or a `resource` with an image blob) for the
    model and returns the note that stands in for it in the text."""
    resource = item.get("resource") if item.get("type") == "resource" else None
    data = (resource or item).get("blob" if resource else "data") or ""
    media_type = ((resource or item).get("mimeType") or "").lower().replace("image/jpg", "image/jpeg")
    if media_type not in IMAGE_MEDIA_TYPES:
        return f"[image omitted: {media_type or 'unknown type'} is not a supported image type]"
    if not isinstance(data, str) or not data:
        return f"[image omitted: {media_type} without data]"
    if len(data) * 3 // 4 > MAX_RESULT_IMAGE_BYTES:
        return f"[image omitted: {media_type} larger than {MAX_RESULT_IMAGE_BYTES // 1024 // 1024} MB]"
    if len(images) >= MAX_RESULT_IMAGES:
        return f"[image omitted: at most {MAX_RESULT_IMAGES} images per tool result]"
    images.append({"media_type": media_type, "data": data})
    return f"[image {len(images)} attached: {media_type}]"


def _result_audio(item: dict, audio: list[dict]) -> str:
    """Keeps an MCP audio clip (an `audio` item, or a `resource` with an audio blob) and
    returns the note that stands in for it in the text."""
    resource = item.get("resource") if item.get("type") == "resource" else None
    data = (resource or item).get("blob" if resource else "data") or ""
    media_type = ((resource or item).get("mimeType") or "").lower().split(";")[0].strip()
    media_type = AUDIO_ALIASES.get(media_type, media_type)
    if not media_type.startswith("audio/"):
        return f"[audio omitted: {media_type or 'unknown type'} is not an audio type]"
    if not isinstance(data, str) or not data:
        return f"[audio omitted: {media_type} without data]"
    if len(data) * 3 // 4 > MAX_RESULT_AUDIO_BYTES:
        return f"[audio omitted: {media_type} larger than {MAX_RESULT_AUDIO_BYTES // 1024 // 1024} MB]"
    if len(audio) >= MAX_RESULT_AUDIO:
        return f"[audio omitted: at most {MAX_RESULT_AUDIO} clips per tool result]"
    audio.append({"media_type": media_type, "data": data})
    return f"[audio {len(audio)} attached: {media_type}]"


def _format_result(result: dict) -> ToolOutput:
    parts: list[str] = []
    images: list[dict] = []
    audio: list[dict] = []
    for item in result.get("content", []):
        kind = item.get("type")
        if kind == "text":
            parts.append(item.get("text", ""))
        elif kind == "resource":
            resource = item.get("resource", {})
            if resource.get("blob") and str(resource.get("mimeType", "")).startswith("image/"):
                parts.append(_result_image(item, images))
            elif resource.get("blob") and str(resource.get("mimeType", "")).startswith("audio/"):
                parts.append(_result_audio(item, audio))
            else:
                parts.append(resource.get("text") or f"[resource {resource.get('uri', '')}]")
        elif kind == "image":
            parts.append(_result_image(item, images))
        elif kind == "audio":
            parts.append(_result_audio(item, audio))
        elif kind == "resource_link":
            parts.append(f"[resource {item.get('uri', '')}]")
    if not parts and "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    if len(text) > MAX_RESULT_CHARS:
        half = MAX_RESULT_CHARS // 2
        text = f"{text[:half]}\n[... {len(text) - 2 * half} characters omitted ...]\n{text[-half:]}"
    return ToolOutput(f"Error: {text}" if result.get("isError") else text, images, audio)


class McpTool(Tool):
    approval_question = MCP_QUESTION

    def __init__(
        self,
        server: McpServer,
        definition: dict,
        confirm: ApprovalCallback,
        evidence: FileEvidence,
    ):
        self.server = server
        self.remote_name = definition["name"]
        self.name = _tool_name(server.name, self.remote_name)
        self.description = f"[MCP {server.name}] {definition.get('description') or self.remote_name}"[:1024]
        self.parameters = definition.get("inputSchema") or {"type": "object", "properties": {}}
        self.confirm = confirm
        self.evidence = evidence

    permission_kind = "mcp"

    def permission_subject(self, arguments: dict[str, Any]) -> str:
        return f"{self.server.name}.{self.remote_name}"

    def run(self, **arguments: Any) -> str:
        detail = f"{self.server.name}.{self.remote_name} {json.dumps(arguments)[:200]}"
        # Called from run_mcp_code too, where the registry didn't look at this call: so the
        # rules are checked here, for this exact call.
        rules = active_rules()
        decision = rules.decide(self.name, self.permission_subject(arguments), "mcp") if rules is not None else None
        if decision is not None and decision[0] == "deny":
            return RULE_REFUSED.format(rule=decision[1])
        if not (decision is not None and decision[0] == "allow") and not timed_ask(self.confirm, detail):
            return f"Error: MCP call {self.server.name}.{self.remote_name} was rejected by the user"
        try:
            return _format_result(self.server.call("tools/call", {"name": self.remote_name, "arguments": arguments}))
        except (McpError, httpx.HTTPError) as exc:
            return f"Error: MCP server {self.server.name} failed: {exc}"
        finally:
            # An MCP server may change files: forget the ones it changed, keep the rest.
            self.evidence.forget_changed()


_SAFE_BUILTIN_NAMES = (
    "len", "range", "str", "int", "float", "bool", "list", "dict", "set", "tuple",
    "print", "enumerate", "zip", "min", "max", "sum", "sorted", "reversed", "isinstance",
    "abs", "round", "any", "all", "map", "filter", "repr",
    "Exception", "ValueError", "KeyError", "TypeError", "StopIteration",
)
_SAFE_BUILTINS = {name: getattr(_builtins_module, name) for name in _SAFE_BUILTIN_NAMES}


def _identifier(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", text)
    return f"_{cleaned}" if not cleaned or cleaned[0].isdigit() else cleaned


class McpCodeTool(Tool):
    """One tool standing in for every MCP tool: the model writes a short Python
    script that calls `mcp.<server>.<tool>(...)` instead of us sending a full
    JSON-schema tool definition per remote tool on every turn ("code mode")."""

    name = "run_mcp_code"
    approval_question = CODE_MODE_QUESTION

    def __init__(self, calls: list[McpTool]):
        self.calls = calls
        catalog = "\n".join(
            f"- mcp.{_identifier(call.server.name)}.{_identifier(call.remote_name)}(...)"
            f" — {(call.description.split(']', 1)[-1]).strip()[:100]}"
            for call in calls
        )
        self.description = (
            "Runs a short Python script that calls MCP tools as plain functions, instead of "
            "a full JSON-schema tool per MCP call. Use print() for anything you want back. "
            f"Available calls:\n{catalog}"
        )[:MAX_TOTAL_DEFINITION_CHARS]
        self.parameters = {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Python using only the mcp.* calls listed above, plus plain "
                    "Python values and control flow. No imports, no file or network access "
                    "outside the listed calls.",
                }
            },
            "required": ["code"],
        }

    def _namespace(self) -> types.SimpleNamespace:
        root = types.SimpleNamespace()
        by_server: dict[str, types.SimpleNamespace] = {}
        for call in self.calls:
            server_key = _identifier(call.server.name)
            server_ns = by_server.setdefault(server_key, types.SimpleNamespace())
            setattr(root, server_key, server_ns)
            setattr(server_ns, _identifier(call.remote_name), self._collecting(call.run))
        return root

    permission_kind = "mcp"

    def permission_subject(self, arguments: dict[str, Any]) -> str:
        return str(arguments.get("code") or "")

    def _collecting(self, run):
        """Wraps a call so the images it returns reach the model with the script's output."""

        def call(**arguments: Any) -> str:
            output = run(**arguments)
            self._images.extend(output_images(output))
            self._audio.extend(output_audio(output))
            return str(output)

        return call

    def run(self, code: str) -> str:
        if len(code) > MAX_CODE_CHARS:
            return f"Error: code over {MAX_CODE_CHARS} characters"
        self._images: list[dict] = []
        self._audio: list[dict] = []
        glob = {"__builtins__": _SAFE_BUILTINS, "mcp": self._namespace()}
        buffer = io.StringIO()
        try:
            with redirect_stdout(buffer):
                exec(compile(code, "<mcp-code>", "exec"), glob)  # noqa: S102 - restricted builtins/namespace above
        except Exception as exc:  # noqa: BLE001 - surface the model's own script errors
            return f"Error: {exc}"
        output = buffer.getvalue() or "(no output; use print() to return values)"
        if len(output) > MAX_CODE_OUTPUT_CHARS:
            half = MAX_CODE_OUTPUT_CHARS // 2
            output = f"{output[:half]}\n[... {len(output) - 2 * half} characters omitted ...]\n{output[-half:]}"
        images = self._images[:MAX_RESULT_IMAGES]
        audio = self._audio[:MAX_RESULT_AUDIO]
        if images:
            output += f"\n[{len(images)} image(s) returned by the MCP calls are attached]"
        if audio:
            output += f"\n[{len(audio)} audio clip(s) returned by the MCP calls are attached]"
        return ToolOutput(output, images, audio)


class McpManager:
    def __init__(self) -> None:
        self.servers: list[McpServer] = []
        self.tools: list[McpTool] = []
        self.warnings: list[str] = []
        self.mode = "off"
        # For /mcp: each server's name -> how many of its tools are offered, or why it failed.
        self.tool_counts: dict[str, int] = {}
        self.failed: dict[str, str] = {}

    def instructions(self) -> str:
        blocks = [f"[{s.name}]\n{s.instructions.strip()}" for s in self.servers if s.instructions.strip()]
        text = "\n\n".join(blocks)
        return text[:MAX_INSTRUCTIONS_CHARS]

    def close(self) -> None:
        for server in self.servers:
            server.close()


def load_mcp(
    config_path: Path | None,
    mode: str,
    evidence: FileEvidence,
    confirm: ApprovalCallback | None = None,
    code_mode: bool = False,
    extra_servers: dict[str, dict] | None = None,
) -> McpManager:
    """Starts every configured server and wraps its tools, within the size limits.
    A server that fails is skipped with a warning instead of stopping Quark. With
    code_mode, the per-tool JSON-schema definitions are replaced by a single
    `run_mcp_code` tool (see McpCodeTool). `extra_servers` (e.g. from
    `quark.plugins.mcp_servers_from_plugins`) fills in any name not already present
    in `config_path` — the user's own config always wins a name collision."""
    manager = McpManager()
    manager.mode = mode
    if mode == "off":
        return manager
    servers: dict = {}
    if config_path is not None and config_path.is_file():
        try:
            servers = json.loads(config_path.read_text(encoding="utf-8")).get("mcpServers", {})
        except (json.JSONDecodeError, AttributeError) as exc:
            manager.warnings.append(f"{config_path}: not valid MCP configuration ({exc})")
            return manager
    if extra_servers:
        for name, settings in extra_servers.items():
            servers.setdefault(name, settings)
    if not servers:
        return manager

    if mode == "auto":
        confirm = approve_all
    elif confirm is None:
        confirm = stdin_approver(MCP_QUESTION, "--mcp-mode auto")

    # Servers start in parallel, so one slow server doesn't add its timeout to every other one.
    def start(name: str, settings: dict):
        server = None
        try:
            server = McpServer(name, settings)
            return server, server.start(), None
        except Exception as exc:  # noqa: BLE001 - one broken server shouldn't stop the others
            if server is not None:
                server.close()
            return None, None, exc

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(servers)))) as pool:
        started = list(pool.map(lambda item: start(*item), servers.items()))

    total_chars = 0
    for name, (server, definitions, error) in zip(servers, started):
        if error is not None:
            manager.warnings.append(f"MCP server {name} skipped: {error}")
            manager.failed[name] = str(error) or type(error).__name__
            continue
        manager.servers.append(server)
        manager.tool_counts[name] = 0
        for definition in definitions:
            if len(manager.tools) >= MAX_TOOLS:
                manager.warnings.append(f"Only the first {MAX_TOOLS} MCP tools are offered.")
                return manager
            size = len(json.dumps(definition))
            if len(json.dumps(definition.get("inputSchema", {}))) > MAX_SCHEMA_CHARS:
                manager.warnings.append(f"MCP tool {name}.{definition.get('name')} skipped: schema over 8KB")
                continue
            if total_chars + size > MAX_TOTAL_DEFINITION_CHARS:
                manager.warnings.append(f"MCP tool {name}.{definition.get('name')} skipped: definitions over 64KB")
                continue
            total_chars += size
            manager.tools.append(McpTool(server, definition, confirm, evidence))
            manager.tool_counts[name] += 1
    if code_mode and manager.tools:
        manager.tools = [McpCodeTool(manager.tools)]
    return manager


def print_warnings(manager: McpManager) -> None:
    for warning in manager.warnings:
        print(f"Warning: {warning}", file=sys.stderr)

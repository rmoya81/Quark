"""`quark acp`: Quark as an Agent Client Protocol agent (https://agentclientprotocol.com).

ACP is JSON-RPC 2.0 over stdin/stdout, one message per line. An editor that speaks it (Zed,
JetBrains IDEs, Neovim through CodeCompanion or avante.nvim, and others) starts `quark acp`
as a subprocess and drives it: it opens sessions, sends prompts, and renders what comes back
as `session/update` notifications (message and reasoning chunks, tool calls with diffs,
usage). Quark asks the editor before running anything that needs approval
(`session/request_permission`) and, when the editor offers it, writes files through the
editor (`fs/write_text_file`) so they show up in its buffers and review UI, and reads go
through it too (`fs/read_text_file`), so the model sees unsaved changes in open buffers.

Each ACP session is a Quark session (same name, same files under ~/.quark/sessions) with an
agent of its own, built for the session's working directory the same way `quark tui` builds
one. So a conversation started in the editor can be continued with
`quark --workspace <dir> --session <id> tui`, and the other way around (`session/load`).

Like `quark serve`, only protocol messages ever reach the real stdout: prints from plugins,
MCP servers and child processes go to stderr (see server._protocol_streams).
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import functools
import itertools
import json
import secrets
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, TextIO
from urllib.parse import unquote, urlparse

from . import momentum
from . import __version__, config
from .agent import TRUNCATED_TEXT, Agent
from .server import _describe_error, _protocol_streams, save_pasted_images
from .toolnames import describe_step
from .tools.base import deny_with
from .session import validate_name, workspace_dir
from .message import said_by_user, without_summary

PROTOCOL_VERSION = 1

# JSON-RPC / ACP error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
AUTH_REQUIRED = -32000
RESOURCE_NOT_FOUND = -32002

MAX_TOOL_OUTPUT_SHOWN = 20_000
MAX_DIFF_BYTES = 1024 * 1024
MAX_TITLE = 80

MODES = [
    {"id": "build", "name": "Build", "description": "Reads, edits files and runs commands."},
    {"id": "plan", "name": "Plan", "description": "Read-only: explores and proposes a plan, changes nothing."},
    {
        "id": momentum.MODE,
        "name": momentum.NAME,
        "description": "Works on its own until the task is done and the check passes.",
    },
]
MODE_IDS = {mode["id"] for mode in MODES}

BUILTIN_COMMANDS = [
    {
        "name": "compact",
        "description": "Summarize the conversation so far to free up context",
        "input": {"hint": "optional focus for the summary"},
    },
    {
        "name": "equipo",
        "description": "Run a team on a task: arquitecto plans, senior codes, junior tests, reviewer reviews",
        "input": {"hint": "the task"},
    },
    {
        "name": "memory",
        "description": "What Quark remembers between sessions: list, add, forget or clear facts",
        "input": {"hint": "add [--user] TEXT | forget P1 | move P1 | clear project|user"},
    },
    {
        "name": "init",
        "description": "Write QUARK.md, a guide to this project that Quark reads in every session",
        "input": {"hint": "optional focus"},
    },
]

TOOL_KINDS = {
    "read_file": "read",
    "list_dir": "read",
    "load_skill": "read",
    "write_file": "edit",
    "edit_file": "edit",
    "delete_file": "delete",
    "delete_directory": "delete",
    "search_files": "search",
    "run_shell": "execute",
    "web_search": "fetch",
    "web_fetch": "fetch",
}
DIFF_TOOLS = {"write_file", "edit_file"}
PATH_TOOLS = {"read_file", "list_dir", "write_file", "edit_file", "delete_file", "delete_directory", "search_files"}



class _Either:
    """Set when either event is (what `request` checks to stop waiting)."""

    def __init__(self, *events: threading.Event | None):
        self.events = [e for e in events if e is not None]

    def is_set(self) -> bool:
        return any(e.is_set() for e in self.events)

class AcpError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


def tool_kind(name: str) -> str:
    return TOOL_KINDS.get(name, "other")


def new_session_id() -> str:
    return f"acp-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


def uri_to_path(uri: str) -> str | None:
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        path = unquote(parsed.path)
        # file:///C:/x on Windows
        if len(path) > 2 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return path
    if not parsed.scheme:
        return uri
    return None


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def title_from(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_TITLE else text[: MAX_TITLE - 1] + "…"


def _session_title(path: Path) -> tuple[str | None, int]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, 0
    messages = data.get("messages", [])
    for message in messages:
        if said_by_user(message) and isinstance(message.get("content"), str):
            return title_from(without_summary(message["content"])), len(messages)
    return None, len(messages)


class AcpSession:
    def __init__(self, session_id: str, cwd: Path, agent: Agent):
        self.id = session_id
        self.cwd = cwd
        self.agent = agent
        self.cancel: threading.Event | None = None
        self.busy = False
        self.lock = threading.Lock()
        self.always_allowed: set[str] = set()
        self.current_call: str | None = None
        self.calls = itertools.count(1)
        self.models: list[dict] = []
        self.titled = any(m.role == "user" for m in agent.session.messages)


class AcpServer:
    """One ACP connection: any number of sessions, each with its own agent. Requests are
    answered on the reader thread, except `session/prompt`, which runs on a thread of its own
    so the reader stays free for `session/cancel` and for the client's answers to our own
    requests (permissions, file writes)."""

    def __init__(
        self,
        args: argparse.Namespace,
        out: TextIO,
        build: Callable[[argparse.Namespace], Agent] | None = None,
    ):
        self.args = args
        self.out = out
        self._build = build
        self._write_lock = threading.Lock()
        self._closed = threading.Event()
        self.sessions: dict[str, AcpSession] = {}
        self.client_capabilities: dict = {}
        self.client_info: dict = {}
        self._request_ids = itertools.count(1)
        self._pending: dict[Any, tuple[threading.Event, list]] = {}
        self._local = threading.local()

    # -- wire -----------------------------------------------------------------------------

    def _write(self, payload: dict) -> None:
        payload = {"jsonrpc": "2.0", **payload}
        line = json.dumps(payload, ensure_ascii=False, default=str)
        with self._write_lock:
            try:
                self.out.write(line + "\n")
                self.out.flush()
            except (OSError, ValueError):
                self._closed.set()

    def respond(self, request_id: Any, result: Any) -> None:
        self._write({"id": request_id, "result": result})

    def respond_error(self, request_id: Any, code: int, message: str, data: Any = None) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._write({"id": request_id, "error": error})

    def notify(self, method: str, params: dict) -> None:
        self._write({"method": method, "params": params})

    def update(self, session_id: str, update: dict) -> None:
        self.notify("session/update", {"sessionId": session_id, "update": update})

    def request(self, method: str, params: dict, cancel: threading.Event | None = None) -> Any:
        """Sends a request to the client and blocks this (worker) thread for the answer.
        Returns None if the connection closes, or `cancel` is set, first."""
        request_id = f"q{next(self._request_ids)}"
        answered = threading.Event()
        box: list = []
        self._pending[request_id] = (answered, box)
        self._write({"id": request_id, "method": method, "params": params})
        try:
            while not answered.wait(0.2):
                if self._closed.is_set() or (cancel is not None and cancel.is_set()):
                    return None
        finally:
            self._pending.pop(request_id, None)
        response = box[0]
        if "error" in response:
            error = response["error"] or {}
            raise AcpError(error.get("code", INTERNAL_ERROR), error.get("message", "client error"))
        return response.get("result")

    def handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            self.respond_error(None, PARSE_ERROR, f"invalid JSON: {exc}")
            return
        if not isinstance(message, dict):
            self.respond_error(None, INVALID_REQUEST, "expected a JSON object")
            return
        method = message.get("method")
        request_id = message.get("id")
        if method is None:
            # A response to one of our requests.
            pending = self._pending.get(request_id)
            if pending is not None:
                answered, box = pending
                box.append(message)
                answered.set()
            return
        params = message.get("params") or {}
        if "id" not in message:
            self._notification(method, params)
            return
        if method == "session/prompt":
            threading.Thread(target=self._dispatch, args=(request_id, method, params), daemon=True).start()
            return
        self._dispatch(request_id, method, params)

    def _dispatch(self, request_id: Any, method: str, params: dict) -> None:
        handler = self.METHODS.get(method)
        if handler is None:
            self.respond_error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")
            return
        try:
            result = handler(self, params)
        except AcpError as exc:
            self.respond_error(request_id, exc.code, str(exc), exc.data)
            return
        except (KeyError, TypeError, ValueError) as exc:
            traceback.print_exc(file=sys.stderr)
            self.respond_error(request_id, INVALID_PARAMS, f"Invalid params for {method}: {exc}")
            return
        except Exception as exc:  # noqa: BLE001 - report, keep serving
            traceback.print_exc(file=sys.stderr)
            self.respond_error(request_id, INTERNAL_ERROR, _describe_error(exc))
            return
        finally:
            after, self._local.after = getattr(self._local, "after", None), None
        self.respond(request_id, result)
        if after is not None:
            # Work that must follow the response, e.g. updates for a session the client only
            # knows about once it has the response to session/new.
            threading.Thread(target=after, daemon=True).start()

    def _notification(self, method: str, params: dict) -> None:
        if method == "session/cancel":
            session = self.sessions.get(params.get("sessionId", ""))
            if session is not None and session.cancel is not None:
                session.cancel.set()
        # Anything else (including "$/cancel_request" and extension notifications) is ignored.

    def run(self, lines) -> None:
        for line in lines:
            self.handle_line(line)
            if self._closed.is_set():
                break
        self.shutdown()

    def shutdown(self) -> None:
        self._closed.set()
        for session in self.sessions.values():
            if session.cancel is not None:
                session.cancel.set()
        for answered, box in list(self._pending.values()):
            answered.set()

    # -- initialization -------------------------------------------------------------------

    def m_initialize(self, params: dict) -> dict:
        self.client_capabilities = params.get("clientCapabilities") or {}
        self.client_info = params.get("clientInfo") or {}
        auth_methods = []
        if (self.client_capabilities.get("auth") or {}).get("terminal"):
            auth_methods.append(
                {
                    "type": "terminal",
                    "id": "quark-setup",
                    "name": "Set up Quark",
                    "description": "Choose a provider and model and enter an API key (runs `quark init`).",
                    "args": ["init"],
                }
            )
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
                "mcpCapabilities": {"http": True, "sse": False},
                "sessionCapabilities": {"list": {}, "resume": {}, "close": {}},
            },
            "agentInfo": {"name": "quark", "title": "Quark", "version": __version__},
            "authMethods": auth_methods,
        }

    def m_authenticate(self, params: dict) -> dict:
        # The terminal method ran `quark init` in the client's terminal; nothing to do here
        # but check that a session can now be built (session/new reports what's missing).
        from . import config

        config.load_environment()
        return {}

    # -- sessions -------------------------------------------------------------------------

    def _session(self, params: dict) -> AcpSession:
        session = self.sessions.get(params.get("sessionId", ""))
        if session is None:
            raise AcpError(RESOURCE_NOT_FOUND, f"Unknown session: {params.get('sessionId')}")
        return session

    def _build_agent(self, cwd: Path, name: str, mcp_servers: list[dict]) -> Agent:
        args = copy.copy(self.args)
        args.workspace = str(cwd)
        args.session = name
        args.extra_mcp_servers = mcp_servers_from_acp(mcp_servers)
        build = self._build
        if build is None:
            from .cli import build_agent

            build = build_agent
        try:
            return build(args)
        except (RuntimeError, ValueError) as exc:
            # Almost always: no provider or API key configured yet.
            raise AcpError(
                AUTH_REQUIRED,
                f"Quark couldn't start: {exc} Run `quark init` in a terminal to choose a provider "
                "and enter an API key.",
            ) from exc

    def _open(self, params: dict, session_id: str) -> AcpSession:
        cwd = Path(params["cwd"]).expanduser()
        if not cwd.is_absolute():
            raise AcpError(INVALID_PARAMS, "cwd must be an absolute path")
        try:
            validate_name(session_id)
        except ValueError as exc:
            raise AcpError(INVALID_PARAMS, str(exc)) from exc
        old = self.sessions.pop(session_id, None)
        if old is not None and old.cancel is not None:
            old.cancel.set()
        agent = self._build_agent(cwd.resolve(), session_id, params.get("mcpServers") or [])
        session = AcpSession(session_id, cwd.resolve(), agent)
        self._attach(session)
        self.sessions[session_id] = session
        return session

    def _attach(self, session: AcpSession) -> None:
        agent = session.agent
        registry = agent.tools
        for tool in registry.all():
            self._route_approval(session, tool)
        if getattr(agent, "hooks", None) is not None:
            from .hooks import HOOK_QUESTION

            agent.hooks.approver = functools.partial(self._ask_permission, session, HOOK_QUESTION, "hook")
        original_register = registry.register

        def register(tool):
            self._route_approval(session, tool)
            original_register(tool)

        registry.register = register

        if (self.client_capabilities.get("fs") or {}).get("writeTextFile"):
            writer = functools.partial(self._client_write, session)
            for name in ("write_file", "edit_file"):
                tool = registry.get(name)
                if tool is not None:
                    tool.client_write = writer
        if (self.client_capabilities.get("fs") or {}).get("readTextFile"):
            # Reads (and the checks before an edit) see the editor's unsaved changes.
            reader = functools.partial(self._client_read, session)
            for name in ("read_file", "write_file", "edit_file"):
                tool = registry.get(name)
                if tool is not None:
                    tool.client_read = reader

    def _session_setup(self, session: AcpSession) -> dict:
        self._local.after = functools.partial(self._after_open, session)
        return {
            "modes": {"currentModeId": session.agent.mode, "availableModes": MODES},
            "configOptions": self._config_options(session),
        }

    def _after_open(self, session: AcpSession) -> None:
        """Runs once the response is out: commands, usage, and the model list (fetched from
        the provider, so it can take a moment)."""
        self.update(session.id, {"sessionUpdate": "available_commands_update", "availableCommands": self._commands(session)})
        self._send_usage(session)
        try:
            session.models = session.agent.provider.list_models() or []
        except Exception:  # noqa: BLE001 - offline, or no /models endpoint: keep the current one
            return
        if session.models and session.id in self.sessions:
            self.update(session.id, {"sessionUpdate": "config_option_update", "configOptions": self._config_options(session)})

    def _commands(self, session: AcpSession) -> list[dict]:
        commands = [dict(c) for c in BUILTIN_COMMANDS]
        names = {c["name"] for c in commands}
        for command in session.agent.user_commands.values():
            if command.name in names:
                continue
            commands.append(
                {"name": command.name, "description": command.description or "", "input": {"hint": "arguments"}}
            )
        return commands

    def _config_options(self, session: AcpSession) -> list[dict]:
        agent = session.agent
        current = agent.provider.model
        models = [{"value": current, "name": current}]
        for model in session.models:
            model_id = model.get("id") if isinstance(model, dict) else None
            if model_id and model_id != current:
                models.append({"value": model_id, "name": model.get("name") or model_id})
        return [
            {
                "id": "mode",
                "name": "Mode",
                "category": "mode",
                "type": "select",
                "currentValue": agent.mode,
                "options": [{"value": m["id"], "name": m["name"], "description": m["description"]} for m in MODES],
            },
            {
                "id": "model",
                "name": "Model",
                "category": "model",
                "type": "select",
                "currentValue": current,
                "options": models,
            },
        ]

    def m_session_new(self, params: dict) -> dict:
        session = self._open(params, new_session_id())
        return {"sessionId": session.id, **self._session_setup(session)}

    def m_session_load(self, params: dict) -> dict:
        session_id = params["sessionId"]
        cwd = Path(params["cwd"]).expanduser().resolve()
        if not (workspace_dir(cwd) / f"{session_id}.json").is_file():
            raise AcpError(RESOURCE_NOT_FOUND, f"No saved Quark session '{session_id}' for {cwd}")
        session = self._open(params, session_id)
        self._replay(session)
        return self._session_setup(session)

    def m_session_resume(self, params: dict) -> dict:
        session_id = params["sessionId"]
        cwd = Path(params["cwd"]).expanduser().resolve()
        if not (workspace_dir(cwd) / f"{session_id}.json").is_file():
            raise AcpError(RESOURCE_NOT_FOUND, f"No saved Quark session '{session_id}' for {cwd}")
        session = self._open(params, session_id)
        return self._session_setup(session)

    def m_session_close(self, params: dict) -> dict:
        session = self._session(params)
        if session.cancel is not None:
            session.cancel.set()
        self.sessions.pop(session.id, None)
        return {}

    def m_session_list(self, params: dict) -> dict:
        cwds = [Path(params["cwd"]).expanduser().resolve()] if params.get("cwd") else []
        if not cwds:
            cwds = sorted({s.cwd for s in self.sessions.values()})
        listed = []
        for cwd in cwds:
            directory = workspace_dir(cwd)
            if not directory.is_dir():
                continue
            for path in directory.glob("*.json"):
                if path.name.endswith(".corrupt.json") or path.name.startswith("."):
                    continue
                title, count = _session_title(path)
                if count == 0:
                    continue
                mtime = path.stat().st_mtime
                listed.append(
                    (
                        mtime,
                        {
                            "sessionId": path.stem,
                            "cwd": str(cwd),
                            "title": title or path.stem,
                            "updatedAt": dt.datetime.fromtimestamp(mtime, dt.timezone.utc)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        },
                    )
                )
        listed.sort(key=lambda item: item[0], reverse=True)
        return {"sessions": [info for _, info in listed]}

    def m_set_mode(self, params: dict) -> dict:
        session = self._session(params)
        mode = params["modeId"]
        if mode not in MODE_IDS:
            raise AcpError(INVALID_PARAMS, f"Unknown mode: {mode}")
        session.agent.mode = mode
        self.update(session.id, {"sessionUpdate": "current_mode_update", "currentModeId": mode})
        return {}

    def m_set_config_option(self, params: dict) -> dict:
        from .commands import apply_model

        session = self._session(params)
        config_id = params["configId"]
        value = params["value"]
        if config_id == "mode":
            if value not in MODE_IDS:
                raise AcpError(INVALID_PARAMS, f"Unknown mode: {value}")
            session.agent.mode = value
            self.update(session.id, {"sessionUpdate": "current_mode_update", "currentModeId": value})
        elif config_id == "model":
            try:
                apply_model(session.agent, session.models, str(value))
            except ValueError as exc:
                raise AcpError(INVALID_PARAMS, str(exc)) from exc
            self._send_usage(session)
        else:
            raise AcpError(INVALID_PARAMS, f"Unknown config option: {config_id}")
        return {"configOptions": self._config_options(session)}

    # -- history replay -------------------------------------------------------------------

    def _replay(self, session: AcpSession) -> None:
        calls: dict[str, tuple[str, dict]] = {}
        for message in session.agent.session.messages:
            if message.role == "user":
                if message.content and said_by_user(message):
                    self.update(session.id, {"sessionUpdate": "user_message_chunk", "content": _text(message.content)})
            elif message.role == "assistant":
                if message.content:
                    self.update(session.id, {"sessionUpdate": "agent_message_chunk", "content": _text(message.content)})
                for call in message.tool_calls or []:
                    calls[call.id] = (call.name, call.arguments if isinstance(call.arguments, dict) else {})
            elif message.role == "tool":
                name, arguments = calls.pop(message.tool_call_id, (message.name or "tool", {}))
                update = self._tool_call_start(session, f"h-{message.tool_call_id}", name, arguments)
                update.update(
                    status="failed" if message.content.startswith("Error") else "completed",
                    content=[{"type": "content", "content": _text(self._shown_output(name, message.content))}],
                )
                self.update(session.id, update)

    # -- prompts --------------------------------------------------------------------------

    def m_prompt(self, params: dict) -> dict:
        session = self._session(params)
        with session.lock:
            if session.busy:
                raise AcpError(INVALID_REQUEST, "This session is already answering a prompt.")
            session.busy = True
            session.cancel = threading.Event()
        cancel = session.cancel
        try:
            text = self._prompt_text(session, params.get("prompt") or [])
            if not session.titled and text.strip():
                session.titled = True
                self.update(session.id, {"sessionUpdate": "session_info_update", "title": title_from(text)})
            stop = self._run_prompt(session, text, cancel)
        finally:
            with session.lock:
                session.busy = False
                session.cancel = None
                session.current_call = None
        self._send_usage(session)
        return {"stopReason": stop}

    def _prompt_text(self, session: AcpSession, blocks: list[dict]) -> str:
        parts: list[str] = []
        images: list[dict] = []
        for block in blocks:
            kind = block.get("type")
            if kind == "text":
                parts.append(block.get("text", ""))
            elif kind == "image":
                images.append({"media_type": block.get("mimeType", ""), "data": block.get("data", "")})
            elif kind == "resource_link":
                path = uri_to_path(block.get("uri", ""))
                if path:
                    parts.append(f"@{self._mention_path(session, path)}")
                else:
                    parts.append(f"[{block.get('name') or 'link'}]({block.get('uri')})")
            elif kind == "resource":
                resource = block.get("resource") or {}
                uri = resource.get("uri", "")
                label = uri_to_path(uri) or uri
                if "text" in resource:
                    parts.append(f'\n<context source="{label}">\n{resource["text"]}\n</context>\n')
                else:
                    parts.append(f"[Attached binary resource {label}: not supported]")
        text = " ".join(part for part in parts if part).strip()
        if images:
            from .server import RequestError

            try:
                paths = save_pasted_images(images)
            except RequestError as exc:
                raise AcpError(INVALID_PARAMS, str(exc)) from exc
            text = "\n".join([text, *map(str, paths)]).strip()
        return text

    def _mention_path(self, session: AcpSession, path: str) -> str:
        try:
            relative = Path(path).resolve().relative_to(session.cwd)
            return relative.as_posix()
        except (ValueError, OSError):
            return path

    def _run_prompt(self, session: AcpSession, text: str, cancel: threading.Event) -> str:
        if not text:
            return "end_turn"
        if text.startswith("/"):
            name, _, argument = text[1:].partition(" ")
            name = name.strip().lower()
            if name == "compact":
                return self._run_compact(session, argument.strip())
            if name == "init":
                return self._run_init(session, argument.strip(), cancel)
            if name == "memory":
                from .memory import memory_command

                self._say(session, memory_command(session.agent, argument.strip()))
                return "end_turn"
            command = session.agent.user_commands.get(name)
            if command is not None:
                from .user_commands import render_command

                text = render_command(command, argument.strip())

        agent = session.agent
        reporter = self._tool_reporter(session)
        try:
            answer = agent.step(
                text,
                on_delta=lambda chunk: self.update(session.id, {"sessionUpdate": "agent_message_chunk", "content": _text(chunk)}),
                on_reasoning=lambda chunk: self.update(
                    session.id, {"sessionUpdate": "agent_thought_chunk", "content": _text(chunk)}
                ),
                on_tool=reporter,
                cancel=cancel,
            )
        except Exception:
            if cancel.is_set():
                return "cancelled"
            raise
        for notice in agent.pop_notices():
            self.update(session.id, {"sessionUpdate": "agent_message_chunk", "content": _text(f"\n\n> {notice}\n")})
        if cancel.is_set():
            return "cancelled"
        if answer.endswith(TRUNCATED_TEXT):
            return "max_tokens"
        if answer.startswith("Reached the maximum number of tool iterations"):
            return "max_turn_requests"
        if answer.startswith("Stopped:"):
            # Not streamed: the agent loop wrote it itself. Show why the turn ended.
            self.update(session.id, {"sessionUpdate": "agent_message_chunk", "content": _text(f"\n\n{answer}")})
        return "end_turn"

    def _say(self, session: AcpSession, text: str) -> None:
        self.update(session.id, {"sessionUpdate": "agent_message_chunk", "content": _text(text)})

    def _run_compact(self, session: AcpSession, focus: str) -> str:
        from .compact import compact_now

        agent = session.agent
        if not agent.session.messages:
            self._say(session, "Nothing to compact: the conversation is empty.")
            return "end_turn"
        before = agent.context_tokens()
        agent.session.messages = compact_now(agent.session.messages, agent.provider, focus)
        agent.session.save()
        agent.invalidate_usage()
        self._say(session, f"Compacted the conversation: context ~{before:,} → ~{agent.context_tokens():,} tokens.")
        return "end_turn"

    def _run_init(self, session: AcpSession, focus: str, cancel: threading.Event) -> str:
        from .init_project import InitError, generate_guide

        if session.agent.mode == "plan":
            self._say(session, "/init writes a file, so it isn't available in Plan mode.")
            return "end_turn"
        try:
            path = generate_guide(session.agent, focus, on_tool=self._tool_reporter(session), cancel=cancel)
        except InitError as exc:
            self._say(session, str(exc))
            return "end_turn"
        if cancel.is_set():
            return "cancelled"
        self._say(session, f"Saved {path.name}. It's part of the context from the next message.")
        return "end_turn"

    # -- tool calls -----------------------------------------------------------------------

    def _abs(self, session: AcpSession, path: str) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = session.cwd / candidate
        return candidate

    def _tool_call_start(self, session: AcpSession, call_id: str, name: str, arguments: dict) -> dict:
        update: dict[str, Any] = {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": describe_step(name, arguments),  # "Read a file: x.py", as in Quark's own views
            "kind": tool_kind(name),
            "status": "in_progress",
            "rawInput": arguments,
        }
        path = arguments.get("path")
        if name in PATH_TOOLS and isinstance(path, str) and path:
            location: dict[str, Any] = {"path": str(self._abs(session, path))}
            offset = arguments.get("offset")
            if name == "read_file" and isinstance(offset, int) and offset > 0:
                location["line"] = offset
            update["locations"] = [location]
        return update

    def _shown_output(self, name: str, output: str) -> str:
        if len(output) > MAX_TOOL_OUTPUT_SHOWN:
            output = output[:MAX_TOOL_OUTPUT_SHOWN] + "\n…"
        if name == "run_shell" or name == "read_file":
            fence = "```"
            while fence in output:
                fence += "`"
            return f"{fence}\n{output}\n{fence}"
        return output

    def _read_for_diff(self, path: Path, session: AcpSession | None = None) -> str | None:
        """The file's text for a diff: the editor's buffer when the client can give it (the
        edit builds on that, unsaved changes included), else the disk."""
        if session is not None and (self.client_capabilities.get("fs") or {}).get("readTextFile"):
            text = self._client_read(session, path)
            if text is not None and len(text.encode("utf-8")) <= MAX_DIFF_BYTES:
                return text
        try:
            if not path.is_file() or path.stat().st_size > MAX_DIFF_BYTES:
                return None
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def _tool_reporter(self, session: AcpSession):
        current: dict[str, Any] = {}

        def on_tool(name: str, arguments: dict, output: str | None) -> None:
            if output is None:
                call_id = f"call-{next(session.calls)}"
                session.current_call = call_id
                current.clear()
                current.update(id=call_id, name=name, arguments=arguments)
                path = arguments.get("path")
                if name in DIFF_TOOLS and isinstance(path, str):
                    target = self._abs(session, path)
                    current["target"] = target
                    current["old"] = self._read_for_diff(target, session)
                self.update(session.id, self._tool_call_start(session, call_id, name, arguments))
                return
            call_id = current.get("id") or f"call-{next(session.calls)}"
            failed = output.startswith("Error")
            content: list[dict] = []
            target = current.get("target")
            if not failed and target is not None:
                new = self._read_for_diff(target)
                if new is not None:
                    content.append({"type": "diff", "path": str(target), "oldText": current.get("old"), "newText": new})
            if not content or failed:
                content.append({"type": "content", "content": _text(self._shown_output(name, output))})
            self.update(
                session.id,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": call_id,
                    "status": "failed" if failed else "completed",
                    "content": content,
                    "rawOutput": {"output": output[:MAX_TOOL_OUTPUT_SHOWN]},
                },
            )
            session.current_call = None
            self._send_usage(session)

        return on_tool

    # -- permissions ----------------------------------------------------------------------

    def _route_approval(self, session: AcpSession, tool) -> None:
        from .tools.approval import approve_all

        question = getattr(tool, "approval_question", None)
        if question and getattr(tool, "confirm", approve_all) is not approve_all:
            tool.confirm = functools.partial(self._ask_permission, session, question, tool.name)
        if hasattr(tool, "path_approver"):
            tool.path_approver = lambda question, detail, name=tool.name: self._ask_permission(session, question, name, detail)

    def _ask_permission(self, session: AcpSession, question: str, tool_name: str, detail: str) -> bool:
        """Runs on the prompt's thread; blocks it until the client answers."""
        if question in session.always_allowed:
            return True
        # Normally the call being run, already shown as a tool_call; a plugin asking outside
        # any call gets a call id of its own.
        tool_call: dict[str, Any] = {"toolCallId": session.current_call or f"call-{next(session.calls)}"}
        if session.current_call is None:
            tool_call["title"] = f"{question} {detail}".strip()
        tool_call["content"] = [
            {"type": "content", "content": _text(f"{question}\n\n{self._shown_output('run_shell', detail)}")}
        ]
        params = {
            "sessionId": session.id,
            "toolCall": tool_call,
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "always", "name": "Always allow in this session", "kind": "allow_always"},
                {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
            ],
        }
        # Refused by itself after "approval_deny_after" minutes, when that's set (the editor's
        # dialog may stay open: answering it then does nothing).
        deny_after = config.approval_deny_after()
        expired = threading.Event()
        timer = threading.Timer(deny_after, expired.set) if deny_after else None
        if timer is not None:
            timer.daemon = True
            timer.start()
        either = _Either(session.cancel, expired)
        try:
            result = self.request("session/request_permission", params, cancel=either)
        except AcpError as exc:
            print(f"Permission request failed: {exc}", file=sys.stderr)
            return False
        finally:
            if timer is not None:
                timer.cancel()
        if expired.is_set() and result is None:
            deny_with(f"Nobody answered within {deny_after / 60:g} minutes; it was refused. Don't retry it.")
            return False
        outcome = (result or {}).get("outcome") or {}
        if outcome.get("outcome") != "selected":
            return False
        option = outcome.get("optionId")
        if option == "always":
            session.always_allowed.add(question)
            return True
        return option == "allow"

    # -- files through the client ---------------------------------------------------------

    def _client_read(self, session: AcpSession, target: Path) -> str | None:
        """The editor's text for a file (its buffer, unsaved changes included); None when the
        client can't give it, and the tool then uses the disk."""
        try:
            result = self.request(
                "fs/read_text_file", {"sessionId": session.id, "path": str(target)}, cancel=session.cancel
            )
        except AcpError as exc:
            print(f"Client read of {target} failed ({exc}); reading it from disk.", file=sys.stderr)
            return None
        content = (result or {}).get("content") if isinstance(result, dict) else None
        return content if isinstance(content, str) else None

    def _client_write(self, session: AcpSession, target: Path, content: str) -> bool:
        """Writes through the editor, so the change lands in its open buffer and shows in its
        review UI. False (the tool then writes the file itself) if the client refuses."""
        try:
            self.request(
                "fs/write_text_file",
                {"sessionId": session.id, "path": str(target), "content": content},
                cancel=session.cancel,
            )
        except AcpError as exc:
            print(f"Client write of {target} failed ({exc}); writing it directly.", file=sys.stderr)
            return False
        return True

    # -- usage ----------------------------------------------------------------------------

    def _send_usage(self, session: AcpSession) -> None:
        agent = session.agent
        size = agent.compact_threshold
        if size <= 0:
            return
        update: dict[str, Any] = {"sessionUpdate": "usage_update", "used": int(agent.context_tokens()), "size": int(size)}
        cost = agent.session_cost()
        if cost is not None:
            update["cost"] = {"amount": round(float(cost), 6), "currency": "USD"}
        self.update(session.id, update)

    METHODS: dict[str, Callable[..., Any]] = {
        "initialize": m_initialize,
        "authenticate": m_authenticate,
        "session/new": m_session_new,
        "session/load": m_session_load,
        "session/resume": m_session_resume,
        "session/close": m_session_close,
        "session/list": m_session_list,
        "session/prompt": m_prompt,
        "session/set_mode": m_set_mode,
        "session/set_config_option": m_set_config_option,
    }


def mcp_servers_from_acp(servers: list[dict]) -> dict[str, dict]:
    """The MCP servers a client passes in session/new, in ~/.quark/mcp.json's format."""
    converted: dict[str, dict] = {}
    for server in servers or []:
        name = server.get("name")
        if not name:
            continue
        if server.get("type") in ("http", "sse"):
            if server.get("type") == "sse":
                print(f"MCP server '{name}': SSE transport isn't supported; skipped.", file=sys.stderr)
                continue
            headers = {h["name"]: h["value"] for h in server.get("headers") or [] if "name" in h}
            converted[name] = {"url": server["url"], "headers": headers}
        elif server.get("command"):
            env = {e["name"]: e["value"] for e in server.get("env") or [] if "name" in e}
            converted[name] = {"command": server["command"], "args": list(server.get("args") or []), "env": env or None}
    return converted


def serve_acp(args: argparse.Namespace) -> int:
    reader, writer = _protocol_streams()
    server = AcpServer(args, writer)
    server.run(reader)
    return 0

"""`quark serve`: the agent behind a line-delimited JSON protocol on stdin/stdout.

This is how the desktop app (and any other front end) drives Quark without reimplementing
it: the same provider, tools, sessions, subagents, plugins and MCP servers that `quark tui`
builds, reached through requests and events instead of a terminal.

Wire format, one JSON object per line, UTF-8:

  client -> server   {"id": 7, "method": "send", "params": {"text": "hi"}}
  server -> client   {"id": 7, "result": {...}}           reply to a request
                     {"id": 7, "error": {"message": "..."}} failed request
                     {"event": "delta", "data": {...}}     something happened

Everything the agent does while answering arrives as events (`turn_start`, `delta`,
`reasoning`, `tool_start`, `tool_end`, `turn_end`, `approval_request`, `status`, `notice`),
so a client only needs to render them. See `Server.METHODS` for the requests it accepts.
When another front end (`quark telegram`, the TUI, a second `quark web` tab) changes the open
session's file while this server is idle, it reloads it and emits `session_updated`; the client
then asks for `history` again.

Only protocol messages ever reach the real stdout: `serve()` moves it aside and points file
descriptor 1 (and `sys.stdout`) at stderr, so a stray print() from a plugin, an MCP server or a
child process can't corrupt the stream. File descriptor 0 is likewise swapped for /dev/null so a
child process can't swallow requests meant for us.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import io
import itertools
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, TextIO

from . import __version__, config
from .agent import MODES, Agent
from .momentum import mode_name
from .documents import DocumentError, attach_files, split_attached_files
from .commands import apply_model, parse_clone_argument, parse_fork_argument, read_dir_command
from .permissions import user_path as permissions_file
from .session import Session, validate_name
from .speech import voice_approval
from .tools.base import deny_with
from .message import as_people_see_it, said_by_user

PROTOCOL_VERSION = 1
MAX_MENTIONS = 12
# Model requests in one turn that nobody watches (a scheduled task, a webhook): unlike the
# terminal, quark web or Telegram, no one can stop it, so it gets less room than a Build turn.
UNATTENDED_MAX_STEPS = 40
MAX_HISTORY_TOOL_OUTPUT = 4000
SESSION_WATCH_INTERVAL = 2.0  # seconds between looks at the session file for changes made elsewhere


MAX_PANEL_ARGS = 64 * 1024
MAX_PANEL_RESULT = 512 * 1024


def _panel_json(value: Any, what: str) -> Any:
    """`value` as it will travel to a panel: plain JSON, and not too large."""
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise RequestError(f"The panel's action {what} something that isn't JSON: {exc}") from exc
    if len(text) > MAX_PANEL_RESULT:
        raise RequestError(f"The panel's action {what} {len(text)} bytes; at most {MAX_PANEL_RESULT}.")
    return json.loads(text)



def _own_address(provider) -> str | None:
    """The address of a server that stands in for "openai"/"custom" (Ollama, LM Studio, a
    machine of the user's), so the page can name it; None when it's OpenAI's own."""
    url = getattr(provider, "base_url", None)
    if getattr(provider, "name", "") not in ("openai", "custom") or not url:
        return None
    from .providers.openai import DEFAULT_BASE_URL

    return None if url.rstrip("/") == DEFAULT_BASE_URL else url

class RequestError(Exception):
    """A request that can't be served; its message goes back to the client as is."""


def message_to_wire(message) -> dict:
    """A session Message as the client renders it (images reduced to a count)."""
    data: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        data["tool_calls"] = [{"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in message.tool_calls]
    if message.role == "tool":
        data["tool_call_id"] = message.tool_call_id
        data["name"] = message.name
        if len(message.content) > MAX_HISTORY_TOOL_OUTPUT:
            data["content"] = message.content[:MAX_HISTORY_TOOL_OUTPUT] + "\n…"
    if message.images:
        data["images"] = len(message.images)
    if message.at is not None:
        data["at"] = int(message.at * 1000)  # milliseconds, as the browser counts them
    if message.role == "user":
        from .commands import readable_command_output

        content, files = split_attached_files(readable_command_output(message.content))
        data["content"] = content
        if files:
            data["files"] = files
    return data


HISTORY_FILE_TURNS = 40  # turns of a reopened conversation that get their files listed


def _last_turn_files(agent) -> list[str]:
    """The files the turn that just ended added or changed (checkpoints.turn_files)."""
    from .checkpoints import turn_files

    messages = agent.session.messages
    start = len(messages)
    while start > 0 and not said_by_user(messages[start - 1]):
        start -= 1
    try:
        return turn_files(getattr(agent, "checkpoints", None), messages[start:])
    except Exception:  # noqa: BLE001 - a list of files is never worth failing a turn for
        return []


def _add_changed_files(wire: list[dict], shown: list, store) -> None:
    """Puts on the last message of each turn that changed files the files it added or changed
    ("changed"), so the page shows their Download buttons after a reload too."""
    if store is None or not getattr(store, "enabled", False):
        return
    from .checkpoints import turn_files

    # One git call per turn that changed files: only the latest turns, for a long conversation.
    starts = [i for i, m in enumerate(shown) if said_by_user(m)]
    start = starts[-HISTORY_FILE_TURNS] if len(starts) > HISTORY_FILE_TURNS else 0
    for end in range(start + 1, len(shown) + 1):
        if end < len(shown) and not said_by_user(shown[end]):
            continue
        turn = shown[start:end]
        if turn and any(getattr(m, "checkpoint", None) for m in turn):
            try:
                changed = turn_files(store, turn)
            except Exception:  # noqa: BLE001
                changed = []
            if changed:
                last = max((i for i in range(start, end) if shown[i].role == "assistant"), default=None)
                if last is not None:
                    wire[last]["changed"] = changed
        start = end


def describe_call(name: str, arguments: dict) -> str:
    """A one-line label for a tool call, e.g. `read_file quark/agent.py`."""
    for key in ("path", "command", "query", "pattern", "url", "task", "name", "topics"):
        value = arguments.get(key)
        if value:
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            text = " ".join(str(value).split())
            return f"{name} {text[:120]}{'…' if len(text) > 120 else ''}"
    return name


def save_setup(params: dict) -> dict:
    """Writes what the desktop setup screen collected: provider, model and options to
    ~/.quark/config.json, and the API key (if one was given) to ~/.quark/.env, replacing an
    older value for the same variable. Mirrors `quark init`, without the terminal."""
    provider = params.get("provider")
    if not provider:
        raise RequestError("Choose a provider.")
    saved = config.load_saved_config()
    saved["provider"] = provider
    saved["model"] = params.get("model") or config.DEFAULT_MODELS.get(provider, "")
    for key in ("base_url", "tool_mode", "shell_mode"):
        if key in params:
            saved[key] = params[key] or None
    config.save_config(saved)

    api_key = (params.get("api_key") or "").strip()
    env_var = config.API_KEY_ENV_VARS.get(provider)
    if api_key and env_var:
        from .profile_setup import set_global_env

        set_global_env(env_var, api_key)
    return saved


PASTE_DIR_NAME = "quark-pasted-images"
IMAGE_EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def save_pasted_images(images: list[dict]) -> list[Path]:
    import base64
    import tempfile
    import uuid

    from .attachments import MAX_IMAGE_BYTES, MAX_IMAGES

    if len(images) > MAX_IMAGES:
        raise RequestError(f"At most {MAX_IMAGES} images per message.")
    directory = Path(tempfile.gettempdir()) / PASTE_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for image in images:
        suffix = IMAGE_EXTENSIONS.get(image.get("media_type", ""), "")
        if not suffix:
            suffix = Path(image.get("name") or "").suffix.lower()
        if suffix not in IMAGE_EXTENSIONS.values() and suffix != ".jpeg":
            raise RequestError(f"Unsupported image type: {image.get('name') or image.get('media_type')}")
        try:
            data = base64.b64decode(image["data"], validate=True)
        except (KeyError, ValueError) as exc:
            raise RequestError("An image wasn't valid base64.") from exc
        if len(data) > MAX_IMAGE_BYTES:
            raise RequestError(f"{image.get('name') or 'An image'} is over {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
        path = directory / f"{uuid.uuid4().hex[:12]}{suffix}"
        path.write_bytes(data)
        paths.append(path)
    return paths


CUSTOM_DESCRIPTION = "any OpenAI-compatible server (LM Studio, llama.cpp, vLLM…) at the address you give"


def setup_state() -> dict:
    """What the setup screen needs: the providers, their default models, and what's set."""
    from .onboarding import PROVIDER_CHOICES

    config.load_environment()
    saved = config.load_saved_config()
    providers = []
    for _, (name, description) in PROVIDER_CHOICES.items():
        env_var = config.API_KEY_ENV_VARS.get(name)
        providers.append(
            {
                "name": name,
                "description": description,
                "default_model": config.DEFAULT_MODELS.get(name, ""),
                "key_env_var": env_var,
                "needs_key": name not in config.PROVIDERS_WITHOUT_REQUIRED_KEY,
                "has_key": bool(env_var and os.environ.get(env_var)),
            }
        )
        if name == "ollama":
            # Right after Ollama: any other server on this computer or the network that speaks
            # OpenAI's API (LM Studio, llama.cpp, vLLM…). It is "custom", named by its address.
            providers.append(
                {
                    "name": "custom",
                    "description": CUSTOM_DESCRIPTION,
                    "default_model": "",
                    "key_env_var": config.API_KEY_ENV_VARS.get("custom"),
                    "needs_key": False,
                    "has_key": bool(os.environ.get(config.API_KEY_ENV_VARS.get("custom", ""))),
                }
            )
        if name == "chatgpt":
            # No key: a sign-in, which happens on this computer (the browser comes back to it).
            from . import chatgpt_auth

            signed_in = chatgpt_auth.status().get("signed_in", False)
            providers[-1]["has_key"] = signed_in
            if not signed_in:
                providers[-1]["description"] = "your ChatGPT plan — first run `quark login chatgpt` on this computer"
    current = saved.get("provider")
    if current and all(p["name"] != current for p in providers):
        # Configured outside the picker (custom endpoint, Azure, Bedrock, a plugin…): keep it listed.
        env_var = config.API_KEY_ENV_VARS.get(current)
        providers.append(
            {
                "name": current,
                "description": "Configured in ~/.quark/config.json.",
                "default_model": config.DEFAULT_MODELS.get(current, ""),
                "key_env_var": env_var,
                "needs_key": bool(env_var) and current not in config.PROVIDERS_WITHOUT_REQUIRED_KEY,
                "has_key": bool(env_var and os.environ.get(env_var)),
            }
        )
    return {
        "providers": providers,
        "provider": saved.get("provider"),
        "model": saved.get("model"),
        "base_url": saved.get("base_url"),
        "tool_mode": saved.get("tool_mode") or "progressive",
        "shell_mode": saved.get("shell_mode") or ("ask" if saved.get("allow_shell") else "off"),
        # A model chosen, not just any setting: the page saves its language there on first sight.
        "configured": bool(saved.get("provider") or saved.get("model")),
    }


class Server:
    """Serves one agent (one workspace) to one client. Requests are handled on the reader
    thread; a turn, /compact, /init and the rewind summary run on a worker thread so the client
    can still cancel, answer approvals or switch modes while they do."""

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
        self._state_lock = threading.RLock()
        self._session_seen: tuple | None = None  # (path, (mtime_ns, size)) last seen while idle
        self.agent: Agent | None = None
        self.workspace: Path | None = None
        self.build_error: str | None = None
        self.busy = False
        # (turn id, text to send, mode, untrusted, unattended)
        self.queue: list[tuple[str, str, str, bool, bool]] = []
        self._untrusted_turn = False  # the running turn carries a webhook's request
        self._cancel: threading.Event | None = None
        self._turn_ids = itertools.count(1)
        self._approval_ids = itertools.count(1)
        self._approvals: dict[str, tuple[threading.Event, list[bool]]] = {}
        # (session, question) pairs answered "always" (`approve` with always=true): the same kind
        # of request in that session is allowed without asking again, until this server stops.
        self._always_allowed: set[tuple[str, str]] = set()
        self._approval_questions: dict[str, str] = {}
        # The rule offered with each pending approval ("allow it from now on in this project").
        self._approval_rules: dict[str, str] = {}
        self._approval_saved: dict[str, str] = {}
        self._approval_notes: dict[str, str] = {}  # refused permission id -> what to do instead
        self._models: dict[str | None, list[dict]] = {}  # profile -> the models its server lists
        self._picked: dict[str, dict] = {}  # profile -> the model chosen for it in this run
        self._main: tuple = ()  # what Quark was started with, before any change of model
        self._mention_index: list[str] | None = None
        self._closed = threading.Event()
        self._search_stale = threading.Event()  # set to make the running search give up
        self._panels: dict[tuple[str, str], tuple[Any, Any]] = {}  # the plugins' panels, see _attach_panels

    # -- wire -----------------------------------------------------------------------------

    def _write(self, payload: dict) -> None:
        line = json.dumps(payload, ensure_ascii=False, default=str)
        with self._write_lock:
            try:
                self.out.write(line + "\n")
                self.out.flush()
            except (OSError, ValueError):
                self._closed.set()  # the client went away

    def emit(self, event: str, **data: Any) -> None:
        self._write({"event": event, "data": data})

    def handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            self._write({"id": None, "error": {"message": f"invalid JSON: {exc}"}})
            return
        request_id = request.get("id")
        method = request.get("method", "")
        params = request.get("params") or {}
        handler = self.METHODS.get(method)
        if handler is None:
            self._write({"id": request_id, "error": {"message": f"unknown method: {method}"}})
            return
        self._answer(request_id, method, functools.partial(handler, self, **params))

    def _answer(self, request_id: Any, method: str, work: Callable[[], Any]) -> None:
        """Runs `work` and writes its reply. A handler that would hold up the requests behind it
        (cancel, approve, send, search) returns a function instead: that one runs on its own
        thread, and its reply is dropped if the server was closed meanwhile (except "shutdown")."""
        try:
            result = work()
        except RequestError as exc:
            self._write({"id": request_id, "error": {"message": str(exc)}})
            return
        except TypeError as exc:
            self._write({"id": request_id, "error": {"message": f"bad params for {method}: {exc}"}})
            return
        except Exception as exc:  # noqa: BLE001 - report, keep serving
            traceback.print_exc(file=sys.stderr)
            self._write({"id": request_id, "error": {"message": str(exc)}})
            return
        if callable(result):
            threading.Thread(target=self._answer, args=(request_id, method, result), daemon=True).start()
        elif not self._closed.is_set() or method == "shutdown":
            self._write({"id": request_id, "result": result})

    def run(self, lines: io.TextIOBase) -> None:
        self.start()
        self.watch_session()
        for line in lines:
            self.handle_line(line)
            if self._closed.is_set():
                break
        self.shutdown()

    # -- the session file, shared with other front ends ---------------------------------

    def watch_session(self, interval: float = SESSION_WATCH_INTERVAL) -> None:
        """Keeps the open session in step with its file in the background: several front ends
        (`quark web`, the TUI, `quark telegram`) can work on the same session, and a client
        should see what the others add without reopening it. Stops with the server."""

        def loop() -> None:
            while not self._closed.wait(interval):
                try:
                    self.check_session_file()
                except Exception as exc:  # noqa: BLE001 - never kill the server over this
                    print(f"quark: watching the session file: {exc}", file=sys.stderr)

        threading.Thread(target=loop, name="quark-session-watch", daemon=True).start()

    def check_session_file(self) -> bool:
        """If another program changed the open session's file while this server was idle,
        reloads it and emits `session_updated` so the client shows the new messages.
        Changes made by this server's own turns don't count: while busy the file is ours,
        and the reference is taken again once idle. Returns whether it reloaded."""
        with self._state_lock:
            agent = self.agent
            if agent is None or self.busy:
                self._session_seen = None
                return False
            path = agent.session.path
            try:
                stat = path.stat()
                stamp: tuple | None = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                stamp = None
            seen, self._session_seen = self._session_seen, (path, stamp)
            if seen is None or seen[0] != path or seen[1] == stamp:
                return False
            name = agent.session.name
            # load() follows a rename made elsewhere, and empties the session if it was deleted.
            agent.session.load()
            if stamp is None and agent.session.path == path:
                agent.session.messages, agent.session.usage = [], {}
            agent.invalidate_usage()
            renamed = agent.session.name != name
            if renamed:
                self._session_seen = None
        self.emit("session_changed" if renamed else "session_updated", session=agent.session.name)
        self._emit_status()
        return True

    # -- agent lifecycle ------------------------------------------------------------------

    def start(self) -> None:
        self._try_build()
        self.emit("ready", **self.info())

    def _try_build(self, session: str | None = None) -> None:
        """Builds the agent from self.args; `session` reopens that conversation instead of the
        one Quark was started with (a rebuild after Settings keeps the one on screen)."""
        build = self._build
        if build is None:
            from .cli import build_agent

            build = build_agent
        args = self.args
        if session or self._settings_win():
            args = argparse.Namespace(**vars(self.args))
            if session:
                args.session = session
            if self._settings_win():
                # Models chosen in Settings win over the ones the computer starts Quark with.
                for key in ("provider", "model", "base_url", "profile", "duo"):
                    if hasattr(args, key):
                        setattr(args, key, None)
        try:
            agent = build(args)
        except Exception as exc:  # noqa: BLE001 - e.g. no API key yet: the client shows setup
            self.agent = None
            self.build_error = str(exc)
            return
        self.build_error = None
        self._attach(agent)

    def _attach(self, agent: Agent) -> None:
        self.agent = agent
        self._models, self._picked = {}, {}
        main = agent.profiles.get("main") if getattr(agent, "profiles", None) else agent.provider
        self._main = (getattr(main, "name", ""), main.model, getattr(main, "base_url", None))
        self._mention_index = None
        read_file = agent.tools.get("read_file")
        self.workspace = getattr(read_file, "workspace", None)
        registry = agent.tools
        for tool in registry.all():
            self._route_approval(tool)
        if getattr(agent, "hooks", None) is not None:
            from .hooks import HOOK_QUESTION

            agent.hooks.approver = functools.partial(self._ask_approval, HOOK_QUESTION)
        # Tools a progressive topic unlocks later are registered then; route theirs too.
        original_register = registry.register

        def register(tool):
            self._route_approval(tool)
            original_register(tool)

        registry.register = register
        self._attach_panels(agent)

    def _attach_panels(self, agent: Agent) -> None:
        """The plugins' panels (see quark.plugins.Panel), each wired to emit `panel_push`."""
        from .plugins import panels_from_plugins

        for _plugin, panel in self._panels.values():
            panel._listeners = [f for f in panel._listeners if getattr(f, "server", None) is not self]
        plugins = getattr(agent.tools, "plugins", None) or []
        self._panels = panels_from_plugins(plugins, self.workspace or Path.cwd()) if plugins else {}
        for (plugin_name, panel_id), (_plugin, panel) in self._panels.items():

            def listener(data, plugin_name=plugin_name, panel_id=panel_id):
                self.emit("panel_push", plugin=plugin_name, panel=panel_id, data=_panel_json(data, "pushed"))

            listener.server = self
            panel._listeners.append(listener)

    def _untrusted_plugins(self) -> list[str]:
        """The project's own plugins that `auto` left out because they aren't trusted yet."""
        from .plugins import project_plugin_files, project_plugins_trusted

        try:
            mode = config.resolve_extension_mode("QUARK_PLUGINS_MODE", "plugins_mode", getattr(self.args, "plugins_mode", None))
        except ValueError:
            return []
        if mode != "auto" or self.workspace is None:
            return []
        files = project_plugin_files(self.workspace, config.CONFIG_DIR)
        if not files or project_plugins_trusted(self.workspace, config.CONFIG_DIR):
            return []
        return [path.name for path in files]

    def _panel(self, plugin: str, panel: str):
        self._require_agent()
        found = self._panels.get((plugin, panel)) if isinstance(plugin, str) and isinstance(panel, str) else None
        if found is None:
            raise RequestError(f"No panel '{panel}' in plugin '{plugin}'.")
        return found[1]

    def _route_approval(self, tool) -> None:
        from .tools.approval import approve_all

        question = getattr(tool, "approval_question", None)
        if question and getattr(tool, "confirm", approve_all) is not approve_all:
            tool.confirm = functools.partial(self._ask_approval, question)
        if hasattr(tool, "path_approver"):
            # A path outside the workspace for one command: asked even in auto mode, with a
            # question of its own per path, so "always" covers that path only.
            tool.path_approver = self._ask_approval

    def _ask_approval(self, question: str, detail: str) -> bool:
        """Runs on the worker thread; blocks it until the client answers `approve`."""
        if (self._session_name(), question) in self._always_allowed and not self._untrusted_turn:
            return True
        approval_id = f"a{next(self._approval_ids)}"
        answered = threading.Event()
        result: list[bool] = []
        self._approvals[approval_id] = (answered, result)
        self._approval_questions[approval_id] = question
        deny_after = config.approval_deny_after()
        rule = self._suggest_rule()
        if rule:
            self._approval_rules[approval_id] = rule
        self.emit(
            "approval_request", id=approval_id, question=question, detail=detail,
            expires_in=deny_after or None, rule=rule, spoken=voice_approval(question, detail),
        )
        cancel = self._cancel
        started = time.monotonic()
        note = None
        while not answered.wait(0.2):
            if self._closed.is_set() or (cancel is not None and cancel.is_set()):
                result.append(False)
                break
            if deny_after and time.monotonic() - started >= deny_after:
                result.append(False)
                note = f"Nobody answered within {deny_after / 60:g} minutes; it was refused. Don't retry it."
                break
        self._approvals.pop(approval_id, None)
        self._approval_questions.pop(approval_id, None)
        self._approval_rules.pop(approval_id, None)
        note = self._approval_notes.pop(approval_id, None) or note
        approved = bool(result and result[0])
        if not approved and note:
            deny_with(note)
        done = {"id": approval_id, "approved": approved}
        if not approved and note:
            done["note"] = note
        saved = self._approval_saved.pop(approval_id, None)
        if approved and saved:
            done["rule"] = saved
        self.emit("approval_done", **done)
        return approved

    def shutdown(self) -> None:
        self._closed.set()
        self._search_stale.set()
        if self._cancel is not None:
            self._cancel.set()
        for answered, result in list(self._approvals.values()):
            result.append(False)
            answered.set()

    def _require_agent(self) -> Agent:
        if self.agent is None:
            raise RequestError(self.build_error or "Quark isn't set up yet.")
        return self.agent

    def _require_idle(self) -> None:
        if self.busy:
            raise RequestError("Wait for the current reply to finish (or stop it) first.")

    # -- state ----------------------------------------------------------------------------

    def status(self) -> dict:
        from .commands import format_status

        agent = self.agent
        if agent is None:
            return {}
        fraction = agent.context_fraction()
        return {
            "mode": agent.mode,
            "running_mode": agent.running_mode,
            "model": agent.provider.model,
            "provider": getattr(agent.provider, "name", ""),
            "base_url": _own_address(agent.provider),
            "session": agent.session.name,
            "tokens": agent.context_tokens(),
            "tokens_estimated": agent.context_is_estimated(),
            "context_fraction": fraction,
            "cost": agent.session_cost(),
            "text": format_status(agent),
            "busy": self.busy,
            "queued": len(self.queue),
            "profile": getattr(agent.provider, "profile", None),
            "effort": getattr(agent.provider, "effort", None),
            "effort_supported": bool(getattr(agent.provider, "supports_effort", False))
            and not getattr(agent.provider, "effort_rejected", False),
            "duo": (
                {
                    "worker": agent.duo.worker_name,
                    "expert": agent.duo.expert_name,
                    "worker_model": agent.duo.worker.model,
                    "expert_model": agent.duo.expert.model,
                }
                if agent.duo_active()
                else None
            ),
            "choice": self._choice(),
            "flow": self._flow_name(),
        }

    @staticmethod
    def _flow_name() -> str | None:
        from .flows import active_flow

        flow = active_flow()
        return flow[0] if flow else None

    # -- which models are in use ------------------------------------------------------------

    def _choice(self) -> dict:
        """Which profile (or duo) and models this conversation is on. Nothing here is saved by the
        core: a client may keep it and give it back with `restore_choice` (a reloaded page gets a
        new core). "base" ties it to the settings it was made under: when those change, they win."""
        agent = self.agent
        duo = agent.duo if agent.duo_active() else None
        saved = config.load_saved_config()
        base = json.dumps([self._main, saved.get("profiles"), saved.get("duo")], sort_keys=True, default=str)
        return {
            "base": hashlib.sha256(base.encode()).hexdigest()[:16],
            "duo": [duo.worker_name, duo.expert_name] if duo else None,
            "profile": None if duo else getattr(agent.provider, "profile", None),
            "models": self._picked,
        }

    def m_restore_choice(self, choice: dict) -> dict:
        """Puts a `choice` from an earlier status back. What can't be (a profile that's gone, a
        model that takes no images in a conversation with some) is left as it was."""
        from .commands import _profiles, provider_command, start_duo
        from .routing import Duo, load_duo_settings

        self._require_idle()
        agent = self._require_agent()
        if not isinstance(choice, dict) or choice.get("base") != self._choice()["base"]:
            return {"restored": False, "status": self.status()}
        profiles = _profiles(agent)
        for name, info in (choice.get("models") or {}).items():
            try:
                info = {"id": str(info["id"]), **{k: info[k] for k in ("context_window", "images") if k in info}}
                apply_model(agent, [info], info["id"], profiles.get(name))
                self._picked[name] = info
            except (KeyError, TypeError, ValueError, RuntimeError):
                continue
        try:
            if choice.get("duo"):
                worker, expert = choice["duo"]
                current = agent.duo if agent.duo_active() else None
                if current is None or (current.worker_name, current.expert_name) != (worker, expert):
                    settings = {**load_duo_settings(), "worker": worker, "expert": expert, "enabled": True}
                    start_duo(agent, Duo.from_settings(profiles, settings))
            elif choice.get("profile") and (
                agent.duo_active() or choice["profile"] != getattr(agent.provider, "profile", None)
            ):
                provider_command(agent, choice["profile"])
        except (TypeError, ValueError, RuntimeError) as exc:
            print(f"quark: couldn't go back to the models chosen before: {exc}", file=sys.stderr)
        self._emit_status()
        return {"restored": True, "status": self.status()}

    def _provider_of(self, profile: str | None):
        from .commands import _profiles

        agent = self._require_agent()
        if not profile:
            return agent.provider
        try:
            return _profiles(agent).get(profile)
        except (ValueError, RuntimeError) as exc:
            raise RequestError(str(exc)) from exc

    def _emit_status(self) -> None:
        self.emit("status", **self.status())

    def info(self) -> dict:
        agent = self.agent
        data: dict[str, Any] = {
            "protocol": PROTOCOL_VERSION,
            "version": __version__,
            "ready": agent is not None,
            "error": self.build_error,
            # The modes in Tab / Shift+Tab order, with the names to show (Momentum's can change).
            "modes": [{"id": mode, "name": mode_name(mode)} for mode in MODES],
        }
        if agent is None:
            return data
        data.update(
            {
                "workspace": str(self.workspace) if self.workspace else None,
                "provider": getattr(agent.provider, "name", "") or config.resolve_provider(getattr(self.args, "provider", None)),
                "model": agent.provider.model,
                "mode": agent.mode,
                "session": agent.session.name,
                "tools": sorted(tool.name for tool in agent.tools.all()),
                "commands": [
                    {"name": c.name, "description": c.description} for c in agent.user_commands.values()
                ],
                "status": self.status(),
                "untrusted_plugins": self._untrusted_plugins(),
                "panels": [
                    {"plugin": plugin, "id": panel.id, "title": panel.title, "icon": panel.icon}
                    for (plugin, _), (_, panel) in self._panels.items()
                ],
            }
        )
        return data

    # -- methods --------------------------------------------------------------------------

    def m_info(self) -> dict:
        return self.info()

    def m_ping(self) -> str:
        return "pong"

    @staticmethod
    def _settings_win() -> bool:
        from .profile_setup import SETTINGS_SAVED

        return config.load_saved_config().get(SETTINGS_SAVED) is True

    def _flag_main(self) -> dict | None:
        """What "main" runs while the flags `quark web` was started with still win (nothing chosen
        in Settings yet): the saved settings with the flags on top. None when they don't apply."""
        from .profile_setup import main_spec

        flags = {k: getattr(self.args, k, None) for k in ("provider", "model", "base_url")}
        if self._settings_win() or not any(flags.values()):
            return None
        spec = main_spec()
        if flags["provider"] and flags["provider"] != spec["provider"]:
            spec = {"provider": flags["provider"], "model": config.DEFAULT_MODELS.get(flags["provider"], "")}
        if flags["model"] and flags["model"] != spec.get("model"):
            spec["model"] = flags["model"]
            spec.pop("context_window", None)
        if flags["base_url"]:
            spec["base_url"] = flags["base_url"]
        return spec

    def _adopt_flags(self) -> None:
        """Before the first thing saved from Settings: what the flags made main run is written as
        the saved main, so that once Settings win nothing changes by itself."""
        spec = self._flag_main()
        if spec is None:
            return
        saved = config.load_saved_config()
        for key in ("provider", "model", "base_url", "api_key_env", "context_window"):
            if spec.get(key):
                saved[key] = spec[key]
            else:
                saved.pop(key, None)
        config.save_config(saved)

    def m_setup_get(self) -> dict:
        flags = {} if self._settings_win() else {k: getattr(self.args, k, None) for k in ("provider", "model", "base_url")}
        return {**setup_state(), "flags": {k: v for k, v in flags.items() if v}}

    def m_setup_save(self, **params) -> dict:
        self._require_idle()
        save_setup(params)
        if self.agent is not None:
            from .profile_setup import mark_saved_from_settings

            mark_saved_from_settings()
        self._try_build()
        info = self.info()
        self.emit("ready", **info)
        if self.agent is None:
            raise RequestError(self.build_error or "Quark couldn't start with these settings.")
        return info

    def m_history(self) -> dict:
        agent = self._require_agent()
        shown = [m for m in as_people_see_it(agent.session.messages) if m.role != "system"]
        wire = [message_to_wire(m) for m in shown]
        _add_changed_files(wire, shown, getattr(agent, "checkpoints", None))
        return {"session": agent.session.name, "messages": wire}

    def m_send(
        self,
        text: str,
        mode: str | None = None,
        display: str | None = None,
        images: list[dict] | None = None,
        files: list[dict] | None = None,
        untrusted: bool = False,
        unattended: bool = False,
    ) -> dict:
        """Starts a turn, or queues it behind the running one. `display` is what the client
        shows as the user's message when `text` differs (e.g. an expanded custom command).
        `images` are pasted images, [{"name", "data": base64}]: saved to a temporary folder
        and attached by path, the same way an image path typed in the terminal is. `files`
        are other attachments (PDFs, text, code), same shape: their text goes into the
        message (see documents.py). `untrusted`: the text carries what another service sent (a
        webhook): that turn can't change the memory nor use "Always in this chat" answers.
        `unattended`: nobody watches the turn (a scheduled task, a webhook), so it gets
        UNATTENDED_MAX_STEPS model requests at most instead of the Build limit."""
        agent = self._require_agent()
        untrusted = untrusted is True
        unattended = unattended is True or untrusted
        text = text.strip()
        if files:
            try:
                text = attach_files(text, files)
            except DocumentError as exc:
                raise RequestError(str(exc)) from exc
        if images:
            display = display or text
            paths = save_pasted_images(images)
            text = "\n".join([text, *map(str, paths)]).strip()
        if not text:
            raise RequestError("Empty message.")
        mode = mode or agent.mode
        if mode not in MODES:
            raise RequestError(f"Unknown mode: {mode}")
        turn_id = f"t{next(self._turn_ids)}"
        with self._state_lock:
            if self.busy:
                self.queue.append((turn_id, text, mode, untrusted, unattended))
                shown, names = split_attached_files(display or text)
                self.emit("queued", turn=turn_id, text=shown, files=names, mode=mode, position=len(self.queue))
                self._emit_status()
                return {"turn": turn_id, "queued": True}
            self.busy = True
        self._start_turn(turn_id, text, mode, display, untrusted, unattended)
        return {"turn": turn_id, "queued": False}

    def m_command(self, name: str, argument: str = "") -> dict:
        """Runs one of the project's or user's markdown commands (see user_commands.py)."""
        from .user_commands import render_command

        agent = self._require_agent()
        command = agent.user_commands.get(name.lower().lstrip("/"))
        if command is None:
            raise RequestError(f"Unknown command: /{name}")
        display = f"/{command.name} {argument}".strip()
        return self.m_send(render_command(command, argument), display=display)

    def m_cancel(self) -> dict:
        with self._state_lock:
            dropped = len(self.queue)
            self.queue.clear()
            if self._cancel is not None:
                self._cancel.set()
        self._emit_status()
        return {"dropped": dropped}

    def _session_name(self) -> str:
        agent = self.agent
        return agent.session.name if agent is not None else ""

    def m_approve(
        self, id: str, approved: bool, always: bool = False, note: str | None = None, rule: str | None = None
    ) -> dict:
        """Answers a permission. `always`: also allow that kind for the rest of the conversation.
        `note` with a refusal: what to do instead, which the model gets with the refusal.
        `rule` with an approval: save that allow rule for this project (see quark/permissions.py),
        normally the one the request offered, maybe edited."""
        pending = self._approvals.get(id)
        if pending is None:
            raise RequestError("That approval is no longer pending.")
        if approved and isinstance(rule, str) and rule.strip():
            rules = self._rules()
            try:
                rules.add("allow", rule.strip())
            except ValueError as exc:
                raise RequestError(str(exc)) from None
            self._approval_saved[id] = rule.strip()
        if approved and always and id in self._approval_questions and not self._untrusted_turn:
            self._always_allowed.add((self._session_name(), self._approval_questions[id]))
        if not approved and isinstance(note, str) and note.strip():
            self._approval_notes[id] = note.strip()[:2000]
        answered, result = pending
        result.append(bool(approved))
        answered.set()
        return {}

    # -- permission rules (quark/permissions.py)

    def _rules(self):
        agent = self._require_agent()
        rules = getattr(agent.tools, "rules", None)
        if rules is None:
            from .permissions import Rules

            rules = Rules(self.workspace or Path.cwd())
        return rules

    def _suggest_rule(self) -> str | None:
        from .permissions import suggest
        from .tools.base import active_call

        call = active_call()
        if call is None or self.agent is None or getattr(self.agent.tools, "rules", None) is None:
            return None
        try:
            return suggest(*call, workspace=self.workspace)
        except Exception:  # noqa: BLE001 - only an offer; never stop a permission for it
            return None

    def m_permissions(self) -> dict:
        """The rules for this project: yours, yours everywhere and the project's own (whose allow
        rules count only once accepted)."""
        rules = self._rules()
        now = rules.current()
        return {
            "workspace": str(rules.workspace),
            "user": now["user"],
            "everywhere": now["everywhere"],
            "project": now["project"],
            "project_file": now["project_file"],
            "project_trusted": now["project_trusted"],
            "user_file": str(permissions_file()),
        }

    def m_permissions_add(self, kind: str, rule: str, everywhere: bool = False) -> dict:
        try:
            self._rules().add(kind, rule, everywhere=bool(everywhere))
        except ValueError as exc:
            raise RequestError(str(exc)) from None
        return self.m_permissions()

    def m_permissions_remove(self, rule: str) -> dict:
        self._rules().remove(rule)
        return self.m_permissions()

    def m_permissions_trust(self, accept: bool = True) -> dict:
        self._rules().trust(bool(accept))
        return self.m_permissions()

    def m_set_mode(self, mode: str) -> dict:
        agent = self._require_agent()
        if mode not in MODES:
            raise RequestError(f"Unknown mode: {mode}")
        agent.mode = mode
        self._emit_status()
        return self.status()

    def m_models(self, profile: str | None = None) -> dict | Callable[[], dict]:
        """The models a profile's server lists (default: the one in use). Given a profile, it
        answers from its own thread: the duo's two servers are asked at once, and one that's off
        doesn't hold up the other."""
        provider = self._provider_of(profile)
        name = getattr(provider, "profile", None)

        def ask() -> dict:
            try:
                models = provider.list_models()
            except Exception as exc:  # noqa: BLE001 - offline, or no /models endpoint
                return {"current": provider.model, "models": [], "error": str(exc)}
            self._models[name] = models
            self._add_facts(provider, models)
            return {"current": provider.model, "models": models, "closed": self._closed_catalog(provider, models)}

        return ask if profile else ask()

    @staticmethod
    def _add_facts(provider, models: list[dict]) -> None:
        """Price and context of each model, from models.dev, where its list knows the provider."""
        from .profile_setup import main_spec
        from .provider_catalog import catalog_id_of, model_facts
        from .routing import MAIN_PROFILE, load_profiles

        profile = getattr(provider, "profile", None) or MAIN_PROFILE
        spec = main_spec() if profile == MAIN_PROFILE else load_profiles().get(profile, {})
        cid = catalog_id_of(getattr(provider, "name", "") or "", spec.get("catalog"))
        if not cid:
            return
        for m in models:
            for key, value in model_facts(cid, m.get("id", "")).items():
                m.setdefault(key, value)

    def m_models_catalog(self, query: str = "") -> Callable[[], dict]:
        """Every provider Quark can add (models.dev's list), the asked-for ones first."""
        from .provider_catalog import CatalogError, providers

        def ask() -> dict:
            try:
                return {"providers": providers(str(query or ""))}
            except CatalogError as exc:
                return {"providers": [], "error": str(exc)}

        return ask

    def m_models_catalog_logos(self, ids: list | None = None) -> Callable[[], dict]:
        from .provider_catalog import logo

        wanted = [str(i) for i in (ids or [])][:60]

        def ask() -> dict:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=8) as pool:
                return {"logos": dict(zip(wanted, pool.map(logo, wanted)))}

        return ask

    @staticmethod
    def _closed_catalog(provider, models: list[dict]) -> bool:
        """A local server only has the models it lists (a cloud one may take names it doesn't)."""
        return bool(models) and getattr(provider, "name", "") == "custom"

    def m_set_model(self, model: str, profile: str | None = None) -> dict:
        agent = self._require_agent()
        provider = self._provider_of(profile)
        name = getattr(provider, "profile", None)
        models = self._models.get(name, [])
        info = next((m for m in models if m["id"] == model), None)
        if info is None and self._closed_catalog(provider, models):
            raise RequestError(f"{name or 'This server'} doesn't have {model}. It has: {', '.join(m['id'] for m in models[:10])}.")
        try:
            message = apply_model(agent, models, model, provider)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        if name:
            self._picked[name] = {k: v for k, v in (info or {"id": model}).items() if k in ("id", "context_window", "images")}
            if agent.duo_active():
                message = f"{name}: {message}"
        self._keep_model(provider, name, model, info)
        self._emit_status()
        return {"message": message, "status": self.status()}

    def _keep_model(self, provider, name: str | None, model: str, info: dict | None) -> None:
        """A model picked in the chat stays picked: saved for its profile (or main), so the next
        start of Quark, and the other pages, use it too."""
        from .profile_setup import main_spec, mark_saved_from_settings

        try:
            self._adopt_flags()
            saved = config.load_saved_config()
            window = (info or {}).get("context_window")
            if name in (None, "main"):
                spec = main_spec(saved)
                running = "ollama" if getattr(provider, "is_ollama", False) else getattr(provider, "name", "")
                same_place = spec["provider"] != "custom" or (spec.get("base_url") or "").rstrip("/") == (
                    getattr(provider, "base_url", None) or ""
                ).rstrip("/")
                if spec["provider"] != running or not same_place:
                    return  # Quark runs something else than what is saved: this run only
                saved["provider"], saved["model"] = spec["provider"], model
                if window:
                    saved["context_window"] = window
                else:
                    saved.pop("context_window", None)
            else:
                profiles = dict(saved.get("profiles") or {})
                if name not in profiles:
                    return
                profiles[name] = {**profiles[name], "model": model}
                if window:
                    profiles[name]["context_window"] = window
                else:
                    profiles[name].pop("context_window", None)
                saved["profiles"] = profiles
            mark_saved_from_settings(saved)
        except (OSError, ValueError, KeyError) as exc:
            print(f"quark: couldn't save the model picked: {exc}", file=sys.stderr)

    def _effort_providers(self, agent: Agent) -> list:
        providers = [agent.provider]
        duo = getattr(agent, "duo", None)
        if duo is not None:
            providers += [getattr(duo, "worker", None), getattr(duo, "expert", None)]
        return [p for p in providers if p is not None and hasattr(p, "set_effort")]

    def m_set_effort(self, effort: str | None = None) -> dict:
        """Reasoning effort for the next replies: "low", "medium", "high", or None (the
        model's default). Applies to every model the turn may use (the duo's too)."""
        agent = self._require_agent()
        try:
            for provider in self._effort_providers(agent):
                provider.set_effort(effort)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        self._effort = (agent.provider.effort,)
        self._emit_status()
        return {"status": self.status()}

    def m_export(
        self, format: str = "md", name: str | None = None, lang: str | None = None, tools: bool = True, path: str | None = None
    ) -> dict:
        """A conversation (the open one, or `name` of this folder) as a web page (html),
        Markdown or JSON, for the front end to download or share. html and md hide keys and
        tokens (`note` says how many), use `lang` for the page's own words and leave the tools
        out without `tools`. With `path` (the desktop app's "Save as", never a quark web page)
        the file is written there instead of sent back."""
        from .export import FORMATS, export_filename, export_text, hidden_note, saved_session
        from .secrets import ShareRedactor

        agent = self._require_agent()
        if format not in FORMATS:
            raise RequestError(f"Unknown format {format!r}: use html, md or json")
        if path is not None and (getattr(self.args, "web_core", False) or not isinstance(path, str) or not Path(path).is_absolute()):
            # A page of quark web may be a phone elsewhere: it gets the file, it doesn't pick
            # where on this computer to write one.
            raise RequestError("Saving to a path is only for the desktop app.")
        session = agent.session
        if name and name != session.name:
            try:
                session = saved_session(session.directory, name)
            except (OSError, ValueError) as exc:
                raise RequestError(str(exc)) from exc
        if not session.messages:
            raise RequestError("Nothing to export: the conversation is empty.")
        mime = {"html": "text/html", "md": "text/markdown", "json": "application/json"}[format]
        redactor = ShareRedactor.for_machine(getattr(agent, "workspace", None))
        content = export_text(session, format, redactor, lang, bool(tools))
        result = {
            "filename": export_filename(session, format),
            "mime": mime,
            "hidden": redactor.hidden,
            "note": hidden_note(redactor, format),
        }
        if path is None:
            return {**result, "content": content}
        try:
            Path(path).write_text(content, encoding="utf-8")
        except OSError as exc:
            raise RequestError(f"Couldn't write {path}: {exc}") from exc
        return {**result, "path": path}

    def m_builtin(self, name: str, argument: str = "") -> dict:
        """/context, /rename, /provider and /duo, the same as in the terminal: returns the
        text to show and the new status."""
        from .commands import BUILTIN_COMMANDS, run_builtin_command

        agent = self._require_agent()
        name = name.lower().lstrip("/")
        if name not in BUILTIN_COMMANDS:
            raise RequestError(f"Unknown command: /{name}")
        if name != "context" and argument.strip():
            self._require_idle()
        before = agent.session.name
        text = run_builtin_command(agent, f"/{name} {argument}".strip())
        if text is None:
            # `/equipo TASK` is a turn, not an instant command: the front end sends it.
            raise RequestError(f"/{name} {argument.strip()} is a message: send it")
        if agent.session.name != before:
            self._session_seen = None
            self.emit("session_changed", session=agent.session.name)
        self._emit_status()
        return {"text": text, "status": self.status()}

    # -- provider profiles (the setup screen's "Profiles" section) ---------------------------

    def m_profiles(self) -> dict:
        from .profile_setup import CONTEXT_CHOICES, PRESETS, describe_profiles
        from .routing import MAIN_PROFILE, load_duo_settings

        agent = self._require_agent()
        settings = load_duo_settings()
        main = agent.profiles.get(MAIN_PROFILE) if getattr(agent, "profiles", None) else agent.provider
        profiles = describe_profiles(getattr(agent.provider, "profile", None), settings)
        for row in profiles:
            row["model_now"] = self._picked.get(row["name"], {}).get("id") or row["model"]
        return {
            "profiles": profiles,
            "main": self._main_details(agent, main),
            "presets": PRESETS,
            "context_choices": list(CONTEXT_CHOICES),
            "duo": {
                "worker": settings.get("worker"),
                "expert": settings.get("expert") or (MAIN_PROFILE if settings.get("worker") else None),
                "enabled": settings.get("enabled", True) is not False and bool(settings.get("worker")),
                "active": agent.duo_active(),
            },
            "current": getattr(agent.provider, "profile", None),
        }

    def _main_locked(self) -> list[str]:
        """The settings of "main" that a command-line flag or an environment variable fixes for
        this run: saving them in Settings would change nothing until Quark starts without it."""
        win = self._settings_win()
        locked = [
            k for k in ("provider", "model", "base_url", "context_window")
            if getattr(self.args, k, None) and not (win and k != "context_window")
        ]
        for key, var in (("provider", "QUARK_PROVIDER"), ("base_url", "QUARK_BASE_URL"), ("context_window", "QUARK_CONTEXT_WINDOW")):
            if os.environ.get(var, "").strip() and key not in locked:
                locked.append(key)
        return locked

    def _main_details(self, agent, main) -> dict:
        from .profile_setup import main_settings

        saved = main_settings()
        profiles = getattr(agent, "profiles", None)
        window = profiles.window("main") if profiles is not None else getattr(agent, "context_window", None)
        return {
            "provider": getattr(main, "name", ""),
            "model": main.model,
            "base_url": getattr(main, "base_url", None),
            "context_window": window,
            "has_key": saved["has_key"],
            "saved": saved,
            "locked": self._main_locked(),
        }

    def _save_main(self, spec: dict, api_key: str | None) -> dict:
        """Settings › Profiles › main: writes the top-level config (see profile_setup.save_main).
        Only the context window changed: applied now, even mid-answer, like /context. Anything
        else: Quark is built again from the config, as the setup screen does (needs idle)."""
        from .commands import _profiles, apply_context_window
        from .profile_setup import main_settings, save_main
        from .routing import ProfileError

        agent = self._require_agent()
        before = main_settings()
        window = spec.get("context_window")
        only_window = bool(window) and all(
            (spec.get(k) or None) == (before.get(k) or None) for k in ("provider", "model", "base_url")
        ) and not api_key
        if not only_window:
            self._require_idle()
        try:
            save_main(spec, api_key or None)
            from .profile_setup import mark_saved_from_settings

            mark_saved_from_settings()
        except (ProfileError, ValueError) as exc:
            raise RequestError(str(exc)) from exc
        if only_window:
            if "context_window" not in self._main_locked():
                window = int(window)
                _profiles(agent).set_window("main", window)
                if agent.duo_active():
                    self._apply_duo()
                elif getattr(agent.provider, "profile", None) == "main":
                    apply_context_window(agent, window)
            self._emit_status()
            return self.m_profiles()
        self._try_build(agent.session.name)
        info = self.info()
        self.emit("ready", **info)
        if self.agent is None:
            raise RequestError(self.build_error or "Quark couldn't start with these settings.")
        return self.m_profiles()

    def m_profile_test(self, spec: dict, api_key: str | None = None, profile: str | None = None) -> dict:
        """Tries a provider. With `profile` and no key: the key that profile has saved."""
        from .profile_setup import main_spec, probe
        from .routing import MAIN_PROFILE, load_profiles

        spec = dict(spec or {})
        if profile and not api_key:
            saved = main_spec() if profile == MAIN_PROFILE else load_profiles().get(profile, {})
            for key in ("api_key", "api_key_env"):
                if saved.get(key) and not spec.get(key):
                    spec[key] = saved[key]
        return probe(spec, api_key or None)

    def m_profile_save(self, name: str, spec: dict, api_key: str | None = None, previous: str | None = None) -> dict:
        from .commands import _profiles
        from .profile_setup import remove_profile, save_profile, save_duo
        from .routing import MAIN_PROFILE, ProfileError, load_duo_settings

        self._adopt_flags()
        if name == MAIN_PROFILE or previous == MAIN_PROFILE:
            if name != previous:
                raise RequestError("'main' can't be renamed: it is the provider Quark starts with.")
            return self._save_main(spec, api_key)
        agent = self._require_agent()
        try:
            if previous and previous != name:
                # Renamed in the form: carry the key and the role over to the new name.
                old = agent.profiles.specs.get(previous, {}) if getattr(agent, "profiles", None) else {}
                if not api_key and old.get("api_key_env") and not spec.get("api_key_env"):
                    spec = {**spec, "api_key_env": old["api_key_env"]}
                save_profile(name, spec, api_key or None)
                duo = load_duo_settings()
                if previous in (duo.get("worker"), duo.get("expert")):
                    save_duo(
                        name if duo.get("worker") == previous else duo.get("worker"),
                        name if duo.get("expert") == previous else duo.get("expert"),
                        duo.get("enabled", True) is not False,
                    )
                remove_profile(previous)
            else:
                old = agent.profiles.specs.get(name, {}) if getattr(agent, "profiles", None) else {}
                if not api_key and old.get("api_key_env") and not spec.get("api_key_env"):
                    spec = {**spec, "api_key_env": old["api_key_env"]}
                save_profile(name, spec, api_key or None)
        except (ProfileError, ValueError) as exc:
            raise RequestError(str(exc)) from exc
        _profiles(agent).reload()
        for changed in (name, previous):
            self._models.pop(changed, None)
            self._picked.pop(changed, None)
        if agent.duo is not None:
            self._apply_duo()
        self._emit_status()
        return self.m_profiles()

    def m_profile_remove(self, name: str) -> dict:
        from .profile_setup import remove_profile
        from .routing import ProfileError

        agent = self._require_agent()
        if getattr(agent.provider, "profile", None) == name and not agent.duo_active():
            raise RequestError(f"'{name}' is the profile in use; switch to another first.")
        try:
            remove_profile(name)
        except ProfileError as exc:
            raise RequestError(str(exc)) from exc
        from .commands import _profiles

        _profiles(agent).reload()
        self._picked.pop(name, None)
        self._emit_status()
        return self.m_profiles()

    def m_profile_use(self, name: str) -> dict:
        from .commands import provider_command

        self._require_idle()
        agent = self._require_agent()
        text = provider_command(agent, name)
        if text.startswith("Error"):
            raise RequestError(text.removeprefix("Error: "))
        self._emit_status()
        return {**self.m_profiles(), "message": text}

    def m_duo_set(self, worker: str | None = None, expert: str | None = None, enabled: bool = True) -> dict:
        from .profile_setup import save_duo
        from .routing import ProfileError

        self._require_idle()
        self._require_agent()
        try:
            save_duo(worker or None, expert or None, enabled)
            message = self._apply_duo()
        except (ProfileError, ValueError, RuntimeError) as exc:
            raise RequestError(str(exc)) from exc
        return {**self.m_profiles(), "message": message}

    def _apply_duo(self) -> str:
        from .commands import apply_saved_duo

        message = apply_saved_duo(self._require_agent())
        self._emit_status()
        return message

    # -- Settings › Models: way of working, who runs each role, providers, flows ----------------

    def m_models_setup(self) -> dict:
        """Everything Settings › Models and › Providers show, in one answer."""
        from .flows import active_flow, load_flows
        from .profile_setup import PRESETS, connection_uses, list_connections, main_spec
        from .routing import MAIN_PROFILE, load_duo_settings, load_profiles

        agent = self._require_agent()
        saved = config.load_saved_config()
        main = self._flag_main() or main_spec(saved)
        specs = {MAIN_PROFILE: main, **load_profiles(saved)}
        duo = load_duo_settings(saved)
        flow = active_flow(saved)
        duo_on = bool(duo.get("worker")) and duo.get("enabled", True) is not False

        def role(name: str | None) -> dict | None:
            if not name or name not in specs:
                return None
            spec = specs[name]
            return {"profile": name, "provider": spec.get("provider"), "base_url": spec.get("base_url"),
                    "model": spec.get("model") or config.DEFAULT_MODELS.get(spec.get("provider") or "", ""),
                    "context_window": spec.get("context_window")}

        return {
            "way": "flow" if flow else "duo" if duo_on else "single",
            "flow": flow[0] if flow else None,
            "roles": {
                "main": role(MAIN_PROFILE),
                "worker": role(duo.get("worker")),
                "expert": role(duo.get("expert") or (MAIN_PROFILE if duo.get("worker") else None)),
            },
            "connections": [{**c, "uses": connection_uses(c["profiles"], saved)} for c in list_connections(saved, main)],
            "flows": [{"name": name, **value} for name, value in load_flows(saved).items()],
            "presets": PRESETS,
            "busy": self.busy,
            "running": {"provider": getattr(agent.provider, "name", ""), "model": agent.provider.model},
        }

    def _rebuild_keeping_session(self) -> None:
        agent = self._require_agent()
        self._try_build(agent.session.name)
        info = self.info()
        self.emit("ready", **info)
        if self.agent is None:
            raise RequestError(self.build_error or "Quark couldn't start with these settings.")

    def m_models_role(self, role: str, source: str, model: str | None = None) -> dict:
        """Who runs `role` ("main": the one model; "worker", "expert"): `model` of the provider
        of profile `source`. Saved, and in effect from the next message."""
        from .routing import ProfileError

        self._require_idle()
        agent = self._require_agent()
        self._adopt_flags()
        before = config.load_saved_config()
        try:
            self._set_role(role, source, model)
        except (ProfileError, ValueError, RuntimeError, RequestError) as exc:
            # A model that can't start leaves nothing behind: the settings go back to what they
            # were, and so does what runs.
            config.save_config(before)
            try:
                if role == "main" or self.agent is None:
                    self._try_build(agent.session.name)
                    self.emit("ready", **self.info())
                else:
                    from .commands import _profiles

                    _profiles(self.agent).reload()
                    self._apply_duo()
            except Exception:  # noqa: BLE001 - the first error is the one to show
                pass
            raise RequestError(str(exc)) from exc
        self._models.clear()
        self._picked.clear()
        self._emit_status()
        return self.m_models_setup()

    def _set_role(self, role: str, source: str, model: str | None) -> None:
        from .profile_setup import load_duo_settings, mark_saved_from_settings, profile_for, save_duo, set_main_model
        from .routing import ProfileError

        if role == "main":
            set_main_model(source, model or "")
            self._rebuild_keeping_session()
        elif role in ("worker", "expert"):
            name = profile_for(source, model or "")
            duo = load_duo_settings()
            worker = name if role == "worker" else duo.get("worker")
            expert = name if role == "expert" else duo.get("expert") or "main"
            if not worker:
                raise ProfileError("Choose the worker first")
            if worker == expert:
                raise ProfileError("The worker and the expert must be different models")
            save_duo(worker, expert, duo.get("enabled", True) is not False)
            mark_saved_from_settings()
            from .commands import _profiles

            _profiles(self.agent).reload()
            self._apply_duo()
        else:
            raise RequestError(f"Unknown role: {role}")

    # -- the context window of each role's model (Settings › Models)

    def _role_profile(self, role: str) -> str:
        from .routing import MAIN_PROFILE, load_duo_settings

        if role == "main":
            return MAIN_PROFILE
        duo = load_duo_settings()
        name = duo.get(role) or (MAIN_PROFILE if role == "expert" and duo.get("worker") else None)
        if role not in ("worker", "expert") or not name:
            raise RequestError(f"Unknown role: {role}")
        return name

    def m_models_context(self, role: str = "main") -> Callable[[], dict]:
        """What the context of `role`'s model is set to, and how much the model takes at most:
        what its server says (Ollama's own data on the model; a server's list of models), else
        models.dev. No "recommended" size: nothing reliable says how much fits a computer."""
        from .profile_setup import main_spec, server_of
        from .routing import MAIN_PROFILE, load_profiles

        name = self._role_profile(role)
        spec = (self._flag_main() or main_spec()) if name == MAIN_PROFILE else load_profiles().get(name, {})
        provider = self._provider_of(None if name == MAIN_PROFILE else name)
        model = spec.get("model") or provider.model
        kind, url = server_of({"provider": spec.get("provider") or "", "base_url": getattr(provider, "base_url", "") or spec.get("base_url")})
        locked = name == MAIN_PROFILE and "context_window" in self._main_locked()

        def ask() -> dict:
            most, source, loaded = self._model_max_context(provider, spec, kind, model)
            return {
                "role": role, "model": model, "current": spec.get("context_window"),
                "max": most, "source": source, "ollama": kind == "ollama" and not model.endswith("cloud"),
                "loaded": loaded, "locked": locked, "choices": [8192, 32768, 65536, 131072, 200000, 262144, 1048576],
            }

        return ask

    def _model_max_context(self, provider, spec: dict, kind: str, model: str) -> tuple[int | None, str | None, int | None]:
        """(most tokens the model takes, where that comes from, what Ollama has it loaded with)."""
        import httpx

        from .ollama_catalog import api_root
        from .provider_catalog import catalog_id_of, model_facts

        loaded = None
        if kind == "ollama":
            root = api_root(getattr(provider, "base_url", "") or spec.get("base_url") or "")
            try:
                shown = httpx.post(f"{root}/api/show", json={"model": model}, timeout=httpx.Timeout(10))
                info = shown.json().get("model_info") or {} if shown.status_code == 200 else {}
                most = next((v for k, v in info.items() if k.endswith(".context_length") and isinstance(v, int)), None)
                for m in httpx.get(f"{root}/api/ps", timeout=httpx.Timeout(5)).json().get("models", []):
                    if model in (m.get("name"), m.get("model")) and isinstance(m.get("context_length"), int):
                        loaded = m["context_length"]
                if most:
                    return most, "ollama", loaded
            except (httpx.HTTPError, ValueError, AttributeError):
                pass
        listed = self._models.get(getattr(provider, "profile", None)) or []
        if not listed:
            try:
                listed = provider.list_models()
            except Exception:  # noqa: BLE001 - a server without a list
                listed = []
        entry = next((m for m in listed if m.get("id") == model), None)
        if entry and entry.get("context_window"):
            return int(entry["context_window"]), "server", loaded
        facts = model_facts(catalog_id_of(getattr(provider, "name", "") or "", spec.get("catalog")), model)
        if facts.get("context_window"):
            return int(facts["context_window"]), "models.dev", loaded
        return None, None, loaded

    def m_models_context_set(self, role: str = "main", tokens: int | None = None) -> dict:
        """Sets the context window of `role`'s model (None: back to what Quark finds by itself,
        from the next start). Applied at once, even mid-answer, like /context."""
        from .commands import _profiles, apply_context_window
        from .profile_setup import mark_saved_from_settings, save_main, save_profile
        from .routing import MAIN_PROFILE, load_profiles

        agent = self._require_agent()
        name = self._role_profile(role)
        from .commands import parse_tokens

        try:
            window = (parse_tokens(tokens) if isinstance(tokens, str) else int(tokens)) if tokens else None
        except (TypeError, ValueError):
            raise RequestError("That isn't a number of tokens (like 64000, 64k or 1m).") from None
        if window is not None and not 2000 <= window <= 10_000_000:
            raise RequestError("The context window must be between 2,000 and 10,000,000 tokens.")
        if name == MAIN_PROFILE:
            if "context_window" in self._main_locked():
                raise RequestError("Quark was started with --context-window (or QUARK_CONTEXT_WINDOW): that one counts until it starts without it.")
            self._adopt_flags()
            saved = config.load_saved_config()
            save_main({k: saved.get(k) for k in ("provider", "model", "base_url")} | {"context_window": window})
        else:
            spec = dict(load_profiles().get(name) or {})
            if not spec:
                raise RequestError(f"No provider profile named '{name}'")
            spec["context_window"] = window
            save_profile(name, spec)
        mark_saved_from_settings()
        if window:
            _profiles(agent).set_window(name, window)
            if agent.duo_active():
                self._apply_duo()
            elif (getattr(agent.provider, "profile", None) or MAIN_PROFILE) == name:
                apply_context_window(agent, window)
        self._emit_status()
        return self.m_models_setup()

    def m_models_way(self, way: str, flow: str | None = None) -> dict:
        """How Quark works from the next message: "single" (one model), "duo" (worker + expert,
        needs a worker) or "flow" (the steps of flow `flow`)."""
        from .commands import provider_command
        from .flows import FlowError, active_flow, set_active
        from .profile_setup import load_duo_settings, mark_saved_from_settings, save_duo
        from .routing import ProfileError

        self._require_idle()
        agent = self._require_agent()
        self._adopt_flags()
        duo = load_duo_settings()
        try:
            if way == "duo":
                if not duo.get("worker"):
                    raise RequestError("Choose the worker's model first.")
                set_active(None)
                save_duo(duo["worker"], duo.get("expert") or "main", True)
            elif way in ("single", "flow"):
                if way == "flow" and not active_flow():
                    # Deleting the flow later goes back to how Quark worked before it.
                    saved = config.load_saved_config()
                    on = bool(duo.get("worker")) and duo.get("enabled", True) is not False
                    saved["way_before_flow"] = "duo" if on else "single"
                    config.save_config(saved)
                set_active(flow if way == "flow" else None)
                if duo.get("worker"):
                    save_duo(duo["worker"], duo.get("expert") or "main", False)
            else:
                raise RequestError(f"Unknown way of working: {way}")
            mark_saved_from_settings()
            self._apply_duo()
            if way != "duo" and getattr(agent.provider, "profile", None) not in (None, "main"):
                # The duo leaves the worker's provider in place: back to the one model.
                provider_command(agent, "main")
        except (FlowError, ProfileError, ValueError, RuntimeError) as exc:
            raise RequestError(str(exc)) from exc
        self._emit_status()
        return self.m_models_setup()

    def m_models_connection_add(self, spec: dict, api_key: str | None = None) -> dict:
        from .commands import _profiles
        from .profile_setup import add_connection
        from .routing import ProfileError

        agent = self._require_agent()
        self._adopt_flags()
        from .routing import MAIN_PROFILE, load_profiles

        had = {MAIN_PROFILE, *load_profiles()}
        try:
            name = add_connection(spec or {}, api_key or None)
        except (ProfileError, ValueError) as exc:
            raise RequestError(str(exc)) from exc
        _profiles(agent).reload()
        # Already there (Ollama added again): the one there is, no copy.
        return {**self.m_models_setup(), "added": name, "existed": name in had}

    def m_models_connection_remove(self, profile: str, source: str | None = None, model: str | None = None) -> dict:
        """Removes a provider. With `source`/`model`: what runs on it moves to that model first
        (main, the duo's roles, flow steps), so any provider can be removed, main's too."""
        from .commands import _profiles
        from .profile_setup import remove_connection
        from .routing import ProfileError

        agent = self._require_agent()
        self._adopt_flags()
        if source:
            return self._replace_connection(agent, profile, source, model or "")
        if getattr(agent.provider, "profile", None) not in (None, "main") and not agent.duo_active():
            from .profile_setup import list_connections

            group = next((g for g in list_connections() if profile in g["profiles"]), None)
            if group and agent.provider.profile in group["profiles"]:
                raise RequestError("This conversation is using that provider now: choose another model first.")
        try:
            removed = remove_connection(profile)
        except ProfileError as exc:
            raise RequestError(str(exc)) from exc
        _profiles(agent).reload()
        for name in removed:
            self._models.pop(name, None)
            self._picked.pop(name, None)
        return self.m_models_setup()

    def m_models_connection_edit(self, profile: str, base_url: str | None = None, api_key: str | None = None,
                                 label: str | None = None) -> dict:
        """Changes a provider in place (address, key, name): what runs on it keeps running on it,
        now at the new address or with the new key."""
        from .commands import _profiles
        from .profile_setup import edit_connection, list_connections
        from .routing import MAIN_PROFILE, ProfileError

        agent = self._require_agent()
        self._adopt_flags()
        group = next((g for g in list_connections() if profile in g["profiles"]), None)
        # Only the name changes: nothing to restart. Otherwise what runs on it is rebuilt.
        rebuild_main = bool(group and MAIN_PROFILE in group["profiles"]) and (base_url is not None or bool(api_key))
        if rebuild_main:
            self._require_idle()
        before = config.load_saved_config()
        try:
            changed = edit_connection(profile, base_url, api_key, label)
            if rebuild_main:
                self._rebuild_keeping_session()
            else:
                _profiles(self.agent).reload()
                self._apply_duo()
        except (ProfileError, ValueError, RuntimeError, RequestError) as exc:
            config.save_config(before)
            try:
                if rebuild_main or self.agent is None:
                    self._try_build(agent.session.name)
                    self.emit("ready", **self.info())
                else:
                    _profiles(self.agent).reload()
                    self._apply_duo()
            except Exception:  # noqa: BLE001 - the first error is the one to show
                pass
            raise RequestError(str(exc)) from exc
        for name in changed:
            self._models.pop(name, None)
        self._emit_status()
        return self.m_models_setup()

    def _replace_connection(self, agent, profile: str, source: str, model: str) -> dict:
        from .commands import _profiles
        from .profile_setup import list_connections, replace_connection
        from .routing import MAIN_PROFILE, ProfileError

        self._require_idle()
        group = next((g for g in list_connections() if profile in g["profiles"]), None)
        moves_main = bool(group and MAIN_PROFILE in group["profiles"])
        before = config.load_saved_config()
        try:
            removed = replace_connection(profile, source, model)
            if moves_main:
                self._rebuild_keeping_session()
            else:
                _profiles(self.agent).reload()
                self._apply_duo()
        except (ProfileError, ValueError, RuntimeError, RequestError) as exc:
            config.save_config(before)
            try:
                if moves_main or self.agent is None:
                    self._try_build(agent.session.name)
                    self.emit("ready", **self.info())
                else:
                    _profiles(self.agent).reload()
                    self._apply_duo()
            except Exception:  # noqa: BLE001 - the first error is the one to show
                pass
            raise RequestError(str(exc)) from exc
        for name in removed:
            self._models.pop(name, None)
            self._picked.pop(name, None)
        self._models.clear()
        self._picked.clear()
        self._emit_status()
        return self.m_models_setup()

    def m_models_flow_save(self, name: str, steps: list, previous: str | None = None, activate: bool = False) -> dict:
        from .flows import FlowError, save_flow, set_active

        self._require_agent()
        self._adopt_flags()
        try:
            save_flow(name, steps, previous or None)
            if activate:
                self.m_models_way("flow", name.strip())
        except FlowError as exc:
            raise RequestError(str(exc)) from exc
        return self.m_models_setup()

    def m_models_flow_remove(self, name: str) -> dict:
        """Deletes a flow. The one in use: Quark goes back to how it worked before it was chosen
        (one model, or worker + expert), and the answer says which ("back_to")."""
        from .flows import FlowError, active_flow, remove_flow
        from .profile_setup import load_duo_settings

        self._require_agent()
        was_active = (active_flow() or (None,))[0] == name
        try:
            remove_flow(name)
        except FlowError as exc:
            raise RequestError(str(exc)) from exc
        back_to = None
        if was_active:
            saved = config.load_saved_config()
            # Not recorded (a flow chosen before this was kept): the duo if it's set up.
            back_to = saved.pop("way_before_flow", None) or ("duo" if load_duo_settings(saved).get("worker") else "single")
            config.save_config(saved)
            if back_to == "duo" and not load_duo_settings().get("worker"):
                back_to = "single"
            self.m_models_way(back_to)
        self._emit_status()
        return {**self.m_models_setup(), "back_to": back_to}

    # -- Ollama's catalog: its cloud models and the ones to download (Settings › Models)

    def _ollama_of(self, profile: str | None) -> str:
        """The address of the Ollama that profile `profile` talks to."""
        from .profile_setup import server_of

        provider = self._provider_of(profile)
        url = getattr(provider, "base_url", "") or ""
        kind = server_of({"provider": getattr(provider, "name", ""), "base_url": url})[0]
        if kind != "ollama" and not getattr(provider, "is_ollama", False):
            raise RequestError("That provider isn't Ollama.")
        return url

    @staticmethod
    def _ollama_installed(url: str) -> set[str]:
        import httpx

        from .ollama_catalog import api_root

        try:
            response = httpx.get(f"{api_root(url)}/api/tags", timeout=httpx.Timeout(5))
            response.raise_for_status()
            names = set()
            for m in response.json().get("models", []):
                for name in (m.get("name"), m.get("model")):
                    if name:
                        names.add(name)
                        if name.endswith(":latest"):
                            names.add(name[: -len(":latest")])
            return names
        except (httpx.HTTPError, ValueError):
            return set()

    def m_models_ollama_cloud(self, profile: str | None = None) -> Callable[[], dict]:
        """Ollama's cloud models, by the names this Ollama runs them under."""
        from .ollama_catalog import CatalogError, cloud_models

        url = self._ollama_of(profile)

        def ask() -> dict:
            try:
                models = cloud_models()
            except CatalogError as exc:
                return {"models": [], "error": str(exc)}
            installed = self._ollama_installed(url)
            return {"models": [{**m, "installed": m["id"] in installed} for m in models]}

        return ask

    def m_models_ollama_library(self, profile: str | None = None, query: str = "", page: int = 1) -> Callable[[], dict]:
        """A page of the models ollama.com has to download (only ones that can use tools)."""
        from .ollama_catalog import CatalogError, library

        url = self._ollama_of(profile)

        def ask() -> dict:
            try:
                found = library(str(query or ""), max(1, int(page or 1)))
            except CatalogError as exc:
                return {"models": [], "more": False, "page": page, "error": str(exc)}
            installed = {n.partition(":")[0] for n in self._ollama_installed(url)}
            for m in found["models"]:
                m["installed"] = m["family"] in installed
            return found

        return ask

    def m_models_ollama_tags(self, family: str, profile: str | None = None) -> Callable[[], dict]:
        """The variants of one model, with their download sizes and which are on this Ollama."""
        from .ollama_catalog import PULLS, CatalogError, tags

        url = self._ollama_of(profile)

        def ask() -> dict:
            try:
                found = tags(family)
            except CatalogError as exc:
                return {"tags": [], "error": str(exc)}
            installed = self._ollama_installed(url)
            running = {j["model"]: j for j in PULLS.list(url)}
            return {"tags": [{**t, "installed": t["id"] in installed, "pull": running.get(t["id"])} for t in found]}

        return ask

    def m_models_ollama_pull(self, model: str, profile: str | None = None) -> dict:
        """Downloads `model` to this Ollama: only ever asked for by the person, from Settings."""
        import re

        from .ollama_catalog import PULLS

        url = self._ollama_of(profile)
        if not re.fullmatch(r"[A-Za-z0-9._/-]+(:[A-Za-z0-9._-]+)?", model or ""):
            raise RequestError("That isn't a model name.")
        return PULLS.start(url, model)

    def m_models_ollama_pulls(self, profile: str | None = None) -> dict:
        from .ollama_catalog import PULLS

        return {"pulls": PULLS.list(self._ollama_of(profile))}

    def m_models_ollama_cancel(self, model: str, profile: str | None = None) -> dict:
        from .ollama_catalog import PULLS

        url = self._ollama_of(profile)
        PULLS.cancel(url, model)
        return {"pulls": PULLS.list(url)}

    def m_models_ollama_signed_in(self, model: str, profile: str | None = None) -> Callable[[], dict]:
        """Before a cloud model is chosen: this Ollama is signed in to ollama.com and knows it.
        Not signed in: `signin_url`, the link Ollama gives to connect it from any browser."""
        from .ollama_catalog import CatalogError, SignInNeeded, ensure_cloud

        url = self._ollama_of(profile)

        def ask() -> dict:
            try:
                ensure_cloud(url, model)
            except SignInNeeded as exc:
                return {"ok": False, "error": str(exc), "signin_url": exc.url}
            except CatalogError as exc:
                return {"ok": False, "error": str(exc)}
            self._models.pop(profile, None)
            return {"ok": True}

        return ask

    def m_sessions(self) -> dict:
        agent = self._require_agent()
        return {"current": agent.session.name, "nodes": Session.tree(agent.session.directory)}

    def m_search(self, query: str) -> Callable[[], dict]:
        """Sessions of this workspace matching `query` by name or content (see Session.search).
        Reading hundreds of them takes seconds, so it answers from its own thread, and a newer
        search makes this one give up (it replies "superseded", with no results)."""
        if not isinstance(query, str):
            raise RequestError("The search text must be a string.")
        directory = self._require_agent().session.directory
        self._search_stale.set()
        stale = self._search_stale = threading.Event()

        def search() -> dict:
            results = Session.search(directory, query, stale.is_set)
            return {"superseded": True, "results": []} if results is None else {"results": results}

        return search

    def _switch_session(self, session: Session) -> dict:
        agent = self._require_agent()
        agent.session = session
        self._session_seen = None
        agent.invalidate_usage()
        agent.tools.evidence.clear()
        self.emit("session_changed", session=session.name)
        self._emit_status()
        return self.m_history()

    def m_open_session(self, name: str) -> dict:
        self._require_idle()
        agent = self._require_agent()
        try:
            validate_name(name)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        # Same directory as the open session (sessions are kept per workspace).
        session = Session.__new__(Session)
        session.name = name
        session.directory = agent.session.directory
        session.path = session.directory / f"{name}.json"
        session.messages, session.usage, session.parent = [], {}, None
        session.load()
        return self._switch_session(session)

    def m_new_session(self, name: str | None = None) -> dict:
        """Starts an empty conversation under a new name: `name`, or a dated one when none is
        given (like /new in the TUI). The current conversation is kept, never cleared."""
        self._require_idle()
        agent = self._require_agent()
        if not name:
            name = Session.unused_name(agent.session.directory)
        try:
            validate_name(name)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        if (agent.session.directory / f"{name}.json").is_file():
            raise RequestError(f"Session '{name}' already exists.")
        return self.m_open_session(name)

    def m_delete_session(self, name: str) -> dict:
        agent = self._require_agent()
        if name == agent.session.name:
            raise RequestError("Can't delete the session that's open; switch to another first.")
        validate_name(name)
        path = agent.session.directory / f"{name}.json"
        if not path.is_file():
            raise RequestError(f"No session named '{name}'.")
        path.unlink()
        Session.remove_companions(agent.session.directory, name)
        Session.set_mark(agent.session.directory, name, None)
        return self.m_sessions()

    def m_mark_session(self, name: str, mark: str | None = None) -> dict:
        """Pins ("pinned") or archives ("archived") a session of this workspace, or undoes it (None)."""
        directory = self._require_agent().session.directory
        try:
            validate_name(name)
            if not (directory / f"{name}.json").is_file():
                raise RequestError(f"No session named '{name}'.")
            Session.set_mark(directory, name, mark)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        return self.m_sessions()

    def m_rename_session(self, name: str, new_name: str) -> dict:
        """Renames any session of this workspace, the open one included (like /rename)."""
        agent = self._require_agent()
        new_name = (new_name or "").strip()
        try:
            validate_name(name)
            if name == agent.session.name:
                self._require_idle()
                agent.session.load()  # follows a rename made elsewhere since the last turn
                agent.session.rename(new_name)
                self._session_seen = None
                self.emit("session_changed", session=agent.session.name)
                self._emit_status()
            else:
                if not (agent.session.directory / f"{name}.json").is_file():
                    raise RequestError(f"No session named '{name}'.")
                session = Session.__new__(Session)
                session.name = name
                session.directory = agent.session.directory
                session.path = session.directory / f"{name}.json"
                session.messages, session.usage, session.parent = [], {}, None
                session.load()
                if session.name != name:  # renamed elsewhere a moment ago
                    raise RequestError(f"No session named '{name}'.")
                session.rename(new_name)
        except FileExistsError:
            raise RequestError(f"There's already a session named '{new_name}'.") from None
        except FileNotFoundError:
            raise RequestError(f"Session '{name}' was renamed or deleted elsewhere; reload the list.") from None
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        return self.m_sessions()

    def m_fork(self, argument: str = "") -> dict:
        self._require_idle()
        agent = self._require_agent()
        if not argument.strip():
            argument = self._free_name(f"{agent.session.name}-fork")
        try:
            name, keep = parse_fork_argument(agent.session, argument)
            forked = agent.session.fork(name, keep=keep)
        except (ValueError, FileExistsError) as exc:
            raise RequestError(str(exc)) from exc
        return self._switch_session(forked)

    def m_clone(self, argument: str = "") -> dict:
        self._require_idle()
        agent = self._require_agent()
        if not argument.strip():
            argument = self._free_name(f"{agent.session.name}-copy")
        try:
            cloned = agent.session.clone(parse_clone_argument(argument))
        except (ValueError, FileExistsError) as exc:
            raise RequestError(str(exc)) from exc
        return self._switch_session(cloned)

    def m_rewind(self, back: int, keep_files: bool = False) -> dict:
        """Drops the last `back` messages (archived as an '-abandoned' session, summarized in
        the background), puts back the files those messages changed unless `keep_files`, and
        returns the new history plus "abandoned", "restored" (file paths) and "files" (a
        sentence about the files for the user, or "")."""
        self._require_idle()
        agent = self._require_agent()
        from .checkpoints import rewind_session

        try:
            result = rewind_session(agent.session, int(back), getattr(agent, "checkpoints", None), restore_files=not keep_files)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        agent.invalidate_usage()
        return self._after_rewind(result)

    def m_undo(self, keep_files: bool = False) -> dict:
        """Undoes the last turn: its messages (archived, like /rewind) and, unless
        `keep_files`, the file changes it made. Same result as m_rewind."""
        self._require_idle()
        agent = self._require_agent()
        from .checkpoints import undo_back

        try:
            back = undo_back(agent.session)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        return self.m_rewind(back, keep_files=keep_files)

    def _after_rewind(self, result) -> dict:
        abandoned = result.abandoned
        if abandoned is not None:
            tail = abandoned.messages[len(abandoned.messages) - result.back :]
            threading.Thread(target=self._summarize_abandoned, args=(abandoned, tail), daemon=True).start()
        history = self.m_history()
        history["abandoned"] = abandoned.name if abandoned is not None else None
        history["restored"] = result.restored
        history["files"] = result.describe_files()
        history["files_error"] = result.files_error
        self._emit_status()
        return history

    def _user_index(self, ordinal: int) -> int:
        """Index in the session of the `ordinal`-th user message counting from the end
        (1 = the last one). Counting from the end keeps working after compaction rewrote
        the start of the history."""
        messages = self._require_agent().session.messages
        users = [i for i, m in enumerate(messages) if said_by_user(m)]
        ordinal = int(ordinal)
        if not 1 <= ordinal <= len(users):
            raise RequestError("That message is no longer in this session.")
        return users[-ordinal]

    def _free_name(self, base: str) -> str:
        directory = self._require_agent().session.directory
        base = base[:56]
        if not (directory / f"{base}.json").is_file():
            return base
        n = 2
        while (directory / f"{base}-{n}.json").is_file():
            n += 1
        return f"{base}-{n}"

    def m_edit_from(self, ordinal: int, keep_files: bool = False) -> dict:
        """Rewinds to just before the `ordinal`-th user message from the end, so the client
        can put its text back in the composer to edit and resend. The dropped tail is archived
        like /rewind."""
        agent = self._require_agent()
        index = self._user_index(ordinal)
        text = agent.session.messages[index].content
        result = self.m_rewind(len(agent.session.messages) - index, keep_files=keep_files)
        result["text"] = text
        return result

    def m_fork_from(self, ordinal: int, name: str | None = None) -> dict:
        """A new session branched just before the `ordinal`-th user message from the end,
        so that message can be tried another way; the current session is left as it is."""
        self._require_idle()
        agent = self._require_agent()
        index = self._user_index(ordinal)
        text = agent.session.messages[index].content
        name = name or self._free_name(f"{agent.session.name}-fork")
        try:
            forked = agent.session.fork(name, keep=index)
        except (ValueError, FileExistsError) as exc:
            raise RequestError(str(exc)) from exc
        result = self._switch_session(forked)
        result["text"] = text
        return result

    def _summarize_abandoned(self, abandoned: Session, tail: list) -> None:
        from .compact import summarize_abandoned_branch

        try:
            summary = summarize_abandoned_branch(tail, self.agent.provider)
        except Exception:  # noqa: BLE001 - the rewind already happened; a summary is a bonus
            return
        if summary:
            abandoned.set_abandoned_summary(summary)
            self.emit("abandoned_summary", session=abandoned.name, summary=summary)

    def m_compact(self, focus: str = "") -> dict:
        agent = self._require_agent()
        with self._state_lock:
            if self.busy:
                raise RequestError("Wait for the current reply to finish (or stop it) first.")
            self.busy = True
        job = f"j{next(self._turn_ids)}"
        threading.Thread(target=self._run_compact, args=(job, focus), daemon=True).start()
        return {"job": job}

    def _run_compact(self, job: str, focus: str) -> None:
        from .compact import compact_now

        agent = self.agent
        self.emit("job_start", job=job, kind="compact")
        end: dict[str, Any] = {"job": job, "kind": "compact"}
        try:
            messages = agent.session.messages
            if not messages:
                end["text"] = "Nothing to compact: the conversation is empty."
            else:
                before = agent.context_tokens()
                agent.session.messages = compact_now(messages, agent.provider, focus)
                agent.session.save()
                agent.invalidate_usage()
                after = agent.context_tokens()
                end["text"] = f"Compacted the conversation: context ~{before:,} → ~{after:,} tokens."
                end["history"] = [message_to_wire(m) for m in agent.session.messages]
        except Exception as exc:  # noqa: BLE001
            end["error"] = str(exc)
        self._finish_busy("job_end", end)

    def m_init(self, focus: str = "") -> dict:
        agent = self._require_agent()
        if agent.mode == "plan":
            raise RequestError("/init writes a file, so it isn't available in Plan mode.")
        with self._state_lock:
            if self.busy:
                raise RequestError("Wait for the current reply to finish (or stop it) first.")
            self.busy = True
        job = f"j{next(self._turn_ids)}"
        threading.Thread(target=self._run_init, args=(job, focus), daemon=True).start()
        return {"job": job}

    def _run_init(self, job: str, focus: str) -> None:
        from .init_project import InitError, generate_guide

        self.emit("job_start", job=job, kind="init")
        self._cancel = threading.Event()
        end: dict[str, Any] = {"job": job, "kind": "init"}
        try:
            path = generate_guide(self.agent, focus, on_tool=self._tool_reporter(job), cancel=self._cancel)
            end["text"] = f"Saved {path.name}. It's part of the context from the next message."
        except InitError as exc:
            end["text"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            end["error"] = str(exc)
        self._finish_busy("job_end", end)

    def m_read_dir(self, argument: str = "") -> dict:
        agent = self._require_agent()
        return {"text": read_dir_command(agent.tools.read_roots, argument)}

    def m_mentions(self, fragment: str, refresh: bool = False) -> dict:
        """Workspace paths matching `fragment`, best first, for @-completion."""
        from .attachments import index_workspace, rank_mentions

        agent = self._require_agent()
        read_file = agent.tools.get("read_file")
        if read_file is None:
            return {"matches": []}
        if self._mention_index is None or refresh:
            self._mention_index = index_workspace(read_file.workspace)
        return {"matches": rank_mentions(fragment, self._mention_index, limit=MAX_MENTIONS)}

    def m_panel_page(self, plugin: str, panel: str) -> dict:
        """A plugin panel's page, for the client to show in its sandboxed frame."""
        found = self._panel(plugin, panel)
        try:
            return {"html": found.page()}
        except Exception as exc:  # noqa: BLE001 - the plugin's fault, told to the client
            raise RequestError(f"Panel '{panel}' couldn't be opened: {exc}") from exc

    def m_panel_call(self, plugin: str, panel: str, action: str, args: dict | None = None) -> Callable[[], dict]:
        """Runs one of a panel's actions (on its own thread: a slow one holds up nothing)."""
        found = self._panel(plugin, panel)
        handler = found.actions.get(action) if isinstance(action, str) else None
        if handler is None:
            raise RequestError(f"Panel '{panel}' has no action '{action}'.")
        args = {} if args is None else args
        if not isinstance(args, dict) or len(json.dumps(args, default=str)) > MAX_PANEL_ARGS:
            raise RequestError(f"An action's arguments must be an object of at most {MAX_PANEL_ARGS} bytes.")

        def run() -> dict:
            try:
                result = handler(args)
            except Exception as exc:  # noqa: BLE001 - the plugin's fault, told to the panel
                traceback.print_exc(file=sys.stderr)
                raise RequestError(f"{type(exc).__name__}: {exc}") from exc
            return {"result": _panel_json(result, "returned")}

        return run

    def m_shutdown(self) -> dict:
        self._closed.set()
        return {}

    METHODS: dict[str, Callable[..., Any]] = {
        "info": m_info,
        "ping": m_ping,
        "setup.get": m_setup_get,
        "setup.save": m_setup_save,
        "history": m_history,
        "send": m_send,
        "command": m_command,
        "cancel": m_cancel,
        "approve": m_approve,
        "set_mode": m_set_mode,
        "models": m_models,
        "restore_choice": m_restore_choice,
        "set_model": m_set_model,
        "set_effort": m_set_effort,
        "builtin": m_builtin,
        "export": m_export,
        "permissions": m_permissions,
        "permissions.add": m_permissions_add,
        "permissions.remove": m_permissions_remove,
        "permissions.trust": m_permissions_trust,
        "profiles": m_profiles,
        "profile.test": m_profile_test,
        "profile.save": m_profile_save,
        "profile.remove": m_profile_remove,
        "profile.use": m_profile_use,
        "duo.set": m_duo_set,
        "models.setup": m_models_setup,
        "models.role": m_models_role,
        "models.way": m_models_way,
        "models.connection.add": m_models_connection_add,
        "models.connection.remove": m_models_connection_remove,
        "models.connection.edit": m_models_connection_edit,
        "models.flow.save": m_models_flow_save,
        "models.flow.remove": m_models_flow_remove,
        "models.context": m_models_context,
        "models.context.set": m_models_context_set,
        "models.catalog": m_models_catalog,
        "models.catalog.logos": m_models_catalog_logos,
        "models.ollama.cloud": m_models_ollama_cloud,
        "models.ollama.library": m_models_ollama_library,
        "models.ollama.tags": m_models_ollama_tags,
        "models.ollama.pull": m_models_ollama_pull,
        "models.ollama.pulls": m_models_ollama_pulls,
        "models.ollama.cancel": m_models_ollama_cancel,
        "models.ollama.signed_in": m_models_ollama_signed_in,
        "sessions": m_sessions,
        "search": m_search,
        "open_session": m_open_session,
        "new_session": m_new_session,
        "delete_session": m_delete_session,
        "rename_session": m_rename_session,
        "mark_session": m_mark_session,
        "fork": m_fork,
        "clone": m_clone,
        "rewind": m_rewind,
        "undo": m_undo,
        "edit_from": m_edit_from,
        "fork_from": m_fork_from,
        "compact": m_compact,
        "init": m_init,
        "read_dir": m_read_dir,
        "mentions": m_mentions,
        "shutdown": m_shutdown,
        "panel_page": m_panel_page,
        "panel_call": m_panel_call,
    }

    # -- turns ----------------------------------------------------------------------------

    def _tool_reporter(self, turn: str):
        calls = itertools.count(1)
        current: list[str] = []

        def on_tool(name: str, arguments: dict, output: str | None) -> None:
            if output is None:
                call_id = f"{turn}.{next(calls)}"
                current[:] = [call_id]
                self.emit(
                    "tool_start", turn=turn, call=call_id, name=name, arguments=arguments, label=describe_call(name, arguments)
                )
            else:
                call_id = current[0] if current else f"{turn}.?"
                failed = output.startswith("Error")
                self.emit("tool_end", turn=turn, call=call_id, name=name, output=output, error=failed)
                self._emit_status()

        return on_tool

    def _start_turn(
        self,
        turn_id: str,
        text: str,
        mode: str,
        display: str | None = None,
        untrusted: bool = False,
        unattended: bool = False,
    ) -> None:
        self._cancel = threading.Event()
        self._untrusted_turn = untrusted
        shown, names = split_attached_files(display or text)
        self.emit("turn_start", turn=turn_id, text=shown, files=names, mode=mode)
        self._emit_status()
        threading.Thread(target=self._run_turn, args=(turn_id, text, mode, self._cancel, untrusted, unattended), daemon=True).start()

    def _run_turn(
        self,
        turn_id: str,
        text: str,
        mode: str,
        cancel: threading.Event,
        untrusted: bool = False,
        unattended: bool = False,
    ) -> None:
        agent = self.agent
        # Nobody can press Stop on a scheduled task or a webhook: a smaller guard against a
        # model looping on a paid API all night. Momentum keeps its own limits (steps, cost).
        steps = agent.max_tool_iterations
        if unattended:
            agent.max_tool_iterations = min(steps, UNATTENDED_MAX_STEPS)
            agent.unattended = True
        chosen = getattr(self, "_effort", None)  # (effort,) once the client picked one
        if chosen is not None:  # providers swapped in since (/provider, the duo) get it too
            for provider in self._effort_providers(agent):
                provider.set_effort(chosen[0])
        end: dict[str, Any] = {"turn": turn_id}
        notices: list[str] = []
        agent.on_notice = lambda text: self.emit("notice", text=text)
        name = agent.session.name
        try:
            answer = agent.step(
                text,
                on_delta=lambda chunk: self.emit("delta", turn=turn_id, text=chunk),
                on_reasoning=lambda chunk: self.emit("reasoning", turn=turn_id, text=chunk),
                on_tool=self._tool_reporter(turn_id),
                cancel=cancel,
                mode=mode,
                untrusted=untrusted,
            )
            end.update(text=answer, cancelled=cancel.is_set())
            notices = agent.pop_notices()
            changed = _last_turn_files(agent)
            if changed:
                end["changed"] = changed  # for the Download buttons under the answer
        except Exception as exc:  # noqa: BLE001 - the client shows it on the turn
            traceback.print_exc(file=sys.stderr)
            end["error"] = _describe_error(exc)
        finally:
            agent.on_notice = None
            if unattended:
                agent.max_tool_iterations = steps
                agent.unattended = False
        if agent.session.name != name:  # renamed by another front end during the turn
            self.emit("session_changed", session=agent.session.name)
        # Deleted by another front end during the turn: its save was skipped (see Session.save).
        deleted = getattr(agent.session, "_deleted", False)
        self._finish_busy("turn_end", end, notices)
        if deleted:
            self.emit(
                "session_updated",
                session=agent.session.name,
                notice=f"Session '{agent.session.name}' was deleted in another window, so that answer "
                "wasn't saved. Your next message starts a new conversation.",
            )

    def _finish_busy(self, event: str, data: dict, notices: list[str] | None = None) -> None:
        """Marks the server idle (or claims the next queued turn) *before* announcing the end,
        so a client reacting to the end event never finds the server still busy."""
        with self._state_lock:
            self._session_seen = None  # what this turn wrote is ours: take the reference again
            next_turn = self.queue.pop(0) if self.queue else None
            if next_turn is None:
                self.busy = False
                self._cancel = None
                self._untrusted_turn = False
        self.emit(event, **data)
        for notice in notices or []:
            self.emit("notice", text=notice)
        if next_turn is not None and not self._closed.is_set():
            turn_id, text, mode, untrusted, unattended = next_turn
            self._start_turn(turn_id, text, mode, untrusted=untrusted, unattended=unattended)
        else:
            self._emit_status()


def _describe_error(exc: Exception) -> str:
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return f"{exc.response.status_code} from the provider API: {exc.response.text[:500]}"
    if isinstance(exc, httpx.HTTPError):
        return f"Network request to the provider API failed: {exc}"
    return str(exc) or exc.__class__.__name__


def _protocol_streams() -> tuple[TextIO, TextIO]:
    """Takes the real stdin/stdout for the protocol and leaves fds 0/1 pointing elsewhere."""
    in_fd = os.dup(0)
    out_fd = os.dup(1)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115 - lives for the process
    reader = open(in_fd, encoding="utf-8", errors="replace", newline="\n")  # noqa: SIM115
    writer = open(out_fd, "w", encoding="utf-8", newline="\n", buffering=1)  # noqa: SIM115
    return reader, writer


def serve(args: argparse.Namespace) -> int:
    reader, writer = _protocol_streams()
    server = Server(args, writer)
    server.run(reader)
    return 0


"""A client of the `quark web` running on this computer (see docs/remote-api.md).

Other front ends use it to follow the same agent as the browser pages instead of running a second
one on the same conversation: when a conversation is open in a core of `quark web`, `quark
telegram` attaches to that core, sends its requests there and gets its events from there, so two
agents never write the same session file.

Signs in with the computer's own access token (~/.quark/web-token), only at 127.0.0.1.

Standard library only.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError

from .tools.base import _take_denial

API_NEEDED = 2


class WebError(RuntimeError):
    """A request the core refused, or `quark web` gone."""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class WebClient:
    """Talks to `quark web` at 127.0.0.1:`port` as one client (one conversation)."""

    def __init__(self, port: int = 8765, token: str | None = None, timeout: float = 5.0):
        self.base = f"http://127.0.0.1:{port}"
        if token is None:
            from .webui import read_token  # not at import: webui pulls in the whole web server

            token = read_token()
        self.token = token
        self.timeout = timeout
        self.client = f"cli-{uuid.uuid4().hex[:12]}"

    def _call(self, method: str, path: str, body: Any = None, timeout: float | None = None) -> Any:
        if not self.token:
            raise WebError("No access token for `quark web`.")
        from urllib.request import Request, urlopen  # not at import: the TUI loads this module at start

        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
        request = Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=timeout or self.timeout) as res:
                raw = res.read()
        except HTTPError as exc:
            raise WebError(exc.read().decode("utf-8", "replace") or str(exc), code=str(exc.code)) from None
        except (URLError, OSError, ValueError) as exc:
            raise WebError(f"`quark web` isn't answering ({exc}).") from None
        return json.loads(raw) if raw else None

    # -- what's running

    def running(self) -> bool:
        """A `quark web` that speaks this API is up, and takes our token."""
        try:
            state = self._call("GET", "/api/state", timeout=2)
        except WebError:
            return False
        return isinstance(state, dict) and int(state.get("api") or 0) >= API_NEEDED

    def cores(self) -> list[dict]:
        """The running cores (GET /api/cores), or [] if `quark web` isn't there."""
        try:
            found = self._call("GET", "/api/cores", timeout=2)
        except WebError:
            return []
        cores = found.get("cores") if isinstance(found, dict) else None
        return [c for c in cores or [] if isinstance(c, dict)]

    def owner(self, workspace: str | Path, session: str) -> str | None:
        """The id of the core that has this conversation open, or None."""
        cores = self.cores()
        wanted = str(Path(workspace).expanduser().resolve())
        for core in cores:
            if core.get("running") and core.get("session") == session and core.get("workspace") == wanted:
                return core.get("core")
        return None


class Follower:
    """Follows one core of `quark web`: its events go to `on_event(event, data)` (from a thread
    of its own), and `request` sends it a request and waits for the reply. `on_gone` is called
    once if the core stops or `quark web` goes away."""

    def __init__(
        self,
        web: WebClient,
        core_id: str,
        on_event: Callable[[str, dict], None],
        on_gone: Callable[[], None] | None = None,
    ):
        self.web = web
        self.core_id = core_id
        self.on_event = on_event
        self.on_gone = on_gone
        self.session: str | None = None
        self.busy = False
        self._ids = iter(range(1, 1 << 62))
        self._replies: dict[int, tuple[threading.Event, list]] = {}
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._gone_told = False
        self._since: int | None = None

    def start(self) -> "Follower":
        attached = self.web._call("POST", f"/api/attach?client={self.web.client}", {"core": self.core_id})
        self.session = attached.get("session")
        self.busy = bool(attached.get("busy"))
        # Only what happens from now on: what's already in the conversation is in the session.
        self._since = None
        self._ready = threading.Event()
        threading.Thread(target=self._stream, daemon=True).start()
        self._ready.wait(5)
        return self

    @property
    def alive(self) -> bool:
        return not self._closed.is_set()

    def _gone(self) -> None:
        self._closed.set()
        with self._lock:
            waiting = list(self._replies.values())
            self._replies.clear()
        for done, box in waiting:
            box.append({"error": {"message": "The conversation's core stopped."}})
            done.set()
        if not self._gone_told and self.on_gone is not None:
            self._gone_told = True
            self.on_gone()

    def _stream(self) -> None:
        from urllib.request import Request, urlopen

        from .webui import HEARTBEAT  # not at import: webui pulls in the whole web server

        reconnects = 0
        while not self._closed.is_set():
            path = f"/api/events?client={self.web.client}"
            headers = {"Authorization": f"Bearer {self.web.token}"}
            if self._since is not None:
                headers["Last-Event-ID"] = str(self._since)
            request = Request(self.web.base + path, headers=headers)
            try:
                with urlopen(request, timeout=HEARTBEAT * 3) as res:
                    self._ready.set()
                    reconnects = 0
                    kind = None
                    for raw in res:
                        if self._closed.is_set():
                            return
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("id: "):
                            try:
                                self._since = int(line[4:])
                            except ValueError:
                                pass
                        elif line.startswith("event: "):
                            kind = line[7:]
                        elif line.startswith("data: "):
                            if kind == "exit":
                                self._gone()
                                return
                            self._line(line[6:])
            except HTTPError as exc:
                if exc.code in (401, 404, 410):  # revoked, or the core is gone
                    self._ready.set()
                    self._gone()
                    return
            except (URLError, OSError, ValueError):
                pass
            if self._closed.is_set():
                return
            reconnects += 1
            if reconnects > 5:  # `quark web` stopped
                self._ready.set()
                self._gone()
                return
            self._closed.wait(min(0.2 * 2**reconnects, 3))

    def _line(self, data: str) -> None:
        try:
            message = json.loads(data)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        if "id" in message and "event" not in message:
            with self._lock:
                waiter = self._replies.pop(message["id"], None) if isinstance(message["id"], int) else None
            if waiter is not None:
                waiter[1].append(message)
                waiter[0].set()
            return
        event, payload = message.get("event"), message.get("data") or {}
        if not isinstance(event, str):
            return
        if event in ("turn_start", "job_start"):
            self.busy = True
        elif event in ("turn_end", "job_end"):
            self.busy = False
        if event in ("ready", "status", "session_changed") and isinstance(payload.get("session"), str):
            self.session = payload["session"]
        self.on_event(event, payload)

    def request(self, method: str, /, timeout: float = 60.0, **params: Any) -> Any:
        """Sends a request to the core and returns its result (WebError with its message and
        code if it failed)."""
        if self._closed.is_set():
            raise WebError("The conversation's core stopped.")
        request_id = next(self._ids)
        done, box = threading.Event(), []
        with self._lock:
            self._replies[request_id] = (done, box)
        line = json.dumps({"id": request_id, "method": method, "params": params}).encode("utf-8")
        try:
            self.web._call("POST", f"/api/send?client={self.web.client}", line)
        except WebError:
            with self._lock:
                self._replies.pop(request_id, None)
            raise
        if not done.wait(timeout):
            with self._lock:
                self._replies.pop(request_id, None)
            raise WebError(f"No answer to {method} in {timeout:g} s.")
        reply = box[0]
        if "error" in reply:
            error = reply["error"] or {}
            raise WebError(str(error.get("message") or "error"), code=error.get("code"))
        return reply.get("result")

    def close(self) -> None:
        """Lets go of the core (it goes on if it's working or another screen follows it)."""
        if self._closed.is_set():
            return
        self._gone_told = True  # leaving on purpose isn't the core going away
        self._closed.set()
        try:
            self.web._call("POST", f"/api/stop?client={self.web.client}", b"", timeout=3)
        except WebError:
            pass


# -- one turn in the core of quark web (the terminal UI) ------------------------------------


def web_port() -> int:
    """Where `quark web` listens here: "web_local" in ~/.quark/config.json, or 8765."""
    from urllib.parse import urlsplit

    from . import config

    saved = config.load_saved_config()
    local = saved.get("web_local") if isinstance(saved, dict) else None
    try:
        return urlsplit(str(local)).port or 8765 if local else 8765
    except ValueError:
        return 8765


def owner_of(agent: Any, port: int | None = None) -> tuple[WebClient, str] | None:
    """The core of `quark web` that has this agent's conversation open, or None (no `quark web`
    running, or it doesn't have it). Off with "web_follow": false in ~/.quark/config.json."""
    from . import config

    saved = config.load_saved_config()
    if isinstance(saved, dict) and saved.get("web_follow") is False:
        return None
    read_file = agent.tools.get("read_file") if getattr(agent, "tools", None) else None
    workspace = getattr(read_file, "workspace", None)
    session = getattr(getattr(agent, "session", None), "name", None)
    if workspace is None or not isinstance(session, str) or getattr(agent.session, "path", None) is None:
        return None
    web = WebClient(port or web_port())
    if not web.token:
        return None
    core = web.owner(workspace, session)
    return (web, core) if core else None


_offer = threading.local()


def offered_rule() -> str | None:
    """While run_turn asks a front end's confirm: the permission rule the web agent offered with
    the request (the tool runs there, so the front end can't work it out itself)."""
    return getattr(_offer, "rule", None)


def run_turn(
    web: WebClient,
    core_id: str,
    text: str,
    mode: str | None = None,
    on_delta: Callable[[str], None] | None = None,
    on_reasoning: Callable[[str], None] | None = None,
    on_tool: Callable[[str, dict, str | None], None] | None = None,
    confirm: Callable[[str, str], bool] | None = None,
    cancel: threading.Event | None = None,
    on_notice: Callable[[str], None] | None = None,
) -> str:
    """Asks `text` in that core as one more screen of it, with the same callbacks as
    `Agent.step`, and returns the answer. Permissions of this turn are asked through `confirm`
    (and answered there); another screen may answer them first. Raises WebError if the turn
    failed or the core went away."""
    import queue

    events: queue.Queue = queue.Queue()
    follower = Follower(web, core_id, lambda event, data: events.put((event, data)), lambda: events.put(("gone", {})))
    follower.start()
    try:
        params: dict[str, Any] = {"text": text}
        if mode:
            params["mode"] = mode
        result = follower.request("send", **params)
        turn = (result or {}).get("turn")
        mine = False
        asked: set[str] = set()
        calls: dict[Any, dict] = {}
        cancelled = False
        while True:
            if cancel is not None and cancel.is_set() and not cancelled:
                cancelled = True
                try:
                    follower.request("cancel", timeout=10)
                except WebError:
                    pass
            try:
                event, data = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if event == "gone":
                raise WebError("The conversation's agent in quark web stopped before answering.")
            this = data.get("turn")
            if event == "turn_start":
                mine = this == turn
                continue
            if not mine and this != turn:
                continue  # another screen's turn (ours waits in the queue behind it)
            if event == "delta" and on_delta:
                on_delta(data.get("text", ""))
            elif event == "reasoning" and on_reasoning:
                on_reasoning(data.get("text", ""))
            elif event == "tool_start" and on_tool:
                calls[data.get("call")] = data.get("arguments") or {}
                on_tool(data.get("name", "tool"), calls[data.get("call")], None)
            elif event == "tool_end" and on_tool:
                on_tool(data.get("name", "tool"), calls.pop(data.get("call"), {}), data.get("output") or "")
            elif event == "notice" and on_notice:
                on_notice(data.get("text", ""))
            elif event == "approval_request" and mine and data.get("id") not in asked:
                asked.add(data.get("id"))
                _offer.rule = data.get("rule")  # for the front end: "Always in this project"
                try:
                    approved = confirm(data.get("question", "?"), data.get("detail", "")) if confirm else False
                finally:
                    _offer.rule = None
                note = _take_denial()  # "tell it what to do": the front end left it on this thread
                answer: dict[str, Any] = {"id": data.get("id"), "approved": approved}
                if note and not approved:
                    answer["note"] = note
                try:
                    follower.request("approve", timeout=10, **answer)
                except WebError:
                    pass  # answered meanwhile on another screen
            elif event == "turn_end" and this == turn:
                if data.get("error"):
                    raise WebError(str(data["error"]))
                return str(data.get("text") or "")
    finally:
        follower.close()

from __future__ import annotations

import random
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable, TypeVar

from ..lazy import lazy_import
from ..message import Message, ToolCall
from ..tools.base import ToolSpec

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

OnDelta = Callable[[str], None]
T = TypeVar("T")

# Statuses worth retrying (rate limits, timeouts, overload, server errors), and how often.
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
MAX_ATTEMPTS = 4
MAX_RETRY_DELAY = 30.0
# Seconds to wait for a server to accept the connection; the short one when another model is
# ready to take over (see Provider.fail_fast).
CONNECT_TIMEOUT = 30.0
FAIL_FAST_CONNECT_TIMEOUT = 5.0
PROBE_CONNECT_TIMEOUT = 1.0  # forced onto a server that failed a moment ago: just check it is back
# With another model ready to take over, a server that accepted the connection but says nothing
# for this long (a hung local server; a model that loads slower than this loses to the expert).
FAIL_FAST_READ_TIMEOUT = 120.0
# A model in the cloud that sends nothing for this long has hung (a local one may still be reading
# a long prompt): the request is dropped and sent once more (Rubén's choice, 2026-12-29).
STALL_TIMEOUT = 300.0
STALL_ERROR = "the model sent nothing for {minutes:g} minutes; Quark stopped waiting"


EFFORT_LEVELS = (None, "low", "medium", "high")


class ProviderError(RuntimeError):
    """A request that failed in a way the user should see, e.g. an error event mid-stream."""


class RetryableError(ProviderError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def check_status(response: httpx.Response) -> None:
    """Raises RetryableError for transient statuses, httpx.HTTPStatusError for the rest."""
    if not response.is_error:
        return
    response.read()  # surface the error body (e.g. JSON message) to callers
    if response.status_code in RETRY_STATUSES:
        retry_after = None
        try:
            retry_after = float(response.headers.get("retry-after", ""))
        except ValueError:
            pass
        raise RetryableError(f"HTTP {response.status_code}: {response.text[:300]}", retry_after)
    response.raise_for_status()


@dataclass
class CompletionResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"
    # Tokens the API reported for this request: {"input": ..., "output": ...}, or None.
    usage: dict[str, int] | None = None


class Provider(ABC):
    name: str = ""
    supports_effort: bool = False  # see set_effort()

    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model
        self.timeout: float = 3600
        # None leaves the provider's default; Anthropic needs a value and uses DEFAULT_MAX_TOKENS.
        self.max_tokens: int | None = None
        self._client: httpx.Client | None = None
        self._client_timeout: tuple[float, float] | None = None
        # Give up on a server that can't be reached after one short attempt instead of several
        # long ones. Only reaching it: a slow reply (a local model loading) still gets `timeout`.
        self.fail_fast = False
        self.probe = False  # with fail_fast: a shorter wait still, for a server known to be down
        # None when the user set their own request timeout: then it's theirs alone.
        self.stall_timeout: float | None = STALL_TIMEOUT
        self._emitted = False
        self.supports_images = True
        # Whether the model hears audio (MCP tool results); only OpenAI-compatible servers
        # take it (`input_audio`), so it stays off elsewhere.
        self.supports_audio = False
        # Reasoning effort ("low", "medium", "high"), sent only when set and only by providers
        # that know a field for it (supports_effort). A server that rejects the field gets the
        # request again without it, and effort_rejected stays True until effort changes.
        self.effort: str | None = None
        self.effort_rejected = False
        # Set by the agent for the duration of a request to show the model's reasoning.
        self.on_reasoning: OnDelta | None = None

    def in_the_cloud(self) -> bool:
        """Whether the model runs on someone else's servers: a remote address, or a cloud model
        that a local Ollama passes on (`glm-5.3-flash:cloud`). A model on this computer or the
        local network may take minutes before its first token."""
        import ipaddress
        from urllib.parse import urlsplit

        model = (self.model or "").lower()
        if model.endswith((":cloud", "-cloud")):
            return True
        url = getattr(self, "base_url", "") or ""
        host = (urlsplit(url).hostname or "") if url else ""
        if not host:
            return True  # the provider's own endpoint
        if host == "localhost" or host.endswith((".local", ".lan", ".internal", ".ts.net")):
            return False
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return True
        return not (address.is_private or address.is_loopback or address.is_link_local)

    def _stall_limit(self) -> float | None:
        if self.stall_timeout and self.in_the_cloud() and self.stall_timeout < self.timeout:
            return self.stall_timeout
        return None

    def http(self) -> httpx.Client:
        """One connection pool per provider, so each request doesn't pay a new TLS handshake."""
        stall = self._stall_limit()
        wanted = (
            min(self.timeout, FAIL_FAST_READ_TIMEOUT) if self.fail_fast else (stall or self.timeout),
            (PROBE_CONNECT_TIMEOUT if self.probe else FAIL_FAST_CONNECT_TIMEOUT) if self.fail_fast else CONNECT_TIMEOUT,
        )
        if self._client is None or self._client_timeout != wanted:
            if self._client is not None:
                self._client.close()
            self._client = httpx.Client(timeout=httpx.Timeout(wanted[0], connect=wanted[1]))
            self._client_timeout = wanted
        return self._client

    def with_retries(self, attempt: Callable[[], T]) -> T:
        """Runs `attempt`, retrying transient failures with backoff, but only while nothing
        has been streamed to the user yet (a retry would repeat text they already saw)."""
        from ..tools.cancel import is_cancelled

        stalls = 0
        for number in range(MAX_ATTEMPTS):
            self._emitted = False
            try:
                return attempt()
            except (RetryableError, httpx.TransportError) as exc:
                stall = self._stall_limit() if not self.fail_fast else None
                if stall and isinstance(exc, httpx.ReadTimeout):
                    # A hung cloud model: sent once more, then given up on, and said plainly.
                    stalls += 1
                    if stalls > 1 or self._emitted:
                        raise ProviderError(STALL_ERROR.format(minutes=stall / 60)) from exc
                unreachable = self.fail_fast and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout))
                if self._emitted or unreachable or number == MAX_ATTEMPTS - 1 or is_cancelled():
                    if isinstance(exc, ProviderError):
                        raise
                    raise ProviderError(f"connection error: {exc}") from exc
                retry_after = getattr(exc, "retry_after", None)
                delay = retry_after if retry_after is not None else 2**number + random.uniform(0, 1)
                waiter = threading.Event()
                end = min(delay, MAX_RETRY_DELAY)
                waited = 0.0
                while waited < end and not is_cancelled():
                    waiter.wait(0.1)
                    waited += 0.1
        raise AssertionError("unreachable")

    def set_effort(self, effort: str | None) -> None:
        effort = (effort or "").strip().lower() or None
        if effort not in EFFORT_LEVELS:
            raise ValueError(f"Unknown effort {effort!r}: use {', '.join(e for e in EFFORT_LEVELS if e)} or auto.")
        if effort != self.effort:
            self.effort, self.effort_rejected = effort, False

    def with_effort(self, attempt: Callable[[bool], T]) -> T:
        """Runs `attempt(send_effort)`; if the server refuses the request with effort set
        (400/422, e.g. an OpenAI-compatible server that doesn't know `reasoning_effort`),
        runs it again without and remembers that."""
        if not (self.supports_effort and self.effort) or self.effort_rejected:
            return attempt(False)
        try:
            return attempt(True)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (400, 422) or self._emitted:
                raise
            self.effort_rejected = True
            return attempt(False)

    def server_context_window(self) -> int | None:
        """The context the server actually runs the model with, when it can say (Ollama)."""
        return None

    def emit(self, callback: OnDelta | None, text: str) -> None:
        from ..tools.cancel import Cancelled, is_cancelled

        if is_cancelled():
            # A stopped turn's request may still be streaming (see Agent._complete): its words
            # mustn't reach the callbacks, which may by now belong to the next turn.
            raise Cancelled
        if callback and text:
            self._emitted = True
            callback(text)

    def list_models(self) -> list[dict]:
        """Models the API offers: dicts with "id" and, when known, "context_window" and "images"."""
        raise NotImplementedError

    @abstractmethod
    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        """Stream a completion, calling on_delta(text) for each text chunk as it arrives."""

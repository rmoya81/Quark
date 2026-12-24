"""The "chatgpt" provider: requests paid with the user's ChatGPT plan, after `quark login
chatgpt` (see quark/chatgpt_auth.py). It speaks OpenAI's public Responses API
(POST /v1/responses) with the OAuth access token as the bearer, within the limits OpenAI
documents for this route (developers.openai.com/siwc/token-sharing-open-source):
`store: false` and `stream: true` on every request, the system prompt as `instructions`,
the whole history in `input` (no previous_response_id), function tools only, and none of
max_output_tokens / temperature / top_p / metadata / user."""

from __future__ import annotations

import json

from .. import chatgpt_auth
from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from ..lazy import lazy_import
from .base import CompletionResult, OnDelta, Provider, ProviderError, RetryableError

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

USAGE_URL = chatgpt_auth.USAGE_URL

# Structured errors the docs give a recovery for (errors-and-recovery page).
_ERROR_ADVICE = {
    "subscription_sharing_usage_limit_exceeded": (
        "You've reached the usage limit of your ChatGPT plan (or the limit you set for Quark). "
        f"Manage usage: {USAGE_URL}"
    ),
    "subscription_sharing_user_not_eligible": (
        "Your ChatGPT plan or workspace doesn't allow using it in other apps. "
        "Use an API key instead (--provider openai)."
    ),
    "subscription_sharing_unsupported_capability": "OpenAI doesn't accept this request with a ChatGPT plan",
    "subscription_sharing_route_not_supported": "OpenAI doesn't accept this kind of request with a ChatGPT plan.",
    "subscription_sharing_invalid_user": "OpenAI couldn't validate your ChatGPT sign-in: run `quark login chatgpt` again.",
    "chatpass_v2_scope_not_authorized": "This ChatGPT sign-in isn't allowed to do that: run `quark login chatgpt` again.",
    "chatpass_v2_invalid_authorization_context": "This ChatGPT sign-in isn't allowed to do that: run `quark login chatgpt` again.",
}
# Worth trying again in a moment.
_TEMPORARY_CODES = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"}


def _to_input(messages: list[Message]) -> list[dict]:
    """Quark's history as Responses input items. Explicit system items are refused on this
    route, so system text goes in `instructions` (see complete())."""
    items: list[dict] = []
    pending_media: list[dict] = []
    pending_names: list[str] = []

    def flush_media() -> None:
        # A function_call_output only takes text: images a tool returned (MCP) follow the
        # run of tool results as one user message, as the Chat Completions provider does.
        if pending_media:
            names = ", ".join(dict.fromkeys(pending_names))
            items.append(
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"[Images returned by {names}]"}, *pending_media],
                }
            )
            pending_media.clear()
            pending_names.clear()

    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role != "tool":
            flush_media()
        if msg.role == "user":
            if msg.images:
                content: list[dict] = [{"type": "input_text", "text": msg.content}]
                content += [
                    {"type": "input_image", "image_url": f"data:{i['media_type']};base64,{i['data']}"}
                    for i in msg.images
                ]
                items.append({"role": "user", "content": content})
            else:
                items.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            if msg.content:
                items.append({"role": "assistant", "content": msg.content})
            for tc in msg.tool_calls:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tc.id,
                        "name": tc.name,
                        "arguments": tc.invalid_arguments if tc.invalid_arguments is not None else json.dumps(tc.arguments),
                    }
                )
        elif msg.role == "tool":
            items.append({"type": "function_call_output", "call_id": msg.tool_call_id, "output": msg.content})
            for image in msg.images:
                pending_media.append(
                    {"type": "input_image", "image_url": f"data:{image['media_type']};base64,{image['data']}"}
                )
                pending_names.append(msg.name or "a tool")
    flush_media()
    return items


def _error_from_body(status: int, body: object) -> tuple[str | None, str]:
    """(code, message) from either the API's {"error": {...}} or a {"detail": "..."} body."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return error.get("code"), str(error.get("message") or error.get("code") or "")
        if isinstance(body.get("detail"), str):
            return None, body["detail"]
    return None, f"HTTP {status}"


def _explain(code: str | None, message: str, param: str | None = None) -> str:
    advice = _ERROR_ADVICE.get(code or "")
    if code == "subscription_sharing_unsupported_capability":
        return f"{advice}{f' ({param})' if param else ''}: {message}"
    if advice:
        return advice
    return message


class ChatGPTPlanProvider(Provider):
    name = "chatgpt"
    supports_effort = True  # sent as reasoning.effort; dropped if a model refuses it

    def __init__(self, model: str, store: chatgpt_auth.CredentialStore | None = None, base_url: str | None = None):
        super().__init__(api_key="", model=model)
        self.store = store or chatgpt_auth.CredentialStore()
        self.base_url = (base_url or chatgpt_auth.api_base()).rstrip("/")
        self.supports_audio = False
        # The one-time "You're using your ChatGPT plan" notice, for the interface to show.
        self.notice: str | None = None

    # -- models ------------------------------------------------------------------------

    def list_models(self) -> list[dict]:
        token = chatgpt_auth.access_token(self.store)
        response = self.http().get(f"{self.base_url}/models", headers={"Authorization": f"Bearer {token}"})
        if response.status_code == 401:
            token = chatgpt_auth.access_token(self.store, force=True)
            response = self.http().get(f"{self.base_url}/models", headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        data = response.json()
        models = []
        for item in data.get("models") or []:
            if item.get("visibility", "list") != "list" or not item.get("slug"):
                continue
            entry: dict = {"id": item["slug"]}
            if item.get("display_name"):
                entry["name"] = item["display_name"]
            window = item.get("context_window")
            if isinstance(window, int) and window > 0:
                entry["context_window"] = window
            models.append(entry)
        if not models:  # the plain API shape, just in case
            models = [{"id": item["id"]} for item in data.get("data") or [] if item.get("id")]
        return models  # in the server's order, as the docs ask

    def _ensure_model(self) -> None:
        if self.model:
            return
        models = self.list_models()
        if not models:
            raise ProviderError("Your ChatGPT plan offers no model Quark can use right now.")
        self.model = models[0]["id"]

    # -- requests ----------------------------------------------------------------------

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        try:
            self._ensure_model()
        except chatgpt_auth.ChatGPTAuthError as exc:
            raise ProviderError(str(exc)) from None
        if self.notice is None:
            self.notice = chatgpt_auth.first_use_notice(self.store) or ""
        payload: dict = {
            "model": self.model,
            "instructions": system,
            "input": _to_input(messages),
            "store": False,
            "stream": True,
        }
        if tools:
            payload["tools"] = [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
                for t in tools
            ]

        def attempt(send_effort: bool) -> CompletionResult:
            body = {**payload, "reasoning": {"effort": self.effort}} if send_effort else payload
            return self.with_retries(lambda: self._send(body, on_delta))

        return self.with_effort(attempt)

    def _send(self, payload: dict, on_delta: OnDelta | None) -> CompletionResult:
        try:
            token = chatgpt_auth.access_token(self.store)
        except chatgpt_auth.ChatGPTAuthError as exc:
            raise ProviderError(str(exc)) from None
        try:
            return self._stream(payload, token, on_delta)
        except _Unauthorized:
            try:
                token = chatgpt_auth.access_token(self.store, force=True)
            except chatgpt_auth.ChatGPTAuthError as exc:
                raise ProviderError(str(exc)) from None
            try:
                return self._stream(payload, token, on_delta)
            except _Unauthorized as exc:
                raise ProviderError(
                    f"OpenAI didn't accept your ChatGPT sign-in ({exc}). Run `quark login chatgpt` again."
                ) from None

    def _stream(self, payload: dict, token: str, on_delta: OnDelta | None) -> CompletionResult:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "text/event-stream"}
        text_parts: list[str] = []
        calls: dict[str, dict] = {}  # item id -> {"call_id", "name", "arguments"}
        order: list[str] = []
        usage = None
        completed = False

        with self.http().stream("POST", f"{self.base_url}/responses", headers=headers, json=payload) as response:
            if response.is_error:
                response.read()
                try:
                    body = response.json()
                except ValueError:
                    body = None
                code, message = _error_from_body(response.status_code, body)
                param = body.get("error", {}).get("param") if isinstance(body, dict) and isinstance(body.get("error"), dict) else None
                request_id = response.headers.get("x-request-id")
                suffix = f" (request {request_id})" if request_id else ""
                if response.status_code == 401 and code not in _ERROR_ADVICE:
                    raise _Unauthorized(message)
                if code in _TEMPORARY_CODES or (response.status_code in (500, 502, 503, 504) and code not in _ERROR_ADVICE):
                    raise RetryableError(f"HTTP {response.status_code}: {message}{suffix}")
                if code in _ERROR_ADVICE:
                    raise ProviderError(_explain(code, message, param) + suffix)
                if response.status_code in (400, 422):
                    # with_effort() retries without reasoning.effort on these.
                    raise httpx.HTTPStatusError(f"HTTP {response.status_code}: {message}", request=response.request, response=response)
                raise ProviderError(f"OpenAI refused the request (HTTP {response.status_code}): {message}{suffix}")

            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                chunk = line[len("data:"):].strip()
                if not chunk or chunk == "[DONE]":
                    continue
                try:
                    event = json.loads(chunk)
                except ValueError:
                    continue
                kind = event.get("type", "")
                if kind == "response.output_text.delta":
                    delta = event.get("delta") or ""
                    if delta:
                        text_parts.append(delta)
                        self.emit(on_delta, delta)
                elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                    self.emit(self.on_reasoning, event.get("delta") or "")
                elif kind == "response.output_item.added":
                    item = event.get("item") or {}
                    if item.get("type") == "function_call":
                        key = item.get("id") or item.get("call_id") or str(len(order))
                        calls[key] = {"call_id": item.get("call_id"), "name": item.get("name"), "arguments": item.get("arguments") or ""}
                        order.append(key)
                elif kind == "response.function_call_arguments.delta":
                    key = event.get("item_id")
                    if key in calls:
                        calls[key]["arguments"] += event.get("delta") or ""
                elif kind == "response.output_item.done":
                    item = event.get("item") or {}
                    if item.get("type") == "function_call":
                        key = item.get("id") or item.get("call_id") or str(len(order))
                        if key not in calls:
                            order.append(key)
                        # The finished item is authoritative over the deltas.
                        calls[key] = {
                            "call_id": item.get("call_id") or calls.get(key, {}).get("call_id"),
                            "name": item.get("name") or calls.get(key, {}).get("name"),
                            "arguments": item.get("arguments") if item.get("arguments") is not None else calls.get(key, {}).get("arguments", ""),
                        }
                elif kind == "response.completed":
                    completed = True
                    reported = (event.get("response") or {}).get("usage") or {}
                    if reported:
                        usage = {
                            "input": int(reported.get("input_tokens") or 0),
                            "output": int(reported.get("output_tokens") or 0),
                        }
                        cached = (reported.get("input_tokens_details") or {}).get("cached_tokens")
                        if cached:
                            usage["cache_read"] = int(cached)
                elif kind == "response.failed":
                    error = (event.get("response") or {}).get("error") or {}
                    code = error.get("code")
                    message = error.get("message") or code or "the response failed"
                    if code in _TEMPORARY_CODES and not self._emitted:
                        raise RetryableError(message)
                    raise ProviderError(_explain(code, message, error.get("param")))
                elif kind == "response.incomplete":
                    reason = ((event.get("response") or {}).get("incomplete_details") or {}).get("reason")
                    raise ProviderError(f"OpenAI stopped the answer before the end ({reason or 'incomplete'}).")
                elif kind == "error":
                    code = event.get("code")
                    message = event.get("message") or code or "error"
                    if code in _TEMPORARY_CODES and not self._emitted:
                        raise RetryableError(message)
                    raise ProviderError(_explain(code, message, event.get("param")))

        if not completed:
            if self._emitted:
                raise ProviderError("the connection to OpenAI ended before the answer was complete")
            raise RetryableError("the stream ended before response.completed")
        tool_calls = [
            ToolCall.from_json(calls[k]["call_id"] or k, calls[k]["name"] or "", calls[k]["arguments"] or "")
            for k in order
        ]
        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason="tool_use" if tool_calls else "end_turn",
            usage=usage,
        )


class _Unauthorized(Exception):
    pass

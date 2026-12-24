from __future__ import annotations

import json

from ..lazy import lazy_import
from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from .base import CompletionResult, OnDelta, Provider, ProviderError, RetryableError, check_status

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
# Streaming, so a large cap doesn't risk HTTP timeouts; big write_file calls need the room.
DEFAULT_MAX_TOKENS = 32_000
RETRYABLE_ERROR_TYPES = {"overloaded_error", "api_error", "rate_limit_error"}


def _to_anthropic_messages(messages: list[Message]) -> list[dict]:
    # Anthropic requires strict user/assistant alternation, so all tool_result
    # blocks from one assistant turn must be batched into a single user message
    # rather than emitted as one user message per tool call.
    out: list[dict] = []
    pending_tool_results: list[dict] = []

    def flush_tool_results() -> None:
        if pending_tool_results:
            out.append({"role": "user", "content": list(pending_tool_results)})
            pending_tool_results.clear()

    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role == "tool":
            content: str | list[dict] = msg.content
            if msg.images:
                content = [{"type": "text", "text": msg.content}] + [
                    {"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                    for i in msg.images
                ]
            result = {"type": "tool_result", "tool_use_id": msg.tool_call_id, "content": content}
            if msg.content.startswith("Error"):
                result["is_error"] = True
            pending_tool_results.append(result)
            continue

        flush_tool_results()

        if msg.role == "user":
            blocks = [
                {"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                for i in msg.images
            ]
            out.append({"role": "user", "content": blocks + [{"type": "text", "text": msg.content}]})
        elif msg.role == "assistant":
            blocks: list[dict] = []
            if msg.content:
                blocks.append({"type": "text", "text": msg.content})
            for tc in msg.tool_calls:
                blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
            out.append({"role": "assistant", "content": blocks})

    flush_tool_results()
    return out


class AnthropicProvider(Provider):
    supports_effort = True  # sent as output_config.effort
    name = "anthropic"

    def _url(self) -> str:
        """Overridden by VertexProvider, whose URL encodes a GCP project/region instead of
        just Anthropic's own fixed endpoint."""
        return API_URL

    def _headers(self) -> dict:
        """Overridden by VertexProvider, which sends an OAuth bearer token instead."""
        return {
            "x-api-key": self.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    def _build_payload(self, messages: list[Message], tools: list[ToolSpec], system: str) -> dict:
        """Overridden by VertexProvider, which needs a couple of fields swapped for Vertex's
        own Anthropic passthrough endpoint instead of Anthropic's native API."""
        payload: dict = {
            "model": self.model,
            "max_tokens": self.max_tokens or DEFAULT_MAX_TOKENS,
            "system": system,
            "messages": _to_anthropic_messages(messages),
            "stream": True,
            # Caches the longest stable prefix (tools, system, history) between requests.
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]
        return payload

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        payload = self._build_payload(messages, tools, system)
        headers = self._headers()

        def attempt(send_effort: bool) -> CompletionResult:
            body = {**payload, "output_config": {"effort": self.effort}} if send_effort else payload
            return self.with_retries(lambda: self._stream(body, headers, on_delta))

        return self.with_effort(attempt)

    def _stream(self, payload: dict, headers: dict, on_delta: OnDelta | None) -> CompletionResult:
        text_parts: list[str] = []
        tool_blocks: dict[int, dict] = {}
        stop_reason = "end_turn"
        usage = {"input": 0, "output": 0}

        with self.http().stream("POST", self._url(), headers=headers, json=payload) as response:
            check_status(response)
            event_name = None
            for line in response.iter_lines():
                if not line:
                    event_name = None
                    continue
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                data = json.loads(line[len("data:") :].strip())

                if event_name == "error" or data.get("type") == "error":
                    error = data.get("error") or {}
                    message = f"{error.get('type', 'error')}: {error.get('message', data)}"
                    if error.get("type") in RETRYABLE_ERROR_TYPES:
                        raise RetryableError(message)
                    raise ProviderError(message)
                if event_name == "message_start":
                    reported = (data.get("message") or {}).get("usage") or {}
                    usage["input"] = sum(
                        int(reported.get(k) or 0)
                        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
                    )
                    usage["output"] = int(reported.get("output_tokens") or 0)
                elif event_name == "content_block_start":
                    block = data["content_block"]
                    if block["type"] == "tool_use":
                        tool_blocks[data["index"]] = {"id": block["id"], "name": block["name"], "json": ""}
                elif event_name == "content_block_delta":
                    delta = data["delta"]
                    if delta["type"] == "text_delta":
                        text_parts.append(delta["text"])
                        self.emit(on_delta, delta["text"])
                    elif delta["type"] == "thinking_delta":
                        self.emit(self.on_reasoning, delta.get("thinking", ""))
                    elif delta["type"] == "input_json_delta":
                        tool_blocks[data["index"]]["json"] += delta.get("partial_json", "")
                elif event_name == "message_delta":
                    stop_reason = data["delta"].get("stop_reason") or stop_reason
                    usage["output"] = int((data.get("usage") or {}).get("output_tokens") or usage["output"])

        tool_calls = [
            ToolCall.from_json(tb["id"], tb["name"], tb["json"])
            for tb in tool_blocks.values()
        ]

        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            usage=usage if usage["input"] or usage["output"] else None,
        )

    def list_models(self) -> list[dict]:
        response = httpx.get(
            "https://api.anthropic.com/v1/models?limit=100",
            headers={"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION},
            timeout=httpx.Timeout(30),
        )
        response.raise_for_status()
        models = []
        for item in response.json().get("data", []):
            entry: dict = {"id": item["id"], "images": True}
            window = item.get("max_input_tokens")
            if isinstance(window, int) and window > 0:
                entry["context_window"] = window
            models.append(entry)
        return models


DEFAULT_VERTEX_REGION = "us-east5"
ANTHROPIC_VERTEX_VERSION = "vertex-2023-10-16"


class VertexProvider(AnthropicProvider):
    """Claude on Vertex AI, via the same request/response shape as Anthropic's native API —
    Vertex's Anthropic passthrough endpoint accepts Anthropic's own Messages API body, minus
    "model" (it's in the URL) and plus "anthropic_version". `api_key` here is a short-lived
    OAuth bearer token, not a real API key: get one with
    `gcloud auth application-default print-access-token` (refresh it yourself when it expires;
    there's no long-lived Vertex key, and pulling in google-auth just to refresh it would be a
    heavy dependency for what one `gcloud` command already does)."""

    name = "vertex"

    def __init__(self, api_key: str, model: str, project: str, region: str | None = None):
        if not project:
            raise ValueError("Vertex AI needs its GCP project id: --vertex-project (or VERTEX_PROJECT)")
        super().__init__(api_key=api_key, model=model)
        self.project = project
        self.region = region or DEFAULT_VERTEX_REGION

    def _url(self) -> str:
        return (
            f"https://{self.region}-aiplatform.googleapis.com/v1/projects/{self.project}"
            f"/locations/{self.region}/publishers/anthropic/models/{self.model}:streamRawPredict"
        )

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "content-type": "application/json"}

    def _build_payload(self, messages: list[Message], tools: list[ToolSpec], system: str) -> dict:
        payload = super()._build_payload(messages, tools, system)
        payload.pop("model", None)
        payload.pop("cache_control", None)
        payload["anthropic_version"] = ANTHROPIC_VERTEX_VERSION
        return payload

    def list_models(self) -> list[dict]:
        return []

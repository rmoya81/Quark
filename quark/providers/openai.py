from __future__ import annotations

import json

from ..lazy import lazy_import
from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from .base import CompletionResult, OnDelta, Provider, ProviderError, check_status

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

DEFAULT_BASE_URL = "https://api.openai.com/v1"
AUDIO_FORMATS = {"audio/wav": "wav", "audio/mpeg": "mp3"}


def _to_openai_messages(messages: list[Message], system: str) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
    # Chat Completions only takes text in a tool message, so images and audio a tool returned
    # (MCP) follow the run of tool results as one user message, the usual workaround.
    tool_images: list[tuple[str, dict]] = []
    tool_audio: list[tuple[str, dict]] = []

    def flush_tool_images() -> None:
        if tool_images or tool_audio:
            names = ", ".join(dict.fromkeys(name for name, _ in tool_images + tool_audio))
            kinds = " and ".join(k for k, found in (("Images", tool_images), ("Audio", tool_audio)) if found)
            parts: list[dict] = [{"type": "text", "text": f"[{kinds} returned by {names}]"}]
            parts += [
                {"type": "image_url", "image_url": {"url": f"data:{i['media_type']};base64,{i['data']}"}}
                for _, i in tool_images
            ]
            parts += [
                {"type": "input_audio", "input_audio": {"data": a["data"], "format": AUDIO_FORMATS.get(a["media_type"], "wav")}}
                for _, a in tool_audio
            ]
            out.append({"role": "user", "content": parts})
            tool_images.clear()
            tool_audio.clear()

    for msg in messages:
        if msg.role == "system":
            continue
        if msg.role != "tool":
            flush_tool_images()
        if msg.role == "user":
            if msg.images:
                parts = [{"type": "text", "text": msg.content}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{i['media_type']};base64,{i['data']}"}}
                    for i in msg.images
                ]
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            # null content is only valid next to tool_calls: some servers (Ollama) reject a
            # bare assistant message with content null, e.g. one left empty by a failed turn.
            entry: dict = {"role": "assistant", "content": msg.content or (None if msg.tool_calls else "")}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in msg.tool_calls
                ]
            out.append(entry)
        elif msg.role == "tool":
            out.append({"role": "tool", "tool_call_id": msg.tool_call_id, "content": msg.content})
            tool_images.extend((msg.name or "a tool", i) for i in msg.images)
            tool_audio.extend((msg.name or "a tool", a) for a in msg.audio)
    flush_tool_images()
    return out


class OpenAIProvider(Provider):
    """Targets OpenAI's Chat Completions API by default, but works against any
    OpenAI-compatible endpoint (Ollama, vLLM, LM Studio, ...) via base_url."""

    supports_effort = True  # sent as `reasoning_effort`

    name = "openai"

    def __init__(self, api_key: str, model: str, base_url: str = DEFAULT_BASE_URL):
        super().__init__(api_key=api_key, model=model)
        self.base_url = base_url.rstrip("/")
        self.is_ollama = False

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        payload: dict = {
            "model": self.model,
            "messages": _to_openai_messages(messages, system),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ]

        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens

        def attempt(send_effort: bool) -> CompletionResult:
            body = {**payload, "reasoning_effort": self.effort} if send_effort else payload
            return self.with_retries(lambda: self._stream(body, self._auth_headers(), on_delta))

        return self.with_effort(attempt)

    def _auth_headers(self) -> dict:
        """OpenAI and everything that copies its Chat Completions API send the key as
        a bearer token. Overridden by AzureOpenAIProvider, which doesn't."""
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _chat_url(self) -> str:
        """Overridden by AzureOpenAIProvider, whose URL encodes the deployment and an
        api-version instead of just appending the path to base_url."""
        return f"{self.base_url}/chat/completions"

    def _stream(self, payload: dict, headers: dict, on_delta: OnDelta | None) -> CompletionResult:
        text_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}
        finish_reason = "stop"
        usage = None

        with self.http().stream("POST", self._chat_url(), headers=headers, json=payload) as response:
            check_status(response)
            for line in response.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[len("data:") :].strip()
                if chunk == "[DONE]":
                    break
                data = json.loads(chunk)
                if data.get("error"):
                    error = data["error"]
                    message = error.get("message", error) if isinstance(error, dict) else error
                    raise ProviderError(f"the server reported an error mid-response: {message}")
                if data.get("usage"):
                    reported = data["usage"]
                    usage = {
                        "input": int(reported.get("prompt_tokens") or 0),
                        "output": int(reported.get("completion_tokens") or 0),
                    }
                    # Part of the input the server served from its prompt cache (OpenAI, Ollama,
                    # vLLM, DeepSeek...). Still counted in "input", which is everything sent.
                    details = reported.get("prompt_tokens_details") or {}
                    cached = details.get("cached_tokens") if isinstance(details, dict) else None
                    if cached is None:
                        cached = reported.get("prompt_cache_hit_tokens") or reported.get("cached_tokens")
                    if cached:
                        usage["cache_read"] = int(cached)
                if not data.get("choices"):
                    continue
                choice = data["choices"][0]
                delta = choice.get("delta", {})

                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(reasoning, str):
                    self.emit(self.on_reasoning, reasoning)

                if delta.get("content"):
                    text_parts.append(delta["content"])
                    self.emit(on_delta, delta["content"])

                for tc_delta in delta.get("tool_calls") or []:
                    acc = tool_calls_acc.setdefault(tc_delta["index"], {"id": None, "name": None, "arguments": ""})
                    if tc_delta.get("id"):
                        acc["id"] = tc_delta["id"]
                    func = tc_delta.get("function") or {}
                    if func.get("name"):
                        acc["name"] = func["name"]
                    if func.get("arguments"):
                        acc["arguments"] += func["arguments"]

                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

        tool_calls = [
            ToolCall.from_json(tc["id"], tc["name"], tc["arguments"])
            for tc in tool_calls_acc.values()
        ]

        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=finish_reason,
            usage=usage,
        )

    def server_context_window(self) -> int | None:
        """Ollama's /v1 endpoint can't set num_ctx, and Ollama silently drops what doesn't fit,
        so ask its native API how much context the loaded model really has."""
        if not self.is_ollama or not self.base_url.endswith("/v1"):
            return None
        root = self.base_url[: -len("/v1")]
        try:
            response = self.http().get(f"{root}/api/ps", timeout=5)
            response.raise_for_status()
            for model in response.json().get("models", []):
                if model.get("name") == self.model or model.get("model") == self.model:
                    value = model.get("context_length")
                    return int(value) if isinstance(value, int) and value > 0 else None
        except (httpx.HTTPError, ValueError):
            return None
        return None

    def list_models(self) -> list[dict]:
        response = httpx.get(
            f"{self.base_url}/models",
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=httpx.Timeout(30),
        )
        response.raise_for_status()
        models = []
        for item in response.json().get("data", []):
            entry: dict = {"id": item["id"]}
            window = item.get("context_length") or item.get("context_window")
            if isinstance(window, int) and window > 0:
                entry["context_window"] = window
            modalities = (item.get("architecture") or {}).get("input_modalities")
            if isinstance(modalities, list):
                entry["images"] = "image" in modalities
            models.append(entry)
        return sorted(models, key=lambda m: m["id"])


DEFAULT_AZURE_API_VERSION = "2024-10-21"


class AzureOpenAIProvider(OpenAIProvider):
    """Azure OpenAI's Chat Completions API: same request/response shape as OpenAI's
    own, but everything around it differs enough that it isn't just OpenAIProvider
    with a different base_url like Ollama/Gemini/OpenRouter are. `base_url` is the
    Azure resource's endpoint (e.g. https://my-resource.openai.azure.com, no path);
    `model` is the deployment name, which Azure puts in the URL instead of the
    request body, so it has nothing to do with which underlying model is deployed
    there."""

    name = "azure"

    def __init__(self, api_key: str, model: str, base_url: str, api_version: str = DEFAULT_AZURE_API_VERSION):
        if not base_url:
            raise ValueError("Azure OpenAI needs its resource's base_url (e.g. https://my-resource.openai.azure.com)")
        super().__init__(api_key=api_key, model=model, base_url=base_url)
        self.api_version = api_version

    def _auth_headers(self) -> dict:
        return {"api-key": self.api_key, "Content-Type": "application/json"}

    def _chat_url(self) -> str:
        return f"{self.base_url}/openai/deployments/{self.model}/chat/completions?api-version={self.api_version}"

    def list_models(self) -> list[dict]:
        # Azure lists deployments, not models, and that needs a management-plane call
        # with different credentials (an Azure AD token, not this api_key) — out of
        # scope here. The model is the deployment name you already configured.
        return []

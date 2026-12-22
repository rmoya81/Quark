from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import struct
from typing import Iterable
from urllib.parse import quote

from ..message import Message, ToolCall
from ..tools.base import ToolSpec
from .base import CompletionResult, OnDelta, Provider, ProviderError, RetryableError, check_status

DEFAULT_REGION = "us-east-1"
# Streaming, so a large cap doesn't risk HTTP timeouts; some models cap lower (their own
# validation error says so) — override with --max-tokens if one of yours does.
DEFAULT_MAX_TOKENS = 32_000
RETRYABLE_EXCEPTION_TYPES = {"throttlingException", "serviceUnavailableException", "internalServerException"}


def _sigv4_headers(
    method: str, url: str, region: str, payload: bytes, access_key: str, secret_key: str, session_token: str | None
) -> dict[str, str]:
    """Signs a bedrock-runtime request with AWS SigV4 by hand (HMAC-SHA256 over a canonical
    request, per https://docs.aws.amazon.com/general/latest/gr/sigv4-signing.html) — no boto3,
    so Bedrock support doesn't drag that dependency into every install."""
    host = url.split("://", 1)[1].split("/", 1)[0]
    path = "/" + url.split("://", 1)[1].split("/", 1)[1]
    now = datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    if session_token:
        headers["x-amz-security-token"] = session_token

    signed_headers = ";".join(sorted(headers))
    canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
    canonical_request = "\n".join([method, path, "", canonical_headers, signed_headers, payload_hash])

    credential_scope = f"{date_stamp}/{region}/bedrock/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, credential_scope, hashlib.sha256(canonical_request.encode()).hexdigest()]
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k_date = _hmac(f"AWS4{secret_key}".encode(), date_stamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, "bedrock")
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()

    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return headers


def _image_format(media_type: str) -> str:
    return media_type.split("/")[-1].replace("jpg", "jpeg")


def _to_converse_messages(messages: list[Message]) -> list[dict]:
    # Converse requires strict user/assistant alternation, same as Anthropic's own API, so
    # tool results from one assistant turn are batched into a single user message.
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
            result: dict = {
                "toolUseId": msg.tool_call_id,
                "content": [{"text": msg.content}]
                + [
                    {"image": {"format": _image_format(i["media_type"]), "source": {"bytes": i["data"]}}}
                    for i in msg.images
                ],
            }
            if msg.content.startswith("Error"):
                result["status"] = "error"
            pending_tool_results.append({"toolResult": result})
            continue

        flush_tool_results()

        if msg.role == "user":
            blocks = [
                {"image": {"format": _image_format(i["media_type"]), "source": {"bytes": i["data"]}}}
                for i in msg.images
            ]
            if msg.content:
                blocks.append({"text": msg.content})
            out.append({"role": "user", "content": blocks})
        elif msg.role == "assistant":
            blocks: list[dict] = []
            if msg.content:
                blocks.append({"text": msg.content})
            for tc in msg.tool_calls:
                blocks.append({"toolUse": {"toolUseId": tc.id, "name": tc.name, "input": tc.arguments}})
            out.append({"role": "assistant", "content": blocks})

    flush_tool_results()
    return out


def _parse_eventstream_headers(data: bytes) -> dict[str, str]:
    """Bedrock's streaming headers are always the string type in practice; anything else
    would mean AWS changed the wire format, so fail loudly instead of guessing."""
    headers: dict[str, str] = {}
    i = 0
    while i < len(data):
        name_len = data[i]
        i += 1
        name = data[i : i + name_len].decode("utf-8")
        i += name_len
        value_type = data[i]
        i += 1
        if value_type != 7:
            raise ProviderError(f"unexpected AWS event-stream header type {value_type} for '{name}'")
        value_len = struct.unpack(">H", data[i : i + 2])[0]
        i += 2
        headers[name] = data[i : i + value_len].decode("utf-8")
        i += value_len
    return headers


def _iter_eventstream(chunks: Iterable[bytes]):
    """Decodes AWS's `application/vnd.amazon.eventstream` binary framing: each message is
    [total_len:u32][headers_len:u32][prelude_crc:u32][headers][payload][message_crc:u32].
    CRCs aren't checked — this trusts the transport (TLS) the same way the JSON providers do."""
    buffer = b""
    for chunk in chunks:
        buffer += chunk
        while len(buffer) >= 12:
            total_length, headers_length, _prelude_crc = struct.unpack(">III", buffer[:12])
            if len(buffer) < total_length:
                break
            message, buffer = buffer[:total_length], buffer[total_length:]
            headers_bytes = message[12 : 12 + headers_length]
            payload = message[12 + headers_length : total_length - 4]
            yield _parse_eventstream_headers(headers_bytes), payload


class BedrockProvider(Provider):
    name = "bedrock"

    def __init__(self, api_key: str, model: str, region: str | None = None):
        super().__init__(api_key=api_key, model=model)
        self.region = region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or DEFAULT_REGION
        self.access_key = os.environ.get("AWS_ACCESS_KEY_ID")
        self.secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY")
        self.session_token = os.environ.get("AWS_SESSION_TOKEN")
        if not self.access_key or not self.secret_key:
            raise ValueError(
                "Bedrock needs AWS credentials: set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY "
                "(and AWS_SESSION_TOKEN too, for temporary creds) — the same env vars the AWS CLI uses."
            )

    def _url(self) -> str:
        return f"https://bedrock-runtime.{self.region}.amazonaws.com/model/{quote(self.model, safe='')}/converse-stream"

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system: str,
        on_delta: OnDelta | None = None,
    ) -> CompletionResult:
        payload: dict = {
            "messages": _to_converse_messages(messages),
            "inferenceConfig": {"maxTokens": self.max_tokens or DEFAULT_MAX_TOKENS},
        }
        if system:
            payload["system"] = [{"text": system}]
        if tools:
            payload["toolConfig"] = {
                "tools": [
                    {"toolSpec": {"name": t.name, "description": t.description, "inputSchema": {"json": t.parameters}}}
                    for t in tools
                ]
            }
        body = json.dumps(payload).encode()
        headers = _sigv4_headers("POST", self._url(), self.region, body, self.access_key, self.secret_key, self.session_token)
        headers["content-type"] = "application/json"
        return self.with_retries(lambda: self._stream(body, headers, on_delta))

    def _stream(self, body: bytes, headers: dict, on_delta: OnDelta | None) -> CompletionResult:
        text_parts: list[str] = []
        tool_blocks: dict[int, dict] = {}
        stop_reason = "end_turn"
        usage = {"input": 0, "output": 0}

        with self.http().stream("POST", self._url(), headers=headers, content=body) as response:
            check_status(response)
            for event_headers, payload_bytes in _iter_eventstream(response.iter_bytes()):
                event_type = event_headers.get(":event-type", "")
                data = json.loads(payload_bytes or b"{}")

                if event_headers.get(":message-type") == "exception" or event_type in RETRYABLE_EXCEPTION_TYPES:
                    message = data.get("message", event_type)
                    if event_type in RETRYABLE_EXCEPTION_TYPES:
                        raise RetryableError(f"{event_type}: {message}")
                    raise ProviderError(f"{event_type}: {message}")
                if event_type == "contentBlockStart":
                    start = (data.get("start") or {}).get("toolUse")
                    if start:
                        tool_blocks[data["contentBlockIndex"]] = {"id": start["toolUseId"], "name": start["name"], "json": ""}
                elif event_type == "contentBlockDelta":
                    delta = data.get("delta") or {}
                    if "text" in delta:
                        text_parts.append(delta["text"])
                        self.emit(on_delta, delta["text"])
                    elif "toolUse" in delta:
                        tool_blocks[data["contentBlockIndex"]]["json"] += delta["toolUse"].get("input", "")
                elif event_type == "messageStop":
                    stop_reason = data.get("stopReason") or stop_reason
                elif event_type == "metadata":
                    reported = data.get("usage") or {}
                    usage["input"] = int(reported.get("inputTokens") or 0)
                    usage["output"] = int(reported.get("outputTokens") or 0)

        tool_calls = [ToolCall.from_json(tb["id"], tb["name"], tb["json"]) for tb in tool_blocks.values()]
        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            usage=usage if usage["input"] or usage["output"] else None,
        )

    def list_models(self) -> list[dict]:
        return []

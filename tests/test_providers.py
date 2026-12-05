import json
import struct
import zlib

import httpx
import pytest

from quark.message import Message, ToolCall
from quark.providers import OLLAMA_DEFAULT_BASE_URL, get_provider
from quark.providers.anthropic import AnthropicProvider, VertexProvider, _to_anthropic_messages
from quark.providers.bedrock import BedrockProvider, _iter_eventstream, _sigv4_headers, _to_converse_messages
from quark.providers.openai import DEFAULT_BASE_URL as OPENAI_DEFAULT_BASE_URL
from quark.providers.openai import OpenAIProvider
from quark.tools.base import ToolSpec


class FakeStreamResponse:
    is_error = False

    def __init__(self, lines: list[str]):
        self._lines = lines

    def raise_for_status(self) -> None:
        pass

    def iter_lines(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


ANTHROPIC_STREAM_LINES = [
    "event: content_block_start",
    'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
    "event: content_block_delta",
    'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"check"}}',
    "event: content_block_delta",
    'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"ing"}}',
    "event: content_block_stop",
    'data: {"type":"content_block_stop","index":0}',
    "event: content_block_start",
    'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"call-1","name":"read_file","input":{}}}',
    "event: content_block_delta",
    'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\": "}}',
    "event: content_block_delta",
    'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"\\"a.txt\\"}"}}',
    "event: content_block_stop",
    'data: {"type":"content_block_stop","index":1}',
    "event: message_delta",
    'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"}}',
]

def _openai_chunk(**choice_fields) -> str:
    return "data: " + json.dumps({"choices": [{"index": 0, **choice_fields}]})


OPENAI_STREAM_LINES = [
    _openai_chunk(delta={"tool_calls": [{"index": 0, "id": "call-1", "function": {"name": "read_file", "arguments": ""}}]}),
    _openai_chunk(delta={"tool_calls": [{"index": 0, "function": {"arguments": '{"path": '}}]}),
    _openai_chunk(delta={"tool_calls": [{"index": 0, "function": {"arguments": '"a.txt"}'}}]}),
    _openai_chunk(delta={}, finish_reason="tool_calls"),
    "data: [DONE]",
]


def test_anthropic_complete_streams_text_and_tool_use(monkeypatch):
    captured = {}
    deltas = []

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        captured["method"] = method
        captured["url"] = url
        captured["json"] = json
        return FakeStreamResponse(ANTHROPIC_STREAM_LINES)

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    provider = AnthropicProvider(api_key="key", model="claude-sonnet-5")
    messages = [Message(role="user", content="read a.txt")]
    tools = [ToolSpec(name="read_file", description="Read a file", parameters={"type": "object", "properties": {}})]

    result = provider.complete(messages=messages, tools=tools, system="sys", on_delta=deltas.append)

    assert result.content == "checking"
    assert deltas == ["check", "ing"]
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
    assert result.stop_reason == "tool_use"
    assert captured["method"] == "POST"
    assert captured["json"]["stream"] is True
    assert captured["json"]["system"] == "sys"
    assert captured["json"]["tools"][0]["name"] == "read_file"


def test_anthropic_batches_multiple_tool_results_into_one_user_message():
    # A single assistant turn that calls two tools produces two consecutive
    # role="tool" Messages in the session (see agent.py's tool-call loop).
    # Anthropic requires strict user/assistant alternation, so both results
    # must land in one user message, not two back-to-back user messages.
    messages = [
        Message(role="user", content="list then read"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="call-1", name="list_dir", arguments={}),
                ToolCall(id="call-2", name="read_file", arguments={"path": "a.txt"}),
            ],
        ),
        Message(role="tool", content="a.txt", tool_call_id="call-1", name="list_dir"),
        Message(role="tool", content="hello", tool_call_id="call-2", name="read_file"),
    ]

    result = _to_anthropic_messages(messages)

    roles = [m["role"] for m in result]
    assert roles == ["user", "assistant", "user"], "roles must strictly alternate"

    tool_result_message = result[-1]
    assert len(tool_result_message["content"]) == 2
    assert tool_result_message["content"][0]["tool_use_id"] == "call-1"
    assert tool_result_message["content"][1]["tool_use_id"] == "call-2"


def test_openai_complete_streams_tool_calls(monkeypatch):
    captured = {}
    deltas = []

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        captured["method"] = method
        captured["url"] = url
        captured["json"] = json
        return FakeStreamResponse(OPENAI_STREAM_LINES)

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    provider = OpenAIProvider(api_key="key", model="gpt-4o")
    messages = [Message(role="user", content="read a.txt")]
    tools = [ToolSpec(name="read_file", description="Read a file", parameters={"type": "object", "properties": {}})]

    result = provider.complete(messages=messages, tools=tools, system="sys", on_delta=deltas.append)

    assert result.content == ""
    assert deltas == []
    assert result.tool_calls[0].id == "call-1"
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
    assert result.stop_reason == "tool_calls"
    assert captured["json"]["stream"] is True
    assert captured["json"]["messages"][0] == {"role": "system", "content": "sys"}
    assert captured["json"]["tools"][0]["function"]["name"] == "read_file"


def test_openai_complete_streams_text(monkeypatch):
    lines = [
        'data: {"choices":[{"index":0,"delta":{"content":"hel"}}]}',
        'data: {"choices":[{"index":0,"delta":{"content":"lo"}}]}',
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        return FakeStreamResponse(lines)

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    provider = OpenAIProvider(api_key="key", model="gpt-4o")
    deltas = []

    result = provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys", on_delta=deltas.append)

    assert result.content == "hello"
    assert deltas == ["hel", "lo"]
    assert result.stop_reason == "stop"


class FakeErrorStreamResponse:
    """Mimics httpx's streaming Response enough to catch a regression where the
    error body wasn't read before raise_for_status, making .text inaccessible to
    the caller's except block (httpx.ResponseNotRead)."""

    def __init__(self, status_code: int):
        self.is_error = status_code >= 400
        self.status_code = status_code
        self._read_called = False

    def read(self) -> None:
        self._read_called = True

    def raise_for_status(self) -> None:
        if self.is_error:
            assert self._read_called, "must read() the body before raising, or .text raises ResponseNotRead"
            raise httpx.HTTPStatusError("error", request=None, response=self)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_anthropic_reads_error_body_before_raising(monkeypatch):
    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (lambda *a, **k: FakeErrorStreamResponse(401))(*a, **k))

    provider = AnthropicProvider(api_key="bad", model="claude-sonnet-5")
    try:
        provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys")
        raise AssertionError("expected HTTPStatusError")
    except httpx.HTTPStatusError:
        pass


def test_openai_reads_error_body_before_raising(monkeypatch):
    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (lambda *a, **k: FakeErrorStreamResponse(401))(*a, **k))

    provider = OpenAIProvider(api_key="bad", model="gpt-4o")
    try:
        provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys")
        raise AssertionError("expected HTTPStatusError")
    except httpx.HTTPStatusError:
        pass


def test_openai_provider_uses_custom_base_url(monkeypatch):
    captured = {}

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        captured["url"] = url
        return FakeStreamResponse(["data: [DONE]"])

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    provider = OpenAIProvider(api_key="unused", model="llama3.2", base_url="http://localhost:11434/v1")
    provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys")

    assert captured["url"] == "http://localhost:11434/v1/chat/completions"


def test_openai_provider_strips_trailing_slash_from_base_url(monkeypatch):
    captured = {}

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        captured["url"] = url
        return FakeStreamResponse(["data: [DONE]"])

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    provider = OpenAIProvider(api_key="unused", model="llama3.2", base_url="http://localhost:11434/v1/")
    provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys")

    assert captured["url"] == "http://localhost:11434/v1/chat/completions"


def test_get_provider_anthropic():
    provider = get_provider("anthropic", api_key="key", model="claude-sonnet-5")
    assert isinstance(provider, AnthropicProvider)
    assert provider.model == "claude-sonnet-5"


def test_get_provider_openai_defaults_to_openai_base_url():
    provider = get_provider("openai", api_key="key", model="gpt-4o")
    assert isinstance(provider, OpenAIProvider)
    assert provider.base_url == OPENAI_DEFAULT_BASE_URL


def test_get_provider_openai_respects_base_url_override():
    provider = get_provider("openai", api_key="key", model="gpt-4o", base_url="https://my-proxy/v1")
    assert provider.base_url == "https://my-proxy/v1"


def test_get_provider_ollama_defaults():
    provider = get_provider("ollama", api_key="", model="llama3.2")
    assert isinstance(provider, OpenAIProvider)
    assert provider.base_url == OLLAMA_DEFAULT_BASE_URL.rstrip("/")
    assert provider.api_key  # placeholder key, never empty


def test_get_provider_ollama_respects_base_url_override():
    provider = get_provider("ollama", api_key="", model="llama3.2", base_url="http://192.168.1.50:11434/v1")
    assert provider.base_url == "http://192.168.1.50:11434/v1"


@pytest.mark.parametrize(
    "name,base_url_const",
    [
        ("gemini", "GEMINI_DEFAULT_BASE_URL"),
        ("openrouter", "OPENROUTER_DEFAULT_BASE_URL"),
        ("mistral", "MISTRAL_DEFAULT_BASE_URL"),
        ("groq", "GROQ_DEFAULT_BASE_URL"),
        ("xai", "XAI_DEFAULT_BASE_URL"),
        ("deepseek", "DEEPSEEK_DEFAULT_BASE_URL"),
        ("fireworks", "FIREWORKS_DEFAULT_BASE_URL"),
        ("together", "TOGETHER_DEFAULT_BASE_URL"),
        ("cerebras", "CEREBRAS_DEFAULT_BASE_URL"),
    ],
)
def test_get_provider_openai_compatible_defaults(name, base_url_const):
    import quark.providers as providers

    expected_base_url = getattr(providers, base_url_const)
    provider = get_provider(name, api_key="key", model="m")

    assert isinstance(provider, OpenAIProvider)
    assert provider.name == name
    assert provider.base_url == expected_base_url.rstrip("/")


@pytest.mark.parametrize(
    "name", ["gemini", "openrouter", "mistral", "groq", "xai", "deepseek", "fireworks", "together", "cerebras"]
)
def test_get_provider_openai_compatible_respects_base_url_override(name):
    provider = get_provider(name, api_key="key", model="m", base_url="https://my-proxy/v1")
    assert provider.base_url == "https://my-proxy/v1"


def test_get_provider_custom_requires_a_base_url():
    with pytest.raises(ValueError, match="base-url"):
        get_provider("custom", api_key="key", model="m")


def test_get_provider_custom_uses_the_given_base_url():
    provider = get_provider("custom", api_key="key", model="m", base_url="https://internal-gateway/v1")

    assert isinstance(provider, OpenAIProvider)
    assert provider.name == "custom"
    assert provider.base_url == "https://internal-gateway/v1"


def test_get_provider_cloudflare_requires_a_base_url():
    with pytest.raises(ValueError, match="base-url"):
        get_provider("cloudflare", api_key="key", model="@cf/meta/llama-3.1-8b-instruct")


def test_get_provider_cloudflare_uses_the_given_base_url():
    provider = get_provider(
        "cloudflare",
        api_key="key",
        model="@cf/meta/llama-3.1-8b-instruct",
        base_url="https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1",
    )

    assert isinstance(provider, OpenAIProvider)
    assert provider.name == "cloudflare"
    assert provider.base_url == "https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1"


def test_get_provider_huggingface_uses_its_router_endpoint():
    from quark.providers import HUGGINGFACE_DEFAULT_BASE_URL

    provider = get_provider("huggingface", api_key="key", model="meta-llama/Llama-3.1-8B-Instruct")

    assert isinstance(provider, OpenAIProvider)
    assert provider.name == "huggingface"
    assert provider.base_url == HUGGINGFACE_DEFAULT_BASE_URL


def test_get_provider_moonshot_uses_its_own_endpoint():
    from quark.providers import MOONSHOT_DEFAULT_BASE_URL

    provider = get_provider("moonshot", api_key="key", model="kimi-k2-0905-preview")

    assert isinstance(provider, OpenAIProvider)
    assert provider.name == "moonshot"
    assert provider.base_url == MOONSHOT_DEFAULT_BASE_URL


def test_get_provider_azure_builds_the_deployment_url_and_api_key_header():
    from quark.providers.openai import AzureOpenAIProvider

    provider = get_provider(
        "azure",
        api_key="secret",
        model="my-gpt4-deployment",
        base_url="https://my-resource.openai.azure.com",
    )

    assert isinstance(provider, AzureOpenAIProvider)
    assert provider._auth_headers() == {"api-key": "secret", "Content-Type": "application/json"}
    assert provider._chat_url() == (
        "https://my-resource.openai.azure.com/openai/deployments/my-gpt4-deployment/"
        "chat/completions?api-version=2024-10-21"
    )


def test_get_provider_azure_respects_a_custom_api_version():
    provider = get_provider(
        "azure", api_key="secret", model="dep", base_url="https://r.openai.azure.com", api_version="2025-01-01"
    )

    assert "api-version=2025-01-01" in provider._chat_url()


def test_get_provider_azure_requires_a_base_url():
    with pytest.raises(ValueError, match="base_url"):
        get_provider("azure", api_key="secret", model="dep")


def test_get_provider_unknown_raises():
    try:
        get_provider("bogus", api_key="key", model="m")
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "bogus" in str(exc)


def test_get_provider_vertex_builds_the_publisher_model_url_and_bearer_header():
    provider = get_provider("vertex", api_key="token", model="claude-sonnet-4-5@20250929", vertex_project="my-proj")

    assert isinstance(provider, VertexProvider)
    assert provider._url() == (
        "https://us-east5-aiplatform.googleapis.com/v1/projects/my-proj/locations/us-east5/"
        "publishers/anthropic/models/claude-sonnet-4-5@20250929:streamRawPredict"
    )
    assert provider._headers() == {"Authorization": "Bearer token", "content-type": "application/json"}


def test_get_provider_vertex_respects_a_custom_region():
    provider = get_provider("vertex", api_key="token", model="m", vertex_project="p", region="europe-west1")

    assert "europe-west1-aiplatform.googleapis.com" in provider._url()
    assert "/locations/europe-west1/" in provider._url()


def test_get_provider_vertex_requires_a_project():
    with pytest.raises(ValueError, match="project"):
        get_provider("vertex", api_key="token", model="m")


def test_vertex_payload_swaps_model_for_anthropic_version():
    provider = VertexProvider(api_key="token", model="claude-sonnet-4-5@20250929", project="my-proj")

    payload = provider._build_payload([Message(role="user", content="hi")], tools=[], system="sys")

    assert "model" not in payload
    assert "cache_control" not in payload
    assert payload["anthropic_version"] == "vertex-2023-10-16"
    assert payload["system"] == "sys"


def test_get_provider_bedrock_reads_aws_creds_from_the_environment(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)

    provider = get_provider("bedrock", api_key="unused", model="anthropic.claude-sonnet-4-5-20250929-v1:0")

    assert isinstance(provider, BedrockProvider)
    assert provider.region == "us-east-1"
    assert provider._url() == (
        "https://bedrock-runtime.us-east-1.amazonaws.com/model/"
        "anthropic.claude-sonnet-4-5-20250929-v1%3A0/converse-stream"
    )


def test_get_provider_bedrock_requires_aws_credentials(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)

    with pytest.raises(ValueError, match="AWS credentials"):
        get_provider("bedrock", api_key="unused", model="m")


def test_get_provider_bedrock_respects_a_custom_region(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")

    provider = get_provider("bedrock", api_key="unused", model="m", region="eu-west-1")

    assert provider.region == "eu-west-1"
    assert "bedrock-runtime.eu-west-1.amazonaws.com" in provider._url()


def test_sigv4_headers_sign_with_the_given_credentials():
    headers = _sigv4_headers(
        "POST",
        "https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse-stream",
        "us-east-1",
        b'{"a": 1}',
        "AKIA",
        "secret",
        None,
    )

    assert headers["host"] == "bedrock-runtime.us-east-1.amazonaws.com"
    assert headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA/")
    assert "/us-east-1/bedrock/aws4_request" in headers["authorization"]
    assert "x-amz-security-token" not in headers


def test_sigv4_headers_include_the_session_token_when_given():
    headers = _sigv4_headers(
        "POST", "https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse-stream",
        "us-east-1", b"{}", "AKIA", "secret", "session-token",
    )

    assert headers["x-amz-security-token"] == "session-token"
    assert "x-amz-security-token" in headers["authorization"]


def test_to_converse_messages_batches_tool_results_into_one_user_message():
    messages = [
        Message(role="user", content="list then read"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="call-1", name="list_dir", arguments={}),
                ToolCall(id="call-2", name="read_file", arguments={"path": "a.txt"}),
            ],
        ),
        Message(role="tool", content="a.txt", tool_call_id="call-1", name="list_dir"),
        Message(role="tool", content="hello", tool_call_id="call-2", name="read_file"),
    ]

    result = _to_converse_messages(messages)

    roles = [m["role"] for m in result]
    assert roles == ["user", "assistant", "user"]
    tool_result_message = result[-1]
    assert tool_result_message["content"][0]["toolResult"]["toolUseId"] == "call-1"
    assert tool_result_message["content"][1]["toolResult"]["toolUseId"] == "call-2"


def _eventstream_frame(headers: dict, payload: bytes) -> bytes:
    header_bytes = b""
    for name, value in headers.items():
        name_bytes, value_bytes = name.encode(), value.encode()
        header_bytes += (
            struct.pack(">B", len(name_bytes)) + name_bytes + struct.pack(">B", 7)
            + struct.pack(">H", len(value_bytes)) + value_bytes
        )
    total_length = 4 + 4 + 4 + len(header_bytes) + len(payload) + 4
    prelude = struct.pack(">II", total_length, len(header_bytes))
    message = prelude + struct.pack(">I", zlib.crc32(prelude) & 0xFFFFFFFF) + header_bytes + payload
    return message + struct.pack(">I", zlib.crc32(message) & 0xFFFFFFFF)


def test_iter_eventstream_decodes_one_frame_split_across_chunks():
    frame = _eventstream_frame({":event-type": "contentBlockDelta"}, b'{"delta":{"text":"hi"}}')

    decoded = list(_iter_eventstream([frame[:10], frame[10:]]))

    assert decoded == [({":event-type": "contentBlockDelta"}, b'{"delta":{"text":"hi"}}')]


class FakeBedrockStreamResponse:
    is_error = False

    def __init__(self, frames: list[bytes]):
        self._frames = frames

    def raise_for_status(self) -> None:
        pass

    def iter_bytes(self):
        return iter(self._frames)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_bedrock_complete_streams_text_and_tool_use(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    frames = [
        _eventstream_frame(
            {":event-type": "contentBlockStart"},
            json.dumps({"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": "call-1", "name": "read_file"}}}).encode(),
        ),
        _eventstream_frame(
            {":event-type": "contentBlockDelta"},
            json.dumps({"contentBlockIndex": 0, "delta": {"text": "check"}}).encode(),
        ),
        _eventstream_frame(
            {":event-type": "contentBlockDelta"},
            json.dumps({"contentBlockIndex": 0, "delta": {"text": "ing"}}).encode(),
        ),
        _eventstream_frame(
            {":event-type": "contentBlockDelta"},
            json.dumps({"contentBlockIndex": 1, "delta": {"toolUse": {"input": '{"path": "a.txt"}'}}}).encode(),
        ),
        _eventstream_frame(
            {":event-type": "messageStop"},
            json.dumps({"stopReason": "tool_use"}).encode(),
        ),
        _eventstream_frame(
            {":event-type": "metadata"},
            json.dumps({"usage": {"inputTokens": 10, "outputTokens": 5}}).encode(),
        ),
    ]
    captured = {}
    deltas = []

    def fake_stream(method, url, headers=None, content=None, timeout=None):
        captured["method"] = method
        captured["url"] = url
        captured["headers"] = headers
        captured["content"] = content
        return FakeBedrockStreamResponse(frames)

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    provider = BedrockProvider(api_key="unused", model="anthropic.claude-sonnet-4-5-20250929-v1:0")
    messages = [Message(role="user", content="read a.txt")]
    tools = [ToolSpec(name="read_file", description="Read a file", parameters={"type": "object", "properties": {}})]

    result = provider.complete(messages=messages, tools=tools, system="sys", on_delta=deltas.append)

    assert result.content == "checking"
    assert deltas == ["check", "ing"]
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
    assert result.stop_reason == "tool_use"
    assert result.usage == {"input": 10, "output": 5}
    assert captured["method"] == "POST"
    assert "authorization" in captured["headers"]
    body = json.loads(captured["content"])
    assert body["system"] == [{"text": "sys"}]
    assert body["toolConfig"]["tools"][0]["toolSpec"]["name"] == "read_file"


def test_bedrock_complete_raises_on_a_retryable_stream_exception(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    frames = [
        _eventstream_frame(
            {":event-type": "throttlingException", ":message-type": "exception"},
            json.dumps({"message": "slow down"}).encode(),
        ),
    ]

    def fake_stream(method, url, headers=None, content=None, timeout=None):
        return FakeBedrockStreamResponse(frames)

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: (fake_stream)(*a, **k))

    from quark.providers.base import RetryableError

    provider = BedrockProvider(api_key="unused", model="m")
    provider.timeout = 0  # irrelevant to the retry path exercised here

    with pytest.raises(RetryableError):
        provider._stream(b"{}", {}, None)
def test_get_provider_uses_a_plugin_contributed_factory():
    calls = []

    def factory(api_key, model, base_url):
        calls.append((api_key, model, base_url))
        return "fake-acme-provider"

    provider = get_provider("acme", api_key="key", model="m", base_url="url", extra={"acme": factory})

    assert provider == "fake-acme-provider"
    assert calls == [("key", "m", "url")]


def test_get_provider_unknown_still_raises_when_extra_does_not_cover_it():
    try:
        get_provider("bogus", api_key="key", model="m", extra={"acme": lambda *a: None})
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "bogus" in str(exc)


def test_get_provider_built_in_name_wins_over_a_same_named_plugin_factory():
    provider = get_provider("anthropic", api_key="key", model="m", extra={"anthropic": lambda *a: "should not win"})

    assert isinstance(provider, AnthropicProvider)


def test_openai_empty_assistant_message_sends_empty_string_not_null():
    # Ollama rejects {"role": "assistant", "content": null} without tool_calls
    # ("invalid message content type: <nil>"); a failed turn can leave such a message.
    from quark.message import Message, ToolCall
    from quark.providers.openai import _to_openai_messages

    out = _to_openai_messages(
        [
            Message(role="user", content="hi"),
            Message(role="assistant", content=""),
            Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="list_dir", arguments={})]),
        ],
        "sys",
    )
    assert out[2] == {"role": "assistant", "content": ""}
    assert out[3]["content"] is None and out[3]["tool_calls"][0]["id"] == "c1"

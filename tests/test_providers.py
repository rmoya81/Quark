import json

import httpx
import pytest

from quark.message import Message, ToolCall
from quark.providers import OLLAMA_DEFAULT_BASE_URL, get_provider
from quark.providers.anthropic import AnthropicProvider, _to_anthropic_messages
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

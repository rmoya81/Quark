import json

import httpx

from quark.message import Message, ToolCall
from quark.providers.anthropic import AnthropicProvider, _to_anthropic_messages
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

    monkeypatch.setattr(httpx, "stream", fake_stream)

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

    monkeypatch.setattr(httpx, "stream", fake_stream)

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

    monkeypatch.setattr(httpx, "stream", fake_stream)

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
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: FakeErrorStreamResponse(401))

    provider = AnthropicProvider(api_key="bad", model="claude-sonnet-5")
    try:
        provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys")
        raise AssertionError("expected HTTPStatusError")
    except httpx.HTTPStatusError:
        pass


def test_openai_reads_error_body_before_raising(monkeypatch):
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: FakeErrorStreamResponse(401))

    provider = OpenAIProvider(api_key="bad", model="gpt-4o")
    try:
        provider.complete(messages=[Message(role="user", content="hi")], tools=[], system="sys")
        raise AssertionError("expected HTTPStatusError")
    except httpx.HTTPStatusError:
        pass

import httpx

from quark.message import Message, ToolCall
from quark.providers.anthropic import AnthropicProvider, _to_anthropic_messages
from quark.providers.openai import OpenAIProvider
from quark.tools.base import ToolSpec


class FakeResponse:
    def __init__(self, data: dict):
        self._data = data

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._data


def test_anthropic_complete_parses_text_and_tool_use(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return FakeResponse(
            {
                "content": [
                    {"type": "text", "text": "checking"},
                    {"type": "tool_use", "id": "call-1", "name": "read_file", "input": {"path": "a.txt"}},
                ],
                "stop_reason": "tool_use",
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)

    provider = AnthropicProvider(api_key="key", model="claude-sonnet-5")
    messages = [Message(role="user", content="read a.txt")]
    tools = [ToolSpec(name="read_file", description="Read a file", parameters={"type": "object", "properties": {}})]

    result = provider.complete(messages=messages, tools=tools, system="sys")

    assert result.content == "checking"
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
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


def test_openai_complete_parses_text_and_tool_calls(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return FakeResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)

    provider = OpenAIProvider(api_key="key", model="gpt-4o")
    messages = [Message(role="user", content="read a.txt")]
    tools = [ToolSpec(name="read_file", description="Read a file", parameters={"type": "object", "properties": {}})]

    result = provider.complete(messages=messages, tools=tools, system="sys")

    assert result.content == ""
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].arguments == {"path": "a.txt"}
    assert captured["json"]["messages"][0] == {"role": "system", "content": "sys"}
    assert captured["json"]["tools"][0]["function"]["name"] == "read_file"

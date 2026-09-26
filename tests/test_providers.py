import httpx

from quark.message import Message
from quark.providers.anthropic import AnthropicProvider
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

"""Images returned by MCP tools reach the model (front F, C-8)."""
import json
import sys
from pathlib import Path

from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.anthropic import _to_anthropic_messages
from quark.providers.base import CompletionResult, Provider
from quark.providers.bedrock import _to_converse_messages
from quark.providers.openai import _to_openai_messages
from quark.session import Session
from quark.tools.base import ToolRegistry
from quark.tools.evidence import FileEvidence
from quark.tools.mcp import load_mcp

FAKE_SERVER = str(Path(__file__).parent / "fake_mcp_server.py")
PNG = {"media_type": "image/png", "data": "iVBORw0KGgo="}


class RecordingProvider(Provider):
    name = "fake"

    def __init__(self, responses, images=True):
        super().__init__(api_key="fake", model="fake-model")
        self.responses = list(responses)
        self.supports_images = images
        self.seen: list[list[Message]] = []

    def complete(self, messages, tools, system, on_delta=None):
        self.seen.append(list(messages))
        return self.responses.pop(0)


def _agent_with_picture_tool(tmp_path, monkeypatch, images=True):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}}))
    manager = load_mcp(config, "auto", FileEvidence())
    call = ToolCall(id="c1", name="mcp__local__picture", arguments={})
    provider = RecordingProvider(
        [CompletionResult(content="", tool_calls=[call]), CompletionResult(content="It is red.")], images=images
    )
    agent = Agent(provider=provider, tools=ToolRegistry(manager.tools), session=Session("img"))
    return agent, provider, manager


def test_mcp_image_reaches_a_model_that_accepts_images(tmp_path, monkeypatch):
    agent, provider, manager = _agent_with_picture_tool(tmp_path, monkeypatch)
    try:
        assert agent.step("what colour is the picture?") == "It is red."
    finally:
        manager.close()
    tool_msg = [m for m in provider.seen[1] if m.role == "tool"][0]
    assert tool_msg.content == "a red square\n[image 1 attached: image/png]"
    assert tool_msg.images[0]["media_type"] == "image/png"
    # It survives a save and reload of the session.
    reloaded = Session("img")
    assert [m for m in reloaded.messages if m.role == "tool"][0].images == tool_msg.images


def test_mcp_image_is_left_out_for_a_text_only_model(tmp_path, monkeypatch):
    agent, provider, manager = _agent_with_picture_tool(tmp_path, monkeypatch, images=False)
    try:
        agent.step("what colour is the picture?")
    finally:
        manager.close()
    tool_msg = [m for m in provider.seen[1] if m.role == "tool"][0]
    assert tool_msg.images == []
    assert "1 image(s) not shown: fake-model doesn't accept images" in tool_msg.content
    assert tool_msg.content.startswith("a red square\n[image 1, not attached: image/png]")


def _history():
    return [
        Message(role="user", content="look"),
        Message(
            role="assistant",
            tool_calls=[ToolCall(id="a", name="mcp__x__shot", arguments={}), ToolCall(id="b", name="echo", arguments={})],
        ),
        Message(role="tool", content="shot\n[image 1 attached: image/png]", tool_call_id="a", name="mcp__x__shot", images=[PNG]),
        Message(role="tool", content="echoed", tool_call_id="b", name="echo"),
        Message(role="assistant", content="Seen."),
    ]


def test_openai_sends_tool_images_as_a_user_message_after_the_tool_results():
    out = _to_openai_messages(_history(), "sys")
    roles = [m["role"] for m in out]
    assert roles == ["system", "user", "assistant", "tool", "tool", "user", "assistant"]
    assert out[3]["content"] == "shot\n[image 1 attached: image/png]"
    images = out[5]["content"]
    assert images[0] == {"type": "text", "text": "[Images returned by mcp__x__shot]"}
    assert images[1]["image_url"]["url"] == "data:image/png;base64,iVBORw0KGgo="


def test_anthropic_and_bedrock_put_the_image_inside_the_tool_result():
    out = _to_anthropic_messages(_history())
    result = out[2]["content"][0]
    assert result["tool_use_id"] == "a"
    assert result["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}
    assert out[2]["content"][1]["content"] == "echoed"

    converse = _to_converse_messages(_history())
    tool_result = converse[2]["content"][0]["toolResult"]
    assert tool_result["content"][1] == {"image": {"format": "png", "source": {"bytes": "iVBORw0KGgo="}}}

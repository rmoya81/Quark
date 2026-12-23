import base64
import json

import httpx
import pytest

from quark.agent import Agent
from quark.attachments import expand_with_images
from quark.commands import model_command
from quark.message import Message
from quark.providers.anthropic import AnthropicProvider, _to_anthropic_messages
from quark.providers.base import CompletionResult, Provider
from quark.providers.openai import OpenAIProvider, _to_openai_messages
from quark.session import Session
from quark.tools import default_registry
from quark.tools.base import ToolRegistry

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class _Stream:
    def __init__(self, lines):
        self.lines = lines
        self.is_error = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_lines(self):
        return iter(self.lines)


def _sse(*events):
    return [f"data: {json.dumps(e)}" for e in events] + ["data: [DONE]"]


def test_openai_reports_usage_and_reasoning(monkeypatch):
    lines = _sse(
        {"choices": [{"delta": {"reasoning_content": "hmm "}}]},
        {"choices": [{"delta": {"content": "hi"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 7}},
    )
    seen = {}

    def fake_stream(method, url, **kwargs):
        seen["payload"] = kwargs["json"]
        return _Stream(lines)

    monkeypatch.setattr("httpx.Client.stream", lambda self, *a, **k: (fake_stream)(*a, **k))
    provider = OpenAIProvider("k", "m")
    thoughts = []
    provider.on_reasoning = thoughts.append
    result = provider.complete([Message(role="user", content="x")], [], "sys")
    assert result.content == "hi" and result.usage == {"input": 120, "output": 7}
    assert thoughts == ["hmm "]
    assert seen["payload"]["stream_options"] == {"include_usage": True}


def test_openai_reports_prompt_cache_hits(monkeypatch):
    lines = _sse(
        {"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 800}}},
    )
    monkeypatch.setattr("httpx.Client.stream", lambda self, *a, **k: _Stream(lines))
    result = OpenAIProvider("k", "m").complete([Message(role="user", content="x")], [], "sys")
    assert result.usage == {"input": 1000, "output": 7, "cache_read": 800}


def test_anthropic_reports_usage(monkeypatch):
    class Anthropic(_Stream):
        def iter_lines(self):
            yield "event: message_start"
            yield 'data: {"message": {"usage": {"input_tokens": 50, "output_tokens": 1}}}'
            yield ""
            yield "event: content_block_delta"
            yield 'data: {"index": 0, "delta": {"type": "text_delta", "text": "ok"}}'
            yield ""
            yield "event: message_delta"
            yield 'data: {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}}'

    monkeypatch.setattr("httpx.Client.stream", lambda self, *a, **k: (lambda *a, **k: Anthropic([]))(*a, **k))
    result = AnthropicProvider("k", "m").complete([Message(role="user", content="x")], [], "sys")
    assert result.usage == {"input": 50, "output": 9}


def test_images_reach_both_provider_formats():
    msg = Message(role="user", content="look", images=[{"media_type": "image/png", "data": "QQ=="}])
    openai = _to_openai_messages([msg], "s")[1]["content"]
    assert openai[1]["image_url"]["url"] == "data:image/png;base64,QQ=="
    anthropic = _to_anthropic_messages([msg])[0]["content"]
    assert anthropic[0]["source"]["data"] == "QQ==" and anthropic[1]["text"] == "look"
    assert Message.from_dict(msg.to_dict()).images == msg.images


def test_expand_with_images(tmp_path):
    (tmp_path / "shot.png").write_bytes(PNG)
    (tmp_path / "notes.md").write_text("hello")
    tools = default_registry(workspace=tmp_path)
    text, images = expand_with_images("see @shot.png and @notes.md", tools)
    assert len(images) == 1 and images[0]["media_type"] == "image/png"
    assert "[Attached image @shot.png]" in text and "hello" in text
    text, images = expand_with_images("see @shot.png", tools, images_ok=False)
    assert images == [] and "doesn't accept images" in text


class _Scripted(Provider):
    name = "scripted"

    def __init__(self, results):
        super().__init__("k", "m")
        self.results = list(results)
        self.sent_images = []

    def complete(self, messages, tools, system, on_delta=None):
        self.sent_images.append([len(m.images) for m in messages])
        return self.results.pop(0)


def test_agent_sends_images_and_tracks_reported_usage(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    (tmp_path / "a.png").write_bytes(PNG)
    provider = _Scripted([CompletionResult(content="seen", usage={"input": 1000, "output": 50})])
    agent = Agent(provider, default_registry(workspace=tmp_path), Session("s"))
    assert agent.context_is_estimated()
    agent.step("describe @a.png")
    assert provider.sent_images[0] == [1]
    assert not agent.context_is_estimated() and agent.context_tokens() == 1050
    agent.session.append(Message(role="user", content="x" * 400))
    assert agent.context_tokens() == 1050 + 100
    agent.invalidate_usage()
    assert agent.context_is_estimated()


def test_text_only_model_gets_no_images(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    (tmp_path / "a.png").write_bytes(PNG)
    provider = _Scripted([CompletionResult(content="ok")])
    provider.supports_images = False
    Agent(provider, default_registry(workspace=tmp_path), Session("s")).step("see @a.png")
    assert provider.sent_images[0] == [0]


def test_openai_list_models(monkeypatch):
    payload = {"data": [
        {"id": "b", "context_length": 8000, "architecture": {"input_modalities": ["text"]}},
        {"id": "a"},
    ]}
    monkeypatch.setattr(
        "httpx.get", lambda url, **k: httpx.Response(200, json=payload, request=httpx.Request("GET", url))
    )
    assert OpenAIProvider("k", "m").list_models() == [
        {"id": "a"},
        {"id": "b", "context_window": 8000, "images": False},
    ]


def test_model_command_lists_and_switches(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    provider = _Scripted([])
    provider.list_models = lambda: [
        {"id": "small", "context_window": 8000, "images": False},
        {"id": "big", "context_window": 200000, "images": True},
    ]
    agent = Agent(provider, ToolRegistry(), Session("s"))
    models, text = model_command(agent, [], "")
    assert "1. small (8,000 tokens)" in text and len(models) == 2
    _, text = model_command(agent, models, "1")
    assert provider.model == "small" and provider.supports_images is False
    assert agent.compact_threshold < 8000 and "doesn't accept images" in text
    _, text = model_command(agent, models, "9")
    assert text.startswith("Error")
    _, text = model_command(agent, models, "custom-name")
    assert provider.model == "custom-name"


@pytest.mark.asyncio
async def test_tui_multiline_history_and_queue(tmp_path, monkeypatch):
    import threading

    from quark.tui import PromptArea, QuarkTUI

    release = threading.Event()
    seen = []

    class Slow(_Scripted):
        def complete(self, messages, tools, system, on_delta=None):
            seen.append(messages[-1].content)
            if len(seen) == 1:
                release.wait(5)
            return CompletionResult(content=f"re {len(seen)}")

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    agent = Agent(Slow([]), ToolRegistry(), Session("s"))
    app = QuarkTUI(agent=agent, provider_label="fake/m")
    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", PromptArea)
        await pilot.press("a", "ctrl+j", "b")
        assert prompt.text == "a\nb"
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert app._busy and seen == ["a\nb"]

        await pilot.press(*"second")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert app._queue == [("second", "build")] and len(app.query(".bubble.user")) == 1

        release.set()
        for _ in range(60):
            if not app._busy and len(seen) == 2:
                break
            await pilot.pause(0.1)
        assert seen == ["a\nb", "second"] and len(app.query(".bubble.user")) == 2

        await pilot.press("up")
        assert prompt.text == "second"
        await pilot.press("up")
        assert prompt.text == "a\nb"
        await pilot.press("down", "down")
        assert prompt.text == ""

"""Audio returned by MCP tools: heard by models that take audio, transcribed otherwise, or
said not heard (front 4 of the 2026-12-23 plan)."""
import json
import sys
from pathlib import Path

from quark import config
from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.anthropic import _to_anthropic_messages
from quark.providers.base import CompletionResult, Provider
from quark.providers.openai import _to_openai_messages
from quark.session import Session
from quark.tools.base import ToolRegistry
from quark.tools.evidence import FileEvidence
from quark.tools.mcp import MAX_RESULT_AUDIO, _format_result, load_mcp

FAKE_SERVER = str(Path(__file__).parent / "fake_mcp_server.py")
WAV = {"media_type": "audio/wav", "data": "UklGRiQAAABXQVZF"}


def test_mcp_audio_items_are_kept_within_limits():
    one = _format_result({"content": [{"type": "text", "text": "said:"}, {"type": "audio", "data": "UklG", "mimeType": "audio/x-wav"}]})
    assert one == "said:\n[audio 1 attached: audio/wav]"
    assert one.audio == [{"media_type": "audio/wav", "data": "UklG"}]
    many = _format_result({"content": [{"type": "audio", "data": "UklG", "mimeType": "audio/mpeg"}] * (MAX_RESULT_AUDIO + 1)})
    assert len(many.audio) == MAX_RESULT_AUDIO and many.endswith("clips per tool result]")
    blob = _format_result({"content": [{"type": "resource", "resource": {"uri": "file:///a.ogg", "mimeType": "audio/ogg", "blob": "T2dn"}}]})
    assert blob.audio == [{"media_type": "audio/ogg", "data": "T2dn"}]
    empty = _format_result({"content": [{"type": "audio", "data": "", "mimeType": "audio/wav"}]})
    assert empty.audio == [] and "without data" in empty


class RecordingProvider(Provider):
    name = "openai"

    def __init__(self, audio):
        super().__init__(api_key="fake", model="some-model")
        self.supports_audio = audio
        self.responses = [
            CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="mcp__local__speak", arguments={})]),
            CompletionResult(content="It says hello."),
        ]
        self.seen = []

    def complete(self, messages, tools, system, on_delta=None):
        self.seen.append(list(messages))
        return self.responses.pop(0)


def _run(tmp_path, monkeypatch, audio):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}}))
    manager = load_mcp(cfg, "auto", FileEvidence())
    provider = RecordingProvider(audio)
    agent = Agent(provider=provider, tools=ToolRegistry(manager.tools), session=Session("aud"))
    try:
        agent.step("what does it say?")
    finally:
        manager.close()
    return [m for m in provider.seen[1] if m.role == "tool"][0]


def test_a_model_that_hears_audio_gets_it(tmp_path, monkeypatch):
    tool_msg = _run(tmp_path, monkeypatch, audio=True)
    assert tool_msg.content == "a greeting\n[audio 1 attached: audio/wav]"
    assert tool_msg.audio[0]["media_type"] == "audio/wav"
    assert [m for m in Session("aud").messages if m.role == "tool"][0].audio == tool_msg.audio


def test_otherwise_it_is_transcribed_when_voice_notes_are_set_up(tmp_path, monkeypatch):
    from quark import voice

    heard = []

    def fake_transcribe(path):
        heard.append(Path(path).suffix)
        return voice.Transcript("hello there", "local", 0.1, 1.0)

    monkeypatch.setattr(voice, "ready", lambda: True)
    monkeypatch.setattr(voice, "transcribe", fake_transcribe)
    tool_msg = _run(tmp_path, monkeypatch, audio=False)
    assert tool_msg.audio == []
    assert tool_msg.content == "a greeting\n[audio 1, not attached: audio/wav]\n[audio 1, transcript (local): hello there]"
    assert heard == [".wav"]


def test_or_the_model_is_told_it_was_not_heard(tmp_path, monkeypatch):
    from quark import voice

    monkeypatch.setattr(voice, "ready", lambda: False)
    tool_msg = _run(tmp_path, monkeypatch, audio=False)
    assert tool_msg.audio == []
    assert "1 audio clip(s) not heard: some-model doesn't take audio" in tool_msg.content
    assert "[audio 1 attached" not in tool_msg.content
    assert "quark voice setup" in tool_msg.content


def test_openai_sends_tool_audio_as_input_audio_and_others_leave_it_out():
    history = [
        Message(role="user", content="listen"),
        Message(role="assistant", tool_calls=[ToolCall(id="a", name="mcp__x__speak", arguments={})]),
        Message(role="tool", content="[audio 1 attached: audio/wav]", tool_call_id="a", name="mcp__x__speak", audio=[WAV]),
        Message(role="assistant", content="Heard."),
    ]
    out = _to_openai_messages(history, "sys")
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "user", "assistant"]
    parts = out[4]["content"]
    assert parts[0] == {"type": "text", "text": "[Audio returned by mcp__x__speak]"}
    assert parts[1] == {"type": "input_audio", "input_audio": {"data": WAV["data"], "format": "wav"}}
    anthropic = _to_anthropic_messages(history)
    assert "input_audio" not in json.dumps(anthropic) and WAV["data"] not in json.dumps(anthropic)


def test_audio_setting(monkeypatch):
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    monkeypatch.delenv("QUARK_AUDIO", raising=False)
    assert config.resolve_audio(None, "gpt-4o-audio-preview") is True
    assert config.resolve_audio(None, "Qwen2.5-Omni-3B") is True
    assert config.resolve_audio(None, "gemini-2.5-flash") is True
    assert config.resolve_audio(None, "gpt-4o") is False
    assert config.resolve_audio("on", "llama3") is True
    assert config.resolve_audio("on", "claude", openai_compatible=False) is False
    monkeypatch.setattr(config, "load_saved_config", lambda: {"audio": False})
    assert config.resolve_audio(None, "gpt-audio") is False

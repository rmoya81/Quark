import json
import os
import stat

import httpx
import pytest

from quark import config
from quark.agent import TRUNCATED_TEXT, Agent
from quark.compact import maybe_compact, trim_old_tool_outputs
from quark.message import Message, ToolCall
from quark.providers.anthropic import AnthropicProvider, _to_anthropic_messages
from quark.providers.base import CompletionResult, Provider, ProviderError
from quark.providers.openai import OpenAIProvider
from quark.session import MemorySession, Session
from quark.tools import default_registry
from quark.tools.base import ToolRegistry


class _Stream:
    def __init__(self, lines, status=200, headers=None):
        self.lines = lines
        self.status_code = status
        self.headers = headers or {}
        self.is_error = status >= 400
        self.text = "boom"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        pass

    def raise_for_status(self):
        if self.is_error:
            raise httpx.HTTPStatusError("err", request=httpx.Request("POST", "http://x"), response=httpx.Response(self.status_code))

    def iter_lines(self):
        return iter(self.lines)


def _sequence(monkeypatch, responses):
    calls = []

    def fake(self, method, url, **kwargs):
        calls.append(kwargs.get("json"))
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(httpx.Client, "stream", fake)
    monkeypatch.setattr("quark.providers.base.MAX_RETRY_DELAY", 0.0)
    return calls


OK_OPENAI = ['data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}', "data: [DONE]"]


def test_retries_transient_statuses_and_connection_errors(monkeypatch):
    calls = _sequence(
        monkeypatch,
        [_Stream([], 529, {"retry-after": "0"}), httpx.ConnectError("down"), _Stream(OK_OPENAI)],
    )
    result = OpenAIProvider("k", "m").complete([Message(role="user", content="x")], [], "s")
    assert result.content == "hi" and len(calls) == 3


def test_gives_up_after_max_attempts(monkeypatch):
    _sequence(monkeypatch, [_Stream([], 503, {"retry-after": "0"}) for _ in range(4)])
    with pytest.raises(ProviderError, match="503"):
        OpenAIProvider("k", "m").complete([Message(role="user", content="x")], [], "s")


def test_client_errors_are_not_retried(monkeypatch):
    calls = _sequence(monkeypatch, [_Stream([], 400)])
    with pytest.raises(httpx.HTTPStatusError):
        OpenAIProvider("k", "m").complete([Message(role="user", content="x")], [], "s")
    assert len(calls) == 1


def test_anthropic_error_event_mid_stream_is_raised_not_saved(monkeypatch):
    lines = [
        "event: content_block_delta",
        'data: {"index":0,"delta":{"type":"text_delta","text":"I will now refactor the bil"}}',
        "",
        "event: error",
        'data: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}',
    ]
    _sequence(monkeypatch, [_Stream(lines)])
    with pytest.raises(ProviderError, match="Overloaded"):
        AnthropicProvider("k", "m").complete([Message(role="user", content="x")], [], "s", on_delta=lambda t: None)


def test_anthropic_error_event_before_output_is_retried(monkeypatch):
    error = ["event: error", 'data: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}']
    ok = ["event: content_block_delta", 'data: {"index":0,"delta":{"type":"text_delta","text":"done"}}']
    calls = _sequence(monkeypatch, [_Stream(error), _Stream(ok)])
    result = AnthropicProvider("k", "m").complete([Message(role="user", content="x")], [], "s")
    assert result.content == "done" and len(calls) == 2


def test_openai_error_chunk_is_raised(monkeypatch):
    _sequence(monkeypatch, [_Stream(['data: {"choices":[{"delta":{"content":"Partial ans"}}]}', 'data: {"error":{"message":"model crashed"}}'])])
    with pytest.raises(ProviderError, match="model crashed"):
        OpenAIProvider("k", "m").complete([Message(role="user", content="x")], [], "s", on_delta=lambda t: None)


def test_anthropic_payload_caches_and_marks_errors(monkeypatch):
    calls = _sequence(monkeypatch, [_Stream([])])
    provider = AnthropicProvider("k", "m")
    provider.complete([Message(role="user", content="x")], [], "s")
    assert calls[0]["cache_control"] == {"type": "ephemeral"}
    assert calls[0]["max_tokens"] == 32_000
    converted = _to_anthropic_messages(
        [
            Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file", arguments={})]),
            Message(role="tool", content="Error: nope", tool_call_id="1", name="read_file"),
        ]
    )
    assert converted[1]["content"][0]["is_error"] is True


def test_max_tokens_option_reaches_both_providers(monkeypatch):
    calls = _sequence(monkeypatch, [_Stream([]), _Stream(["data: [DONE]"])])
    anthropic, openai = AnthropicProvider("k", "m"), OpenAIProvider("k", "m")
    anthropic.max_tokens = openai.max_tokens = 1000
    anthropic.complete([Message(role="user", content="x")], [], "s")
    openai.complete([Message(role="user", content="x")], [], "s")
    assert calls[0]["max_tokens"] == 1000 and calls[1]["max_tokens"] == 1000
    monkeypatch.setenv("QUARK_MAX_TOKENS", "64000")
    assert config.resolve_max_tokens() == 64000


class _Script(Provider):
    name = "script"

    def __init__(self, results):
        super().__init__("k", "m")
        self.results = list(results)

    def complete(self, messages, tools, system, on_delta=None):
        return self.results.pop(0)


def test_truncated_tool_calls_are_not_run(tmp_path):
    big = ToolCall(id="1", name="write_file", arguments={"path": "a.txt", "content": "half"})
    provider = _Script(
        [CompletionResult(content="", tool_calls=[big], stop_reason="max_tokens"), CompletionResult(content="ok")]
    )
    agent = Agent(provider, default_registry(workspace=tmp_path), MemorySession())
    assert agent.step("write it") == "ok"
    assert not (tmp_path / "a.txt").exists()
    assert "output token limit" in agent.session.messages[2].content


def test_truncated_text_is_marked(tmp_path):
    agent = Agent(_Script([CompletionResult(content="partial", stop_reason="length")]), ToolRegistry(), MemorySession())
    assert agent.step("hi").endswith(TRUNCATED_TEXT)


def test_shell_does_not_inherit_provider_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("QUARK_TEST_VISIBLE", "yes")
    env_file = tmp_path / "env"
    env_file.write_text("MY_LOADED_TOKEN=abc123\n")
    monkeypatch.delenv("MY_LOADED_TOKEN", raising=False)
    config.load_dotenv(env_file)
    try:
        registry = default_registry(workspace=tmp_path, allow_shell=True, shell_auto=True)
        out = registry.execute("run_shell", {"command": "env"})
    finally:
        os.environ.pop("MY_LOADED_TOKEN", None)
        config.LOADED_ENV_NAMES.discard("MY_LOADED_TOKEN")
    assert "sk-ant-secret" not in out and "abc123" not in out
    assert "QUARK_TEST_VISIBLE=yes" in out


def test_sessions_are_per_workspace_atomic_and_private(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    a = Session("default", workspace=tmp_path / "a")
    a.append(Message(role="user", content="from a"))
    a.save()
    assert Session("default", workspace=tmp_path / "b").messages == []
    assert Session("default", workspace=tmp_path / "a").messages[0].content == "from a"
    # Windows' os.chmod only flips the read-only attribute, not POSIX mode
    # bits, so the exact mode isn't preserved there the way it is on POSIX.
    if os.name != "nt":
        assert stat.S_IMODE(a.path.stat().st_mode) == 0o600
    assert Session.list_sessions(tmp_path / "a") == ["default"]
    with pytest.raises(ValueError):
        Session("../../evil")


def test_corrupt_session_is_set_aside(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    (tmp_path / "default.json").write_text("{not json")
    session = Session("default")
    assert session.messages == [] and (tmp_path / "default.corrupt.json").exists()


def test_compaction_keeps_images_of_first_kept_message():
    image = {"media_type": "image/png", "data": "QQ=="}
    messages = []
    for i in range(6):
        messages.append(Message(role="user", content="x" * 4000, images=[image] if i == 4 else []))
        messages.append(Message(role="assistant", content="y" * 4000))
    provider = _Script([CompletionResult(content="summary")])
    compacted = maybe_compact(messages, provider, threshold=100, keep_recent_turns=2)
    assert compacted[0].images == [image]


def test_trimming_is_stable_once_trimmed():
    messages = [Message(role="tool", content="z" * 50_000, tool_call_id="1", name="read_file")] + [
        Message(role="user", content="u")
    ]
    once = trim_old_tool_outputs(messages, threshold=10, keep_last=1)
    twice = trim_old_tool_outputs(once, threshold=10, keep_last=1)
    assert once is not messages and twice is once


def test_ollama_context_is_detected_and_compaction_adjusts(monkeypatch):
    from quark.providers import get_provider

    provider = get_provider("ollama", api_key="", model="qwen3:8b")
    payload = {"models": [{"name": "qwen3:8b", "context_length": 4096}]}
    monkeypatch.setattr(
        httpx.Client, "get", lambda self, url, **k: httpx.Response(200, json=payload, request=httpx.Request("GET", url))
    )
    assert provider.server_context_window() == 4096
    provider.complete = lambda messages, tools, system, on_delta=None: CompletionResult(content="ok")
    agent = Agent(provider, ToolRegistry(), MemorySession(), compact_threshold=20_000)
    agent.step("hi")
    assert agent.compact_threshold < 4096
    notices = agent.pop_notices()
    assert len(notices) == 1 and "OLLAMA_CONTEXT_LENGTH" in notices[0]
    assert get_provider("openai", api_key="k", model="m").server_context_window() is None


def test_read_file_limit(tmp_path):
    (tmp_path / "a.txt").write_text("".join(f"{i}\n" for i in range(100)))
    out = default_registry(workspace=tmp_path).execute("read_file", {"path": "a.txt", "offset": 10, "limit": 5})
    assert out.startswith("9\n10\n11\n12\n13") and "offset=15" in out


def test_session_messages_are_forward_and_backward_compatible():
    message = Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a"})])
    assert "invalid_arguments" not in message.to_dict()["tool_calls"][0]
    data = message.to_dict()
    data["tool_calls"][0]["added_later"] = True
    assert Message.from_dict(data).tool_calls[0].arguments == {"path": "a"}

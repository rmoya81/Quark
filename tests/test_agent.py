from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools import default_registry
from quark.tools.base import Tool, ToolRegistry


class EchoTool(Tool):
    name = "echo"
    description = "Echo input back."
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    def run(self, text: str) -> str:
        return f"echoed: {text}"


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(api_key="fake", model="fake")
        self._responses = list(responses)

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result


def make_session(tmp_path, monkeypatch, name="agent-test") -> Session:
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    return Session(name)


def test_agent_returns_text_without_tools(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider([CompletionResult(content="hello back")])
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    reply = agent.step("hi")

    assert reply == "hello back"
    assert session.messages[0].role == "user"
    assert session.messages[-1].role == "assistant"


def test_agent_executes_tool_then_answers(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    tool_call = ToolCall(id="call-1", name="echo", arguments={"text": "ping"})
    provider = FakeProvider(
        [
            CompletionResult(content="", tool_calls=[tool_call]),
            CompletionResult(content="done"),
        ]
    )
    agent = Agent(provider=provider, tools=ToolRegistry([EchoTool()]), session=session)

    reply = agent.step("use the tool")

    assert reply == "done"
    tool_messages = [m for m in session.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0].content == "echoed: ping"


def test_agent_step_forwards_on_delta_to_provider(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch, name="stream-test")
    provider = FakeProvider([CompletionResult(content="streamed reply")])
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    seen = []
    reply = agent.step("hi", on_delta=seen.append)

    assert reply == "streamed reply"
    assert seen == ["streamed reply"]


def test_agent_persists_session(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch, name="persisted")
    provider = FakeProvider([CompletionResult(content="ok")])
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    agent.step("hi")

    reloaded = Session("persisted")
    assert [m.content for m in reloaded.messages] == ["hi", "ok"]


class RecordingProvider(Provider):
    name = "fake"

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(api_key="fake", model="fake")
        self._responses = list(responses)
        self.seen_tool_names: list[set[str]] = []

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        self.seen_tool_names.append({t.name for t in tools})
        return self._responses.pop(0)


def test_agent_unlocks_tools_progressively(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch, name="progressive")
    registry = default_registry(workspace=tmp_path, progressive=True)

    unlock_call = ToolCall(id="call-1", name="request_more_tools", arguments={})
    write_call = ToolCall(
        id="call-2", name="write_file", arguments={"path": "note.txt", "content": "hi"}
    )
    provider = RecordingProvider(
        [
            CompletionResult(content="", tool_calls=[unlock_call]),
            CompletionResult(content="", tool_calls=[write_call]),
            CompletionResult(content="done"),
        ]
    )
    agent = Agent(provider=provider, tools=registry, session=session)

    reply = agent.step("create note.txt with 'hi'")

    assert reply == "done"
    assert provider.seen_tool_names[0] == {"read_file", "list_dir", "search_files", "request_more_tools"}
    assert provider.seen_tool_names[1] == {
        "read_file",
        "list_dir",
        "search_files",
        "write_file",
        "edit_file",
        "delete_file",
    }
    assert (tmp_path / "note.txt").read_text() == "hi"


class ModeRecordingProvider(FakeProvider):
    def __init__(self, responses):
        super().__init__(responses)
        self.calls = []

    def complete(self, messages, tools, system, on_delta=None):
        self.calls.append({"tools": [t.name for t in tools], "system": system})
        return super().complete(messages, tools, system, on_delta)


def test_plan_mode_offers_only_read_only_tools(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    provider = ModeRecordingProvider([CompletionResult(content="plan")])
    tools = default_registry(workspace=tmp_path, allow_shell=True)
    agent = Agent(provider=provider, tools=tools, session=session, mode="plan")

    agent.step("how would you fix it?")

    assert set(provider.calls[0]["tools"]) == {"read_file", "list_dir", "search_files"}
    assert "Plan mode" in provider.calls[0]["system"]


def test_plan_mode_blocks_tools_outside_its_catalog(tmp_path, monkeypatch):
    target = tmp_path / "a.txt"
    target.write_text("hello\n")
    session = make_session(tmp_path, monkeypatch)
    calls = [
        ToolCall(id="r", name="read_file", arguments={"path": "a.txt"}),
        ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "bye"}),
    ]
    provider = FakeProvider([CompletionResult(content="", tool_calls=calls), CompletionResult(content="ok")])
    agent = Agent(provider=provider, tools=default_registry(workspace=tmp_path), session=session, mode="plan")

    agent.step("change it")

    assert target.read_text() == "hello\n"
    tool_outputs = [m.content for m in session.messages if m.role == "tool"]
    assert tool_outputs[1] == "Error: write_file is not available in Plan mode"


def test_build_mode_keeps_full_catalog_and_toggle_switches(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    provider = ModeRecordingProvider([CompletionResult(content="a"), CompletionResult(content="b")])
    agent = Agent(provider=provider, tools=default_registry(workspace=tmp_path), session=session)

    agent.step("one")
    assert agent.toggle_mode() == "plan"
    agent.step("two")

    assert "write_file" in provider.calls[0]["tools"]
    assert "Plan mode" not in provider.calls[0]["system"]
    assert "write_file" not in provider.calls[1]["tools"]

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

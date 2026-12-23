"""With --progressive-tools every process starts with the topics locked. A conversation that
already unlocked some (another front end, an earlier run) keeps them, a call to a locked tool
unlocks it, and old "unknown tool" errors don't convince the model it has no shell."""

from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools import default_registry
from quark.tools.approval import approve_all


class Recorder(Provider):
    name = "rec"

    def __init__(self, results):
        super().__init__(api_key="x", model="rec")
        self.results = list(results)
        self.systems, self.tool_names = [], []

    def complete(self, messages, tools, system, on_delta=None):
        self.systems.append(system)
        self.tool_names.append({t.name for t in tools})
        return self.results.pop(0)


def _registry(tmp_path, allow_shell=True):
    return default_registry(workspace=tmp_path, progressive=True, allow_shell=allow_shell, shell_confirm=approve_all)


def _history_with_shell(session):
    session.append(Message(role="user", content="run date"))
    session.append(Message(role="assistant", content="", tool_calls=[ToolCall(id="1", name="request_tools", arguments={"topic": "shell"})]))
    session.append(Message(role="tool", content="Unlocked (shell): run_shell.", tool_call_id="1", name="request_tools"))
    session.append(Message(role="assistant", content="", tool_calls=[ToolCall(id="2", name="run_shell", arguments={"command": "date"})]))
    session.append(Message(role="tool", content="Mon\n[exit code 0]", tool_call_id="2", name="run_shell"))
    session.append(Message(role="assistant", content="It's Monday."))


def test_reopening_a_conversation_unlocks_what_it_already_used(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    session = Session("strata")
    _history_with_shell(session)
    provider = Recorder([CompletionResult(content="ok")])
    agent = Agent(provider=provider, tools=_registry(tmp_path), session=session)
    assert agent.tools.get("run_shell") is None
    agent.step("again")
    assert "run_shell" in provider.tool_names[0]
    assert "write_file" not in provider.tool_names[0]  # only what the conversation used


def test_restoring_never_adds_a_shell_the_run_does_not_allow(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    session = Session("strata")
    _history_with_shell(session)
    provider = Recorder([CompletionResult(content="ok")])
    agent = Agent(provider=provider, tools=_registry(tmp_path, allow_shell=False), session=session)
    agent.step("again")
    assert "run_shell" not in provider.tool_names[0]
    assert "unknown tool" in agent.tools.execute("run_shell", {"command": "date"})


def test_calling_a_locked_tool_unlocks_it_and_runs_it(tmp_path):
    registry = _registry(tmp_path)
    (tmp_path / "x.txt").write_text("hi")
    result = registry.execute("run_shell", {"command": "cat x.txt"})
    assert "hi" in result and "[exit code 0]" in result
    assert registry.get("run_shell") is not None
    assert "Already unlocked (shell): run_shell" in registry.execute("request_tools", {"topic": "shell"})
    assert "run_shell is already available" in registry.execute("request_tools", {"topic": "run_shell"})


def test_request_tools_takes_several_topics_and_tool_names(tmp_path):
    registry = _registry(tmp_path)
    out = registry.execute("request_tools", {"topics": ["files", "web_search"]})
    assert "Unlocked (files)" in out and "Unlocked (web)" in out
    out = registry.execute("request_tools", {"topic": "shell"})
    assert "Unlocked (shell)" in out
    # Everything unlocked: the index left the tool list, but a late request still gets an answer.
    assert registry.get("request_tools") is None
    assert "Already unlocked (files)" in registry.execute("request_tools", {"topic": "files"})
    assert "Unknown topic 'bogus'" in registry.execute("request_tools", {"topic": "bogus"})


def test_plan_mode_still_refuses_a_locked_editing_tool(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    provider = Recorder(
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "a.txt", "content": "x"})]),
            CompletionResult(content="done"),
        ]
    )
    agent = Agent(provider=provider, tools=_registry(tmp_path), session=Session("p"), mode="plan")
    agent.step("write a.txt")
    assert not (tmp_path / "a.txt").exists()
    assert "not available in Plan mode" in agent.session.messages[2].content


def test_old_unknown_tool_errors_get_a_note_with_the_tools_available_now(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    session = Session("strata")
    session.append(Message(role="user", content="run date"))
    session.append(Message(role="assistant", content="", tool_calls=[ToolCall(id="1", name="run_shell", arguments={"command": "date"})]))
    session.append(Message(role="tool", content="Error: unknown tool 'run_shell'", tool_call_id="1", name="run_shell"))
    session.append(Message(role="assistant", content="I have no shell in this session."))
    provider = Recorder([CompletionResult(content="ok")])
    agent = Agent(provider=provider, tools=_registry(tmp_path), session=session)
    agent.step("run date")
    assert "run_shell" in provider.tool_names[0]  # the failed call shows it wanted the shell
    assert "Tools you have right now:" in provider.systems[0] and "run_shell" in provider.systems[0]
    assert "no longer holds" in provider.systems[0]
    fresh = Recorder([CompletionResult(content="ok")])
    Agent(provider=fresh, tools=_registry(tmp_path), session=Session("clean")).step("hi")
    assert "Tools you have right now" not in fresh.systems[0]

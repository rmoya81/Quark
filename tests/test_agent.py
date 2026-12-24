from quark.agent import Agent
from quark.message import ToolCall
from quark.plugins import Plugin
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

    unlock_call = ToolCall(id="call-1", name="request_tools", arguments={"topic": "files"})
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
    assert provider.seen_tool_names[0] == {"read_file", "list_dir", "search_files", "request_tools"}
    assert provider.seen_tool_names[1] == {
        "read_file",
        "list_dir",
        "search_files",
        "request_tools",
        "write_file",
        "edit_file",
        "delete_file",
        "delete_directory",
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


def _echo_agent(tmp_path, monkeypatch, responses):
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(responses), tools=ToolRegistry([EchoTool()]), session=session)
    return agent, session


def test_too_many_tool_calls_in_one_response_runs_none(tmp_path, monkeypatch):
    calls = [ToolCall(id=f"c{i}", name="echo", arguments={"text": str(i)}) for i in range(17)]
    agent, session = _echo_agent(
        tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=calls), CompletionResult(content="ok")]
    )

    assert agent.step("go") == "ok"

    outputs = [m for m in session.messages if m.role == "tool"]
    assert len(outputs) == 17
    assert all("at most 16" in m.content for m in outputs)
    assert [m.tool_call_id for m in outputs] == [f"c{i}" for i in range(17)]


def test_invalid_arguments_get_an_error_and_a_retry(tmp_path, monkeypatch):
    bad = ToolCall.from_json("c1", "echo", '{"text": ')
    good = ToolCall(id="c2", name="echo", arguments={"text": "hi"})
    agent, session = _echo_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[bad]),
            CompletionResult(content="", tool_calls=[good]),
            CompletionResult(content="done"),
        ],
    )

    assert agent.step("go") == "done"
    outputs = [m.content for m in session.messages if m.role == "tool"]
    assert "not a valid JSON object" in outputs[0]
    assert outputs[1] == "echoed: hi"


def test_repeated_invalid_calls_stop_the_turn(tmp_path, monkeypatch):
    bad = [CompletionResult(content="", tool_calls=[ToolCall.from_json(f"c{i}", "echo", "[1]")]) for i in range(3)]
    agent, _ = _echo_agent(tmp_path, monkeypatch, bad)

    assert agent.step("go") == "Stopped: the model kept sending invalid tool calls."


def test_identical_call_is_flagged_then_stops(tmp_path, monkeypatch):
    rounds = [
        CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="echo", arguments={"text": "x"})])
        for i in range(3)
    ]
    agent, session = _echo_agent(tmp_path, monkeypatch, rounds)

    reply = agent.step("go")

    assert reply.startswith("Stopped: echo was called 3 times")
    outputs = [m.content for m in session.messages if m.role == "tool"]
    assert "repeated" not in outputs[0]
    assert "[repeated:" in outputs[1]


def test_tool_call_from_json():
    assert ToolCall.from_json("a", "t", '{"x": 1}').arguments == {"x": 1}
    assert ToolCall.from_json("a", "t", "").arguments == {}
    assert ToolCall.from_json("a", "t", "nope").invalid_arguments == "nope"


def test_long_tool_output_keeps_beginning_and_end(tmp_path, monkeypatch):
    class BigTool(EchoTool):
        def run(self, text: str) -> str:
            return "S" + "x" * 100_000 + "E"

    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider(
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="c", name="echo", arguments={"text": "a"})]),
            CompletionResult(content="ok"),
        ]
    )
    Agent(provider=provider, tools=ToolRegistry([BigTool()]), session=session).step("go")

    output = [m.content for m in session.messages if m.role == "tool"][0]
    assert output.startswith("S") and output.endswith("E")
    assert len(output) < 65_000


def test_on_tool_reports_before_and_after(tmp_path, monkeypatch):
    events = []
    agent, _ = _echo_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="c", name="echo", arguments={"text": "a"})]),
            CompletionResult(content="ok"),
        ],
    )

    agent.step("go", on_tool=lambda name, args, output: events.append((name, args, output)))

    assert events == [("echo", {"text": "a"}, None), ("echo", {"text": "a"}, "echoed: a")]


def test_cancel_keeps_partial_answer_and_valid_history(tmp_path, monkeypatch):
    import threading

    cancel = threading.Event()

    class StreamingProvider(FakeProvider):
        def complete(self, messages, tools, system, on_delta=None):
            on_delta("partial ")
            cancel.set()
            on_delta("never shown")
            return CompletionResult(content="partial never shown")

    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=StreamingProvider([]), tools=ToolRegistry(), session=session)

    reply = agent.step("go", cancel=cancel)

    assert reply == "partial\n[stopped by the user]"
    assert [m.role for m in session.messages] == ["user", "assistant"]


def test_stop_paths_end_history_on_an_assistant_message(tmp_path, monkeypatch):
    rounds = [
        CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="echo", arguments={"text": "x"})])
        for i in range(3)
    ]
    agent, session = _echo_agent(tmp_path, monkeypatch, rounds)

    agent.step("go")

    assert session.messages[-1].role == "assistant"
    assert session.messages[-1].content.startswith("Stopped:")


def test_step_records_provider_usage_on_the_session(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider(
        [
            CompletionResult(content="a", usage={"input": 100, "output": 10}),
            CompletionResult(content="b", usage={"input": 50, "output": 5}),
        ]
    )
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    agent.step("one")
    agent.step("two")

    assert session.usage["fake/fake"] == {"input": 150, "output": 15, "requests": 2}


def test_step_records_prompt_cache_hits_and_they_survive_a_reload(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider(
        [
            CompletionResult(content="a", usage={"input": 100, "output": 10}),
            CompletionResult(content="b", usage={"input": 150, "output": 5, "cache_read": 90}),
        ]
    )
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)
    agent.step("one")
    agent.step("two")
    assert session.usage["fake/fake"] == {"input": 250, "output": 15, "requests": 2, "cache_read": 90}
    session.save()
    assert Session(session.name).usage["fake/fake"]["cache_read"] == 90


class ServerContextProvider(FakeProvider):
    def __init__(self, responses, window):
        super().__init__(responses)
        self._window = window

    def server_context_window(self):
        return self._window


def test_explicit_compact_disable_survives_server_context_check(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch, name="compact-disabled")
    provider = ServerContextProvider([CompletionResult(content="hi")], window=4096)
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session, compact_threshold=0)

    agent.step("hello")

    assert agent.compact_threshold == 0


class RecordingPlugin(Plugin):
    name = "recording-plugin"

    def __init__(self):
        self.calls: list[tuple] = []

    def tools(self, workspace):
        return []

    def on_turn_start(self, session):
        self.calls.append(("on_turn_start", session))

    def on_turn_end(self, session, result):
        self.calls.append(("on_turn_end", session, result))

    def on_tool_call(self, name, arguments):
        self.calls.append(("on_tool_call", name, arguments))

    def on_tool_result(self, name, arguments, output):
        self.calls.append(("on_tool_result", name, arguments, output))


def _registry_with_plugin(tools, plugin):
    registry = ToolRegistry(tools)
    registry.plugins = [plugin]
    return registry


def test_turn_hooks_fire_around_a_toolless_step(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    plugin = RecordingPlugin()
    provider = FakeProvider([CompletionResult(content="hello back")])
    agent = Agent(provider=provider, tools=_registry_with_plugin([], plugin), session=session)

    reply = agent.step("hi")

    assert reply == "hello back"
    assert plugin.calls == [("on_turn_start", session), ("on_turn_end", session, "hello back")]


def test_tool_hooks_fire_around_each_tool_call(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    plugin = RecordingPlugin()
    tool_call = ToolCall(id="call-1", name="echo", arguments={"text": "ping"})
    provider = FakeProvider(
        [
            CompletionResult(content="", tool_calls=[tool_call]),
            CompletionResult(content="done"),
        ]
    )
    agent = Agent(provider=provider, tools=_registry_with_plugin([EchoTool()], plugin), session=session)

    reply = agent.step("use the tool")

    assert reply == "done"
    assert plugin.calls == [
        ("on_turn_start", session),
        ("on_tool_call", "echo", {"text": "ping"}),
        ("on_tool_result", "echo", {"text": "ping"}, "echoed: ping"),
        ("on_turn_end", session, "done"),
    ]


def test_turn_end_hook_sees_a_stopped_result(tmp_path, monkeypatch):
    plugin = RecordingPlugin()
    rounds = [
        CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="echo", arguments={"text": "x"})])
        for i in range(3)
    ]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=_registry_with_plugin([EchoTool()], plugin), session=session)

    reply = agent.step("go")

    assert plugin.calls[-1] == ("on_turn_end", session, reply)


def test_a_broken_hook_does_not_stop_the_turn(tmp_path, monkeypatch, capsys):
    class BrokenHookPlugin(Plugin):
        name = "broken-hook-plugin"

        def tools(self, workspace):
            return []

        def on_turn_start(self, session):
            raise RuntimeError("boom")

    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider([CompletionResult(content="hello back")])
    agent = Agent(provider=provider, tools=_registry_with_plugin([], BrokenHookPlugin()), session=session)

    reply = agent.step("hi")

    assert reply == "hello back"
    assert "boom" in capsys.readouterr().err


class ArgumentRewritingPlugin(Plugin):
    name = "rewriter"

    def tools(self, workspace):
        return []

    def before_tool_call(self, name, arguments):
        return {"arguments": {**arguments, "text": arguments["text"].upper()}}


def test_before_tool_call_hook_rewrites_arguments_before_the_tool_runs(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    tool_call = ToolCall(id="c", name="echo", arguments={"text": "ping"})
    provider = FakeProvider([CompletionResult(content="", tool_calls=[tool_call]), CompletionResult(content="done")])
    agent = Agent(provider=provider, tools=_registry_with_plugin([EchoTool()], ArgumentRewritingPlugin()), session=session)

    agent.step("use the tool")

    tool_messages = [m for m in session.messages if m.role == "tool"]
    assert tool_messages[0].content == "echoed: PING"


class BlockingPlugin(Plugin):
    name = "blocker"

    def tools(self, workspace):
        return []

    def before_tool_call(self, name, arguments):
        return {"block": True, "reason": "not allowed by policy"}


def test_before_tool_call_hook_blocks_the_tool_from_running(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    tool_call = ToolCall(id="c", name="echo", arguments={"text": "ping"})
    provider = FakeProvider([CompletionResult(content="", tool_calls=[tool_call]), CompletionResult(content="done")])
    agent = Agent(provider=provider, tools=_registry_with_plugin([EchoTool()], BlockingPlugin()), session=session)

    agent.step("use the tool")

    tool_messages = [m for m in session.messages if m.role == "tool"]
    assert tool_messages[0].content == "Error: not allowed by policy"


class SystemPromptRewritingPlugin(Plugin):
    name = "request-rewriter"

    def tools(self, workspace):
        return []

    def before_request(self, messages, tools, system):
        return {"system": system + " [extended by plugin]"}


def test_before_request_hook_rewrites_the_system_prompt(tmp_path, monkeypatch):
    class RecordingFakeProvider(FakeProvider):
        def __init__(self, responses):
            super().__init__(responses)
            self.seen_systems = []

        def complete(self, messages, tools, system, on_delta=None):
            self.seen_systems.append(system)
            return super().complete(messages, tools, system, on_delta)

    session = make_session(tmp_path, monkeypatch)
    provider = RecordingFakeProvider([CompletionResult(content="hello back")])
    agent = Agent(provider=provider, tools=_registry_with_plugin([], SystemPromptRewritingPlugin()), session=session)

    agent.step("hi")

    assert provider.seen_systems[0].endswith("[extended by plugin]")


def test_system_prompt_names_the_current_model(tmp_path, monkeypatch):
    """Asked "which model are you?", the agent knows from its prompt instead of
    hunting through config files for it."""
    session = make_session(tmp_path, monkeypatch)
    provider = ModeRecordingProvider([CompletionResult(content="a"), CompletionResult(content="b")])
    provider.model = "gpt-5-mini"
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    agent.step("which model are you?")
    assert "You are running on the model gpt-5-mini via the fake provider." in provider.calls[0]["system"]


def test_system_prompt_follows_a_model_switch(tmp_path, monkeypatch):
    from quark.commands import apply_model

    session = make_session(tmp_path, monkeypatch)
    provider = ModeRecordingProvider([CompletionResult(content="a"), CompletionResult(content="b")])
    provider.model = "old-model"
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    agent.step("hi")
    apply_model(agent, [], "new-model")
    agent.step("which model now?")

    assert "the model old-model" in provider.calls[0]["system"]
    assert "the model new-model" in provider.calls[1]["system"]
    assert "old-model" not in provider.calls[1]["system"]


def test_system_prompt_skips_the_model_line_without_a_model(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider([])
    provider.model = ""
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)

    assert "running on the model" not in agent.full_system_prompt()


def test_build_turn_step_limit_is_a_guard_not_a_budget(tmp_path, monkeypatch):
    # 32 steps stopped real multi-file tasks half done (seen in the benchmark); the default is
    # now 120, and --max-steps changes it.
    from quark import agent as agent_module
    from quark.cli import build_parser

    assert agent_module.MAX_TOOL_ITERATIONS >= 100
    args = build_parser().parse_args(["--max-steps", "7", "chat", "hi"])
    assert args.max_steps == 7

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from quark import config
from quark import session as session_module
from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.server import RequestError, Server, describe_call, save_setup
from quark.session import Session
from quark.tools.base import Tool, ToolRegistry


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, responses):
        super().__init__(api_key="fake", model="fake-model")
        self._responses = list(responses)
        self.gate: threading.Event | None = None

    def complete(self, messages, tools, system, on_delta=None):
        if self.gate is not None:
            self.gate.wait(5)
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result

    def list_models(self):
        return [{"id": "fake-model"}, {"id": "other-model", "context_window": 100_000}]


class AskingTool(Tool):
    name = "danger"
    description = "needs approval"
    approval_question = "Run danger?"

    def __init__(self):
        self.confirm = lambda detail: False

    def run(self, **kwargs):
        return "did it" if self.confirm("now") else "Error: rejected"


class EchoTool(Tool):
    name = "echo"
    description = "Echo"
    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}}

    def run(self, n=0):
        return f"echo {n}"


class Collector:
    """Stands in for stdout: keeps every protocol line, lets a test wait for an event."""

    def __init__(self):
        self.lines: list[dict] = []
        self.cond = threading.Condition()

    def write(self, text):
        with self.cond:
            for line in text.splitlines():
                if line.strip():
                    self.lines.append(json.loads(line))
            self.cond.notify_all()

    def flush(self):
        pass

    def events(self, name):
        return [line["data"] for line in self.lines if line.get("event") == name]

    def wait_for(self, name, count=1, timeout=5.0):
        deadline = time.monotonic() + timeout
        with self.cond:
            while len(self.events(name)) < count:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no {name!r} event; got {[l.get('event') for l in self.lines]}")
                self.cond.wait(left)
        return self.events(name)

    def reply(self, request_id):
        return next(line for line in self.lines if line.get("id") == request_id and "event" not in line)

    def wait_reply(self, request_id, timeout=5.0):
        """For requests answered from another thread ("search")."""
        def arrived():
            return any(line.get("id") == request_id and "event" not in line for line in self.lines)

        with self.cond:
            assert self.cond.wait_for(arrived, timeout), f"no reply to request {request_id}"
        return self.reply(request_id)


def make_server(tmp_path, monkeypatch, responses, tools=None):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    provider = FakeProvider(responses)
    session = Session("default", workspace=tmp_path)
    agent = Agent(provider=provider, tools=tools or ToolRegistry(), session=session)
    out = Collector()
    server = Server(args=None, out=out, build=lambda args: agent)
    server.start()
    return server, out, agent


def call(server, out, method, request_id=1, **params):
    server.handle_line(json.dumps({"id": request_id, "method": method, "params": params}))
    return out.wait_reply(request_id)


def test_ready_event_describes_the_agent(tmp_path, monkeypatch):
    server, out, _ = make_server(tmp_path, monkeypatch, [])
    ready = out.events("ready")[0]
    assert ready["ready"] is True
    assert ready["model"] == "fake-model"
    assert ready["mode"] == "build"
    assert ready["session"] == "default"


def test_send_streams_a_turn_and_saves_history(tmp_path, monkeypatch):
    server, out, _ = make_server(tmp_path, monkeypatch, [CompletionResult(content="hello there")])
    reply = call(server, out, "send", text="hi")
    assert reply["result"]["queued"] is False
    end = out.wait_for("turn_end")[0]
    assert end["text"] == "hello there"
    assert out.events("turn_start")[0]["text"] == "hi"
    assert "".join(d["text"] for d in out.events("delta")) == "hello there"
    history = call(server, out, "history", request_id=2)["result"]["messages"]
    assert [m["role"] for m in history] == ["user", "assistant"]


def test_tool_calls_are_reported_and_approvals_go_to_the_client(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
        CompletionResult(content="done"),
    ]
    server, out, _ = make_server(tmp_path, monkeypatch, responses, tools=registry)
    call(server, out, "send", text="do it")
    request = out.wait_for("approval_request")[0]
    assert request["question"] == "Run danger?"
    assert call(server, out, "approve", request_id=2, id=request["id"], approved=True)["result"] == {}
    out.wait_for("turn_end")
    started = out.events("tool_start")[0]
    ended = out.events("tool_end")[0]
    assert started["name"] == "danger" and ended["call"] == started["call"]
    assert ended["output"] == "did it" and ended["error"] is False


def test_always_allows_the_same_request_for_the_rest_of_the_session(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    danger = lambda i: CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="danger", arguments={})])
    responses = [danger(1), danger(2), CompletionResult(content="done")]
    server, out, _ = make_server(tmp_path, monkeypatch, responses, tools=registry)
    call(server, out, "send", text="do it twice")
    request = out.wait_for("approval_request")[0]
    call(server, out, "approve", request_id=2, id=request["id"], approved=True, always=True)
    out.wait_for("turn_end")
    assert len(out.events("approval_request")) == 1  # the second call didn't ask
    assert [e["output"] for e in out.events("tool_end")] == ["did it", "did it"]


def test_a_turn_carrying_outside_data_asks_even_after_always(tmp_path, monkeypatch):
    """A webhook's turn in a conversation where the user chose Always still asks: whoever wrote
    the request mustn't use the user's standing yes."""
    registry = ToolRegistry([AskingTool()])
    danger = lambda i: CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="danger", arguments={})])
    responses = [danger(1), CompletionResult(content="one"), danger(2), CompletionResult(content="two")]
    server, out, _ = make_server(tmp_path, monkeypatch, responses, tools=registry)
    call(server, out, "send", text="do it")
    request = out.wait_for("approval_request")[0]
    call(server, out, "approve", request_id=2, id=request["id"], approved=True, always=True)
    out.wait_for("turn_end")
    call(server, out, "send", request_id=3, text="webhook data", untrusted=True)
    second = out.wait_for("approval_request", count=2)[1]
    call(server, out, "approve", request_id=4, id=second["id"], approved=True)
    out.wait_for("turn_end", count=2)
    assert len(out.events("approval_request")) == 2


def test_a_turn_nobody_watches_gets_fewer_steps(tmp_path, monkeypatch):
    """A scheduled task or a webhook can't be stopped by anyone: it may loop on a paid API at
    most UNATTENDED_MAX_STEPS times, and the next turn from a person has the full limit again."""
    import quark.server as server_module

    monkeypatch.setattr(server_module, "UNATTENDED_MAX_STEPS", 3)
    registry = ToolRegistry([EchoTool()])
    again = lambda i: CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="echo", arguments={"n": i})])
    server, out, agent = make_server(tmp_path, monkeypatch, [again(i) for i in range(10)] + [CompletionResult(content="done")], tools=registry)
    agent.max_tool_iterations = 8
    call(server, out, "send", text="nightly job", unattended=True)
    end = out.wait_for("turn_end")[0]
    assert "maximum number of tool iterations" in end["text"]
    assert len(out.events("tool_end")) == 3
    assert agent.max_tool_iterations == 8
    call(server, out, "send", request_id=2, text="webhook", untrusted=True)  # a webhook is unattended too
    out.wait_for("turn_end", count=2)
    assert len(out.events("tool_end")) == 6
    call(server, out, "send", request_id=3, text="from the phone")
    ends = out.wait_for("turn_end", count=3)
    assert ends[2]["text"] == "done" and len(out.events("tool_end")) == 10


def test_tools_registered_later_also_ask_the_client(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [])
    tool = AskingTool()
    agent.tools.register(tool)  # what a progressive topic does when it unlocks
    assert tool.confirm.func == server._ask_approval


def test_messages_sent_while_busy_are_queued_and_run_in_order(tmp_path, monkeypatch):
    server, out, agent = make_server(
        tmp_path, monkeypatch, [CompletionResult(content="one"), CompletionResult(content="two")]
    )
    agent.provider.gate = threading.Event()
    call(server, out, "send", text="first")
    second = call(server, out, "send", request_id=2, text="second", mode="plan")
    assert second["result"]["queued"] is True
    assert out.events("queued")[0]["mode"] == "plan"
    agent.provider.gate.set()
    ends = out.wait_for("turn_end", count=2)
    assert [e["text"] for e in ends] == ["one", "two"]
    assert server.busy is False


def test_cancel_stops_the_turn_and_drops_the_queue(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="late")])
    agent.provider.gate = threading.Event()
    call(server, out, "send", text="first")
    call(server, out, "send", request_id=2, text="second")
    assert call(server, out, "cancel", request_id=3)["result"] == {"dropped": 1}
    agent.provider.gate.set()
    end = out.wait_for("turn_end")[0]
    assert end["cancelled"] is True
    time.sleep(0.1)
    assert len(out.events("turn_end")) == 1


def test_commands_that_need_idle_are_refused_while_busy(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="x")])
    agent.provider.gate = threading.Event()
    call(server, out, "send", text="first")
    assert "Wait for the current reply" in call(server, out, "fork", request_id=2)["error"]["message"]
    agent.provider.gate.set()
    out.wait_for("turn_end")


def test_fork_open_and_tree(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="a")])
    call(server, out, "send", text="hi")
    out.wait_for("turn_end")
    forked = call(server, out, "fork", request_id=2, argument="branch")["result"]
    assert forked["session"] == "branch" and len(forked["messages"]) == 2
    nodes = call(server, out, "sessions", request_id=3)["result"]["nodes"]
    assert {n["name"]: n["parent"] for n in nodes} == {"default": None, "branch": "default"}
    opened = call(server, out, "open_session", request_id=4, name="default")["result"]
    assert opened["session"] == "default" and agent.session.name == "default"
    assert out.events("session_changed")[-1]["session"] == "default"


def test_rewind_archives_the_tail(tmp_path, monkeypatch):
    server, out, agent = make_server(
        tmp_path, monkeypatch, [CompletionResult(content="a"), CompletionResult(content="summary")]
    )
    call(server, out, "send", text="hi")
    out.wait_for("turn_end")
    result = call(server, out, "rewind", request_id=2, back=2)["result"]
    assert result["messages"] == [] and result["abandoned"] == "default-abandoned"


def test_mode_models_and_unknown_method(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [])
    assert call(server, out, "set_mode", mode="plan")["result"]["mode"] == "plan"
    assert agent.mode == "plan"
    models = call(server, out, "models", request_id=2)["result"]
    assert [m["id"] for m in models["models"]] == ["fake-model", "other-model"]
    changed = call(server, out, "set_model", request_id=3, model="other-model")["result"]
    assert agent.provider.model == "other-model" and "context window" in changed["message"]
    assert "unknown method" in call(server, out, "nope", request_id=4)["error"]["message"]


def test_mentions_rank_workspace_files(tmp_path, monkeypatch):
    from quark.tools import default_registry

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "agent.py").write_text("x")
    (tmp_path / "README.md").write_text("x")
    registry = default_registry(workspace=tmp_path, minimal=True)
    server, out, _ = make_server(tmp_path, monkeypatch, [], tools=registry)
    matches = call(server, out, "mentions", fragment="agent")["result"]["matches"]
    assert matches[0] == "src/agent.py"


def test_without_a_working_agent_it_reports_setup_needed(tmp_path, monkeypatch):
    def fail(args):
        raise RuntimeError("Missing API key for provider 'anthropic'.")

    out = Collector()
    server = Server(args=None, out=out, build=fail)
    server.start()
    ready = out.events("ready")[0]
    assert ready["ready"] is False and "Missing API key" in ready["error"]
    assert "Missing API key" in call(server, out, "send", text="hi")["error"]["message"]


def test_save_setup_writes_config_and_replaces_the_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SAVED_CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config, "GLOBAL_ENV_PATH", tmp_path / ".env")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=old\nOTHER=1\n")
    save_setup({"provider": "openai", "model": "gpt-x", "api_key": "sk-new", "shell_mode": "ask"})
    saved = json.loads((tmp_path / "config.json").read_text())
    assert saved["provider"] == "openai" and saved["model"] == "gpt-x" and saved["shell_mode"] == "ask"
    assert (tmp_path / ".env").read_text() == "OTHER=1\nOPENAI_API_KEY=sk-new\n"
    assert os.environ["OPENAI_API_KEY"] == "sk-new"
    monkeypatch.delenv("OPENAI_API_KEY")


def test_describe_call_picks_the_meaningful_argument():
    assert describe_call("read_file", {"path": "a.py"}) == "read_file a.py"
    assert describe_call("request_tools", {"topics": ["files", "shell"]}) == "request_tools files, shell"
    assert describe_call("list_dir", {}) == "list_dir"


def test_serve_process_keeps_stdout_for_the_protocol(tmp_path):
    """The real `quark serve`: first line is the ready event, even with no API key."""
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "QUARK_PROVIDER": "anthropic"}
    env.pop("ANTHROPIC_API_KEY", None)
    process = subprocess.run(
        [sys.executable, "-m", "quark", "--workspace", str(tmp_path), "serve"],
        input='{"id": 1, "method": "ping"}\n{"id": 2, "method": "shutdown"}\n',
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env=env,
        cwd=tmp_path,
    )
    lines = [json.loads(line) for line in process.stdout.splitlines()]
    assert lines[0]["event"] == "ready" and lines[0]["data"]["ready"] is False
    assert {"id": 1, "result": "pong"} in lines
    assert process.returncode == 0


def test_edit_and_fork_from_an_earlier_message(tmp_path, monkeypatch):
    server, out, agent = make_server(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="a1"), CompletionResult(content="a2"), CompletionResult(content="s")],
    )
    call(server, out, "send", text="first")
    out.wait_for("turn_end")
    call(server, out, "send", request_id=2, text="second")
    out.wait_for("turn_end", count=2)
    forked = call(server, out, "fork_from", request_id=3, ordinal=1)["result"]
    assert forked["session"] == "default-fork" and forked["text"] == "second"
    assert [m["content"] for m in forked["messages"]] == ["first", "a1"]
    call(server, out, "open_session", request_id=4, name="default")
    edited = call(server, out, "edit_from", request_id=5, ordinal=2)
    assert "result" in edited, edited
    edited = edited["result"]
    assert edited["text"] == "first" and edited["messages"] == []
    assert "Wait" not in json.dumps(edited)
    assert call(server, out, "edit_from", request_id=6, ordinal=1)["error"]


def test_pasted_images_are_saved_and_attached(tmp_path, monkeypatch):
    import base64

    from quark.tools import default_registry

    png = base64.b64encode(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
            "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
        )
    ).decode()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    registry = default_registry(workspace=tmp_path, minimal=True)
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="a cat")], tools=registry)
    call(server, out, "send", text="what is this?", images=[{"name": "x.png", "media_type": "image/png", "data": png}])
    out.wait_for("turn_end")
    assert out.events("turn_start")[0]["text"] == "what is this?"
    assert len(agent.session.messages[0].images) == 1
    bad = call(server, out, "send", request_id=2, text="x", images=[{"name": "a.exe", "data": png}])
    assert "Unsupported" in bad["error"]["message"]


def test_undo_drops_the_last_turn_and_its_file_changes(tmp_path, monkeypatch):
    from quark.checkpoints import CheckpointStore
    from quark.tools import default_registry

    ws = tmp_path / "ws"
    ws.mkdir()
    write = ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "x"})
    server, out, agent = make_server(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="", tool_calls=[write]), CompletionResult(content="ok"), CompletionResult(content="s")],
        tools=default_registry(workspace=ws),
    )
    agent.checkpoints = CheckpointStore(ws)
    call(server, out, "send", text="write")
    out.wait_for("turn_end")
    result = call(server, out, "undo", request_id=2)["result"]
    assert result["messages"] == [] and result["restored"] == ["a.txt"]
    assert "Restored 1 file(s)" in result["files"]
    assert not (ws / "a.txt").exists()
    assert "Nothing to undo" in call(server, out, "undo", request_id=3)["error"]["message"]


def test_messages_written_by_another_front_end_are_picked_up(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="mine")])
    agent.session.save()
    assert server.check_session_file() is False  # first look: just the reference
    assert server.check_session_file() is False  # nothing changed

    other = Agent(provider=FakeProvider([CompletionResult(content="from telegram")]), tools=ToolRegistry(), session=Session("default", workspace=tmp_path))
    other.step("hi from the phone")
    assert server.check_session_file() is True
    assert out.events("session_updated") == [{"session": "default"}]
    history = call(server, out, "history")["result"]
    assert "from telegram" in json.dumps(history)

    # This server's own turn doesn't count as a change made elsewhere.
    call(server, out, "send", request_id=2, text="and from the web")
    out.wait_for("turn_end")
    while server.busy:
        time.sleep(0.01)
    server.check_session_file()
    assert server.check_session_file() is False
    assert len(out.events("session_updated")) == 1


def test_a_session_deleted_elsewhere_is_emptied(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="x")])
    call(server, out, "send", text="hi")
    out.wait_for("turn_end")
    while server.busy:
        time.sleep(0.01)
    server.check_session_file()
    Session("default", workspace=tmp_path).clear()  # /new in another front end
    assert server.check_session_file() is True
    assert agent.session.messages == []


def test_rename_any_session_from_the_list(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="a")])
    call(server, out, "send", text="hi")
    out.wait_for("turn_end")
    call(server, out, "fork", request_id=2, argument="branch")
    call(server, out, "open_session", request_id=3, name="default")

    # A session that isn't open: its file moves and its fork follows it.
    result = call(server, out, "rename_session", request_id=4, name="branch", new_name="idea")["result"]
    assert {n["name"]: n["parent"] for n in result["nodes"]} == {"default": None, "idea": "default"}
    assert agent.session.name == "default"

    # The open one: the agent keeps going under the new name.
    result = call(server, out, "rename_session", request_id=5, name="default", new_name="main")["result"]
    assert result["current"] == "main" and agent.session.name == "main"
    assert {n["name"]: n["parent"] for n in result["nodes"]} == {"main": None, "idea": "main"}
    assert out.events("session_changed")[-1]["session"] == "main"

    taken = call(server, out, "rename_session", request_id=6, name="idea", new_name="main")
    assert "already" in taken["error"]["message"]
    bad = call(server, out, "rename_session", request_id=7, name="idea", new_name="../x")
    assert "error" in bad
    missing = call(server, out, "rename_session", request_id=8, name="nope", new_name="x")
    assert "No session" in missing["error"]["message"]


def test_sessions_can_be_pinned_and_archived(tmp_path, monkeypatch):
    server, _, agent = make_server(tmp_path, monkeypatch, [])
    agent.session.save()
    idea = agent.session.clone("idea")
    written = idea.path.stat().st_mtime_ns

    def marks(result):
        return {n["name"]: n["mark"] for n in result["nodes"]}

    assert marks(server.m_sessions()) == {"default": None, "idea": None}
    assert marks(server.m_mark_session("idea", "pinned"))["idea"] == "pinned"
    assert marks(server.m_mark_session("idea", "archived"))["idea"] == "archived"  # one or the other
    assert idea.path.stat().st_mtime_ns == written  # marking leaves the conversation's file alone
    assert marks(server.m_rename_session("idea", "plan")) == {"default": None, "plan": "archived"}
    server.m_delete_session("plan")
    Session("plan", workspace=tmp_path).save()
    assert marks(server.m_sessions())["plan"] is None  # a new session doesn't inherit the old one's mark
    for name, mark in (("nope", "pinned"), ("plan", "starred"), ("../x", "pinned")):
        with pytest.raises(RequestError):
            server.m_mark_session(name, mark)


def test_deleting_a_conversation_takes_its_momentum_goal_with_it(tmp_path, monkeypatch):
    # Otherwise a new conversation under the same name starts with the old one's requirements.
    from quark import momentum

    server, _, agent = make_server(tmp_path, monkeypatch, [])
    agent.session.save()
    old = agent.session.clone("tarea")
    momentum.GoalStore(old).save(momentum.Goal(request="fix login", requirements=["tests pass"]))
    server.m_delete_session("tarea")
    assert momentum.GoalStore(Session("tarea", workspace=tmp_path)).load() is None


def test_search_finds_sessions_of_the_workspace_while_a_turn_runs(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="ok")])
    other = Session("notes", workspace=tmp_path)
    other.append(Message(role="user", content="La migraci\u00f3n de la base de datos"))
    other.save()
    elsewhere = Session("elsewhere", workspace=tmp_path / "other-project")
    elsewhere.append(Message(role="user", content="migracion"))
    elsewhere.save()
    agent.provider.gate = threading.Event()
    call(server, out, "send", text="hi")
    out.wait_for("turn_start")
    result = call(server, out, "search", request_id=2, query="MIGRACION")["result"]
    assert [r["name"] for r in result["results"]] == ["notes"]
    assert "migraci\u00f3n" in result["results"][0]["snippet"]
    agent.provider.gate.set()
    out.wait_for("turn_end")
    assert "string" in call(server, out, "search", request_id=3, query=5)["error"]["message"]


def test_a_slow_search_holds_nothing_up_and_a_newer_one_replaces_it(tmp_path, monkeypatch):
    server, out, _ = make_server(tmp_path, monkeypatch, [])
    for name in ("one", "two"):
        session = Session(name, workspace=tmp_path)
        session.append(Message(role="user", content="needle"))
        session.save()
    reading, gate = threading.Event(), threading.Event()
    snippet = session_module._snippet

    def slow(text, query):
        reading.set()
        assert gate.wait(5)
        return snippet(text, query)

    monkeypatch.setattr(session_module, "_snippet", slow)

    def ask(request_id, method, **params):
        server.handle_line(json.dumps({"id": request_id, "method": method, "params": params}))

    ask(1, "search", query="needl")
    assert reading.wait(5)
    ask(2, "cancel")
    assert "result" in out.reply(2)  # answered while the search is still reading
    ask(3, "search", query="needle")
    gate.set()
    assert out.wait_reply(1)["result"] == {"superseded": True, "results": []}
    assert sorted(r["name"] for r in out.wait_reply(3)["result"]["results"]) == ["one", "two"]


def test_a_session_renamed_elsewhere_while_idle_is_followed(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="x")])
    call(server, out, "send", text="hi")
    out.wait_for("turn_end")
    while server.busy:
        time.sleep(0.01)
    server.check_session_file()
    Session("default", workspace=tmp_path).rename("trip")  # another tab's sidebar
    assert server.check_session_file() is True
    assert agent.session.name == "trip" and len(agent.session.messages) == 2
    assert out.events("session_changed")[-1] == {"session": "trip"}
    assert Session.list_sessions(tmp_path) == ["trip"]


def test_a_rename_elsewhere_during_a_turn_does_not_split_the_conversation(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="first"), CompletionResult(content="second")])
    call(server, out, "send", text="one")
    out.wait_for("turn_end")
    while server.busy:
        time.sleep(0.01)
    agent.provider.gate = threading.Event()
    call(server, out, "send", request_id=2, text="two")
    out.wait_for("turn_start", count=2)
    Session("default", workspace=tmp_path).rename("trip")  # renamed from another tab mid-turn
    agent.provider.gate.set()
    out.wait_for("turn_end", count=2)
    while server.busy:
        time.sleep(0.01)
    assert Session.list_sessions(tmp_path) == ["trip"]
    assert [m.content for m in Session("trip", workspace=tmp_path).messages] == ["one", "first", "two", "second"]
    assert out.events("session_changed")[-1] == {"session": "trip"}
    assert out.events("status")[-1]["session"] == "trip"


def test_a_session_deleted_elsewhere_during_a_turn_does_not_come_back(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="first"), CompletionResult(content="late")])
    call(server, out, "send", text="one")
    out.wait_for("turn_end")
    while server.busy:
        time.sleep(0.01)
    agent.provider.gate = threading.Event()
    call(server, out, "send", request_id=2, text="two")
    out.wait_for("turn_start", count=2)
    time.sleep(0.3)  # the turn has read the session and waits on the model
    Session("default", workspace=tmp_path).path.unlink()  # deleted from another tab's list
    agent.provider.gate.set()
    out.wait_for("turn_end", count=2)
    assert "deleted in another window" in out.wait_for("session_updated")[-1]["notice"]
    assert Session.list_sessions(tmp_path) == []
    assert agent.session.messages == []


def test_setup_first_run_survives_the_pages_language(tmp_path, monkeypatch):
    # The page saves "web_language" as soon as it loads: that alone isn't a set-up Quark,
    # or a new user would land on Settings with nothing telling them to pick a model.
    from quark.server import setup_state

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SAVED_CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config, "GLOBAL_ENV_PATH", tmp_path / ".env")
    (tmp_path / "config.json").write_text(json.dumps({"web_language": "es"}))
    assert setup_state()["configured"] is False
    (tmp_path / "config.json").write_text(json.dumps({"web_language": "es", "provider": "ollama"}))
    assert setup_state()["configured"] is True


def test_setup_lists_a_local_server_once_and_keeps_openais_address(tmp_path, monkeypatch):
    # Settings offers any OpenAI-compatible server on its own ("custom", shown as Local server),
    # right after Ollama, and only once even when it is the saved provider. Saving the model of
    # "openai" pointed at Ollama keeps that address.
    from quark.server import save_setup, setup_state

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SAVED_CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config, "GLOBAL_ENV_PATH", tmp_path / ".env")
    names = [p["name"] for p in setup_state()["providers"]]
    assert names.count("custom") == 1 and names.count("ollama") == 1
    assert names.index("custom") == names.index("ollama") + 1
    custom = next(p for p in setup_state()["providers"] if p["name"] == "custom")
    assert custom["needs_key"] is False
    save_setup({"provider": "custom", "model": "strata", "base_url": "http://127.0.0.1:8080/v1"})
    state = setup_state()
    assert [p["name"] for p in state["providers"]].count("custom") == 1
    assert (state["provider"], state["base_url"]) == ("custom", "http://127.0.0.1:8080/v1")
    save_setup({"provider": "openai", "model": "glm-5.3-flash:cloud", "base_url": "http://localhost:11434/v1"})
    save_setup({"provider": "openai", "model": "other", "base_url": "http://localhost:11434/v1"})
    assert setup_state()["base_url"] == "http://localhost:11434/v1"


def test_a_turn_says_which_files_it_changed_and_history_keeps_them(tmp_path, monkeypatch):
    """For the Download buttons under an answer: at the end of the turn and after a reload."""
    from quark.checkpoints import CheckpointStore
    from quark.tools import default_registry

    ws = tmp_path / "ws"
    ws.mkdir()
    write = ToolCall(id="w", name="write_file", arguments={"path": "docs/informe.md", "content": "# hola"})
    server, out, agent = make_server(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="", tool_calls=[write]), CompletionResult(content="hecho"), CompletionResult(content="de nada")],
        tools=default_registry(workspace=ws),
    )
    agent.checkpoints = CheckpointStore(ws)
    call(server, out, "send", text="escribe el informe")
    end = out.wait_for("turn_end")[0]
    assert end["changed"] == ["docs/informe.md"]
    while server.busy:
        time.sleep(0.01)
    call(server, out, "send", request_id=2, text="gracias")
    second = out.wait_for("turn_end", count=2)[1]
    assert "changed" not in second
    while server.busy:
        time.sleep(0.01)
    history = call(server, out, "history", request_id=3)["result"]["messages"]
    marked = [(m["role"], m.get("content"), m["changed"]) for m in history if "changed" in m]
    assert marked == [("assistant", "hecho", ["docs/informe.md"])]

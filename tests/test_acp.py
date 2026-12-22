import argparse
import base64
import json
import threading
import time
from pathlib import Path

from quark.acp import AcpServer, mcp_servers_from_acp, title_from, uri_to_path
from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import Tool, ToolRegistry
from quark.tools.evidence import FileEvidence
from quark.tools.fs import ReadFileTool, WriteFileTool


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, responses):
        super().__init__(api_key="fake", model="fake-model")
        self._responses = list(responses)
        self.prompts: list[str] = []
        self.gate: threading.Event | None = None

    def complete(self, messages, tools, system, on_delta=None):
        user = [m for m in messages if m.role == "user"]
        if user:
            self.prompts.append(user[-1].content)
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
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        self.confirm = lambda detail: False

    def run(self, **kwargs):
        return "did it" if self.confirm("rm -rf build") else "Error: rejected"


class Wire:
    """Stands in for stdout: every JSON-RPC message the agent sends."""

    def __init__(self):
        self.messages: list[dict] = []
        self.cond = threading.Condition()

    def write(self, text):
        with self.cond:
            for line in text.splitlines():
                if line.strip():
                    self.messages.append(json.loads(line))
            self.cond.notify_all()

    def flush(self):
        pass

    def wait(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                found = [m for m in self.messages if predicate(m)]
                if found:
                    return found[0]
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"not found; got {self.messages}")
                self.cond.wait(left)

    def reply(self, request_id):
        return self.wait(lambda m: m.get("id") == request_id and "method" not in m)

    def updates(self, kind=None):
        found = [m["params"]["update"] for m in self.messages if m.get("method") == "session/update"]
        return [u for u in found if kind is None or u["sessionUpdate"] == kind]


def make(tmp_path, monkeypatch, responses, tools=None, capabilities=None):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    provider = FakeProvider(responses)
    built: list[argparse.Namespace] = []

    def build(args):
        built.append(args)
        workspace = Path(args.workspace)
        registry = tools(workspace) if tools else ToolRegistry()
        return Agent(provider=provider, tools=registry, session=Session(args.session, workspace=workspace))

    wire = Wire()
    server = AcpServer(argparse.Namespace(workspace=None, session="default"), wire, build=build)
    send(server, wire, "initialize", 0, protocolVersion=1, clientCapabilities=capabilities or {})
    return server, wire, provider, built


def send(server, wire, method, request_id, **params):
    server.handle_line(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}))
    return wire.reply(request_id)


def new_session(server, wire, cwd, request_id=1, **extra):
    reply = send(server, wire, "session/new", request_id, cwd=str(cwd), mcpServers=[], **extra)
    return reply["result"]["sessionId"], reply


def test_initialize_advertises_capabilities(tmp_path, monkeypatch):
    server, wire, _, _ = make(tmp_path, monkeypatch, [])
    result = wire.reply(0)["result"]
    assert result["protocolVersion"] == 1
    caps = result["agentCapabilities"]
    assert caps["loadSession"] is True
    assert caps["promptCapabilities"]["image"] is True
    assert caps["promptCapabilities"]["embeddedContext"] is True
    assert set(caps["sessionCapabilities"]) == {"list", "resume", "close"}
    assert result["agentInfo"]["name"] == "quark"
    assert result["authMethods"] == []


def test_terminal_auth_is_offered_when_the_client_can_run_it(tmp_path, monkeypatch):
    server, wire, _, _ = make(tmp_path, monkeypatch, [], capabilities={"auth": {"terminal": True}})
    methods = wire.reply(0)["result"]["authMethods"]
    assert methods[0]["type"] == "terminal" and methods[0]["args"] == ["init"]


def test_unknown_method_and_bad_json(tmp_path, monkeypatch):
    server, wire, _, _ = make(tmp_path, monkeypatch, [])
    assert send(server, wire, "nope", 5)["error"]["code"] == -32601
    server.handle_line("{not json")
    assert wire.wait(lambda m: m.get("error", {}).get("code") == -32700)


def test_new_session_builds_an_agent_for_the_cwd(tmp_path, monkeypatch):
    server, wire, _, built = make(tmp_path, monkeypatch, [])
    session_id, reply = new_session(server, wire, tmp_path)
    assert session_id.startswith("acp-")
    assert built[0].workspace == str(tmp_path.resolve()) and built[0].session == session_id
    result = reply["result"]
    assert result["modes"]["currentModeId"] == "build"
    assert {m["id"] for m in result["modes"]["availableModes"]} == {"build", "plan", "momentum"}
    assert {o["id"] for o in result["configOptions"]} == {"mode", "model"}
    commands = wire.wait(lambda m: m.get("params", {}).get("update", {}).get("sessionUpdate") == "available_commands_update")
    names = [c["name"] for c in commands["params"]["update"]["availableCommands"]]
    assert "compact" in names and "init" in names
    # The provider's model list arrives afterwards as a config update.
    update = wire.wait(lambda m: m.get("params", {}).get("update", {}).get("sessionUpdate") == "config_option_update")
    model = next(o for o in update["params"]["update"]["configOptions"] if o["id"] == "model")
    assert [o["value"] for o in model["options"]] == ["fake-model", "other-model"]


def test_relative_cwd_is_rejected(tmp_path, monkeypatch):
    server, wire, _, _ = make(tmp_path, monkeypatch, [])
    reply = send(server, wire, "session/new", 1, cwd="relative/dir", mcpServers=[])
    assert reply["error"]["code"] == -32602


def test_build_failure_asks_for_setup(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")

    def build(args):
        raise RuntimeError("No API key for anthropic.")

    wire = Wire()
    server = AcpServer(argparse.Namespace(), wire, build=build)
    reply = send(server, wire, "session/new", 1, cwd=str(tmp_path), mcpServers=[])
    assert reply["error"]["code"] == -32000
    assert "quark init" in reply["error"]["message"]


def test_prompt_streams_and_ends_the_turn(tmp_path, monkeypatch):
    server, wire, provider, _ = make(tmp_path, monkeypatch, [CompletionResult(content="hello there")])
    session_id, _ = new_session(server, wire, tmp_path)
    reply = send(server, wire, "session/prompt", 2, sessionId=session_id, prompt=[{"type": "text", "text": "hi"}])
    assert reply["result"] == {"stopReason": "end_turn"}
    chunks = wire.updates("agent_message_chunk")
    assert "".join(c["content"]["text"] for c in chunks) == "hello there"
    assert wire.updates("session_info_update")[0]["title"] == "hi"
    usage = wire.updates("usage_update")[-1]
    assert usage["used"] > 0 and usage["size"] > 0
    assert provider.prompts == ["hi"]


def test_prompt_content_blocks(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("note body\n", encoding="utf-8")

    def tools(workspace):
        evidence = FileEvidence()
        return ToolRegistry([ReadFileTool(workspace, evidence)], evidence=evidence)

    server, wire, provider, _ = make(tmp_path, monkeypatch, [CompletionResult(content="ok")], tools=tools)
    session_id, _ = new_session(server, wire, tmp_path)
    pixel = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()
    prompt = [
        {"type": "text", "text": "look at"},
        {"type": "resource_link", "name": "notes.txt", "uri": (tmp_path / "notes.txt").as_uri()},
        {"type": "resource", "resource": {"uri": "file:///x/y.py", "text": "print(1)"}},
        {"type": "image", "mimeType": "image/png", "data": pixel},
    ]
    assert send(server, wire, "session/prompt", 2, sessionId=session_id, prompt=prompt)["result"]["stopReason"] == "end_turn"
    sent = provider.prompts[0]
    assert "look at" in sent and "note body" in sent
    assert '<context source="/x/y.py">' in sent and "print(1)" in sent


def test_tool_calls_with_diff_and_client_write(tmp_path, monkeypatch):
    def tools(workspace):
        evidence = FileEvidence()
        return ToolRegistry([WriteFileTool(workspace, evidence)], evidence=evidence)

    responses = [
        CompletionResult(
            content="", tool_calls=[ToolCall(id="c1", name="write_file", arguments={"path": "a.txt", "content": "new\n"})]
        ),
        CompletionResult(content="done"),
    ]
    server, wire, _, _ = make(
        tmp_path, monkeypatch, responses, tools=tools, capabilities={"fs": {"writeTextFile": True}}
    )
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "write"}]}})
    )
    write = wire.wait(lambda m: m.get("method") == "fs/write_text_file")
    assert write["params"]["path"] == str(tmp_path.resolve() / "a.txt")
    assert write["params"]["content"] == "new\n"
    # The editor writes the file, then answers.
    (tmp_path / "a.txt").write_text(write["params"]["content"], encoding="utf-8")
    server.handle_line(json.dumps({"jsonrpc": "2.0", "id": write["id"], "result": {}}))
    assert wire.reply(2)["result"]["stopReason"] == "end_turn"

    start = wire.updates("tool_call")[0]
    assert start["kind"] == "edit" and start["status"] == "in_progress"
    assert start["locations"] == [{"path": str(tmp_path.resolve() / "a.txt")}]
    end = wire.updates("tool_call_update")[0]
    assert end["toolCallId"] == start["toolCallId"] and end["status"] == "completed"
    assert end["content"][0] == {"type": "diff", "path": str(tmp_path.resolve() / "a.txt"), "oldText": None, "newText": "new\n"}


def test_client_write_refused_falls_back_to_disk(tmp_path, monkeypatch):
    def tools(workspace):
        evidence = FileEvidence()
        return ToolRegistry([WriteFileTool(workspace, evidence)], evidence=evidence)

    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="write_file", arguments={"path": "b.txt", "content": "x"})]),
        CompletionResult(content="done"),
    ]
    server, wire, _, _ = make(tmp_path, monkeypatch, responses, tools=tools, capabilities={"fs": {"writeTextFile": True}})
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "w"}]}})
    )
    write = wire.wait(lambda m: m.get("method") == "fs/write_text_file")
    server.handle_line(json.dumps({"jsonrpc": "2.0", "id": write["id"], "error": {"code": -32603, "message": "no"}}))
    assert wire.reply(2)["result"]["stopReason"] == "end_turn"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "x"


def run_danger(tmp_path, monkeypatch, answers):
    """A prompt whose tool asks for permission once per call, answered in order."""
    responses = []
    for n in range(len(answers)):
        responses.append(CompletionResult(content="", tool_calls=[ToolCall(id=f"c{n}", name="danger", arguments={})]))
    responses.append(CompletionResult(content="finished"))
    server, wire, _, _ = make(tmp_path, monkeypatch, responses, tools=lambda w: ToolRegistry([AskingTool()]))
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "go"}]}})
    )
    asked = []
    for answer in answers:
        if answer is None:
            continue
        request = wire.wait(lambda m: m.get("method") == "session/request_permission" and m["id"] not in asked)
        asked.append(request["id"])
        server.handle_line(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"outcome": answer}}))
    wire.reply(2)
    requests = [m for m in wire.messages if m.get("method") == "session/request_permission"]
    return wire, requests


def test_permission_allow_once_and_reject(tmp_path, monkeypatch):
    wire, requests = run_danger(
        tmp_path, monkeypatch, [{"outcome": "selected", "optionId": "allow"}, {"outcome": "selected", "optionId": "reject"}]
    )
    assert len(requests) == 2
    params = requests[0]["params"]
    assert {o["kind"] for o in params["options"]} == {"allow_once", "allow_always", "reject_once"}
    call_ids = [u["toolCallId"] for u in wire.updates("tool_call")]
    assert params["toolCall"]["toolCallId"] == call_ids[0]
    ends = wire.updates("tool_call_update")
    assert [e["status"] for e in ends] == ["completed", "failed"]


def test_permission_always_is_remembered_for_the_session(tmp_path, monkeypatch):
    wire, requests = run_danger(tmp_path, monkeypatch, [{"outcome": "selected", "optionId": "always"}, None])
    assert len(requests) == 1
    assert [e["status"] for e in wire.updates("tool_call_update")] == ["completed", "completed"]


def test_cancel_during_permission_returns_cancelled(tmp_path, monkeypatch):
    responses = [CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})])]
    server, wire, _, _ = make(tmp_path, monkeypatch, responses, tools=lambda w: ToolRegistry([AskingTool()]))
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "go"}]}})
    )
    wire.wait(lambda m: m.get("method") == "session/request_permission")
    server.handle_line(json.dumps({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}}))
    assert wire.reply(2)["result"]["stopReason"] == "cancelled"


def test_second_prompt_while_busy_is_refused(tmp_path, monkeypatch):
    server, wire, provider, _ = make(tmp_path, monkeypatch, [CompletionResult(content="one")])
    provider.gate = threading.Event()
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "a"}]}})
    )
    time.sleep(0.2)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "b"}]}})
    )
    assert wire.reply(3)["error"]["code"] == -32600
    provider.gate.set()
    assert wire.reply(2)["result"]["stopReason"] == "end_turn"


def test_modes_and_model_config(tmp_path, monkeypatch):
    server, wire, provider, _ = make(tmp_path, monkeypatch, [])
    session_id, _ = new_session(server, wire, tmp_path)
    assert send(server, wire, "session/set_mode", 2, sessionId=session_id, modeId="plan")["result"] == {}
    assert server.sessions[session_id].agent.mode == "plan"
    assert wire.updates("current_mode_update")[-1]["currentModeId"] == "plan"
    assert send(server, wire, "session/set_mode", 3, sessionId=session_id, modeId="yolo")["error"]["code"] == -32602
    result = send(server, wire, "session/set_config_option", 4, sessionId=session_id, configId="mode", value="build")["result"]
    assert next(o for o in result["configOptions"] if o["id"] == "mode")["currentValue"] == "build"
    wire.wait(lambda m: m.get("params", {}).get("update", {}).get("sessionUpdate") == "config_option_update")
    result = send(server, wire, "session/set_config_option", 5, sessionId=session_id, configId="model", value="other-model")["result"]
    assert provider.model == "other-model"
    assert next(o for o in result["configOptions"] if o["id"] == "model")["currentValue"] == "other-model"


def test_load_replays_history_and_list_finds_it(tmp_path, monkeypatch):
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
        CompletionResult(content="answer"),
    ]
    server, wire, _, _ = make(tmp_path, monkeypatch, responses, tools=lambda w: ToolRegistry([AskingTool()]))
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "question"}]}})
    )
    request = wire.wait(lambda m: m.get("method") == "session/request_permission")
    server.handle_line(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}}))
    wire.reply(2)

    listed = send(server, wire, "session/list", 3, cwd=str(tmp_path))["result"]["sessions"]
    assert listed[0]["sessionId"] == session_id and listed[0]["title"] == "question"
    assert listed[0]["updatedAt"].endswith("Z")

    # A fresh connection (e.g. the editor restarted) loads it back.
    server2, wire2, _, _ = make(tmp_path, monkeypatch, [], tools=lambda w: ToolRegistry([AskingTool()]))
    reply = send(server2, wire2, "session/load", 1, sessionId=session_id, cwd=str(tmp_path), mcpServers=[])
    assert "modes" in reply["result"]
    kinds = [u["sessionUpdate"] for u in wire2.updates()]
    assert kinds[:4] == ["user_message_chunk", "tool_call", "agent_message_chunk", "available_commands_update"] or kinds[:3] == [
        "user_message_chunk",
        "tool_call",
        "agent_message_chunk",
    ]
    assert wire2.updates("tool_call")[0]["status"] == "completed"
    missing = send(server2, wire2, "session/load", 2, sessionId="nope", cwd=str(tmp_path), mcpServers=[])
    assert missing["error"]["code"] == -32002


def test_resume_and_close(tmp_path, monkeypatch):
    server, wire, _, _ = make(tmp_path, monkeypatch, [CompletionResult(content="x")])
    session_id, _ = new_session(server, wire, tmp_path)
    send(server, wire, "session/prompt", 2, sessionId=session_id, prompt=[{"type": "text", "text": "hi"}])
    assert send(server, wire, "session/close", 3, sessionId=session_id)["result"] == {}
    assert session_id not in server.sessions
    before = len(wire.updates("agent_message_chunk"))
    assert "modes" in send(server, wire, "session/resume", 4, sessionId=session_id, cwd=str(tmp_path))["result"]
    assert len(wire.updates("agent_message_chunk")) == before  # no replay
    assert send(server, wire, "session/prompt", 5, sessionId="gone", prompt=[])["error"]["code"] == -32002


def test_compact_command(tmp_path, monkeypatch):
    server, wire, provider, _ = make(tmp_path, monkeypatch, [])
    session_id, _ = new_session(server, wire, tmp_path)
    reply = send(server, wire, "session/prompt", 2, sessionId=session_id, prompt=[{"type": "text", "text": "/compact"}])
    assert reply["result"]["stopReason"] == "end_turn"
    assert "Nothing to compact" in wire.updates("agent_message_chunk")[-1]["content"]["text"]


def test_mcp_servers_from_acp():
    servers = mcp_servers_from_acp(
        [
            {"name": "fs", "command": "npx", "args": ["-y", "srv"], "env": [{"name": "A", "value": "1"}]},
            {"type": "http", "name": "web", "url": "https://x.test/mcp", "headers": [{"name": "Authorization", "value": "t"}]},
            {"type": "sse", "name": "old", "url": "https://x.test/sse", "headers": []},
        ]
    )
    assert servers == {
        "fs": {"command": "npx", "args": ["-y", "srv"], "env": {"A": "1"}},
        "web": {"url": "https://x.test/mcp", "headers": {"Authorization": "t"}},
    }


def test_helpers():
    assert uri_to_path("file:///home/a%20b/c.py") == "/home/a b/c.py"
    assert uri_to_path("file:///C:/x/y.py") == "C:/x/y.py"
    assert uri_to_path("https://example.com") is None
    assert title_from("  a\n b ") == "a b"
    assert len(title_from("x" * 200)) == 80


def test_an_unanswered_permission_is_refused_after_the_set_time(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_APPROVAL_DENY_AFTER", "0.005")  # minutes: 0.3 s
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
        CompletionResult(content="ok"),
    ]
    server, wire, _, agents = make(tmp_path, monkeypatch, responses, tools=lambda w: ToolRegistry([AskingTool()]))
    session_id, _ = new_session(server, wire, tmp_path)
    server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "go"}]}})
    )
    wire.wait(lambda m: m.get("method") == "session/request_permission")  # never answered
    assert wire.reply(2)["result"]["stopReason"] == "end_turn"
    assert [e["status"] for e in wire.updates("tool_call_update")] == ["failed"]

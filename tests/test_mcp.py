import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from quark.tools.evidence import FileEvidence
from quark.tools.mcp import load_mcp

FAKE_SERVER = str(Path(__file__).parent / "fake_mcp_server.py")


def write_config(tmp_path, servers):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}))
    return path


@pytest.fixture
def stdio_manager(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    evidence = FileEvidence()
    manager = load_mcp(path, "auto", evidence)
    yield manager, evidence
    manager.close()


def test_stdio_server_tools_are_discovered_and_called(stdio_manager):
    manager, _ = stdio_manager
    tools = {tool.name: tool for tool in manager.tools}

    assert set(tools) == {"mcp__local__echo", "mcp__local__fail", "mcp__local__picture"}
    assert tools["mcp__local__echo"].description == "[MCP local] Echo text."
    assert tools["mcp__local__echo"].run(text="hi") == "echo: hi"
    assert tools["mcp__local__fail"].run() == "Error: it broke"
    assert tools["mcp__local__picture"].run() == "[image omitted: image/png]"
    assert "Use echo for testing." in manager.instructions()


def test_executed_mcp_call_forgets_read_evidence(stdio_manager, tmp_path):
    manager, evidence = stdio_manager
    (tmp_path / "a.txt").write_text("x")
    from quark.tools.fs import ReadFileTool

    ReadFileTool(tmp_path, evidence).run(path="a.txt")
    manager.tools[0].run(text="hi")

    assert len(evidence) == 0


def test_ask_mode_rejected_call_is_not_sent(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    evidence = FileEvidence()
    manager = load_mcp(path, "ask", evidence, confirm=lambda detail: False)
    try:
        result = manager.tools[0].run(text="hi")
    finally:
        manager.close()

    assert result == "Error: MCP call local.echo was rejected by the user"


def test_off_mode_and_broken_servers(tmp_path):
    path = write_config(
        tmp_path,
        {
            "missing": {"command": str(tmp_path / "does-not-exist")},
            "nothing": {},
            "local": {"command": sys.executable, "args": [FAKE_SERVER]},
        },
    )

    assert load_mcp(path, "off", FileEvidence()).tools == []

    manager = load_mcp(path, "auto", FileEvidence())
    try:
        assert len(manager.tools) == 3
        assert len(manager.warnings) == 2
    finally:
        manager.close()


class _Handler(BaseHTTPRequestHandler):
    use_sse = False

    def log_message(self, *args):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        method = message["method"]
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {}}
        elif method == "tools/list":
            result = {"tools": [{"name": "time", "inputSchema": {"type": "object", "properties": {}}}]}
        else:
            assert self.headers.get("Mcp-Session-Id") == "s1"
            result = {"content": [{"type": "text", "text": "noon"}]}
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
        self.send_response(200)
        self.send_header("Mcp-Session-Id", "s1")
        if self.use_sse:
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"event: message\ndata: {body}\n\n".encode())
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())


@pytest.mark.parametrize("use_sse", [False, True])
def test_http_server_json_and_sse(tmp_path, use_sse):
    handler = type("Handler", (_Handler,), {"use_sse": use_sse})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/mcp"
        manager = load_mcp(write_config(tmp_path, {"remote": {"url": url}}), "auto", FileEvidence())
        assert [tool.name for tool in manager.tools] == ["mcp__remote__time"]
        assert manager.tools[0].run() == "noon"
    finally:
        server.shutdown()


def test_code_mode_exposes_one_tool_that_calls_mcp_as_functions(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    evidence = FileEvidence()
    manager = load_mcp(path, "auto", evidence, code_mode=True)
    try:
        assert [tool.name for tool in manager.tools] == ["run_mcp_code"]
        tool = manager.tools[0]
        assert "mcp.local.echo(...)" in tool.description
        assert "mcp.local.fail(...)" in tool.description

        result = tool.run(code="print(mcp.local.echo(text='hi'))")
        assert result.strip() == "echo: hi"
    finally:
        manager.close()


def test_code_mode_respects_per_call_approval(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    evidence = FileEvidence()
    manager = load_mcp(path, "ask", evidence, confirm=lambda detail: False, code_mode=True)
    try:
        result = manager.tools[0].run(code="print(mcp.local.echo(text='hi'))")
        assert "rejected by the user" in result
    finally:
        manager.close()


def test_code_mode_has_no_import_or_file_access(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    manager = load_mcp(path, "auto", FileEvidence(), code_mode=True)
    try:
        tool = manager.tools[0]
        assert tool.run(code="import os").startswith("Error:")
        assert tool.run(code="open('/etc/passwd')").startswith("Error:")
    finally:
        manager.close()


def test_code_mode_without_any_mcp_tools_falls_back_to_empty(tmp_path):
    path = write_config(tmp_path, {})
    manager = load_mcp(path, "auto", FileEvidence(), code_mode=True)
    assert manager.tools == []


def test_cli_registers_mcp_tools_and_guidance(tmp_path, monkeypatch):
    from quark import config
    from quark.cli import build_agent, build_parser

    config.MCP_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.MCP_CONFIG_PATH.write_text(
        json.dumps({"mcpServers": {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}})
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    args = build_parser().parse_args(["--mcp-mode", "auto", "--workspace", str(tmp_path), "chat"])

    agent = build_agent(args)

    assert agent.tools.get("mcp__local__echo") is not None
    assert "Use echo for testing." in agent.system_prompt
    for tool in agent.tools.all():
        if hasattr(tool, "server"):
            tool.server.close()


def test_cli_mcp_code_mode_registers_run_mcp_code(tmp_path, monkeypatch):
    from quark import config
    from quark.cli import build_agent, build_parser

    config.MCP_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.MCP_CONFIG_PATH.write_text(
        json.dumps({"mcpServers": {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}})
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    args = build_parser().parse_args(
        ["--mcp-mode", "auto", "--mcp-code-mode", "--workspace", str(tmp_path), "chat"]
    )

    agent = build_agent(args)

    assert agent.tools.get("mcp__local__echo") is None
    assert agent.tools.get("run_mcp_code") is not None
    for tool in agent.tools.all():
        if hasattr(tool, "calls"):
            for call in tool.calls:
                call.server.close()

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

    assert set(tools) == {"mcp__local__echo", "mcp__local__fail", "mcp__local__picture", "mcp__local__speak"}
    assert tools["mcp__local__echo"].description == "[MCP local] Echo text."
    assert tools["mcp__local__echo"].run(text="hi") == "echo: hi"
    assert tools["mcp__local__fail"].run() == "Error: it broke"
    picture = tools["mcp__local__picture"].run()
    assert picture == "a red square\n[image 1 attached: image/png]"
    assert picture.images[0]["media_type"] == "image/png" and picture.images[0]["data"].startswith("iVBOR")
    assert "Use echo for testing." in manager.instructions()


def test_executed_mcp_call_forgets_files_that_changed(stdio_manager, tmp_path):
    manager, evidence = stdio_manager
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "b.txt").write_text("y")
    from quark.tools.fs import ReadFileTool

    ReadFileTool(tmp_path, evidence).run(path="a.txt")
    ReadFileTool(tmp_path, evidence).run(path="b.txt")
    (tmp_path / "b.txt").write_text("changed while the server worked")
    manager.tools[0].run(text="hi")

    assert tmp_path / "a.txt" in evidence
    assert tmp_path / "b.txt" not in evidence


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
        assert len(manager.tools) == 4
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


def test_load_mcp_starts_a_plugin_contributed_server_with_no_config_file(tmp_path):
    missing = tmp_path / "mcp.json"
    extra = {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}

    manager = load_mcp(missing, "auto", FileEvidence(), extra_servers=extra)

    assert "mcp__local__echo" in [tool.name for tool in manager.tools]
    manager.close()


def test_load_mcp_merges_in_a_plugin_server_not_already_configured(tmp_path):
    path = write_config(tmp_path, {})
    extra = {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}

    manager = load_mcp(path, "auto", FileEvidence(), extra_servers=extra)

    assert "mcp__local__echo" in [tool.name for tool in manager.tools]
    manager.close()


def test_load_mcp_the_users_own_config_wins_a_name_collision(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    extra = {"local": {"command": sys.executable, "args": ["/does/not/exist.py"]}}

    manager = load_mcp(path, "auto", FileEvidence(), extra_servers=extra)

    assert manager.warnings == []
    assert "mcp__local__echo" in [tool.name for tool in manager.tools]
    manager.close()


def test_load_mcp_off_mode_ignores_plugin_servers_too(tmp_path):
    missing = tmp_path / "mcp.json"
    extra = {"local": {"command": sys.executable, "args": [FAKE_SERVER]}}

    manager = load_mcp(missing, "off", FileEvidence(), extra_servers=extra)

    assert manager.tools == []


def test_cli_selects_a_plugin_contributed_provider_and_mcp_server(tmp_path, monkeypatch):
    from quark.cli import build_agent, build_parser

    workspace = tmp_path / "ws"
    plugins_dir = workspace / ".agents" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "acme.py").write_text(
        f'''
from quark.plugins import Plugin
from quark.providers import OpenAIProvider


class AcmePlugin(Plugin):
    name = "acme"

    def tools(self, workspace):
        return []

    def providers(self):
        def build(api_key, model, base_url):
            provider = OpenAIProvider(api_key="placeholder", model=model, base_url=base_url or "http://ignored")
            provider.name = "acme"
            return provider
        return {{"acme": build}}

    def mcp_servers(self):
        return {{"local": {{"command": {sys.executable!r}, "args": [{FAKE_SERVER!r}]}}}}


PLUGIN = AcmePlugin()
'''
    )
    monkeypatch.setattr("quark.config.MCP_CONFIG_PATH", tmp_path / "home" / ".quark" / "mcp.json")
    from quark import config
    from quark.plugins import trust_project_plugins

    trust_project_plugins(workspace, config.CONFIG_DIR)  # a project's own plugins load once trusted
    args = build_parser().parse_args(
        [
            "--provider",
            "acme",
            "--model",
            "m",
            "--plugins-mode",
            "auto",
            "--mcp-mode",
            "auto",
            "--workspace",
            str(workspace),
            "chat",
        ]
    )

    agent = build_agent(args)

    assert agent.provider.name == "acme"
    assert agent.tools.get("mcp__local__echo") is not None
    for tool in agent.tools.all():
        if hasattr(tool, "server"):
            tool.server.close()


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


def test_mcp_image_results_are_kept_within_limits():
    from quark.tools.mcp import MAX_RESULT_IMAGES, _format_result

    png = {"type": "image", "data": "iVBORw0KGgo=", "mimeType": "image/png"}
    many = _format_result({"content": [png] * (MAX_RESULT_IMAGES + 1)})
    assert len(many.images) == MAX_RESULT_IMAGES
    assert many.endswith(f"[image omitted: at most {MAX_RESULT_IMAGES} images per tool result]")

    svg = _format_result({"content": [{"type": "image", "data": "PHN2Zz4=", "mimeType": "image/svg+xml"}]})
    assert svg.images == [] and "not a supported image type" in svg
    empty = _format_result({"content": [{"type": "image", "data": "", "mimeType": "image/png"}]})
    assert empty.images == [] and "without data" in empty
    huge = _format_result({"content": [{"type": "image", "data": "A" * (8 * 1024 * 1024), "mimeType": "image/jpg"}]})
    assert huge.images == [] and "larger than 5 MB" in huge
    blob = _format_result(
        {"content": [{"type": "resource", "resource": {"uri": "file:///a.png", "mimeType": "image/png", "blob": "iVBOR"}}]}
    )
    assert blob.images == [{"media_type": "image/png", "data": "iVBOR"}]
    audio = _format_result({"content": [{"type": "audio", "data": "x", "mimeType": "audio/wav"}]})
    assert audio == "[audio 1 attached: audio/wav]" and audio.images == [] and audio.audio[0]["data"] == "x"


def test_code_mode_passes_on_images_from_its_calls(tmp_path):
    path = write_config(tmp_path, {"local": {"command": sys.executable, "args": [FAKE_SERVER]}})
    manager = load_mcp(path, "auto", FileEvidence(), code_mode=True)
    try:
        result = manager.tools[0].run(code="print(mcp.local.picture())")
        assert "a red square" in result and "1 image(s) returned by the MCP calls are attached" in result
        assert result.images[0]["media_type"] == "image/png"
        plain = manager.tools[0].run(code="print(mcp.local.echo(text='x'))")
        assert plain.images == []
    finally:
        manager.close()

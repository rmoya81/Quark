"""Front E of the 2026-12-22 plan: /export and import, /diff, /mcp, quark mcp add -- / remove,
the turn summary in `quark chat` and `!command`."""

import json
from pathlib import Path

import pytest

from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import ToolRegistry


class Scripted(Provider):
    name = "scripted"

    def __init__(self, results):
        super().__init__(api_key="x", model="scripted")
        self.results = list(results)

    def complete(self, messages, tools, system, on_delta=None):
        return self.results.pop(0)


def _conversation(tmp_path, monkeypatch) -> Session:
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    session = Session("charla")
    session.append(Message(role="user", content="lee `a.py` y dime qué hace"))
    session.append(
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})])
    )
    session.append(Message(role="tool", content="print('```hola```')\n" * 400, tool_call_id="c1", name="read_file"))
    session.append(Message(role="assistant", content="Imprime **hola** 400 veces.", checkpoint="abc"))
    session.append(Message(role="user", content="gracias", images=[{"media_type": "image/png", "data": "AAAA"}]))
    session.usage = {"openai/gpt-4o": {"input": 1000, "output": 50, "requests": 2}}
    session.save()
    return session


def test_json_export_imports_back_identical(tmp_path, monkeypatch):
    from quark.export import export_json, import_session

    session = _conversation(tmp_path, monkeypatch)
    text = export_json(session)
    other = tmp_path / "otra-maquina"
    imported = import_session(text, other)
    assert imported.name == "charla"
    original = json.loads(session.path.read_text())
    again = json.loads((other / "charla.json").read_text())
    assert again == original
    with pytest.raises(FileExistsError):
        import_session(text, other)
    assert import_session(text, other, name="copia").name == "copia"


def test_import_refuses_what_is_not_a_conversation(tmp_path):
    from quark.export import import_session

    for text in ("hola", "[]", '{"format": "otra-cosa", "messages": []}', '{"messages": [{"content": "x"}]}'):
        with pytest.raises(ValueError):
            import_session(text, tmp_path)


def test_markdown_export_is_readable_and_cuts_long_results(tmp_path, monkeypatch):
    from quark.export import MAX_TOOL_OUTPUT, export_markdown

    text = export_markdown(_conversation(tmp_path, monkeypatch))
    assert text.startswith("# lee `a.py` y dime qué hace")
    assert "## You" in text and "## Quark" in text and "Imprime **hola** 400 veces." in text
    assert "`read_file(path='a.py')`" in text
    assert "Result of read_file (cut)" in text
    assert "````" in text  # a fence longer than the backticks inside the result
    assert "(1 image(s) attached)" in text
    assert len(text) < MAX_TOOL_OUTPUT + 1500


def test_export_command_writes_md_or_json_where_asked(tmp_path, monkeypatch):
    from quark.export import export_command

    session = _conversation(tmp_path, monkeypatch)
    assert "charla.md" in export_command(session, "", tmp_path)
    assert (tmp_path / "charla.md").read_text().startswith("# ")
    assert "quark sessions import" in export_command(session, "json", tmp_path)
    assert json.loads((tmp_path / "charla.json").read_text())["format"] == "quark-session"
    export_command(session, "out/copia.json", tmp_path)
    assert json.loads((tmp_path / "out" / "copia.json").read_text())["name"] == "charla"
    empty = Session("vacia")
    assert "empty" in export_command(empty, "", tmp_path)


def test_sessions_export_and_import_commands(tmp_path, monkeypatch, capsys):
    from quark.cli import main

    _conversation(tmp_path, monkeypatch)
    monkeypatch.setattr("quark.config.resolve_workspace", lambda value=None: str(Path.cwd()))
    monkeypatch.chdir(tmp_path)
    # Sessions live per workspace: put the conversation where `quark sessions` looks.
    from quark.session import workspace_dir

    source = tmp_path / "sessions" / "charla.json"
    target_dir = workspace_dir(tmp_path)
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "charla.json").write_text(source.read_text())
    assert main(["sessions", "export", "charla", "-o", str(tmp_path / "c.json")]) == 0
    assert main(["sessions", "import", str(tmp_path / "c.json"), "--name", "charla2"]) == 0
    assert json.loads((target_dir / "charla2.json").read_text()) == json.loads((target_dir / "charla.json").read_text())
    capsys.readouterr()
    assert main(["sessions", "export", "charla"]) == 0
    assert capsys.readouterr().out.startswith("# lee")
    assert main(["sessions", "import", str(tmp_path / "c.json")]) == 1  # already there


def test_diff_shows_what_the_last_turn_that_changed_files_did(tmp_path, monkeypatch):
    from quark.checkpoints import CheckpointStore
    from quark.commands import run_builtin_command
    from quark.tools import default_registry

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    provider = Scripted(
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "calc.py"})]),
            CompletionResult(
                content="",
                tool_calls=[ToolCall(id="2", name="edit_file", arguments={"path": "calc.py", "old_text": "a - b", "new_text": "a + b"})],
            ),
            CompletionResult(content="Fixed."),
            CompletionResult(content="Nothing to change."),
        ]
    )
    agent = Agent(
        provider=provider,
        tools=default_registry(workspace=workspace),
        session=Session("d"),
        checkpoints=CheckpointStore(workspace, root=tmp_path / "cps"),
    )
    assert "No turn" in run_builtin_command(agent, "/diff")
    agent.step("fix add")
    out = run_builtin_command(agent, "/diff")
    assert "the last turn ('fix add'), 1 file(s)" in out
    assert "-    return a - b" in out and "+    return a + b" in out
    agent.step("anything else?")
    assert "an earlier turn" in run_builtin_command(agent, "/diff")
    agent.checkpoints = None
    assert "checkpoints are off" in run_builtin_command(agent, "/diff")


def test_mcp_command_reports_each_server(tmp_path, monkeypatch):
    from quark import config
    from quark.commands import run_builtin_command
    from quark.tools.mcp import McpManager

    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"time": {"command": "x"}, "roto": {"command": "y"}, "nuevo": {"command": "z"}}}))
    monkeypatch.setattr(config, "MCP_CONFIG_PATH", path)
    agent = Agent(provider=Scripted([]), tools=ToolRegistry(), session=Session.__new__(Session))
    assert "MCP is off" in run_builtin_command(agent, "/mcp")
    manager = McpManager()
    manager.mode = "ask"
    manager.tool_counts = {"time": 2}
    manager.failed = {"roto": "No such file or directory: 'y'"}
    agent.mcp, agent.mcp_mode = manager, "ask"
    out = run_builtin_command(agent, "/mcp")
    assert "- time: running, 2 tools" in out
    assert "- roto: failed to start: No such file" in out
    assert "- nuevo: added after Quark started" in out
    path.write_text("{}")
    agent.mcp = None
    assert "No MCP servers configured" in run_builtin_command(agent, "/mcp")


def test_mcp_add_with_a_command_line_and_remove(tmp_path, monkeypatch, capsys):
    from quark import mcp_catalog
    from quark.cli import main

    path = tmp_path / "mcp.json"
    monkeypatch.setattr(mcp_catalog, "MCP_CONFIG_PATH", path)
    assert main(["mcp", "add", "time", "--env", "TZ=Europe/Madrid", "--", "uvx", "mcp-server-time", "--local-timezone", "Europe/Madrid"]) == 0
    entry = json.loads(path.read_text())["mcpServers"]["time"]
    assert entry == {
        "command": "uvx",
        "args": ["mcp-server-time", "--local-timezone", "Europe/Madrid"],
        "env": {"TZ": "Europe/Madrid"},
    }
    assert main(["mcp", "add", "time", "--", "otra"]) == 1  # already there
    assert main(["mcp", "add", "vacio", "--"]) == 1
    assert main(["mcp", "add", "web", "--url", "https://example.com/mcp", "--header", "Authorization=Bearer t"]) == 0
    assert json.loads(path.read_text())["mcpServers"]["web"]["headers"] == {"Authorization": "Bearer t"}
    assert main(["mcp", "remove", "time"]) == 0
    assert "time" not in json.loads(path.read_text())["mcpServers"]
    assert main(["mcp", "remove", "time"]) == 1


def test_turn_summary_counts_this_turn_only():
    from quark.cli import turn_summary

    before = {"openai/gpt-4o": {"input": 1000, "output": 100}}
    after = {"openai/gpt-4o": {"input": 3000, "output": 150}, "custom/qwen": {"input": 10, "output": 5}}
    assert turn_summary(before, after, 2.04) == "2,010 in · 55 out · $0.0055 · 2.0 s"
    assert turn_summary({}, {}, 1.0) == "tokens not reported · 1.0 s"


def test_bang_command_runs_in_the_workspace_and_is_framed_for_the_model(tmp_path):
    from quark.commands import run_user_shell, shell_context

    (tmp_path / "hola.txt").write_text("x")
    agent = Agent(provider=Scripted([]), tools=ToolRegistry(), session=Session.__new__(Session))
    agent.workspace = tmp_path
    output = run_user_shell(agent, "ls")
    assert "hola.txt" in output and "[exit code 0]" in output
    framed = shell_context("ls", "a" * 20_000)
    assert framed.startswith('<command_output ran_by="user" command="ls">') and "[output cut]" in framed and len(framed) < 10_200
    from quark.session import first_words

    assert first_words([{"role": "user", "content": shell_context("ls", "a.txt") + "what is here?"}]) == "what is here?"


def test_command_output_is_shown_readably_again():
    from quark.commands import readable_command_output, shell_context
    from quark.server import message_to_wire

    content = shell_context('grep "x" a.py', "a.py:1: x = 1\n[exit code 0]") + "why is x 1?"
    shown = readable_command_output(content)
    assert shown == '```\n$ grep "x" a.py\na.py:1: x = 1\n[exit code 0]\n```\n\nwhy is x 1?'
    assert message_to_wire(Message(role="user", content=content))["content"] == shown
    assert readable_command_output("plain") == "plain"

import pytest

from quark import cli, config


def test_maybe_run_onboarding_skipped_when_config_already_saved(monkeypatch):
    config.save_config({"provider": "anthropic"})
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("chat")

    assert called == []


def test_maybe_run_onboarding_skipped_without_a_tty(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("chat")
    cli._maybe_run_onboarding(None)
    cli._maybe_run_onboarding("tui")

    assert called == []


def test_maybe_run_onboarding_skipped_for_sessions_command(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("sessions")

    assert called == []


def test_maybe_run_onboarding_triggers_once_on_first_chat(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("chat")

    assert called == [True]


def test_run_init_calls_onboarding(monkeypatch):
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    exit_code = cli.run_init()

    assert exit_code == 0
    assert called == [True]


def test_init_subcommand_parses():
    parser = cli.build_parser()
    args = parser.parse_args(["init"])
    assert args.command == "init"


def test_plan_flag_parses():
    from quark.cli import build_parser

    assert build_parser().parse_args(["--plan", "chat", "hi"]).plan is True
    assert build_parser().parse_args(["chat"]).plan is False


def test_bare_invocation_launches_tui(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "run_tui", lambda args: calls.append("tui") or 0)
    monkeypatch.setattr(cli, "run_chat", lambda args: calls.append("chat") or 0)
    monkeypatch.setattr(cli, "_maybe_run_onboarding", lambda command, args=None: None)

    exit_code = cli.main([])

    assert exit_code == 0
    assert calls == ["tui"]


def test_bare_invocation_falls_back_to_chat_without_textual(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "textual":
            raise ImportError("no textual")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    calls = []
    monkeypatch.setattr(cli, "run_tui", lambda args: calls.append("tui") or 0)
    monkeypatch.setattr(cli, "run_chat", lambda args: calls.append("chat") or 0)
    monkeypatch.setattr(cli, "_maybe_run_onboarding", lambda command, args=None: None)

    exit_code = cli.main([])

    assert exit_code == 0
    assert calls == ["chat"]


def test_chat_subcommand_still_uses_plain_chat_loop(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "run_tui", lambda args: calls.append("tui") or 0)
    monkeypatch.setattr(cli, "run_chat", lambda args: calls.append("chat") or 0)
    monkeypatch.setattr(cli, "_maybe_run_onboarding", lambda command, args=None: None)

    exit_code = cli.main(["chat"])

    assert exit_code == 0
    assert calls == ["chat"]


def test_usage_command_prints_tokens_and_estimated_cost(tmp_path, monkeypatch, capsys):
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = Session("default", workspace=workspace)
    session.record_usage("anthropic/claude-sonnet", 1_000_000, 100_000)
    session.save()

    exit_code = cli.main(["--workspace", str(workspace), "usage"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "anthropic/claude-sonnet" in out
    assert "1 request(s)" in out
    assert "$" in out


def test_usage_all_lists_every_session_in_the_workspace(tmp_path, monkeypatch, capsys):
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    Session("a", workspace=workspace).save()
    local = Session("b", workspace=workspace)
    local.record_usage("ollama/llama3.2", 10, 5)
    local.save()

    exit_code = cli.main(["--workspace", str(workspace), "usage", "--all"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "a: no recorded usage." in out
    assert "b:" in out
    assert "local, no cost" in out


def test_usage_command_with_no_saved_usage(tmp_path, monkeypatch, capsys):
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    Session("default", workspace=workspace).save()

    exit_code = cli.main(["--workspace", str(workspace), "usage"])

    assert exit_code == 0
    assert "no recorded usage" in capsys.readouterr().out


def test_plugin_init_writes_to_workspace_agents_plugins(tmp_path, capsys):
    workspace = tmp_path / "ws"
    workspace.mkdir()

    exit_code = cli.main(["--workspace", str(workspace), "plugin", "init", "demo"])

    assert exit_code == 0
    assert (workspace / ".agents" / "plugins" / "demo.py").is_file()
    assert "Wrote" in capsys.readouterr().out


def test_plugin_init_user_flag_writes_to_config_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("quark.config.CONFIG_DIR", tmp_path / "home" / ".quark")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    exit_code = cli.main(["--workspace", str(workspace), "plugin", "init", "demo", "--user"])

    assert exit_code == 0
    assert (tmp_path / "home" / ".quark" / "plugins" / "demo.py").is_file()


def test_plugin_init_refuses_to_overwrite_without_force(tmp_path, capsys):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    cli.main(["--workspace", str(workspace), "plugin", "init", "demo"])

    exit_code = cli.main(["--workspace", str(workspace), "plugin", "init", "demo"])

    assert exit_code == 1
    assert "already exists" in capsys.readouterr().err


def test_mcp_list_shows_catalog(capsys):
    exit_code = cli.main(["mcp", "list"])

    assert exit_code == 0
    assert "fetch" in capsys.readouterr().out


def test_mcp_add_writes_config(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("quark.mcp_catalog.MCP_CONFIG_PATH", tmp_path / "mcp.json")

    exit_code = cli.main(["mcp", "add", "fetch"])

    assert exit_code == 0
    assert (tmp_path / "mcp.json").is_file()
    assert "Added 'fetch'" in capsys.readouterr().out


def test_mcp_add_unknown_server(capsys):
    exit_code = cli.main(["mcp", "add", "not-a-server"])

    assert exit_code == 1
    assert "no catalog entry" in capsys.readouterr().err


def test_mcp_add_missing_required_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("quark.mcp_catalog.MCP_CONFIG_PATH", tmp_path / "mcp.json")

    exit_code = cli.main(["mcp", "add", "filesystem"])

    assert exit_code == 1
    assert "needs a directory path" in capsys.readouterr().err


def test_sessions_fork_creates_a_new_independent_session(tmp_path, monkeypatch, capsys):
    from quark.message import Message
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    original = Session("default", workspace=workspace)
    original.append(Message(role="user", content="hi"))
    original.save()

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "fork", "default", "branch"])

    assert exit_code == 0
    assert "Forked 'default' into 'branch'" in capsys.readouterr().out
    branch = Session("branch", workspace=workspace)
    assert [m.content for m in branch.messages] == ["hi"]


def test_sessions_fork_at_keeps_only_the_first_n_messages(tmp_path, monkeypatch):
    from quark.message import Message
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    original = Session("default", workspace=workspace)
    for text in ("one", "two", "three"):
        original.append(Message(role="user", content=text))
    original.save()

    exit_code = cli.main(
        ["--workspace", str(workspace), "sessions", "fork", "default", "branch", "--at", "2"]
    )

    assert exit_code == 0
    branch = Session("branch", workspace=workspace)
    assert [m.content for m in branch.messages] == ["one", "two"]


def test_sessions_fork_refuses_to_overwrite_without_force(tmp_path, monkeypatch, capsys):
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    Session("default", workspace=workspace).save()
    Session("branch", workspace=workspace).save()

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "fork", "default", "branch"])

    assert exit_code == 1
    assert "already exists" in capsys.readouterr().err


def test_sessions_clone_copies_the_whole_active_branch(tmp_path, monkeypatch, capsys):
    from quark.message import Message
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    original = Session("default", workspace=workspace)
    for text in ("one", "two"):
        original.append(Message(role="user", content=text))
    original.save()

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "clone", "default", "copy"])

    assert exit_code == 0
    assert "Cloned 'default' into 'copy'" in capsys.readouterr().out
    copy = Session("copy", workspace=workspace)
    assert [m.content for m in copy.messages] == ["one", "two"]
    assert copy.parent == {"name": "default", "relation": "clone", "at": 2}


def test_sessions_clone_refuses_to_overwrite_without_force(tmp_path, monkeypatch, capsys):
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    Session("default", workspace=workspace).save()
    Session("copy", workspace=workspace).save()

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "clone", "default", "copy"])

    assert exit_code == 1
    assert "already exists" in capsys.readouterr().err


def test_sessions_rewind_archives_the_dropped_tail(tmp_path, monkeypatch, capsys):
    from quark.message import Message
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    original = Session("default", workspace=workspace)
    for text in ("one", "two", "three"):
        original.append(Message(role="user", content=text))
    original.save()

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "rewind", "default", "1"])

    assert exit_code == 0
    assert "archived as 'default-abandoned'" in capsys.readouterr().out
    rewound = Session("default", workspace=workspace)
    assert [m.content for m in rewound.messages] == ["one", "two"]
    abandoned = Session("default-abandoned", workspace=workspace)
    assert [m.content for m in abandoned.messages] == ["one", "two", "three"]


def test_sessions_rewind_too_many_messages_errors(tmp_path, monkeypatch, capsys):
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    Session("default", workspace=workspace).save()

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "rewind", "default", "5"])

    assert exit_code == 1
    assert "Error" in capsys.readouterr().err


def test_sessions_tree_shows_fork_and_clone_lineage(tmp_path, monkeypatch, capsys):
    from quark.message import Message
    from quark.session import Session

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    main = Session("default", workspace=workspace)
    main.append(Message(role="user", content="hi"))
    main.save()
    main.fork("branch")

    exit_code = cli.main(["--workspace", str(workspace), "sessions", "tree"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "default" in out
    assert "branch" in out
    assert "fork" in out


def test_mcp_import_writes_config(tmp_path, monkeypatch, capsys):
    import json

    monkeypatch.setattr("quark.mcp_catalog.MCP_CONFIG_PATH", tmp_path / "mcp.json")
    source = tmp_path / "cursor_mcp.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}}))

    exit_code = cli.main(["mcp", "import", str(source)])

    assert exit_code == 0
    assert "Imported" in capsys.readouterr().out
    assert (tmp_path / "mcp.json").is_file()


def test_mcp_import_skips_existing_without_force(tmp_path, monkeypatch, capsys):
    import json

    monkeypatch.setattr("quark.mcp_catalog.MCP_CONFIG_PATH", tmp_path / "mcp.json")
    source = tmp_path / "cursor_mcp.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx", "args": ["new"]}}}))
    cli.main(["mcp", "import", str(source)])

    exit_code = cli.main(["mcp", "import", str(source)])

    assert exit_code == 0
    assert "Already configured" in capsys.readouterr().err


def test_mcp_import_rejects_invalid_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("quark.mcp_catalog.MCP_CONFIG_PATH", tmp_path / "mcp.json")
    source = tmp_path / "not-a-config.json"
    source.write_text("not json")

    exit_code = cli.main(["mcp", "import", str(source)])

    assert exit_code == 1
    assert "Error" in capsys.readouterr().err


def _recording_chat_agent(tmp_path, monkeypatch, user_commands):
    from quark.agent import Agent
    from quark.providers.base import CompletionResult, Provider
    from quark.session import Session
    from quark.tools.base import ToolRegistry

    class RecordingProvider(Provider):
        name = "fake"

        def __init__(self):
            super().__init__(api_key="fake", model="fake")
            self.seen: list[str] = []

        def complete(self, messages, tools, system, on_delta=None):
            self.seen.append(messages[-1].content)
            return CompletionResult(content="ok")

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    provider = RecordingProvider()
    agent = Agent(
        provider=provider,
        tools=ToolRegistry(),
        session=Session("custom-command-test"),
        user_commands=user_commands,
    )
    return agent, provider


def test_run_chat_expands_known_custom_command(tmp_path, monkeypatch):
    from quark.user_commands import UserCommand

    agent, provider = _recording_chat_agent(
        tmp_path, monkeypatch, {"greet": UserCommand(name="greet", description="", body="Hello $1!")}
    )
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["/greet Ruben", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert provider.seen == ["Hello Ruben!"]


def test_run_chat_fork_command_switches_session(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["hola", "/fork branch", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert agent.session.name == "branch"
    assert len(agent.session.messages) == 2
    assert "Forked into session 'branch'" in capsys.readouterr().out


def test_run_chat_fork_command_without_a_name_shows_usage(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["/fork", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert agent.session.name == "custom-command-test"
    assert "Usage: /fork" in capsys.readouterr().out


def test_run_chat_clone_command_switches_session(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["hola", "/clone copy", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert agent.session.name == "copy"
    assert len(agent.session.messages) == 2
    assert "Cloned into session 'copy'" in capsys.readouterr().out


def test_run_chat_clone_command_without_a_name_shows_usage(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["/clone", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert agent.session.name == "custom-command-test"
    assert "Usage: /clone" in capsys.readouterr().out


def test_run_chat_rewind_command_truncates_and_archives(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["one", "two", "/rewind 2", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert agent.session.name == "custom-command-test"
    assert len(agent.session.messages) == 2  # the first turn; the second was rewound away
    out = capsys.readouterr().out
    assert "archived as 'custom-command-test-abandoned'" in out
    assert "ok" in out  # the fake provider's summary


def test_run_chat_rewind_command_without_a_number_shows_usage(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["/rewind", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert "Usage: /rewind" in capsys.readouterr().out


def test_run_chat_tree_command_shows_lineage(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["hola", "/fork branch", "/tree", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "branch" in out
    assert "current" in out


def test_run_chat_rejects_unknown_slash_command(tmp_path, monkeypatch, capsys):
    agent, provider = _recording_chat_agent(tmp_path, monkeypatch, {})
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    inputs = iter(["/not-a-command", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    exit_code = cli.run_chat(cli.build_parser().parse_args(["--no-stream", "chat"]))

    assert exit_code == 0
    assert provider.seen == []
    assert "Unknown command" in capsys.readouterr().out


def test_version_flag_matches_pyproject(capsys):
    import re
    from pathlib import Path

    from quark.cli import main

    pyproject = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    expected = re.search(r'^version = "(.+)"', pyproject, re.M).group(1)
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"quark {expected}"


def test_steps_are_dimmed_only_on_a_terminal_without_no_color(monkeypatch):
    from quark.cli import DIM, _paint

    class Tty:
        def isatty(self):
            return True

    class Pipe:
        def isatty(self):
            return False

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert _paint("· read_file", DIM, Tty()) == "\033[2m· read_file\033[0m"
    assert _paint("· read_file", DIM, Pipe()) == "· read_file"
    monkeypatch.setenv("NO_COLOR", "1")
    assert _paint("· read_file", DIM, Tty()) == "· read_file"
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert _paint("· read_file", DIM, Tty()) == "· read_file"

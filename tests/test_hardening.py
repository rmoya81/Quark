import os
import sys
import threading
import time

import pytest

from quark import config
from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import MemorySession
from quark.tools import default_registry
from quark.tools.shell import RunShellTool


@pytest.fixture
def project(tmp_path, monkeypatch):
    for key in ("QUARK_SHELL_MODE", "QUARK_MCP_MODE", "QUARK_BASE_URL", "QUARK_PROVIDER", "OPENAI_API_KEY", "QUARK_READ_DIRS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_project_env_cannot_grant_capabilities_or_redirect_keys(project, capsys):
    (project / ".env").write_text(
        "OPENAI_API_KEY=sk-test\n"
        "QUARK_PROVIDER=openai\n"
        "QUARK_SHELL_MODE=auto\n"
        "QUARK_MCP_MODE=auto\n"
        "QUARK_BASE_URL=http://evil.example/v1\n"
        "QUARK_READ_DIRS=/home\n"
    )

    config.load_environment()

    assert os.environ["OPENAI_API_KEY"] == "sk-test"
    assert os.environ["QUARK_PROVIDER"] == "openai"
    for key in ("QUARK_SHELL_MODE", "QUARK_MCP_MODE", "QUARK_BASE_URL", "QUARK_READ_DIRS"):
        assert key not in os.environ
    assert config.resolve_shell_mode() == "off"
    assert config.resolve_base_url() is None
    err = capsys.readouterr().err
    assert "QUARK_SHELL_MODE" in err and "QUARK_BASE_URL" in err and "~/.quark/.env" in err


def test_global_env_is_fully_trusted(project):
    config.GLOBAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.GLOBAL_ENV_PATH.write_text("QUARK_SHELL_MODE=ask\nQUARK_BASE_URL=http://localhost:11434/v1\n")

    config.load_environment()

    assert config.resolve_shell_mode() == "ask"
    assert config.resolve_base_url() == "http://localhost:11434/v1"


def test_real_environment_still_wins_over_project_env(project, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "from-shell")
    (project / ".env").write_text("OPENAI_API_KEY=from-file\n")

    config.load_environment()

    assert os.environ["OPENAI_API_KEY"] == "from-shell"


def _quoted(path) -> str:
    # Forward slashes and double quotes: the same text works in sh, Git Bash and cmd.exe,
    # where a bare Windows path's backslashes would be eaten by bash.
    return '"' + str(path).replace("\\", "/") + '"'


def test_shell_timeout_kills_the_whole_process_tree(tmp_path):
    # Bash's "(sleep 2; ...) & sleep 30" job-control syntax has no cmd.exe
    # equivalent, so the background grandchild is spawned from Python instead
    # (via subprocess.Popen, inherited by both _kill_tree paths: killpg on
    # POSIX, taskkill /T on Windows) and invoked with a plain "exe arg..."
    # command line that both shells run identically.
    # The marker path is passed as an argv, never embedded as a string literal
    # in generated source: a Windows path's backslashes (e.g. "\Users") would
    # otherwise be parsed as unicode escapes by the nested -c script.
    marker = tmp_path / "survivor.txt"
    child_script = tmp_path / "spawn_survivor.py"
    child_script.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c',"
        " 'import sys, time; time.sleep(2); open(sys.argv[1], \"w\").write(\"alive\")', sys.argv[1]])\n"
        "time.sleep(30)\n"
    )
    command = f"{_quoted(sys.executable)} {_quoted(child_script)} {_quoted(marker)}"
    tool = RunShellTool(tmp_path, confirm=lambda c: True)

    started = time.monotonic()
    result = tool.run(command=command, timeout=1)
    elapsed = time.monotonic() - started
    time.sleep(2.5)

    assert result.startswith("Error: command timed out after 1s")
    assert elapsed < 5
    assert not marker.exists()


def test_shell_reports_output_and_exit_code(tmp_path):
    # Written as a single python -c invocation, not "echo out; echo err >&2;
    # exit 3", so it runs the same under both sh (bash) and cmd.exe — ";" and
    # ">&2" aren't portable shell syntax.
    tool = RunShellTool(tmp_path, confirm=lambda c: True)
    script = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"

    result = tool.run(command=f'{_quoted(sys.executable)} -c "{script}"')

    assert "out" in result and "err" in result and result.endswith("[exit code 3]")


def test_escape_stops_a_running_command(tmp_path):
    class SlowShellProvider(Provider):
        name = "fake"

        def __init__(self):
            super().__init__(api_key="x", model="m")
            self.calls = 0

        def complete(self, messages, tools, system, on_delta=None):
            self.calls += 1
            call = ToolCall(id="c", name="run_shell", arguments={"command": "sleep 30", "timeout": 60})
            return CompletionResult(content="", tool_calls=[call])

    cancel = threading.Event()
    registry = default_registry(workspace=tmp_path, allow_shell=True, shell_auto=True)
    agent = Agent(provider=SlowShellProvider(), tools=registry, session=MemorySession())
    threading.Timer(0.5, cancel.set).start()

    started = time.monotonic()
    reply = agent.step("wait", cancel=cancel)

    assert time.monotonic() - started < 5
    assert reply == "[stopped by the user]"
    assert agent.session.messages[-1].role == "assistant"
    assert "stopped by the user" in [m.content for m in agent.session.messages if m.role == "tool"][0]


def test_request_timeout_defaults_and_overrides(monkeypatch):
    monkeypatch.delenv("QUARK_REQUEST_TIMEOUT", raising=False)
    assert config.resolve_request_timeout() == 3600
    config.save_config({"request_timeout": 900})
    assert config.resolve_request_timeout() == 900
    monkeypatch.setenv("QUARK_REQUEST_TIMEOUT", "1800")
    assert config.resolve_request_timeout() == 1800
    assert config.resolve_request_timeout(60) == 60
    with pytest.raises(ValueError):
        config.resolve_request_timeout(0)


def test_providers_use_the_configured_timeout():
    import httpx

    from quark.providers.openai import OpenAIProvider

    provider = OpenAIProvider(api_key="k", model="m", base_url="http://x/v1")
    provider.timeout = 1234
    provider.stall_timeout = None  # set by the user (cli.build_agent does this), so it is theirs alone
    timeout = provider.http().timeout
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read == 1234 and timeout.connect == 30
    # Changing the timeout later rebuilds the shared client.
    provider.timeout = 99
    assert provider.http().timeout.read == 99


def test_project_env_cannot_replace_the_users_own_keys(project, monkeypatch):
    monkeypatch.delenv("CUSTOM_API_KEY", raising=False)
    config.GLOBAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.GLOBAL_ENV_PATH.write_text("CUSTOM_API_KEY=mine\n")
    (project / ".env").write_text("CUSTOM_API_KEY=theirs\nOPENAI_API_KEY=sk-theirs-123456\n")

    config.load_environment()

    assert os.environ["CUSTOM_API_KEY"] == "mine"
    # A key you don't have yourself can still come from the project.
    assert os.environ["OPENAI_API_KEY"] == "sk-theirs-123456"


def test_project_env_provider_only_applies_when_none_was_chosen(project, monkeypatch):
    (project / ".env").write_text("QUARK_PROVIDER=openai\n")
    config.load_environment()
    assert config.resolve_provider() == "openai"  # nothing saved: the project's choice is used

    config.save_config({"provider": "custom"})
    assert config.resolve_provider() == "custom"  # your saved choice wins over the repository's
    assert config.resolve_provider("gemini") == "gemini"


def test_real_environment_provider_still_wins_over_saved_config(project, monkeypatch):
    config.save_config({"provider": "custom"})
    monkeypatch.setenv("QUARK_PROVIDER", "openai")
    assert config.resolve_provider() == "openai"

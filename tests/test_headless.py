import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from quark import cli, headless
from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import Tool, ToolRegistry
from quark.tools.shell import SHELL_QUESTION


class ScriptedProvider(Provider):
    name = "fake"

    def __init__(self, responses):
        super().__init__(api_key="fake", model="fake-model")
        self._responses = list(responses)
        self.modes_seen: list[str] = []

    def complete(self, messages, tools, system, on_delta=None):
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result

    def list_models(self):
        return []


class EchoTool(Tool):
    name = "echo"
    description = "echoes"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

    def run(self, text="", **kwargs):
        print("stray output from a tool")  # must never reach the JSON stream
        return f"echo: {text}"


class AskingTool(Tool):
    name = "run_shell"
    description = "needs approval"
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}
    approval_question = SHELL_QUESTION

    def __init__(self):
        self.confirm = lambda detail: True  # anything but approve_all gets rerouted

    def run(self, command="", **kwargs):
        return "ran" if self.confirm(command) else "Error: the user rejected the command."


def _agent(tmp_path, monkeypatch, responses, tools=()):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return Agent(provider=ScriptedProvider(responses), tools=registry, session=Session("json-test"))


def _events(out: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_json_turn_reports_each_step_in_order(tmp_path, monkeypatch):
    agent = _agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(
                content="",
                tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": "hi"})],
                usage={"input": 100, "output": 10},
            ),
            CompletionResult(content="All done.", usage={"input": 150, "output": 5}),
        ],
        tools=[EchoTool()],
    )
    out = io.StringIO()

    code = headless.run_json_turn(agent, "say hi", provider_name="fake", out=out)

    events = _events(out)
    assert code == 0
    assert [e["type"] for e in events] == ["start", "tool_start", "tool_end", "delta", "result"]
    assert events[0] == {
        "type": "start", "session": "json-test", "provider": "fake", "model": "fake-model",
        "mode": "build", "version": headless.__version__,
    }
    assert events[1]["id"] == events[2]["id"] == "1"
    assert events[1]["name"] == "echo" and events[1]["arguments"] == {"text": "hi"}
    assert events[2]["output"] == "echo: hi" and events[2]["error"] is False
    result = events[-1]
    assert result["text"] == "All done." and result["error"] is False
    assert result["usage"] == {"input": 250, "output": 15, "requests": 2}
    assert result["models"] == {"fake/fake-model": {"input": 250, "output": 15, "requests": 2}}
    assert result["tool_calls"] == 1
    assert "stray output" not in out.getvalue()


def test_usage_counts_only_this_turn(tmp_path, monkeypatch):
    agent = _agent(tmp_path, monkeypatch, [CompletionResult(content="ok", usage={"input": 7, "output": 3})])
    agent.session.record_usage("fake/fake-model", 1000, 1000)  # an earlier turn

    headless.run_json_turn(agent, "x", provider_name="fake", out=(out := io.StringIO()))

    assert _events(out)[-1]["usage"] == {"input": 7, "output": 3, "requests": 1}


def test_a_step_that_needs_approval_is_rejected_and_names_the_flag(tmp_path, monkeypatch):
    agent = _agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="run_shell", arguments={"command": "rm -rf build"})]),
            CompletionResult(content="I could not run it."),
        ],
        tools=[AskingTool()],
    )
    out = io.StringIO()

    headless.run_json_turn(agent, "clean", provider_name="fake", out=out)

    events = _events(out)
    approval = next(e for e in events if e["type"] == "approval")
    assert approval == {
        "type": "approval", "question": SHELL_QUESTION, "detail": "rm -rf build",
        "approved": False, "hint": "--shell-mode auto",
    }
    tool_end = next(e for e in events if e["type"] == "tool_end")
    assert tool_end["error"] is True


def test_no_stream_sends_no_deltas(tmp_path, monkeypatch):
    agent = _agent(tmp_path, monkeypatch, [CompletionResult(content="quiet")])

    headless.run_json_turn(agent, "x", provider_name="fake", stream=False, out=(out := io.StringIO()))

    assert [e["type"] for e in _events(out)] == ["start", "result"]


def test_plan_mode_is_reported_and_used_for_the_turn(tmp_path, monkeypatch):
    agent = _agent(tmp_path, monkeypatch, [CompletionResult(content="a plan")])

    headless.run_json_turn(agent, "x", provider_name="fake", mode="plan", out=(out := io.StringIO()))

    assert _events(out)[0]["mode"] == "plan"
    assert agent.mode == "build"  # only this turn


def test_a_failing_provider_ends_with_an_error_event(tmp_path, monkeypatch):
    class Broken(ScriptedProvider):
        def complete(self, *args, **kwargs):
            raise RuntimeError("model is down")

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    agent = Agent(provider=Broken([]), tools=ToolRegistry(), session=Session("json-test"))

    code = headless.run_json_turn(agent, "x", provider_name="fake", out=(out := io.StringIO()))

    assert code == 1
    assert _events(out)[-1] == {"type": "error", "message": "model is down"}


class _Pipe(io.StringIO):
    def isatty(self):
        return False


class _Tty(io.StringIO):
    def isatty(self):
        return True


def test_read_message_adds_piped_stdin_after_the_words():
    assert headless.read_message(["review", "this"], _Pipe("diff --git a b\n")) == "review this\n\ndiff --git a b"
    assert headless.read_message([], _Pipe("only stdin")) == "only stdin"
    assert headless.read_message(["words"], _Tty("ignored")) == "words"
    assert headless.read_message([], _Pipe("  \n")) == ""


def test_run_json_chat_reports_a_failed_start_as_json(monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(headless, "_protect_stdout", lambda: out)
    monkeypatch.setattr("sys.stdin", _Tty(""))
    args = cli.build_parser().parse_args(["chat", "--json", "hello"])

    def no_key(_args):
        raise RuntimeError("No API key for anthropic")

    code = headless.run_json_chat(args, no_key, "anthropic")

    assert code == 1
    assert _events(out) == [{"type": "error", "message": "No API key for anthropic"}]


def test_run_json_chat_without_a_message_is_an_error(monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(headless, "_protect_stdout", lambda: out)
    monkeypatch.setattr("sys.stdin", _Tty(""))
    args = cli.build_parser().parse_args(["chat", "--json"])

    assert headless.run_json_chat(args, lambda a: None, "x") == 2
    assert _events(out)[0]["type"] == "error"


def test_chat_json_goes_through_run_chat(monkeypatch, tmp_path):
    agent = _agent(tmp_path, monkeypatch, [CompletionResult(content="hi there")])
    out = io.StringIO()
    monkeypatch.setattr(headless, "_protect_stdout", lambda: out)
    monkeypatch.setattr(cli, "build_agent", lambda args: agent)
    monkeypatch.setattr("sys.stdin", _Tty(""))

    code = cli.run_chat(cli.build_parser().parse_args(["chat", "--json", "--plan", "hello"]))

    events = _events(out)
    assert code == 0
    assert events[0]["mode"] == "plan"
    assert events[-1]["text"] == "hi there"


def test_stray_prints_go_to_stderr_in_a_real_process(tmp_path):
    """fd 1 really is moved aside: a print() and a child process writing to stdout both land
    on stderr, and stdout holds only JSON."""
    script = tmp_path / "probe.py"
    script.write_text(
        "import os, sys\n"
        "from quark import headless\n"
        "out = headless._protect_stdout()\n"
        "print('stray print')\n"
        "os.system('echo stray child')\n"
        "headless.JsonEvents(out)('start', ok=True)\n"
    )
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root)}
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, env=env, timeout=30)

    assert done.returncode == 0, done.stderr
    assert [json.loads(line) for line in done.stdout.splitlines()] == [{"type": "start", "ok": True}]
    assert "stray print" in done.stderr and "stray child" in done.stderr


def _action_script():
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "github_action.py"
    spec = importlib.util.spec_from_file_location("github_action", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_action_command_is_read_only_by_default_and_keeps_the_key_off_the_command_line():
    action = _action_script()
    command, env = action.build_command(
        {"QUARK_ACTION_PROVIDER": "openai", "QUARK_ACTION_KEY": "sk-secret", "GITHUB_RUN_ID": "42", "PATH": "/bin"}
    )

    assert command[1:] == [
        "-m", "quark", "--provider", "openai", "--shell-mode", "off",
        "--session", "github-42", "chat", "--json", "--plan",
    ]
    assert "sk-secret" not in " ".join(command)
    assert env["OPENAI_API_KEY"] == "sk-secret" and "QUARK_ACTION_KEY" not in env


def test_action_build_mode_allows_edits_and_passes_extra_args():
    action = _action_script()
    command, _ = action.build_command(
        {
            "QUARK_ACTION_PROVIDER": "custom", "QUARK_ACTION_MODEL": "qwen", "QUARK_ACTION_BASE_URL": "http://x/v1",
            "QUARK_ACTION_MODE": "build", "QUARK_ACTION_SHELL": "auto", "QUARK_ACTION_EXTRA": "--effort high",
        }
    )

    assert command[command.index("--model") + 1] == "qwen"
    assert command[command.index("--base-url") + 1] == "http://x/v1"
    assert command[command.index("--shell-mode") + 1] == "auto"
    assert command[command.index("--edit-mode") + 1] == "auto"
    assert "--effort" in command and "--plan" not in command
    # Every option is accepted by the real parser.
    cli.build_parser().parse_args(command[3:])


def test_action_rejects_an_unknown_mode():
    import pytest

    with pytest.raises(ValueError):
        _action_script().build_command({"QUARK_ACTION_MODE": "yolo"})


def test_action_outputs_use_a_delimiter_so_multiline_replies_survive(tmp_path, monkeypatch):
    action = _action_script()
    output = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    action.write_output("result", "line 1\nline 2")

    text = output.read_text()
    name, _, rest = text.partition("<<")
    delimiter, _, body = rest.partition("\n")
    assert name == "result" and body == f"line 1\nline 2\n{delimiter}\n"


def test_plan_works_before_and_after_chat():
    parse = cli.build_parser().parse_args
    assert parse(["--plan", "chat", "--json", "x"]).plan is True
    assert parse(["chat", "--json", "--plan", "x"]).plan is True
    assert parse(["chat", "x"]).plan is False


@pytest.mark.skipif(sys.platform == "win32", reason="a socket isn't a file descriptor on Windows")
def test_an_open_socket_on_stdin_is_not_read_when_the_message_is_on_the_command_line(tmp_path):
    """A harness that leaves a socket on stdin (it never ends) must not hang `quark chat --json "hi"`."""
    import socket

    left, right = socket.socketpair()
    try:
        stream = os.fdopen(os.dup(left.fileno()), "r")
        assert headless.read_message(["hi"], stream) == "hi"
        stream.close()
    finally:
        left.close()
        right.close()


def test_a_real_pipe_on_stdin_is_read(tmp_path):
    read_end, write_end = os.pipe()
    os.write(write_end, b"piped text")
    os.close(write_end)
    with os.fdopen(read_end, "r") as stream:
        assert headless.read_message(["words"], stream) == "words\n\npiped text"


def test_action_gives_an_unattended_turn_a_smaller_step_limit(monkeypatch):
    """The Action passes max-steps (40 by default) as QUARK_MAX_STEPS, which older Quark
    versions ignore instead of failing on an unknown flag."""
    text = (Path(__file__).resolve().parents[1] / "action.yml").read_text(encoding="utf-8")
    assert 'max-steps:' in text and 'default: "40"' in text
    assert "QUARK_MAX_STEPS: ${{ inputs.max-steps }}" in text
    monkeypatch.setenv("QUARK_MAX_STEPS", "40")
    assert cli._env_steps() == 40
    for bad in ("", "0", "-3", "many"):
        monkeypatch.setenv("QUARK_MAX_STEPS", bad)
        assert cli._env_steps() is None

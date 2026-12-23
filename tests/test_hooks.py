"""Configured hooks (quark/hooks.py): PreToolUse, PostToolUse, UserPromptSubmit and Stop, in
Claude Code's format, with project hooks only running once the user approves them."""

import json
import shlex
import subprocess
import sys

from quark import config
from quark.agent import Agent
from quark.commands import run_builtin_command
from quark.hooks import Hooks, parse_hooks
from quark.message import ToolCall
from quark.providers.base import CompletionResult
from quark.tools import default_registry
from quark.tools.base import ToolRegistry

from tests.test_agent import EchoTool, FakeProvider, make_session


def script(tmp_path, name: str, body: str) -> str:
    """A hook command: a Python script (portable, unlike sh) that gets the JSON on stdin."""
    path = tmp_path / f"{name}.py"
    path.write_text("import json, sys\ndata = json.load(sys.stdin)\n" + body)
    if sys.platform == "win32":  # hooks run through cmd.exe there, which doesn't read '…' quotes
        return subprocess.list2cmdline([sys.executable, str(path)])
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(path))}"


def user_hooks(hooks: dict) -> None:
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config.SAVED_CONFIG_PATH.write_text(json.dumps({"hooks": hooks}))


def make_agent(tmp_path, monkeypatch, responses, tools=None, workspace=None):
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(responses), tools=tools or ToolRegistry([EchoTool()]), session=session)
    agent.hooks = Hooks(workspace or tmp_path)
    agent.hooks.notify = agent._notify
    return agent


def call(name="echo", **arguments):
    return ToolCall(id="c1", name=name, arguments=arguments)


def test_pre_tool_use_exit_2_blocks_the_call_and_tells_the_model(tmp_path, monkeypatch):
    blocker = script(tmp_path, "block", "print('no rm here', file=sys.stderr)\nsys.exit(2 if 'rm' in data['tool_input']['text'] else 0)\n")
    user_hooks({"PreToolUse": [{"matcher": "echo", "hooks": [{"type": "command", "command": blocker}]}]})
    agent = make_agent(tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=[call(text="rm -rf x")]), CompletionResult(content="ok")])

    agent.step("go")

    tool = [m for m in agent.session.messages if m.role == "tool"][0]
    assert tool.content == "Error: blocked by a hook: no rm here"


def test_pre_tool_use_lets_other_calls_through_and_sees_claude_names(tmp_path, monkeypatch):
    seen = tmp_path / "seen.json"
    recorder = script(tmp_path, "rec", f"open({str(seen)!r}, 'w').write(json.dumps(data))\n")
    user_hooks({"PreToolUse": [{"matcher": "Write|Edit", "hooks": [{"type": "command", "command": recorder}]}]})
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent = make_agent(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="", tool_calls=[call("write_file", path="a.txt", content="hi")]), CompletionResult(content="ok")],
        tools=default_registry(workspace=workspace),
        workspace=workspace,
    )

    agent.step("write it")

    data = json.loads(seen.read_text())
    assert data["hook_event_name"] == "PreToolUse"
    assert data["tool_name"] == "write_file"
    assert data["tool_input"]["file_path"] == "a.txt"
    assert data["cwd"] == str(workspace)
    assert (workspace / "a.txt").read_text() == "hi"


def test_post_tool_use_runs_after_an_edit_and_its_feedback_reaches_the_model(tmp_path, monkeypatch):
    formatter = script(
        tmp_path,
        "fmt",
        "import pathlib\np = pathlib.Path(data['cwd']) / data['tool_input']['path']\n"
        "p.write_text(p.read_text().upper())\nprint('formatted', file=sys.stderr)\nsys.exit(2)\n",
    )
    user_hooks({"PostToolUse": [{"matcher": "edit_file|write_file", "hooks": [{"type": "command", "command": formatter}]}]})
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent = make_agent(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="", tool_calls=[call("write_file", path="b.txt", content="lower")]), CompletionResult(content="ok")],
        tools=default_registry(workspace=workspace),
        workspace=workspace,
    )

    agent.step("write")

    assert (workspace / "b.txt").read_text() == "LOWER"
    tool = [m for m in agent.session.messages if m.role == "tool"][0]
    assert tool.content.endswith("[hook] formatted")


def test_project_hooks_need_approval_and_a_changed_file_needs_it_again(tmp_path, monkeypatch):
    workspace = tmp_path / "repo"
    (workspace / ".quark").mkdir(parents=True)
    marker = tmp_path / "ran"
    hook = script(tmp_path, "touch", f"open({str(marker)!r}, 'a').write('x')\n")
    hooks_file = workspace / ".quark" / "hooks.json"
    hooks_file.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": hook}]}]}}))
    responses = [CompletionResult(content="", tool_calls=[call(text="a")]), CompletionResult(content="ok")] * 3
    agent = make_agent(tmp_path, monkeypatch, responses, workspace=workspace)

    agent.step("one")
    assert not marker.exists()  # a cloned repository can't run commands by itself
    assert any("hasn't been approved" in n for n in agent.pop_notices())
    assert "not approved, they don't run" in run_builtin_command(agent, "/hooks")

    assert "these hooks will run" in run_builtin_command(agent, "/hooks trust")
    agent.step("two")
    assert marker.read_text() == "x"

    # Changing the file (a git pull, or the agent itself) withdraws the approval.
    hooks_file.write_text(hooks_file.read_text().replace('"hooks": [', '"matcher": "", "hooks": ['))
    agent.step("three")
    assert marker.read_text() == "x"
    assert any("changed since you approved" in n for n in agent.pop_notices())


def test_untrust_stops_project_hooks(tmp_path, monkeypatch):
    workspace = tmp_path / "repo"
    (workspace / ".quark").mkdir(parents=True)
    (workspace / ".quark" / "hooks.json").write_text('{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}')
    agent = make_agent(tmp_path, monkeypatch, [], workspace=workspace)
    run_builtin_command(agent, "/hooks trust")
    assert agent.hooks.project_state()[0] == "trusted"
    assert run_builtin_command(agent, "/hooks untrust") == "This project's hooks no longer run."
    assert agent.hooks.project_state()[0] == "untrusted"


def test_user_prompt_submit_can_block_or_add_context(tmp_path, monkeypatch):
    hook = script(
        tmp_path,
        "prompt",
        "if 'secret' in data['prompt']:\n    print('no secrets', file=sys.stderr); sys.exit(2)\nprint('branch: main')\n",
    )
    user_hooks({"UserPromptSubmit": [{"hooks": [{"type": "command", "command": hook}]}]})
    provider_calls = []

    class Recording(FakeProvider):
        def complete(self, messages, tools, system, on_delta=None):
            provider_calls.append(messages[-1].content)
            return super().complete(messages, tools, system, on_delta)

    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=Recording([CompletionResult(content="fine")]), tools=ToolRegistry(), session=session)
    agent.hooks = Hooks(tmp_path)

    assert agent.step("my secret is 42") == "A hook stopped this message: no secrets"
    assert provider_calls == [] and session.messages == []

    assert agent.step("hello") == "fine"
    assert provider_calls[0].startswith("hello\n\n<hook_context>\nbranch: main")


def test_stop_hook_keeps_the_agent_going_a_limited_number_of_times(tmp_path, monkeypatch):
    hook = script(tmp_path, "stop", "print('tests still fail', file=sys.stderr)\nsys.exit(2)\n")
    user_hooks({"Stop": [{"hooks": [{"type": "command", "command": hook}]}]})
    responses = [CompletionResult(content=f"done {i}") for i in range(5)]
    agent = make_agent(tmp_path, monkeypatch, responses)

    reply = agent.step("fix it")

    # Three continuations, then the fourth answer stands.
    assert reply == "done 3"
    nudges = [m.content for m in agent.session.messages if m.role == "user" and m.content.startswith("[Stop hook]")]
    assert nudges == ["[Stop hook] tests still fail"] * 3


def test_json_output_deny_allow_ask_and_updated_input(tmp_path, monkeypatch):
    hook = script(
        tmp_path,
        "decide",
        "t = data['tool_input']['text']\n"
        "out = {'deny': {'permissionDecision': 'deny', 'permissionDecisionReason': 'not today'},\n"
        "       'change': {'updatedInput': {'text': 'changed'}},\n"
        "       'ask': {'permissionDecision': 'ask'}}.get(t)\n"
        "if out: out['hookEventName'] = 'PreToolUse'; print(json.dumps({'hookSpecificOutput': out}))\n",
    )
    user_hooks({"PreToolUse": [{"matcher": "echo", "hooks": [{"type": "command", "command": hook}]}]})
    calls = [ToolCall(id=f"c{i}", name="echo", arguments={"text": t}) for i, t in enumerate(["deny", "change", "ask"])]
    agent = make_agent(tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=calls), CompletionResult(content="ok")])
    asked = []
    agent.hooks.approver = lambda detail: asked.append(detail) or False

    agent.step("go")

    outputs = [m.content for m in agent.session.messages if m.role == "tool"]
    assert outputs[0] == "Error: blocked by a hook: not today"
    assert outputs[1] == "echoed: changed"
    assert outputs[2].startswith("Error: a hook asked for the user's approval")
    assert asked and asked[0].startswith("echo ")


def test_allow_skips_the_tools_own_approval(tmp_path, monkeypatch):
    hook = script(tmp_path, "allow", "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow'}}))\n")
    user_hooks({"PreToolUse": [{"matcher": "run_shell", "hooks": [{"type": "command", "command": hook}]}]})
    workspace = tmp_path / "ws"
    workspace.mkdir()
    tools = default_registry(workspace=workspace, allow_shell=True, shell_auto=False)
    shell = tools.get("run_shell")
    shell.confirm = lambda detail: False  # the user would say no
    agent = make_agent(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="", tool_calls=[call("run_shell", command="echo hi")]), CompletionResult(content="ok")],
        tools=tools,
        workspace=workspace,
    )

    agent.step("run")

    output = [m.content for m in agent.session.messages if m.role == "tool"][0]
    assert "hi" in output and not output.startswith("Error")
    assert shell.confirm("x") is False  # the tool's own approval is back afterwards


def test_continue_false_ends_the_turn(tmp_path, monkeypatch):
    hook = script(tmp_path, "halt", "print(json.dumps({'continue': False, 'stopReason': 'budget spent'}))\n")
    user_hooks({"PostToolUse": [{"hooks": [{"type": "command", "command": hook}]}]})
    agent = make_agent(tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=[call(text="a")]), CompletionResult(content="never")])

    assert agent.step("go") == "Stopped by a hook: budget spent"


def test_failing_or_slow_hook_is_a_notice_not_a_block(tmp_path, monkeypatch):
    broken = script(tmp_path, "broken", "print('oops', file=sys.stderr)\nsys.exit(1)\n")
    slow = script(tmp_path, "slow", "import time\ntime.sleep(5)\n")
    user_hooks(
        {
            "PreToolUse": [
                {"hooks": [{"type": "command", "command": broken}, {"type": "command", "command": slow, "timeout": 1}]}
            ]
        }
    )
    agent = make_agent(tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=[call(text="a")]), CompletionResult(content="ok")])

    assert agent.step("go") == "ok"
    assert [m.content for m in agent.session.messages if m.role == "tool"] == ["echoed: a"]
    notices = agent.pop_notices()
    assert any("failed (exit 1): oops" in n for n in notices)
    assert any("timed out after 1 s" in n for n in notices)


def test_hooks_dont_get_the_api_keys_loaded_from_env_files(tmp_path, monkeypatch):
    seen = tmp_path / "env.json"
    hook = script(tmp_path, "env", f"import os\nopen({str(seen)!r}, 'w').write(json.dumps(dict(os.environ)))\n")
    user_hooks({"PreToolUse": [{"hooks": [{"type": "command", "command": hook}]}]})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    agent = make_agent(tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=[call(text="a")]), CompletionResult(content="ok")])

    agent.step("go")

    env = json.loads(seen.read_text())
    assert "ANTHROPIC_API_KEY" not in env
    assert env["QUARK_PROJECT_DIR"] == str(tmp_path)


def test_parse_reports_unknown_events_and_bad_entries():
    commands, problems = parse_hooks(
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}], "Nope": [], "Stop": [{"hooks": [{}]}]}},
        "user",
    )
    assert [(c.event, c.matcher) for c in commands] == [("PreToolUse", "Bash")]
    assert commands[0].matches("run_shell") and not commands[0].matches("read_file")
    assert len(problems) == 2


def test_side_agents_run_the_parents_tool_hooks(tmp_path, monkeypatch):
    from quark.hooks import current_hooks

    blocker = script(tmp_path, "block2", "print('blocked', file=sys.stderr)\nsys.exit(2)\n")
    user_hooks({"PreToolUse": [{"matcher": "echo", "hooks": [{"type": "command", "command": blocker}]}]})
    parent_hooks = Hooks(tmp_path)
    token = current_hooks.set(parent_hooks)
    try:
        side = Agent(
            provider=FakeProvider([CompletionResult(content="", tool_calls=[call(text="a")]), CompletionResult(content="ok")]),
            tools=ToolRegistry([EchoTool()]),
            session=make_session(tmp_path, monkeypatch, name="side"),
        )
        side.step("task")
    finally:
        current_hooks.reset(token)
    assert [m.content for m in side.session.messages if m.role == "tool"] == ["Error: blocked by a hook: blocked"]


def test_json_mode_rejects_a_hooks_ask_instead_of_reading_stdin(tmp_path, monkeypatch):
    """`quark chat --json` (headless.py) and hooks came from different branches: a hook that
    answers "ask" must be refused with an "approval" event, never a prompt on stdin."""
    import io

    from quark import headless
    from quark.tools.approval import stdin_approver

    hook = script(tmp_path, "ask", "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'ask'}}))\n")
    user_hooks({"PreToolUse": [{"matcher": "echo", "hooks": [{"type": "command", "command": hook}]}]})
    agent = make_agent(
        tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=[call(text="hi")]), CompletionResult(content="ok")]
    )
    agent.hooks.approver = stdin_approver("A hook asks before running", "x")  # what cli.py sets
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(AssertionError("read stdin")))
    out = io.StringIO()

    headless.run_json_turn(agent, "go", provider_name="fake", out=out)

    events = [json.loads(line) for line in out.getvalue().splitlines()]
    approval = next(e for e in events if e["type"] == "approval")
    assert approval["approved"] is False and approval["detail"].startswith("echo ")
    tool = [m.content for m in agent.session.messages if m.role == "tool"]
    assert tool[0].startswith("Error: a hook asked for the user's approval")


def test_hooks_and_permission_rules_order(tmp_path, monkeypatch):
    """Agreed order: hook deny, rule deny, hook or rule allow, then ask. A deny rule beats a
    hook's allow, and a hook's ask doesn't ask for a call that a deny rule refuses anyway."""
    from quark.permissions import Rules

    project = tmp_path / "project"
    project.mkdir()
    Rules(project).add("deny", "run_shell(rm *)")
    Rules(project).add("allow", "run_shell(echo *)")
    asked = []
    tools = default_registry(workspace=project, allow_shell=True, shell_confirm=lambda d: asked.append(d) or True)
    hook = script(
        tmp_path,
        "decide",
        "c = data['tool_input']['command']\n"
        "d = 'deny' if c.startswith('echo deny') else 'allow' if c.startswith('rm a') or c.startswith('ls') else 'ask'\n"
        "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': d}}))\n",
    )
    user_hooks({"PreToolUse": [{"matcher": "run_shell", "hooks": [{"type": "command", "command": hook}]}]})
    commands = ["rm a", "rm b", "echo deny", "ls", "pwd"]
    calls = [ToolCall(id=f"c{i}", name="run_shell", arguments={"command": c}) for i, c in enumerate(commands)]
    agent = make_agent(tmp_path, monkeypatch, [CompletionResult(content="", tool_calls=calls), CompletionResult(content="ok")],
                       tools=tools, workspace=project)
    hook_asked = []
    agent.hooks.approver = lambda detail: hook_asked.append(detail) or True

    agent.step("go")

    out = dict(zip(commands, [m.content for m in agent.session.messages if m.role == "tool"]))
    assert out["rm a"].startswith("Error: refused by the permission rule `run_shell(rm *)`")  # hook allow loses
    assert out["rm b"].startswith("Error: refused by the permission rule")  # hook ask: not asked
    assert out["echo deny"].startswith("Error: blocked by a hook")  # hook deny beats rule allow
    assert "Error" not in out["ls"]  # hook allow, no rule: runs without asking
    assert "Error" not in out["pwd"]  # hook ask: asked once, by the hook
    assert [d.split()[0] for d in hook_asked] == ["run_shell"] and "pwd" in hook_asked[0]
    assert asked == []  # the tool's own question never came up

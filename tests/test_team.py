"""/equipo: the bundled roles, /equipo init, and a whole team turn on a scripted provider."""

import subprocess
import sys
from pathlib import Path

from quark.agent import Agent
from quark.checkpoints import CheckpointStore, rewind_command
from quark.commands import is_routed_message, run_builtin_command
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.team import CHAIN, OLLAMA_MODELS, ROLES, bundled_roles, resolve_roles, team_task
from quark.tools import default_registry
from quark.tools.approval import approve_all
from quark.user_agents import load_agent

# Forward slashes: on Windows run_shell uses Git Bash, which reads the backslashes in
# C:\...\python.exe as escapes.
PYTHON = Path(sys.executable).as_posix()

ROLE_OF = {
    "You are the architect": "arquitecto",
    "You are the senior developer": "senior",
    "You are the junior developer": "junior",
    "You are the code reviewer": "reviewer",
}


class TeamProvider(Provider):
    """Answers as whichever role its system prompt names, and records which role ran on
    which model with which tools."""

    name = "fake"

    def __init__(self, model="main-model", fail_role=None):
        super().__init__(api_key="fake", model=model)
        self.calls: list[tuple[str, str, list[str]]] = []
        self.fail_role = fail_role

    def complete(self, messages, tools, system, on_delta=None):
        role = next((r for text, r in ROLE_OF.items() if text in system), "main")
        tool_names = sorted(t.name for t in tools)
        self.calls.append((role, self.model, tool_names))
        if role == self.fail_role:
            raise RuntimeError("model not found")
        done = messages[-1].role == "tool"
        if role == "arquitecto":
            return CompletionResult(content="Plan: 1. add calc.py with add(a, b). 2. test it.")
        if role == "senior" and not done:
            return CompletionResult(
                content="",
                tool_calls=[ToolCall(id="w1", name="write_file", arguments={"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})],
            )
        if role == "senior":
            return CompletionResult(content="Added calc.py with add().")
        if role == "junior" and not any(m.role == "tool" for m in messages):
            return CompletionResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id="t1",
                        name="write_file",
                        arguments={"path": "test_calc.py", "content": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"},
                    )
                ],
            )
        if role == "junior" and "run_shell" in tool_names and messages[-1].tool_call_id == "t1":
            return CompletionResult(
                content="",
                tool_calls=[ToolCall(id="t2", name="run_shell", arguments={"command": f'"{PYTHON}" -m pytest -q test_calc.py'})],
            )
        if role == "junior":
            return CompletionResult(content=f"Tests written. Last tool output:\n{messages[-1].content}")
        if role == "reviewer":
            return CompletionResult(content="Looks fine.\nVerdict: approve")
        return CompletionResult(content="main agent answer")


def init_git_repo(path) -> None:
    run = lambda *args: subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    run("init", "-q")
    (path / "README.md").write_text("hello\n")
    run("add", "README.md")
    run("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")


def make_agent(tmp_path, monkeypatch, provider, shell=True, checkpoints=False, **registry):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr("quark.config.CONFIG_DIR", tmp_path / "home" / ".quark")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    init_git_repo(workspace)
    tools = default_registry(workspace=workspace, allow_shell=shell, **{"shell_auto": True, **registry})
    agent = Agent(
        provider=provider,
        tools=tools,
        session=Session("team", workspace=workspace),
        checkpoints=CheckpointStore(workspace) if checkpoints else None,
    )
    agent.profiles = None
    return agent, workspace


def test_seven_bundled_roles_parse_with_tools_and_a_model():
    roles = bundled_roles()
    assert sorted(roles) == sorted(ROLES)
    for name, role in roles.items():
        assert role.description and role.prompt
        assert role.model == "inherit"
        _, unknown = role.allowed_tools(["read_file"])
        assert unknown == [], (name, unknown)
    available = ["read_file", "write_file", "edit_file", "delete_file", "list_dir", "search_files", "web_search", "web_fetch", "run_shell"]
    assert "run_shell" not in roles["reviewer"].allowed_tools(available)[0]
    assert "write_file" not in roles["reviewer"].allowed_tools(available)[0]
    assert "run_shell" not in roles["arquitecto"].allowed_tools(available)[0]
    assert "web_fetch" in roles["researcher"].allowed_tools(available)[0]
    assert "run_shell" in roles["senior"].allowed_tools(available)[0]


def test_team_task_and_routing():
    assert team_task("/equipo add a calculator") == "add a calculator"
    assert team_task("/team fix it") == "fix it"
    assert team_task("/equipo") is None
    assert team_task("/equipo init") is None
    assert team_task("/equipo roles") is None
    assert team_task("equipo do it") is None
    assert is_routed_message("/equipo do it")
    assert not is_routed_message("/equipo init")


def test_roster_and_init(tmp_path, monkeypatch):
    agent, workspace = make_agent(tmp_path, monkeypatch, TeamProvider())
    text = run_builtin_command(agent, "/equipo")
    assert "arquitecto" in text and "reviewer" in text and "bundled template" in text
    assert run_builtin_command(agent, "/equipo do the thing") is None

    text = run_builtin_command(agent, "/equipo init")
    assert "Wrote 7 role(s)" in text
    written = workspace / ".agents" / "agents" / "senior.md"
    assert load_agent(written, "senior").model == "inherit"
    written.write_text(written.read_text().replace("model: inherit", "model: my-model"))
    assert "left as they are" in run_builtin_command(agent, "/equipo init")
    assert resolve_roles(workspace)["senior"].model == "my-model"
    assert "my-model" in run_builtin_command(agent, "/equipo")


def test_init_on_ollama_writes_each_roles_model(tmp_path, monkeypatch):
    provider = TeamProvider()
    provider.is_ollama = True
    agent, workspace = make_agent(tmp_path, monkeypatch, provider)
    run_builtin_command(agent, "/equipo init")
    for name in ROLES:
        assert load_agent(workspace / ".agents" / "agents" / f"{name}.md", name).model == OLLAMA_MODELS[name]


def test_team_turn_runs_the_chain_and_merges_each_step(tmp_path, monkeypatch):
    provider = TeamProvider()
    agent, workspace = make_agent(tmp_path, monkeypatch, provider, checkpoints=True)
    (workspace / ".agents" / "agents").mkdir(parents=True)
    run_builtin_command(agent, "/equipo init")
    reviewer = workspace / ".agents" / "agents" / "reviewer.md"
    reviewer.write_text(reviewer.read_text().replace("model: inherit", "model: review-model"))
    streamed: list[str] = []
    tools_seen: list[tuple] = []

    reply = agent.step("/equipo add calc.add", on_delta=streamed.append, on_tool=lambda n, a, o: tools_seen.append((n, a.get("agent"), o is None)))

    assert [call[0] for call in provider.calls if call[0] != "main"][:1] == ["arquitecto"]
    order = []
    for role, _, _ in provider.calls:
        if not order or order[-1] != role:
            order.append(role)
    assert order == list(CHAIN)
    models = {role: model for role, model, _ in provider.calls}
    assert models["reviewer"] == "review-model" and models["senior"] == "main-model"
    tools_by_role = {role: names for role, _, names in provider.calls}
    assert "write_file" not in tools_by_role["arquitecto"] and "run_shell" not in tools_by_role["arquitecto"]
    assert "run_shell" in tools_by_role["junior"]
    assert tools_by_role["reviewer"] == ["list_dir", "read_file", "search_files"]
    # The senior's file reached the workspace, and the junior's tests ran against it.
    assert (workspace / "calc.py").read_text().startswith("def add")
    assert (workspace / "test_calc.py").exists()
    # The caches the junior's test run left in its copy stay there.
    assert not (workspace / "__pycache__").exists() and not (workspace / ".pytest_cache").exists()
    assert "Binary files" not in "".join(streamed)
    assert "1 passed" in "".join(streamed)
    assert "Reviewer: approved." in "".join(streamed)
    assert "### 1/4 · arquitecto" in "".join(streamed)
    assert [t for t in tools_seen if t[0] == "spawn_agent"][0] == ("spawn_agent", "arquitecto", True)
    # One user turn and one answer in the session, so the conversation can go on from it.
    roles = [m.role for m in agent.session.messages]
    assert roles == ["user", "assistant"]
    stored = agent.session.messages[-1].content
    assert "## senior" in stored and "/equipo: add calc.add" in stored and "Plan: 1." in stored
    # The reply is the last streamed piece (reviewer + closing line), not everything again.
    assert reply.startswith("Looks fine.") and "".join(streamed).endswith(reply)
    assert "Files changed: calc.py, test_calc.py." in reply
    # /undo takes back every file the team wrote.
    rewind_command(agent, "", undo=True)
    assert not (workspace / "calc.py").exists() and not (workspace / "test_calc.py").exists()


def test_team_stops_when_the_senior_fails(tmp_path, monkeypatch):
    provider = TeamProvider(fail_role="senior")
    agent, _ = make_agent(tmp_path, monkeypatch, provider)
    reply = agent.step("/equipo do it")
    assert "Stopped: the senior failed" in reply
    assert "junior" not in {role for role, _, _ in provider.calls}
    assert "/equipo init" in reply  # where to fix the model


def test_a_failed_junior_is_said_even_when_the_reviewer_approves(tmp_path, monkeypatch):
    agent, _ = make_agent(tmp_path, monkeypatch, TeamProvider(fail_role="junior"))
    reply = agent.step("/equipo do it")
    assert "Reviewer: approved." in reply
    assert "The junior failed, so the change has no new tests." in reply


def test_team_gets_the_shell_that_progressive_tools_keep_locked(tmp_path, monkeypatch):
    provider = TeamProvider()
    asked = []
    agent, _ = make_agent(
        tmp_path, monkeypatch, provider, progressive=True, shell_auto=False,
        shell_confirm=lambda command: asked.append(command) or True,
    )
    listing = run_builtin_command(agent, "/equipo")
    assert "shell is off" not in listing and "run_shell" in listing
    assert agent.tools.get("run_shell") is None  # listing the roles doesn't unlock it

    assert "Reviewer: approved." in agent.step("/equipo add calc")
    assert any("run_shell" in names for _, _, names in provider.calls)
    assert asked and "pytest" in asked[0]  # approved by the user's own callback, not skipped


def test_progressive_team_without_shell_stays_without_it(tmp_path, monkeypatch):
    provider = TeamProvider()
    agent, _ = make_agent(tmp_path, monkeypatch, provider, shell=False, progressive=True)
    assert "shell is off" in run_builtin_command(agent, "/equipo")
    agent.step("/equipo add calc")
    assert all("run_shell" not in names for _, _, names in provider.calls)


def test_team_without_shell_and_in_plan_mode(tmp_path, monkeypatch):
    provider = TeamProvider()
    agent, workspace = make_agent(tmp_path, monkeypatch, provider, shell=False)
    assert "shell is off" in run_builtin_command(agent, "/equipo")
    agent.step("/equipo add calc")
    assert all("run_shell" not in names for _, _, names in provider.calls)
    assert (workspace / "calc.py").exists()

    agent.mode = "plan"
    before = len(provider.calls)
    assert "doesn't run in Plan mode" in agent.step("/equipo add more")
    assert len(provider.calls) == before


def test_profile_field_picks_a_profile_provider(tmp_path, monkeypatch):
    from quark.tools.subagent import SpawnAgentTool
    from quark.user_agents import AgentDefinition

    main = TeamProvider(model="main-model")
    other = TeamProvider(model="profile-model")

    class Profiles:
        specs = {"cloud": {}}

        def get(self, name):
            if name != "cloud":
                raise ValueError(f"No profile named '{name}'")
            return other

    workspace = tmp_path / "ws"
    workspace.mkdir()
    init_git_repo(workspace)
    good = AgentDefinition(name="arquitecto", description="d", prompt="You are the architect", tools=["Read"], profile="cloud")
    bad = AgentDefinition(name="x", description="d", prompt="You are the architect", tools=["Read"], profile="missing")
    tool = SpawnAgentTool(workspace, main, confirm=approve_all, agents=[good, bad])
    tool.profiles = Profiles()
    tool.run(task="plan", agent="arquitecto")
    assert other.calls and not main.calls
    output = tool.run(task="plan", agent="x")
    assert main.calls and "profile 'missing' not available" in output


def test_equipo_from_telegram(tmp_path, monkeypatch):
    from test_telegram import make_bridge, run_until

    agent, workspace = make_agent(tmp_path, monkeypatch, TeamProvider())
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], build=lambda args: agent)
    api.push_text("/equipo")
    run_until(bridge, api, lambda: any("The team" in t for t in api.sent()))
    api.push_text("/equipo add calc")
    run_until(bridge, api, lambda: any("Reviewer: approved." in t for t in api.sent() + api.edits()), timeout=30)
    assert (workspace / "calc.py").exists()


async def test_equipo_from_the_tui(tmp_path, monkeypatch):
    import asyncio

    from quark.tui import PromptArea, QuarkTUI

    agent, workspace = make_agent(tmp_path, monkeypatch, TeamProvider())
    app = QuarkTUI(agent=agent, provider_label="fake/main-model")
    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", PromptArea)
        prompt.value = "/equipo"
        await pilot.press("enter")
        await pilot.pause()
        assert "The team" in app.query(".bubble.system .content").last().source
        prompt.value = "/equipo add calc"
        await pilot.press("enter")
        for _ in range(100):
            await asyncio.sleep(0.05)
            if not app._busy and (workspace / "calc.py").exists():
                break
        assert (workspace / "calc.py").exists()
        assert len(app.query(".bubble.user")) == 1


class NoVerdictProvider(TeamProvider):
    def complete(self, messages, tools, system, on_delta=None):
        result = super().complete(messages, tools, system, on_delta)
        if "Verdict" in result.content:
            return CompletionResult(content="I read it.")
        return result


def test_a_review_without_a_verdict_is_called_unreviewed(tmp_path, monkeypatch):
    agent, _ = make_agent(tmp_path, monkeypatch, NoVerdictProvider())
    reply = agent.step("/equipo add calc.add")
    assert "Reviewer: no verdict" in reply


class BrokenSeniorProvider(TeamProvider):
    """The senior leaves an IndentationError (the case from the core review); in the
    round of fixes it repairs it, unless `stubborn`."""

    def __init__(self, stubborn=False, reviewer_verdict="approve", broken="def add(a, b):\nreturn a + b\n"):
        super().__init__()
        self.stubborn = stubborn
        self.broken = broken
        self.reviewer_verdict = reviewer_verdict
        self.briefs: dict[str, list[str]] = {}

    def complete(self, messages, tools, system, on_delta=None):
        role = next((r for text, r in ROLE_OF.items() if text in system), "main")
        brief = messages[0].content
        if not any(m.role == "tool" for m in messages):
            self.briefs.setdefault(role, []).append(brief)
        fixing = "Problems to fix now" in brief
        if role == "senior" and fixing and messages[-1].role != "tool":
            # Overwriting a file takes reading it first.
            self.calls.append((role, self.model, []))
            return CompletionResult(content="", tool_calls=[ToolCall(id="r1", name="read_file", arguments={"path": "calc.py"})])
        if role == "senior" and (messages[-1].role != "tool" or messages[-1].tool_call_id == "r1"):
            self.calls.append((role, self.model, []))
            content = self.broken if not fixing or self.stubborn else "def add(a, b):\n    return a + b\n"
            return CompletionResult(
                content="", tool_calls=[ToolCall(id="w1", name="write_file", arguments={"path": "calc.py", "content": content})]
            )
        if role == "senior":
            self.calls.append((role, self.model, []))
            return CompletionResult(content="Fixed the indentation." if fixing else "Added calc.py.")
        if role == "reviewer":
            self.calls.append((role, self.model, []))
            second = "second look" in brief
            verdict = "approve" if second and not self.stubborn else self.reviewer_verdict
            return CompletionResult(content=f"Reviewed.\nVerdict: {verdict}")
        return super().complete(messages, tools, system, on_delta)


def _team_agent_with_tests(tmp_path, monkeypatch, provider, shell=True):
    monkeypatch.setenv("QUARK_TEAM_TEST_COMMAND", f'"{PYTHON}" -B -m pytest -q -p no:cacheprovider')
    agent, workspace = make_agent(tmp_path, monkeypatch, provider, shell=shell)
    return agent, workspace


def test_team_catches_broken_code_and_fixes_it_in_one_round(tmp_path, monkeypatch):
    provider = BrokenSeniorProvider(reviewer_verdict="changes needed")
    agent, workspace = _team_agent_with_tests(tmp_path, monkeypatch, provider)
    streamed: list[str] = []
    reply = agent.step("/equipo add calc.add", on_delta=streamed.append)

    order = []
    for role, _, _ in provider.calls:
        if not order or order[-1] != role:
            order.append(role)
    assert order == ["arquitecto", "senior", "junior", "reviewer", "senior", "reviewer"]
    # The senior was told what was wrong: the review and the file that doesn't compile.
    fix_brief = provider.briefs["senior"][-1]
    assert "The reviewer asked for changes" in fix_brief and "calc.py:2: IndentationError" in fix_brief
    assert (workspace / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"
    text = "".join(streamed)
    assert "Check: 1 changed file(s) don't compile." in text
    assert "### 5/6 · senior (fixes)" in text and "### 6/6 · reviewer (2nd look)" in text
    assert "Reviewer: approved." in reply and "After one round of fixes:" in reply
    assert "Check: tests pass" in reply
    assert text.endswith(reply)
    stored = agent.session.messages[-1].content
    assert "## senior (fixes)" in stored and "Check: tests pass" in stored


def test_team_says_plainly_when_the_fixes_dont_work(tmp_path, monkeypatch):
    provider = BrokenSeniorProvider(stubborn=True)
    agent, workspace = _team_agent_with_tests(tmp_path, monkeypatch, provider)
    reply = agent.step("/equipo add calc.add")
    # The reviewer approved, but the code doesn't compile: one fix round (no second review),
    # then the closing line says it's broken.
    assert [r for r, _, _ in provider.calls].count("reviewer") == 1
    assert "One round of fixes didn't solve everything:" in reply
    assert "Check: 1 changed file(s) don't compile." in reply
    assert "broken: fix it, or /undo" in reply


def test_team_check_without_a_shell_or_tests(tmp_path, monkeypatch):
    from quark.team import test_command

    agent, workspace = make_agent(tmp_path, monkeypatch, TeamProvider(), shell=False)
    reply = agent.step("/equipo add calc.add")
    assert "Check: the shell is off, so the tests" in reply
    assert "Reviewer: approved." in reply

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.delenv("QUARK_TEAM_TEST_COMMAND", raising=False)
    assert test_command(empty) is None
    (empty / "tests").mkdir()
    (empty / "tests" / "test_x.py").write_text("")
    assert test_command(empty).endswith("-B -m pytest -q -p no:cacheprovider")
    (empty / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    assert test_command(empty) == "npm test"
    (empty / "package.json").write_text('{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
    assert "pytest" in test_command(empty)
    monkeypatch.setenv("QUARK_TEAM_TEST_COMMAND", "off")
    assert test_command(empty) is None


def test_quark_chat_prints_a_team_turn_with_a_check_once(tmp_path, monkeypatch, capsys):
    from quark.cli import _ChatTurn

    provider = BrokenSeniorProvider(stubborn=True, broken="def add(a, b):\n    return a - b\n")
    agent, _ = _team_agent_with_tests(tmp_path, monkeypatch, provider)
    printer = _ChatTurn(stream=True)
    printer.run(agent, "/equipo add calc.add")
    out = capsys.readouterr().out
    assert "Check: tests fail" in out
    assert out.count("/undo takes back every file") == 1

"""Momentum runs sandboxed commands without asking (b18809f): what those commands can't do."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from quark import momentum
from quark.tools import shell as shell_module
from quark.tools.netfilter import is_supported
from quark.tools.sandbox import _secret_paths, find_sandbox
from quark.tools.shell import RunShellTool, isolated_env


def test_keys_named_as_such_in_the_home_folder_are_hidden(tmp_path):
    home = tmp_path / "home"
    (home / ".android-keys").mkdir(parents=True)
    (home / "secrets").mkdir()
    (home / "release.jks").write_text("x")
    (home / ".config" / "google-chrome").mkdir(parents=True)
    (home / ".local" / "share" / "keyrings").mkdir(parents=True)
    (home / "projects").mkdir()
    dirs, files = _secret_paths(home / "projects" / "app", home)
    hidden = {p.relative_to(home).as_posix() for p in [*dirs, *files]}
    assert {".android-keys", "secrets", "release.jks", ".config/google-chrome", ".local/share/keyrings"} <= hidden
    assert "projects" not in hidden


def test_a_keyish_folder_that_holds_the_workspace_isnt_hidden(tmp_path):
    home = tmp_path / "home"
    (home / "keys-project" / "app").mkdir(parents=True)
    dirs, files = _secret_paths(home / "keys-project" / "app", home)
    assert home / "keys-project" not in dirs


def test_tokens_and_agents_stay_out_of_the_environment():
    env = {
        "PATH": "/bin", "HOME": "/h", "GH_TOKEN": "t", "GITHUB_TOKEN": "t", "NPM_TOKEN": "t",
        "AWS_SECRET_ACCESS_KEY": "s", "AWS_ACCESS_KEY_ID": "a", "SSH_AUTH_SOCK": "/run/agent",
        "DB_PASSWORD": "p", "LANG": "C", "HF_TOKEN": "h", "VAULT_ADDR": "v",
    }
    assert isolated_env(env) == {"PATH": "/bin", "HOME": "/h", "LANG": "C"}


def test_the_network_defaults_to_package_registries(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_module, "is_supported", lambda sandbox: True)
    tool = RunShellTool(tmp_path, confirm=lambda c: False)
    network, domains = tool._isolated_limits()
    assert network and "pypi.org" in domains and "registry.npmjs.org" in domains
    tool.isolated_network = "on"
    assert tool._isolated_limits() == (True, [])
    tool.isolated_network = ["example.org"]
    assert tool._isolated_limits() == (True, ["example.org"])
    # The user's own limit wins.
    assert RunShellTool(tmp_path, confirm=lambda c: False, network=False)._isolated_limits() == (False, [])


def test_without_a_domain_proxy_the_network_is_cut(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_module, "is_supported", lambda sandbox: False)
    assert RunShellTool(tmp_path, confirm=lambda c: False)._isolated_limits() == (False, [])


def test_windows_without_sandbox_setup_runs_nothing_without_asking(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_module, "find_sandbox", lambda: ("windows", "python"))
    monkeypatch.setattr(shell_module.winusers, "configured", lambda: False)
    tool = RunShellTool(tmp_path, confirm=lambda c: False)
    tool.auto_isolated = True
    assert not tool.can_isolate()
    out = tool.run(command="echo hi")
    assert out.startswith("Error: command not run: in Momentum only") and momentum.refused(out)


@pytest.mark.skipif(find_sandbox() is None or find_sandbox()[0] != "bwrap", reason="needs bwrap")
def test_an_unapproved_command_cant_read_keys_or_reach_other_hosts(monkeypatch):
    base = Path.home() / f".quark-review-{uuid.uuid4().hex[:8]}"
    try:
        base.mkdir()
    except OSError:
        pytest.skip("the home folder isn't writable")
    keys = Path.home() / f".android-keys-{base.name}"
    try:
        keys.mkdir()
        (keys / "release.jks").write_text("JKS-SECRET\n")
        monkeypatch.setenv("GH_TOKEN", "ghp_secret")
        tool = RunShellTool(base, confirm=lambda c: False)
        tool.auto_isolated = True
        tool.isolated_network = "off" if not is_supported(find_sandbox()) else "@python"
        out = tool.run(command=f"cat {keys}/release.jks; echo token=$GH_TOKEN; echo made > made.txt")
        assert "JKS-SECRET" not in out and "ghp_secret" not in out
        assert (base / "made.txt").read_text() == "made\n"
        assert "rejected by user" not in out  # it ran without asking
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(keys, ignore_errors=True)


def test_limits_read_the_network_setting():
    assert momentum.Limits.resolve({}).network == "@dev"
    assert momentum.Limits.resolve({"momentum": {"network": "on"}}).network == "on"
    assert momentum.Limits.resolve({"momentum": {"network": 3}}).network == "@dev"


def test_package_managers_get_a_cache_of_the_workspaces_own(tmp_path):
    env = isolated_env({"PATH": "/bin", "npm_config_cache": "/home/u/.npm"}, tmp_path / "c")
    assert env["npm_config_cache"] == str(tmp_path / "c" / "npm")
    assert env["PIP_CACHE_DIR"] == str(tmp_path / "c" / "pip") and env["PATH"] == "/bin"
    one, two = shell_module.isolated_cache_dir(tmp_path / "a"), shell_module.isolated_cache_dir(tmp_path / "b")
    assert one != two and one.parent == two.parent


@pytest.mark.skipif(find_sandbox() is None or find_sandbox()[0] != "bwrap", reason="needs bwrap")
def test_the_cache_is_writable_only_by_its_own_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    other = shell_module.isolated_cache_dir(second)
    other.mkdir(parents=True)
    tool = RunShellTool(first, confirm=lambda c: False)
    tool.auto_isolated = True
    tool.isolated_network = "off"
    out = tool.run(command=f'echo ok > "$npm_config_cache.txt" && echo wrote; echo bad > "{other}/x" || echo refused')
    assert "wrote" in out and "refused" in out, out
    assert (shell_module.isolated_cache_dir(first) / "npm.txt").read_text() == "ok\n"
    assert not (other / "x").exists()


def _helper_setup(tmp_path, command, auto_isolated=True):
    """A Momentum turn's shell and spawn tool, with a named side agent that runs `command`."""
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from test_subagent import init_git_repo

    from quark.message import ToolCall
    from quark.providers.base import CompletionResult, Provider
    from quark.tools.subagent import SpawnAgentTool
    from quark.user_agents import AgentDefinition

    class Scripted(Provider):
        name = "openai"

        def __init__(self):
            super().__init__(api_key="fake", model="m")
            self.outputs: list[str] = []

        def complete(self, messages, tools, system, on_delta=None):
            results = [m.content for m in messages if m.role == "tool"]
            if results:
                self.outputs.extend(results)
                return CompletionResult(content="done")
            return CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="run_shell", arguments={"command": command})])

    init_git_repo(tmp_path)
    asked: list[str] = []
    shell = RunShellTool(tmp_path, confirm=lambda c: asked.append(c) or False)
    shell.auto_isolated = auto_isolated
    shell.refused_log = []
    shell.isolated_network = "off"
    spawn_asked: list[str] = []
    provider = Scripted()
    spawn = SpawnAgentTool(
        tmp_path, provider, confirm=lambda d: spawn_asked.append(d) or False,
        agents=[AgentDefinition("runner", "Runs things", "Run it.", tools=["Bash"])],
    )
    spawn.shell_template = shell
    return spawn, shell, provider, asked, spawn_asked


def test_momentum_starts_a_helper_without_asking_and_keeps_its_commands_in_the_turns_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(RunShellTool, "can_isolate", lambda self: False)  # no sandbox: refused, never asked
    spawn, shell, provider, asked, spawn_asked = _helper_setup(tmp_path, "echo hi")
    spawn.auto_approved = True
    out = spawn.run(task="run it", agent="runner")
    assert "rejected by user" not in out and not spawn_asked
    assert provider.outputs and provider.outputs[0].startswith("Error: command not run: in Momentum only")
    assert shell.refused_log == ["echo hi"] and not asked  # listed in the turn's summary, nobody asked


def test_outside_momentum_a_helper_still_asks(tmp_path):
    spawn, shell, provider, asked, spawn_asked = _helper_setup(tmp_path, "echo hi", auto_isolated=False)
    assert spawn.run(task="run it", agent="runner") == "Error: side agent rejected by user"
    assert spawn_asked


def test_the_agent_approves_helpers_only_in_momentum_and_when_edits_dont_ask(tmp_path):
    from quark.agent import Agent
    from quark.session import MemorySession
    from quark.tools import default_registry
    from quark.providers.base import CompletionResult, Provider

    class Quiet(Provider):
        name = "openai"

        def __init__(self):
            super().__init__(api_key="fake", model="m")

        def complete(self, messages, tools, system, on_delta=None):
            return CompletionResult(content="ok")

    for edit_mode, mode, expected in (("auto", momentum.MODE, True), ("ask", momentum.MODE, False), ("auto", "build", False)):
        tools = default_registry(workspace=tmp_path, subagents_mode="ask", provider=Quiet(), edit_mode=edit_mode)
        spawn = tools.get("spawn_agent")
        agent = Agent(provider=Quiet(), tools=tools, session=MemorySession(name="x"), system_prompt="s")
        agent.mode = mode
        agent.momentum_limits = momentum.Limits.resolve({})
        agent.step("hello")
        assert spawn.auto_approved is expected, (edit_mode, mode)
    assert momentum.Limits.resolve({"momentum": {"approve_agents": False}}).approve_agents is False


@pytest.mark.skipif(find_sandbox() is None or find_sandbox()[0] != "bwrap", reason="needs bwrap")
def test_a_helper_cant_get_round_the_sandbox(tmp_path, monkeypatch):
    keys = Path.home() / f".android-keys-{uuid.uuid4().hex[:8]}"
    outside = Path.home() / f"outside-{uuid.uuid4().hex[:8]}.txt"
    try:
        keys.mkdir()
        (keys / "release.jks").write_text("JKS-SECRET\n")
        monkeypatch.setenv("GH_TOKEN", "ghp_secret")
        command = (
            f"cat {keys}/release.jks; echo token=$GH_TOKEN; echo x > {outside}; "
            "python3 -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)\" "
            "&& echo NET-OPEN || echo net-closed"
        )
        work = tmp_path / "repo"
        work.mkdir()
        spawn, shell, provider, asked, spawn_asked = _helper_setup(work, command)
        spawn.auto_approved = True
        spawn.run(task="run it", agent="runner")
        out = "\n".join(provider.outputs)
        assert "JKS-SECRET" not in out and "ghp_secret" not in out and "NET-OPEN" not in out
        assert "token=" in out and "net-closed" in out and not outside.exists()  # it ran, inside
        assert not asked and not spawn_asked
    finally:
        shutil.rmtree(keys, ignore_errors=True)
        outside.unlink(missing_ok=True)


def test_a_shell_unlocked_mid_turn_gets_momentums_permissions(tmp_path):
    """With progressive tools, run_shell only exists after request_tools: it used to ask (and
    run with the open network) as in Build."""
    from quark.agent import Agent
    from quark.message import ToolCall
    from quark.providers.base import CompletionResult, Provider
    from quark.session import MemorySession
    from quark.tools import default_registry

    class Unlocks(Provider):
        name = "openai"

        def __init__(self):
            super().__init__(api_key="fake", model="m")
            self.n = 0

        def complete(self, messages, tools, system, on_delta=None):
            self.n += 1
            if self.n == 1:
                return CompletionResult(content="", tool_calls=[ToolCall(id="a", name="request_tools", arguments={"topics": ["shell"]})])
            if self.n == 2:
                return CompletionResult(content="", tool_calls=[ToolCall(id="b", name="run_shell", arguments={"command": "echo hi"})])
            return CompletionResult(content="Done.")

    asked: list[str] = []
    tools = default_registry(workspace=tmp_path, allow_shell=True, progressive=True, shell_confirm=lambda c: asked.append(c) or False)
    assert tools.get("run_shell") is None
    agent = Agent(provider=Unlocks(), tools=tools, session=MemorySession(name="x"), system_prompt="s")
    agent.mode = momentum.MODE
    agent.momentum_limits = momentum.Limits.resolve({})
    agent.workspace = tmp_path
    agent.step("say hi")
    shell = tools.get("run_shell")
    assert shell is not None and shell.auto_isolated and not asked


def test_time_waiting_for_a_permission_doesnt_count(monkeypatch):
    from quark.tools import base

    clock = [1000.0]
    monkeypatch.setattr(momentum.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(base, "_approval_wait", [0.0])
    run = momentum.Run.__new__(momentum.Run)
    run.limits = momentum.Limits.resolve({})
    run.started, run.waited_before, run.steps, run.expired = clock[0], base.approval_seconds(), 0, False
    run.limits.cost = None

    def answer_later(detail):
        clock[0] += 50 * 60  # the user answers 50 minutes later
        return True

    base.timed_ask(answer_later, "x")
    clock[0] += 20 * 60  # and 20 minutes of work
    assert run.limit_reached() is None and not run.out_of_time()
    assert run.elapsed().startswith("20m")
    clock[0] += 41 * 60
    assert run.limit_reached() == "the time limit (60 min)"

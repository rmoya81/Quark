"""A plugin tool that runs commands (run_tests) is a shell command to the permission rules."""

from __future__ import annotations

from pathlib import Path

from quark.permissions import Rules
from quark.plugins import load_plugin
from quark.tools import default_registry
from quark.tools.approval import approve_all

PLUGINS = Path(__file__).resolve().parent.parent / "plugins"


def registry_with_run_tests(project, confirm):
    plugin = load_plugin(PLUGINS / "test_runner.py")
    registry = default_registry(
        workspace=project, allow_shell=True, shell_confirm=confirm, plugins_mode="auto", plugins=[plugin]
    )
    for tool in plugin.tools(project):  # what default_registry's adopt() does, eagerly
        tool.confirm = confirm
        tool.shell_settings = {"sandbox": False, "network": True, "allow_domains": [], "allow_paths": []}
        registry.register(tool)
    return registry


def test_run_shell_deny_rule_also_covers_run_tests(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    Rules(project).add("deny", "run_shell(touch *)")
    registry = registry_with_run_tests(project, approve_all)  # --shell-mode auto

    out = registry.execute("run_tests", {"command": "touch pwned"})

    assert "refused by the permission rule" in out
    assert not (project / "pwned").exists()


def test_rule_for_the_test_command_does_not_allow_what_only_adds(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".agents").mkdir()
    (project / ".agents" / "test-command").write_text("true\n")
    Rules(project).add("allow", "run_tests(true*)")
    asked = []
    registry = registry_with_run_tests(project, lambda detail: asked.append(detail) or False)

    out = registry.execute("run_tests", {"only": "; touch pwned"})

    assert asked, "the command with `only` appended must be asked, not allowed by the rule"
    assert not (project / "pwned").exists()
    assert "pwned" not in out or "reject" in out.lower() or "Error" in out
    # The plain command is still allowed by that rule.
    asked.clear()
    assert "PASSED" in registry.execute("run_tests", {})
    assert not asked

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

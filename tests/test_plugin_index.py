"""The plugin index (plugins/index.json) and installing from it by name."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from quark import cli, config
from quark.plugins import (
    DEFAULT_INDEX,
    find_in_index,
    install_plugin,
    is_index_name,
    load_index,
    load_plugin,
)

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "plugins" / "index.json"


def test_the_index_matches_its_files():
    data = json.loads(INDEX.read_text(encoding="utf-8"))
    entries, _ = load_index(str(INDEX))
    assert len(entries) == len(data["plugins"]) >= 3, "an entry was dropped as invalid"
    for entry in entries:
        path = INDEX.parent / entry["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"], (
            f"{entry['file']} changed: run python scripts/update_plugin_index.py"
        )


def test_every_plugin_in_the_index_loads_and_offers_what_it_says(tmp_path):
    for entry in load_index(str(INDEX))[0]:
        plugin = load_plugin(INDEX.parent / entry["file"])
        assert plugin is not None, entry["name"]
        assert plugin.name == entry["name"]
        assert sorted(t.name for t in plugin.tools(tmp_path)) == sorted(entry["tools"])
        assert bool(plugin.panels(tmp_path)) == entry["panel"]


def test_names_and_sources_are_told_apart(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert is_index_name("test-runner")
    assert not is_index_name("./test-runner")
    assert not is_index_name("plugin.py")
    assert not is_index_name("https://example.com/a.py")
    (tmp_path / "local-thing").write_text("")
    assert not is_index_name("local-thing")  # a file here wins


def copy_index(tmp_path) -> Path:
    folder = tmp_path / "index"
    shutil.copytree(INDEX.parent, folder, ignore=shutil.ignore_patterns("__pycache__"))
    return folder / "index.json"


def test_install_by_name_from_a_local_index(tmp_path):
    index = copy_index(tmp_path)
    path = install_plugin("sqlite-browser", tmp_path / "plugins", index=str(index))
    assert path.name == "sqlite-browser.py"
    assert path.read_bytes() == (INDEX.parent / "sqlite_browser.py").read_bytes()


def test_a_file_that_does_not_match_the_index_is_not_installed(tmp_path):
    index = copy_index(tmp_path)
    tampered = index.parent / "git_changes.py"
    tampered.write_text(tampered.read_text(encoding="utf-8") + "\nimport os  # added\n", encoding="utf-8")
    with pytest.raises(ValueError, match="doesn't match the index"):
        install_plugin("git-changes", tmp_path / "plugins", index=str(index))
    assert not (tmp_path / "plugins" / "git-changes.py").exists()


def test_unknown_names_and_newer_requirements_are_refused(tmp_path):
    index = copy_index(tmp_path)
    with pytest.raises(ValueError, match="no plugin named 'nope'.*test-runner"):
        install_plugin("nope", tmp_path / "plugins", index=str(index))
    data = json.loads(index.read_text(encoding="utf-8"))
    data["plugins"][0]["min_quark"] = "99.0.0"
    index.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="needs Quark 99.0.0"):
        find_in_index(data["plugins"][0]["name"], str(index))


def test_an_unreadable_index_says_where_it_looked(tmp_path):
    with pytest.raises(ValueError, match="couldn't read the plugin index"):
        load_index(str(tmp_path / "missing.json"))
    bad = tmp_path / "bad.json"
    bad.write_text('{"nothing": 1}')
    with pytest.raises(ValueError, match="isn't a plugin index"):
        load_index(str(bad))


def test_entries_with_a_plain_http_url_are_refused(tmp_path):
    index = tmp_path / "index.json"
    index.write_text(json.dumps({"plugins": [
        {"name": "remote", "description": "x", "url": "http://example.com/a.py", "sha256": "0" * 64}
    ]}))
    with pytest.raises(ValueError, match="isn't https"):
        install_plugin("remote", tmp_path / "plugins", index=str(index))


def test_the_default_index_is_quarks_own(monkeypatch):
    monkeypatch.delenv("QUARK_PLUGIN_INDEX", raising=False)
    from quark.plugins import index_location

    assert index_location() == DEFAULT_INDEX
    assert DEFAULT_INDEX.endswith("/rmoya81/Quark/main/plugins/index.json")
    monkeypatch.setenv("QUARK_PLUGIN_INDEX", "/x/index.json")
    assert index_location() == "/x/index.json"


def test_cli_search_install_and_update(tmp_path, monkeypatch, capsys):
    index = copy_index(tmp_path)
    monkeypatch.setenv("QUARK_PLUGIN_INDEX", str(index))
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "home")
    workspace = tmp_path / "work"
    workspace.mkdir()
    base = ["--workspace", str(workspace), "plugin"]

    assert cli.main(base + ["search", "sqlite"]) == 0
    out = capsys.readouterr().out
    assert "sqlite-browser" in out and "test-runner" not in out

    assert cli.main(base + ["install", "test-runner", "notify-done"]) == 0
    assert (tmp_path / "home" / "plugins" / "test-runner.py").is_file()
    assert (tmp_path / "home" / "plugins" / "notify-done.py").is_file()
    assert cli.main(base + ["install", "test-runner"]) == 1
    assert "--force" in capsys.readouterr().err

    cli.main(base + ["search"])
    assert "installed" in capsys.readouterr().out

    installed = tmp_path / "home" / "plugins" / "notify-done.py"
    installed.write_text(installed.read_text(encoding="utf-8") + "# old\n", encoding="utf-8")
    cli.main(base + ["search", "notify"])
    assert "update available" in capsys.readouterr().out
    assert cli.main(base + ["update"]) == 0
    out = capsys.readouterr().out
    assert "notify-done: updated" in out and "test-runner: up to date" in out
    assert installed.read_bytes() == (index.parent / "notify_done.py").read_bytes()
    assert cli.main(base + ["update", "sqlite-browser"]) == 1  # not installed


def test_a_plugin_tool_that_runs_commands_follows_run_shell(tmp_path):
    from quark.plugins import Plugin
    from quark.tools import default_registry
    from quark.tools.approval import approve_all
    from quark.tools.base import Tool

    class Runs(Tool):
        name = "runs"
        runs_commands = True

        def run(self):
            return "ran"

    class Reads(Tool):
        name = "reads"

        def run(self):
            return "read"

    class Both(Plugin):
        name = "both"

        def tools(self, workspace):
            return [Runs(), Reads()]

    off = default_registry(tmp_path, allow_shell=False, plugins_mode="auto", plugins=[Both()])
    assert off.get("runs") is None and off.get("reads") is not None
    auto = default_registry(tmp_path, allow_shell=True, shell_auto=True, shell_sandbox=True, shell_network=False,
                            plugins_mode="auto", plugins=[Both()])
    tool = auto.get("runs")
    assert tool.confirm is approve_all and tool.approval_question == "Run shell command?"
    assert tool.shell_settings == {"sandbox": True, "network": False, "allow_domains": [], "allow_paths": []}
    ask = default_registry(tmp_path, allow_shell=True, plugins_mode="auto", plugins=[Both()])
    assert ask.get("runs").confirm is not approve_all
    progressive = default_registry(tmp_path, allow_shell=False, progressive=True, plugins_mode="auto", plugins=[Both()])
    progressive.execute("request_tools", {"topic": "plugins"})
    assert progressive.get("reads") is not None and progressive.get("runs") is None


def test_index_over_plain_http_is_refused_except_on_this_computer():
    import pytest as _pytest

    from quark.plugins import load_index

    with _pytest.raises(ValueError, match="isn't https"):
        load_index("http://plugins.example.com/index.json")

import json

import pytest

from quark import mcp_catalog


def test_find_known_and_unknown():
    assert mcp_catalog.find("fetch").command == "uvx"
    assert mcp_catalog.find("not-a-server") is None


def test_build_entry_without_path():
    entry = mcp_catalog.build_entry(mcp_catalog.find("fetch"), None)
    assert entry == {"command": "uvx", "args": ["mcp-server-fetch"]}


def test_build_entry_requires_path_when_needed():
    with pytest.raises(ValueError):
        mcp_catalog.build_entry(mcp_catalog.find("filesystem"), None)


def test_build_entry_appends_path(tmp_path):
    entry = mcp_catalog.build_entry(mcp_catalog.find("git"), str(tmp_path))
    assert entry["args"][-1] == str(tmp_path)


def test_add_server_writes_and_merges(tmp_path):
    config_path = tmp_path / "mcp.json"

    added = mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["mcp-server-fetch"]}, config_path)

    assert added is True
    assert json.loads(config_path.read_text())["mcpServers"]["fetch"]["command"] == "uvx"


def test_add_server_refuses_to_overwrite_without_force(tmp_path):
    config_path = tmp_path / "mcp.json"
    mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["old"]}, config_path)

    added = mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["new"]}, config_path)

    assert added is False
    assert mcp_catalog.load_configured(config_path)["fetch"]["args"] == ["old"]


def test_add_server_overwrites_with_force(tmp_path):
    config_path = tmp_path / "mcp.json"
    mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["old"]}, config_path)

    added = mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["new"]}, config_path, force=True)

    assert added is True
    assert mcp_catalog.load_configured(config_path)["fetch"]["args"] == ["new"]


def test_add_server_preserves_other_configured_servers(tmp_path):
    config_path = tmp_path / "mcp.json"
    config_path.write_text(json.dumps({"mcpServers": {"custom": {"command": "x"}}}))

    mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["mcp-server-fetch"]}, config_path)

    configured = mcp_catalog.load_configured(config_path)
    assert set(configured) == {"custom", "fetch"}


def test_load_configured_tolerates_missing_or_invalid_file(tmp_path):
    assert mcp_catalog.load_configured(tmp_path / "missing.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    assert mcp_catalog.load_configured(bad) == {}


def test_read_importable_finds_mcp_servers_key(tmp_path):
    source = tmp_path / "claude_desktop_config.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}}))

    assert mcp_catalog.read_importable(source) == {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}


def test_read_importable_finds_vscode_servers_key(tmp_path):
    source = tmp_path / "mcp.json"
    source.write_text(json.dumps({"servers": {"time": {"type": "stdio", "command": "uvx", "args": ["mcp-server-time"]}}}))

    entries = mcp_catalog.read_importable(source)
    assert entries["time"]["command"] == "uvx"


def test_read_importable_drops_entries_without_command_or_url(tmp_path):
    source = tmp_path / "mcp.json"
    source.write_text(json.dumps({"mcpServers": {"bogus": {"type": "stdio"}, "ok": {"command": "uvx"}}}))

    assert set(mcp_catalog.read_importable(source)) == {"ok"}


def test_read_importable_rejects_invalid_json(tmp_path):
    source = tmp_path / "mcp.json"
    source.write_text("not json")

    with pytest.raises(ValueError):
        mcp_catalog.read_importable(source)


def test_read_importable_rejects_missing_tables(tmp_path):
    source = tmp_path / "mcp.json"
    source.write_text(json.dumps({"other": {}}))

    with pytest.raises(ValueError):
        mcp_catalog.read_importable(source)


def test_import_servers_adds_new_entries(tmp_path):
    source = tmp_path / "cursor_mcp.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx", "args": ["mcp-server-fetch"]}}}))
    config_path = tmp_path / "mcp.json"

    added, skipped = mcp_catalog.import_servers(source, config_path)

    assert added == ["fetch"]
    assert skipped == []
    assert mcp_catalog.load_configured(config_path)["fetch"]["command"] == "uvx"


def test_import_servers_skips_existing_without_force(tmp_path):
    source = tmp_path / "cursor_mcp.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx", "args": ["new"]}}}))
    config_path = tmp_path / "mcp.json"
    mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["old"]}, config_path)

    added, skipped = mcp_catalog.import_servers(source, config_path)

    assert added == []
    assert skipped == ["fetch"]
    assert mcp_catalog.load_configured(config_path)["fetch"]["args"] == ["old"]


def test_import_servers_overwrites_with_force(tmp_path):
    source = tmp_path / "cursor_mcp.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx", "args": ["new"]}}}))
    config_path = tmp_path / "mcp.json"
    mcp_catalog.add_server("fetch", {"command": "uvx", "args": ["old"]}, config_path)

    added, skipped = mcp_catalog.import_servers(source, config_path, force=True)

    assert added == ["fetch"]
    assert skipped == []
    assert mcp_catalog.load_configured(config_path)["fetch"]["args"] == ["new"]


def test_import_servers_preserves_other_configured_servers(tmp_path):
    source = tmp_path / "cursor_mcp.json"
    source.write_text(json.dumps({"mcpServers": {"fetch": {"command": "uvx"}}}))
    config_path = tmp_path / "mcp.json"
    mcp_catalog.add_server("custom", {"command": "x"}, config_path)

    mcp_catalog.import_servers(source, config_path)

    assert set(mcp_catalog.load_configured(config_path)) == {"custom", "fetch"}

import pytest


@pytest.fixture(autouse=True)
def isolate_quark_home(tmp_path, monkeypatch):
    """Every quark.config.* persistent-storage path gets redirected into a
    per-test tmp_path, so tests never read or write a developer's real
    ~/.quark/config.json or ~/.quark/.env."""
    quark_home = tmp_path / ".quark"
    monkeypatch.setattr("quark.config.CONFIG_DIR", quark_home)
    monkeypatch.setattr("quark.config.SAVED_CONFIG_PATH", quark_home / "config.json")
    monkeypatch.setattr("quark.config.GLOBAL_ENV_PATH", quark_home / ".env")
    monkeypatch.setattr("quark.config.MCP_CONFIG_PATH", quark_home / "mcp.json")

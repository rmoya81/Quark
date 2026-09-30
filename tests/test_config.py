from quark import config


def test_resolve_allow_shell_defaults_false(monkeypatch):
    monkeypatch.delenv("QUARK_ALLOW_SHELL", raising=False)
    assert config.resolve_allow_shell() is False


def test_resolve_allow_shell_override_true_wins(monkeypatch):
    monkeypatch.delenv("QUARK_ALLOW_SHELL", raising=False)
    assert config.resolve_allow_shell(override=True) is True


def test_resolve_allow_shell_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_ALLOW_SHELL", "1")
    assert config.resolve_allow_shell() is True

    monkeypatch.setenv("QUARK_ALLOW_SHELL", "false")
    assert config.resolve_allow_shell() is False


def test_load_project_context_prefers_quark_md(tmp_path):
    (tmp_path / "QUARK.md").write_text("quark context")
    (tmp_path / "AGENTS.md").write_text("agents context")

    assert config.load_project_context(tmp_path) == "quark context"


def test_load_project_context_falls_back_to_agents_md(tmp_path):
    (tmp_path / "AGENTS.md").write_text("agents context")

    assert config.load_project_context(tmp_path) == "agents context"


def test_load_project_context_none_when_absent(tmp_path):
    assert config.load_project_context(tmp_path) is None


def test_resolve_minimal_tools_defaults_false(monkeypatch):
    monkeypatch.delenv("QUARK_MINIMAL_TOOLS", raising=False)
    assert config.resolve_minimal_tools() is False


def test_resolve_minimal_tools_override_true_wins(monkeypatch):
    monkeypatch.delenv("QUARK_MINIMAL_TOOLS", raising=False)
    assert config.resolve_minimal_tools(override=True) is True


def test_resolve_minimal_tools_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_MINIMAL_TOOLS", "1")
    assert config.resolve_minimal_tools() is True

    monkeypatch.setenv("QUARK_MINIMAL_TOOLS", "false")
    assert config.resolve_minimal_tools() is False


def test_resolve_progressive_tools_defaults_false(monkeypatch):
    monkeypatch.delenv("QUARK_PROGRESSIVE_TOOLS", raising=False)
    assert config.resolve_progressive_tools() is False


def test_resolve_progressive_tools_override_true_wins(monkeypatch):
    monkeypatch.delenv("QUARK_PROGRESSIVE_TOOLS", raising=False)
    assert config.resolve_progressive_tools(override=True) is True


def test_resolve_progressive_tools_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_PROGRESSIVE_TOOLS", "1")
    assert config.resolve_progressive_tools() is True

    monkeypatch.setenv("QUARK_PROGRESSIVE_TOOLS", "false")
    assert config.resolve_progressive_tools() is False


def test_resolve_compact_threshold_defaults(monkeypatch):
    from quark.compact import DEFAULT_COMPACT_THRESHOLD

    monkeypatch.delenv("QUARK_COMPACT_THRESHOLD", raising=False)
    assert config.resolve_compact_threshold() == DEFAULT_COMPACT_THRESHOLD


def test_resolve_compact_threshold_override_wins(monkeypatch):
    monkeypatch.setenv("QUARK_COMPACT_THRESHOLD", "999")
    assert config.resolve_compact_threshold(override=0) == 0
    assert config.resolve_compact_threshold(override=500) == 500


def test_resolve_compact_threshold_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_COMPACT_THRESHOLD", "1234")
    assert config.resolve_compact_threshold() == 1234

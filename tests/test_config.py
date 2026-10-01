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


def test_resolve_api_key_required_providers_still_raise(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    try:
        config.resolve_api_key("anthropic")
        raise AssertionError("expected RuntimeError")
    except RuntimeError:
        pass


def test_resolve_api_key_ollama_does_not_require_a_key(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    assert config.resolve_api_key("ollama") == config.OPTIONAL_KEY_PLACEHOLDER


def test_resolve_api_key_ollama_still_honors_override_and_env(monkeypatch):
    assert config.resolve_api_key("ollama", override="custom-key") == "custom-key"

    monkeypatch.setenv("OLLAMA_API_KEY", "env-key")
    assert config.resolve_api_key("ollama") == "env-key"


def test_resolve_model_ollama_default():
    assert config.resolve_model("ollama") == "llama3.2"
    assert config.resolve_model("ollama", override="qwen2.5") == "qwen2.5"


def test_resolve_base_url_defaults_to_none(monkeypatch):
    monkeypatch.delenv("QUARK_BASE_URL", raising=False)
    assert config.resolve_base_url() is None


def test_resolve_base_url_override_wins(monkeypatch):
    monkeypatch.setenv("QUARK_BASE_URL", "http://env/v1")
    assert config.resolve_base_url(override="http://override/v1") == "http://override/v1"


def test_resolve_base_url_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_BASE_URL", "http://env/v1")
    assert config.resolve_base_url() == "http://env/v1"

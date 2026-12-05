import pytest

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


def test_resolve_shell_sandbox_defaults_false(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_SANDBOX", raising=False)
    assert config.resolve_shell_sandbox() is False


def test_resolve_shell_sandbox_override_true_wins(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_SANDBOX", raising=False)
    assert config.resolve_shell_sandbox(override=True) is True


def test_resolve_shell_sandbox_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_SANDBOX", "1")
    assert config.resolve_shell_sandbox() is True

    monkeypatch.setenv("QUARK_SHELL_SANDBOX", "false")
    assert config.resolve_shell_sandbox() is False


def test_resolve_shell_sandbox_from_saved_config(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_SANDBOX", raising=False)
    config.save_config({"shell_sandbox": True})
    assert config.resolve_shell_sandbox() is True


def test_resolve_shell_network_defaults_on(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_NETWORK", raising=False)
    assert config.resolve_shell_network() is True


def test_resolve_shell_network_override_wins(monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_NETWORK", "on")
    assert config.resolve_shell_network(override="off") is False


def test_resolve_shell_network_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_NETWORK", "OFF")
    assert config.resolve_shell_network() is False


def test_resolve_shell_network_from_saved_config(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_NETWORK", raising=False)
    config.save_config({"shell_network": "off"})
    assert config.resolve_shell_network() is False
    config.save_config({"shell_network": False})
    assert config.resolve_shell_network() is False


def test_resolve_shell_network_rejects_unknown(monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_NETWORK", "maybe")
    with pytest.raises(ValueError):
        config.resolve_shell_network()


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


NEWER_PROVIDERS = (
    "gemini", "openrouter", "mistral", "groq", "xai", "deepseek", "fireworks", "together", "cerebras",
    "cloudflare", "huggingface", "moonshot",
)


def test_resolve_api_key_newer_providers_require_a_key(monkeypatch):
    for provider in NEWER_PROVIDERS:
        monkeypatch.delenv(config.API_KEY_ENV_VARS[provider], raising=False)
    for provider in NEWER_PROVIDERS:
        try:
            config.resolve_api_key(provider)
            raise AssertionError(f"expected RuntimeError for {provider}")
        except RuntimeError:
            pass


def test_resolve_api_key_newer_providers_use_their_own_env_var(monkeypatch):
    for provider in NEWER_PROVIDERS:
        monkeypatch.setenv(config.API_KEY_ENV_VARS[provider], f"{provider}-key")
    for provider in NEWER_PROVIDERS:
        assert config.resolve_api_key(provider) == f"{provider}-key"


def test_resolve_model_newer_providers_have_defaults():
    for provider in NEWER_PROVIDERS:
        assert config.resolve_model(provider)


def test_resolve_base_url_override_wins(monkeypatch):
    monkeypatch.setenv("QUARK_BASE_URL", "http://env/v1")
    assert config.resolve_base_url(override="http://override/v1") == "http://override/v1"


def test_resolve_api_key_azure_requires_a_key(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    try:
        config.resolve_api_key("azure")
        raise AssertionError("expected RuntimeError")
    except RuntimeError:
        pass


def test_resolve_api_key_azure_uses_its_own_env_var(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-key")
    assert config.resolve_api_key("azure") == "azure-key"


def test_resolve_api_key_custom_does_not_require_a_key(monkeypatch):
    monkeypatch.delenv("CUSTOM_API_KEY", raising=False)
    assert config.resolve_api_key("custom") == config.OPTIONAL_KEY_PLACEHOLDER


def test_resolve_api_key_custom_still_honors_env(monkeypatch):
    monkeypatch.setenv("CUSTOM_API_KEY", "env-key")
    assert config.resolve_api_key("custom") == "env-key"


def test_resolve_azure_api_version_defaults(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_VERSION", raising=False)
    assert config.resolve_azure_api_version() == config.AZURE_DEFAULT_API_VERSION


def test_resolve_azure_api_version_env_overrides_default(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_VERSION", "2025-03-01")
    assert config.resolve_azure_api_version() == "2025-03-01"


def test_resolve_azure_api_version_override_wins(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_VERSION", "2025-03-01")
    assert config.resolve_azure_api_version(override="2026-01-01") == "2026-01-01"


def test_resolve_base_url_from_env(monkeypatch):
    monkeypatch.setenv("QUARK_BASE_URL", "http://env/v1")
    assert config.resolve_base_url() == "http://env/v1"


def test_resolve_api_key_bedrock_does_not_require_a_key(monkeypatch):
    assert config.resolve_api_key("bedrock") == config.OPTIONAL_KEY_PLACEHOLDER


def test_resolve_api_key_vertex_requires_its_own_access_token(monkeypatch):
    monkeypatch.delenv("VERTEX_ACCESS_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        config.resolve_api_key("vertex")
    monkeypatch.setenv("VERTEX_ACCESS_TOKEN", "a-bearer-token")
    assert config.resolve_api_key("vertex") == "a-bearer-token"


def test_resolve_region_defaults_to_none(monkeypatch):
    for name in ("AWS_REGION", "AWS_DEFAULT_REGION", "VERTEX_REGION"):
        monkeypatch.delenv(name, raising=False)
    assert config.resolve_region() is None


def test_resolve_region_reads_aws_env_vars(monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert config.resolve_region() == "eu-west-1"


def test_resolve_region_override_wins(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert config.resolve_region(override="eu-west-1") == "eu-west-1"


def test_resolve_vertex_project_from_env(monkeypatch):
    monkeypatch.setenv("VERTEX_PROJECT", "my-proj")
    assert config.resolve_vertex_project() == "my-proj"


def test_resolve_vertex_project_defaults_to_none(monkeypatch):
    monkeypatch.delenv("VERTEX_PROJECT", raising=False)
    assert config.resolve_vertex_project() is None


# --- Saved config (~/.quark/config.json, from `quark init`) ---
# tests/conftest.py's autouse isolate_quark_home fixture redirects
# config.SAVED_CONFIG_PATH into tmp_path, so these never touch a real machine.


def test_load_saved_config_missing_file_returns_empty_dict():
    assert config.load_saved_config() == {}


def test_save_config_then_load_round_trips():
    config.save_config({"provider": "ollama", "model": "llama3.2"})
    assert config.load_saved_config() == {"provider": "ollama", "model": "llama3.2"}


def test_load_saved_config_corrupt_file_returns_empty_dict():
    config.SAVED_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.SAVED_CONFIG_PATH.write_text("not json{{{")
    assert config.load_saved_config() == {}


def test_resolve_provider_precedence(monkeypatch):
    monkeypatch.delenv("QUARK_PROVIDER", raising=False)
    assert config.resolve_provider() == "anthropic"  # hardcoded default

    config.save_config({"provider": "ollama"})
    assert config.resolve_provider() == "ollama"  # saved config

    monkeypatch.setenv("QUARK_PROVIDER", "openai")
    assert config.resolve_provider() == "openai"  # env beats saved config

    assert config.resolve_provider(override="anthropic") == "anthropic"  # CLI flag beats all


def test_resolve_model_only_uses_saved_model_for_matching_provider():
    config.save_config({"provider": "ollama", "model": "qwen2.5"})

    assert config.resolve_model("ollama") == "qwen2.5"
    # saved model is for ollama; a different provider must not inherit it
    assert config.resolve_model("anthropic") == "claude-sonnet-5-5"


def test_resolve_workspace_saved_config(monkeypatch):
    assert config.resolve_workspace() == "."

    config.save_config({"workspace": "/some/project"})
    assert config.resolve_workspace() == "/some/project"
    assert config.resolve_workspace(override="/other") == "/other"


def test_resolve_allow_shell_saved_config():
    assert config.resolve_allow_shell() is False

    config.save_config({"allow_shell": True})
    assert config.resolve_allow_shell() is True
    assert config.resolve_allow_shell(override=False) is False  # explicit flag still wins


def test_resolve_tool_mode_flags_from_saved_config():
    config.save_config({"tool_mode": "minimal"})
    assert config.resolve_minimal_tools() is True
    assert config.resolve_progressive_tools() is False

    config.save_config({"tool_mode": "progressive"})
    assert config.resolve_minimal_tools() is False
    assert config.resolve_progressive_tools() is True

    config.save_config({"tool_mode": "default"})
    assert config.resolve_minimal_tools() is False
    assert config.resolve_progressive_tools() is False


def test_resolve_tool_mode_explicit_override_wins_over_saved_config():
    config.save_config({"tool_mode": "minimal"})
    assert config.resolve_minimal_tools(override=False) is False
    assert config.resolve_progressive_tools(override=True) is True


def test_resolve_compact_threshold_saved_config():
    config.save_config({"compact_threshold": 777})
    assert config.resolve_compact_threshold() == 777
    assert config.resolve_compact_threshold(override=0) == 0


def test_resolve_shell_mode_defaults_off(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_MODE", raising=False)
    monkeypatch.delenv("QUARK_ALLOW_SHELL", raising=False)
    assert config.resolve_shell_mode() == "off"


def test_resolve_shell_mode_allow_shell_means_ask(monkeypatch):
    monkeypatch.delenv("QUARK_SHELL_MODE", raising=False)
    assert config.resolve_shell_mode(allow_shell=True) == "ask"
    config.save_config({"allow_shell": True})
    assert config.resolve_shell_mode() == "ask"


def test_resolve_shell_mode_precedence(monkeypatch):
    config.save_config({"shell_mode": "ask"})
    assert config.resolve_shell_mode() == "ask"
    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    assert config.resolve_shell_mode() == "auto"
    assert config.resolve_shell_mode(override="off") == "off"


def test_resolve_shell_mode_rejects_unknown(monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "yolo")
    with pytest.raises(ValueError):
        config.resolve_shell_mode()


def test_context_window_sets_compact_threshold(monkeypatch):
    monkeypatch.delenv("QUARK_COMPACT_THRESHOLD", raising=False)
    monkeypatch.delenv("QUARK_CONTEXT_WINDOW", raising=False)
    assert config.resolve_context_window() is None
    assert config.resolve_compact_threshold() == 20_000

    monkeypatch.setenv("QUARK_CONTEXT_WINDOW", "128000")
    window = config.resolve_context_window()
    assert window == 128_000
    assert config.resolve_compact_threshold(context_window=window) == 128_000 - 16_384
    assert config.resolve_compact_threshold(5_000, context_window=window) == 5_000


def test_context_window_must_be_positive(monkeypatch):
    with pytest.raises(ValueError):
        config.resolve_context_window(0)

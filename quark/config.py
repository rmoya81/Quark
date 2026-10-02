from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5",
    "openai": "gpt-4o",
    "ollama": "llama3.2",
}

API_KEY_ENV_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "ollama": "OLLAMA_API_KEY",
}

# Providers that don't need a real key (local/self-hosted, OpenAI-compatible endpoints).
PROVIDERS_WITHOUT_REQUIRED_KEY = {"ollama"}
OPTIONAL_KEY_PLACEHOLDER = "ollama"

CONTEXT_FILENAMES = ("QUARK.md", "AGENTS.md")

TRUTHY = {"1", "true", "yes", "on"}

# Persistent, local-only preferences from `quark init` (never sent to a model).
# API keys are deliberately kept out of this file; they go in GLOBAL_ENV_PATH
# instead, alongside how .env already works.
CONFIG_DIR = Path.home() / ".quark"
SAVED_CONFIG_PATH = CONFIG_DIR / "config.json"
GLOBAL_ENV_PATH = CONFIG_DIR / ".env"
MCP_CONFIG_PATH = CONFIG_DIR / "mcp.json"


def load_saved_config() -> dict:
    if not SAVED_CONFIG_PATH.is_file():
        return {}
    try:
        return json.loads(SAVED_CONFIG_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def save_config(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SAVED_CONFIG_PATH.write_text(json.dumps(data, indent=2) + "\n")


def load_dotenv(path: Path = Path(".env")) -> None:
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def resolve_provider(override: str | None = None) -> str:
    if override:
        return override
    env_value = os.environ.get("QUARK_PROVIDER")
    if env_value:
        return env_value
    saved = load_saved_config().get("provider")
    return saved or "anthropic"


def resolve_api_key(provider: str, override: str | None = None) -> str:
    if override:
        return override
    env_var = API_KEY_ENV_VARS.get(provider)
    key = os.environ.get(env_var) if env_var else None
    if key:
        return key
    if provider in PROVIDERS_WITHOUT_REQUIRED_KEY:
        return OPTIONAL_KEY_PLACEHOLDER
    raise RuntimeError(f"Missing API key for provider '{provider}'. Set {env_var} or pass --api-key.")


def resolve_model(provider: str, override: str | None = None) -> str:
    if override:
        return override
    saved = load_saved_config()
    if saved.get("provider") == provider and saved.get("model"):
        return saved["model"]
    return DEFAULT_MODELS.get(provider, "")


def resolve_base_url(override: str | None = None) -> str | None:
    if override:
        return override
    env_value = os.environ.get("QUARK_BASE_URL")
    if env_value and env_value.strip():
        return env_value.strip()
    return load_saved_config().get("base_url")


def resolve_workspace(override: str | None = None) -> str:
    if override:
        return override
    return load_saved_config().get("workspace") or "."


def _resolve_bool_flag(env_var: str, config_key: str, override: bool | None = None) -> bool:
    if override is not None:
        return override
    if os.environ.get(env_var, "").strip().lower() in TRUTHY:
        return True
    value = load_saved_config().get(config_key)
    return bool(value) if value is not None else False


def resolve_allow_shell(override: bool | None = None) -> bool:
    return _resolve_bool_flag("QUARK_ALLOW_SHELL", "allow_shell", override)


SHELL_MODES = ("off", "ask", "auto")


def resolve_shell_mode(override: str | None = None, allow_shell: bool | None = None) -> str:
    """`off` hides run_shell, `ask` approves each command, `auto` runs without asking.
    --allow-shell / QUARK_ALLOW_SHELL / a saved allow_shell mean `ask`."""
    if override:
        mode = override
    elif allow_shell:
        mode = "ask"
    elif os.environ.get("QUARK_SHELL_MODE", "").strip():
        mode = os.environ["QUARK_SHELL_MODE"].strip().lower()
    elif os.environ.get("QUARK_ALLOW_SHELL", "").strip().lower() in TRUTHY:
        mode = "ask"
    else:
        saved = load_saved_config()
        mode = saved.get("shell_mode") or ("ask" if saved.get("allow_shell") else "off")
    if mode not in SHELL_MODES:
        raise ValueError(f"Invalid shell mode '{mode}'; use one of: {', '.join(SHELL_MODES)}")
    return mode


def resolve_minimal_tools(override: bool | None = None) -> bool:
    if override is not None:
        return override
    if os.environ.get("QUARK_MINIMAL_TOOLS", "").strip().lower() in TRUTHY:
        return True
    return load_saved_config().get("tool_mode") == "minimal"


def resolve_progressive_tools(override: bool | None = None) -> bool:
    if override is not None:
        return override
    if os.environ.get("QUARK_PROGRESSIVE_TOOLS", "").strip().lower() in TRUTHY:
        return True
    return load_saved_config().get("tool_mode") == "progressive"


def resolve_context_window(override: int | None = None) -> int | None:
    if override is not None:
        value = override
    elif os.environ.get("QUARK_CONTEXT_WINDOW", "").strip():
        value = int(os.environ["QUARK_CONTEXT_WINDOW"])
    else:
        saved = load_saved_config().get("context_window")
        if saved is None:
            return None
        value = int(saved)
    if value <= 0:
        raise ValueError("The context window must be a positive number of tokens")
    return value


def resolve_extension_mode(env_var: str, config_key: str, override: str | None = None) -> str:
    """off/ask/auto for skills and MCP; off unless chosen."""
    mode = override or os.environ.get(env_var, "").strip().lower() or load_saved_config().get(config_key) or "off"
    if mode not in SHELL_MODES:
        raise ValueError(f"Invalid {config_key} '{mode}'; use one of: {', '.join(SHELL_MODES)}")
    return mode


def resolve_read_dirs(override: list[str] | None = None) -> list[str]:
    """Read-only directories: --read-dir flags, else QUARK_READ_DIRS (os.pathsep
    separated), else read_dirs in the saved config."""
    if override:
        return override
    env_value = os.environ.get("QUARK_READ_DIRS", "").strip()
    if env_value:
        return [p for p in env_value.split(os.pathsep) if p.strip()]
    return list(load_saved_config().get("read_dirs") or [])


def resolve_compact_threshold(override: int | None = None, context_window: int | None = None) -> int:
    from .compact import DEFAULT_COMPACT_THRESHOLD, threshold_for_window

    if override is not None:
        return override
    env_value = os.environ.get("QUARK_COMPACT_THRESHOLD")
    if env_value is not None and env_value.strip():
        return int(env_value)
    saved = load_saved_config().get("compact_threshold")
    if saved is not None:
        return int(saved)
    if context_window is not None:
        return threshold_for_window(context_window)
    return DEFAULT_COMPACT_THRESHOLD


MAX_PROJECT_CONTEXT_CHARS = 64 * 1024


def load_project_context(workspace: Path) -> str | None:
    for filename in CONTEXT_FILENAMES:
        candidate = workspace / filename
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8", errors="replace").strip()
            if len(text) > MAX_PROJECT_CONTEXT_CHARS:
                text = text[:MAX_PROJECT_CONTEXT_CHARS] + f"\n[{filename} truncated]"
            return text
    return None

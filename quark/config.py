from __future__ import annotations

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
    return override or DEFAULT_MODELS.get(provider, "")


def resolve_base_url(override: str | None = None) -> str | None:
    if override:
        return override
    env_value = os.environ.get("QUARK_BASE_URL")
    return env_value.strip() if env_value and env_value.strip() else None


def _resolve_bool_flag(env_var: str, override: bool = False) -> bool:
    if override:
        return True
    return os.environ.get(env_var, "").strip().lower() in TRUTHY


def resolve_allow_shell(override: bool = False) -> bool:
    return _resolve_bool_flag("QUARK_ALLOW_SHELL", override)


def resolve_minimal_tools(override: bool = False) -> bool:
    return _resolve_bool_flag("QUARK_MINIMAL_TOOLS", override)


def resolve_progressive_tools(override: bool = False) -> bool:
    return _resolve_bool_flag("QUARK_PROGRESSIVE_TOOLS", override)


def resolve_compact_threshold(override: int | None = None) -> int:
    from .compact import DEFAULT_COMPACT_THRESHOLD

    if override is not None:
        return override
    env_value = os.environ.get("QUARK_COMPACT_THRESHOLD")
    if env_value is not None and env_value.strip():
        return int(env_value)
    return DEFAULT_COMPACT_THRESHOLD


def load_project_context(workspace: Path) -> str | None:
    for filename in CONTEXT_FILENAMES:
        candidate = workspace / filename
        if candidate.is_file():
            return candidate.read_text().strip()
    return None

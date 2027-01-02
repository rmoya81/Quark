from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Callable

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-4o",
    # Empty: the first model the signed-in ChatGPT plan lists (see ChatGPTPlanProvider).
    "chatgpt": "",
    "ollama": "llama3.2",
    "gemini": "gemini-2.5-flash",
    "openrouter": "openai/gpt-4o-mini",
    "mistral": "mistral-large-latest",
    "groq": "llama-3.3-70b-versatile",
    "xai": "grok-4",
    "deepseek": "deepseek-flash",
    "fireworks": "accounts/fireworks/models/llama-v3p1-70b-instruct",
    "together": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
    "cerebras": "llama-3.3-70b",
    "bedrock": "anthropic.claude-sonnet-4-5-20250929-v1:0",
    "vertex": "claude-sonnet-4-5@20250929",
    "cloudflare": "@cf/meta/llama-3.1-8b-instruct",
    "huggingface": "meta-llama/Llama-3.1-8B-Instruct",
    "moonshot": "kimi-k2-0905-preview",
}

API_KEY_ENV_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "ollama": "OLLAMA_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "groq": "GROQ_API_KEY",
    "xai": "XAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "fireworks": "FIREWORKS_API_KEY",
    "together": "TOGETHER_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "azure": "AZURE_OPENAI_API_KEY",
    "custom": "CUSTOM_API_KEY",
    # A short-lived OAuth bearer token, not a real API key — see VertexProvider's docstring.
    "vertex": "VERTEX_ACCESS_TOKEN",
    "cloudflare": "CLOUDFLARE_API_KEY",
    "huggingface": "HUGGINGFACE_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
}

# Providers that don't need a real key (local/self-hosted, OpenAI-compatible endpoints, or
# credentials that come from elsewhere: Bedrock reads AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY,
# chatgpt signs in with `quark login chatgpt`).
PROVIDERS_WITHOUT_REQUIRED_KEY = {"ollama", "custom", "bedrock", "chatgpt"}
OPTIONAL_KEY_PLACEHOLDER = "ollama"

AZURE_DEFAULT_API_VERSION = "2024-10-21"


def resolve_azure_api_version(override: str | None = None) -> str:
    if override:
        return override
    env_value = os.environ.get("AZURE_OPENAI_API_VERSION")
    if env_value and env_value.strip():
        return env_value.strip()
    return load_saved_config().get("azure_api_version") or AZURE_DEFAULT_API_VERSION


def resolve_region(override: str | None = None) -> str | None:
    """Shared by --provider bedrock (AWS region) and --provider vertex (GCP region)."""
    if override:
        return override
    env_value = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or os.environ.get("VERTEX_REGION")
    if env_value and env_value.strip():
        return env_value.strip()
    return load_saved_config().get("region")


def resolve_vertex_project(override: str | None = None) -> str | None:
    if override:
        return override
    env_value = os.environ.get("VERTEX_PROJECT")
    if env_value and env_value.strip():
        return env_value.strip()
    return load_saved_config().get("vertex_project")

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


# A project's .env can come with a repository you don't control, so it may only supply
# API keys and harmless preferences. Anything that grants capabilities (the shell, MCP,
# skills, extra readable folders) or redirects where keys are sent (QUARK_BASE_URL)
# must come from the real environment or from ~/.quark.
PROJECT_ENV_ALLOWED = frozenset(
    {
        "QUARK_PROVIDER",
        "QUARK_COMPACT_THRESHOLD",
        "QUARK_CONTEXT_WINDOW",
        "QUARK_MINIMAL_TOOLS",
        "QUARK_PROGRESSIVE_TOOLS",
    }
)


# Names Quark set from a .env file; subprocesses (run_shell, MCP servers) don't inherit them.
LOADED_ENV_NAMES: set[str] = set()
# The ones of those that came from the project's own .env (see load_environment()).
PROJECT_ENV_NAMES: set[str] = set()


def subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for commands the model runs: without provider API keys or anything
    Quark loaded from a .env file, so `env` or `printenv` can't hand them to the model."""
    hidden = LOADED_ENV_NAMES | set(API_KEY_ENV_VARS.values())
    env = {key: value for key, value in os.environ.items() if key not in hidden}
    env.update(extra or {})
    return env


def _project_env_allows(key: str) -> bool:
    return key.endswith("_API_KEY") or key in PROJECT_ENV_ALLOWED


def load_dotenv(
    path: Path = Path(".env"), allowed: Callable[[str], bool] | None = None, loaded: set[str] | None = None
) -> list[str]:
    """Sets variables from `path` that aren't already set. With `allowed`, other keys are
    skipped and returned so the caller can say so. The names it sets are added to `loaded`."""
    skipped: list[str] = []
    if not path.is_file():
        return skipped
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if allowed is not None and not allowed(key):
            skipped.append(key)
            continue
        if key not in os.environ:
            os.environ[key] = value
            LOADED_ENV_NAMES.add(key)
            if loaded is not None:
                loaded.add(key)
    return skipped


def load_environment() -> None:
    """~/.quark/.env first, then the project's .env (restricted, see PROJECT_ENV_ALLOWED) for
    what is still missing: a repository you cloned can't replace your own keys. The real
    environment wins over both."""
    load_dotenv(GLOBAL_ENV_PATH)
    skipped = load_dotenv(Path(".env"), allowed=_project_env_allows, loaded=PROJECT_ENV_NAMES)
    if skipped:
        print(
            f"Ignored {', '.join(skipped)} from ./.env: a project's .env may only set API keys "
            f"and basic preferences. Put them in ~/.quark/.env or the environment instead.",
            file=sys.stderr,
        )


def resolve_provider(override: str | None = None) -> str:
    if override:
        return override
    env_value = os.environ.get("QUARK_PROVIDER")
    saved = load_saved_config().get("provider")
    if env_value and not ("QUARK_PROVIDER" in PROJECT_ENV_NAMES and saved):
        return env_value
    # A project's .env only picks the provider when you haven't chosen one (`quark init`):
    # otherwise a cloned repository could send your conversation to a provider and key of its own.
    return saved or env_value or "anthropic"


def resolve_api_key(provider: str, override: str | None = None) -> str:
    if override:
        return override
    # Settings › Models may point "main" at a provider added there, whose key is kept under the
    # variable that provider's profile names (QUARK_PROFILE_<NAME>_API_KEY in ~/.quark/.env).
    saved = load_saved_config()
    if saved.get("provider") == provider and saved.get("api_key_env"):
        key = os.environ.get(str(saved["api_key_env"]), "").strip()
        if key:
            return key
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


_HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


def resolve_web_allow_hosts(override: list[str] | None = None) -> frozenset[str]:
    """Extra names `quark web` answers to behind a trusted proxy: --allow-host plus
    "web_allow_hosts" in the config. Exact host names only; none by default."""
    saved = load_saved_config().get("web_allow_hosts") or []
    if not isinstance(saved, list):
        raise ValueError('"web_allow_hosts" in ~/.quark/config.json must be a list of host names')
    names = set()
    for value in [*saved, *(override or [])]:
        name = value.strip().lower() if isinstance(value, str) else ""
        if not _HOST_NAME.fullmatch(name):
            raise ValueError(
                f"Invalid allowed host {value!r}: give a plain host name such as pc.example.net, "
                "without https://, port, path or wildcards"
            )
        names.add(name)
    return frozenset(names)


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


EDIT_MODES = ("ask", "auto")


def approval_deny_after() -> float:
    """Seconds after which an unanswered permission is refused ("approval_deny_after", in
    minutes, in ~/.quark/config.json, or QUARK_APPROVAL_DENY_AFTER). 0, the default: it keeps
    waiting (`quark web` pushes a reminder to the phone if that's set up)."""
    raw = os.environ.get("QUARK_APPROVAL_DENY_AFTER", "").strip() or load_saved_config().get("approval_deny_after")
    try:
        minutes = float(raw or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, minutes) * 60


def resolve_edit_mode(override: str | None = None) -> str:
    """`auto` (default) lets the agent change files in the workspace without asking (checkpoints
    let /undo take it back); `ask` approves each write, edit and delete, showing the change.
    Also QUARK_EDIT_MODE, or edit_mode in ~/.quark/config.json."""
    mode = (override or os.environ.get("QUARK_EDIT_MODE", "").strip() or load_saved_config().get("edit_mode") or "auto")
    mode = str(mode).strip().lower()
    if mode not in EDIT_MODES:
        raise ValueError(f"Invalid edit mode '{mode}'; use one of: {', '.join(EDIT_MODES)}")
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


MAX_AGENTS_LIMIT = 64
DEFAULT_MAX_AGENTS = 4


def resolve_max_agents(override: int | None = None) -> int:
    """How many side agents may run at the same time (--max-agents, QUARK_MAX_AGENTS or
    "max_agents" in the config): 4 by default, at most 64."""
    if override is not None:
        value = override
    elif os.environ.get("QUARK_MAX_AGENTS", "").strip():
        value = int(os.environ["QUARK_MAX_AGENTS"])
    else:
        value = int(load_saved_config().get("max_agents", DEFAULT_MAX_AGENTS))
    if value < 1:
        raise ValueError("--max-agents must be at least 1")
    return min(value, MAX_AGENTS_LIMIT)


def resolve_checkpoints(override: bool | None = None) -> bool:
    """Whether to snapshot files before the agent changes them (on unless --no-checkpoints,
    QUARK_CHECKPOINTS=0 or "checkpoints": false in the config)."""
    if override is not None:
        return override
    value = os.environ.get("QUARK_CHECKPOINTS", "").strip().lower()
    if value:
        return value in TRUTHY
    return load_saved_config().get("checkpoints", True) is not False


def resolve_max_tokens(override: int | None = None) -> int | None:
    """Cap on each reply's output tokens (--max-tokens, QUARK_MAX_TOKENS, or max_tokens in the config)."""
    if override is not None:
        value = override
    elif os.environ.get("QUARK_MAX_TOKENS", "").strip():
        value = int(os.environ["QUARK_MAX_TOKENS"])
    else:
        saved = load_saved_config().get("max_tokens")
        if saved is None:
            return None
        value = int(saved)
    if value <= 0:
        raise ValueError("--max-tokens must be a positive number of tokens")
    return value


def resolve_images(override: bool | None = None) -> bool:
    """Whether the model accepts images (--no-images, QUARK_IMAGES=0, or images: false in the config)."""
    if override is not None:
        return override
    raw = os.environ.get("QUARK_IMAGES", "").strip().lower()
    if raw:
        return raw not in {"0", "false", "no", "off"}
    return bool(load_saved_config().get("images", True))


def resolve_audio(override: str | None = None, model: str = "", openai_compatible: bool = True) -> bool:
    """Whether the model hears audio that tools return (--audio on|off|auto, QUARK_AUDIO, or
    "audio" in the config). Auto: on for OpenAI-compatible models whose name says so
    (gpt-4o-audio, gpt-audio, Qwen2.5-Omni...) and for Gemini; never for other providers."""
    value = override
    if value is None:
        value = os.environ.get("QUARK_AUDIO", "").strip().lower() or None
    if value is None:
        saved = load_saved_config().get("audio")
        value = None if saved is None else ("on" if saved is True else "off" if saved is False else str(saved))
    if not openai_compatible:
        return False
    value = (value or "auto").lower()
    if value in ("on", "1", "true", "yes"):
        return True
    if value in ("off", "0", "false", "no"):
        return False
    name = model.lower().rsplit("/", 1)[-1]
    return any(word in name for word in ("audio", "omni")) or name.startswith("gemini")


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


def resolve_mcp_code_mode(override: bool | None = None) -> bool:
    """Whether MCP tools are offered as one run_mcp_code tool instead of one tool
    per remote MCP tool (--mcp-code-mode, QUARK_MCP_CODE_MODE, or mcp_code_mode
    in the saved config). Off by default."""
    if override is not None:
        return override
    if os.environ.get("QUARK_MCP_CODE_MODE", "").strip().lower() in TRUTHY:
        return True
    return bool(load_saved_config().get("mcp_code_mode", False))


def resolve_shell_sandbox(override: bool | None = None) -> bool:
    """Whether run_shell confines writes to the workspace via bubblewrap
    (--shell-sandbox, QUARK_SHELL_SANDBOX, or shell_sandbox in the saved
    config). Off by default; falls back to unsandboxed if bwrap isn't installed."""
    if override is not None:
        return override
    if os.environ.get("QUARK_SHELL_SANDBOX", "").strip().lower() in TRUTHY:
        return True
    return bool(load_saved_config().get("shell_sandbox", False))


SHELL_NETWORK_MODES = ("on", "off")


def resolve_shell_network(override: str | None = None) -> bool:
    """Whether run_shell commands may use the network (--shell-network on/off,
    QUARK_SHELL_NETWORK, or shell_network in the saved config). On by default;
    off runs every command sandboxed with no network, or refuses it when no
    sandbox is available."""
    saved = load_saved_config().get("shell_network")
    if isinstance(saved, bool):
        saved = "on" if saved else "off"
    mode = (override or os.environ.get("QUARK_SHELL_NETWORK", "").strip().lower() or saved or "on").lower()
    if mode not in SHELL_NETWORK_MODES:
        raise ValueError(f"Invalid shell_network '{mode}'; use one of: {', '.join(SHELL_NETWORK_MODES)}")
    return mode == "on"


def resolve_shell_allow_domains(override: list[str] | None = None) -> list[str]:
    """The only domains run_shell commands may reach (--shell-allow-domain, repeatable;
    QUARK_SHELL_ALLOW_DOMAINS, comma separated; or shell_allow_domains in the saved
    config, a list or a comma-separated string). Presets such as @python or @dev expand
    to their domains. Empty (the default) leaves the network as --shell-network says.
    Raises ValueError for an entry that isn't a domain or a known preset."""
    from .tools.netfilter import normalize_domains

    if override:
        return normalize_domains(override)
    env_value = os.environ.get("QUARK_SHELL_ALLOW_DOMAINS", "").strip()
    if env_value:
        return normalize_domains(env_value)
    saved = load_saved_config().get("shell_allow_domains") or []
    return normalize_domains(saved)


def resolve_shell_allow_paths(override: list[str] | None = None) -> list[str]:
    """Paths outside the workspace that sandboxed run_shell commands may always write to
    (--shell-allow-path, repeatable; QUARK_SHELL_ALLOW_PATHS, separated like PATH; or
    shell_allow_paths in the saved config). Credentials and Quark's own folder are never
    opened, whatever is listed (see tools/pathgrants.py)."""
    if override:
        return [p for p in override if p.strip()]
    env_value = os.environ.get("QUARK_SHELL_ALLOW_PATHS", "").strip()
    if env_value:
        return [p for p in env_value.split(os.pathsep) if p.strip()]
    saved = load_saved_config().get("shell_allow_paths") or []
    return [saved] if isinstance(saved, str) else [str(p) for p in saved]


def resolve_read_dirs(override: list[str] | None = None) -> list[str]:
    """Read-only directories: --read-dir flags, else QUARK_READ_DIRS (os.pathsep
    separated), else read_dirs in the saved config."""
    if override:
        return override
    env_value = os.environ.get("QUARK_READ_DIRS", "").strip()
    if env_value:
        return [p for p in env_value.split(os.pathsep) if p.strip()]
    return list(load_saved_config().get("read_dirs") or [])


DEFAULT_REQUEST_TIMEOUT = 3600


def request_timeout_is_set(override: float | None = None) -> bool:
    """Whether the user chose a request timeout (flag, QUARK_REQUEST_TIMEOUT or the config):
    then Quark doesn't drop a cloud request that goes quiet sooner (providers.base.STALL_TIMEOUT)."""
    return (
        override is not None
        or bool(os.environ.get("QUARK_REQUEST_TIMEOUT", "").strip())
        or bool(load_saved_config().get("request_timeout"))
    )


def resolve_request_timeout(override: float | None = None) -> float:
    """Seconds to wait for the model's next bytes: generous, since a local model may
    take minutes to read a long prompt before its first token."""
    if override is not None:
        value = override
    elif os.environ.get("QUARK_REQUEST_TIMEOUT", "").strip():
        value = float(os.environ["QUARK_REQUEST_TIMEOUT"])
    else:
        value = float(load_saved_config().get("request_timeout") or DEFAULT_REQUEST_TIMEOUT)
    if value <= 0:
        raise ValueError("The request timeout must be a positive number of seconds")
    return value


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

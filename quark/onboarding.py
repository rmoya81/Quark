from __future__ import annotations

import os

import httpx

from . import config

TOOL_MODES: dict[str, tuple[str, str]] = {
    "1": ("default", "all tools available every turn (read/write/edit/delete)"),
    "2": ("minimal", "read-only (read_file, list_dir). Safest and cheapest, never writes"),
    "3": ("progressive", "starts read-only; the model unlocks write/edit/delete itself when it needs them"),
}

PROVIDER_CHOICES: dict[str, tuple[str, str]] = {
    "1": ("anthropic", "Claude, via api.anthropic.com"),
    "2": ("openai", "GPT, via api.openai.com"),
    "3": ("ollama", "local models via Ollama — no API key, no cloud"),
    "4": ("gemini", "Gemini, via Google's OpenAI-compatible endpoint"),
    "5": ("openrouter", "OpenRouter — one key, many providers' models"),
    "6": ("mistral", "Mistral, via api.mistral.ai"),
    "7": ("groq", "Groq — fast inference for open models"),
    "8": ("xai", "xAI's Grok, via api.x.ai"),
    "9": ("deepseek", "DeepSeek, via api.deepseek.com"),
    "10": ("fireworks", "Fireworks AI — hosted open models"),
    "11": ("together", "Together AI — hosted open models"),
    "12": ("cerebras", "Cerebras — very fast inference for open models"),
    "13": ("huggingface", "Hugging Face's Inference Providers router"),
    "14": ("moonshot", "Moonshot AI's Kimi models, via api.moonshot.ai"),
}


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    raw = input(f"{prompt}{suffix}: ").strip()
    return raw or default


def _ask_choice(prompt: str, options: dict[str, tuple[str, str]], default_key: str) -> str:
    print(prompt)
    for key, (label, desc) in options.items():
        marker = " (default)" if key == default_key else ""
        print(f"  {key}) {label}{marker} — {desc}")
    raw = input(f"Choice [{default_key}]: ").strip()
    return options.get(raw, options[default_key])[0]


def _ask_yes_no(prompt: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = input(f"{prompt} ({hint}): ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes"}


def _ollama_api_root(base_url: str) -> str:
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return root


def detect_ollama_models(base_url: str) -> list[str]:
    """Best-effort: lists locally pulled Ollama models so onboarding can offer
    a picker instead of asking the user to remember an exact model tag."""
    try:
        response = httpx.get(f"{_ollama_api_root(base_url)}/api/tags", timeout=2.0)
        response.raise_for_status()
        data = response.json()
        return [m["name"] for m in data.get("models", [])]
    except Exception:  # noqa: BLE001 - detection is optional, never fatal
        return []


def run_onboarding() -> dict:
    """Interactive first-run setup. Entirely local: nothing here is ever sent
    to a model or over the network, except the one optional Ollama ping to
    list locally pulled models. Saved to ~/.quark/config.json; every value
    can still be overridden per-run with a --flag or env var."""
    print("Quark setup — runs once, saved to ~/.quark/config.json.")
    print("(Purely local: this never touches a model or sends any context.)\n")

    provider = _ask_choice("Which provider?", PROVIDER_CHOICES, default_key="1")

    base_url: str | None = None
    api_key: str | None = None
    api_key_env_var = config.API_KEY_ENV_VARS.get(provider)

    if provider == "ollama":
        base_url = _ask("Ollama base URL", default="http://localhost:11434/v1")
        models = detect_ollama_models(base_url)
        if models:
            print(f"\nFound {len(models)} local model(s):")
            for i, name in enumerate(models, 1):
                print(f"  {i}) {name}")
            raw = input("Pick a number [1]: ").strip()
            try:
                model = models[int(raw) - 1] if raw else models[0]
            except (ValueError, IndexError):
                model = models[0]
        else:
            print("\nCouldn't reach Ollama to list models (is `ollama serve` running?).")
            model = _ask("Model name", default=config.DEFAULT_MODELS["ollama"])
    else:
        if api_key_env_var and os.environ.get(api_key_env_var):
            print(f"Found {api_key_env_var} already set in your environment — using it.")
        else:
            entered = _ask(f"{api_key_env_var} (leave empty to set it yourself later)")
            if entered:
                api_key = entered
        model = _ask("Model", default=config.DEFAULT_MODELS[provider])

    workspace = _ask("Workspace directory (what the file tools can touch)", default=".")
    tool_mode = _ask_choice("\nTool mode?", TOOL_MODES, default_key="3")
    allow_shell = _ask_yes_no("\nAllow the run_shell tool?", default=False)

    saved = {
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "workspace": workspace,
        "tool_mode": tool_mode,
        "allow_shell": allow_shell,
    }
    config.save_config(saved)

    if api_key and api_key_env_var:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        existing = config.GLOBAL_ENV_PATH.read_text() if config.GLOBAL_ENV_PATH.is_file() else ""
        config.GLOBAL_ENV_PATH.write_text(existing + f"{api_key_env_var}={api_key}\n")
        try:
            config.GLOBAL_ENV_PATH.chmod(0o600)
        except OSError:
            pass  # best-effort; not fatal on filesystems that don't support chmod

    print(f"\nSaved to {config.SAVED_CONFIG_PATH}.")
    print("Run `quark init` anytime to redo this, or edit the file directly.")
    print("Any --flag or env var still overrides it for a single run.\n")
    return saved

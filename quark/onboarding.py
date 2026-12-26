from __future__ import annotations

import os

import httpx

from . import config
from .i18n import is_yes, say, tr, yes_no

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
    "15": ("chatgpt", "your ChatGPT plan (Plus, Pro, Business…) — sign in, no API key"),
}


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    raw = input(f"{tr(prompt)}{suffix}: ").strip()
    return raw or default


def _ask_choice(prompt: str, options: dict[str, tuple[str, str]], default_key: str) -> str:
    say(prompt)
    # A table: numbers right-aligned, names in one column, what each is in the next.
    num_w = max(len(key) for key in options)
    name_w = max(len(label) for label, _ in options.values())
    for key, (label, desc) in options.items():
        marker = tr("  (default)") if key == default_key else ""
        print(f"  {key:>{num_w}}) {label:<{name_w}}  {tr(desc)}{marker}")
    raw = input(tr(f"Choice [{default_key}]: ")).strip()
    return options.get(raw, options[default_key])[0]


def _ask_yes_no(prompt: str, default: bool = False) -> bool:
    lead = prompt[: len(prompt) - len(prompt.lstrip())]  # a blank line before it stays
    return is_yes(input(f"{lead}{tr(prompt.strip())} {yes_no(default)}: "), default)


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


def _setup_chatgpt() -> str:
    """Signs in with ChatGPT (the one step of setup that goes over the network, and only
    when this provider is chosen) and lets the user pick one of the plan's models."""
    from . import chatgpt_auth
    from .providers.chatgpt import ChatGPTPlanProvider

    if chatgpt_auth.status().get("signed_in") and _ask_yes_no("Already signed in with ChatGPT. Keep that sign-in?", default=True):
        pass
    else:
        try:
            chatgpt_auth.login()
        except (chatgpt_auth.ChatGPTAuthError, httpx.HTTPError) as exc:
            say(f"\nCouldn't sign in with ChatGPT: {exc}")
            say("You can try again later with: quark login chatgpt")
            return ""
    say(f"\nYou're using your ChatGPT plan. Manage usage: {chatgpt_auth.USAGE_URL}")
    try:
        models = ChatGPTPlanProvider(model="").list_models()
    except Exception:  # noqa: BLE001 - the model can be chosen later with /model
        models = []
    if not models:
        return ""
    say(f"\nModels in your plan:")
    for i, item in enumerate(models, 1):
        say(f"  {i}) {item.get('name') or item['id']}")
    raw = input(tr("Pick a number [1]: ")).strip()
    try:
        return models[int(raw) - 1]["id"] if raw else models[0]["id"]
    except (ValueError, IndexError):
        return models[0]["id"]


def run_onboarding() -> dict:
    """Interactive first-run setup. Entirely local: nothing here is ever sent
    to a model or over the network, except the one optional Ollama ping to
    list locally pulled models. Saved to ~/.quark/config.json; every value
    can still be overridden per-run with a --flag or env var."""
    say("Quark setup — runs once, saved to ~/.quark/config.json.")
    say("(Purely local: this never touches a model or sends any context — except signing in,")
    say(" if you choose your ChatGPT plan.)\n")

    provider = _ask_choice("Which provider?", PROVIDER_CHOICES, default_key="1")

    base_url: str | None = None
    api_key: str | None = None
    api_key_env_var = config.API_KEY_ENV_VARS.get(provider)

    if provider == "chatgpt":
        model = _setup_chatgpt()
    elif provider == "ollama":
        base_url = _ask("Ollama base URL", default="http://localhost:11434/v1")
        models = detect_ollama_models(base_url)
        if models:
            say(f"\nFound {len(models)} local model(s):")
            for i, name in enumerate(models, 1):
                say(f"  {i}) {name}")
            raw = input(tr("Pick a number [1]: ")).strip()
            try:
                model = models[int(raw) - 1] if raw else models[0]
            except (ValueError, IndexError):
                model = models[0]
        else:
            say("\nCouldn't reach Ollama to list models (is `ollama serve` running?).")
            model = _ask("Model name", default=config.DEFAULT_MODELS["ollama"])
    else:
        if api_key_env_var and os.environ.get(api_key_env_var):
            say(f"Found {api_key_env_var} already set in your environment — using it.")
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

    say(f"\nSaved to {config.SAVED_CONFIG_PATH}.")
    say("Run `quark init` anytime to redo this, or edit the file directly.")
    say("Any --flag or env var still overrides it for a single run.\n")
    return saved

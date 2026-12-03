from __future__ import annotations

from .anthropic import AnthropicProvider
from .base import CompletionResult, Provider
from .openai import DEFAULT_BASE_URL as OPENAI_DEFAULT_BASE_URL
from .openai import OpenAIProvider

OLLAMA_DEFAULT_BASE_URL = "http://localhost:11434/v1"
OLLAMA_PLACEHOLDER_API_KEY = "ollama"  # Ollama's OpenAI-compatible endpoint ignores it
# Google's and OpenRouter's own OpenAI-compatible endpoints: no native provider needed,
# same as Ollama above.
GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

PROVIDER_NAMES = ("anthropic", "openai", "ollama", "gemini", "openrouter")


def get_provider(
    name: str,
    api_key: str,
    model: str,
    base_url: str | None = None,
    extra: dict | None = None,
) -> Provider:
    """`extra` is a name -> factory map of plugin-contributed providers (see
    `quark.plugins.providers_from_plugins`), tried only after every built-in name
    below, so a plugin can add a provider but never shadow one of these."""
    if name == "anthropic":
        return AnthropicProvider(api_key=api_key, model=model)
    if name == "openai":
        return OpenAIProvider(api_key=api_key, model=model, base_url=base_url or OPENAI_DEFAULT_BASE_URL)
    if name == "ollama":
        provider = OpenAIProvider(
            api_key=api_key or OLLAMA_PLACEHOLDER_API_KEY,
            model=model,
            base_url=base_url or OLLAMA_DEFAULT_BASE_URL,
        )
        provider.is_ollama = True
        return provider
    if name == "gemini":
        provider = OpenAIProvider(api_key=api_key, model=model, base_url=base_url or GEMINI_DEFAULT_BASE_URL)
        provider.name = "gemini"
        return provider
    if name == "openrouter":
        provider = OpenAIProvider(api_key=api_key, model=model, base_url=base_url or OPENROUTER_DEFAULT_BASE_URL)
        provider.name = "openrouter"
        return provider
    if extra and name in extra:
        return extra[name](api_key, model, base_url)
    raise ValueError(f"Unknown provider '{name}'. Available: {', '.join(PROVIDER_NAMES)}")


__all__ = [
    "Provider",
    "CompletionResult",
    "AnthropicProvider",
    "OpenAIProvider",
    "PROVIDER_NAMES",
    "OLLAMA_DEFAULT_BASE_URL",
    "GEMINI_DEFAULT_BASE_URL",
    "OPENROUTER_DEFAULT_BASE_URL",
    "get_provider",
]

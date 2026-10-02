from __future__ import annotations

from .anthropic import AnthropicProvider
from .base import CompletionResult, Provider
from .openai import DEFAULT_BASE_URL as OPENAI_DEFAULT_BASE_URL
from .openai import OpenAIProvider

OLLAMA_DEFAULT_BASE_URL = "http://localhost:11434/v1"
OLLAMA_PLACEHOLDER_API_KEY = "ollama"  # Ollama's OpenAI-compatible endpoint ignores it

PROVIDER_NAMES = ("anthropic", "openai", "ollama")


def get_provider(name: str, api_key: str, model: str, base_url: str | None = None) -> Provider:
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
    raise ValueError(f"Unknown provider '{name}'. Available: {', '.join(PROVIDER_NAMES)}")


__all__ = [
    "Provider",
    "CompletionResult",
    "AnthropicProvider",
    "OpenAIProvider",
    "PROVIDER_NAMES",
    "OLLAMA_DEFAULT_BASE_URL",
    "get_provider",
]

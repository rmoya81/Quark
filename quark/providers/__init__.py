from .anthropic import AnthropicProvider
from .base import CompletionResult, Provider
from .openai import OpenAIProvider

PROVIDERS: dict[str, type[Provider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
}


def get_provider(name: str, api_key: str, model: str) -> Provider:
    try:
        cls = PROVIDERS[name]
    except KeyError as exc:
        raise ValueError(f"Unknown provider '{name}'. Available: {', '.join(PROVIDERS)}") from exc
    return cls(api_key=api_key, model=model)


__all__ = ["Provider", "CompletionResult", "AnthropicProvider", "OpenAIProvider", "PROVIDERS", "get_provider"]

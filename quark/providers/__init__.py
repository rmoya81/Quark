from __future__ import annotations

from .anthropic import DEFAULT_VERTEX_REGION, AnthropicProvider, VertexProvider
from .base import CompletionResult, Provider
from .bedrock import DEFAULT_REGION as BEDROCK_DEFAULT_REGION
from .bedrock import BedrockProvider
from .chatgpt import ChatGPTPlanProvider
from .openai import DEFAULT_AZURE_API_VERSION, AzureOpenAIProvider
from .openai import DEFAULT_BASE_URL as OPENAI_DEFAULT_BASE_URL
from .openai import OpenAIProvider

OLLAMA_DEFAULT_BASE_URL = "http://localhost:11434/v1"
OLLAMA_PLACEHOLDER_API_KEY = "ollama"  # Ollama's OpenAI-compatible endpoint ignores it

# Every one of these is just OpenAIProvider pointed at that service's own OpenAI-compatible
# endpoint: no provider-specific code needed, same as Ollama above.
GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
MISTRAL_DEFAULT_BASE_URL = "https://api.mistral.ai/v1"
GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
XAI_DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
FIREWORKS_DEFAULT_BASE_URL = "https://api.fireworks.ai/inference/v1"
TOGETHER_DEFAULT_BASE_URL = "https://api.together.ai/v1"
CEREBRAS_DEFAULT_BASE_URL = "https://api.cerebras.ai/v1"
HUGGINGFACE_DEFAULT_BASE_URL = "https://router.huggingface.co/v1"
MOONSHOT_DEFAULT_BASE_URL = "https://api.moonshot.ai/v1"

# name -> its default base_url, for every provider that's just OpenAIProvider under a
# different name and endpoint (everything except anthropic, openai, ollama, custom, azure
# and cloudflare below, which each need something more than a different base_url).
_OPENAI_COMPATIBLE_BASE_URLS = {
    "gemini": GEMINI_DEFAULT_BASE_URL,
    "openrouter": OPENROUTER_DEFAULT_BASE_URL,
    "mistral": MISTRAL_DEFAULT_BASE_URL,
    "groq": GROQ_DEFAULT_BASE_URL,
    "xai": XAI_DEFAULT_BASE_URL,
    "deepseek": DEEPSEEK_DEFAULT_BASE_URL,
    "fireworks": FIREWORKS_DEFAULT_BASE_URL,
    "together": TOGETHER_DEFAULT_BASE_URL,
    "cerebras": CEREBRAS_DEFAULT_BASE_URL,
    "huggingface": HUGGINGFACE_DEFAULT_BASE_URL,
    "moonshot": MOONSHOT_DEFAULT_BASE_URL,
}

PROVIDER_NAMES = (
    "anthropic", "openai", "chatgpt", "ollama", "custom", "azure", "bedrock", "vertex", "cloudflare",
    *_OPENAI_COMPATIBLE_BASE_URLS,
)


def get_provider(
    name: str,
    api_key: str,
    model: str,
    base_url: str | None = None,
    api_version: str | None = None,
    region: str | None = None,
    vertex_project: str | None = None,
    extra: dict | None = None,
) -> Provider:
    """`extra` is a name -> factory map of plugin-contributed providers (see
    `quark.plugins.providers_from_plugins`), tried only after every built-in name
    below, so a plugin can add a provider but never shadow one of these."""
    if name == "anthropic":
        return AnthropicProvider(api_key=api_key, model=model)
    if name == "bedrock":
        return BedrockProvider(api_key=api_key, model=model, region=region)
    if name == "vertex":
        return VertexProvider(api_key=api_key, model=model, project=vertex_project or "", region=region)
    if name == "chatgpt":
        # Paid with the user's ChatGPT plan after `quark login chatgpt`: no API key, the
        # OAuth token comes from ~/.quark/chatgpt-auth.json (see quark/chatgpt_auth.py).
        return ChatGPTPlanProvider(model=model)
    if name == "openai":
        return OpenAIProvider(api_key=api_key, model=model, base_url=base_url or OPENAI_DEFAULT_BASE_URL)
    if name == "custom":
        # Any OpenAI-Chat-Completions-compatible server Quark doesn't already know
        # the base_url for: vLLM, LM Studio, a company's internal gateway, etc. Unlike
        # "openai" there's no default endpoint — base_url is required.
        if not base_url:
            raise ValueError("--provider custom needs --base-url (or QUARK_BASE_URL) pointing at its endpoint")
        provider = OpenAIProvider(api_key=api_key, model=model, base_url=base_url)
        provider.name = "custom"
        return provider
    if name == "cloudflare":
        # Also OpenAI-compatible, but its URL encodes your account id, so there's no single
        # default endpoint the way the other OpenAI-compatible providers have one.
        if not base_url:
            raise ValueError(
                "--provider cloudflare needs --base-url (or QUARK_BASE_URL) set to "
                "https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1"
            )
        provider = OpenAIProvider(api_key=api_key, model=model, base_url=base_url)
        provider.name = "cloudflare"
        return provider
    if name == "azure":
        return AzureOpenAIProvider(
            api_key=api_key, model=model, base_url=base_url or "", api_version=api_version or DEFAULT_AZURE_API_VERSION
        )
    if name == "ollama":
        provider = OpenAIProvider(
            api_key=api_key or OLLAMA_PLACEHOLDER_API_KEY,
            model=model,
            base_url=base_url or OLLAMA_DEFAULT_BASE_URL,
        )
        provider.is_ollama = True
        return provider
    if name in _OPENAI_COMPATIBLE_BASE_URLS:
        provider = OpenAIProvider(api_key=api_key, model=model, base_url=base_url or _OPENAI_COMPATIBLE_BASE_URLS[name])
        provider.name = name
        return provider
    if extra and name in extra:
        return extra[name](api_key, model, base_url)
    raise ValueError(f"Unknown provider '{name}'. Available: {', '.join(PROVIDER_NAMES)}")


__all__ = [
    "Provider",
    "CompletionResult",
    "AnthropicProvider",
    "OpenAIProvider",
    "BedrockProvider",
    "ChatGPTPlanProvider",
    "VertexProvider",
    "BEDROCK_DEFAULT_REGION",
    "DEFAULT_VERTEX_REGION",
    "PROVIDER_NAMES",
    "OLLAMA_DEFAULT_BASE_URL",
    "GEMINI_DEFAULT_BASE_URL",
    "OPENROUTER_DEFAULT_BASE_URL",
    "MISTRAL_DEFAULT_BASE_URL",
    "GROQ_DEFAULT_BASE_URL",
    "XAI_DEFAULT_BASE_URL",
    "DEEPSEEK_DEFAULT_BASE_URL",
    "FIREWORKS_DEFAULT_BASE_URL",
    "TOGETHER_DEFAULT_BASE_URL",
    "CEREBRAS_DEFAULT_BASE_URL",
    "HUGGINGFACE_DEFAULT_BASE_URL",
    "MOONSHOT_DEFAULT_BASE_URL",
    "get_provider",
]

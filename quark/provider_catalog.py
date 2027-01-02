"""Every provider Quark can talk to, from models.dev: the open list of AI providers and their
models (prices, context, tools) that other agents read too (MIT, github.com/sst/models.dev).

Quark adds any of them that speaks OpenAI's API at an address of its own as a "custom"
connection with that address, its name and its key; the ones Quark has a provider of its own
for (Anthropic, Gemini, OpenRouter…) keep it. Prices and context go next to each model in the
model chooser, for every provider the list knows.

The list is read from the network at most every 12 hours and kept in ~/.quark/cache, so it
also works offline with the last copy.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from pathlib import Path

URL = "https://models.dev/api.json"
LOGO_URL = "https://models.dev/logos/{id}.svg"
_FRESH_SECONDS = 12 * 3600

# models.dev id -> Quark's own provider for it.
BUILT_IN = {
    "anthropic": "anthropic", "openai": "openai", "google": "gemini", "openrouter": "openrouter",
    "mistral": "mistral", "groq": "groq", "xai": "xai", "deepseek": "deepseek",
    "fireworks-ai": "fireworks", "togetherai": "together", "cerebras": "cerebras",
    "huggingface": "huggingface", "moonshotai": "moonshot", "azure": "azure",
    "amazon-bedrock": "bedrock", "google-vertex": "vertex", "cloudflare-workers-ai": "cloudflare",
}
# Left out on purpose: subscriptions whose terms allow only the tools they name (Quark isn't one),
# and services that are reached only through another agent.
_LEFT_OUT = re.compile(r"(coding-plan|code-plan|token-plan|copilot|cline|kilo|(^|-)pass$|claudinio|commandcode)", re.I)
# Shown first when nothing is searched: asked for (LM Studio, Ollama Cloud), then well known.
FEATURED = ("ollama-cloud", "lmstudio", "zai", "alibaba", "nebius", "deepinfra", "vercel", "nvidia", "baseten",
            "novita-ai", "sambanova", "scaleway", "ovhcloud", "github-models", "perplexity")
NAMES = {"lmstudio": "LM Studio"}
# Built in or not, what a local server needs no key for.
KEYLESS = {"lmstudio", "llama", "ollama"}

_lock = threading.Lock()
_data: dict | None = None
_read_at = 0.0
_logos: dict[str, str | None] = {}


class CatalogError(RuntimeError):
    pass


def _cache_file() -> Path:
    return Path.home() / ".quark" / "cache" / "models-dev.json"


def load(refresh: bool = False) -> dict:
    """models.dev's list: from memory, else the network, else the copy on disk (however old)."""
    global _data, _read_at
    with _lock:
        if _data is not None and not refresh and time.time() - _read_at < _FRESH_SECONDS:
            return _data
        path = _cache_file()
        if not refresh and _data is None and path.exists() and time.time() - path.stat().st_mtime < _FRESH_SECONDS:
            try:
                _data, _read_at = json.loads(path.read_text(encoding="utf-8")), path.stat().st_mtime
                return _data
            except (OSError, ValueError):
                pass
        import httpx

        try:
            response = httpx.get(URL, timeout=httpx.Timeout(30), follow_redirects=True)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not data:
                raise ValueError("empty")
        except (httpx.HTTPError, ValueError) as exc:
            if _data is not None:
                return _data
            try:
                _data, _read_at = json.loads(path.read_text(encoding="utf-8")), time.time()
                return _data
            except (OSError, ValueError):
                raise CatalogError(f"models.dev didn't answer ({exc.__class__.__name__}) and there's no saved copy of its list.") from None
        _data, _read_at = data, time.time()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass
        return data


def _usable(pid: str, p: dict) -> str | None:
    """How Quark adds it: "built-in", "compatible" (OpenAI's API at its own address), else None."""
    if _LEFT_OUT.search(pid):
        return None
    if pid in BUILT_IN:
        return "built-in"
    api = p.get("api") or ""
    if p.get("npm") in ("@ai-sdk/openai-compatible", "@ai-sdk/openai") and re.match(r"^https?://", api):
        return "compatible"
    return None


def _cheapest(models: dict) -> float | None:
    prices = [m["cost"]["input"] for m in models.values()
              if m.get("tool_call") and isinstance(m.get("cost"), dict) and isinstance(m["cost"].get("input"), (int, float))
              and m["cost"]["input"] > 0]
    return min(prices) if prices else None


def providers(query: str = "") -> list[dict]:
    """The providers Quark can add, the asked-for ones first, filtered by `query`."""
    data = load()
    out = []
    q = query.strip().lower()
    for pid, p in data.items():
        if not isinstance(p, dict):
            continue
        how = _usable(pid, p)
        if not how:
            continue
        name = NAMES.get(pid) or p.get("name") or pid
        if q and q not in pid.lower() and q not in name.lower():
            continue
        models = p.get("models") or {}
        free = all(
            isinstance(m.get("cost"), dict) and not m["cost"].get("input") and not m["cost"].get("output")
            for m in models.values()
        ) if models else False
        out.append({
            "id": pid,
            "name": name,
            "how": how,
            "provider": BUILT_IN.get(pid, "custom"),
            "base_url": (p.get("api") or "").rstrip("/") if how == "compatible" else None,
            "key_env": (p.get("env") or [None])[0],
            "needs_key": pid not in KEYLESS,
            "doc": p.get("doc") if isinstance(p.get("doc"), str) and p["doc"].startswith("https://") else None,
            "models": sum(1 for m in models.values() if m.get("tool_call")),
            "cheapest": _cheapest(models),
            "free": free,
            "local": bool(re.match(r"^https?://(localhost|127\.)", p.get("api") or "")),
        })
    rank = {pid: i for i, pid in enumerate(FEATURED)}
    out.sort(key=lambda p: (rank.get(p["id"], len(rank)), p["how"] != "built-in", p["name"].lower()))
    return [p for p in out if p["models"] or p["local"]]


def peek() -> dict | None:
    """The list if it's at hand (memory or a fresh enough copy on disk); else None, and it is
    fetched in the background for next time. Never waits on the network."""
    if _data is not None and time.time() - _read_at < _FRESH_SECONDS:
        return _data
    path = _cache_file()
    if _data is None and path.exists() and time.time() - path.stat().st_mtime < _FRESH_SECONDS:
        try:
            return load()
        except CatalogError:
            return None

    def fetch() -> None:
        try:
            load()
        except CatalogError:
            pass

    threading.Thread(target=fetch, daemon=True, name="models-dev").start()
    return _data


def model_facts(catalog_id: str | None, model: str) -> dict:
    """Price (US$ per million tokens), context and tools of `model` at a provider, when known."""
    if not catalog_id:
        return {}
    data = peek()
    if not data:
        return {}
    models = (data.get(catalog_id) or {}).get("models") or {}
    m = models.get(model) or models.get(model.split("/")[-1]) or {}
    if not m:
        return {}
    facts: dict = {}
    cost = m.get("cost") or {}
    if isinstance(cost.get("input"), (int, float)):
        facts["price_in"] = cost["input"]
    if isinstance(cost.get("output"), (int, float)):
        facts["price_out"] = cost["output"]
    context = (m.get("limit") or {}).get("context")
    if isinstance(context, int) and context > 0:
        facts["context_window"] = context
    if "tool_call" in m:
        facts["tools"] = bool(m["tool_call"])
    if m.get("attachment"):
        facts["images"] = True
    return facts


def catalog_id_of(provider: str, catalog: str | None = None) -> str | None:
    """The models.dev id for a connection: the one it was added from, else Quark's provider's."""
    if catalog:
        return catalog
    for pid, name in BUILT_IN.items():
        if name == provider:
            return pid
    return None


def logo(pid: str) -> str | None:
    """A provider's logo as a data: URL (shown in an <img>, where an SVG can't run anything)."""
    if not re.fullmatch(r"[a-z0-9._-]+", pid or ""):
        return None
    if pid in _logos:
        return _logos[pid]
    folder = _cache_file().parent / "logos"
    path = folder / f"{pid}.svg"
    svg = None
    try:
        svg = path.read_bytes()
    except OSError:
        import httpx

        try:
            response = httpx.get(LOGO_URL.format(id=pid), timeout=httpx.Timeout(10))
            if response.status_code == 200 and b"<svg" in response.content[:2000] and len(response.content) < 200_000:
                svg = response.content
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(svg)
                except OSError:
                    pass
        except httpx.HTTPError:
            return None  # not remembered: tried again next time
    _logos[pid] = "data:image/svg+xml;base64," + base64.b64encode(svg).decode() if svg else None
    return _logos[pid]

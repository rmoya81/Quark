"""Rough $/1M-token prices for the cost estimate in `quark usage`. Best-effort only —
Quark doesn't call out to any pricing API, so this table drifts out of date; treat its
numbers as ballpark, not a bill. An unlisted or local model shows token counts with no
guessed cost instead of a wrong one."""

from __future__ import annotations

# model id prefix -> (input $/1M tokens, output $/1M tokens)
PRICES_PER_MILLION: dict[str, tuple[float, float]] = {
    "claude-opus": (15.0, 75.0),
    "claude-sonnet": (3.0, 15.0),
    "claude-haiku": (0.8, 4.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gpt-4o": (2.5, 10.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "gpt-4.1-nano": (0.1, 0.4),
    "gpt-4.1": (2.0, 8.0),
    "o1-mini": (1.1, 4.4),
    "o1": (15.0, 60.0),
    "o3-mini": (1.1, 4.4),
    "o3": (2.0, 8.0),
}


def price_for(model: str) -> tuple[float, float] | None:
    """The longest key in PRICES_PER_MILLION that model starts with (case-insensitive),
    or None when nothing matches (e.g. an Ollama model, or one not in the table)."""
    model = model.lower()
    match = max((key for key in PRICES_PER_MILLION if model.startswith(key)), key=len, default=None)
    return PRICES_PER_MILLION.get(match) if match else None


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Estimated dollar cost for input_tokens + output_tokens on model, or None if its
    price isn't known."""
    prices = price_for(model)
    if prices is None:
        return None
    input_price, output_price = prices
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000


def session_usage_cost(usage: dict[str, dict[str, int]]) -> float | None:
    """Total estimated cost across every provider/model entry in a Session.usage dict
    (see quark.session.Session), or None if none of them have a known price."""
    total = 0.0
    any_known = False
    for key, entry in usage.items():
        provider, _, model = key.partition("/")
        if provider == "chatgpt":
            continue  # paid by the user's ChatGPT plan, not per token
        cost = estimate_cost(model, entry.get("input", 0), entry.get("output", 0))
        if cost is not None:
            total += cost
            any_known = True
    return total if any_known else None

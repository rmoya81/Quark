from quark.pricing import estimate_cost, price_for


def test_price_for_matches_longest_prefix():
    # "claude-sonnet" and no more specific key should win over any shorter match.
    assert price_for("claude-sonnet-5-5-20261101") == price_for("claude-sonnet-4-5")


def test_price_for_unknown_model_is_none():
    assert price_for("llama3.2") is None
    assert price_for("some-future-model-nobody-priced-yet") is None


def test_estimate_cost_scales_with_tokens_and_rate():
    cost_small = estimate_cost("gpt-4o-mini", 1_000_000, 0)
    cost_large = estimate_cost("gpt-4o-mini", 2_000_000, 0)
    assert cost_large == cost_small * 2
    assert cost_small > 0


def test_estimate_cost_unknown_model_is_none():
    assert estimate_cost("llama3.2", 1000, 1000) is None

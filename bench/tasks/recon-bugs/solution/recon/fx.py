from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .errors import ReconError

RATES = {"EUR": Decimal("1"), "USD": Decimal("0.92"), "GBP": Decimal("1.17"), "CHF": Decimal("1.04")}


def to_eur(amount: Decimal, currency: str, rates: dict[str, Decimal] | None = None) -> Decimal:
    """`amount` of `currency` in euros, rounded to cents."""
    table = RATES if rates is None else rates
    if currency not in table:
        raise ReconError(f"no rate for {currency}")
    return (Decimal(amount) * table[currency]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

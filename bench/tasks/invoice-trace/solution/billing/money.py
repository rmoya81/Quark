"""Money helpers. Amounts are integers in cents."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import BillingError


def parse_price(text: str) -> int:
    """'19.99' -> 1999 cents."""
    try:
        value = Decimal(text.strip())
    except InvalidOperation:
        raise BillingError(f"not a price: {text!r}") from None
    if value < 0:
        raise BillingError("prices can't be negative")
    cents = value * 100
    if cents != cents.to_integral_value():
        raise BillingError(f"at most two decimals: {text!r}")
    return int(cents)


def percent_of(cents: int, percent: int) -> int:
    """`percent`% of an amount in cents, rounded half up."""
    return int((Decimal(cents) * percent / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def format_cents(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"

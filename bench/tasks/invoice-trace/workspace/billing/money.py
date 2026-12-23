"""Money helpers. Amounts are integers in cents."""

from .errors import BillingError


def parse_price(text: str) -> int:
    """'19.99' -> 1999 cents."""
    try:
        value = float(text)
    except ValueError:
        raise BillingError(f"not a price: {text!r}") from None
    if value < 0:
        raise BillingError("prices can't be negative")
    return int(value * 100)


def percent_of(cents: int, percent: int) -> int:
    """`percent`% of an amount in cents."""
    return round(cents * percent / 100)


def format_cents(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"

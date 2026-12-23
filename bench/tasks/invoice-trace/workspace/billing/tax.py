from .errors import BillingError
from .money import percent_of

RATES = {"standard": 21, "reduced": 10, "super_reduced": 4}


def tax_for(net_cents: int, category: str) -> int:
    try:
        rate = RATES[category]
    except KeyError:
        raise BillingError(f"unknown category: {category}") from None
    return percent_of(net_cents, rate)

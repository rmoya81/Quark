from .errors import BillingError
from .money import percent_of

CODES = {"WELCOME10": 10, "VIP25": 25, "HALF": 50}


def discount_percent(code: str | None) -> int:
    if code is None:
        return 0
    try:
        return CODES[code]
    except KeyError:
        raise BillingError(f"unknown discount code: {code}") from None


def discount_for(cents: int, code: str | None) -> int:
    return percent_of(cents, discount_percent(code))

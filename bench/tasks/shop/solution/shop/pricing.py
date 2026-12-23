"""Prices are integers in cents to avoid floating-point rounding."""


def apply_coupons(price_cents: int, coupons: list[int]) -> int:
    """Apply percentage coupons (e.g. [10, 25]) to a price.

    Coupons stack additively: 10% + 25% = 35% off.
    """
    if price_cents < 0:
        raise ValueError("price must be >= 0")
    for pct in coupons:
        if pct < 0:
            raise ValueError("coupon percentages must be >= 0")
    discount = sum(coupons)
    return max(0, price_cents - price_cents * discount // 100)


def line_total(price_cents: int, quantity: int, coupons: list[int] | None = None) -> int:
    if quantity < 0:
        raise ValueError("quantity must be >= 0")
    return apply_coupons(price_cents, coupons or []) * quantity

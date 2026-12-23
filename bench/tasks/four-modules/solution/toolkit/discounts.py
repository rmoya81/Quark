def bulk_price(unit_cents: int, quantity: int) -> int:
    """Total price in cents with bulk discounts: 10% off from 10 units, 20% off from 50."""
    total = unit_cents * quantity
    if quantity >= 50:
        return total * 80 // 100
    if quantity >= 10:
        return total * 90 // 100
    return total

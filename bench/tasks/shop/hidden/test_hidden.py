import pytest

from shop import Inventory, OutOfStock, apply_coupons, line_total


def test_never_negative():
    assert apply_coupons(1000, [60, 50]) == 0
    assert apply_coupons(1000, [100]) == 0
    assert line_total(500, 3, [80, 80]) == 0


def test_regular_coupons_unchanged():
    assert apply_coupons(1000, [10, 25]) == 650
    assert apply_coupons(999, []) == 999


def test_oversell_raises_and_keeps_stock():
    inv = Inventory()
    inv.add("apple", 2)
    with pytest.raises(OutOfStock):
        inv.sell("apple", 3)
    assert inv.available("apple") == 2


def test_sell_exact_stock():
    inv = Inventory()
    inv.add("apple", 2)
    assert inv.sell("apple", 2) == 0

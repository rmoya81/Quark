import pytest

from shop import Inventory, OutOfStock, apply_coupons


def test_coupons_over_100_percent_give_zero():
    assert apply_coupons(1000, [70, 50]) == 0


def test_oversell_raises():
    inv = Inventory()
    inv.add("pear", 1)
    with pytest.raises(OutOfStock):
        inv.sell("pear", 2)
    assert inv.available("pear") == 1

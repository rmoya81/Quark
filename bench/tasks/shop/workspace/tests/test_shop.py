import pytest

from shop import Inventory, UnknownProduct, apply_coupons, line_total


def test_single_coupon():
    assert apply_coupons(1000, [10]) == 900


def test_stacked_coupons():
    assert apply_coupons(1000, [10, 25]) == 650


def test_line_total():
    assert line_total(250, 4, [20]) == 800


def test_sell_reduces_stock():
    inv = Inventory()
    inv.add("apple", 5)
    assert inv.sell("apple", 2) == 3


def test_unknown_product():
    with pytest.raises(UnknownProduct):
        Inventory().available("pear")

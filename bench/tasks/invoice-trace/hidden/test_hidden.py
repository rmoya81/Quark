import pytest

from billing import BillingError, Invoice, parse_price


def test_prices_convert_exactly():
    assert parse_price("19.99") == 1999
    assert parse_price("0.29") == 29
    assert parse_price("4.35") == 435
    assert parse_price("0.3") == 30


def test_tax_rounds_half_up():
    inv = Invoice()
    inv.add_line("Gum", "0.50", 1, "standard")  # 10.5 cents of tax -> 11
    assert inv.total() == 61
    inv = Invoice()
    inv.add_line("Gum", "0.25", 1, "reduced")  # 2.5 -> 3
    assert inv.total() == 28


def test_discount_before_tax():
    inv = Invoice()
    inv.add_line("Chair", "100.00", 1, "standard")
    inv.apply_code("VIP25")
    assert inv.total() == 9075  # 7500 + 21% tax


def test_discount_rounds_half_up_then_tax():
    inv = Invoice()
    inv.add_line("Pen", "0.25", 1, "super_reduced")
    inv.apply_code("HALF")  # 12.5 -> 13 off -> 12 net, tax 0.48 -> 0
    assert inv.total() == 12
    inv = Invoice()
    inv.add_line("Tea", "19.99", 3, "reduced")
    inv.apply_code("WELCOME10")  # net 5997, -600 = 5397, tax 539.7 -> 540
    assert inv.total() == 5937


def test_mixed_invoice():
    inv = Invoice()
    inv.add_line("Book", "19.99", 1, "reduced")
    inv.add_line("Lamp", "4.35", 3, "standard")
    inv.add_line("Bread", "1.15", 2, "super_reduced")
    # 1999 + 200 ; 1305 + 274.05->274 ; 230 + 9.2->9
    assert inv.total() == 1999 + 200 + 1305 + 274 + 230 + 9


def test_still_rejects_bad_input():
    with pytest.raises(BillingError):
        parse_price("abc")
    with pytest.raises(BillingError):
        Invoice().add_line("x", "1.00", 1, "luxury")

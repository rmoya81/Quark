from billing import Invoice, parse_price


def test_exact_cents():
    assert parse_price("19.99") == 1999


def test_half_up_tax():
    inv = Invoice()
    inv.add_line("Gum", "0.50", 1, "standard")
    assert inv.total() == 61


def test_discount_before_tax():
    inv = Invoice()
    inv.add_line("Chair", "100.00", 1, "standard")
    inv.apply_code("VIP25")
    assert inv.total() == 9075

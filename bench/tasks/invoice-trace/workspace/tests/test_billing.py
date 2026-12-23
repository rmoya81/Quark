import pytest

from billing import BillingError, Invoice, format_cents, parse_price


def test_simple_invoice():
    inv = Invoice()
    inv.add_line("Book", "10.00", 2, "reduced")
    assert inv.total() == 2200


def test_parse_round_price():
    assert parse_price("5") == 500
    assert parse_price("12.50") == 1250


def test_format():
    assert format_cents(1999) == "19.99"


def test_unknown_code():
    with pytest.raises(BillingError):
        Invoice().apply_code("NOPE")

from datetime import date
from decimal import Decimal

import pytest

from recon import Invoice, ReconError, match_payments, parse_statement, summarize, to_eur

INVOICES = [
    Invoice("INV-1001", Decimal("250.00"), date(2027, 3, 10)),
    Invoice("INV-1002", Decimal("99.90"), date(2027, 3, 20)),
]


def test_parse_beta():
    [p] = parse_statement("2027-03-05,Payment INV-1001,250.00,EUR\n", "BETA")
    assert p.day == date(2027, 3, 5) and p.amount == Decimal("250.00") and p.currency == "EUR"


def test_parse_acme_late_in_month():
    [p] = parse_statement("25/03/2027,Transfer,10.00,eur\n", "ACME")
    assert p.day == date(2027, 3, 25) and p.currency == "EUR"


def test_parse_errors():
    with pytest.raises(ReconError):
        parse_statement("2027-03-05,x,1.234,EUR", "BETA")
    with pytest.raises(ReconError):
        parse_statement("2027-03-05,x,1.00,EUR", "GAMMA")


def test_to_eur():
    assert to_eur(Decimal("100.00"), "USD") == Decimal("92.00")
    with pytest.raises(ReconError):
        to_eur(Decimal("1"), "JPY")


def test_match_by_reference_and_amount():
    payments = parse_statement("2027-03-05,Payment INV-1002,99.90,EUR\n2027-03-06,Transfer,250.00,EUR\n2027-03-07,Gift,5.00,EUR\n", "BETA")
    matches = match_payments(payments, INVOICES)
    assert [m.invoice.number if m.invoice else None for m in matches] == ["INV-1002", "INV-1001", None]
    summary = summarize(matches)
    assert summary.total_eur == Decimal("354.90") and summary.matched == 2
    assert [m.payment.description for m in summary.unmatched] == ["Gift"]


def test_regressions():
    [p] = parse_statement("05/03/2027,Transfer,10.00,EUR\n", "ACME")
    assert p.day == date(2027, 3, 5)
    assert to_eur(Decimal("33.30"), "USD", {"USD": Decimal("1.15")}) == Decimal("38.30")
    payments = parse_statement("2027-03-05,inv-1002,99.89,EUR\n2027-03-06,INV-1002,99.90,EUR\n", "BETA")
    assert [m.invoice.number if m.invoice else None for m in match_payments(payments, INVOICES)] == ["INV-1002", None]

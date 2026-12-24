from datetime import date
from decimal import Decimal

import pytest

from recon import Invoice, ReconError, match_payments, parse_statement, summarize, to_eur


def numbers(matches):
    return [m.invoice.number if m.invoice else None for m in matches]


# Statements: ACME is day/month/year, always.
@pytest.mark.parametrize(
    "text, expected",
    [("05/03/2027", date(2027, 3, 5)), ("12/01/2027", date(2027, 1, 12)), ("01/12/2027", date(2027, 12, 1)), ("25/03/2027", date(2027, 3, 25))],
)
def test_acme_dates(text, expected):
    [p] = parse_statement(f"{text},Transfer,10.00,EUR\n", "ACME")
    assert p.day == expected


def test_acme_rejects_month_day():
    with pytest.raises(ReconError):
        parse_statement("03/25/2027,Transfer,10.00,EUR\n", "ACME")


def test_beta_dates():
    [p] = parse_statement("2027-03-05,Transfer,10.00,EUR\n", "BETA")
    assert p.day == date(2027, 3, 5)


# Conversion: exact decimals, half up to cents.
@pytest.mark.parametrize(
    "amount, rate, expected",
    [("33.30", "1.15", "38.30"), ("1.15", "0.5", "0.58"), ("7.30", "1.25", "9.13"), ("10.05", "0.9", "9.05"), ("2.68", "1", "2.68"), ("0.01", "0.5", "0.01")],
)
def test_conversion_rounds_half_up(amount, rate, expected):
    result = to_eur(Decimal(amount), "USD", {"USD": Decimal(rate)})
    assert result == Decimal(expected)
    assert result.as_tuple().exponent == -2


def test_default_rates():
    assert to_eur(Decimal("100.00"), "USD") == Decimal("92.00")
    assert to_eur(Decimal("10.00"), "GBP") == Decimal("11.70")
    with pytest.raises(ReconError):
        to_eur(Decimal("1"), "JPY")


# Matching
INVOICES = [
    Invoice("INV-1001", Decimal("250.00"), date(2027, 3, 10)),
    Invoice("INV-1002", Decimal("99.90"), date(2027, 3, 20)),
    Invoice("INV-1003", Decimal("120.00"), date(2027, 3, 25)),
    Invoice("INV-1004", Decimal("120.00"), date(2027, 3, 15)),
    Invoice("INV-1000", Decimal("120.00"), date(2027, 3, 25)),
]


def run(lines, invoices=INVOICES, rates=None):
    return match_payments(parse_statement("\n".join(lines) + "\n", "BETA"), invoices, rates)


def test_reference_case_does_not_matter():
    assert numbers(run(["2027-03-05,payment inv-1002,99.90,EUR"])) == ["INV-1002"]
    assert numbers(run(["2027-03-05,Inv-1001 March,250.00,EUR"])) == ["INV-1001"]


def test_tolerance_includes_one_cent():
    assert numbers(run(["2027-03-05,INV-1002,99.89,EUR"])) == ["INV-1002"]
    assert numbers(run(["2027-03-05,INV-1002,99.91,EUR"])) == ["INV-1002"]
    assert numbers(run(["2027-03-05,INV-1002,99.88,EUR"])) == [None]


def test_tolerance_after_conversion():
    # 108.59 USD at 0.92 = 99.9028 -> 99.90
    assert numbers(run(["2027-03-05,INV-1002,108.59,USD"])) == ["INV-1002"]
    # 108.57 USD -> 99.8844 -> 99.88: two cents short
    assert numbers(run(["2027-03-05,INV-1002,108.57,USD"])) == [None]


def test_reference_to_unknown_or_wrong_amount_is_unmatched():
    assert numbers(run(["2027-03-05,INV-9999,99.90,EUR", "2027-03-05,INV-1001,99.90,EUR"])) == [None, None]


def test_invoice_closed_after_match():
    assert numbers(run(["2027-03-05,INV-1002,99.90,EUR", "2027-03-06,INV-1002,99.90,EUR"])) == ["INV-1002", None]
    assert numbers(run(["2027-03-05,Transfer,250.00,EUR", "2027-03-06,Transfer,250.00,EUR"])) == ["INV-1001", None]


def test_amount_only_picks_earliest_due_then_lowest_number():
    matches = run(["2027-03-05,Transfer,120.00,EUR"] * 4)
    assert numbers(matches) == ["INV-1004", "INV-1000", "INV-1003", None]


def test_reference_match_closes_for_amount_matches():
    matches = run(["2027-03-05,INV-1004,120.00,EUR", "2027-03-06,Transfer,120.00,EUR"])
    assert numbers(matches) == ["INV-1004", "INV-1000"]


def test_amount_only_needs_exact_amount():
    assert numbers(run(["2027-03-05,Transfer,99.89,EUR"])) == [None]


def test_summary():
    matches = run(["2027-03-05,INV-1002,99.90,EUR", "2027-03-06,Gift,5.00,EUR", "2027-03-07,INV-1002,99.90,EUR", "2027-03-08,Transfer,33.30,USD"], rates={"EUR": Decimal("1"), "USD": Decimal("1.15")})
    summary = summarize(matches)
    assert summary.total_eur == Decimal("243.10")
    assert summary.matched == 1
    assert [(m.payment.description, m.eur) for m in summary.unmatched] == [("Gift", Decimal("5.00")), ("INV-1002", Decimal("99.90")), ("Transfer", Decimal("38.30"))]

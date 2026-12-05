from datetime import date

from toolkit.dates import parse_iso_week
from toolkit.discounts import bulk_price
from toolkit.stats import mean, median
from toolkit.validation import is_valid_email


def test_no_discount_small_order():
    assert bulk_price(100, 3) == 300


def test_iso_week_2026():
    assert parse_iso_week("2026-W10") == date(2026, 3, 2)


def test_valid_email():
    assert is_valid_email("ana@example.com")
    assert not is_valid_email("ana example.com")


def test_mean_and_odd_median():
    assert mean([1, 2, 3]) == 2
    assert median([1, 2, 3]) == 2

from datetime import date

from toolkit.dates import parse_iso_week
from toolkit.discounts import bulk_price
from toolkit.stats import median
from toolkit.validation import is_valid_email


def test_discount_thresholds():
    assert bulk_price(100, 9) == 900
    assert bulk_price(100, 10) == 900
    assert bulk_price(100, 49) == 4410
    assert bulk_price(100, 50) == 4000


def test_iso_weeks():
    assert parse_iso_week("2027-W01") == date(2027, 1, 4)   # year starts on Friday
    assert parse_iso_week("2022-W01") == date(2022, 1, 3)   # Saturday
    assert parse_iso_week("2023-W01") == date(2023, 1, 2)   # Sunday
    assert parse_iso_week("2026-W10") == date(2026, 3, 2)   # Thursday
    assert parse_iso_week("2026-W53") == date(2026, 12, 28)


def test_email():
    assert is_valid_email("ana@example.com")
    assert not is_valid_email("@example.com")
    assert not is_valid_email("a@b@example.com")
    assert not is_valid_email("ana@localhost")


def test_median():
    assert median([1, 2, 3, 4]) == 2.5
    assert median([3, 1, 2]) == 2
    assert median([5]) == 5

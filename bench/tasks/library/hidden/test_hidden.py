from datetime import date

import pytest

from library import LOAN_DAYS, Catalog, NotAvailable, due_date


def test_crosses_month():
    # 2026-01-20 + 21 days = 2026-02-10, a Tuesday
    assert due_date(date(2026, 1, 20)) == date(2026, 2, 10)


def test_crosses_year_and_lands_on_sunday():
    # 2026-12-20 + 21 days = 2027-01-10, a Sunday -> Monday 2027-01-11
    assert due_date(date(2026, 12, 20)) == date(2027, 1, 11)


def test_sunday_moves_to_monday():
    # 2026-03-01 + 21 = 2026-03-22, a Sunday
    assert date(2026, 3, 22).weekday() == 6
    assert due_date(date(2026, 3, 1)) == date(2026, 3, 23)


def test_loan_days_unchanged():
    assert LOAN_DAYS == 21
    assert due_date(date(2026, 3, 2)) == date(2026, 3, 23)


def test_all_copies_on_loan():
    cat = Catalog()
    cat.add_title("978-1", copies=1)
    cat.lend("978-1", "ana", date(2026, 3, 2))
    assert not cat.is_available("978-1")
    with pytest.raises(NotAvailable):
        cat.lend("978-1", "luis", date(2026, 3, 2))
    cat.give_back("978-1", "ana")
    assert cat.is_available("978-1")

from datetime import date

from library import Catalog, due_date


def test_due_date_crosses_month():
    assert due_date(date(2026, 1, 20)) == date(2026, 2, 10)


def test_unavailable_when_all_copies_lent():
    cat = Catalog()
    cat.add_title("x", copies=1)
    cat.lend("x", "ana", date(2026, 3, 2))
    assert not cat.is_available("x")

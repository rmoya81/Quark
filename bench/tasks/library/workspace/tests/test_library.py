from datetime import date

from library import Catalog, due_date


def test_due_date_same_month():
    assert due_date(date(2026, 3, 2)) == date(2026, 3, 23)


def test_lend_and_return():
    cat = Catalog()
    cat.add_title("978-0", copies=2)
    cat.lend("978-0", "ana", date(2026, 3, 2))
    assert cat.on_loan("978-0") == 1
    cat.give_back("978-0", "ana")
    assert cat.on_loan("978-0") == 0


def test_unknown_title_not_available():
    assert not Catalog().is_available("nope")

from toolkit.discounts import bulk_price
from toolkit.stats import median
from toolkit.validation import is_valid_email


def test_fixes():
    assert bulk_price(100, 10) == 900
    assert median([4, 1, 3, 2]) == 2.5
    assert not is_valid_email("@x.com")

from decimal import Decimal

import pytest
from invoice import add_tax


def test_rates():
    assert add_tax(Decimal("100.00"), "OR") == Decimal("100.00")
    assert add_tax(Decimal("100.00"), "WA") == Decimal("106.50")
    assert add_tax(Decimal("100.00"), "CA") == Decimal("107.25")


def test_half_up():
    assert add_tax(Decimal("10.10"), "WA") == Decimal("10.76")  # 10.7565
    assert add_tax(Decimal("2.00"), "CA") == Decimal("2.15")  # 2.145


def test_unknown_region():
    with pytest.raises(KeyError):
        add_tax(Decimal("1.00"), "ZZ")

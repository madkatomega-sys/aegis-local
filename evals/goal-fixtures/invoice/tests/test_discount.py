from decimal import Decimal

import pytest
from invoice import apply_discount


def test_no_code():
    assert apply_discount(Decimal("20.00"), "") == Decimal("20.00")


def test_save10():
    assert apply_discount(Decimal("20.00"), "SAVE10") == Decimal("18.00")
    assert apply_discount(Decimal("9.99"), "save10") == Decimal("8.99")


def test_flat5_never_below_zero():
    assert apply_discount(Decimal("20.00"), "FLAT5") == Decimal("15.00")
    assert apply_discount(Decimal("3.00"), "flat5") == Decimal("0.00")


def test_unknown_code():
    with pytest.raises(ValueError):
        apply_discount(Decimal("20.00"), "FREE")

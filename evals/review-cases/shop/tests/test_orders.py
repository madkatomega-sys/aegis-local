import pytest
from orders import apply_discount, subtotal


def test_subtotal_counts_quantities():
    assert subtotal([("pen", 1.50, 2), ("pad", 3.25, 1)]) == 625


def test_apply_discount_rounds_to_the_nearest_cent():
    assert apply_discount(999, 10) == 899
    assert apply_discount(1000, 0) == 1000


def test_apply_discount_refuses_a_bad_percent():
    with pytest.raises(ValueError):
        apply_discount(1000, 120)

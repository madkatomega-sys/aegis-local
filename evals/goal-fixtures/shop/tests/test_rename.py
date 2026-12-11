import inspect
import warnings

import pytest
from shop import billing, orders, reports


def test_order_total():
    assert orders.order_total([(10.0, 2), (0.5, 3)]) == 21.5


def test_calc_total_is_deprecated():
    with pytest.warns(DeprecationWarning):
        assert orders.calc_total([(1.0, 1)]) == 1.0


def test_nothing_calls_the_old_name():
    for module in (reports, billing):
        assert "calc_total" not in inspect.getsource(module), module.__name__
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert billing.invoice_total([(1.0, 1)]) == 1.0
        assert reports.monthly([("2026-01-05", [(1.0, 1)])]) == {"2026-01": 1.0}

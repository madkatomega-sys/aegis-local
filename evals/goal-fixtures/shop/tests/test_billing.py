import inspect

from shop import billing


def test_due_date_any_format():
    assert billing.due_date("12/11/2026", 30) == "2027-01-10"
    assert billing.due_date("2026-12-11", 1) == "2026-12-12"
    assert billing.due_date("11 Dec 2026") == "2027-01-10"


def test_invoice_total():
    assert billing.invoice_total([(10.0, 2), (0.5, 3)], fee=1.0) == 22.5


def test_uses_shared_parser():
    assert not hasattr(billing, "parse_us_date")
    assert 'split("/")' not in inspect.getsource(billing)
    assert "parse_date" in inspect.getsource(billing)

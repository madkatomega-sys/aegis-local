import inspect

from shop import dates, reports

ORDERS = [("2026-11-30", [(10.0, 2)]), ("12/01/2026", [(5.0, 1)]), ("3 Dec 2026", [(1.25, 4)])]


def test_monthly_any_format():
    assert reports.monthly(ORDERS) == {"2026-11": 20.0, "2026-12": 10.0}


def test_iso_still_works():
    assert reports.monthly([("2026-01-05", [(2.5, 2)])]) == {"2026-01": 5.0}


def test_uses_shared_parser():
    assert not hasattr(reports, "_parse_date")
    assert "strptime" not in inspect.getsource(reports)
    assert dates.parse_date.__name__ in inspect.getsource(reports)

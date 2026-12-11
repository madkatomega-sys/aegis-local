from datetime import date

import pytest
from shop.dates import parse_date


@pytest.mark.parametrize("text", ["2026-12-11", "12/11/2026", "11 Dec 2026", " 11 dec 2026 ", "11 DEC 2026"])
def test_formats(text):
    assert parse_date(text) == date(2026, 12, 11)


@pytest.mark.parametrize("bad", ["", "2026/12/11", "11 December 2026", "13/01/2026", "yesterday"])
def test_bad(bad):
    with pytest.raises(ValueError):
        parse_date(bad)

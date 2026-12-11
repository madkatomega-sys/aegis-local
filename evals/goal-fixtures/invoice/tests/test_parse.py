from decimal import Decimal

import pytest
from invoice import Line, parse_line


def test_simple_line():
    assert parse_line("2 x Widget @ 3.50") == Line(2, "Widget", Decimal("3.50"))


def test_spaces_and_long_names():
    assert parse_line("  10 x  Blue Steel Bolt   @ 0.25 ") == Line(10, "Blue Steel Bolt", Decimal("0.25"))


def test_whole_price():
    assert parse_line("1 x Lamp @ 12") == Line(1, "Lamp", Decimal("12"))


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "Widget @ 3.50",
        "0 x Widget @ 3.50",
        "2 x @ 3.50",
        "2 x Widget @ 3.505",
        "two x Widget @ 3.50",
        "2 x Widget @ -1",
    ],
)
def test_bad_lines(bad):
    with pytest.raises(ValueError):
        parse_line(bad)

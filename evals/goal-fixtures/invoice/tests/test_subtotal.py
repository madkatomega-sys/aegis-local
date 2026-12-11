from decimal import Decimal

from invoice import Line, subtotal


def test_empty():
    assert subtotal([]) == Decimal("0.00")


def test_quantities_count():
    lines = [Line(2, "Widget", Decimal("3.50")), Line(3, "Bolt", Decimal("0.25"))]
    assert subtotal(lines) == Decimal("7.75")


def test_rounded_to_cents():
    assert subtotal([Line(1, "Thing", Decimal("0.125"))]) == Decimal("0.13")
    assert str(subtotal([Line(1, "Lamp", Decimal("12"))])) == "12.00"

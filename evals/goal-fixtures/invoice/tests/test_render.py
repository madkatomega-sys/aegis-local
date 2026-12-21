from decimal import Decimal

from invoice import Line, render

LINES = [Line(2, "Widget", Decimal("3.50")), Line(10, "Blue Steel Bolt", Decimal("0.25"))]


def test_layout():
    expected = (
        "2 x Widget                  7.00\n"
        "10 x Blue Steel Bolt        2.50\n"
        "Subtotal                    9.50\n"
        "Discount (SAVE10)          -0.95\n"
        "Tax (WA)                    0.56\n"
        "Total                       9.11\n"
    )
    assert render(LINES, "save10", "WA") == expected


def test_no_discount_row_without_a_code():
    text = render(LINES)
    assert "Discount" not in text
    assert text.splitlines()[-1] == "Total                       9.50"

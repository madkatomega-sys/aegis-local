"""Money in whole cents, so sums never drift."""

from decimal import ROUND_HALF_UP, Decimal


def cents(amount):
    """Convert dollars (a number, or a string such as "19.99") to whole cents, rounding half up."""
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_cents(value):
    """Format whole cents as dollars: 1999 is "$19.99" and -250 is "-$2.50"."""
    sign = "-" if value < 0 else ""
    dollars, rest = divmod(abs(value), 100)
    return f"{sign}${dollars:,}.{rest:02d}"

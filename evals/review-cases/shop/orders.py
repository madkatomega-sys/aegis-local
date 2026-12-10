"""Order totals, in whole cents."""

from money import cents


def subtotal(lines):
    """The total of (sku, unit price in dollars, quantity) lines, in cents."""
    return sum(cents(price) * quantity for _sku, price, quantity in lines)


def apply_discount(total, percent):
    """`total` cents less `percent` per cent, rounded to the nearest cent."""
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return total - round(total * percent / 100)

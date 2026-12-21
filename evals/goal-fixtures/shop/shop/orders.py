"""Orders: a list of (price, quantity) pairs."""

from __future__ import annotations


def calc_total(items: list[tuple[float, int]]) -> float:
    return round(sum(price * quantity for price, quantity in items), 2)

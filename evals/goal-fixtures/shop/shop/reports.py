"""Monthly totals."""

from __future__ import annotations

from datetime import date, datetime

from shop.orders import calc_total


def _parse_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%Y-%m-%d").date()  # ISO only


def monthly(orders: list[tuple[str, list[tuple[float, int]]]]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for when, items in orders:
        key = _parse_date(when).strftime("%Y-%m")
        totals[key] = round(totals.get(key, 0.0) + calc_total(items), 2)
    return totals

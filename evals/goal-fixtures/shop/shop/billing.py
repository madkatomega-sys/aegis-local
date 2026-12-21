"""Due dates."""

from __future__ import annotations

from datetime import date, timedelta

from shop.orders import calc_total


def parse_us_date(text: str) -> date:
    month, day, year = (int(part) for part in text.strip().split("/"))
    return date(year, month, day)  # US only


def due_date(text: str, days: int = 30) -> str:
    return (parse_us_date(text) + timedelta(days=days)).isoformat()


def invoice_total(items: list[tuple[float, int]], fee: float = 0.0) -> float:
    return round(calc_total(items) + fee, 2)

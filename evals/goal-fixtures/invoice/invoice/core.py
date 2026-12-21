"""The invoice module: see README.md for what each function does."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

CENT = Decimal("0.01")
TAX_RATES = {"OR": Decimal("0"), "WA": Decimal("0.065"), "CA": Decimal("0.0725")}


@dataclass(frozen=True)
class Line:
    quantity: int
    name: str
    unit_price: Decimal


def parse_line(text: str) -> Line:
    raise NotImplementedError


def subtotal(lines: list[Line]) -> Decimal:
    raise NotImplementedError


def apply_discount(amount: Decimal, code: str) -> Decimal:
    raise NotImplementedError


def add_tax(amount: Decimal, region: str) -> Decimal:
    raise NotImplementedError


def render(lines: list[Line], code: str = "", region: str = "OR") -> str:
    raise NotImplementedError

"""Stock levels, read from a CSV file of sku,quantity rows."""

import csv
from pathlib import Path


class StockError(Exception):
    """A stock file that can't be read, or an order the stock can't fill."""


def load_stock(path):
    """Read sku,quantity rows into a dict. A missing file or a bad row raises StockError."""
    stock = {}
    try:
        with Path(path).open(newline="", encoding="utf-8") as fh:
            for number, row in enumerate(csv.reader(fh), start=1):
                if len(row) != 2 or not row[1].strip().isdigit():
                    raise StockError(f"{path}:{number}: expected sku,quantity")
                stock[row[0].strip()] = int(row[1])
    except OSError as exc:
        raise StockError(f"can't read {path}: {exc}") from exc
    return stock


def reserve(stock, sku, quantity):
    """Take `quantity` of `sku` out of `stock`. Raises StockError if there isn't enough."""
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    have = stock.get(sku, 0)
    if have < quantity:
        raise StockError(f"{sku}: {have} in stock, {quantity} wanted")
    stock[sku] = have - quantity

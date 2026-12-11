# shop

- `shop.orders` holds orders: a list of `(price, quantity)` pairs. `calc_total(items)` adds them up.
- `shop.reports.monthly(orders)` groups order totals by month: `orders` is a list of `(date text, items)`,
  and the result maps `"YYYY-MM"` to the month's total.
- `shop.billing.due_date(text, days)` returns the date `days` days after the order date, as `"YYYY-MM-DD"`.

## The refactor

1. A new module, `shop/dates.py`, with `parse_date(text) -> datetime.date`. It accepts the three formats
   customers use: ISO `2026-12-11`, US `12/11/2026` (month first), and `11 Dec 2026` (a three-letter month
   name, any case). Spaces around the text don't matter. Anything else raises `ValueError`.
2. `reports.py` and `billing.py` both use `shop.dates.parse_date` and keep no date parser of their own, so
   both accept all three formats.
3. `orders.calc_total` is renamed `orders.order_total`. `calc_total` stays as an alias that gives a
   `DeprecationWarning` and returns the same result. Nothing in the package calls `calc_total` any more.

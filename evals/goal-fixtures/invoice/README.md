# invoice

A small invoice module. Every amount is a `Decimal`, rounded to cents with `ROUND_HALF_UP`.

- `parse_line(text)` reads `"<quantity> x <name> @ <unit price>"`, such as `"2 x Widget @ 3.50"`, into a
  `Line(quantity, name, unit_price)`. Spaces around the parts don't matter, and the name may contain spaces.
  The quantity is a whole number of at least 1, and the price has at most two decimal places. Anything else
  raises `ValueError`.
- `subtotal(lines)` is the sum of quantity times unit price over the lines, rounded to cents. No lines is 0.00.
- `apply_discount(amount, code)`: `SAVE10` takes 10 percent off, `FLAT5` takes 5.00 off, and an empty code
  changes nothing. Codes are case-insensitive. An unknown code raises `ValueError`. The result is rounded to
  cents and never below 0.00.
- `add_tax(amount, region)` adds the rate in `TAX_RATES` for the region (`"OR"` 0, `"WA"` 6.5 percent, `"CA"`
  7.25 percent), rounded to cents. An unknown region raises `KeyError`.
- `render(lines, code="", region="OR")` returns the invoice as text: one row per line, then Subtotal,
  Discount, Tax and Total rows. See tests/test_render.py for the exact layout.

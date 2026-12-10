from money import cents, format_cents


def test_cents_rounds_half_up():
    assert cents("19.99") == 1999
    assert cents(0.125) == 13


def test_format_cents():
    assert format_cents(1999) == "$19.99"
    assert format_cents(-250) == "-$2.50"
    assert format_cents(123456) == "$1,234.56"

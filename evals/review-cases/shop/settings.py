"""Settings from the environment, with defaults."""

import os

DEFAULTS = {"currency": "USD", "tax_rate": "0.0", "payments_url": "http://localhost:8000/payments", "timeout": "10"}


def get(name):
    """A setting: SHOP_<NAME> from the environment, or its default."""
    return os.environ.get(f"SHOP_{name.upper()}", DEFAULTS[name])

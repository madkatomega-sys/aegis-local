"""Text helpers."""

import re


def slugify(text):
    """Lower-case words joined by hyphens: "Blue Mug (Large)" becomes "blue-mug-large"."""
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))

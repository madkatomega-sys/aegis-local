"""tests/smoke/smoke.py's own helpers, which the CI smoke test and the release walkthrough share."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "smoke"))

import smoke  # noqa: E402


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ('{"chunk_id": "a"}', [{"chunk_id": "a"}]),
        ('{"chunk_id": "a"}\n{"chunk_id": "b"}', [{"chunk_id": "a"}, {"chunk_id": "b"}]),
        ('[{"chunk_id": "a"}, {"chunk_id": "b"}]\n', [[{"chunk_id": "a"}, {"chunk_id": "b"}]]),
        ("  \n", []),
    ],
    ids=["one-block", "a-block-per-hit", "one-list", "nothing"],
)
def test_every_json_block_in_a_result_is_read(text, values):
    """Found by 0.5.0's walkthrough: with search by meaning, each hit came back as its own block."""
    assert smoke.json_values(text) == values

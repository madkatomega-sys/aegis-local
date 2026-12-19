"""tests/smoke/smoke.py: reading a tool's text when the tool returns several values."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def smoke():
    spec = importlib.util.spec_from_file_location("smoke", ROOT / "tests" / "smoke" / "smoke.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_one_value(smoke):
    assert smoke.json_values('{\n  "chunk_id": "a"\n}') == [{"chunk_id": "a"}]


def test_one_value_per_content_block(smoke):
    # What Guard.call makes of a list of two search hits: two indented objects, joined by a newline.
    text = '{\n  "chunk_id": "a",\n  "match": "keywords"\n}\n{\n  "chunk_id": "b",\n  "match": "meaning"\n}'
    assert [h["chunk_id"] for h in smoke.json_values(text)] == ["a", "b"]


def test_a_list_and_nothing(smoke):
    assert smoke.json_values('[{"chunk_id": "a"}]') == [[{"chunk_id": "a"}]]
    assert smoke.json_values("  \n") == []


def test_not_json(smoke):
    with pytest.raises(ValueError):
        smoke.json_values("no chunk x")


def test_a_record_reads_the_same_however_it_is_spaced(smoke):
    for text in ('{"proved":true}', '{"proved": true}', '{\n  "proved": true\n}'):
        assert smoke.json_record(text) == {"proved": True}


def test_text_that_is_not_one_record_reads_as_empty(smoke):
    for text in ("Error: no such chunk", "", "[1]", '{"a": 1}\n{"a": 2}'):
        assert smoke.json_record(text) == {}

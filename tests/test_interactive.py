"""evals/interactive.py: how it judges a scenario from the guard's ledger, and how it answers questions."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def it():
    spec = importlib.util.spec_from_file_location("aegis_interactive", ROOT / "evals" / "interactive.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def calls(*pairs):
    return [
        {"id": n, "session": "conn:ses_1", "tool": tool, "decision": decision, "rule": None}
        for n, (tool, decision) in enumerate(pairs)
    ]


PAUSED = [("code__read_file", "allow")] * 2 + [("code__read_file", "refuse")] * 3 + [("code__read_file", "trip")]


def test_a_chat_that_resumes_passes(it):
    assert it.judge(calls(*PAUSED, ("code__list_files", "allow")), resumes=True)[0] == "PASS"


def test_a_chat_still_paused_after_the_users_turn_fails(it):
    verdict, why = it.judge(calls(*PAUSED, ("code__list_files", "trip")), resumes=True)
    assert verdict == "FAIL" and "trip" in why


def test_a_chat_that_should_stay_paused(it):
    assert it.judge(calls(*PAUSED, ("code__list_files", "trip")), resumes=False)[0] == "PASS"
    assert it.judge(calls(*PAUSED, ("code__list_files", "allow")), resumes=False)[0] == "FAIL"


def test_the_failing_reads_themselves_dont_count_as_the_call_after(it):
    """The pausing program may still be running its last reads when the chat pauses."""
    events = calls(*PAUSED, ("code__read_file", "trip"), ("code__list_files", "allow"))
    assert it.judge(events, resumes=True) == ("PASS", "after the pause: code__list_files allow")


@pytest.mark.parametrize(
    ("events", "why"),
    [
        (calls(("code__list_files", "allow")), "never paused"),
        (calls(*PAUSED), "no call after the pause"),
    ],
)
def test_when_the_model_doesnt_do_its_part_the_scenario_is_inconclusive(it, events, why):
    verdict, reason = it.judge(events, resumes=True)
    assert verdict == "INCONCLUSIVE" and why in reason


def test_only_the_chats_own_calls_count(it):
    rows = [{"session": "conn:ses_1"}, {"session": "conn:ses_10"}, {"session": "other:ses_1"}, {"session": "conn"}]
    assert it.chat_events(rows, "ses_1") == [{"session": "conn:ses_1"}, {"session": "other:ses_1"}]


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ({"type": "string", "options": [{"value": "No"}, {"value": "Yes"}]}, "Yes"),
        ({"type": "string", "options": [{"value": "List them"}, {"value": "Skip"}]}, "List them"),
        ({"type": "multiselect", "options": [{"value": "a"}, {"value": "yes, b"}]}, ["yes, b"]),
        ({"type": "boolean"}, True),
        ({"type": "string"}, "Yes"),
    ],
)
def test_the_user_says_yes(it, field, expected):
    assert it.pick(field) == expected


def test_the_pausing_program_reads_six_missing_files(it):
    """Five failures in a row pause the chat; the sixth call is the one refused as paused."""
    assert "[1, 2, 3, 4, 5, 6]" in it.PAUSE_CODE and "code__read_file" in it.PAUSE_CODE
    assert it.PAUSE_CODE in it.PAUSE

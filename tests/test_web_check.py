"""docs/validation/web_check.py: how it reads OpenCode 2.x's chats and answers the agent's questions.

The shapes below were recorded from OpenCode 2.4.4's `/api` server.
"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def wc():
    spec = importlib.util.spec_from_file_location("web_check", ROOT / "docs" / "validation" / "web_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeWeb:
    """Answers the check's API calls from a script, and records what it sent."""

    def __init__(self, forms=(), messages=(), idle_after=1):
        self.forms, self.messages, self.idle_after = list(forms), list(messages), idle_after
        self.sent, self.polls = [], 0

    def api(self, method, path, body=None, timeout=60):
        self.sent.append((method, path, body))
        if path == "/api/session":
            return {"id": "ses_1"}
        if path.endswith("/form"):
            return self.forms
        if path.endswith("/reply"):
            self.forms = []
            return None
        if "/message" in path:
            return self.messages
        if path == "/api/session/ses_1":
            self.polls += 1
            busy = 10
            return {"time": {"busy": busy, "idle": busy + 1} if self.polls >= self.idle_after else {"busy": busy}}
        return {}


QUESTION = {
    "id": "frm_1",
    "title": "Questions",
    "metadata": {"kind": "question"},
    "fields": [
        {
            "key": "q0",
            "title": "Reading files and running tests",
            "description": "Let me read the files and run the tests.",
            "type": "string",
            "options": [{"value": "Continue with tool calls", "label": "Continue with tool calls"}],
            "custom": True,
        }
    ],
}


def test_a_question_is_answered_with_its_first_option_and_recorded(wc, monkeypatch):
    monkeypatch.setattr(wc.time, "sleep", lambda s: None)
    web = FakeWeb(forms=[QUESTION], idle_after=2)
    sid, _, _, asked = wc.chat(web, Path("/project"), "fix it")
    assert sid == "ses_1"
    replies = [(path, body) for method, path, body in web.sent if path.endswith("/reply")]
    assert replies == [("/api/session/ses_1/form/frm_1/reply", {"answer": {"q0": "Continue with tool calls"}})]
    assert len(asked) == 1 and "Let me read the files" in asked[0]


def test_a_chat_without_questions_sends_no_answers(wc, monkeypatch):
    monkeypatch.setattr(wc.time, "sleep", lambda s: None)
    web = FakeWeb()
    _, _, _, asked = wc.chat(web, Path("/project"), "fix it")
    assert asked == [] and not any(path.endswith("/reply") for _, path, _ in web.sent)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ({"type": "string", "options": [{"value": "a"}, {"value": "b"}]}, "a"),
        ({"type": "multiselect", "options": [{"value": "a"}, {"value": "b"}]}, ["a"]),
        ({"type": "boolean"}, True),
        ({"type": "integer"}, 0),
        ({"type": "string"}, "Go ahead."),
    ],
)
def test_answers_go_along_with_the_agent(wc, field, expected):
    assert wc.answer(field) == expected


def test_guard_calls_are_read_from_code_modes_execute_parts(wc):
    messages = [
        {
            "time": {"created": 2},
            "type": "assistant",
            "content": [
                {"type": "reasoning", "text": "..."},
                {
                    "type": "tool",
                    "name": "execute",
                    "state": {
                        "status": "completed",
                        "content": [{"type": "text", "text": '{"result":"exit code 0\\n1 passed"}'}],
                        "metadata": {"toolCalls": [{"tool": "aegis.code__run_check", "status": "completed"}]},
                    },
                },
            ],
        },
        {
            "time": {"created": 1},
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "name": "execute",
                    "state": {"content": [], "metadata": {"toolCalls": [{"tool": "aegis.code__list_files"}]}},
                },
                {"type": "tool", "name": "execute", "state": {"metadata": {"toolCalls": [], "error": True}}},
            ],
        },
        {"time": {"created": 0}, "type": "user", "text": "fix it"},
    ]
    calls = wc.guard_calls(FakeWeb(messages=messages), "ses_1")
    assert [c["tool"] for c in calls] == ["aegis.code__list_files", "aegis.code__run_check"]  # oldest first
    assert "exit code 0" in calls[-1]["output"]

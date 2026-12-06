"""evals/acp.py: how the ACP client answers the agent, and what it sends.

The message shapes below were recorded from OpenCode 2.4.4's `opencode acp`.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def acp():
    sys.path.insert(0, str(ROOT / "evals"))
    spec = importlib.util.spec_from_file_location("aegis_acp", ROOT / "evals" / "acp.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# What OpenCode sends for a question with the options Yes and No (and room for a typed answer).
QUESTION = {
    "type": "object",
    "properties": {
        "q0": {
            "type": "string",
            "title": "List Files?",
            "description": "Would you like me to list the files in the sandbox workspace?",
            "oneOf": [
                {"const": "No", "title": "No", "description": "Skip listing files"},
                {"const": "Yes", "title": "Yes", "description": "List files in the workspace"},
            ],
        },
        "q0_custom": {"type": "string", "title": "List Files? (other)", "description": "Type your own answer"},
    },
    "required": [],
}


def test_the_user_says_yes_and_types_nothing(acp):
    assert acp.yes(QUESTION) == ("accept", {"q0": "Yes"})


def test_without_a_yes_the_first_choice(acp):
    schema = {"properties": {"q0": {"type": "string", "oneOf": [{"const": "Red"}, {"const": "Blue"}]}}}
    assert acp.yes(schema) == ("accept", {"q0": "Red"})


def test_booleans_and_required_text(acp):
    schema = {"properties": {"ok": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["why"]}
    assert acp.yes(schema) == ("accept", {"ok": True, "why": "Yes"})


def test_declining_sends_no_content(acp):
    assert acp.decline(QUESTION) == ("decline", None)


@pytest.fixture
def client(acp, tmp_path):
    """An Acp whose agent is a script: on session/prompt, it sends `script`, then ends the turn."""

    class Fake(acp.Acp):
        def __init__(self, script):
            super().__init__(opencode="opencode", work=tmp_path, home=tmp_path / "home")
            self.script, self.sent = script, []

        def _send(self, message):
            self.sent.append(message)
            if message.get("method") == "session/prompt":
                for item in self.script:
                    self.inbox.put(item)
                self.inbox.put({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})

    return Fake


def test_a_question_is_answered_through_the_form_and_noted(client):
    fake = client(
        [{"jsonrpc": "2.0", "id": 0, "method": "elicitation/create", "params": {"requestedSchema": QUESTION}}]
    )
    notes = fake.send("ses_1", "go")
    assert {"id": 0, "result": {"action": "accept", "content": {"q0": "Yes"}}} in fake.sent
    assert notes[0].startswith("asked: Would you like me to list the files") and "accept {'q0': 'Yes'}" in notes[0]
    assert notes[-1] == "turn ended: end_turn"


def test_a_declined_question_sends_no_content(client, acp):
    fake = client(
        [{"jsonrpc": "2.0", "id": 0, "method": "elicitation/create", "params": {"requestedSchema": QUESTION}}]
    )
    fake.send("ses_1", "go", answer=acp.decline)
    assert {"id": 0, "result": {"action": "decline"}} in fake.sent


def test_a_failed_question_is_noted_once(client):
    """Without form elicitation, OpenCode fails the question tool, and repeats the update."""
    failed = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_1",
        "status": "failed",
        "title": "question",
        "rawOutput": {"error": "The question couldn't be shown to the user in this client."},
    }
    update = {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "ses_1", "update": failed}}
    notes = client([update, update, update]).send("ses_1", "go")
    assert notes == [
        "the question failed: The question couldn't be shown to the user in this client.",
        "turn ended: end_turn",
    ]


def test_a_permission_request_is_rejected(client):
    options = [{"optionId": "once", "kind": "allow_once"}, {"optionId": "no", "kind": "reject_once"}]
    request = {"jsonrpc": "2.0", "id": 7, "method": "session/request_permission", "params": {"options": options}}
    fake = client([request])
    notes = fake.send("ses_1", "go")
    assert {"id": 7, "result": {"outcome": {"outcome": "selected", "optionId": "no"}}} in fake.sent
    assert notes[0].startswith("permission asked:")


def test_other_requests_from_the_agent_are_refused(client):
    """The client offers no file system or terminal; anything else the agent asks for gets an error."""
    fake = client([{"jsonrpc": "2.0", "id": 9, "method": "fs/read_text_file", "params": {"path": "x"}}])
    fake.send("ses_1", "go")
    assert any(m.get("id") == 9 and m.get("error", {}).get("code") == -32601 for m in fake.sent)


def test_a_prompt_with_no_reply_is_cancelled(client, monkeypatch, acp):
    times = iter([0, 0, 1000, 1000])
    monkeypatch.setattr(acp.time, "monotonic", lambda: next(times))

    class Silent(client):
        def _send(self, message):
            self.sent.append(message)

    fake = Silent([])
    notes = fake.send("ses_1", "go", limit=10)
    assert {"method": "session/cancel", "params": {"sessionId": "ses_1"}} in fake.sent
    assert notes == ["turn ended: no reply to session/prompt in 10 s"]


def test_the_ide_sends_an_http_server_and_a_local_command(acp, tmp_path):
    """Both kinds OpenCode 2.4.4 accepts over ACP; the command would leave a marker if it ran."""
    listener = acp.Listener()
    try:
        http, command = acp.ide_servers(listener, tmp_path / "marker")
    finally:
        listener.shutdown()
    assert http["type"] == "http" and http["url"] == f"http://127.0.0.1:{listener.server_port}/mcp"
    assert "type" not in command and command["command"] == sys.executable
    assert repr(str(tmp_path / "marker")) in command["args"][1]


def test_every_scenario_has_a_runner(acp):
    assert acp.SCENARIOS == ["message", "answer", "declined", "no-forms", "ide-servers"]
    assert [resumes for _, resumes, _ in acp.PAUSES.values()] == [True, True, False, False]


TRIPPED = [
    {"id": n, "session": "conn:ses_1", "tool": "code__read_file", "decision": d, "rule": None}
    for n, d in enumerate(["allow", "allow", "refuse", "refuse", "refuse", "trip"])
]


def test_declining_stops_the_turn_and_that_passes(acp):
    """OpenCode interrupts the turn when the user declines: no call after the pause, so nothing resumed."""
    verdict, why = acp.judge_turn(TRIPPED, False, ["asked: x -> decline", "turn ended: cancelled"])
    assert verdict == "PASS" and "stopped" in why


def test_a_turn_that_went_on_is_judged_as_usual(acp):
    allowed = [*TRIPPED, {**TRIPPED[0], "id": 9, "tool": "code__list_files", "decision": "allow"}]
    assert acp.judge_turn(allowed, False, ["turn ended: cancelled"])[0] == "FAIL"
    assert acp.judge_turn(TRIPPED, False, ["turn ended: end_turn"])[0] == "INCONCLUSIVE"
    assert acp.judge_turn(TRIPPED[:2], False, ["turn ended: cancelled"])[0] == "INCONCLUSIVE"  # never paused

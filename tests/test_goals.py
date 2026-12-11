"""Goals that outlive a chat (aegis_guard/goals.py): what a goal may say, and its budget."""

import pytest

from aegis_guard.goals import GoalError, GoalStore, left, new_goal, spent

SPEC = {
    "objective": "Parse the order form.",
    "tasks": [
        {"id": "parse", "title": "Quantities parse", "test": "tests/test_parse.py"},
        {"title": "Lint is clean", "run_check": "ruff"},
        {"id": "proof", "title": "The bound holds", "proof": "Proofs/Bound.lean"},
    ],
    "budget": {"hours": 2, "tool_calls": 3, "rounds": 2},
}


def test_a_goal_has_tasks_with_checks_and_a_budget():
    goal = new_goal(SPEC, now=100.0)
    assert [t["id"] for t in goal["tasks"]] == ["parse", "t2", "proof"]
    assert [t["check"] for t in goal["tasks"]] == [
        {"kind": "run_check", "check": "pytest", "path": "tests/test_parse.py"},
        {"kind": "run_check", "check": "ruff"},
        {"kind": "proof", "path": "Proofs/Bound.lean"},
    ]
    assert not any(t["done"] for t in goal["tasks"])
    assert goal["used"] == {"tool_calls": 0, "rounds": 0, "started": None}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"tasks": []}, "at least one task"),
        ({"tasks": [{"title": "x"}]}, "exactly one of test, run_check or proof"),
        ({"tasks": [{"title": "x", "test": "a.py", "proof": "b.lean"}]}, "exactly one"),
        ({"tasks": [{"title": "x", "run_check": "bash"}]}, "run_check must be one of"),
        ({"tasks": [{"title": "x", "test": "../outside.py"}]}, "inside the workspace"),
        ({"tasks": [{"title": "x", "test": "/etc/passwd"}]}, "inside the workspace"),
        ({"tasks": [{"title": "x", "proof": "a.py"}]}, ".lean file"),
        ({"tasks": [{"id": "a", "title": "x", "test": "a.py"}, {"id": "a", "title": "y", "test": "b.py"}]}, "unique"),
        ({"tasks": [{"title": "x", "test": "a.py", "done": True}]}, "unknown setting"),
        ({"budget": {"hours": 1, "tool_calls": 5}}, "budget needs"),
        ({"budget": {"hours": 0, "tool_calls": 5, "rounds": 1}}, "hours"),
        ({"budget": {"hours": 1, "tool_calls": 0, "rounds": 1}}, "tool_calls"),
        ({"owner": "me"}, "unknown setting"),
    ],
)
def test_a_goal_that_cant_be_checked_or_bounded_is_refused(change, message):
    with pytest.raises(GoalError, match=message):
        new_goal({**SPEC, **change})


def test_the_budget_is_spent_by_calls_or_time_and_extended_by_the_user(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    goal_id = store.create(SPEC)
    spent_out = f"goal {goal_id} has spent its budget: its 3 tool calls are used"
    assert [store.spend(goal_id) for _ in range(4)] == ["", "", "", spent_out]
    store.extend(goal_id, tool_calls=1)
    assert store.spend(goal_id) == ""
    goal = store.get(goal_id)
    goal["used"]["started"] = 1000.0
    assert spent(goal, now=1000.0 + 2 * 3600 + 1) == "its 2 hours have passed since the first round"
    assert left(goal, now=1000.0 + 3600)["hours"] == 1.0
    with pytest.raises(GoalError, match="no goal"):
        store.extend("g-000000", hours=1)
    store.close()
    again = GoalStore(tmp_path / "goals.sqlite")  # kept on disk, as in the guard's data volume
    assert again.get(goal_id)["budget"]["tool_calls"] == 4
    assert "the user added 0 h, 1 tool calls, 0 rounds" in again.get(goal_id)["log"][-1]["text"]


def test_the_example_goal_is_a_valid_goal(repo_root):
    import tomllib

    goal = new_goal(tomllib.loads((repo_root / "docs" / "examples" / "goal.toml").read_text(encoding="utf-8")))
    assert [t["id"] for t in goal["tasks"]] == ["quantity", "discount", "lint"]


def test_written_paths_and_scope():
    from aegis_guard.goals import in_scope, overlap, written_paths

    diff = "--- a/src/a.py\n+++ b/src/a.py\n@@\n--- /dev/null\n+++ b/src/new.py\n"
    assert written_paths("code__apply_patch", {"diff": diff}) == ["src/a.py", "src/new.py"]
    assert written_paths("code__apply_patch", {"diff": "nothing"}) is None
    assert written_paths("code__replace_in_file", {"path": "x.py"}) == ["x.py"]
    assert written_paths("code__reset_workspace", {}) is None
    assert written_paths("code__run_check", {"check": "pytest"}) == []
    assert in_scope("./src/a.py", ["src/"]) and in_scope("src\\a.py", ["src"]) and not in_scope("srcx/a.py", ["src"])
    assert overlap(["src/a.py", "docs/"], ["src/"]) == ["src/a.py"] and overlap(["src/"], ["src/a.py"]) == ["src/"]


def test_goal_status_shows_the_failure_checks_that_fired(capsys):
    import aegis
    from aegis_guard import goals

    goal = goals.new_goal({"objective": "o", "tasks": [{"title": "t", "run_check": "ruff"}],
                           "budget": {"hours": 1, "tool_calls": 5, "rounds": 1}})  # fmt: skip
    goals.count_failure(goal, "misalignment", "c", "brief refused")
    aegis.show_goal(goals.summary("g-000000", goal), log=False)
    assert "failure checks fired: specification 0, misalignment 1, verification 0" in capsys.readouterr().out

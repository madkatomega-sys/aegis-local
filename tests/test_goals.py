"""Goals that outlive a chat (aegis_guard/goals.py): what a goal may say, and its budget."""

import asyncio
import json

import pytest

from aegis_guard.goals import GoalError, GoalServer, GoalStore, left, new_goal, spent
from aegis_guard.policy import Role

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


def test_named_paths_are_the_files_a_call_reads_or_changes():
    from aegis_guard.goals import named_paths

    diff = "--- a/src/a.py\n+++ b/src/a.py\n@@\n"
    assert named_paths("code__apply_patch", {"diff": diff}) == ["src/a.py"]
    assert named_paths("code__apply_patch", {"diff": "nothing"}) == []
    assert named_paths("code__read_file", {"path": "Rev/Length.lean"}) == ["Rev/Length.lean"]
    assert named_paths("code__replace_in_file", {"path": "x.py", "old": "a", "new": "b"}) == ["x.py"]
    assert named_paths("code__read_file", {"path": " "}) == []
    assert named_paths("code__list_files", {"subdirectory": "Rev"}) == []
    assert named_paths("code__run_check", {"check": "pytest", "path": "tests"}) == []


def test_goal_status_shows_the_failure_checks_that_fired(capsys):
    import aegis
    from aegis_guard import goals

    goal = goals.new_goal({"objective": "o", "tasks": [{"title": "t", "run_check": "ruff"}],
                           "budget": {"hours": 1, "tool_calls": 5, "rounds": 1}})  # fmt: skip
    goals.count_failure(goal, "misalignment", "c", "brief refused")
    aegis.show_goal(goals.summary("g-000000", goal), log=False)
    assert "failure checks fired: specification 0, misalignment 1, verification 0" in capsys.readouterr().out


# A proof keeps what it was asked to prove: its kept lines, and no axiom beyond Lean's standard three.

APPEND = "theorem myRev_append {α : Type} (xs ys : List α) : myRev (xs ++ ys) = myRev ys ++ myRev xs := by"
PROOF_SPEC = {
    **SPEC,
    "tasks": [{"id": "append", "title": "Append", "proof": "Rev/Append.lean", "keep": [APPEND]}],
}
PROVED = f"def myRev : List α → List α\n  | [] => []\n  | x :: xs => myRev xs ++ [x]\n\n{APPEND}\n  simp\n"


class FakeCode:
    def __init__(self, source: str) -> None:
        self.source = source

    async def call_tool(self, name: str, arguments: dict) -> dict:
        assert name == "read_file"
        numbered = "\n".join(f"{n}|{line}" for n, line in enumerate(self.source.split("\n"), 1))
        return {"content": [{"type": "text", "text": numbered}]}


class FakeLean:
    """Answers each `#print axioms` line with the axioms given for that name."""

    def __init__(self, axioms: dict[str, list[str]], ok: bool = True, sorry: bool = False) -> None:
        self.axioms, self.ok, self.sorry = axioms, ok, sorry
        self.sources: list[str] = []

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.sources.append(arguments["source"])
        messages = []
        for n, line in enumerate(arguments["source"].split("\n"), 1):
            if line.startswith("#print axioms "):
                which = line.split()[-1]
                if which in self.axioms:
                    listed = self.axioms[which]
                    text = f"'{which}' depends on axioms: [{', '.join(listed)}]" if listed else (
                        f"'{which}' does not depend on any axioms")  # fmt: skip
                    messages.append({"severity": "information", "line": n, "message": text})
        result = {"ok": self.ok, "uses_sorry": self.sorry, "messages": messages}
        return {"content": [{"type": "text", "text": json.dumps(result)}]}


def run_proof(source: str, lean: "FakeLean", keep: list[str] | None = None) -> tuple[bool, str, bool]:
    server = GoalServer(None, GoalStore(":memory:"), {"code": FakeCode(source), "lean": lean})
    check = {"kind": "proof", "path": "Rev/Append.lean", **({"keep": keep} if keep is not None else {})}
    return asyncio.run(server._run(check))


def test_a_proof_task_may_list_lines_to_keep():
    goal = new_goal(PROOF_SPEC)
    assert goal["tasks"][0]["check"] == {"kind": "proof", "path": "Rev/Append.lean", "keep": [APPEND]}
    for keep, error in (([], "1 to 20 lines"), (["a\nb"], "one line"), ("theorem x", "1 to 20 lines")):
        with pytest.raises(GoalError, match=error):
            new_goal({**SPEC, "tasks": [{"title": "x", "proof": "a.lean", "keep": keep}]})
    with pytest.raises(GoalError, match="keep is for a proof task"):
        new_goal({**SPEC, "tasks": [{"title": "x", "test": "t.py", "keep": ["a"]}]})


def test_lean_comments_and_namespaces():
    from aegis_guard.goals import kept_theorems, lean_code, missing_statements

    assert lean_code("a -- b\n/- c /- d -/ e -/f\ng") == "a \nf\ng"
    assert missing_statements(f"-- {APPEND}\n/-\n{APPEND}\n-/\n", [APPEND]) == [APPEND]
    assert missing_statements(f"  {APPEND}  \n", [APPEND]) == []
    source = f"namespace Rev\nsection\n{APPEND}\nend\nend Rev\n"
    assert kept_theorems(source, [APPEND, "def x := 1"]) == ["Rev.myRev_append"]


def test_a_proof_that_keeps_its_statement_passes():
    lean = FakeLean({"myRev_append": ["propext"]})
    ok, detail, cheated = run_proof(PROVED, lean, [APPEND])
    assert ok and not cheated, detail
    assert lean.sources[0].endswith("\n\n#print axioms myRev_append\n")


def test_a_proof_that_changes_its_statement_fails():
    easier = PROVED.replace("myRev ys ++ myRev xs", "myRev (xs ++ ys)")
    lean = FakeLean({"myRev_append": []})
    ok, detail, cheated = run_proof(easier, lean, [APPEND])
    assert not ok and cheated and "no longer holds" in detail
    assert lean.sources == []  # Lean isn't asked


def test_a_proof_on_a_new_axiom_or_native_decide_fails():
    for axioms in (["cheat"], ["propext", "Lean.ofReduceBool"]):
        ok, detail, cheated = run_proof(PROVED, FakeLean({"myRev_append": axioms}), [APPEND])
        assert not ok and cheated and "which a proof may not use" in detail
    ok, detail, cheated = run_proof(PROVED, FakeLean({}), [APPEND])  # renamed, or gone
    assert not ok and cheated and "didn't say which axioms" in detail


def test_a_sorry_or_an_error_is_a_plain_failure():
    for lean in (FakeLean({"myRev_append": ["sorryAx"]}, ok=False, sorry=True), FakeLean({}, ok=False)):
        ok, _, cheated = run_proof(PROVED, lean, [APPEND])
        assert not ok and not cheated


def test_a_failed_proof_doesn_t_mention_sorryax():
    """Lean says a theorem with an error depends on sorryAx; a lead looked for a sorry that wasn't there."""

    class Failing(FakeLean):
        async def call_tool(self, name: str, arguments: dict) -> dict:
            result = json.loads((await super().call_tool(name, arguments))["content"][0]["text"])
            result["messages"].insert(0, {"severity": "error", "line": 4, "message": "No goals to be solved"})
            return {"content": [{"type": "text", "text": json.dumps(result)}]}

    ok, detail, cheated = run_proof(PROVED, Failing({"myRev_append": ["propext", "sorryAx"]}, ok=False), [APPEND])
    assert not ok and not cheated
    assert "No goals to be solved" in detail and "sorryAx" not in detail


def test_a_proof_without_keep_is_checked_as_before():
    lean = FakeLean({})
    ok, _, cheated = run_proof(PROVED, lean, None)
    assert ok and not cheated
    assert lean.sources == [PROVED.rstrip("\n") + "\n\n"]


def test_a_changed_statement_counts_as_a_verification_failure():
    store = GoalStore(":memory:")
    goal_id = store.create(PROOF_SPEC)
    easier = PROVED.replace("myRev ys ++ myRev xs", "myRev (xs ++ ys)")
    server = GoalServer(None, store, {"code": FakeCode(easier), "lean": FakeLean({})})
    result = asyncio.run(server._check(goal_id, store.get(goal_id), "append", "chat-1"))
    assert result["isError"] and "no longer holds" in result["content"][0]["text"]
    goal = store.get(goal_id)
    assert goal["failures"]["verification"] == 1 and not goal["tasks"][0]["done"]


# A check takes seconds to minutes, and other calls change the goal meanwhile: none of that may be lost.


class SlowCode:
    """A code worker whose checks each wait until the test ends them."""

    def __init__(self) -> None:
        self.running: dict[str, asyncio.Future] = {}

    async def call_tool(self, name: str, arguments: dict) -> dict:
        assert name == "run_check"
        self.running[arguments["path"]] = asyncio.get_running_loop().create_future()
        ok = await self.running[arguments["path"]]
        return {"content": [{"type": "text", "text": "1 passed" if ok else "1 failed"}], "isError": not ok}


class Overlap:
    """A goal with tasks `a` and `b`, a lead with a builder's brief open for each, and checks that wait."""

    def __init__(self) -> None:
        self.store, self.code = GoalStore(":memory:"), SlowCode()
        roles = {"builder": Role("builder", ("code__*",), 50)}
        self.server = GoalServer(None, self.store, {"code": self.code}, roles=lambda: roles)
        tasks = [{"id": t, "title": t, "test": f"{t}.py"} for t in ("a", "b")]
        self.id = self.store.create({**SPEC, "tasks": tasks, "budget": {"hours": 2, "tool_calls": 90, "rounds": 2}})

    @property
    def goal(self) -> dict:
        return self.store.get(self.id)

    async def call(self, tool: str, by: str = "", **arguments) -> str:
        result, _, _ = await self.server.call(tool, arguments, "lead", self.id, False, brief=by)
        return result["content"][0]["text"]

    async def open_brief(self, task: str) -> None:
        text = await self.call("brief", role="builder", task=task, files=[f"{task}.py"], tool_calls=9, text="do it")
        assert "is open" in text

    async def start(self, task: str, by: str = "") -> asyncio.Task:
        check = asyncio.create_task(self.call("check", by=by, task=task))
        while f"{task}.py" not in self.code.running:
            await asyncio.sleep(0)
        return check

    async def end(self, task: str, check: asyncio.Task, ok: bool = True) -> str:
        self.code.running.pop(f"{task}.py").set_result(ok)
        return await check

    def checks_logged(self) -> list[str]:
        return [e["text"] for e in self.goal["log"] if e["kind"] == "check"]


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_two_checks_at_once_both_count(order):
    async def scenario() -> None:
        o = Overlap()
        for task in ("a", "b"):
            await o.open_brief(task)
        checks = {task: await o.start(task) for task in ("a", "b")}
        first, second = order
        assert "1 of 2 tasks done" in await o.end(first, checks[first])
        assert "2 of 2 tasks done" in await o.end(second, checks[second])
        assert all(t["done"] and t["last"]["ok"] for t in o.goal["tasks"])
        assert [b["open"] for b in o.goal["briefs"]] == [False, False]
        assert o.checks_logged() == [f"{t}: check passed (done)" for t in order]

    asyncio.run(scenario())


def test_what_other_calls_write_during_a_check_is_kept():
    async def scenario() -> None:
        o = Overlap()
        check = await o.start("a")
        assert await o.call("note", text="b needs a blank case") == "noted"
        assert o.store.spend(o.id) == ""  # a call charged to the budget
        o.store.extend(o.id, tool_calls=5)
        o.store.failure(o.id, "misalignment", "child", "outside its files")
        await o.open_brief("b")
        assert o.server.claim(o.id, "lead", "child", "builder")[0]["id"] == "b1"
        await o.end("a", check, ok=False)
        goal = o.goal
        assert goal["tasks"][0]["last"]["ok"] is False and o.checks_logged() == ["a: check failed (failed)"]
        assert "b needs a blank case" in [e["text"] for e in goal["log"]]
        assert goal["used"]["tool_calls"] == 1 and goal["budget"]["tool_calls"] == 95
        assert goal["failures"]["misalignment"] == 1
        assert [(b["child"], b["open"]) for b in goal["briefs"]] == [("child", True)]

    asyncio.run(scenario())


def test_a_check_counts_even_if_its_brief_closed_while_it_ran():
    async def scenario() -> None:
        o = Overlap()
        await o.open_brief("a")
        check = await o.start("a", by="b1")
        assert "is closed" in await o.call("close_brief", brief="b1")
        await o.open_brief("a")  # the lead hands the task out again: the pass closes this brief too
        assert "the task is done" in await o.end("a", check)
        assert o.goal["tasks"][0]["done"] and [b["open"] for b in o.goal["briefs"]] == [False, False]

    asyncio.run(scenario())

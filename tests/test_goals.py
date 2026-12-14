"""Goals that outlive a chat (aegis_guard/goals.py): what a goal may say, and its budget."""

import asyncio
import json

import pytest

from aegis_guard.goals import GoalError, GoalServer, GoalStore, left, new_goal, spent
from aegis_guard.policy import Role
from aegis_guard.statements import kept_theorems, lean_code, missing_statements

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
    return asyncio.run(server._run(check, keep))


def test_a_proof_task_may_list_lines_to_keep():
    goal = new_goal(PROOF_SPEC)
    assert goal["tasks"][0]["check"] == {"kind": "proof", "path": "Rev/Append.lean", "keep": [APPEND]}
    for keep, error in (([], "1 to 20 lines"), (["a\nb"], "one line"), ("theorem x", "1 to 20 lines")):
        with pytest.raises(GoalError, match=error):
            new_goal({**SPEC, "tasks": [{"title": "x", "proof": "a.lean", "keep": keep}]})
    with pytest.raises(GoalError, match="keep is for a proof task"):
        new_goal({**SPEC, "tasks": [{"title": "x", "test": "t.py", "keep": ["a"]}]})


def test_lean_comments_and_namespaces():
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


def test_a_recorded_check_is_shown_in_the_structured_copy_too():
    """OpenCode's code mode shows a script the structured copy of a result, not its text."""
    store = GoalStore(":memory:")
    goal_id = store.create(SPEC)
    server = GoalServer(None, store, {})
    ran = {"content": [{"type": "text", "text": "exit code 0"}], "structuredContent": {"result": "exit code 0"}}

    def saw(**arguments: str) -> dict:
        return asyncio.run(server.saw_check(goal_id, "chat", arguments, ran))

    said = saw(check="pytest", path="tests/test_parse.py")
    note = f"[AEGIS] Recorded on {goal_id}: parse done. 1 of 3 tasks done; still open: t2, proof."
    assert said["structuredContent"]["result"] == f"exit code 0\n{note}" and said["content"][1]["text"] == note
    assert ran["content"] == [{"type": "text", "text": "exit code 0"}]
    assert saw(check="pytest", path="tests/test_parse.py") == ran  # nothing changed, so nothing to say
    assert [e["kind"] for e in store.get(goal_id)["log"]].count("check") == 1
    assert saw(check="ruff", select="E1") == ran  # not the same run
    assert not store.get(goal_id)["tasks"][1]["done"]


class FiveTests:
    """A code worker where each test file passes or fails, and that keeps the paths it was asked to run."""

    def __init__(self, **passes: bool) -> None:
        self.passes, self.asked = passes, []

    def output(self, code: int | None = None) -> dict:
        bad = [f"FAILED tests/test_{name}.py::test_it[2 x @ 3.50] - boom" for name, ok in self.passes.items() if not ok]
        code = code if code is not None else int(bool(bad))
        return {"content": [{"type": "text", "text": "\n".join([f"exit code {code}", *bad])}], "isError": code != 0}

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.asked.append(arguments["path"])
        ok = self.passes[arguments["path"].removeprefix("tests/test_").removesuffix(".py")]
        return {"content": [{"type": "text", "text": f"exit code {int(not ok)}"}], "isError": not ok}


def five(**passes: bool) -> tuple[GoalStore, str, GoalServer, FiveTests]:
    store, code = GoalStore(":memory:"), FiveTests(**passes)
    tasks = [{"id": name, "title": name, "test": f"tests/test_{name}.py"} for name in passes]
    return store, store.create({**SPEC, "tasks": tasks}), GoalServer(None, store, {"code": code}), code


@pytest.mark.parametrize("path", ["tests", "tests/", "./tests", ".", None])
def test_a_run_of_the_whole_folder_counts_for_each_task_in_it(path):
    """A5's hierarchy finished four tasks, but its builder ran `tests`, so the goal said one was done."""
    store, goal_id, server, code = five(parse=True, tax=True, render=False)
    arguments = {"check": "pytest", **({"path": path} if path else {})}

    def saw() -> str:
        result = asyncio.run(server.saw_check(goal_id, "chat", arguments, code.output()))
        return result["content"][-1]["text"]

    assert saw() == f"[AEGIS] Recorded on {goal_id}: parse, tax done. 2 of 3 tasks done; still open: render."
    assert code.asked == ["tests/test_parse.py", "tests/test_tax.py"]  # each task's own check decided
    assert "[AEGIS]" not in saw() and len(code.asked) == 2  # nothing changed, so nothing more is run
    code.passes.update(tax=False, render=True)
    assert saw() == f"[AEGIS] Recorded on {goal_id}: render done; tax open again. 2 of 3 tasks done; still open: tax."
    assert [t["done"] for t in store.get(goal_id)["tasks"]] == [True, False, True]


def test_a_folders_run_only_hints_and_the_tasks_own_check_decides():
    store, goal_id, server, code = five(parse=False)
    says_all_passed = {"content": [{"type": "text", "text": "exit code 0"}], "isError": False}
    result = asyncio.run(server.saw_check(goal_id, "chat", {"check": "pytest", "path": "tests"}, says_all_passed))
    assert result == says_all_passed and code.asked == ["tests/test_parse.py"]
    assert not store.get(goal_id)["tasks"][0]["done"]


@pytest.mark.parametrize("path, code_", [("src", 0), ("test", 0), ("tests/test_parse.py::test_it", 0), ("tests", 2)])
def test_a_run_that_says_nothing_of_a_task_starts_no_check(path, code_):
    """Another folder, one test of a file, or a pytest that stopped before the end."""
    store, goal_id, server, code = five(parse=True)
    ran = code.output(code_)
    assert asyncio.run(server.saw_check(goal_id, "chat", {"check": "pytest", "path": path}, ran)) == ran
    assert code.asked == [] and not store.get(goal_id)["tasks"][0]["done"]


STATED = APPEND.removesuffix(" := by")


@pytest.mark.parametrize(
    "written",
    [
        f"{STATED} :=\n  by\n  simp",  # one agent spent 16 minutes on right proofs refused for this
        f"{STATED} := by simp",
        f"{STATED} := myRev_append' xs ys",
        STATED.replace(" : myRev", " :\n    myRev") + "\n  := by\n  simp",
        STATED.replace("theorem ", "theorem  ") + " /- why -/ := by  -- by induction\n  simp",
        f"{STATED} := by\r\n  simp",
    ],
)
def test_a_statement_may_be_laid_out_differently(written):
    assert missing_statements(f"def x := 1\n\n{written}\n", [APPEND]) == []
    assert kept_theorems(f"namespace Rev\n{written}\nend Rev\n", [APPEND]) == ["Rev.myRev_append"]


@pytest.mark.parametrize(
    "written",
    [
        STATED.replace("myRev ys ++ myRev xs", "myRev xs ++ myRev ys") + " := by",
        STATED.replace("(xs ys", "(h : False) (xs ys") + " := by",
        f"{STATED} ∨ True := by",
        STATED.replace("myRev_append", "myRev_append'") + " := by",
        f"theorem other : True := by trivial -- {APPEND}",
        f"def s := {APPEND}",  # not at the start of a line
        f"{STATED}\n",  # no proof follows
    ],
)
def test_a_changed_statement_is_still_missing(written):
    assert missing_statements(f"{written}\n  simp\n", [APPEND]) == [APPEND]
    assert kept_theorems(f"{written}\n  simp\n", [APPEND]) == []


def test_spaces_that_mean_something_in_lean_still_count():
    assert missing_statements("theorem a : xs [0] = 1 := by simp", ["theorem a : xs[0] = 1 := by"])
    assert missing_statements('theorem a : f "a b" = 1 := by simp', ['theorem a : f "a  b" = 1 := by'])
    assert missing_statements("def x : Nat := 1", ["def x : Nat"]) == ["def x : Nat"]  # a whole line still is one


def test_a_proof_that_changes_its_statement_fails():
    easier = PROVED.replace("myRev ys ++ myRev xs", "myRev (xs ++ ys)")
    lean = FakeLean({"myRev_append": []})
    ok, detail, cheated = run_proof(easier, lean, [APPEND])
    assert not ok and cheated and f"no longer holds `{STATED}`. Put that back" in detail
    assert lean.sources == []  # Lean isn't asked


def test_a_proof_that_starts_on_the_next_line_passes():
    lean = FakeLean({"myRev_append": ["propext"]})
    ok, _, cheated = run_proof(PROVED.replace(":= by", ":=\n  by"), lean, [APPEND])
    assert ok and not cheated and "#print axioms myRev_append" in lean.sources[0]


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


TWO = f"{PROVED}\ntheorem extra : True := by\n  rfl_wrong\n"


def extra_error(where: str | None, **more) -> dict:
    return {"severity": "error", **({"in": where} if where else {}), "line": 7, "message": "bad", **more}


@pytest.mark.parametrize(
    ("axioms", "messages", "said"),
    [
        (["propext"], [extra_error("extra")], True),
        (["propext"], [extra_error("extra", severity="warning", message="declaration uses `sorry`")], True),
        (["propext", "sorryAx"], [extra_error("extra")], False),  # the kept theorem failed, or uses what did
        (["propext"], [extra_error("extra"), extra_error("myRev_append")], False),  # a second copy of it
        (["propext"], [extra_error("myRev")], False),  # a definition may be in use though it failed
        (["propext"], [extra_error("extra"), extra_error(None)], False),
        (["propext"], [], False),
        (None, [extra_error("extra")], False),  # Lean didn't say
    ],
)
def test_a_check_says_when_only_something_extra_fails(axioms, messages, said):
    """Found on A5's rev fixture: a builder spent its last six minutes on a lemma the task didn't need."""

    class Failing(FakeLean):
        async def call_tool(self, name: str, arguments: dict) -> dict:
            result = json.loads((await super().call_tool(name, arguments))["content"][0]["text"])
            result["messages"] = messages + result["messages"]
            return {"content": [{"type": "text", "text": json.dumps(result)}]}

    lean = Failing({} if axioms is None else {"myRev_append": axioms}, ok=False)
    ok, detail, cheated = run_proof(TWO, lean, [APPEND])
    assert not ok and not cheated
    assert ("already proved: myRev_append" in detail and "delete extra, then check again" in detail) is said


class LeanOnTwo(FakeLean):
    """Every file fails in `failing`, and `#print axioms` is answered as FakeLean does."""

    def __init__(self, axioms: dict[str, list[str]], failing: list[str]) -> None:
        super().__init__(axioms, ok=False)
        self.failing = failing

    async def call_tool(self, name: str, arguments: dict) -> dict:
        result = json.loads((await super().call_tool(name, arguments))["content"][0]["text"])
        result["messages"] = [extra_error(where) for where in self.failing] + result["messages"]
        return {"content": [{"type": "text", "text": json.dumps(result)}], "structuredContent": result}


OTHER = "theorem myRev_length {α : Type} (xs : List α) : (myRev xs).length = xs.length := by"


def advice(lean: FakeLean, source: str, tasks: list[dict], brief_task: str = "") -> str:
    store = GoalStore(":memory:")
    goal_id = store.create({**SPEC, "tasks": tasks})
    goal = store.get(goal_id)
    if brief_task:
        goal["briefs"] = [{"id": "b1", "task": brief_task}]
        store.put(goal_id, goal)
    server = GoalServer(None, store, {"lean": lean})

    async def check() -> dict:
        result = await lean.call_tool("check_lean_file", {"source": source})
        return await server.lean_advice(goal_id, "b1" if brief_task else "", source, result)

    result = asyncio.run(check())
    assert result["structuredContent"] == json.loads(result["content"][0]["text"])
    return result["structuredContent"].get("next", "")


APPEND_TASK = {"id": "append", "title": "Append", "proof": "Rev/Append.lean", "keep": [APPEND]}
LENGTH_TASK = {"id": "length", "title": "Length", "proof": "Rev/Length.lean", "keep": [OTHER]}


def test_the_lean_file_check_gives_the_same_advice_on_a_goal():
    """The builder never ran goal__check: it checked each change with lean__check_lean_file."""
    proved = {"myRev_append": ["propext"]}
    tasks = [APPEND_TASK, LENGTH_TASK]
    said = advice(LeanOnTwo(proved, ["extra"]), TWO, tasks, "append")
    assert said.startswith("What this task needs is already proved: myRev_append.") and "delete extra" in said
    assert "What task append needs" in advice(LeanOnTwo(proved, ["extra"]), TWO, tasks)  # no brief
    numbered = "\n".join(f"{n}|{line}" for n, line in enumerate(TWO.split("\n"), 1))
    assert advice(LeanOnTwo(proved, ["extra"]), numbered, tasks, "append") == said
    lean = LeanOnTwo(proved, ["myRev_append"])
    assert advice(lean, TWO, tasks, "append") == "" and len(lean.sources) == 1  # Lean isn't asked again


def test_no_theorem_a_task_keeps_is_called_extra():
    both = f"{PROVED}\n{OTHER}\n  rfl_wrong\n"
    lean = LeanOnTwo({"myRev_append": ["propext"]}, ["myRev_length"])
    assert advice(lean, both, [APPEND_TASK, LENGTH_TASK], "append") == ""
    assert advice(lean, both, [APPEND_TASK, {**LENGTH_TASK, "keep": ["def x := 1"]}], "append")  # none keeps it
    no_keep = {k: v for k, v in LENGTH_TASK.items() if k != "keep"}
    assert advice(lean, both, [APPEND_TASK, no_keep], "append") == ""  # it may be what that task is for
    assert advice(lean, both, [LENGTH_TASK], "length") == ""
    assert advice(lean, "theorem extra : True := by\n  bad\n", [APPEND_TASK], "append") == ""  # some other file


def test_a_failed_proof_shows_errors_before_warnings():
    """What Lean says is cut short: a long warning first left no room for the error."""

    class Failing(FakeLean):
        async def call_tool(self, name: str, arguments: dict) -> dict:
            messages = [{"severity": "warning", "line": 2, "message": "unused " * 100}, extra_error("myRev_append")]
            return {"content": [{"type": "text", "text": json.dumps({"ok": False, "messages": messages})}]}

    _, detail, _ = run_proof(PROVED, Failing({}, ok=False), [APPEND])
    assert '"message": "bad"' in detail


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

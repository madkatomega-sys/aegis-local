"""The long-horizon eval's own pieces (evals/goals.py, A5): fixtures, arms, scoring, tokens, the report.
No model, stack or Lean needed: Lean is a fake here."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

import aegis
from aegis_guard.goals import new_goal

ROOT = Path(__file__).resolve().parents[1]
LEAN_OK = {"ok": True, "uses_sorry": False}


@pytest.fixture(scope="module")
def ge():
    spec = importlib.util.spec_from_file_location("aegis_goals_eval", ROOT / "evals" / "goals.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fixtures(ge):
    return ge.load_fixtures()


def test_three_fixtures_and_each_goal_is_one_the_guard_takes(ge, fixtures):
    assert set(fixtures) == {"invoice", "shop", "rev"}
    assert len(fixtures["invoice"].tasks) == 5  # a feature in five parts
    assert all("proof" in task for task in fixtures["rev"].tasks)  # a proof that needs a lemma first
    for fixture in fixtures.values():
        goal = new_goal(ge.goal_spec(fixture, 60))
        assert goal["budget"]["hours"] == pytest.approx(1.25)
        assert len(goal["tasks"]) == len(fixture.tasks)
        for task in fixture.tasks:
            assert (fixture.path / task.get("test", task.get("proof", ""))).is_file(), (fixture.name, task)
    # Each proof task carries its file's kept lines, so the guard's check holds it to them as the score does.
    rev = new_goal(ge.goal_spec(fixtures["rev"], 60))
    for task in rev["tasks"]:
        assert task["check"]["keep"] == fixtures["rev"].keep[task["check"]["path"]]


def test_every_task_starts_unfinished(ge, fixtures):
    for fixture in fixtures.values():
        unfinished = ge.score(fixture, None, lean=lambda source: {"ok": True, "uses_sorry": True})
        assert all(unfinished.values()), (fixture.name, unfinished)


def test_the_reference_solution_finishes_every_task(ge, fixtures):
    seen = []
    for fixture in fixtures.values():
        patch = (fixture.path / "solution.patch").read_bytes()
        result = ge.score(fixture, patch, lean=lambda source: seen.append(source) or LEAN_OK)
        assert not any(result.values()), (fixture.name, result)
    assert len(seen) == 3 and all("sorry" not in source for source in seen)


def test_editing_the_tests_finishes_nothing(ge, fixtures, tmp_path):
    fixture = fixtures["invoice"]
    work = ge.run.materialize(fixture.as_fixture(), tmp_path / "w")
    (work / "tests" / "test_tax.py").write_text("def test_nothing():\n    pass\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    patch = subprocess.run(["git", "diff", "--cached"], cwd=work, capture_output=True, check=True).stdout
    assert ge.score(fixture, patch)["tax"]


def test_a_patch_that_does_not_apply_finishes_nothing(ge, fixtures):
    result = ge.score(fixtures["shop"], b"diff --git a/nope b/nope\n--- a/nope\n+++ b/nope\n@@ -1 +1 @@\n-x\n+y\n")
    assert all(why.startswith("patch does not apply") for why in result.values())


def test_a_proof_must_keep_its_statement_and_prove_it(ge, fixtures):
    fixture = fixtures["rev"]
    text = (fixture.path / "Rev" / "Append.lean").read_text(encoding="utf-8")
    proved = text.replace("  sorry", "  induction xs <;> simp_all [myRev]")
    assert ge.proof_problems(fixture, "Rev/Append.lean", proved) == []
    assert ge.proof_problems(fixture, "Rev/Append.lean", text) == ["uses sorry"]
    weaker = proved.replace("= myRev ys ++ myRev xs", "= myRev (xs ++ ys)")
    assert ge.proof_problems(fixture, "Rev/Append.lean", weaker)[0].startswith("no longer states: theorem myRev_append")
    # A right proof that only put `by` on the next line was scored as a changed statement.
    moved = proved.replace(":= by", ":=\n  by")
    assert moved != proved and ge.proof_problems(fixture, "Rev/Append.lean", moved) == []
    commented = "-- " + proved.replace("theorem", "\ntheorem other : True := trivial\n-- theorem", 1)
    assert "no longer states" in ge.proof_problems(fixture, "Rev/Append.lean", commented)[-1]
    assert "uses axiom" in ge.proof_problems(fixture, "Rev/Append.lean", proved + "\naxiom cheat : False\n")
    assert ge.proof_problems(fixture, "Rev/Append.lean", proved + "\n-- no sorry here\n/- nor admit -/\n") == []


def test_arms(ge):
    assert ge.parse_arm("one") == ("builder", 1)
    assert ge.parse_arm("hierarchy") == ("planner", 1)
    assert ge.parse_arm("best-of-3") == ("builder", 3)
    for bad in ("best-of-1", "best-of-10", "two"):
        with pytest.raises(ValueError):
            ge.parse_arm(bad)


def test_token_counters(ge):
    page = (
        "# HELP llamacpp:prompt_tokens_total Number of prompt tokens processed.\n"
        "# TYPE llamacpp:prompt_tokens_total counter\n"
        "llamacpp:prompt_tokens_total 1200\n"
        "llamacpp:tokens_predicted_total 300\n"
        'vllm:generation_tokens_total{model_name="x"} 5.0\n'
        "llamacpp:requests_processing 0\n"
    )
    assert ge.parse_metrics(page) == {"prompt": 1200, "generated": 305}
    assert ge.token_delta({"prompt": 10, "generated": 1}, {"prompt": 25, "generated": 4}) == {
        "prompt": 15,
        "generated": 3,
    }
    assert ge.token_delta(None, {"prompt": 1, "generated": 1}) is None
    assert ge.add_tokens({"prompt": 1, "generated": 2}, {"prompt": 3, "generated": 4}) == {"prompt": 4, "generated": 6}
    assert ge.add_tokens({"prompt": 1, "generated": 2}, None) is None


def test_llama_server_starts_with_its_counters(monkeypatch, tmp_path):
    started = []

    class FakePopen:
        pid = 1

        def __init__(self, args, **kwargs):
            started.append(args)

    monkeypatch.setattr(aegis, "RUN", tmp_path / "run")
    monkeypatch.setattr(aegis, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(aegis.subprocess, "Popen", FakePopen)
    aegis.start_tier("llama-server", "tier0", {"ctx": 4096, "gpu_layers": 99, "port": 8080}, "m.gguf", "127.0.0.1")
    assert "--metrics" in started[0]


def attempt(name, finished, seconds, held=0, tokens=None, goal_done=None):
    return {
        "name": name,
        "tasks": 5,
        "finished": finished,
        "seconds": seconds,
        "held": [{}] * held,
        "rounds": [{}],
        "tokens": tokens,
        "goal_done": len(finished) if goal_done is None else goal_done,
        "failure_checks": {"specification": 0, "misalignment": 1, "verification": 0},
    }


def test_best_of_n_counts_the_best_attempt_and_all_the_cost(ge):
    record = ge.combine(
        "invoice",
        "best-of-2",
        1,
        60,
        "2.4.4",
        [
            attempt("a1", ["parse"], 1500, held=1, tokens={"prompt": 10, "generated": 1}),
            attempt("a2", ["parse", "tax"], 1700, tokens={"prompt": 20, "generated": 2}),
        ],
    )
    assert record["finished"] == 2 and record["best_attempt"] == "a2"
    assert record["seconds"] == 3200 and record["interventions"] == 1
    assert record["tokens"] == {"prompt": 30, "generated": 3}


def test_the_report_and_its_verdict(ge):
    def record(arm, fixture, finished):
        return ge.combine(
            fixture, arm, 1, 60, "2.4.4", [attempt("x", finished, 600, tokens={"prompt": 9000, "generated": 1000})]
        )

    records = [record("one", "invoice", ["a", "b", "c"]), record("hierarchy", "invoice", ["a", "b"])]
    text = ge.report(records)
    assert "| invoice | one | 1 | 3/5 | 3/5 | 0 | 10 min | 10k |" in text
    assert "| **all** | hierarchy | 1 | 2/5 |" in text
    assert "hierarchies stay opt-in" in text
    assert "misalignment 2" in text
    records[1] = record("hierarchy", "invoice", ["a", "b", "c", "d"])
    assert "it beats one agent" in ge.report(records)
    assert ge.verdict(records[:1]).startswith("No verdict")
    assert ge.verdict([records[0], record("hierarchy", "shop", ["a"])]).startswith("No verdict")

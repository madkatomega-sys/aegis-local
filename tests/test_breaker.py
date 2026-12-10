import pytest

from aegis_guard.breaker import BreakerConfig, CycleBreaker
from aegis_guard.canonical import call_digest, canonical_json


def run(breaker: CycleBreaker, tool: str, args: dict, ok: bool = True, progress: bool = False):
    decision = breaker.check(tool, args)
    if decision.allowed:
        breaker.record_result(decision.digest, ok, progress=progress)
    return decision


def test_canonical_ignores_key_order_and_whitespace():
    a = {"path": " src/app.py ", "lines": [1, 2.0]}
    b = {"lines": [1, 2], "path": "src/app.py"}
    assert canonical_json(a) == canonical_json(b)
    assert call_digest("code__read_file", a) == call_digest("code__read_file", b)


def test_canonical_distinguishes_bool_from_int():
    assert call_digest("t", {"x": True}) != call_digest("t", {"x": 1})


def test_distinct_successful_calls_are_allowed():
    breaker = CycleBreaker()
    for i in range(10):
        assert run(breaker, "math__simplify", {"expression": f"x+{i}"}).allowed


def test_retrying_an_identical_failed_call_trips():
    breaker = CycleBreaker()
    assert run(breaker, "code__run_check", {"check": "pytest"}, ok=False).allowed
    decision = breaker.check("code__run_check", {"check": "pytest"})
    assert not decision.allowed
    assert decision.rule == "retry"


def test_identical_successful_calls_trip_after_limit():
    breaker = CycleBreaker(BreakerConfig(max_identical_calls=3, oscillation_repeats=99))
    for _ in range(3):
        assert run(breaker, "code__read_file", {"path": "a.py"}).allowed
    decision = breaker.check("code__read_file", {"path": "a.py"})
    assert decision.rule == "repeat"


def test_two_step_oscillation_trips():
    breaker = CycleBreaker()
    assert run(breaker, "code__read_file", {"path": "a.py"}).allowed
    assert run(breaker, "code__read_file", {"path": "b.py"}).allowed
    assert run(breaker, "code__read_file", {"path": "a.py"}).allowed
    decision = breaker.check("code__read_file", {"path": "b.py"})
    assert not decision.allowed
    assert decision.rule == "oscillation"


def test_three_step_oscillation_trips():
    breaker = CycleBreaker(BreakerConfig(max_identical_calls=5))
    calls = [("t", {"n": 1}), ("t", {"n": 2}), ("t", {"n": 3})] * 2
    decisions = [breaker.check(tool, args) for tool, args in calls]
    for d in decisions:
        if d.allowed:
            breaker.record_result(d.digest, True)
    assert all(d.allowed for d in decisions[:-1])
    assert decisions[-1].rule == "oscillation"


def test_near_miss_failing_streak_trips():
    breaker = CycleBreaker(BreakerConfig(near_miss_streak=3, near_miss_similarity=0.9))
    base = "SELECT name, email FROM users WHERE created_at > '2026-01-01' ORDER BY name"
    assert run(breaker, "db__query", {"sql": base + " LIMIT 10"}, ok=False).allowed
    assert run(breaker, "db__query", {"sql": base + " LIMIT 11"}, ok=False).allowed
    decision = breaker.check("db__query", {"sql": base + " LIMIT 12"})
    assert decision.rule == "near_miss"


def test_near_miss_does_not_trip_when_earlier_calls_succeeded():
    breaker = CycleBreaker(BreakerConfig(near_miss_streak=3, near_miss_similarity=0.9))
    base = "SELECT name, email FROM users WHERE created_at > '2026-01-01' ORDER BY name"
    assert run(breaker, "db__query", {"sql": base + " LIMIT 10"}, ok=True).allowed
    assert run(breaker, "db__query", {"sql": base + " LIMIT 11"}, ok=False).allowed
    assert breaker.check("db__query", {"sql": base + " LIMIT 12"}).allowed


def test_consecutive_failures_trip():
    breaker = CycleBreaker(BreakerConfig(max_consecutive_failures=3, near_miss_streak=99))
    for i in range(3):
        assert run(breaker, "code__run_check", {"check": "pytest", "path": f"t{i}.py"}, ok=False).allowed
    assert breaker.check("code__run_check", {"check": "ruff"}).rule == "failures"


def test_budget_counts_blocked_attempts():
    breaker = CycleBreaker(BreakerConfig(max_tool_calls=3))
    breaker.note_attempt()
    breaker.note_attempt()
    assert run(breaker, "t", {"n": 1}).allowed
    assert breaker.check("t", {"n": 2}).rule == "budget"


def test_a_loop_rule_refuses_only_the_matching_call():
    breaker = CycleBreaker()
    run(breaker, "t", {"n": 1}, ok=False)
    refused = breaker.check("t", {"n": 1})
    assert not refused.allowed and refused.rule == "retry" and not refused.stops_chat
    assert breaker.tripped is None
    assert breaker.check("t", {"n": 999}).allowed


def test_refusals_count_as_failures_so_hammering_one_pauses_the_chat():
    breaker = CycleBreaker(BreakerConfig(max_consecutive_failures=3))
    run(breaker, "t", {"n": 1}, ok=False)
    assert breaker.check("t", {"n": 1}).rule == "retry"
    assert breaker.check("t", {"n": 1}).rule == "retry"
    paused = breaker.check("u", {})
    assert paused.rule == "failures" and paused.stops_chat


def test_a_pause_holds_until_the_next_turn():
    breaker = CycleBreaker(BreakerConfig(max_consecutive_failures=2))
    run(breaker, "t", {"n": 1}, ok=False)
    run(breaker, "t", {"n": 2}, ok=False)
    assert breaker.check("u", {}).rule == "failures"
    assert breaker.check("v", {"other": True}).rule == "failures"
    breaker.new_turn()
    assert breaker.check("v", {"other": True}).allowed


def test_a_call_the_user_approved_passes_a_pause_but_not_a_loop_rule():
    breaker = CycleBreaker(BreakerConfig(max_consecutive_failures=2))
    run(breaker, "t", {"n": 1}, ok=False)
    run(breaker, "t", {"n": 2}, ok=False)
    assert breaker.check("reset", {}).stops_chat
    assert breaker.check("reset", {}, approved=True).allowed
    assert breaker.check("t", {"n": 2}, approved=True).rule == "retry"


def test_the_budget_counts_from_the_users_last_message():
    breaker = CycleBreaker(BreakerConfig(max_tool_calls=3))
    for n in range(3):
        run(breaker, "t", {"n": n})
    assert breaker.check("t", {"n": 3}).rule == "budget"
    breaker.new_turn()
    assert breaker.check("t", {"n": 3}).allowed


def test_config_from_policy_file(repo_root):
    import yaml

    raw = yaml.safe_load((repo_root / "config" / "policy.yaml").read_text(encoding="utf-8"))
    config = BreakerConfig.from_policy(raw)
    assert config.max_tool_calls == raw["budgets"]["max_tool_calls_per_session"]
    assert config.near_miss_similarity == raw["breaker"]["near_miss"]["similarity"]


def test_progress_call_lets_a_failed_check_run_again():
    breaker = CycleBreaker()
    assert run(breaker, "code__run_check", {"check": "pytest"}, ok=False).allowed
    assert run(breaker, "code__apply_patch", {"diff": "fix 1"}, progress=True).allowed
    assert run(breaker, "code__run_check", {"check": "pytest"}, ok=False).allowed
    assert run(breaker, "code__apply_patch", {"diff": "fix 2"}, progress=True).allowed
    assert run(breaker, "code__run_check", {"check": "pytest"}).allowed


def test_failed_progress_call_is_not_progress():
    breaker = CycleBreaker()
    run(breaker, "code__run_check", {"check": "pytest"}, ok=False)
    assert run(breaker, "code__apply_patch", {"diff": "bad"}, ok=False, progress=True).allowed
    assert breaker.check("code__run_check", {"check": "pytest"}).rule == "retry"


def test_repeating_a_progress_call_is_not_progress():
    breaker = CycleBreaker()
    run(breaker, "code__apply_patch", {"diff": "same"}, progress=True)
    run(breaker, "code__run_check", {"check": "pytest"}, ok=False)
    assert run(breaker, "code__apply_patch", {"diff": "same"}, progress=True).allowed
    assert breaker.check("code__run_check", {"check": "pytest"}).rule == "retry"


def test_progress_does_not_reset_budget_or_failure_streak():
    breaker = CycleBreaker(BreakerConfig(max_tool_calls=4))
    for i in range(4):
        assert run(breaker, "code__apply_patch", {"diff": str(i)}, progress=True).allowed
    assert breaker.check("code__apply_patch", {"diff": "4"}).rule == "budget"


def test_reset_forgets_progress():
    breaker = CycleBreaker()
    run(breaker, "code__apply_patch", {"diff": "same"}, progress=True)
    breaker.reset()
    run(breaker, "code__run_check", {"check": "pytest"}, ok=False)
    assert run(breaker, "code__apply_patch", {"diff": "same"}, progress=True).allowed
    assert run(breaker, "code__run_check", {"check": "pytest"}).allowed


def test_patches_between_failing_runs_do_not_break_the_failure_streak():
    breaker = CycleBreaker(BreakerConfig(max_consecutive_failures=3))
    for i in range(2):
        assert run(breaker, "code__run_check", {"check": "pytest"}, ok=False).allowed
        assert run(breaker, "code__apply_patch", {"diff": f"attempt {i}"}, progress=True).allowed
    assert run(breaker, "code__run_check", {"check": "pytest"}, ok=False).allowed
    assert breaker.check("code__apply_patch", {"diff": "attempt 2"}).rule == "failures"


# Similarities measured with the writing auditor's embedding model (bge-small-en-v1.5, ONNX) and with
# difflib, between consecutive canonical argument strings of three-call chains. Embedding similarity is
# built and tested (L3), but the guard still uses difflib; whether to switch is decided from the ledger.
# Embeddings need their own threshold: one reworded step scored 0.919, under difflib's 0.92.
EMBEDDING_THRESHOLD = 0.90
CHAINS = {
    "path": (
        [{"path": "src/utils/parse_config.py"}, {"path": "src/utils/config_parser.py"},
         {"path": "src/util/parse_configuration.py"}],
        [(0.981, 0.822), (0.965, 0.759)],
    ),
    "query": (
        [{"query": "how to reset the cache"}, {"query": "clearing the cache, how?"},
         {"query": "steps to empty the cache"}],
        [(0.948, 0.657), (0.919, 0.639)],
    ),
    "different": (
        [{"query": "how to reset the cache"}, {"query": "list of supported file formats"},
         {"query": "who maintains the release notes"}],
        [(0.667, 0.500), (0.721, 0.447)],
    ),
}  # fmt: skip


def chain_breaker(name: str, which: int) -> CycleBreaker:
    """A breaker whose similarity answers from CHAINS: `which` 0 for the embedding model, 1 for difflib."""
    calls, scores = CHAINS[name]
    table = {}
    for (a, b), pair in zip(zip(calls, calls[1:], strict=False), scores, strict=True):
        table[(canonical_json(a), canonical_json(b))] = pair[which]
    config = BreakerConfig(near_miss_streak=3, near_miss_similarity=EMBEDDING_THRESHOLD)
    return CycleBreaker(config, similarity=lambda a, b: table.get((a, b), 0.0))


def run_chain(name: str, which: int):
    breaker = chain_breaker(name, which)
    tool = "code__read_file" if name == "path" else "writing__search"
    decisions = [run(breaker, tool, args, ok=False) for args in CHAINS[name][0]]
    return decisions[-1]


@pytest.mark.parametrize("name", ["path", "query"])
def test_embeddings_catch_a_reworded_loop_that_difflib_misses(name):
    """Three failing calls, each a rewording of the last: a near miss by meaning, not by characters."""
    assert run_chain(name, 0).rule == "near_miss"
    assert run_chain(name, 1).allowed


def test_embeddings_leave_different_requests_alone():
    assert run_chain("different", 0).allowed


def test_a_capped_tool_is_refused_past_its_rounds_whatever_its_arguments():
    breaker = CycleBreaker(BreakerConfig())
    cap = ("code__review_checks", 2)
    for n in range(2):
        assert breaker.check("code__review_checks", {"n": n}, cap=cap).allowed
        breaker.record_result(call_digest("code__review_checks", {"n": n}), ok=True)
    third = breaker.check("code__review_checks", {"n": 9}, cap=cap)
    assert not third.allowed and third.rule == "rounds" and not third.stops_chat
    assert breaker.check("code__read_file", {"path": "a"}).allowed  # only the capped tool is refused
    breaker.new_turn()
    assert breaker.check("code__review_checks", {"n": 9}, cap=cap).allowed

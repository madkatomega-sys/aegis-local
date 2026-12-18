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
    assert config.near_miss_embedding == raw["breaker"]["near_miss"]["embedding_similarity"] == 0.93
    assert BreakerConfig.from_policy({}).near_miss_embedding == 0  # off unless a policy turns it on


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
# difflib, between consecutive canonical argument strings of three-call chains (L3). The guard asks the
# auditor for embedding scores and passes them to `check` (G4); the threshold, 0.93, comes from replaying
# the near-miss rule over the eval ledgers (docs/validation/breaker-similarity-2026-12-17-windows11-rtx4070).
# Embeddings are off unless the policy sets a threshold; the shipped policy does.
EMBEDDING = BreakerConfig(near_miss_embedding=0.93)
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
    # From the ledger: a new file's patch written three times, and none of them applied.
    "patch": (
        [{"diff": "--- /dev/null\n+++ b/shop/dates.py\n@@ -0,0 +1,36 @@"},
         {"diff": "--- /dev/null\n+++ b/shop/dates.py\n@@ -0,0 +1,36 @@\n+def parse_date(text):"},
         {"diff": "--- /dev/null\n+++ b/shop/dates.py\n@@ -0,0 +1,40 @@\n+def parse_date(text):"}],
        [(0.989, 0.901), (0.999, 0.998)],
    ),
    # From the ledger: a replacement retried with spaces, then tabs, all failing to match, at 0.926 once:
    # under the threshold, and so allowed.
    "whitespace": (
        [{"path": "invoice/core.py", "new": "else:\n\t\t\traise ValueError(code)"},
         {"path": "invoice/core.py", "new": "else:\n            raise ValueError(code)"},
         {"path": "invoice/core.py", "new": "else:\n\t\traise ValueError(code)"}],
        [(0.975, 0.872), (0.926, 0.616)],
    ),
    # From the ledger: the third of three edits to one block, at a new line, succeeded. 0.927 is the
    # highest score of any call there that went on to work, so the threshold sits above it.
    "worked": (
        [{"path": "invoice/render.py", "end_line": 86}, {"path": "invoice/render.py", "end_line": 87},
         {"path": "invoice/render.py", "end_line": 101}],
        [(0.989, 0.863), (0.927, 0.476)],
    ),
}  # fmt: skip


def chain_scores(name: str, which: int) -> dict[tuple[str, str], float]:
    """`which` 0: the embedding model's scores; 1: difflib's."""
    calls, scores = CHAINS[name]
    texts = [canonical_json(c) for c in calls]
    return {pair: score[which] for pair, score in zip(zip(texts, texts[1:], strict=False), scores, strict=True)}


def run_chain(name: str, with_embeddings: bool = True):
    """Three failing calls; the last decision. difflib's ratios stand in for difflib, so the test doesn't
    depend on how it scores these short strings."""
    difflib = chain_scores(name, 1)
    breaker = CycleBreaker(EMBEDDING, similarity=lambda a, b: difflib.get((a, b), 0.0))
    tool = "writing__search" if name in ("query", "different") else "code__replace_in_file"
    calls = CHAINS[name][0]
    for args in calls[:-1]:
        assert run(breaker, tool, args, ok=False).allowed
    chain = breaker.near_miss_chain(tool, calls[-1])
    assert chain == [canonical_json(c) for c in calls]
    return breaker.check(tool, calls[-1], embedding=chain_scores(name, 0) if with_embeddings else None)


@pytest.mark.parametrize("name", ["path", "patch"])
def test_embeddings_catch_a_reworded_loop_that_difflib_misses(name):
    """Three failing calls, each a rewording of the last: a near miss by meaning, not by characters."""
    assert run_chain(name).rule == "near_miss"
    assert run_chain(name, with_embeddings=False).allowed


@pytest.mark.parametrize("name", ["different", "worked", "whitespace", "query"])
def test_embeddings_leave_alone_what_scores_under_the_threshold(name):
    """Different requests, and the closest pair from the ledger whose third call worked. A loop that
    scores just under it is left to the failure streak, as is the reworded cache query (0.919): the
    ledger put the threshold at 0.93, not L3's 0.90."""
    assert run_chain(name).allowed


def test_the_guard_asks_for_embeddings_only_on_a_failing_streak_difflib_does_not_decide():
    assert CycleBreaker().near_miss_chain("code__read_file", {"path": "x"}) is None  # off by default
    breaker = CycleBreaker(EMBEDDING)
    other = {"path": "docs/notes.md"}
    assert breaker.near_miss_chain("code__read_file", other) is None  # no streak
    assert run(breaker, "code__read_file", {"path": "src/app/settings_loader1.py"}, ok=False).allowed
    assert breaker.near_miss_chain("code__read_file", other) is None  # one failure is not a streak
    assert run(breaker, "code__read_file", {"path": "src/app/settings_loader2.py"}, ok=False).allowed
    assert breaker.near_miss_chain("code__run_check", {"check": "x"}) is None  # another tool
    assert breaker.near_miss_chain("code__read_file", other) is not None
    near = {"path": "src/app/settings_loader3.py"}
    assert breaker.near_miss_chain("code__read_file", near) is None  # difflib already finds it similar
    off = CycleBreaker(BreakerConfig(near_miss_embedding=0), history=breaker.history)
    assert off.near_miss_chain("code__read_file", other) is None


def test_an_embedding_score_for_other_texts_is_not_used():
    """Scores are matched to the pair they were asked for: a call that changed the chain meanwhile
    falls back to difflib."""
    breaker = CycleBreaker(EMBEDDING)
    for path in ("alpha/one.py", "beta/two.txt"):
        assert run(breaker, "code__read_file", {"path": path}, ok=False).allowed
    stale = {(canonical_json({"path": "x"}), canonical_json({"path": "y"})): 1.0}
    assert breaker.check("code__read_file", {"path": "gamma/three.md"}, embedding=stale).allowed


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

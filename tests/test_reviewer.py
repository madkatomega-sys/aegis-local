"""The reviewer before a pull request (aegis_reviewer.py, review_context.py): everything but the model."""

import json
import subprocess

import pytest
import yaml

import aegis
import aegis_reviewer as rv

ctx = rv.worker_module("review_context")
checks = rv.worker_module("review")

DIFF = (
    "diff --git a/shop.py b/shop.py\n--- a/shop.py\n+++ b/shop.py\n"
    "@@ -10,3 +10,4 @@ def total(lines):\n"
    "     a = 1\n-    b = 2\n+    b = 3\n+    c = 4\n     return a\n"
    "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n"
    "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-z = 3\n"
)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A committed project with a helper, then a working-tree change that adds an unguarded function."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "money.py").write_text(
        'def format_cents(value):\n    """Whole cents as dollars."""\n    return f"${value / 100:.2f}"\n',
        encoding="utf-8",
    )
    (root / "tests" / "test_money.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    (root / "stats.py").write_text("def average(values):\n    return sum(values) / len(values)\n", encoding="utf-8")
    git(root, "add", "-A")
    return root


def finding(**kw):
    base = {"path": "shop.py", "line_start": 11, "line_end": 12, "rule": "missing-failure-path", "severity": "high",
            "evidence": "b = 3", "explanation": "x", "failure_case": "[]"}  # fmt: skip
    return {**base, **kw}


# -- what the reviewer reads -------------------------------------------------------------------------


def test_the_diff_is_numbered_with_new_file_lines():
    text = ctx.numbered(DIFF)
    assert "=== shop.py" in text and "   11 +     b = 3" in text and "   12 +     c = 4" in text
    assert "      -     b = 2" in text and "   13       return a" in text
    assert "=== (deleted)" in text


def test_findings_may_only_point_at_hunks_of_files_that_remain():
    assert ctx.anchors(DIFF) == {"shop.py": [(10, 13)], "new.py": [(1, 2)]}


def test_the_bundle_holds_the_changed_files_and_an_index_of_existing_code(repo):
    diff = subprocess.run(["git", "-C", str(repo), "diff", "HEAD"], capture_output=True, text=True).stdout
    (repo / "REVIEW.md").write_text("Money is always in whole cents.\n", encoding="utf-8")
    bundle = ctx.bundle(repo, diff)
    assert list(bundle["files"]) == ["stats.py"]
    assert "money.py:1 def format_cents(value): Whole cents as dollars." in bundle["symbols"]
    assert not any("test_money" in s for s in bundle["symbols"])  # tests aren't helpers
    assert bundle["review_md"].startswith("Money") and bundle["anchors"] == {"stats.py": [[1, 2]]}
    json.dumps(bundle)  # it crosses the container boundary as JSON


# -- confirming a claim --------------------------------------------------------------------------------

CLAIM = (
    "import pytest\nfrom stats import average\n\n"
    "def test_empty():\n    with pytest.raises(ZeroDivisionError):\n        average([])\n"
)


def test_a_claim_is_confirmed_only_if_its_test_passes_after_and_fails_before(repo):
    vacuous = "def test_nothing():\n    assert True\n"
    broken = "from stats import nothing_here\n\ndef test_x():\n    pass\n"
    wrong = "from stats import average\n\ndef test_x():\n    assert average([]) == 0\n"
    results = ctx.confirm(repo, "HEAD", [{"id": n, "test": t} for n, t in enumerate([CLAIM, vacuous, broken, wrong])])
    assert [r["verdict"] for r in results] == ["confirmed", "also before the change", "unconfirmed", "unconfirmed"]
    assert results[0]["after"] == "passed" and results[0]["before"] == "error"  # stats.py isn't in the base
    assert results[2]["after"] == "error" and results[3]["after"] == "failed"
    assert not (repo / ctx.TEST_FILE).exists()  # run on copies, never in the repository


def test_a_skipped_test_confirms_nothing(repo):
    skip = "import pytest\n\ndef test_x():\n    pytest.skip('no')\n"
    (result,) = ctx.confirm(repo, "HEAD", [{"id": 0, "test": skip}])
    assert result["after"] == "error" and result["verdict"] == "unconfirmed"


# -- sifting the model's answer ------------------------------------------------------------------------


def test_findings_off_the_diff_or_under_a_rule_that_is_off_are_dropped():
    bundle = {"anchors": ctx.anchors(DIFF), "review_md": ""}
    raw = {"findings": [
        finding(),
        finding(path="b/new.py", line_start=2, line_end=1),
        finding(line_start=40, line_end=41),
        finding(path="other.py"),
        finding(rule="needless-abstraction"),
        finding(rule="house-rule"),
        finding(),
    ]}  # fmt: skip
    kept, dropped = rv.sift(raw, bundle, ["missing-failure-path"])
    assert [(f.path, f.line_start, f.line_end) for f in kept] == [("shop.py", 11, 12), ("new.py", 1, 2)]
    assert [why for _, why in dropped] == [
        "lines 40-41 aren't in the diff",
        "other.py isn't in the diff",
        "rule needless-abstraction is off",
        "rule house-rule is off",  # no REVIEW.md, so no house rules
        "a repeat",
    ]


def test_rules_come_from_config_and_the_repository_can_change_them(tmp_path):
    rules = rv.load_rules()
    assert set(rules) == set(checks.MODEL_RULES)
    assert all(r.text for r in rules.values())
    settings = checks.parse_settings('disable = ["weakened-test"]\nenable = ["needless-abstraction"]\n')
    rules["needless-abstraction"].on = False
    active = rv.active_rules(rules, settings.enable, settings.disable)
    assert "weakened-test" not in active and "needless-abstraction" in active
    with pytest.raises(ValueError, match="unknown rules"):
        checks.parse_settings('enable = ["style"]\n')
    with pytest.raises(ValueError, match="aegis-review.toml"):
        checks.parse_settings("disable = [\n")


def test_the_prompt_holds_the_active_rules_and_the_house_rules():
    rules = rv.load_rules()
    prompt = rv.system_prompt(rules, ["weakened-test"], "Never log a card number.")
    assert "- weakened-test:" in prompt and "- duplicated-logic:" not in prompt
    assert "house-rule" in prompt and "Never log a card number." in prompt
    assert "house-rule" not in rv.system_prompt(rules, ["weakened-test"], "")


def test_the_schema_is_bounded_and_names_every_rule(repo_root):
    router = yaml.safe_load((repo_root / "config" / "router.yaml").read_text(encoding="utf-8"))
    schema = router["schemas"]["review"]
    item = schema["properties"]["findings"]["items"]
    assert set(item["properties"]["rule"]["enum"]) == set(checks.MODEL_RULES) | {"house-rule"}
    chars = schema["properties"]["notes"]["maxLength"] + schema["properties"]["findings"]["maxItems"] * sum(
        p.get("maxLength", 20) for p in item["properties"].values()
    )
    assert chars < router["tiers"]["tier1"]["max_output_tokens"]  # every token is at least a character
    for alias in ("aegis-reviewer", "aegis-reviewer-fast", "aegis-review-test"):
        assert router["aliases"][alias]["tools"] == "forbidden" and router["aliases"][alias]["reasoning"] is False
    assert router["aliases"]["aegis-reviewer-fast"]["escalate"] is False


def test_the_reviewer_agent_reads_only_and_knows_the_rules(repo_root):
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    agent = config["agent"]["reviewer"]
    assert agent["mode"] == "subagent"
    assert {k for k, v in agent["tools"].items() if v} == {
        "aegis_code__read_file", "aegis_code__list_files", "aegis_code__diff", "aegis_code__review_checks",
        "aegis_goal__*",
    }  # fmt: skip
    prompt = (repo_root / "config" / "agents" / "reviewer.md").read_text(encoding="utf-8")
    assert all(f"**{rule}:**" in prompt for rule in checks.MODEL_RULES)


# -- the command ---------------------------------------------------------------------------------------


@pytest.fixture
def no_model(monkeypatch):
    """The router and the sandbox, stood in for: the reviewer's answer and the tests' outcomes."""
    calls = {"tests": [], "answer": {"notes": "", "findings": []}}

    def chat(model, system, user, router=rv.ROUTER, timeout=0):
        if model == rv.TEST_WRITER:
            return {"possible": True, "test": CLAIM}
        calls["user"] = user
        return calls["answer"]

    def confirm(runtime, env, tests, repo, base):
        calls["tests"].append((tests, repo, base))
        return [{"id": t["id"], "after": "passed", "before": "error", "verdict": "confirmed"} for t in tests]

    monkeypatch.setattr(rv, "chat", chat)
    monkeypatch.setattr(aegis, "confirm_in_sandbox", confirm)
    monkeypatch.setattr(aegis, "detect_runtime", lambda cfg: "docker")
    return calls


def test_review_runs_the_model_after_the_checks_and_fails_on_a_confirmed_claim(repo, no_model, capsys):
    no_model["answer"] = {"notes": "adds average", "findings": [
        finding(path="stats.py", line_start=2, line_end=2, failure_case="average([])"),
        finding(path="stats.py", line_start=1, line_end=1, rule="needless-abstraction", failure_case=""),
    ]}  # fmt: skip
    assert aegis.main(["review", "--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "review checks: nothing found" in out
    assert "missing-failure-path at stats.py:2 [confirmed]" in out
    assert "needless-abstraction at stats.py:1:" in out
    assert "money.py:1 def format_cents" in no_model["user"]  # the reviewer saw the existing helper
    ((tests, mounted, base),) = no_model["tests"]
    assert mounted == repo and base == "HEAD" and len(tests) == 1


def test_an_unconfirmed_finding_is_for_judging_and_doesnt_fail_the_review(repo, no_model, capsys):
    no_model["answer"] = {"notes": "", "findings": [finding(path="stats.py", line_start=1, line_end=2)]}
    assert aegis.main(["review", "--repo", str(repo), "--no-tests", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["checks"] == [] and out["reviewer"]["findings"][0]["verdict"] == ""
    assert no_model["tests"] == []


def test_the_model_waits_for_the_blocking_checks(repo, no_model, capsys):
    (repo / "tests" / "test_money.py").write_text("import pytest\n\n@pytest.mark.skip\ndef test_x():\n    pass\n")
    assert aegis.main(["review", "--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "skipped-test" in out and "reviewer: skipped until the blocking checks pass" in out
    assert "user" not in no_model
    assert aegis.main(["review", "--repo", str(repo), "--checks-only"]) == 1
    assert "reviewer: skipped (--checks-only)" in capsys.readouterr().out


def test_a_reviewer_that_isnt_running_is_reported_not_fatal(repo, monkeypatch, capsys):
    def down(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(rv, "chat", down)
    assert aegis.main(["review", "--repo", str(repo)]) == 0
    assert "reviewer: the reviewer didn't answer (connection refused)" in capsys.readouterr().out


def test_the_index_leaves_out_what_the_change_adds(repo):
    (repo / "money.py").write_text(
        (repo / "money.py").read_text(encoding="utf-8") + "\n\ndef to_cents(d):\n    return int(d * 100)\n",
        encoding="utf-8",
    )
    diff = subprocess.run(["git", "-C", str(repo), "diff", "HEAD"], capture_output=True, text=True).stdout
    assert ctx.added_lines(diff)["money.py"] == {4, 5, 6, 7}
    index = ctx.bundle(repo, diff)["symbols"]
    assert any("format_cents" in s for s in index)  # already there
    assert not any("to_cents" in s or "average" in s for s in index)  # added by the change


def test_a_duplicate_must_name_existing_code_and_a_missing_path_its_input():
    symbols = ["money.py:12 def format_cents(value): Format.", "orders.py:3 def Cart.total(self)"]
    bundle = {"anchors": ctx.anchors(DIFF), "review_md": "", "symbols": symbols}
    raw = {"findings": [
        finding(rule="duplicated-logic", explanation="Use format_cents instead."),
        finding(rule="duplicated-logic", line_start=12, explanation="Cart.total does this already."),
        finding(rule="duplicated-logic", line_start=13, explanation="Looks like other code."),
        finding(rule="missing-failure-path", line_start=10, failure_case="[]"),
        finding(rule="missing-failure-path", line_start=13, failure_case=" "),
    ]}  # fmt: skip
    kept, dropped = rv.sift(raw, bundle, ["duplicated-logic", "missing-failure-path"])
    assert [f.line_start for f in kept] == [11, 12, 10]
    assert [why for _, why in dropped] == ["it names no function that was already there", "it gives no failing input"]


def test_a_test_that_forgot_to_import_pytest_still_runs(repo):
    forgot = CLAIM.removeprefix("import pytest\n")
    (result,) = ctx.confirm(repo, "HEAD", [{"id": 0, "test": forgot}])
    assert result["verdict"] == "confirmed"


# -- the review loop (R6) ----------------------------------------------------------------------------


def test_a_change_gets_its_rounds_then_goes_to_a_person(repo, no_model, capsys):
    assert rv.max_rounds() == 3  # the default in config/review.toml
    for n in (1, 2):
        assert aegis.main(["review", "--repo", str(repo), "--max-rounds", "2"]) == 0
        assert f"review round {n} of 2" in capsys.readouterr().out
    no_model.pop("user")
    assert aegis.main(["review", "--repo", str(repo), "--max-rounds", "2"]) == 3
    out = capsys.readouterr().out
    assert "round 3 is past the limit of 2: hand this change and its open findings to a person" in out
    assert "review checks: nothing found" in out  # the checks still run; the model doesn't
    assert "user" not in no_model
    assert aegis.main(["review", "--repo", str(repo), "--max-rounds", "2", "--new-loop"]) == 0
    assert "review round 1 of 2" in capsys.readouterr().out


def test_checks_only_and_an_empty_change_are_not_rounds(repo, no_model, capsys):
    aegis.main(["review", "--repo", str(repo), "--checks-only"])
    git(repo, "commit", "-q", "-m", "stats")
    aegis.main(["review", "--repo", str(repo)])
    assert "round" not in capsys.readouterr().out
    assert not aegis.REVIEW_LOOPS.exists()


def test_rounds_are_counted_per_branch(repo, no_model, capsys):
    aegis.main(["review", "--repo", str(repo), "--max-rounds", "1"])
    git(repo, "checkout", "-q", "-b", "other")
    assert aegis.main(["review", "--repo", str(repo), "--max-rounds", "1"]) == 0
    assert "review round 1 of 1" in capsys.readouterr().out.splitlines()[-1]


def test_low_findings_are_follow_ups_kept_for_later_not_failures(repo, no_model, capsys, loop_state):
    no_model["answer"] = {"notes": "", "findings": [
        finding(path="stats.py", line_start=1, line_end=1, rule="needless-abstraction", severity="low",
                evidence="def average(values):", explanation="could live in money.py", failure_case=""),
        finding(path="stats.py", line_start=2, line_end=2, rule="shortcut-error-handling", severity="medium",
                failure_case=""),
    ]}  # fmt: skip
    for _ in range(2):
        assert aegis.main(["review", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "follow-ups, for later and not this change (1):" in out
    assert "[medium] shortcut-error-handling at stats.py:2" in out.split("follow-ups")[0]
    checklist = (loop_state / "followups.md").read_text(encoding="utf-8")
    assert checklist.count("- [ ] `stats.py:1` needless-abstraction: could live in money.py") == 1  # not twice
    assert f"## {repo.as_posix()} (main)" in checklist
    json_run = aegis.main(["review", "--repo", str(repo), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert json_run == 0 and out["round"] == 3 and out["max_rounds"] == 3
    assert [f["severity"] for f in out["reviewer"]["followups"]] == ["low"]


def test_a_confirmed_low_finding_stays_a_finding():
    review = rv.Review(model="m", findings=[
        rv.ModelFinding(**finding(severity="low"), verdict="confirmed"),
        rv.ModelFinding(**finding(severity="low", evidence="c = 4")),
    ])  # fmt: skip
    rv.set_aside(review)
    assert [f.verdict for f in review.findings] == ["confirmed"]
    assert [f.evidence for f in review.followups] == ["c = 4"]


def test_a_bad_round_limit_is_refused(tmp_path):
    for bad in ("max_rounds = -1", 'max_rounds = "3"', "max_rounds = true"):
        (tmp_path / "review.toml").write_text(bad + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="max_rounds"):
            rv.max_rounds(tmp_path / "review.toml")

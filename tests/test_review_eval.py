"""The review eval (evals/review.py): its cases, its scoring and its report. No model."""

import importlib.util
import subprocess
import sys

import pytest

import aegis_reviewer as rv


@pytest.fixture(scope="module")
def ev():
    path = rv.ROOT / "evals" / "review.py"
    spec = importlib.util.spec_from_file_location("review_eval_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_every_case_builds_with_its_defects_located_and_its_tests_passing(ev, tmp_path):
    """Seeded defects are review findings, not failing tests: every case's own tests pass."""
    cases = ev.load_cases()
    seeded = [c for c in cases if c.seeded]
    assert len(seeded) >= 14 and len(cases) - len(seeded) >= 10
    assert {e.rule for c in seeded for e in c.expects if not e.optional} == set(rv.load_rules())
    for case in cases:
        root, diff = ev.build(case, tmp_path)
        assert diff.strip(), case.name
        assert all(e.lines for e in case.expects), case.name
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=root,
                              capture_output=True, text=True)  # fmt: skip
        if case.name != "fix-pace" or "pint" in sys.modules or importlib.util.find_spec("pint"):
            assert done.returncode == 0, (case.name, done.stdout[-500:])


def test_a_finding_is_correct_under_its_defects_rule_and_useful_under_any(ev):
    expects = [ev.Expect("missing-failure-path", "reports.py", ["x"], lines=[(6, 6)]),
               ev.Expect("*", "reports.py", ["y"], optional=True, lines=[(20, 20)])]  # fmt: skip

    def f(rule, start, end=None, path="reports.py"):
        return {"rule": rule, "path": path, "line_start": start, "line_end": end or start}

    findings = [
        f("missing-failure-path", 8),
        f("weakened-test", 5),
        f("missing-failure-path", 9),
        f("needless-abstraction", 20),
        f("missing-failure-path", 6, path="other.py"),
    ]
    scored = ev.score(findings, expects)
    assert [(m["correct"], m["useful"]) for m in scored["findings"]] == [
        (True, True),  # within two lines
        (False, True),  # on the defect, under another rule
        (False, False),  # three lines off
        (True, True),  # an optional spot any rule may flag
        (False, False),  # another file
    ]
    assert scored["seeded"] == [{"rule": "missing-failure-path", "path": "reports.py", "found": True}]


def test_the_report_gives_precision_recall_and_usefulness_per_rule(ev):
    def record(model, findings, seeded, error=""):
        return {"model": model, "case": "c", "run": 0, "seconds": 3.0, "error": error, "dropped": ["x"],
                "findings": findings, "seeded": seeded}  # fmt: skip

    good = {"rule": "duplicated-logic", "correct": True, "useful": True}
    noise = {"rule": "needless-abstraction", "correct": False, "useful": False}
    records = [
        record("m", [good], [{"rule": "duplicated-logic", "found": True}]),
        record("m", [noise, noise], []),  # a clean case
        record("m", [], [{"rule": "duplicated-logic", "found": False}]),
        record("m", [], [], error="no answer"),
    ]
    summary = ev.summarize(records, 0.5)["m"]
    assert summary["errors"] == 1 and summary["clean_noise"] == 2 and summary["usefulness"] == pytest.approx(1 / 3)
    dup, needless = summary["rules"]["duplicated-logic"], summary["rules"]["needless-abstraction"]
    assert (dup["precision"], dup["recall"], dup["below_floor"]) == (1.0, 0.5, False)
    assert (needless["precision"], needless["recall"], needless["below_floor"]) == (0.0, None, True)
    text = ev.render({"m": summary}, 0.5)
    assert "| needless-abstraction | 2 | 0 | 0% | 0 | 0 | n/a | below 50% |" in text


def test_a_run_reviews_each_case_through_the_same_path_as_the_command(ev, monkeypatch, tmp_path, capsys):
    seen = []

    def chat(model, system, user, router=rv.ROUTER, timeout=0):
        seen.append((model, system))
        return {"notes": "", "findings": [{"path": "reports.py", "line_start": 6, "line_end": 6,
                                           "rule": "missing-failure-path", "severity": "high", "evidence": "",
                                           "explanation": "", "failure_case": "[]"}]}  # fmt: skip

    monkeypatch.setattr(rv, "chat", chat)
    out = tmp_path / "out"
    assert (
        ev.main(["run", "--cases", "missing-empty,clean-docs", "--models", "a,b", "--runs", "1", "--out", str(out)])
        == 0
    )
    records = ev.read_records(out)
    assert {(r["case"], r["model"]) for r in records} == {(c, m) for c in ("missing-empty", "clean-docs") for m in "ab"}
    empty = next(r for r in records if r["case"] == "missing-empty")
    assert empty["findings"][0]["correct"] and empty["seeded"][0]["found"]
    clean = next(r for r in records if r["case"] == "clean-docs")
    assert clean["findings"] == [] and clean["dropped"] == ["reports.py isn't in the diff"]
    assert all("- weakened-test:" in system for _, system in seen)  # every rule is measured, on or off
    assert (out / "report.md").is_file()
    # Resuming skips what's done.
    seen.clear()
    ev.main(["run", "--cases", "missing-empty,clean-docs", "--models", "a,b", "--runs", "1", "--out", str(out)])
    assert seen == []


def test_rules_on_by_default_met_the_floor_when_measured():
    """config/review.toml records each rule's measured precision; a rule below the floor is off."""
    import re
    import tomllib

    config = tomllib.loads(rv.RULES_FILE.read_text(encoding="utf-8"))
    for name, rule in config["rules"].items():
        precision = int(re.match(r"(\d+)% precision", rule["measured"]).group(1)) / 100
        assert rule["on"] == (precision >= config["precision_floor"]), name

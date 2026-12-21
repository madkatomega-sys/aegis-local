"""docs/validation/release_check.py: what it takes out of transcripts, and when it stops and restores."""

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def rc(monkeypatch):
    spec = importlib.util.spec_from_file_location("release_check", ROOT / "docs" / "validation" / "release_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    return module


def args(tmp_path: Path, **more) -> argparse.Namespace:
    values = {"out": str(tmp_path / "out"), "evidence": None, "skip": [], **more}
    (tmp_path / "out").mkdir(exist_ok=True)
    return argparse.Namespace(**values)


# -- what goes into the evidence -------------------------------------------------------------------


def test_every_form_of_a_local_path_is_replaced(rc):
    scrub, leaks = rc.scrubber(
        Path(r"C:\Users\pat\Temp\run"),
        home=Path(r"C:\Users\pat"),
        repo=Path(r"C:\Users\pat\src\aegis-local"),
        user="pat",
        lan="192.168.1.20",
    )
    text = "\n".join(
        [
            r"C:\Users\pat\Temp\run\E5.txt",
            "C:/Users/pat/src/aegis-local/.venv/python.exe",
            "/c/Users/pat/models/x.gguf",
            r'{"path": "C:\\Users\\pat\\Temp\\run\\sample"}',
            "drwxr-xr-x 1 pat 197121 0 Dec  2 .",
            "listening on 192.168.1.20:4097",
            "sign in as pat",
        ]
    )
    clean = scrub(text)
    assert clean.splitlines() == [
        r"<work>\E5.txt",
        "<repo>/.venv/python.exe",
        "<home>/models/x.gguf",
        r'{"path": "<work>\\sample"}',
        "drwxr-xr-x 1 <user> <group> 0 Dec  2 .",
        "listening on <LAN address>:4097",
        "sign in as <user>",
    ]
    assert leaks(clean) == []
    assert leaks("C:/Users/pat/elsewhere") == ["C:/Users/pat", "the user name"]


def test_the_user_name_inside_a_longer_word_is_left_alone(rc):
    scrub, leaks = rc.scrubber(Path("/work/w"), home=Path("/home/pat"), repo=Path("/srv/r"), user="pat", lan="")
    assert scrub("a pattern of path") == "a pattern of path"
    assert leaks("a pattern") == []


def test_repetition_counts_repeated_and_copied_runs(rc):
    words = list("abcdefgh" * 2)
    repeated, copied, seen = rc.repetition(words, set())
    assert repeated == pytest.approx(1 - 8 / 9)
    assert copied == 0
    _, copied, _ = rc.repetition(words[:8], seen)
    assert copied == 1


# -- when the run stops, and what it puts back -------------------------------------------------------


def test_a_failed_precondition_leaves_the_maintainers_stack_alone(rc, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(rc, "git", lambda *a: " M aegis.py")
    monkeypatch.setattr(rc.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    assert rc.run_all(rc.Check(args(tmp_path)), steps=[]) == 2
    assert calls == []  # nothing stopped, started, or removed
    assert "uncommitted changes" in (tmp_path / "out" / "progress.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize(("printed", "refused"), [("1.19.5", True), ("", True), ("opencode v2.4.4", False)])
def test_the_run_needs_opencode_2(rc, monkeypatch, tmp_path, printed, refused):
    monkeypatch.setattr(rc, "git", lambda *a: "")
    monkeypatch.setattr(rc.subprocess, "run", lambda cmd, **kw: rc.subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setattr(rc.aegis, "read_env_file", lambda path: {"AEGIS_ADMIN_TOKEN": "x"})
    monkeypatch.setattr(rc.aegis, "opencode_version", lambda binary: printed)
    check = rc.Check(args(tmp_path, opencode="opencode", sample_repo=str(tmp_path / "none"), models_from=None))
    with pytest.raises(rc.SetupFailed, match="2.x" if refused else "Git repository"):
        rc.preflight(check)


def test_the_runs_folder_must_be_inside_the_repository(rc, monkeypatch, tmp_path):
    # Outside it OpenCode doesn't load .opencode/plugins, so calls carry no chat tag.
    monkeypatch.setattr(rc, "git", lambda *a: "")
    monkeypatch.setattr(rc.subprocess, "run", lambda cmd, **kw: rc.subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setattr(rc.aegis, "read_env_file", lambda path: {"AEGIS_ADMIN_TOKEN": "x"})
    monkeypatch.setattr(rc.aegis, "opencode_version", lambda binary: "opencode v2.4.4")
    monkeypatch.setattr(rc, "project_volumes", lambda project: ["left-over"])
    (tmp_path / "sample" / ".git").mkdir(parents=True)
    more = {"opencode": "opencode", "sample_repo": str(tmp_path / "sample"), "models_from": None}
    with pytest.raises(rc.SetupFailed, match="inside the repository"):
        rc.preflight(rc.Check(args(tmp_path, **more)))
    inside = rc.Check(args(tmp_path, **more))
    inside.args.out = str(rc.ROOT / ".aegis" / "release-check" / "test")
    with pytest.raises(rc.SetupFailed, match="earlier run"):  # past the check, to the next one
        rc.preflight(inside)


def test_a_failed_setup_step_stops_the_run_and_restores_the_stack(rc, monkeypatch, tmp_path):
    ran, restored = [], []
    monkeypatch.setattr(rc, "preflight", lambda check: None)
    monkeypatch.setattr(rc, "stop_stack", lambda check: setattr(check, "stopped_stack", True))
    monkeypatch.setattr(rc, "restore_stack", lambda check: restored.append(check.stopped_stack))

    def broken(check):
        ran.append("E2")
        raise rc.SetupFailed("the images didn't build")

    steps = [("E2 images", broken), ("E3 smoke", lambda check: ran.append("E3"))]
    assert rc.run_all(rc.Check(args(tmp_path)), steps=steps) == 2
    assert ran == ["E2"] and restored == [True]


def test_a_failed_check_is_recorded_and_the_run_goes_on(rc, monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(rc, "preflight", lambda check: None)
    monkeypatch.setattr(rc, "stop_stack", lambda check: None)
    monkeypatch.setattr(rc, "restore_stack", lambda check: None)
    steps = [
        ("E1 tests", lambda check: check.expect("E1", 1, "pytest")),
        ("E2 images", lambda check: ran.append("E2")),
        ("E9 models", lambda check: ran.append("E9")),
    ]
    check = rc.Check(args(tmp_path, skip=["E9"]))
    assert rc.run_all(check, steps=steps) == 1
    assert ran == ["E2"] and check.failures == ["E1: pytest"]


def test_everything_passing_exits_zero(rc, monkeypatch, tmp_path):
    monkeypatch.setattr(rc, "preflight", lambda check: None)
    monkeypatch.setattr(rc, "stop_stack", lambda check: None)
    monkeypatch.setattr(rc, "restore_stack", lambda check: None)
    assert rc.run_all(rc.Check(args(tmp_path)), steps=[("E1 tests", lambda check: None)]) == 0


def test_restoring_does_nothing_when_the_stack_was_never_stopped(rc, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(rc.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    rc.restore_stack(rc.Check(args(tmp_path)))
    assert calls == []


def test_a_setup_command_that_fails_stops_the_run(rc, tmp_path):
    transcript = rc.Transcript(tmp_path / "t.txt", "t")
    code, _ = transcript.run([rc.PY, "-c", "raise SystemExit(3)"])
    assert code == 3
    with pytest.raises(rc.SetupFailed):
        transcript.run([rc.PY, "-c", "raise SystemExit(3)"], setup=True)
    assert "[exit 3," in (tmp_path / "t.txt").read_text(encoding="utf-8")


def test_a_token_on_a_command_line_stays_out_of_the_transcript(rc, tmp_path):
    transcript = rc.Transcript(tmp_path / "t.txt", "t")
    transcript.run([rc.PY, "-c", "pass", "secret-token"], shown="python -c pass <token>")
    assert "secret-token" not in (tmp_path / "t.txt").read_text(encoding="utf-8")


def test_e13_needs_a_vllm_profile_and_its_model(rc, tmp_path):
    check = rc.Check(args(tmp_path, vllm_profile=None, vllm_model=None, profile="nvidia-12gb"))
    rc.e13_vllm(check)
    assert check.failures == ["E13: pass --vllm-profile and --vllm-model, or --skip E13"]


def test_e13_runs_the_vllm_checks_then_goes_back_to_the_release_profile(rc, monkeypatch, tmp_path):
    ran = []

    def fake_run(self, cmd, *, env=None, shown=None, setup=False, timeout=None):
        ran.append((cmd[1:], (env or {}).get("AEGIS_TIER1_MODEL")))
        return 0, ""

    monkeypatch.setattr(rc.Transcript, "run", fake_run)
    check = rc.Check(args(tmp_path, vllm_profile="nvidia-12gb-vllm", vllm_model="M:/st", profile="nvidia-12gb"))
    rc.e13_vllm(check)
    assert ran == [
        (["aegis.py", "up", "--profile", "nvidia-12gb-vllm", "--no-build"], "M:/st"),
        (["docs/validation/vllm_check.py"], "M:/st"),
        (["aegis.py", "up", "--profile", "nvidia-12gb", "--no-build"], None),
    ]
    assert check.failures == []


def test_the_lean_probe_runs_under_the_workers_memory_limit(rc, monkeypatch):
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    for name in ("lean-worker", "lean-prepare", "mcp-guard-proxy"):
        assert rc.service_mem_limit(name) == compose["services"][name]["mem_limit"]
    with pytest.raises(SystemExit):
        rc.service_mem_limit("no-such-service")
    ran = []

    class Transcript:
        def run(self, argv):
            ran.append(argv)
            return 1, ""

    class Check:
        def transcript(self, *_):
            return Transcript()

        def expect(self, *_):
            pass

    monkeypatch.setattr(rc.subprocess, "run", lambda *a, **k: argparse.Namespace(returncode=1))
    rc.e12_lean(Check())
    argv = ran[0]
    assert argv[argv.index("--memory") + 1] == compose["services"]["lean-worker"]["mem_limit"]


def run_e11(rc, monkeypatch, outputs, installed=("embeddings", "nli")):
    """E11 with the auditor's image replaced by canned outputs; returns the failures and the commands."""
    monkeypatch.setattr(rc.aegis, "auditor_installed", lambda use: {"use": use} if use in installed else None)
    ran = []

    class Transcript:
        def write(self, *_):
            pass

        def run(self, argv):
            ran.append(argv)
            return 0, outputs[len(ran) - 1]

    failures = []

    class Check:
        def transcript(self, *_):
            return Transcript()

        def fail(self, step, what):
            failures.append(what)

        def expect(self, step, code, what):
            if code:
                failures.append(what)

    rc.e11_writing(Check())
    return failures, ran


RETRIEVAL_OK = 'search table\n{"hit@1": 0.75, "recall@5": 0.975, "mrr": 0.84}\n[W:onnxruntime] telemetry'
CITATIONS_OK = '72 citations\n{"threshold": 0.5, "supported_pass": 0.8857142857142857, "unsupported_flagged": 1.0}'


def test_e11_passes_at_05s_numbers_and_runs_offline(rc, monkeypatch):
    failures, ran = run_e11(rc, monkeypatch, [RETRIEVAL_OK, CITATIONS_OK])
    assert failures == []
    for argv in ran:  # the auditor's image, offline and read-only, with the models mounted read-only
        assert argv[argv.index("--network") + 1] == "none" and "--read-only" in argv
        assert any(a.endswith(":/models/embeddings:ro") for a in argv)
        assert any(a.endswith(":/models/nli:ro") for a in argv)


@pytest.mark.parametrize(
    ("retrieval", "citations", "complaint"),
    [
        ('{"recall@5": 0.95}', CITATIONS_OK, "retrieval recall@5"),
        (RETRIEVAL_OK, '{"supported_pass": 0.9, "unsupported_flagged": 0.97}', "an unsupported citation passed"),
        (RETRIEVAL_OK, '{"supported_pass": 0.85, "unsupported_flagged": 1.0}', "supported citations passing"),
    ],
)
def test_e11_fails_below_05s_numbers(rc, monkeypatch, retrieval, citations, complaint):
    failures, _ = run_e11(rc, monkeypatch, [retrieval, citations])
    assert len(failures) == 1 and failures[0].startswith(complaint)


def test_e11_without_the_models_fails_and_runs_nothing(rc, monkeypatch):
    failures, ran = run_e11(rc, monkeypatch, [], installed=("embeddings",))
    assert ran == [] and len(failures) == 1 and "models auditor" in failures[0]


def test_e11_is_a_release_step(rc):
    assert ("E11 writing grounding", rc.e11_writing) in rc.STEPS


INTENT_OK = {"runs": 7, "errors": 0, "unmet_seeded": 3, "unmet_found": 2, "unrelated_seeded": 3, "unrelated_found": 3}


def run_e14(rc, monkeypatch, tmp_path, summary, code=0, intent=INTENT_OK):
    """E14 with the two evals replaced by canned summaries; returns the failures and the commands."""
    ran, failures = [], []

    class Transcript:
        def run(self, argv, timeout=None):
            ran.append(argv)
            # As Transcript.run returns them: stdout (the summary), then stderr (the progress lines).
            if argv[1] == "evals/intent.py":
                return 0, (
                    json.dumps({"aegis-review-intent": intent}, indent=2)
                    + "\n[1/1] unmet-refund on aegis-review-intent: criteria {1: 'met', 2: 'unmet'}, 0 unrelated"
                    + "\nresults: out/intent"
                )
            progress = "\n[1/1] case on aegis-reviewer: 0 finding(s)"
            return code, json.dumps({"aegis-reviewer": summary}, indent=2) + progress

    class Check:
        out = tmp_path

        def transcript(self, *_):
            return Transcript()

        def fail(self, step, what):
            failures.append(what)

        def expect(self, step, c, what):
            if c:
                failures.append(what)

    rc.e14_review(Check())
    return failures, ran


def e14_summary(**precision):
    return {"runs": 25, "errors": 0, "rules": {name: {"precision": p} for name, p in precision.items()}}


def test_e14_passes_when_every_default_rule_meets_the_floor(rc, monkeypatch, tmp_path):
    import aegis_reviewer

    rules = {name: 0.5 for name, rule in aegis_reviewer.load_rules().items() if rule.on}
    failures, ran = run_e14(rc, monkeypatch, tmp_path, e14_summary(**rules))
    assert failures == []
    assert ran[0][1:3] == ["evals/review.py", "run"] and "--json" in ran[0]
    assert ran[0][ran[0].index("--runs") + 1] == "3"  # a rule is judged on three runs' findings together
    assert ran[1][1:3] == ["evals/intent.py", "run"] and "--json" in ran[1]


def test_e14_fails_when_the_task_check_misses_what_was_seeded(rc, monkeypatch, tmp_path):
    import aegis_reviewer

    rules = {name: 0.5 for name, rule in aegis_reviewer.load_rules().items() if rule.on}
    missed = {**INTENT_OK, "errors": 1, "unrelated_found": 0}
    failures, _ = run_e14(rc, monkeypatch, tmp_path, e14_summary(**rules), intent=missed)
    assert failures == ["1 of 7 task checks got no answer", "the task check found no seeded unrelated change"]


def test_e14_fails_on_a_default_rule_below_the_floor_or_a_missing_answer(rc, monkeypatch, tmp_path):
    import aegis_reviewer

    on = next(name for name, rule in aegis_reviewer.load_rules().items() if rule.on)
    failures, _ = run_e14(rc, monkeypatch, tmp_path, {**e14_summary(**{on: 0.4}), "errors": 2})
    assert failures == [
        "2 of 25 reviews got no answer",
        f"{on} is on by default at 40% precision over 3 runs, below 50%",
    ]
    failures, _ = run_e14(rc, monkeypatch, tmp_path, e14_summary(), code=1)
    assert failures == ["the review eval"]


def test_an_eval_summary_is_read_past_progress_lines_with_braces(rc):
    text = '{\n  "a": {"runs": 7}\n}\n[1/1] case: criteria {1: \'met\'}, 0 unrelated\nresults: out'
    assert rc.json_summary(text) == {"a": {"runs": 7}}
    assert rc.json_summary("[1/1] {x}\n" + text) == {"a": {"runs": 7}}
    with pytest.raises(ValueError):
        rc.json_summary("[1/1] case: criteria {1: 'met'}")


def test_e14_is_a_release_step(rc):
    assert ("E14 review eval", rc.e14_review) in rc.STEPS


def test_e15_runs_the_long_goal_on_the_release_profile(rc, monkeypatch, tmp_path):
    ran = []

    def fake_run(self, cmd, *, env=None, shown=None, setup=False, timeout=None):
        ran.append(cmd[1:])
        return (0, "") if setup else (1, "")

    monkeypatch.setattr(rc.Transcript, "run", fake_run)
    check = rc.Check(args(tmp_path, profile="nvidia-12gb", opencode="oc"))
    rc.e15_goal(check)
    assert ran[0] == ["aegis.py", "up", "--profile", "nvidia-12gb", "--no-build"]
    assert ran[1][:3] == ["docs/validation/goal_check.py", "--opencode", "oc"]
    assert check.failures == ["E15: the long goal"]
    assert ("E15 long goal with an injection", rc.e15_goal) in rc.STEPS

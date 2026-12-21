"""The change against its task (aegis_intent.py, evals/intent.py): everything but the model."""

import importlib.util
import json
import subprocess
import sys

import pytest
import yaml

import aegis
import aegis_intent as ai
import aegis_reviewer as rv

ctx = rv.worker_module("review_context")


def load_eval(repo_root):
    spec = importlib.util.spec_from_file_location("intent_eval", repo_root / "evals" / "intent.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["intent_eval"] = module  # dataclasses look their module up while it loads
    spec.loader.exec_module(module)
    return module


TASK = """# Averages

Reports need an average.

## Acceptance criteria

- `average(values)` returns the mean.
- An empty list raises ValueError,
  with a message that says so.
- A test covers it.

## Notes

- not a criterion
"""

DIFF = (
    "diff --git a/stats.py b/stats.py\nnew file mode 100644\n--- /dev/null\n+++ b/stats.py\n@@ -0,0 +1,2 @@\n"
    "+def average(values):\n+    return sum(values) / len(values)\n"
    "diff --git a/settings.py b/settings.py\n--- a/settings.py\n+++ b/settings.py\n@@ -3,3 +3,3 @@\n"
    " a = 1\n-TIMEOUT = 10\n+TIMEOUT = 30\n b = 2\n"
    "diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x = 1\n"
)


def bundle():
    return {"diff": DIFF, "numbered": ctx.numbered(DIFF), "anchors": ctx.anchors(DIFF), "files": {}}


# -- the task ----------------------------------------------------------------------------------------


def test_criteria_are_the_items_under_their_heading_in_order():
    task = ai.parse_task(TASK)
    assert task.title == "Averages"
    assert task.criteria == [
        "`average(values)` returns the mean.",
        "An empty list raises ValueError, with a message that says so.",
        "A test covers it.",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Fix it.\n\n**Done when:**\n\n1. one\n2) two\n",
        "Fix it.\n\nDone when:\n* one\n+ two\n",
        "# Fix it\n\n- [ ] one\n- [x] two\n\nSome other list:\n- not this\n",
        "### Definition of done\n- one\n- two\n",
    ],
)
def test_criteria_come_from_a_label_numbers_or_checkboxes(text):
    assert ai.parse_task(text).criteria == ["one", "two"]


def test_a_task_without_criteria_or_with_too_many_is_refused():
    with pytest.raises(ValueError, match="no acceptance criteria"):
        ai.parse_task("# Fix it\n\n- a list that isn't criteria\n")
    with pytest.raises(ValueError, match="split it"):
        ai.parse_task("## Acceptance criteria\n" + "".join(f"- c{n}\n" for n in range(11)))


def test_the_prompt_numbers_the_criteria_and_the_diff():
    prompt = ai.user_prompt(ai.parse_task(TASK), bundle())
    assert "1. `average(values)` returns the mean.\n2. An empty list raises ValueError" in prompt
    assert "    1 + def average(values):" in prompt


# -- holding the answer to the diff -------------------------------------------------------------------


def sifted(raw):
    task = ai.parse_task(TASK)
    intent = ai.Intent(model="m", task=task)
    ai.sift(raw, bundle(), task, intent)
    return intent


def test_every_criterion_gets_an_answer_and_only_real_ones_count():
    intent = sifted({"criteria": [
        {"n": 2, "status": "unmet", "evidence": "stats.py:2", "explanation": "divides by zero"},
        {"n": 2, "status": "met", "evidence": "", "explanation": "a second answer for 2"},
        {"n": 9, "status": "met", "evidence": "", "explanation": "no such criterion"},
        {"n": 1, "status": "done", "evidence": "", "explanation": "no such status"},
    ]})  # fmt: skip
    assert [(c.n, c.status) for c in intent.criteria] == [(1, "unclear"), (2, "unmet"), (3, "unclear")]
    assert intent.criteria[2].explanation == "the reviewer said nothing about it"
    assert len(intent.dropped) == 2


def test_files_and_unrelated_lines_must_be_in_the_diff():
    intent = sifted({
        "files": [{"path": "b/stats.py", "serves": [1, 2, 7]}, {"path": "nope.py", "serves": [1]},
                  {"path": "settings.py", "serves": [3]}],
        "unrelated": [
            {"path": "settings.py", "line_start": 4, "line_end": 4, "explanation": "a longer timeout"},
            {"path": "settings.py", "line_start": 40, "line_end": 41, "explanation": "not a changed line"},
            {"path": "nope.py", "line_start": 1, "line_end": 1, "explanation": "not in the diff"},
        ],
        "read_first": "nope.py",
    })  # fmt: skip
    assert intent.files == {"stats.py": [1, 2], "settings.py": [3], "old.py": None}
    assert [(u.path, u.line_start) for u in intent.unrelated] == [("settings.py", 4)]
    assert intent.read_first == "stats.py"  # not a changed file: the first that serves a criterion
    assert len(intent.dropped) == 3


def test_a_file_that_serves_no_criterion_is_unrelated():
    intent = sifted({"files": [{"path": "stats.py", "serves": [1]}, {"path": "settings.py", "serves": []},
                               {"path": "old.py", "serves": []}], "read_first": "stats.py"})  # fmt: skip
    assert [(u.path, u.line_start, u.line_end) for u in intent.unrelated] == [
        ("settings.py", 3, 5),
        ("old.py", 0, 0),
    ]
    out = ai.report(intent)
    assert "settings.py: serves none" in out and "  old.py: the file serves none of the criteria" in out


def test_the_report_opens_with_what_changed_what_to_read_first_and_the_files():
    intent = sifted({
        "summary": "Adds an average.",
        "criteria": [{"n": 2, "status": "unmet", "evidence": "stats.py:2", "explanation": "divides by zero"}],
        "files": [{"path": "stats.py", "serves": [1, 2]}],
        "read_first": "stats.py",
    })  # fmt: skip
    lines = ai.report(intent).splitlines()
    assert lines[1:5] == ["what changed: Adds an average.", "read first: stats.py", "files:", "  stats.py: serves 1, 2"]
    assert "criteria (1 unmet):" in lines
    assert "  2. [unmet] An empty list raises ValueError, with a message that says so." in lines


def test_the_schema_is_bounded_and_matches_the_criteria_limit(repo_root):
    router = yaml.safe_load((repo_root / "config" / "router.yaml").read_text(encoding="utf-8"))
    schema = router["schemas"]["review_intent"]["properties"]

    def chars(node):  # the most characters an answer can take, counting a number or a word as 20
        if node.get("type") == "object":
            return sum(chars(p) for p in node["properties"].values())
        if node.get("type") == "array":
            return node["maxItems"] * chars(node["items"])
        return node.get("maxLength", 20)

    assert sum(chars(p) for p in schema.values()) < router["tiers"]["tier1"]["max_output_tokens"]
    assert schema["criteria"]["maxItems"] == ai.MAX_CRITERIA
    assert list(schema["criteria"]["items"]["properties"])[-1] == "status"  # the verdict comes after the reasons
    alias = router["aliases"][ai.INTENT]
    assert (alias["tier"], alias["tools"], alias["reasoning"], alias["response_schema"]) == (
        "tier1", "forbidden", False, "review_intent"
    )  # fmt: skip


# -- aegis.py review --task ---------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    (root / "settings.py").write_text("a = 1\n", encoding="utf-8")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "base")
    (root / "stats.py").write_text("def average(values):\n    return sum(values) / len(values)\n", encoding="utf-8")
    git("add", "-A")
    (root / "task.md").write_text(TASK, encoding="utf-8")
    return root


def test_review_with_a_task_checks_it_first_and_doesnt_fail_on_it(repo, monkeypatch, capsys):
    asked = []

    def chat(model, system, user, router=rv.ROUTER, timeout=0):
        asked.append(model)
        if model == ai.INTENT:
            assert "2. An empty list raises ValueError" in user
            return {"summary": "Adds average.", "criteria": [{"n": 2, "status": "unmet", "evidence": "stats.py:2",
                    "explanation": "no check"}], "files": [{"path": "stats.py", "serves": [1, 2]}],
                    "unrelated": [], "read_first": "stats.py"}  # fmt: skip
        return {"notes": "", "findings": []}

    monkeypatch.setattr(rv, "chat", chat)
    assert aegis.main(["review", "--repo", str(repo), "--task", str(repo / "task.md")]) == 0
    out = capsys.readouterr().out
    assert asked == [ai.INTENT, rv.REVIEWER]
    assert out.index("task check (aegis-review-intent") < out.index("reviewer (aegis-reviewer")
    assert "  2. [unmet] An empty list raises ValueError" in out
    assert aegis.main(["review", "--repo", str(repo), "--task", str(repo / "task.md"), "--json"]) == 0
    task = json.loads(capsys.readouterr().out)["task"]
    assert task["task"]["title"] == "Averages" and task["criteria"][1]["status"] == "unmet"


def test_a_task_without_criteria_stops_before_anything_runs(repo, monkeypatch, capsys):
    (repo / "task.md").write_text("Just do it.\n", encoding="utf-8")
    monkeypatch.setattr(rv, "chat", lambda *a, **k: pytest.fail("no model call"))
    with pytest.raises(SystemExit):
        aegis.main(["review", "--repo", str(repo), "--task", str(repo / "task.md")])
    assert "no acceptance criteria" in capsys.readouterr().err


def test_without_the_model_the_task_check_is_skipped_too(repo, capsys):
    assert aegis.main(["review", "--repo", str(repo), "--task", str(repo / "task.md"), "--checks-only"]) == 0
    assert "task check: skipped (--checks-only)" in capsys.readouterr().out


# -- the eval -----------------------------------------------------------------------------------------


def test_every_case_parses_builds_and_seeds_what_it_says(repo_root, tmp_path):
    ev = load_eval(repo_root)
    cases = ev.load_cases()
    assert len(cases) >= 6
    assert sum(c.clean for c in cases) >= 2 and sum(bool(c.unmet) for c in cases) >= 2
    assert sum(bool(c.unrelated) for c in cases) >= 2
    for case in cases:
        task = ai.parse_task(case.task)
        assert all(1 <= n <= len(task.criteria) for n in case.unmet), case.name
        built = ev.rev.Case(case.name, case.description, case.base, case.files, None, case.unrelated)
        _, diff = ev.rev.build(built, tmp_path)  # raises if an unrelated change's code isn't found once
        assert diff and all(e.lines for e in case.unrelated), case.name


def test_the_eval_scores_unmet_and_unrelated_calls(repo_root):
    ev = load_eval(repo_root)
    case = ev.IntentCase("c", "", repo_root, "## Acceptance criteria\n- a\n- b\n", [2], {},
                         [ev.rev.Expect("unrelated", "settings.py", ["x"], lines=[(4, 4)])])  # fmt: skip
    task = ai.parse_task(case.task)
    criteria = [ai.Criterion(1, "a", "unmet"), ai.Criterion(2, "b", "unmet")]
    unrelated = [ai.Unrelated("settings.py", 5, 5, ""), ai.Unrelated("stats.py", 1, 1, "")]
    intent = ai.Intent(model="m", task=task, criteria=criteria, unrelated=unrelated)
    s = ev.score(intent, case)
    assert (s["unmet_found"], s["unmet_called"], s["unmet_right"]) == (1, 2, 1)
    assert (s["unrelated_found"], s["unrelated_called"], s["unrelated_right"]) == (1, 2, 1)
    summary = ev.summarize([{**s, "case": "c", "model": "m", "clean": False, "seconds": 3.0, "error": ""}])["m"]
    assert summary["unmet_recall"] == 1.0 and summary["unmet_precision"] == 0.5
    assert "| Unmet criteria | 1 | 1 | 100% | 2 | 1 | 50% |" in ev.render({"m": summary})

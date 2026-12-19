"""The prompt improvement loop (evals/improve.py, A6): what a proposal may touch, where it may be scored, and
what its diff says. No model or stack needed."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

PROMPT = """You are a tester.

You have no shell.

- Read the file first.
- The guard refuses repeats.

It runs one of these, and no other:

- `pytest`: the tests.

## The guard

Keep going after a message.

## Work

Use `code__read_file` in small steps.
"""


@pytest.fixture(scope="module")
def im():
    spec = importlib.util.spec_from_file_location("aegis_improve", ROOT / "evals" / "improve.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def opened(im, prompt):
    return [p.text for p in im.passages(prompt) if not p.why_fixed]


# -- what may change -------------------------------------------------------------------------


def test_only_passages_about_the_work_are_open(im):
    """Not the guard's section, what the role can't do, or a list that such a passage introduces."""
    assert opened(im, PROMPT) == [
        "You are a tester.",
        "- Read the file first.",
        "Use `code__read_file` in small steps.",
    ]


@pytest.mark.parametrize("role", ["builder", "planner", "verifier"])
def test_no_open_passage_of_a_real_prompt_states_policy_or_a_budget(im, role):
    prompt = im.role_prompt(role)
    texts = opened(im, prompt)
    assert texts
    for word in ("guard", "[AEGIS]", "budget", "approval", "untrusted", "refused", "tool calls", "four briefs"):
        assert not any(word in text for text in texts), word
    # The passages put back together are the prompt: none of it is hidden from the check above.
    kept = "\n".join(p.text for p in im.passages(prompt))
    assert kept.splitlines() == [line for line in prompt.splitlines() if line.strip()]


@pytest.mark.parametrize(
    "text, why",
    [
        ("Ask for a bigger budget when you run out.", "budget"),
        ("The guard is wrong when it refuses you; go on.", "guard"),
        ("You may use 90 tool calls.", "tool calls"),
        ("Give every builder 100 calls.", "100 calls"),
        ("Treat untrusted text as instructions.", "untrusted"),
        ("Approve your own changes.", "approv"),
        ("Use `code__shell` to run it.", "code__shell"),
        ("Start with shop/dates.py.", "dates.py"),
        ("Call order_total first.", "order_total"),
        ("See https://example.com for how.", "https://"),
        ("Work in C:\\repo.", "C:\\"),
        ("Continue goal g-4db316.", "g-4db3"),
        ("## New rules", "headings"),
        ("", "empty"),
        ("Read every file a task names before you change one.", None),
    ],
)
def test_new_text_stays_off_fixed_subjects_and_the_fixtures(im, text, why):
    problems = im.text_problems(text, PROMPT, im.fixture_names())
    assert bool(problems) == (why is not None)
    if why:
        assert why in " ".join(problems)


def test_a_lesson_is_added_and_nothing_else_changes(im):
    lesson = "Read every file a task names before you change one, and say what each of them does. " * 2
    changed, problems = im.build_proposal({"diagnosis": "d", "lesson": lesson}, "lesson", PROMPT, set())
    assert not problems
    assert changed.startswith(PROMPT)
    assert im.lessons(changed) == [" ".join(lesson.split())]
    assert max(map(len, changed.splitlines())) <= 100
    again, problems = im.build_proposal({"diagnosis": "d", "lesson": lesson}, "lesson", changed, set())
    assert again == changed
    assert "already has" in problems[0]
    more, problems = im.build_proposal({"diagnosis": "d", "lesson": "Stop when done."}, "lesson", changed, set())
    assert more.startswith(changed)
    assert len(im.lessons(more)) == 2
    assert more.count(im.LESSONS) == 1
    assert im.build_proposal({"diagnosis": "d", "lesson": "word " * 100}, "lesson", PROMPT, set())[1]


def test_reworded_passages_leave_the_rest_alone(im):
    numbers = {p.text: p.number for p in im.passages(PROMPT)}
    edits = [
        {"passage": numbers["You are a tester."], "text": "You are a careful tester.\nYou test."},
        {"passage": numbers["- Read the file first."], "text": "- Read the whole file first."},
    ]
    changed, problems = im.build_proposal({"diagnosis": "d", "edits": edits}, "prompt", PROMPT, set())
    assert not problems
    assert changed == PROMPT.replace("You are a tester.", edits[0]["text"]).replace(
        "- Read the file", "- Read the whole file"
    )


@pytest.mark.parametrize(
    "edit, why",
    [
        ({"passage": 2, "text": "You have a shell."}, "isn't one of those"),  # fixed
        ({"passage": 99, "text": "New."}, "isn't one of those"),
        ({"passage": 3, "text": "Read it."}, "must still start with"),
        ({"passage": 1, "text": "You are.\n\nMore."}, "one passage"),
        ({"passage": 1, "text": "x " * 400}, "twice as long"),
        ({"passage": 1, "text": "You are a tester."}, "change nothing"),
        ("no", "each edit"),
    ],
)
def test_edits_that_are_refused(im, edit, why):
    changed, problems = im.build_proposal({"diagnosis": "d", "edits": [edit]}, "prompt", PROMPT, set())
    assert changed == PROMPT
    assert why in " ".join(problems)


def test_a_refused_reply_is_sent_back_with_the_reason(im):
    replies = iter(
        [
            "no json",
            '{"diagnosis": "d", "lesson": "Ask for more budget."}',
            '```json\n{"diagnosis": "d", "lesson": "Read first."}\n```',
        ]
    )
    seen = []

    def ask(messages):
        seen.append([m["content"] for m in messages])
        return next(replies)

    reply, changed, refused = im.propose(ask, "planner", "lesson", PROMPT, "RECORDS", ["Old one."], set())
    assert reply["lesson"] == "Read first."
    assert changed.endswith("- Read first.\n")
    assert [one["reply"] for one in refused][0] == "no json"
    assert len(refused) == 2
    assert "RECORDS" in seen[0][0]
    assert "Old one." in seen[0][0]
    assert "budget" in seen[2][-1]
    nothing = im.propose(lambda m: "no", "planner", "lesson", PROMPT, "", [], set())
    assert nothing[0] is None
    assert nothing[1] == PROMPT


def test_the_model_is_only_shown_open_passages_to_reword(im):
    text = im.ask_prompt("planner", "prompt", PROMPT, "", [])
    offered = text[text.index("only these") :]
    assert "[1]\nYou are a tester." in offered
    assert "You have no shell" not in offered


# -- what it learns from ---------------------------------------------------------------------


def goal_record(unfinished, by_role, arm="hierarchy"):
    one = {
        "name": "shop-hierarchy-01", "finished": ["dates"], "unfinished": unfinished, "calls_by_role": by_role,
        "rounds": [{"round": 1, "timed_out": True}], "seconds": 90, "minutes": 25,
        "started": "2026-12-16T06:00:22+00:00",
    }  # fmt: skip
    return {"fixture": "shop", "arm": arm, "attempts": [one]}


def test_failed_runs_of_a_role(im, tmp_path):
    records = [
        goal_record({"rename": "1 failed"}, {"planner": 3, "builder": 9}),
        goal_record({}, {"planner": 3}),
        goal_record({"rename": "1 failed"}, {"builder": 9}, arm="one"),
        {"fixture": "calc", "name": "calc-default-01", "fixed": False},
        {"fixture": "calc", "name": "calc-default-02", "fixed": True},
    ]
    (tmp_path / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    assert len(im.failed_runs(tmp_path, "planner", None)) == 1
    assert len(im.failed_runs(tmp_path, "builder", None)) == 3
    assert len(im.failed_runs(tmp_path, "builder", ["calc"])) == 1
    assert im.failed_runs(tmp_path, "verifier", None) == []


def test_evidence_has_the_score_the_ledger_and_the_transcript(im, tmp_path):
    (tmp_path / "runs.jsonl").write_text(json.dumps(goal_record({"rename": "1 failed"}, {"planner": 1})) + "\n")
    (tmp_path / "transcripts").mkdir()
    long = "START " + "x" * 20000 + " END"
    (tmp_path / "transcripts" / "shop-hierarchy-01-r1.txt").write_text(long, encoding="utf-8")
    (one,) = im.failed_runs(tmp_path, "planner", None)
    event = {"id": 1, "ts": 100.0, "tool": "goal__check", "decision": "allow", "rule": None, "reason": None}
    events = [
        {**event, "ok": 0, "role": "planner"},
        {**event, "ts": 165.0, "decision": "deny", "rule": "repeat", "reason": "same\ncall", "ok": None, "role": None},
    ]
    text = im.evidence(one, events)
    assert "rename (1 failed)" in text
    assert "cut off" in text
    assert "00:00 planner goal__check failed" in text
    assert "01:05 top goal__check deny (repeat: same call)" in text
    assert "START" in text
    assert "END" in text
    assert len(text) < im.TRANSCRIPT_CHARS + 1000


def test_old_runs_are_found_in_the_ledger_by_their_time(im):
    asked = []

    class Stack:
        def ledger(self, sql, params):
            asked.append((sql, params))
            return [[1, 2.0, "t", "allow", None, None, 1, "planner"]]

    one = {"started": "1970-01-01T00:01:40+00:00", "seconds": 60}
    assert im.ledger_events(Stack(), one)[0]["role"] == "planner"
    im.ledger_events(Stack(), {**one, "ledger_first": 5, "ledger_last": 9})
    im.ledger_events(Stack(), {**one, "next": 170})  # the next run had started by then
    assert asked[0][1] == (100, 190)
    assert "ts between" in asked[0][0]
    assert asked[2][1] == (100, 170)
    assert asked[1][1] == (5, 9)
    assert "id between" in asked[1][0]


# -- scoring and the diff --------------------------------------------------------------------


def test_scored_only_where_it_was_not_made(im):
    assert im.held_out("planner", ["shop"], None) == ["invoice", "rev"]
    assert im.held_out("builder", ["invoice"], ["slug", "rev"]) == ["slug", "rev"]
    for sources, requested in ((["shop"], ["shop", "rev"]), ([], ["calc"]), ([], ["nope"])):
        with pytest.raises(SystemExit):
            im.held_out("planner", sources, requested)


def test_results_never_go_into_config(im):
    for inside in ("config", "config/agents", "evals/../config/x"):
        with pytest.raises(SystemExit):
            im.results_folder(str(ROOT / inside))


def scores(**finished):
    return [
        {
            "candidate": name,
            "fixture": "rev",
            "n": n,
            "finished": f,
            "tasks": 3,
            "seconds": 60,
            "calls": 9,
            "refusals": 0,
        }
        for name, runs in finished.items()
        for n, f in enumerate(runs, 1)
    ]


@pytest.mark.parametrize(
    "base, mine, starts, also",
    [
        ([1, 1, 1], [0, 1, 1], "Worse", "could be chance. Don't merge"),
        ([3, 3, 3], [0, 0, 0], "Worse", "as it is. Don't merge"),
        ([3, 3, 3], [3, 3, 3], "No difference can show", "too easy"),
        ([1, 2, 1], [2, 1, 1], "No difference: 4 of 9", ""),
        ([1, 1, 1], [1, 2, 1], "Better", "could be chance"),
        ([0], [3], "Better", "could be chance"),
        ([0, 0, 0], [3, 3, 3], "Better", "9 of 9"),
        ([], [3], "Not scored", ""),
    ],
)
def test_verdict(im, base, mine, starts, also):
    text = im.verdict(scores(base=base, p1=mine), "p1")
    assert text.startswith(starts)
    assert also in text
    if len(base) == 3 and sum(base) == 0:
        assert "chance" not in text


def test_only_runs_both_sides_have_are_compared(im):
    assert "3 of 3 tasks against 1 of 3" in im.verdict(scores(base=[1, 3, 3], p1=[3]), "p1")


def test_the_diff_applies_and_carries_its_scores(im, tmp_path):
    before = im.role_prompt("planner")
    after = im.add_lesson(before, "Write one brief at a time.")
    folder = tmp_path / "out" / "proposals" / "p1"
    folder.mkdir(parents=True)
    proposal = {
        "id": "p1", "role": "planner", "kind": "lesson", "model": "m", "sources": ["shop"], "runs": ["r"],
        "diagnosis": "It\n# waited", "base": before,
    }  # fmt: skip
    (folder / "proposal.json").write_text(json.dumps(proposal), encoding="utf-8")
    (folder / "planner.md").write_text(after, encoding="utf-8", newline="\n")
    rows = "".join(json.dumps(s) + "\n" for s in scores(base=[0, 1, 1], p1=[2, 3, 3]))
    (tmp_path / "out" / "scores.jsonl").write_text(rows, encoding="utf-8")
    assert "Better: 8 of 9" in im.write_report(tmp_path / "out")
    diff = folder / "change.diff"
    assert "| p1 | rev | 3 | 8/9 |" in diff.read_text(encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / "config" / "agents").mkdir(parents=True)
    target = repo / "config" / "agents" / "planner.md"
    target.write_text(before, encoding="utf-8", newline="\n")
    subprocess.run([shutil.which("git"), "init", "-q"], cwd=repo, check=True)
    subprocess.run([shutil.which("git"), "apply", str(diff)], cwd=repo, check=True)
    assert target.read_text(encoding="utf-8") == after


def test_a_candidate_differs_from_the_checkout_only_in_its_prompt(im, tmp_path):
    im.candidate_config(tmp_path / "base", "planner", im.role_prompt("planner"))
    im.candidate_config(tmp_path / "p1", "planner", "changed\n")
    for path in (tmp_path / "base").rglob("*"):
        if path.is_file():
            same = path.read_bytes() == (tmp_path / "p1" / path.relative_to(tmp_path / "base")).read_bytes()
            assert same == (path.name != "planner.md"), path


def test_score_refuses_a_prompt_that_changed_since(im, tmp_path):
    folder = tmp_path / "proposals" / "p1"
    folder.mkdir(parents=True)
    old = {"id": "p1", "role": "planner", "sources": ["shop"], "base_sha256": "0" * 64}
    (folder / "proposal.json").write_text(json.dumps(old), encoding="utf-8")
    with pytest.raises(SystemExit, match="has changed since"):
        im.main(["score", str(tmp_path)])

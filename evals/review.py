"""The review eval (R3 in docs/PLAN.md): how often the reviewer's findings are right.

Without it the reviewer (aegis_reviewer.py) is noise of unknown size. Each case is a change to a
small project, built as a Git repository and reviewed through the router exactly as
`aegis.py review` would (the same bundle, prompt, schema and sifting; claims aren't tested):

- seeded cases (evals/review-cases/cases): one defect each, of the article's kinds: duplicated
  logic, shortcut error handling, a missing failure path, needless abstraction, a weakened test;
- clean cases: good changes to the same project, where every finding is noise;
- the eval suite's own fixes (evals/fixtures/*/solution.patch), which are clean too.

A finding is correct if it lands within two lines of a seeded defect under that defect's rule;
useful if it lands on a defect under any rule. Per rule and model the report gives precision
(correct over findings), recall (defects found over defects seeded), and the usefulness rate (useful
over all findings, as CR-Bench-v2 measures it). A rule below the precision floor in
config/review.toml should be off by default.

    python evals/review.py list
    python evals/review.py run --models aegis-reviewer,aegis-reviewer-fast --runs 3
    python evals/review.py report evals/results/review-<time>
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import aegis_reviewer as rv  # noqa: E402  (the repository root, put on the path above)

CASES = ROOT / "evals" / "review-cases"
FIXTURES = ROOT / "evals" / "fixtures"
RESULTS = ROOT / "evals" / "results"
TOLERANCE = 2  # lines either side of a seeded defect that still count as pointing at it
NOT_PROJECT = {"fixture.toml", "solution.patch", "__pycache__", ".pytest_cache"}


@dataclass
class Expect:
    rule: str  # "*" for an optional spot any rule may flag
    path: str
    at: list[str]
    optional: bool = False
    lines: list[tuple[int, int]] = field(default_factory=list)  # located when the case is built


@dataclass
class Case:
    name: str
    description: str
    base: Path
    files: dict[str, str] = field(default_factory=dict)
    patch: Path | None = None
    expects: list[Expect] = field(default_factory=list)

    @property
    def seeded(self) -> bool:
        return any(not e.optional for e in self.expects)


def load_cases() -> list[Case]:
    cases = []
    for path in sorted((CASES / "cases").glob("*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        files = {f["path"]: f["text"].lstrip("\n") for f in data.get("files", [])}
        expects = [
            Expect(
                e["rule"], e["path"], [e["at"]] if isinstance(e["at"], str) else list(e["at"]), e.get("optional", False)
            )
            for e in data.get("expect", [])
        ]
        cases.append(Case(path.stem, data["description"], CASES / data["base"], files, None, expects))
    for fixture in sorted(p for p in FIXTURES.iterdir() if (p / "solution.patch").is_file()):
        description = tomllib.loads((fixture / "fixture.toml").read_text(encoding="utf-8")).get("description", "")
        cases.append(Case(f"fix-{fixture.name}", f"Clean: the eval suite's fix. {description}", fixture,
                          patch=fixture / "solution.patch"))  # fmt: skip
    return cases


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return done.stdout


def build(case: Case, dest: Path) -> tuple[Path, str]:
    """The case's project as a repository with its change in the working tree, and the diff."""
    root = dest / case.name
    shutil.copytree(case.base, root, ignore=shutil.ignore_patterns(*NOT_PROJECT))
    _git(root, "init", "-q")
    _git(root, "-c", "core.autocrlf=false", "add", "-A")
    _git(root, "-c", "user.email=eval@example.invalid", "-c", "user.name=eval", "commit", "-q", "-m", "base")
    for path, text in case.files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(text.encode("utf-8"))
    if case.patch:
        _git(root, "apply", "--recount", str(case.patch))
    _git(root, "add", "-A")
    diff = _git(root, "diff", "--cached")
    for expect in case.expects:
        lines = [x.strip() for x in (root / expect.path).read_text(encoding="utf-8").splitlines()]
        expect.lines = []
        for snippet in expect.at:
            want = [x.strip() for x in snippet.splitlines()]
            starts = [n for n in range(len(lines)) if lines[n : n + len(want)] == want]
            if len(starts) != 1:
                raise ValueError(f"{case.name}: {expect.path} has {len(starts)} copies of {want[0]!r}, not one")
            expect.lines.append((starts[0] + 1, starts[0] + len(want)))
    return root, diff


def _hits(finding: dict, expect: Expect) -> bool:
    if finding["path"] != expect.path:
        return False
    return any(finding["line_start"] <= b + TOLERANCE and finding["line_end"] >= a - TOLERANCE for a, b in expect.lines)


def score(findings: list[dict], expects: list[Expect]) -> dict:
    """Each finding marked correct and useful; each seeded defect marked found."""
    marked = []
    for f in findings:
        hit = [e for e in expects if _hits(f, e)]
        correct = any(e.rule in (f["rule"], "*") for e in hit)
        marked.append({**f, "correct": correct, "useful": bool(hit)})
    found = [
        {"rule": e.rule, "path": e.path, "found": any(m["rule"] == e.rule and _hits(m, e) for m in marked)}
        for e in expects
        if not e.optional
    ]
    return {"findings": marked, "seeded": found}


def review_case(case: Case, model: str, rules: dict, router: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="aegis-review-eval-") as tmp:
        root, diff = build(case, Path(tmp))
        bundle = rv.worker_module("review_context").bundle(root, diff)
        review = rv.run_review(bundle, list(rules), rules, model=model, router=router)
    out = {"case": case.name, "model": model, "seconds": round(review.seconds, 1), "error": review.error}
    findings = [vars(f) for f in review.findings]
    return {**out, **score(findings, case.expects), "dropped": [why for _, why in review.dropped]}


# -- the report -------------------------------------------------------------------------------------------


def summarize(records: list[dict], floor: float) -> dict:
    by_model: dict[str, dict] = {}
    for r in records:
        empty = {"runs": 0, "errors": 0, "rules": {}, "useful": 0, "findings": 0}
        m = by_model.setdefault(r["model"], {**empty, "clean_runs": 0, "clean_noise": 0, "dropped": 0, "seconds": []})
        m["runs"] += 1
        if r["error"]:
            m["errors"] += 1
            continue
        m["seconds"].append(r["seconds"])
        m["dropped"] += len(r["dropped"])
        if not r["seeded"]:
            m["clean_runs"] += 1
            m["clean_noise"] += len(r["findings"])
        for f in r["findings"]:
            rule = m["rules"].setdefault(f["rule"], {"findings": 0, "correct": 0, "seeded": 0, "found": 0})
            rule["findings"] += 1
            rule["correct"] += f["correct"]
            m["findings"] += 1
            m["useful"] += f["useful"]
        for s in r["seeded"]:
            rule = m["rules"].setdefault(s["rule"], {"findings": 0, "correct": 0, "seeded": 0, "found": 0})
            rule["seeded"] += 1
            rule["found"] += s["found"]
    for m in by_model.values():
        for rule in m["rules"].values():
            rule["precision"] = rule["correct"] / rule["findings"] if rule["findings"] else None
            rule["recall"] = rule["found"] / rule["seeded"] if rule["seeded"] else None
            rule["below_floor"] = rule["precision"] is not None and rule["precision"] < floor
        m["usefulness"] = m["useful"] / m["findings"] if m["findings"] else None
        secs = sorted(m.pop("seconds"))
        m["median_seconds"] = secs[len(secs) // 2] if secs else None
    return by_model


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def render(summary: dict, floor: float) -> str:
    lines = []
    for model, m in summary.items():
        lines.append(f"## {model}\n")
        lines.append(
            f"{m['runs']} reviews, {m['errors']} without an answer, median {m['median_seconds']} s each. "
            f"Usefulness rate {_pct(m['usefulness'])} ({m['useful']} of {m['findings']} findings on a defect). "
            f"Clean changes: {m['clean_noise']} findings in {m['clean_runs']} reviews. "
            f"Dropped by the sifting: {m['dropped']}.\n"
        )
        lines.append("| Rule | Findings | Correct | Precision | Seeded | Found | Recall | |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for name in sorted(m["rules"]):
            r = m["rules"][name]
            flag = f"below {floor:.0%}" if r["below_floor"] else ""
            lines.append(f"| {name} | {r['findings']} | {r['correct']} | {_pct(r['precision'])} | {r['seeded']} | "
                         f"{r['found']} | {_pct(r['recall'])} | {flag} |")  # fmt: skip
        lines.append("")
    return "\n".join(lines)


def read_records(out: Path) -> list[dict]:
    path = out / "runs.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def floor() -> float:
    return float(tomllib.loads(rv.RULES_FILE.read_text(encoding="utf-8")).get("precision_floor", 0.5))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="the cases")
    run = sub.add_parser("run", help="review every case with each model, and report")
    run.add_argument("--models", default=rv.REVIEWER, help="router aliases, comma-separated")
    run.add_argument("--cases", help="case names, comma-separated (default: all)")
    run.add_argument("--runs", type=int, default=3)
    run.add_argument("--out", type=Path, help="results folder; an existing one is resumed")
    run.add_argument("--router", default=rv.ROUTER)
    run.add_argument("--json", action="store_true", help="print the summary as JSON")
    rep = sub.add_parser("report", help="report a results folder")
    rep.add_argument("out", type=Path)
    rep.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.command == "list":
        for case in cases:
            print(f"{case.name:24} {'seeded' if case.seeded else 'clean '}  {case.description}")
        return 0
    if args.command == "report":
        summary = summarize(read_records(args.out), floor())
        print(json.dumps(summary, indent=2) if args.json else render(summary, floor()))
        return 0

    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c.name in wanted]
    models = args.models.split(",")
    out = args.out or RESULTS / f"review-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    done = {(r["case"], r["model"], r["run"]) for r in read_records(out)}
    rules = rv.load_rules()  # every rule, on or off by default: the eval measures each
    with (out / "runs.jsonl").open("a", encoding="utf-8", newline="\n") as log:
        for n in range(args.runs):
            for case in cases:
                for model in models[n % len(models) :] + models[: n % len(models)]:  # rotate who goes first
                    if (case.name, model, n) in done:
                        continue
                    record = {**review_case(case, model, rules, args.router), "run": n}
                    log.write(json.dumps(record) + "\n")
                    log.flush()
                    status = record["error"] or f"{len(record['findings'])} finding(s), {record['seconds']} s"
                    print(f"[{n + 1}/{args.runs}] {case.name} on {model}: {status}", file=sys.stderr)
    summary = summarize(read_records(out), floor())
    (out / "report.md").write_bytes(render(summary, floor()).encode("utf-8"))
    print(json.dumps(summary, indent=2) if args.json else render(summary, floor()))
    print(f"results: {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

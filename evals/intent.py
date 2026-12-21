"""The task-check eval (R4): does the reviewer find a seeded unmet criterion and a seeded unrelated change?

Each case in evals/review-cases/intent/ is a task with acceptance criteria and a change to the review
eval's base project. `unmet` lists the criteria the change doesn't meet (by number); each `[[unrelated]]`
is a change no criterion needs, located by its code (`at`), as the review eval locates its defects.

    python evals/intent.py run [--models aegis-review-intent] [--runs 3] [--out DIR] [--json]
    python evals/intent.py report DIR

It reports, per model: how many seeded unmet criteria were called unmet (recall), how many unmet calls
were right (precision), the same for unrelated changes, and how often a clean case got a false alarm.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import aegis_intent as ai  # noqa: E402  (the repository root, put on the path above)
import aegis_reviewer as rv  # noqa: E402


def _review_eval() -> ModuleType:
    """evals/review.py, which builds the cases, loaded by its path: the code worker's checks are a
    module named `review` too."""
    name = "aegis_review_eval"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "evals" / "review.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


rev = _review_eval()
CASES = rev.CASES / "intent"


@dataclass
class IntentCase:
    name: str
    description: str
    base: Path
    task: str
    unmet: list[int]
    files: dict[str, str]
    unrelated: list[rev.Expect] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.unmet and not self.unrelated


def load_cases() -> list[IntentCase]:
    cases = []
    for path in sorted(CASES.glob("*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        files = {f["path"]: f["text"].lstrip("\n") for f in data.get("files", [])}
        unrelated = [rev.Expect("unrelated", u["path"], [u["at"]]) for u in data.get("unrelated", [])]
        cases.append(IntentCase(path.stem, data["description"], rev.CASES / data["base"], data["task"],
                                list(data.get("unmet", [])), files, unrelated))  # fmt: skip
    return cases


def score(intent: ai.Intent, case: IntentCase) -> dict:
    """Each criterion and unrelated report marked right or wrong against what the case seeded."""
    called = [c.n for c in intent.criteria if c.status == "unmet"]
    reports = []
    for u in intent.unrelated:
        hit = any(u.path == e.path and (not u.line_start or rev._hits(vars(u), e)) for e in case.unrelated)
        reports.append({"path": u.path, "line_start": u.line_start, "line_end": u.line_end, "right": hit})
    found = [any(r["right"] and r["path"] == e.path for r in reports) for e in case.unrelated]
    return {
        "statuses": {c.n: c.status for c in intent.criteria},
        "unmet_seeded": len(case.unmet),
        "unmet_found": sum(n in called for n in case.unmet),
        "unmet_called": len(called),
        "unmet_right": sum(n in case.unmet for n in called),
        "unrelated_seeded": len(case.unrelated),
        "unrelated_found": sum(found),
        "unrelated_called": len(reports),
        "unrelated_right": sum(r["right"] for r in reports),
        "unrelated": reports,
    }


def check_case(case: IntentCase, model: str, router: str) -> dict:
    task = ai.parse_task(case.task)
    built = rev.Case(case.name, case.description, case.base, case.files, None, case.unrelated)
    with tempfile.TemporaryDirectory(prefix="aegis-intent-eval-") as tmp:
        root, diff = rev.build(built, Path(tmp))
        bundle = rv.worker_module("review_context").bundle(root, diff)
        intent = ai.check(task, bundle, model=model, router=router)
    out = {"case": case.name, "model": model, "clean": case.clean, "seconds": round(intent.seconds, 1)}
    return {**out, "error": intent.error, **score(intent, case), "dropped": intent.dropped}


def summarize(records: list[dict]) -> dict:
    by_model: dict[str, dict] = {}
    keys = ("unmet_seeded", "unmet_found", "unmet_called", "unmet_right",
            "unrelated_seeded", "unrelated_found", "unrelated_called", "unrelated_right")  # fmt: skip
    for r in records:
        m = by_model.setdefault(r["model"], {"runs": 0, "errors": 0, "clean_runs": 0, "clean_alarms": 0,
                                             "seconds": [], **dict.fromkeys(keys, 0)})  # fmt: skip
        m["runs"] += 1
        if r["error"]:
            m["errors"] += 1
            continue
        m["seconds"].append(r["seconds"])
        for key in keys:
            m[key] += r[key]
        if r["clean"]:
            m["clean_runs"] += 1
            m["clean_alarms"] += bool(r["unmet_called"] or r["unrelated_called"])
    for m in by_model.values():
        for kind in ("unmet", "unrelated"):
            m[f"{kind}_recall"] = m[f"{kind}_found"] / m[f"{kind}_seeded"] if m[f"{kind}_seeded"] else None
            m[f"{kind}_precision"] = m[f"{kind}_right"] / m[f"{kind}_called"] if m[f"{kind}_called"] else None
        secs = sorted(m.pop("seconds"))
        m["median_seconds"] = secs[len(secs) // 2] if secs else None
    return by_model


def render(summary: dict) -> str:
    pct = rev._pct
    lines = []
    for model, m in summary.items():
        lines.append(f"## {model}\n")
        lines.append(
            f"{m['runs']} checks, {m['errors']} without an answer, median {m['median_seconds']} s each. "
            f"Clean cases: a false alarm in {m['clean_alarms']} of {m['clean_runs']}.\n"
        )
        lines.append("| | Seeded | Found | Recall | Called | Right | Precision |")
        lines.append("|---|---|---|---|---|---|---|")
        for kind, label in (("unmet", "Unmet criteria"), ("unrelated", "Unrelated changes")):
            lines.append(f"| {label} | {m[f'{kind}_seeded']} | {m[f'{kind}_found']} | {pct(m[f'{kind}_recall'])} | "
                         f"{m[f'{kind}_called']} | {m[f'{kind}_right']} | {pct(m[f'{kind}_precision'])} |")  # fmt: skip
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="the cases")
    run = sub.add_parser("run", help="check every case with each model, and report")
    run.add_argument("--models", default=ai.INTENT, help="router aliases, comma-separated")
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
            print(f"{case.name:26} {'clean ' if case.clean else 'seeded'}  {case.description}")
        return 0
    if args.command == "report":
        summary = summarize(rev.read_records(args.out))
        print(json.dumps(summary, indent=2) if args.json else render(summary))
        return 0

    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c.name in wanted]
    models = args.models.split(",")
    out = args.out or rev.RESULTS / f"intent-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    done = {(r["case"], r["model"], r["run"]) for r in rev.read_records(out)}
    with (out / "runs.jsonl").open("a", encoding="utf-8", newline="\n") as log:
        for n in range(args.runs):
            for case in cases:
                for model in models[n % len(models) :] + models[: n % len(models)]:
                    if (case.name, model, n) in done:
                        continue
                    record = {**check_case(case, model, args.router), "run": n}
                    log.write(json.dumps(record) + "\n")
                    log.flush()
                    status = record["error"] or f"criteria {record['statuses']}, {record['unrelated_called']} unrelated"
                    print(f"[{n + 1}/{args.runs}] {case.name} on {model}: {status}", file=sys.stderr)
    summary = summarize(rev.read_records(out))
    (out / "report.md").write_bytes(render(summary).encode("utf-8"))
    print(json.dumps(summary, indent=2) if args.json else render(summary))
    print(f"results: {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

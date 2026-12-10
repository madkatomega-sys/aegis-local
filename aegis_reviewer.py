"""The reviewer before a pull request (R2 in docs/PLAN.md): a model reads a change, under rules.

`aegis.py review` runs the deterministic checks first (services/sandboxes/code-worker/review.py).
If nothing blocks, this module asks a local model, through the router's `aegis-reviewer` alias,
for findings under a JSON schema (config/router.yaml), against the rules in config/review.toml
and the reviewed repository's REVIEW.md. Then code, not the model, decides what is shown:

- a finding whose lines aren't in the diff is dropped, as is one under a rule that is off, a
  duplicate that names no existing function, and a missing failure path with no failing input;
- a finding that claims behaviour gets a test, written by a second call (`aegis-review-test`)
  and run in the code worker (review_context.confirm). It is marked confirmed only if the test
  passes on the change and fails before it.

Only a confirmed finding fails the review. The rest are for the person to judge.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent
WORKER = ROOT / "services" / "sandboxes" / "code-worker"
RULES_FILE = ROOT / "config" / "review.toml"
ROUTER = "http://127.0.0.1:4000"
REVIEWER = "aegis-reviewer"
TEST_WRITER = "aegis-review-test"
MAX_CONFIRMED = 3  # tests per review: each is a model call and two test runs
TIMEOUT = 600


def worker_module(name: str) -> ModuleType:
    """One of the code worker's modules (review, review_context), loaded on the host."""
    key = f"aegis_worker_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, WORKER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module  # dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


@dataclass
class Rule:
    name: str
    on: bool
    text: str


def max_rounds(path: Path = RULES_FILE) -> int:
    """How many reviews one change gets before `aegis.py review` hands it to a person (R6)."""
    value = tomllib.loads(path.read_text(encoding="utf-8")).get("max_rounds", 3)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{path.name}: max_rounds must be a whole number, 0 for no limit")
    return value


def load_rules(path: Path = RULES_FILE) -> dict[str, Rule]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {name: Rule(name, bool(r.get("on", True)), " ".join(r["text"].split())) for name, r in data["rules"].items()}


def active_rules(rules: dict[str, Rule], enable: tuple[str, ...] = (), disable: tuple[str, ...] = ()) -> list[str]:
    """The rules on for this repository: the defaults, with its .aegis-review.toml's changes."""
    return [name for name, rule in rules.items() if (rule.on or name in enable) and name not in disable]


@dataclass
class ModelFinding:
    path: str
    line_start: int
    line_end: int
    rule: str
    severity: str
    evidence: str
    explanation: str
    failure_case: str = ""
    verdict: str = ""  # confirmed, unconfirmed, also before the change, or "" (no claim, or not tested)
    test: str = ""


@dataclass
class Review:
    model: str
    findings: list[ModelFinding] = field(default_factory=list)
    dropped: list[tuple[ModelFinding, str]] = field(default_factory=list)
    notes: str = ""
    seconds: float = 0.0
    error: str = ""
    followups: list[ModelFinding] = field(default_factory=list)  # low findings: for later, not this change


def set_aside(review: Review) -> None:
    """Move the low-severity findings no test confirmed to the follow-ups: they are worth doing, but
    not in this change ("while I'm here"). A confirmed one stays: a test showed the change breaks."""
    later = [f for f in review.findings if f.severity == "low" and f.verdict != "confirmed"]
    review.findings = [f for f in review.findings if f not in later]
    review.followups.extend(later)


# -- the review loop (R6) ------------------------------------------------------------------------------


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def next_round(state: Path, key: str, new_loop: bool = False) -> int:
    """Count one more review of the change named `key` (a repository and branch, or the sandbox) and
    return its number. `new_loop` starts the count afresh. The count lives outside the reviewed
    repository, so the agent being reviewed can't reset it by editing files."""
    loops = _read_json(state)
    entry = loops.get(key) if isinstance(loops.get(key), dict) else {}
    rounds = 0 if new_loop else entry.get("rounds", 0)
    rounds = (rounds if isinstance(rounds, int) and not isinstance(rounds, bool) and rounds >= 0 else 0) + 1
    loops[key] = {**entry, "rounds": rounds, "last": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _write(state, json.dumps(loops, indent=2, sort_keys=True) + "\n")
    return rounds


def save_followups(state: Path, checklist: Path, key: str, findings: list[ModelFinding]) -> int:
    """Add findings to the change's follow-up list, leaving out ones it has (same file, rule and code),
    and rewrite the checklist a person reads. Returns how many were new."""
    loops = _read_json(state)
    entry = loops.get(key) if isinstance(loops.get(key), dict) else {}
    kept = [x for x in entry.get("followups", []) if isinstance(x, dict)]
    seen = {(x.get("path"), x.get("rule"), x.get("evidence")) for x in kept}
    added = 0
    for f in findings:
        item = {
            "path": f.path,
            "line": f.line_start,
            "rule": f.rule,
            "evidence": " ".join(f.evidence.split())[:160],
            "explanation": " ".join(f.explanation.split()),
        }
        if (item["path"], item["rule"], item["evidence"]) not in seen:
            seen.add((item["path"], item["rule"], item["evidence"]))
            kept.append(item)
            added += 1
    if added:
        loops[key] = {**entry, "followups": kept}
        _write(state, json.dumps(loops, indent=2, sort_keys=True) + "\n")
        _write(checklist, checklist_text(loops))
    return added


def checklist_text(loops: dict[str, Any]) -> str:
    lines = ["# Review follow-ups", "", "Found by `aegis.py review` and left out of the change they were found in.", ""]
    for key in sorted(loops):
        items = loops[key].get("followups", []) if isinstance(loops[key], dict) else []
        if items:
            lines.append(f"## {key}")
            lines.append("")
            for x in items:
                code = f" (`{x['evidence']}`)" if x.get("evidence") else ""
                lines.append(f"- [ ] `{x['path']}:{x['line']}` {x['rule']}: {x['explanation']}{code}")
            lines.append("")
    return "\n".join(lines)


# -- the prompt ----------------------------------------------------------------------------------------

SYSTEM = """You are the reviewer: a skeptical principal engineer reading a change before it becomes a \
pull request. You find problems a person would want fixed before spending attention on the change. \
You don't fix them, praise the change, or comment on style, naming or formatting.

Report only these, and only in lines the diff shows (the numbers on the left are new-file lines; \
removed lines have none):
{rules}

Rules for findings:
- path is the file as the diff names it; line_start and line_end are new-file lines from the diff.
- evidence is the exact code, copied from the diff.
- failure_case is the input or situation that makes the code misbehave, when the finding claims \
behaviour; otherwise empty.
- severity is high or medium for what should be fixed before the pull request, low for what can wait \
(an improvement while you're here, or a problem the change didn't introduce).
- Fewer findings are better than doubtful ones. A clean change has none: then findings is empty.
- Write notes first: what the change does and what you checked."""

HOUSE = """
- house-rule: a rule from the repository's REVIEW.md, below. Quote the rule in explanation.

The repository's REVIEW.md:
{review_md}"""


def system_prompt(rules: dict[str, Rule], active: list[str], review_md: str) -> str:
    lines = "\n".join(f"- {name}: {rules[name].text}" for name in active)
    if review_md.strip():
        lines += HOUSE.format(review_md=review_md.strip())
    return SYSTEM.format(rules=lines)


def user_prompt(bundle: dict[str, Any]) -> str:
    parts = ["The change, numbered with new-file lines:", bundle["numbered"]]
    if bundle.get("files"):
        parts.append("\nThe changed files as they are after the change:")
        for path, text in bundle["files"].items():
            parts.append(f"--- {path}\n{text}")
    if bundle.get("symbols"):
        parts.append("\nAn index of the repository's existing code (path:line, then its signature and docstring):")
        parts.append("\n".join(bundle["symbols"]))
    return "\n".join(parts)


# -- calling the model ---------------------------------------------------------------------------------


def chat(model: str, system: str, user: str, router: str = ROUTER, timeout: float = TIMEOUT) -> dict[str, Any]:
    body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    request = urllib.request.Request(
        f"{router}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        reply = json.loads(response.read())
    return json.loads(reply["choices"][0]["message"]["content"])


def _overlaps(start: int, end: int, ranges: list[list[int]] | list[tuple[int, int]]) -> bool:
    return any(start <= b and end >= a for a, b in ranges)


_SYMBOL = re.compile(r"^\S+:\d+ (?:def|class) (?:\w+\.)?(\w+)")


def existing_names(bundle: dict[str, Any]) -> set[str]:
    """The names in the index of code that was there before the change."""
    return {m.group(1) for line in bundle.get("symbols", []) if (m := _SYMBOL.match(line))}


def ungrounded(f: ModelFinding, names: set[str]) -> str:
    """Why a finding makes a claim it doesn't back, or "": a duplicate must name what it duplicates,
    and a missing failure path must say what input fails."""
    if f.rule == "duplicated-logic":
        said = f"{f.explanation} {f.evidence}"
        if not any(re.search(rf"\b{re.escape(n)}\b", said) for n in names):
            return "it names no function that was already there"
    if f.rule == "missing-failure-path" and not f.failure_case.strip():
        return "it gives no failing input"
    return ""


def sift(raw: dict[str, Any], bundle: dict[str, Any], active: list[str]) -> tuple[list[ModelFinding], list]:
    """The findings worth showing, and the dropped ones with why."""
    allowed = set(active) | ({"house-rule"} if bundle.get("review_md", "").strip() else set())
    names = existing_names(bundle)
    kept: list[ModelFinding] = []
    dropped: list[tuple[ModelFinding, str]] = []
    seen = set()
    for item in raw.get("findings", []):
        f = ModelFinding(
            **{k: item.get(k, "") for k in ModelFinding.__dataclass_fields__ if k not in ("verdict", "test")}
        )
        f.path = f.path.strip().removeprefix("b/").removeprefix("./")
        f.line_start, f.line_end = sorted((int(f.line_start or 0), int(f.line_end or 0)))
        ranges = bundle["anchors"].get(f.path)
        if f.rule not in allowed:
            dropped.append((f, f"rule {f.rule} is off"))
        elif not ranges:
            dropped.append((f, f"{f.path} isn't in the diff"))
        elif not _overlaps(f.line_start, f.line_end, ranges):
            dropped.append((f, f"lines {f.line_start}-{f.line_end} aren't in the diff"))
        elif why := ungrounded(f, names):
            dropped.append((f, why))
        elif (f.path, f.line_start, f.rule) in seen:
            dropped.append((f, "a repeat"))
        else:
            seen.add((f.path, f.line_start, f.rule))
            kept.append(f)
    return kept, dropped


def run_review(
    bundle: dict[str, Any], active: list[str], rules: dict[str, Rule], model: str = REVIEWER, router: str = ROUTER
) -> Review:
    review = Review(model=model)
    start = time.monotonic()
    try:
        raw = chat(model, system_prompt(rules, active, bundle.get("review_md", "")), user_prompt(bundle), router)
    except (OSError, urllib.error.URLError, ValueError, KeyError) as exc:
        review.error = f"the reviewer didn't answer ({exc}); is the stack up with its models?"
        return review
    review.seconds = time.monotonic() - start
    review.notes = str(raw.get("notes", ""))
    review.findings, review.dropped = sift(raw, bundle, active)
    return review


TEST_SYSTEM = """You are the verifier. A reviewer claims the changed code misbehaves. Write one pytest file \
that PASSES only if the claim is true of the code as it is now: it calls the code with the failing \
input and asserts the bad behaviour (for example `with pytest.raises(ZeroDivisionError): mean([])`, \
or `assert refund(100, 150) < 0`). It must not pass if the code were fixed. The file is written at \
the repository root and run with pytest there, so import modules by their path from the root. Use \
only the standard library, pytest and the repository's own code. If no test can show the claim, \
set possible to false and leave test empty."""


def write_test(finding: ModelFinding, bundle: dict[str, Any], router: str = ROUTER) -> str:
    source = bundle.get("files", {}).get(finding.path, "")
    user = (
        f"The claim ({finding.rule}) about {finding.path} lines {finding.line_start}-{finding.line_end}:\n"
        f"{finding.explanation}\nFailing input or situation: {finding.failure_case}\n"
        f"The code: {finding.evidence}\n\n--- {finding.path} after the change\n{source}"
    )
    try:
        raw = chat(TEST_WRITER, TEST_SYSTEM, user, router)
    except (OSError, urllib.error.URLError, ValueError, KeyError):
        return ""
    return str(raw.get("test", "")) if raw.get("possible") else ""


def testable(review: Review) -> list[ModelFinding]:
    """The findings to test: those that claim behaviour in Python code, most severe first."""
    order = {"high": 0, "medium": 1, "low": 2}
    claims = [f for f in review.findings if f.failure_case.strip() and f.path.endswith(".py")]
    return sorted(claims, key=lambda f: order.get(f.severity, 3))[:MAX_CONFIRMED]


# -- reporting -----------------------------------------------------------------------------------------


def report(review: Review) -> str:
    if review.error:
        return f"reviewer: {review.error}"
    confirmed = sum(f.verdict == "confirmed" for f in review.findings)
    head = f"reviewer ({review.model}, {review.seconds:.0f} s): {len(review.findings)} finding(s)"
    head += f", {confirmed} confirmed by a test" if confirmed else ""
    head += (
        f"; {len(review.dropped)} dropped (not on the diff's lines, or a rule that is off)" if review.dropped else ""
    )
    lines = [head]
    for f in review.findings:
        lines.extend(_finding_lines(f))
    if review.followups:
        lines.append(f"follow-ups, for later and not this change ({len(review.followups)}):")
        for f in review.followups:
            lines.extend("  " + line for line in _finding_lines(f))
    return "\n".join(lines)


def _finding_lines(f: ModelFinding) -> list[str]:
    where = f"{f.path}:{f.line_start}" + (f"-{f.line_end}" if f.line_end != f.line_start else "")
    mark = f" [{f.verdict}]" if f.verdict else ""
    lines = [f"[{f.severity}] {f.rule} at {where}{mark}: {f.explanation}"]
    if f.evidence:
        lines.append(f"    {f.evidence.strip()[:200]}")
    if f.failure_case:
        lines.append(f"    fails on: {f.failure_case}")
    return lines


def as_json(review: Review) -> dict[str, Any]:
    return {
        "model": review.model,
        "seconds": round(review.seconds, 1),
        "error": review.error,
        "findings": [asdict(f) for f in review.findings],
        "followups": [asdict(f) for f in review.followups],
        "dropped": [{**asdict(f), "why": why} for f, why in review.dropped],
    }

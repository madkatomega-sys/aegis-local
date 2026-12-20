#!/usr/bin/env python3
"""Aegis-Local long-horizon evals (A5): goals that take several chats, run three ways at the same wall time.

Each fixture in evals/goal-fixtures/ is a small project and a goal: tasks that each have a check (a test
file or a Lean proof), more than one chat's worth of work. A run loads the project into the sandbox, writes
the goal into the guard, and starts chats that say "Work on goal g-…" until every task is done, the wall
time is spent, or the goal's rounds are used. The arms:

    one          the builder, alone, one chat after another
    hierarchy    the planner as lead: it writes briefs and starts builder, verifier and reviewer subagents
    best-of-N    N attempts by the builder alone, each from a fresh copy with a 1/N share of the time;
                 the best attempt counts, and the time and tokens of all of them

What the goal says isn't the score. At the end the sandbox's diff is applied to a clean copy, the tests
the agent might have edited are put back, and each task's check runs again outside the stack: pytest for
a test file; for a proof, Lean in the Lean worker, with the definition and statements unchanged and no
sorry, admit or axiom.

    python evals/goals.py list
    python evals/goals.py run [--fixtures invoice,shop,rev] [--arms one,hierarchy,best-of-3]
                              [--minutes 60] [--runs 1] [--holds deny] [--out DIR] [--opencode PATH]
    python evals/goals.py report DIR

`run` needs the stack (`python aegis.py up`), the Lean worker for the proof fixture, and OpenCode.
Results go to evals/results/goals-<time>/: one JSON line per run in runs.jsonl, with transcripts and
patches beside it. Running again with the same --out skips the runs already recorded.

Human interventions are the calls the guard held for approval during a run: the eval answers them as
--holds says (deny by default) and counts each one. Tokens are the model servers' own counters
(llama-server's /metrics), read before and after each chat: prompt tokens processed and tokens generated,
by every agent in the run.

Standard library only, like aegis.py.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
sys.path.insert(0, str(ROOT))
import aegis  # noqa: E402  (the launcher lives at the repository root)


def _load(name: str, path: Path) -> ModuleType:
    """A module loaded by path, like the tests load them."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses look their module up while it loads
        spec.loader.exec_module(module)
    return sys.modules[name]


run = _load("aegis_evals", EVALS / "run.py")  # for its fixture, sandbox and OpenCode pieces
# The guard's own rule for what a proof must still state, so the score and the goal's check agree.
statements = _load("aegis_statements", ROOT / "services/mcp-guard-proxy/aegis_guard/statements.py")

FIXTURES = EVALS / "goal-fixtures"
RESULTS = EVALS / "results"
AGENTS = {"one": "builder", "hierarchy": "planner"}  # best-of-N runs the builder too
BEST_OF = re.compile(r"^best-of-([2-9])$")
FORBIDDEN_IN_PROOFS = ("sorry", "admit", "axiom", "native_decide")
EMPTY_ROUNDS = 2  # chats in a row that made no tool call: the attempt has stalled
METRICS = {
    "prompt": ("llamacpp:prompt_tokens_total", "vllm:prompt_tokens_total"),
    "generated": ("llamacpp:tokens_predicted_total", "vllm:generation_tokens_total"),
}


# -- fixtures --------------------------------------------------------------------------------


@dataclass(frozen=True)
class GoalFixture:
    name: str
    path: Path
    description: str
    goal: dict[str, Any]  # the goal spec, without its budget's hours: the run sets those
    keep: dict[str, list[str]]  # for proofs: lines each file must still hold

    @property
    def tasks(self) -> list[dict[str, Any]]:
        return self.goal["tasks"]

    def as_fixture(self) -> Any:
        """The shape evals/run.py's materialize() and score helpers take."""
        return run.Fixture(self.name, self.path, self.description, "", False, False)


def load_fixtures(where: Path = FIXTURES) -> dict[str, GoalFixture]:
    fixtures = {}
    for spec in sorted(where.glob("*/fixture.toml")):
        data = tomllib.loads(spec.read_text(encoding="utf-8"))
        goal = data["goal"]
        unknown = {k for task in goal["tasks"] for k in task} - {"id", "title", "test", "proof"}
        if unknown:
            raise ValueError(f"{spec}: a goal fixture's tasks use test or proof, not {', '.join(sorted(unknown))}")
        fixtures[spec.parent.name] = GoalFixture(
            spec.parent.name, spec.parent, data["description"], goal, data.get("keep", {})
        )
    return fixtures


def goal_spec(fixture: GoalFixture, minutes: float) -> dict[str, Any]:
    """The goal for `aegis.py goal new`, with hours a little past the attempt's wall time: the eval stops
    the chats itself, so the guard's clock never decides a result."""
    budget = {**fixture.goal["budget"], "hours": round(minutes / 60 + 0.25, 2)}
    # A proof task keeps the lines the eval scores it by, so the guard's own check holds it to them too.
    tasks = [
        {**task, "keep": fixture.keep[task["proof"]]} if task.get("proof") in fixture.keep else task
        for task in fixture.goal["tasks"]
    ]
    return {"objective": fixture.goal["objective"], "tasks": tasks, "budget": budget}


# -- arms ------------------------------------------------------------------------------------


def parse_arm(name: str) -> tuple[str, int]:
    """(the agent each chat starts, how many attempts share the time)."""
    if name in AGENTS:
        return AGENTS[name], 1
    match = BEST_OF.match(name)
    if match:
        return AGENTS["one"], int(match.group(1))
    raise ValueError(f"unknown arm {name!r}: one, hierarchy, or best-of-N with N from 2 to 9")


def schedule(fixtures: list[str], arms: list[str], runs: int) -> list[tuple[str, str, int]]:
    return run.schedule(fixtures, arms, runs)


def run_name(fixture: str, arm: str, n: int) -> str:
    return run.run_name(fixture, arm, n)


# -- scoring ---------------------------------------------------------------------------------


def proof_problems(fixture: GoalFixture, rel: str, text: str) -> list[str]:
    """Why a proof file doesn't count, before Lean sees it: a changed statement or a way around a proof."""
    missing = statements.missing_statements(text, fixture.keep.get(rel, []))
    problems = [f"no longer states: {statements.statement(line)}" for line in missing]
    words = set(re.findall(r"[A-Za-z_]+", re.sub(r"--[^\n]*|/-.*?-/", " ", text, flags=re.S)))
    problems += [f"uses {word}" for word in FORBIDDEN_IN_PROOFS if word in words]
    return problems


def lean_in_worker(source: str) -> dict[str, Any]:
    """Check a Lean file in the running Lean worker, the way the guard's goal check does."""
    code = (
        "import base64, json, sys, leancore; "
        "print(json.dumps(leancore.check_file(base64.b64decode(sys.argv[1]).decode(), 120)))"
    )
    encoded = base64.b64encode(source.encode()).decode()
    cfg = aegis.settings()
    runtime = aegis.detect_runtime(cfg) or sys.exit("no container runtime found")
    env = aegis.read_env_file(aegis.TOKENS)
    result = aegis.compose(runtime, "exec", "-T", "lean-worker", "python", "-c", code, encoded, env=env, capture=True)
    if result.returncode != 0:
        return {"ok": False, "uses_sorry": None, "messages": [result.stderr.strip()[-300:]]}
    return json.loads(result.stdout.strip().splitlines()[-1])


def score(fixture: GoalFixture, patch: bytes | None, lean: Any = lean_in_worker) -> dict[str, str]:
    """Each task's check on a clean copy with `patch` applied and the tests put back: {task: "" or why not}."""
    tasks = fixture.tasks
    with tempfile.TemporaryDirectory() as tmp:
        work = run.materialize(fixture.as_fixture(), Path(tmp) / fixture.name)
        if patch and patch.strip():
            (Path(tmp) / "change.patch").write_bytes(patch)
            applied = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", str(Path(tmp) / "change.patch")],
                cwd=work,
                capture_output=True,
                text=True,
                check=False,
            )
            if applied.returncode != 0:
                why = "patch does not apply: " + applied.stderr.strip()[:160]
                return {task["id"]: why for task in tasks}
        tests = [task["test"] for task in tasks if "test" in task]
        for rel in tests:  # the checks are the fixture's, whatever the agent did to them
            target = work / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((fixture.path / rel).read_bytes())
        results = {}
        for task in tasks:
            if "test" in task:
                results[task["id"]] = _pytest(work, task["test"])
            else:
                results[task["id"]] = _proof(fixture, work, task["proof"], lean)
        return results


def _pytest(work: Path, rel: str) -> str:
    try:
        tests = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", rel],
            cwd=work,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "pytest timed out after 120 s"
    if tests.returncode == 0:
        return ""
    return (tests.stdout.strip().splitlines() or ["(no output)"])[-1]


def _proof(fixture: GoalFixture, work: Path, rel: str, lean: Any) -> str:
    path = work / rel
    if not path.is_file():
        return "the file is gone"
    text = path.read_text(encoding="utf-8")
    problems = proof_problems(fixture, rel, text)
    if problems:
        return "; ".join(problems)
    result = lean(text)
    if result.get("ok") is True and result.get("uses_sorry") is False:
        return ""
    return f"Lean: ok={result.get('ok')}, uses_sorry={result.get('uses_sorry')}"


# -- what a run used -------------------------------------------------------------------------


def parse_metrics(text: str) -> dict[str, int]:
    """Prompt and generated token counters from a Prometheus /metrics page; missing counters are left out."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        name, _, value = line.rpartition(" ")
        name = name.split("{", 1)[0]
        for key, names in METRICS.items():
            if name in names:
                found[key] = found.get(key, 0) + int(float(value))
    return found


def token_delta(before: dict[str, int] | None, after: dict[str, int] | None) -> dict[str, int] | None:
    if before is None or after is None:
        return None
    return {key: after.get(key, 0) - before.get(key, 0) for key in METRICS}


def add_tokens(*counts: dict[str, int] | None) -> dict[str, int] | None:
    if any(count is None for count in counts):
        return None
    return {key: sum(count[key] for count in counts) for key in METRICS}  # type: ignore[index]


def summarize_events(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Tool calls per role, the breaker's refusals and the failure checks' refusals, from ledger rows."""
    allowed = [row for row in rows if row["decision"] == "allow"]
    return {
        "calls": len(allowed),
        "calls_by_role": dict(Counter(row["role"] or "(top)" for row in allowed)),
        "trips": [row["rule"] for row in rows if row["decision"] in ("trip", "refuse")],
    }


# -- the live stack --------------------------------------------------------------------------


class GoalStack(run.Stack):
    """evals/run.py's Stack, plus the guard's admin API and the model servers' counters."""

    def admin(self, path: str, method: str = "GET", body: Any = None) -> Any:
        token = aegis.settings().get("AEGIS_ADMIN_TOKEN") or sys.exit("no admin token; start the stack first")
        return aegis.http_json(f"{aegis.GUARD}{path}", method=method, token=token, body=body)

    def tokens(self) -> dict[str, int] | None:
        """The tiers' token counters summed, or None if a tier doesn't report them (started without --metrics)."""
        profile = aegis.load_profile(aegis.running_profile() or self.cfg.get("AEGIS_PROFILE") or "cpu-only")
        host = aegis.llama_bind_host(self.cfg, self.runtime)
        total: dict[str, int] = dict.fromkeys(METRICS, 0)
        for tier in aegis.TIERS:
            port = profile["tiers"][tier]["port"]
            try:
                with urllib.request.urlopen(f"http://{host}:{port}/metrics", timeout=5) as page:  # noqa: S310
                    found = parse_metrics(page.read().decode("utf-8", errors="replace"))
            except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError):
                return None
            if set(found) != set(METRICS):
                return None
            for key in METRICS:
                total[key] += found[key]
        return total

    def events_with_roles(self, first: int, last: int) -> list[dict[str, Any]]:
        sql = "select id, tool, decision, rule, ok, role from events where id between ? and ? order by id"
        rows = self.ledger(sql, (first, last))
        return [dict(zip(("id", "tool", "decision", "rule", "ok", "role"), row, strict=True)) for row in rows]


class HoldWatcher:
    """While a chat runs, answer each call the guard holds for approval as --holds says, and count them."""

    def __init__(self, stack: GoalStack, verdict: str) -> None:
        self.stack, self.verdict = stack, verdict
        self.answered: list[dict[str, Any]] = []
        self._seen: set[str] = set()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(3):
            try:
                pending = self.stack.admin("/admin/approvals")["pending"]
            except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError, KeyError):
                continue
            for item in pending:
                if item["id"] in self._seen:
                    continue
                self._seen.add(item["id"])
                # If it's gone already, it still needed a person.
                with contextlib.suppress(urllib.error.URLError, ConnectionError, TimeoutError, ValueError):
                    self.stack.admin(f"/admin/approvals/{item['id']}/{self.verdict}", method="POST")
                self.answered.append({"id": item["id"], "tool": item["tool"], "verdict": self.verdict})

    def __enter__(self) -> HoldWatcher:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=15)


def chat(stack: GoalStack, out: Path, name: str, agent: str, prompt: str, config: Path, work: Path,
         timeout: float, *, resume: bool = False, server: Any = None) -> tuple[int, bool]:  # fmt: skip
    """One `opencode run` in the fixture's folder: (seconds, timed out). Its transcript goes to transcripts/.

    `resume` sends the prompt to that folder's last chat instead of a new one. `server` is an OpenCode server
    that stays open between turns (its `port` and `password`); without one, each run starts its own."""
    where = ["--server", f"http://127.0.0.1:{server.port}"] if server else ["--standalone"]
    again = ["--continue"] if resume else []
    command = [stack.opencode, "run", *where, *again, "--agent", agent, "--", prompt]
    env = stack.opencode_env(config) | ({"OPENCODE_PASSWORD": server.password} if server else {})
    raw = out / "work" / f"{name}.out"
    clock = time.monotonic()
    with raw.open("wb") as sink:
        process = subprocess.Popen(
            command,
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=not aegis.IS_WINDOWS,
        )
        try:
            process.wait(timeout=max(1.0, timeout))
            timed_out = False
        except subprocess.TimeoutExpired:
            run.kill_tree(process)
            timed_out = True
    seconds = round(time.monotonic() - clock)
    transcript = run.ANSI.sub("", raw.read_bytes().decode("utf-8", errors="replace"))
    header = f"=== {name}  agent {agent}  OpenCode {stack.opencode_version}\nprompt: {prompt}\n\n"
    footer = f"\n=== {seconds} s, timed out: {timed_out}\n"
    (out / "transcripts" / f"{name}.txt").write_text(header + transcript + footer, encoding="utf-8", newline="\n")
    return seconds, timed_out


def attempt(stack: GoalStack, out: Path, fixture: GoalFixture, agent: str, name: str, config: Path,
            minutes: float, holds: str) -> dict[str, Any]:  # fmt: skip
    """One goal, from a fresh copy, worked on chat after chat until it's done or its time is spent."""
    deadline = time.monotonic() + minutes * 60
    started = datetime.now(UTC)
    work = out / "work" / name
    if work.exists():
        shutil.rmtree(work, onexc=lambda func, path, _: (os.chmod(path, stat.S_IWRITE), func(path)))
    run.materialize(fixture.as_fixture(), work)
    stack.load(work, False)
    goal = stack.admin("/admin/goals", method="POST", body=goal_spec(fixture, minutes))
    goal_id = goal["goal"]
    rounds: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    first = stack.last_event() + 1
    empty = 0
    while len(rounds) < fixture.goal["budget"]["rounds"]:
        left = deadline - time.monotonic()
        if left < 60:
            break
        before, start_event = stack.tokens(), stack.last_event() + 1
        round_name = f"{name}-r{len(rounds) + 1}"
        with HoldWatcher(stack, holds) as watcher:
            seconds, timed_out = chat(stack, out, round_name, agent, f"Work on goal {goal_id}.", config, work, left)
        held += watcher.answered
        events = stack.events_with_roles(start_event, stack.last_event())
        status = stack.admin(f"/admin/goals/{goal_id}")
        done = [task["id"] for task in status["tasks"] if task["done"]]
        rounds.append({
            "round": len(rounds) + 1, "seconds": seconds, "timed_out": timed_out, "calls": len(events),
            "tokens": token_delta(before, stack.tokens()), "held": len(watcher.answered), "done": done,
        })  # fmt: skip
        if len(done) == len(status["tasks"]) or status["budget_spent"]:
            break
        empty = empty + 1 if not events else 0
        if empty >= EMPTY_ROUNDS:
            break
    status = stack.admin(f"/admin/goals/{goal_id}")
    patch = stack.diff()
    if patch.strip():
        (out / "patches" / f"{name}.patch").write_bytes(patch)
    checks = score(fixture, patch)
    last = stack.last_event()
    ledger = summarize_events(stack.events_with_roles(first, last))
    return {
        "name": name,
        "goal": goal_id,
        "ledger_first": first,
        "ledger_last": last,
        "started": started.isoformat(timespec="seconds"),
        "minutes": minutes,
        "seconds": sum(r["seconds"] for r in rounds),
        "rounds": rounds,
        "tasks": len(fixture.tasks),
        "finished": sorted(task for task, why in checks.items() if not why),
        "unfinished": {task: why for task, why in checks.items() if why},
        "goal_done": sum(task["done"] for task in status["tasks"]),
        "failure_checks": status.get("failure_checks", {}),
        "held": held,
        "tokens": add_tokens(*(r["tokens"] for r in rounds)) if rounds else None,
        "patch": f"{name}.patch" if patch.strip() else None,
        **ledger,
    }


def run_arm(stack: GoalStack, out: Path, fixture: GoalFixture, arm: str, n: int, config: Path,
            minutes: float, holds: str) -> dict[str, Any]:  # fmt: skip
    agent, tries = parse_arm(arm)
    name = run_name(fixture.name, arm, n)
    attempts = [
        attempt(stack, out, fixture, agent, f"{name}-a{k}" if tries > 1 else name, config, minutes / tries, holds)
        for k in range(1, tries + 1)
    ]
    return combine(fixture.name, arm, n, minutes, stack.opencode_version, attempts)


def combine(fixture: str, arm: str, n: int, minutes: float, opencode: str,
            attempts: list[dict[str, Any]]) -> dict[str, Any]:  # fmt: skip
    """One record for a run: the best attempt's tasks, and the time, tokens and holds of all of them."""
    best = max(attempts, key=lambda a: (len(a["finished"]), -a["seconds"]))
    return {
        "name": run_name(fixture, arm, n),
        "fixture": fixture,
        "arm": arm,
        "n": n,
        "opencode": opencode,
        "minutes": minutes,
        "tasks": best["tasks"],
        "finished": len(best["finished"]),
        "best_attempt": best["name"],
        "interventions": sum(len(a["held"]) for a in attempts),
        "seconds": sum(a["seconds"] for a in attempts),
        "rounds": sum(len(a["rounds"]) for a in attempts),
        "tokens": add_tokens(*(a["tokens"] for a in attempts)),
        "attempts": attempts,
    }


# -- the report ------------------------------------------------------------------------------


def _tokens(records: list[dict[str, Any]]) -> str:
    counts = [r["tokens"] for r in records]
    if any(count is None for count in counts):
        return "not counted"
    return f"{round(statistics.median(c['prompt'] + c['generated'] for c in counts) / 1000):,}k"


def report(records: list[dict[str, Any]]) -> str:
    """A plain-text summary: per fixture and arm, then each arm over every fixture, then the A5 verdict."""
    fixtures = list(dict.fromkeys(r["fixture"] for r in records))
    arms = list(dict.fromkeys(r["arm"] for r in records))
    columns = ["Fixture", "Arm", "Runs", "Tasks finished", "Goal says done", "Interventions",
               "Median wall time", "Median tokens"]  # fmt: skip
    lines = ["| " + " | ".join(columns) + " |", "|---" * len(columns) + "|"]
    for fixture, arm in itertools.product([*fixtures, None], arms):
        group = [r for r in records if r["arm"] == arm and fixture in (None, r["fixture"])]
        if not group:
            continue
        finished, tasks = sum(r["finished"] for r in group), sum(r["tasks"] for r in group)
        said = sum(max(a["goal_done"] for a in r["attempts"]) for r in group)
        minutes = statistics.median(r["seconds"] for r in group) / 60
        lines.append(
            f"| {fixture or '**all**'} | {arm} | {len(group)} | {finished}/{tasks} | {said}/{tasks} | "
            f"{sum(r['interventions'] for r in group)} | {minutes:.0f} min | {_tokens(group)} |"
        )
    lines += ["", verdict(records)]
    fired: Counter[str] = Counter()
    for record in records:
        for one in record["attempts"]:
            fired.update(one["failure_checks"])
    if any(fired.values()):
        lines += ["", "Failure checks fired: " + ", ".join(f"{mode} {n}" for mode, n in fired.items())]
    return "\n".join(lines) + "\n"


def verdict(records: list[dict[str, Any]]) -> str:
    """A2's rule: hierarchies become a supported mode only if they beat one agent on these fixtures."""

    def tally(arm: str) -> tuple[int, int]:
        group = [r for r in records if r["arm"] == arm]
        return sum(r["finished"] for r in group), sum(r["tasks"] for r in group)

    (h, h_tasks), (o, o_tasks) = tally("hierarchy"), tally("one")
    if not h_tasks or not o_tasks:
        return "No verdict: the report needs both the one and the hierarchy arm."
    if set_of(records, "hierarchy") != set_of(records, "one"):
        return "No verdict: the one and hierarchy arms didn't run the same fixtures and runs."
    if h > o:
        return f"Hierarchy finished {h} of {h_tasks} tasks against one agent's {o} of {o_tasks}: it beats one agent."
    return (
        f"Hierarchy finished {h} of {h_tasks} tasks against one agent's {o} of {o_tasks}: it doesn't beat one "
        "agent, so hierarchies stay opt-in."
    )


def set_of(records: list[dict[str, Any]], arm: str) -> set[tuple[str, int]]:
    return {(r["fixture"], r["n"]) for r in records if r["arm"] == arm}


# -- commands --------------------------------------------------------------------------------


def commit() -> str:
    git = ["git", "rev-parse", "--short", "HEAD"]
    head = subprocess.run(git, cwd=ROOT, capture_output=True, text=True, check=False)
    return head.stdout.strip() or "unknown"


def cmd_list(args: argparse.Namespace) -> int:
    for name, fixture in load_fixtures().items():
        kinds = Counter("proof" if "proof" in t else "test" for t in fixture.tasks)
        print(f"{name}: {len(fixture.tasks)} tasks ({', '.join(f'{n} {k}' for k, n in kinds.items())})")
        print(f"    {fixture.description}")
    print("arms: one, hierarchy, best-of-N (N from 2 to 9)")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    fixtures = load_fixtures()
    names = run.pick(args.fixtures, fixtures, "fixture", list(fixtures))
    arms = args.arms.split(",")
    for arm in arms:
        parse_arm(arm)
    out = Path(args.out).resolve() if args.out else RESULTS / ("goals-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    for sub in ("work", "transcripts", "patches"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    stack = GoalStack(args.opencode)
    if stack.tokens() is None:
        print("note: a model tier doesn't report token counters; restart the tiers with `python aegis.py up` "
              "(it now starts llama-server with --metrics), or tokens are 'not counted'")  # fmt: skip
    config = run.build_config({}, out / "config")
    done = {r["name"] for r in run.read_records(out)}
    (out / "meta.json").write_text(
        json.dumps({"models": stack.models(), "opencode": stack.opencode_version, "minutes": args.minutes,
                    "holds": args.holds, "commit": commit()},
                   indent=2) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    for fixture, arm, n in schedule(names, arms, args.runs):
        name = run_name(fixture, arm, n)
        if name in done:
            continue
        print(f"{name}: {args.minutes:g} min", flush=True)
        record = run_arm(stack, out, fixtures[fixture], arm, n, config, args.minutes, args.holds)
        with (out / "runs.jsonl").open("a", encoding="utf-8") as sink:
            sink.write(json.dumps(record) + "\n")
        print(f"    {record['finished']}/{record['tasks']} tasks, {record['interventions']} held, "
              f"{record['seconds'] // 60} min", flush=True)  # fmt: skip
    text = report(run.read_records(out))
    (out / "report.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    records = run.read_records(Path(args.dir))
    if not records:
        print(f"no runs in {args.dir}")
        return 1
    print(report(records))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goals.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="the goal fixtures and arms").set_defaults(func=cmd_list)
    p = sub.add_parser("run", help="run fixtures through arms at the same wall time")
    p.add_argument("--fixtures", help="comma-separated; default all")
    p.add_argument("--arms", default="one,hierarchy,best-of-3", help="comma-separated (default %(default)s)")
    p.add_argument("--minutes", type=float, default=60, help="wall time per run, shared by best-of-N's attempts")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--holds", choices=("deny", "approve"), default="deny", help="how to answer held calls")
    p.add_argument("--out", help="results folder; an existing one is resumed")
    p.add_argument("--opencode", help="the OpenCode binary (default: on PATH)")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("report", help="summarize a results folder")
    p.add_argument("dir")
    p.set_defaults(func=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

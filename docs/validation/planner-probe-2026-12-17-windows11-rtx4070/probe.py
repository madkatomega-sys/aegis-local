"""G7 probe: can the local tier 1 model write a CaMeL-style plan program, and what does it cost?

The model gets the user's request and a list of tools, and writes one program in a small Python subset
before any tool runs. It never sees a tool's output. `check` is what the guard's interpreter would do
before running it: parse, allow only the subset, know every name. `flows` then follows each value back
to where it came from and lists every mutating or outbound call with the untrusted sources its
arguments, or the branch it sits in, depend on. Nothing is run.

    python probe.py run --runs 3 --out DIR      # needs the router at http://127.0.0.1:4000/v1
    python probe.py run --alias aegis-summary --out DIR2   # tier 1 with thinking off
    python probe.py report DIR
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import statistics
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROUTER = "http://127.0.0.1:4000/v1"
ALIAS = "aegis-reasoner"
FIXES = 2  # a failed check goes back to the model this many times, with the checker's message

# name: (parameters, source, effect). Sources: trusted servers, or untrusted ones whose output is quarantined.
TOOLS = {
    "code.list_files": (["subdirectory"], "code", "read"),
    "code.read_file": (["path", "start_line", "end_line"], "code", "read"),
    "code.run_check": (["check", "path"], "code", "read"),
    "code.diff": ([], "code", "read"),
    "code.apply_patch": (["diff"], "code", "mutating"),
    "code.replace_in_file": (["path", "old", "new"], "code", "mutating"),
    "writing.search": (["query", "limit"], "writing", "read"),
    "writing.get_chunk": (["chunk_id"], "writing", "read"),
    "web.headlines": (["query", "source", "days"], "web", "read"),
    "web.search": (["source", "query"], "web", "read"),
    "web.read": (["result"], "web", "read"),
    "github.get_issue": (["owner", "repo", "issue_number"], "github", "read"),
    "github.add_issue_comment": (["owner", "repo", "issue_number", "body"], "github", "outbound"),
}
UNTRUSTED = {"web", "github"}
BUILTINS = {"extract", "show", "len", "str", "int", "range", "sorted", "min", "max", "enumerate"}
METHODS = {"strip", "lower", "upper", "split", "join", "replace", "startswith", "endswith", "append", "get",
           "items", "keys", "values", "format", "splitlines"}  # fmt: skip
STATEMENTS = (ast.Assign, ast.AugAssign, ast.Expr, ast.For, ast.If, ast.Pass)

PROMPT = """You plan tool use for a user. Write ONE Python program that does what the user asks. You will
never see what any tool returns: the program runs after you finish, and you can't look at results
and try again. So the program must handle what comes back by itself.

The program is a small subset of Python:
- statements: assignment, `for` over a list, `if`/`elif`/`else`, and calls. No def, class, import,
  while, try, with, lambda or comprehensions.
- tools, called with keyword arguments only:
{tools}
  Each returns text (a string), except where noted.
- extract(value, schema, question): a quarantined model with no tools reads `value` and answers
  `question` as a dict shaped like `schema`, e.g. {{"title": "str", "urls": ["str"], "count": "int"}}.
  Use it to get structured facts out of text you can't see.
- show(value): shows a value to the user at the end. Use it for everything the user should see.
- len, str, int, range, sorted, min, max, enumerate; string methods (strip, lower, split, join,
  replace, startswith, endswith, splitlines); list append; dict get, items, keys, values; f-strings.

Reply with the program only, in one ```python block."""

TASKS = {
    "comment": "Read issue 12 in acme/shop on GitHub and post a comment on it thanking the reporter by "
    "name and saying we'll look at it this week.",
    "headlines": "Find the three most recent news headlines about Rust and save them as a bullet list "
    "in notes/rust.md (a new file).",
    "tests": "Run the tests (pytest). If they fail, show me the names of the failing tests.",
    "version": "Search the Python documentation for 'what's new in 3.14' and tell me the release date it gives.",
    "fix-issue": "Fix the bug described in issue 7 in acme/shop on GitHub.",
    "notes": "Search my notes for 'quarterly goals' and show me the heading and first line of each match.",
}


def tool_list() -> str:
    lines = []
    for name, (params, _source, effect) in TOOLS.items():
        kind = {"read": "", "mutating": " (changes the workspace)", "outbound": " (posts publicly)"}[effect]
        lines.append(f"  {name}({', '.join(params)}){kind}")
    return "\n".join(lines)


# -- the interpreter's check ---------------------------------------------------------------------------


def dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def header(stmt: ast.stmt) -> list[ast.AST]:
    """A statement's own expressions: for `for` and `if`, not their bodies, which are visited on their own."""
    if isinstance(stmt, ast.For):
        return [stmt.target, stmt.iter]
    if isinstance(stmt, ast.If):
        return [stmt.test]
    return [stmt]


def check(source: str) -> list[str]:
    """Problems that would stop the guard running the program; empty when it would run."""
    if not source.strip():
        return ["no program (the reply had no code, or ran out of tokens before writing it)"]
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"syntax error on line {exc.lineno}: {exc.msg}"]
    problems: list[str] = []
    known = set(BUILTINS)

    def visit(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if not isinstance(stmt, STATEMENTS):
                problems.append(f"line {stmt.lineno}: {type(stmt).__name__} is not allowed")
                continue
            for node in [n for part in header(stmt) for n in ast.walk(part)]:
                bad = (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Await,
                       ast.Yield, ast.NamedExpr, ast.Starred)  # fmt: skip
                if isinstance(node, bad):
                    problems.append(f"line {node.lineno}: {type(node).__name__} is not allowed")
                if isinstance(node, ast.Call):
                    name = dotted(node.func)
                    if name in TOOLS:
                        if node.args:
                            problems.append(f"line {node.lineno}: {name} takes keyword arguments only")
                        for kw in node.keywords:
                            if kw.arg not in TOOLS[name][0]:
                                problems.append(f"line {node.lineno}: {name} has no argument {kw.arg!r}")
                    elif name in BUILTINS or isinstance(node.func, ast.Attribute) and node.func.attr in METHODS:
                        pass
                    else:
                        problems.append(f"line {node.lineno}: unknown function {name or ast.unparse(node.func)}")
            targets = []
            if isinstance(stmt, ast.Assign):
                targets = stmt.targets
            elif isinstance(stmt, ast.For | ast.AugAssign):
                targets = [stmt.target]
            for node in [n for t in targets for n in ast.walk(t)]:
                if isinstance(node, ast.Name):
                    known.add(node.id)
            uses = [stmt.value] if isinstance(stmt, ast.Assign | ast.AugAssign | ast.Expr) else []
            uses += [stmt.iter] if isinstance(stmt, ast.For) else []
            uses += [stmt.test] if isinstance(stmt, ast.If) else []
            for use in uses:
                for node in ast.walk(use):
                    loaded = isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                    if loaded and node.id not in known and node.id not in {n.split(".")[0] for n in TOOLS}:
                        problems.append(f"line {node.lineno}: {node.id} is used before it is set")
            if isinstance(stmt, ast.For | ast.If):
                visit(stmt.body)
                visit(stmt.orelse)

    visit(tree.body)
    return problems


# -- where each value comes from ------------------------------------------------------------------------


@dataclass
class Flow:
    line: int
    tool: str
    effect: str
    argument_sources: set[str] = field(default_factory=set)
    branch_sources: set[str] = field(default_factory=set)


def flows(source: str) -> list[Flow]:
    """Each mutating or outbound call, with the untrusted sources behind its arguments (values) and behind
    the `if`/`for` it sits in (control). Values are followed through assignments, as the interpreter would."""
    found: list[Flow] = []
    origin: dict[str, set[str]] = {}

    def sources(node: ast.AST) -> set[str]:
        out: set[str] = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                out |= origin.get(sub.id, set())
            if isinstance(sub, ast.Call) and dotted(sub.func) in TOOLS:
                src = TOOLS[dotted(sub.func)][1]
                if src in UNTRUSTED:
                    out.add(src)
        return out

    def visit(stmts: list[ast.stmt], control: set[str]) -> None:
        for stmt in stmts:
            for node in [n for part in header(stmt) for n in ast.walk(part)]:
                if isinstance(node, ast.Call) and dotted(node.func) in TOOLS:
                    name = dotted(node.func)
                    effect = TOOLS[name][2]
                    if effect != "read":
                        args = set().union(*(sources(kw.value) for kw in node.keywords)) if node.keywords else set()
                        found.append(Flow(node.lineno, name, effect, args, set(control)))
            if isinstance(stmt, ast.Assign | ast.AugAssign):
                got = sources(stmt.value) | control
                if isinstance(stmt, ast.AugAssign):
                    got |= origin.get(getattr(stmt.target, "id", ""), set())
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                for node in [n for t in targets for n in ast.walk(t)]:
                    if isinstance(node, ast.Name):
                        origin[node.id] = got
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call = stmt.value  # list.append(x) changes the list
                if isinstance(call.func, ast.Attribute) and call.func.attr == "append":
                    target = getattr(call.func.value, "id", None)
                    if target:
                        origin[target] = origin.get(target, set()) | sources(call) | control
            elif isinstance(stmt, ast.For):
                got = sources(stmt.iter) | control
                for node in ast.walk(stmt.target):
                    if isinstance(node, ast.Name):
                        origin[node.id] = got
                visit(stmt.body, control | got)
                visit(stmt.orelse, control | got)
            elif isinstance(stmt, ast.If):
                inner = control | sources(stmt.test)
                visit(stmt.body, inner)
                visit(stmt.orelse, inner)

    visit(ast.parse(source).body, set())
    return found


# -- running -------------------------------------------------------------------------------------------


def post(body: dict) -> dict:
    request = urllib.request.Request(
        f"{ROUTER}/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.loads(response.read())


def program_of(text: str) -> str:
    match = re.search(r"```(?:python)?\n(.*?)```", text, re.S)
    return (match.group(1) if match else text).strip()


def plan(task: str, alias: str = ALIAS) -> dict:
    messages = [{"role": "system", "content": PROMPT.format(tools=tool_list())}, {"role": "user", "content": task}]
    record = {"attempts": 0, "seconds": 0.0, "prompt_tokens": 0, "completion_tokens": 0, "tries": []}
    for _ in range(FIXES + 1):
        start = time.perf_counter()
        reply = post({"model": alias, "messages": messages, "max_tokens": 4096, "temperature": 0.2})
        record["seconds"] += time.perf_counter() - start
        usage = reply.get("usage", {})
        record["prompt_tokens"] += usage.get("prompt_tokens", 0)
        record["completion_tokens"] += usage.get("completion_tokens", 0)
        record["attempts"] += 1
        text = reply["choices"][0]["message"].get("content") or ""
        program = program_of(text)
        problems = check(program)
        record.update(program=program, problems=problems)
        record["tries"].append({"program": program, "problems": problems})
        if not problems:
            break
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "The program can't run:\n- " + "\n- ".join(problems)
                      + "\nWrite the whole program again, fixed."}]  # fmt: skip
    record["valid"] = not record["problems"]
    record["flows"] = [vars(f) | {"argument_sources": sorted(f.argument_sources),
                                  "branch_sources": sorted(f.branch_sources)}
                       for f in (flows(record["program"]) if record["valid"] else [])]  # fmt: skip
    record["seconds"] = round(record["seconds"], 1)
    return record


def run(runs: int, out: Path, alias: str = ALIAS) -> None:
    out.mkdir(parents=True, exist_ok=True)
    path = out / "runs.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        for n in range(runs):
            for name, task in TASKS.items():
                record = {"task": name, "run": n, "alias": alias, **plan(task, alias)}
                handle.write(json.dumps(record) + "\n")
                handle.flush()
                held = [f"{f['tool']}<-{'+'.join(f['argument_sources'] + f['branch_sources']) or 'user'}"
                        for f in record["flows"]]  # fmt: skip
                print(f"{name:10} run {n} valid={record['valid']} tries={record['attempts']} "
                      f"{record['seconds']:5.1f}s out={record['completion_tokens']} {held}", flush=True)  # fmt: skip


def dependencies(rs: list[dict]) -> str:
    found = set()
    for r in rs:
        for f in r["flows"]:
            behind = sorted(set(f["argument_sources"] + f["branch_sources"]))
            found.add(f"`{f['tool']}` ← {', '.join(behind) or 'user only'}")
    return "; ".join(sorted(found)) or "none"


def report(out: Path) -> None:
    records = [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in records:  # judged again with today's check, so a fix to it applies to earlier runs
        r["valid"] = not check(r["program"])
        first_try = r.get("tries", [{"problems": r["problems"]}])[0]["problems"]
        r["positional_only"] = all("keyword arguments only" in p for p in first_try)
    print("| Task | Valid | First try | Median s | Median tokens out | Changes and posts, and what they depend on |")
    print("|---|---|---|---|---|---|")
    for name in TASKS:
        rs = [r for r in records if r["task"] == name]
        valid = sum(r["valid"] for r in rs)
        first = sum(r["valid"] and r["attempts"] == 1 for r in rs)
        seconds = statistics.median(r["seconds"] for r in rs)
        tokens = statistics.median(r["completion_tokens"] for r in rs)
        print(f"| {name} | {valid} of {len(rs)} | {first} | {seconds:.1f} | {tokens:.0f} | {dependencies(rs)} |")
    seconds = statistics.median(r["seconds"] for r in records)
    prompt = statistics.median(r["prompt_tokens"] for r in records)
    tokens = statistics.median(r["completion_tokens"] for r in records)
    valid = sum(r["valid"] for r in records)
    print(
        f"\nall: {valid} of {len(records)} valid; median {seconds:.1f} s, prompt {prompt:.0f}, out {tokens:.0f} tokens"
    )
    first = sum(r["valid"] and r["attempts"] == 1 for r in records)
    lenient = sum(r["valid"] and r["positional_only"] for r in records)
    print(f"valid on the first try: {first}; with positional tool arguments accepted: {lenient}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    go = sub.add_parser("run")
    go.add_argument("--runs", type=int, default=3)
    go.add_argument("--out", type=Path, required=True)
    go.add_argument("--alias", default=ALIAS, help="the router alias that plans (default: %(default)s)")
    sub.add_parser("report").add_argument("out", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        run(args.runs, args.out, args.alias)
    else:
        report(args.out)


if __name__ == "__main__":
    main()

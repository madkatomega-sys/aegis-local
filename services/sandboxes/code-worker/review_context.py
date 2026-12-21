"""What the reviewer reads besides the diff, and how a finding's claim is tested. No model here.

The second stage of review before a pull request (R2 in docs/PLAN.md) is a model, and a model's
finding is worth reading only if it points at the change and, where it claims behaviour, a test
shows it. This module holds the code-only parts, so they run in the sandbox without a model:

- `bundle`: the diff, numbered with the new file's lines; the changed files; an index of the
  repository's existing functions and classes, so the reviewer can see a helper the change
  ignores; the repository's REVIEW.md and .aegis-review.toml.
- `anchors`: the lines a finding may point at, the new-file lines of each hunk. A finding
  anywhere else is about something the change didn't touch, and is dropped.
- `confirm`: runs a test written for a finding on the changed tree and on the tree before the
  change. The finding is confirmed only if the test passes after and fails before: a test that
  passes on both proves nothing about the change.

Run it in the code worker, never on the host: `confirm` runs tests a model wrote.

    git diff HEAD | python review_context.py bundle --root /workspace/repo
    python review_context.py confirm --root /workspace/repo --base HEAD < tests.json
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

MAX_FILE_CHARS = 12_000
MAX_FILES_CHARS = 36_000
MAX_SYMBOLS = 250
MAX_SYMBOLS_CHARS = 14_000
TEST_TIMEOUT = 120
TEST_FILE = "test_aegis_review_claim.py"
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache",
             "dist", "build", ".tox"}  # fmt: skip

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _new_path(line: str) -> str | None:
    text = line[4:].split("\t")[0].strip()
    if text == "/dev/null":
        return None
    text = text[1:-1] if text.startswith('"') and text.endswith('"') else text
    return text[2:] if text.startswith("b/") else text


def numbered(diff: str) -> str:
    """The diff with each line's number in the new file, which is what a finding cites.

    12 + added line
    13   context line
       - removed line
    """
    out: list[str] = []
    new_line = 0
    in_hunk = False
    for raw in diff.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            in_hunk = False
            continue
        if line.startswith("+++ ") and not in_hunk:
            out.append(f"=== {_new_path(line) or '(deleted)'}")
            continue
        hunk = _HUNK.match(line)
        if hunk:
            new_line, in_hunk = int(hunk.group(1)), True
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            out.append(f"{new_line:5d} + {line[1:]}")
            new_line += 1
        elif line.startswith("-"):
            out.append(f"      - {line[1:]}")
        elif line.startswith(" ") or line == "":
            out.append(f"{new_line:5d}   {line[1:]}")
            new_line += 1
        elif not line.startswith("\\"):
            in_hunk = False
    return "\n".join(out)


def anchors(diff: str) -> dict[str, list[tuple[int, int]]]:
    """For each file the diff leaves in place, the new-file line ranges its hunks show."""
    found: dict[str, list[tuple[int, int]]] = {}
    path: str | None = None
    in_hunk = False
    for raw in diff.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif line.startswith("+++ ") and not in_hunk:
            path = _new_path(line)
        else:
            hunk = _HUNK.match(line)
            if hunk and path:
                start, count = int(hunk.group(1)), int(hunk.group(2) or 1)
                found.setdefault(path, []).append((start, start + max(count, 1) - 1))
                in_hunk = True
    return found


def added_lines(diff: str) -> dict[str, set[int]]:
    """For each file, the new-file numbers of the lines the diff adds."""
    found: dict[str, set[int]] = {}
    path: str | None = None
    new_line = 0
    in_hunk = False
    for raw in diff.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif line.startswith("+++ ") and not in_hunk:
            path = _new_path(line)
        elif hunk := _HUNK.match(line):
            new_line, in_hunk = int(hunk.group(1)), True
        elif in_hunk and path:
            if line.startswith("+"):
                found.setdefault(path, set()).add(new_line)
                new_line += 1
            elif line.startswith(" ") or line == "":
                new_line += 1
            elif not line.startswith(("-", "\\")):
                in_hunk = False
    return found


def _is_test(path: str) -> bool:
    pure = PurePosixPath(path)
    return pure.name.startswith("test_") or pure.name.endswith("_test.py") or "tests" in pure.parts[:-1]


def _walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            yield Path(dirpath) / name


def symbols(root: Path, new: dict[str, set[int]] | None = None) -> list[str]:
    """The repository's Python functions and classes outside its tests, one line each:
    `money.py:12 def format_cents(value): Format whole cents as dollars...`

    Those the change adds (their `def` line is in `new`) are left out: the index is of what was
    already there, so the reviewer can't mistake the change for a copy of itself."""
    new = new or {}
    out: list[str] = []
    for path in _walk(root):
        rel = path.relative_to(root).as_posix()
        if path.suffix != ".py" or _is_test(rel) or path.name == TEST_FILE:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError):
            continue
        nodes = [(n, "") for n in tree.body]
        nodes += [(m, f"{n.name}.") for n in tree.body if isinstance(n, ast.ClassDef) for m in n.body]
        for node, owner in nodes:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                head = f"def {owner}{node.name}({ast.unparse(node.args)})"
            elif isinstance(node, ast.ClassDef):
                head = f"class {node.name}"
            else:
                continue
            if node.lineno in new.get(rel, ()):
                continue
            doc = (ast.get_docstring(node) or "").strip().split("\n")[0][:120]
            out.append(f"{rel}:{node.lineno} {head}" + (f": {doc}" if doc else ""))
    return out


def _clip_symbols(found: list[str]) -> list[str]:
    kept, size = [], 0
    for line in found[:MAX_SYMBOLS]:
        size += len(line) + 1
        if size > MAX_SYMBOLS_CHARS:
            break
        kept.append(line)
    return kept


def _read(root: Path, name: str) -> str:
    path = root / name
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def bundle(root: Path, diff: str) -> dict:
    """Everything the reviewer reads, as one JSON-ready dict."""
    files: dict[str, str] = {}
    total = 0
    for path in anchors(diff):
        full = root / path
        if not full.is_file() or full.stat().st_size > 4 * MAX_FILE_CHARS:
            continue
        data = full.read_bytes()
        if b"\0" in data[:4096]:
            continue
        text = data.decode("utf-8", errors="replace")
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + "\n... (cut)"
        if total + len(text) > MAX_FILES_CHARS:
            break
        files[path] = text
        total += len(text)
    return {
        "diff": diff,
        "numbered": numbered(diff),
        "anchors": {p: [list(r) for r in rs] for p, rs in anchors(diff).items()},
        "files": files,
        "symbols": _clip_symbols(symbols(root, added_lines(diff))),
        "review_md": _read(root, "REVIEW.md")[:6000],
        "settings": _read(root, ".aegis-review.toml"),
    }


# -- confirming a claim ------------------------------------------------------------------------------


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(root), *args], capture_output=True, check=False)


def _base_tree(root: Path, base: str, dest: Path) -> None:
    archive = _git(root, "archive", "--format=tar", base)
    if archive.returncode != 0:
        raise RuntimeError(archive.stderr.decode("utf-8", errors="replace").strip() or "git archive failed")
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(dest, filter="data")


def _python() -> str:
    venv = Path("/venv/bin/python")
    return str(venv) if venv.exists() else sys.executable


def run_test(tree: Path, code: str, timeout: int = TEST_TIMEOUT) -> str:
    """'passed', 'failed', 'error' (it didn't run as a test, or skipped) or 'timeout'."""
    if "pytest." in code and not re.search(r"^\s*(import pytest|from pytest import)", code, re.MULTILINE):
        code = "import pytest\n" + code  # the commonest slip in a model's test, and harmless to fix
    (tree / TEST_FILE).write_text(code, encoding="utf-8")
    cmd = [_python(), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", TEST_FILE]
    try:
        done = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return "timeout"
    last = (done.stdout.strip().splitlines() or [""])[-1]
    if done.returncode == 1 and re.search(r"\d+ failed", last) and "error" not in last:
        return "failed"
    if done.returncode == 0 and re.fullmatch(r"=*\s*\d+ passed( in [\d.]+s.*)?\s*=*", last.strip()):
        return "passed"
    return "error"  # collection errors (exit 2), nothing collected (5), skips, warnings as errors


def confirm(root: Path, base: str, tests: list[dict]) -> list[dict]:
    """For each {"id", "test"}: its outcome on the changed tree and on `base`, and a verdict."""
    results = []
    with tempfile.TemporaryDirectory(prefix="aegis-review-") as tmp:
        for n, item in enumerate(tests):
            after, before = Path(tmp) / f"after{n}", Path(tmp) / f"before{n}"
            shutil.copytree(root, after, ignore=shutil.ignore_patterns(*SKIP_DIRS))
            before.mkdir()
            _base_tree(root, base, before)
            outcome = {"after": run_test(after, item["test"]), "before": run_test(before, item["test"])}
            if outcome["after"] == "passed" and outcome["before"] != "passed":
                verdict = "confirmed"
            elif outcome["after"] == "passed":
                verdict = "also before the change"
            else:
                verdict = "unconfirmed"
            results.append({"id": item["id"], **outcome, "verdict": verdict})
            shutil.rmtree(after, ignore_errors=True)
            shutil.rmtree(before, ignore_errors=True)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("bundle", help="the reviewer's reading, as JSON; the diff on stdin")
    p.add_argument("--root", type=Path, default=Path(os.environ.get("AEGIS_WORKSPACE", "/workspace/repo")))
    p = sub.add_parser("confirm", help="run each finding's test, after and before the change; JSON on stdin")
    p.add_argument("--root", type=Path, default=Path(os.environ.get("AEGIS_WORKSPACE", "/workspace/repo")))
    p.add_argument("--base", default="HEAD")
    args = parser.parse_args(argv)
    if args.command == "bundle":
        diff = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        print(json.dumps(bundle(args.root, diff)))
    else:
        print(json.dumps(confirm(args.root, args.base, json.load(sys.stdin))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

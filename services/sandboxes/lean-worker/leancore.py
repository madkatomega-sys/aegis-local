"""Check Lean 4 files with the pinned toolchain, and report Lean's messages with their positions.

Every check writes the source to a fresh temporary folder and runs `lean --json` on it as a child
process with a wall-clock limit, in its own process group so a timeout kills everything it started.
Lean's messages come back one JSON object per line; they are returned as they are, with 1-based
lines and columns.

`check_theorem` also fixes what is being proved: it writes the statement itself, so a proof can't
pass by quietly proving something else, and asks Lean which axioms the theorem depends on. A proof
that uses `sorry`, or an axiom beyond Lean's three standard ones, is reported as not proved.

Lean can run code while it checks a file (`#eval`, and macros). That code runs here, in a sandbox
with no network, a read-only root and a time limit, like the code worker's tests.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path

LEAN = [os.environ.get("AEGIS_LEAN", "lean")]  # the command; tests put a stand-in here
MATHLIB = Path(os.environ.get("AEGIS_MATHLIB", "/mathlib"))
MAX_SOURCE = 200_000  # characters
MAX_MESSAGES = 50
MAX_MESSAGE = 2_000  # characters of one message
STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
GOAL = "aegis_goal"
NUMBERED = re.compile(r" *(\d+)\|(.*)", re.DOTALL)
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_'.]*$")


class LeanError(Exception):
    """A request this worker refuses, or a check that couldn't run."""


@dataclass(frozen=True)
class Run:
    messages: list[dict[str, object]]
    returncode: int
    elapsed: float
    timed_out: bool
    stderr: str


def mathlib_path() -> list[str]:
    """Folders of Mathlib's compiled files and its dependencies', when `lean-prepare` fetched them."""
    packages = MATHLIB / "project" / ".lake" / "packages"
    if not packages.is_dir():
        return []
    return sorted(str(p) for p in packages.glob("*/.lake/build/lib/lean") if p.is_dir())


def mathlib_info() -> dict[str, object]:
    info = MATHLIB / "project" / "aegis-mathlib.json"
    if not info.is_file() or not mathlib_path():
        return {"installed": False}
    try:
        return {"installed": True, **json.loads(info.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return {"installed": False}


def parse(stdout: str) -> list[dict[str, object]]:
    """Lean's `--json` messages: severity, 1-based line and column, where it ends, and the text."""
    messages = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        pos, end = raw.get("pos") or {}, raw.get("endPos") or {}
        text = str(raw.get("data", ""))
        messages.append(
            {
                "severity": raw.get("severity", "information"),
                "line": pos.get("line"),
                "column": pos["column"] + 1 if "column" in pos else None,  # Lean counts columns from 0
                "end_line": end.get("line"),
                "end_column": end["column"] + 1 if "column" in end else None,
                "message": text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE] + " ...",
            }
        )
    return messages


def run_lean(source: str, timeout: float) -> Run:
    if len(source) > MAX_SOURCE:
        raise LeanError(f"the source is {len(source)} characters; the limit is {MAX_SOURCE}")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", tempfile.gettempdir())}
    if "SYSTEMROOT" in os.environ:  # Windows, in tests: Python needs it to start
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    extra = mathlib_path()
    if extra:
        env["LEAN_PATH"] = os.pathsep.join(extra)
    with tempfile.TemporaryDirectory(prefix="lean-") as tmp:
        path = Path(tmp) / "Check.lean"
        path.write_bytes(source.encode("utf-8"))
        started = time.monotonic()
        proc = subprocess.Popen(  # noqa: S603 - a fixed program on a file this worker wrote
            [*LEAN, "--json", str(path)],
            cwd=tmp,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)  # lean and anything it started
            else:
                proc.kill()
            stdout, stderr = proc.communicate()
            timed_out = True
        elapsed = time.monotonic() - started
    return Run(parse(stdout), proc.returncode, elapsed, timed_out, stderr[-MAX_MESSAGE:])


SORRY = re.compile(r"declaration uses ['`]sorry['`]")
NO_GOALS = re.compile(r"no goals\b", re.IGNORECASE)  # "No goals to be solved"
NO_GOALS_HINT = (
    "this is an error, not a success: the goal was already solved before this step. "
    "Delete the step at this line, then check again"
)
COMMENT = re.compile(r"/-.*?-/|--[^\n]*", re.DOTALL)
DECLARATION = re.compile(
    r"\s*(?:@\[[^\]]*\]\s*)*(?:(?:private|protected|noncomputable|unsafe|partial|nonrec)\s+)*"
    r"(theorem|lemma|def|abbrev|instance|example|structure|inductive|class|opaque|axiom)\b\s*([^\s:({\[]*)"
)
COMMAND = re.compile(r"(?:#|@\[|(?:namespace|section|end|open|variable|universe|import|set_option|attribute|mutual)\b)")


def declared_at(source: str) -> list[str | None]:
    """For each line of `source`, the declaration it is in: its name as written, its keyword if it has none
    (`example`), or None outside one. It goes by how the line starts, which is enough to say where to look."""
    plain = COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), source)
    names, current = [], None
    for line in plain.split("\n"):
        if found := DECLARATION.match(line):
            current = found.group(2) or found.group(1)
        elif COMMAND.match(line):
            current = None
        names.append(current)
    return names


def summarize(run: Run, line_offset: int = 0, imports: int = 0) -> dict[str, object]:
    """The verdict and the messages, lines shifted so they count from where the caller's text starts.

    A message about a line before that (check_theorem's imports or statement) says so in "in", with
    no line number."""
    messages = []
    for m in run.messages:
        m = dict(m)
        line = m.get("line")
        if line_offset and isinstance(line, int) and line <= line_offset:
            m["in"] = "imports" if line <= imports else "statement"
            m["line"] = m["end_line"] = None
        else:
            for key in ("line", "end_line"):
                if isinstance(m.get(key), int):
                    m[key] = m[key] - line_offset  # type: ignore[operator]
        if m["severity"] == "error" and NO_GOALS.match(str(m["message"])):
            m["hint"] = NO_GOALS_HINT  # models read Lean's words as saying the proof is done
        messages.append(m)
    errors = [m for m in messages if m["severity"] == "error"]
    sorry = any(SORRY.search(str(m["message"])) for m in messages)
    result: dict[str, object] = {
        "ok": not errors and not run.timed_out and run.returncode == 0,
        "errors": len(errors),
        "uses_sorry": sorry,
        "messages": messages[:MAX_MESSAGES],
        "seconds": round(run.elapsed, 2),
    }
    if len(messages) > MAX_MESSAGES:
        result["messages_not_shown"] = len(messages) - MAX_MESSAGES
    if run.timed_out:
        result["timed_out"] = True
    if run.returncode != 0 and not errors and not run.timed_out:
        result["lean_failed"] = run.stderr.strip() or f"lean exited with {run.returncode}"
    if any("unknown module prefix 'Mathlib'" in str(m["message"]) for m in errors) and not mathlib_path():
        result["hint"] = "Mathlib isn't installed in this worker; `python aegis.py lean mathlib` fetches it"
    return result


def check_file(source: str, timeout: float) -> dict[str, object]:
    """Check a whole Lean file. ok means no errors; a `sorry` is a warning, reported in uses_sorry.

    Each message says which theorem or definition it is in: given only a line, models fix the wrong one."""
    plain = without_numbers(source)
    run = run_lean(source if plain is None else plain, timeout)
    names = declared_at(source if plain is None else plain)
    messages = []
    for m in run.messages:
        line = m.get("line")
        name = names[line - 1] if isinstance(line, int) and 0 < line <= len(names) else None
        messages.append({"severity": m["severity"], "in": name, **m} if name else m)
    result = summarize(replace(run, messages=messages))
    if plain is not None:
        result["note"] = (
            "source had read_file's line numbers; they were taken out, and message lines count from its first line"
        )
    return result


def without_numbers(source: str) -> str | None:
    """`source` without the code worker's line numbers ("12|text"), or None if it has none.

    Models often send what read_file showed. Every line must have its number, counting up by one; no
    Lean file looks like that, so nothing a model meant to write is changed."""
    lines = [NUMBERED.fullmatch(line) for line in source.removesuffix("\n").split("\n")]
    if not all(lines):
        return None
    numbers = [int(line.group(1)) for line in lines if line]
    if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
        return None
    return "\n".join(line.group(2) for line in lines if line) + "\n"


def axioms_of(messages: list[dict[str, object]], name: str, line: int) -> list[str] | None:
    """The axioms `#print axioms name` on this line listed, or None if it printed nothing about them.

    Only the message at that line counts: an `#eval` in the proof could print the same words."""
    for m in messages:
        if m["line"] != line:
            continue
        text = str(m["message"])
        if f"'{name}' does not depend on any axioms" in text:
            return []
        found = re.search(rf"'{re.escape(name)}' depends on axioms: \[(.*?)\]", text, re.S)
        if found:
            return [a.strip() for a in found.group(1).split(",") if a.strip()]
    return None


def check_theorem(statement: str, proof: str, imports: list[str], timeout: float) -> dict[str, object]:
    """Prove `statement` with `proof` (a term, or `by` and tactics), and report the axioms it uses.

    proved is true only when Lean accepts the proof, it uses no `sorry`, and it depends on no axiom
    beyond propext, Classical.choice and Quot.sound. Message lines count from the proof's first line.
    """
    for module in imports:
        if not NAME.match(module):
            raise LeanError(f"{module!r} is not a module name")
    if not statement.strip() or not proof.strip():
        raise LeanError("both a statement and a proof are needed")
    header = "".join(f"import {m}\n" for m in imports)
    head = f"{header}\ntheorem {GOAL} : {statement.strip()} :=\n"
    tail = f"\n\n#print axioms {GOAL}\n"
    offset = head.count("\n")  # lines before the proof
    source = head + proof.rstrip() + tail
    run = run_lean(source, timeout)
    print_line = source.count("\n")  # the `#print axioms` line, the file's last
    # That line's answer is this worker's own question, not the caller's: it isn't listed.
    asked = [m for m in run.messages if m["line"] == print_line]
    rest = Run([m for m in run.messages if m not in asked], run.returncode, run.elapsed, run.timed_out, run.stderr)
    result = summarize(rest, line_offset=offset, imports=len(imports))
    axioms = axioms_of(asked, GOAL, print_line)
    extra = sorted(set(axioms or []) - STANDARD_AXIOMS)
    result["axioms"] = axioms
    result["proved"] = bool(result["ok"]) and axioms is not None and not extra and not result["uses_sorry"]
    if extra:
        result["nonstandard_axioms"] = extra
    return result

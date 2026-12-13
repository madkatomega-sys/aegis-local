"""Code worker: a sandboxed Git worktree with allowlisted checks.

The user's repository is copied into a volume (`aegis workspace load`); this worker reads it,
edits it (unified diffs, or exact find-and-replace), and runs allowlisted checks. Nothing here can touch the host
checkout. Changes leave only as a diff the user exports and applies.

Commands never go through a shell. Each check is a fixed argument list, optionally followed by
one path inside the workspace.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

WORKSPACE = Path(os.environ.get("AEGIS_WORKSPACE", "/workspace/repo"))
# The project's dependencies, installed by `aegis workspace prepare` and mounted read-only.
VENV = Path(os.environ.get("AEGIS_VENV", "/venv"))
TIMEOUT = int(os.environ.get("AEGIS_CHECK_TIMEOUT", "300"))
MAX_OUTPUT = 20_000
MAX_READ_LINES = 800
MAX_EDIT_BYTES = 2_000_000

CHECKS: dict[str, list[str]] = {
    "pytest": ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
    "ruff": ["ruff", "check", "--no-cache"],
    "mypy": ["mypy", "--no-incremental", "--cache-dir=/tmp/mypy"],
    "compileall": ["python", "-m", "compileall", "-q"],
}

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review  # noqa: E402  (beside this file, in /app in the image)

mcp = MCPServer("code-worker")


def _git_env() -> dict[str, str]:
    env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}
    # Checks run with the prepared environment when there is one, so `python -m pytest` sees the
    # project's dependencies; it was built with the worker's own packages visible as well.
    if (VENV / "bin" / "python").exists():
        env["PATH"] = f"{VENV / 'bin'}{os.pathsep}{env.get('PATH', '')}"
        env["VIRTUAL_ENV"] = str(VENV)
    return env


def _require_workspace() -> None:
    if not (WORKSPACE / ".git").exists():
        raise ToolError("workspace is empty; ask the user to run `python aegis.py workspace load <path>`")


def _run(args: list[str], *, stdin: str | None = None, timeout: int = TIMEOUT) -> subprocess.CompletedProcess[str]:
    _require_workspace()
    try:
        return subprocess.run(
            args,
            cwd=WORKSPACE,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_git_env(),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"{args[0]} timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise ToolError(f"{args[0]} is not installed in this worker") from exc


def _clip(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT] + f"\n[... {len(text) - MAX_OUTPUT} characters cut]"


def _inside(relative: str) -> Path:
    candidate = (WORKSPACE / relative).resolve()
    root = WORKSPACE.resolve()
    if candidate != root and root not in candidate.parents:
        raise ToolError(f"path {relative!r} is outside the workspace")
    return candidate


@mcp.tool()
def list_files(subdirectory: str = "") -> str:
    """List tracked and untracked (not ignored) files, optionally under a subdirectory."""
    args = ["git", "ls-files", "--cached", "--others", "--exclude-standard"]
    if subdirectory:
        args += ["--", str(_inside(subdirectory).relative_to(WORKSPACE.resolve()))]
    return _clip(_run(args).stdout)


@mcp.tool()
def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
    """Read a file from the workspace. Each line starts with its number and a `|`, as in `12|text`: those
    aren't in the file, and the line's own text, indentation included, starts right after the `|`. At
    most 800 lines per call."""
    target = _inside(path)
    if not target.is_file():
        raise ToolError(f"{path} is not a file")
    lines = _lines(target.read_bytes().decode("utf-8", errors="replace"))
    start = max(1, start_line)
    end = min(len(lines), end_line or len(lines), start + MAX_READ_LINES - 1)
    return "\n".join(f"{n}|{lines[n - 1]}" for n in range(start, end + 1))


@mcp.tool()
def apply_patch(diff: str) -> str:
    """Apply a unified diff to the workspace. The patch is checked first and applied only if clean.

    Every file in the diff needs its "--- a/<path>" and "+++ b/<path>" lines before its @@ line.
    A new file uses "--- /dev/null", and every one of its lines starts with "+". To change part of
    one existing file, replace_in_file is simpler."""
    # Models often drop the diff's final newline and miscount hunk lengths in the @@ headers; git
    # rejects either as a "corrupt patch". Neither loosens the match: --recount only recounts the
    # lines that are there, and every removed and context line must still match the file.
    if diff and not diff.endswith("\n"):
        diff += "\n"
    options = ["--recount", "--whitespace=nowarn"]
    check = _run(["git", "apply", "--check", *options, "-"], stdin=diff, timeout=60)
    if check.returncode != 0:
        raise ToolError("patch does not apply:\n" + _clip(check.stderr) + _patch_hint(diff))
    applied = _run(["git", "apply", *options, "-"], stdin=diff, timeout=60)
    if applied.returncode != 0:
        raise ToolError("patch failed:\n" + _clip(applied.stderr))
    return _clip(_run(["git", "diff", "--stat"]).stdout) or "applied"


def _patch_hint(diff: str) -> str:
    """A line on the most common mistake in models' diffs: hunks with no file header lines."""
    lines = diff.splitlines()
    if any(line.startswith("@@") for line in lines) and not any(line.startswith("+++ ") for line in lines):
        return (
            '\nThe diff has no file header lines. Put "--- a/<path>" and "+++ b/<path>" before the @@ line'
            ' (for a new file, "--- /dev/null" and "+++ b/<path>").'
        )
    return ""


@mcp.tool()
def replace_in_file(path: str, old: str, new: str) -> str:
    """Replace one exact piece of text in an existing workspace file.

    `old` must appear in the file exactly once: copy it from read_file without the line numbers,
    with enough surrounding lines to be unique. If `old` still has read_file's line numbers, they
    say which lines to replace, and those lines must match exactly. Use apply_patch to create or
    delete files."""
    _require_workspace()
    target = _inside(path)
    relative = target.relative_to(WORKSPACE.resolve())
    # Git configuration and hooks run code on the next git command, so they are never editable.
    if ".git" in relative.parts:
        raise ToolError("files inside .git can't be edited")
    if not target.is_file():
        raise ToolError(f"{path} is not a file; use apply_patch to create files")
    if target.stat().st_size > MAX_EDIT_BYTES:
        raise ToolError(f"{path} is larger than {MAX_EDIT_BYTES} bytes")
    if not old:
        raise ToolError("old is empty; give the exact text to replace")
    try:
        text = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{path} is not UTF-8 text") from exc
    # Match `old` as given first. Models write "\n", so in a file with CRLF line endings an `old`
    # that spans lines is tried again with CRLF; a file that mixes both still matches its LF lines.
    if _count(text, old) == 0 and "\n" in old and "\r" not in old and "\r\n" in text:
        old = old.replace("\n", "\r\n")
    count = _count(text, old)
    at, note = text.find(old), ""
    # Models that call tools from code (OpenCode's code mode) build `old` from read_file's result,
    # line numbers included. Those numbers are our own format and name the lines exactly, so they
    # are used only when the text after them is exactly what is on those lines.
    if count == 0 and (span := _numbered_span(text, old)) is not None:
        at, end, first, last = span
        old, count = text[at:end], 1
        new = _without_numbers(new, first)
        note = f"\n(old had read_file's line numbers; replaced lines {first} to {last})"
    if count != 1:
        raise ToolError(_replace_miss(path, text, old, count))
    try:
        new.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ToolError(
            f"new has a character that can't be written as UTF-8 at position {exc.start} "
            f"({new[exc.start]!r}, half of a surrogate pair); send that character itself"
        ) from exc
    # The new text takes the line endings of the place it goes: a CRLF the model sent is never
    # doubled into "\r\r\n", and an LF region of a mixed file stays LF.
    new = new.replace("\r\n", "\n")
    if _crlf_at(text, at, old):
        new = new.replace("\n", "\r\n")
    if old == new:
        raise ToolError("old and new are the same; nothing to change")
    target.write_bytes((text[:at] + new + text[at + len(old) :]).encode("utf-8"))
    return _clip((_run(["git", "diff", "--", relative.as_posix()]).stdout or f"replaced in {path}") + note)


def _lines(text: str) -> list[str]:
    """Split on "\\n" only, dropping one trailing "\\r", as Git and editors count lines.

    str.splitlines() also splits on form feeds, lone CRs, and Unicode line separators, so text
    shown that way couldn't be copied back into replace_in_file."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if lines[-1] == "":
        lines.pop()
    return lines


def _count(text: str, old: str) -> int:
    """How many times `old` occurs, counting overlapping matches ("aa" occurs twice in "aaa")."""
    first = text.find(old)
    if first < 0:
        return 0
    return 1 if text.find(old, first + 1) < 0 else max(2, text.count(old))


def _crlf_at(text: str, start: int, old: str) -> bool:
    """Whether the matched text at `start` uses CRLF line endings."""
    if "\n" in old:
        return "\r\n" in old
    end = text.find("\n", start + len(old))
    if end < 0:  # the last line, without a newline: follow the rest of the file
        return "\r\n" in text
    return text[end - 1] == "\r"


# read_file writes f"{n}|" before each line. A tab stood there once, and models took it for part of the
# file. Copied lines may be indented, or lose an empty line's "|", so both are allowed; the numbers must
# still count up by one, and at least one line must have the "|".
_NUMBER = re.compile(r" *(\d+)(?:\|(.*))?", re.DOTALL)


def _numbered(text: str) -> tuple[int, list[str]] | None:
    """If every line of `text` starts with read_file's line number, the first number and the lines without them."""
    parsed = [_NUMBER.fullmatch(line) for line in _lines(text.strip("\r\n"))]
    matches = [match for match in parsed if match]
    if not parsed or len(matches) != len(parsed) or all(match.group(2) is None for match in matches):
        return None
    numbers = [int(match.group(1)) for match in matches]
    if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
        return None
    return numbers[0], [match.group(2) or "" for match in matches]


def _numbered_span(text: str, old: str) -> tuple[int, int, int, int] | None:
    """Where the lines that numbered `old` names are, if their text is exactly what `old` has after the numbers.

    Returns the start and end offsets in `text` (end excludes the last line's ending) and the first
    and last line numbers."""
    numbered = _numbered(old)
    if numbered is None:
        return None
    first, wanted = numbered
    last = first + len(wanted) - 1
    lines = _lines(text)
    if first < 1 or last > len(lines) or lines[first - 1 : last] != wanted:
        return None
    starts = [0, *(match.end() for match in re.finditer("\n", text))]
    end = starts[last - 1] + len(lines[last - 1])
    if old.endswith("\n") and last < len(starts):  # `old` included the last line's ending
        end = starts[last]
    return starts[first - 1], end, first, last


def _without_numbers(new: str, first: int) -> str:
    """`new` without line numbers, if the model copied them into it too, counting up from `first`."""
    numbered = _numbered(new)
    if numbered is None:
        return new
    start, lines = numbered
    if start != first:
        raise ToolError(f"new starts its lines with line numbers; send new without them (old starts at line {first})")
    return "\n".join(lines) + ("\n" if new.endswith("\n") else "")


def _replace_miss(path: str, text: str, old: str, count: int) -> str:
    """Say why `old` didn't match exactly once. Nothing here loosens the match; it only says what to fix."""
    if count > 1:
        return f"old appears {count} times in {path}; include more surrounding lines so it appears once"
    have = _lines(text)
    numbered = _numbered(old)
    if numbered is not None:
        # Only when the text after the numbers is in the file: a data line like "1|alpha" is data.
        first, wanted = numbered
        found = _find_lines(have, wanted)
        if found:
            return (
                f"old has read_file's line numbers from {first}, but that text is at line {found} of {path}; "
                "read the file again and copy the lines with their current numbers, or without numbers"
            )
    for candidate in [_lines(old.strip("\r\n"))] + ([numbered[1]] if numbered else []):
        found = _find_lines([line.strip() for line in have], [line.strip() for line in candidate])
        if found:
            return (
                f"old is not in {path} exactly, but lines {found} to {found + len(candidate) - 1} match it "
                "apart from indentation or trailing spaces; read those lines again and copy them exactly"
            )
    return f"old is not in {path}; read the file again and copy the text exactly"


def _find_lines(have: list[str], wanted: list[str]) -> int | None:
    """The 1-based line where `wanted` starts in `have`, if it does."""
    for start in range(len(have) - len(wanted) + 1):
        if wanted and have[start : start + len(wanted)] == wanted:
            return start + 1
    return None


def _require_python(path: str | None) -> None:
    """Refuse compileall where there is no .py file: it skips every other file and exits with 0, which
    reads as a pass. Builders took that for proof that a Lean file was valid."""
    target = _inside(path) if path else WORKSPACE
    files = [target] if target.is_file() else target.rglob("*.py")
    if target.exists() and not any(file.suffix == ".py" for file in files):  # compileall reports a missing path
        raise ToolError(
            f"compileall only compiles Python (.py) files, and {path or 'the workspace'} has none, so it would check "
            "nothing. To check a Lean file, use goal__check on its task, or lean__check_lean_file."
        )


@mcp.tool()
def run_check(check: str, path: str | None = None) -> str:
    """Run code in the workspace: the only way to, since there is no shell. `check` is exactly one
    of these names, not a command line: "pytest" (python -m pytest -q), "ruff" (ruff check), "mypy",
    or "compileall" (python -m compileall -q, for .py files only). `path` limits it to one file or
    folder. To see what some code does, write a pytest test that calls it and run "pytest" on that file.
    A non-zero exit code is reported as a failure."""
    if check not in CHECKS:
        raise ToolError(
            f"unknown check {check!r}; available: {', '.join(sorted(CHECKS))}. `check` is one of those names, not a"
            " command: there is no shell, so python, bash, git and scripts can't be run. To run some code, write a"
            ' pytest test that calls it and run check "pytest" with that test file as `path`.'
        )
    if check == "compileall":
        _require_python(path)
    args = list(CHECKS[check])
    if path:
        args.append(str(_inside(path).relative_to(WORKSPACE.resolve())))
    elif check in {"ruff", "mypy", "compileall"}:
        args.append(".")
    result = _run(args)
    output = _clip(f"$ {' '.join(args)}\nexit code {result.returncode}\n{result.stdout}\n{result.stderr}".strip())
    if result.returncode != 0:
        raise ToolError(output)
    return output


@mcp.tool()
def diff() -> str:
    """Show all changes in the workspace relative to the loaded commit."""
    return _clip(_run(["git", "diff", "HEAD"]).stdout) or "no changes"


@mcp.tool()
def review_checks() -> str:
    """Check every change in the workspace, new files included, against rules a person would apply
    before a pull request: a diff over the size cap (250 changed lines of code), deleted assertions,
    newly skipped tests, lowered coverage thresholds, removed security scans, new lint or type-check
    suppressions, and credentials. It reads the diff only and runs nothing. Run it before saying a
    change is done; "block" findings must be fixed, "warn" ones explained."""
    _run(["git", "add", "-A", "--intent-to-add"], timeout=60)  # so new files show in the diff
    changes = _run(["git", "diff", "HEAD"]).stdout
    try:
        settings = review.load_settings(WORKSPACE / ".aegis-review.toml")
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return _clip(review.report(review.review(changes, settings)))


@mcp.tool()
def reset_workspace() -> str:
    """Discard every change in the workspace and return to the loaded commit."""
    _run(["git", "reset", "--hard", "HEAD"], timeout=60)
    _run(["git", "clean", "-fd"], timeout=60)
    return "workspace reset"


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=8000,
        stateless_http=True,
        json_response=True,
        max_request_body_size=4 * MAX_EDIT_BYTES,
    )

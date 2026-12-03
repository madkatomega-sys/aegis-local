"""Make the release commit for a new version. Standard library only.

    python .github/scripts/prepare_release.py 0.5.0 [--date 2026-12-20] [--commit]

It changes the version in every place that names it:
- `aegis.py`, `pyproject.toml` and both service packages;
- the README's and the guide's `git clone --branch` line;
- the image in SECURITY.md's `cosign verify` example;
- the changelog: a dated section from what is under "Unreleased", and the comparison links.

Then it checks:
- nothing in the README, the guide or SECURITY.md still names the old version, which catches the
  prose that has to be written by hand, such as the guide's "This guide is for release ...";
- `ruff check`, `ruff format --check` and the whole test suite pass.

With `--commit` it commits the result, signed off, but only when every check passed. Changes you
made by hand to tracked files beforehand (the guide's prose, the changelog's introduction, the
threat model's review) go into the same commit. It refuses to start while there are untracked
files, so nothing stray is committed. Without `--commit` it leaves the changes for you to read.
"""

from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = "madkatomega-sys/aegis-local"
VERSION_FILES = {
    "aegis.py": r'^VERSION = "{v}"',
    "pyproject.toml": r'^version = "{v}"',
    "services/mcp-guard-proxy/aegis_guard/__init__.py": r'^__version__ = "{v}"',
    "services/model-router/aegis_router/__init__.py": r'^__version__ = "{v}"',
}
TAG_FILES = {
    "README.md": "--branch v{v}",
    "docs/GUIDE.md": "--branch v{v}",
    "SECURITY.md": "mcp-guard-proxy:{v}",
}
# User-facing docs that must not name the old version once the new one is out.
PROSE_FILES = ("README.md", "docs/GUIDE.md", "SECURITY.md")
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


class Refused(Exception):
    """The release can't be prepared as asked; nothing was committed."""


def current_version(root: Path = ROOT) -> str:
    match = re.search(r'^VERSION = "([^"]+)"', (root / "aegis.py").read_text(encoding="utf-8"), re.M)
    if not match:
        raise Refused("VERSION not found in aegis.py")
    return match.group(1)


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _replace(path: Path, old: str, new: str, count: int = 1) -> None:
    text = path.read_text(encoding="utf-8")
    if text.count(old) != count:
        raise Refused(f"{path.name}: expected {old!r} {count} time(s), found it {text.count(old)}")
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def bump(root: Path, old: str, new: str, date: str) -> list[str]:
    """Change the version in every file that names it. Returns the files changed."""
    if not SEMVER.match(new):
        raise Refused(f"{new!r} isn't a version like 0.5.0")
    if _key(new) <= _key(old):
        raise Refused(f"{new} isn't newer than {old}")
    changelog = root / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8")
    unreleased = re.search(r"^## \[Unreleased\]\n(.*?)(?=^## \[)", text, re.M | re.S)
    if not unreleased or not unreleased.group(1).strip():
        raise Refused('CHANGELOG.md has nothing under "Unreleased"; there is nothing to release')

    for name, pattern in VERSION_FILES.items():
        path = root / name
        line = re.search(pattern.format(v=re.escape(old)), path.read_text(encoding="utf-8"), re.M)
        if not line:
            raise Refused(f"{name}: version {old} not found")
        _replace(path, line.group(0), line.group(0).replace(old, new))
    for name, form in TAG_FILES.items():
        _replace(root / name, form.format(v=old), form.format(v=new))

    compare = f"https://github.com/{REPO}/compare"
    _replace(changelog, "## [Unreleased]\n", f"## [Unreleased]\n\n## [{new}] - {date}\n")
    _replace(
        changelog,
        f"[Unreleased]: {compare}/v{old}...HEAD\n",
        f"[Unreleased]: {compare}/v{new}...HEAD\n[{new}]: {compare}/v{old}...v{new}\n",
    )
    return [*VERSION_FILES, *TAG_FILES, "CHANGELOG.md"]


def leftovers(root: Path, old: str) -> list[str]:
    """Lines in the user-facing docs that still name the old version."""
    found = []
    pattern = re.compile(rf"(?<![\d.]){re.escape(old)}(?![\d])")
    for name in PROSE_FILES:
        for number, line in enumerate((root / name).read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                found.append(f"{name}:{number}: {line.strip()}")
    return found


def run_checks(root: Path) -> list[str]:
    """Run lint and the test suite. Returns the names of the checks that failed."""
    failed = []
    for name, cmd in (
        ("ruff check", [sys.executable, "-m", "ruff", "check", "."]),
        ("ruff format --check", [sys.executable, "-m", "ruff", "format", "--check", "."]),
        ("pytest", [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]),
    ):
        print(f"$ {' '.join(cmd[2:])}", flush=True)
        result = subprocess.run(cmd, cwd=root, check=False)
        if result.returncode != 0:
            failed.append(name)
    return failed


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def prepare(
    root: Path,
    new: str,
    date: str,
    commit: bool,
    checks: Callable[[Path], list[str]] = run_checks,
    git_run: Callable[..., str] = git,
) -> int:
    if commit:
        untracked = [line[3:] for line in git_run(root, "status", "--porcelain").splitlines() if line.startswith("??")]
        if untracked:
            raise Refused(f"untracked files would be left out or committed by mistake: {', '.join(untracked)}")
    old = current_version(root)
    changed = bump(root, old, new, date)
    print(f"{old} -> {new}: changed {', '.join(changed)}")

    left = leftovers(root, old)
    for line in left:
        print(f"  still names {old}: {line}")
    failed = checks(root)
    if left:
        failed.insert(0, f"{len(left)} line(s) still name {old}")
    if failed:
        print(f"not committed; failed: {'; '.join(failed)}")
        return 1
    if not commit:
        print("all checks passed; read the changes, then commit them, or run again with --commit")
        return 0
    git_run(root, "add", "--update")  # the files changed here, and tracked files changed by hand
    git_run(root, "commit", "-s", "-m", f"Release {new}")
    print(f"committed: Release {new}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="the new version, such as 0.5.0")
    parser.add_argument("--date", default=datetime.date.today().isoformat(), help="the changelog date")
    parser.add_argument("--commit", action="store_true", help="commit, signed off, if every check passes")
    args = parser.parse_args(argv)
    try:
        return prepare(ROOT, args.version, args.date, args.commit)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

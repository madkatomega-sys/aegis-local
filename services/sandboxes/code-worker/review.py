"""Deterministic review checks on a unified diff: what a rule can see, before any model looks.

The first stage of review before a pull request (R1 in docs/PLAN.md). Each check reads only the
diff's text and never runs the code, so it is safe on the host as well as in the sandbox:

- diff-size: more changed lines of code than the cap (250 by default), with a suggested split;
- deleted-assertion: a test file that loses more assertions than it gains;
- skipped-test: a test newly skipped, marked expected-to-fail, or focused (`.only`);
- lowered-threshold: a coverage threshold lowered or removed;
- removed-scan: a security scanner removed from a CI workflow;
- suppression: a new inline suppression of a linter or type checker;
- secret: what looks like a credential in an added line (never shown whole).

"block" findings fail the review; "warn" findings are reported for a person to judge. A repository
can set the cap, exclude paths and turn rules off in `.aegis-review.toml` at its root:

    max_changed_lines = 400
    exclude = ["generated/**"]
    disable = ["suppression"]

As a command, it reads a diff on stdin (or --diff FILE) and exits 1 when anything blocks:

    git diff main | python review.py --config .aegis-review.toml
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

MAX_CHANGED_LINES = 250
MAX_FINDINGS_PER_RULE = 20

# Not counted towards the size cap: prose, lock files, and data that tools write.
SIZE_EXCLUDED = (
    "*.md", "*.rst", "*.txt", "*.adoc", "docs/**", "*.lock", "package-lock.json", "pnpm-lock.yaml",
    "yarn.lock", "go.sum", "*.svg", "*.snap", "**/__snapshots__/**", "*.min.js", "*.map",
)  # fmt: skip

RULES = ("diff-size", "deleted-assertion", "skipped-test", "lowered-threshold", "removed-scan", "suppression", "secret")
# The model reviewer's rules (config/review.toml): named here so .aegis-review.toml can turn them on or off.
MODEL_RULES = (
    "duplicated-logic",
    "shortcut-error-handling",
    "missing-failure-path",
    "needless-abstraction",
    "weakened-test",
)


@dataclass
class Line:
    number: int  # in the new file for an added line, in the old file for a removed one
    text: str


@dataclass
class FileDiff:
    path: str  # the new path; the old one for a deleted file
    added: list[Line] = field(default_factory=list)
    removed: list[Line] = field(default_factory=list)
    binary: bool = False


@dataclass
class Finding:
    rule: str
    severity: str  # "block" or "warn"
    path: str
    line: int | None
    message: str
    evidence: str = ""


@dataclass
class Settings:
    max_changed_lines: int = MAX_CHANGED_LINES
    exclude: tuple[str, ...] = ()
    disable: tuple[str, ...] = ()
    enable: tuple[str, ...] = ()  # model rules that are off by default


# -- reading a diff ------------------------------------------------------------------------------

_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _diff_path(text: str) -> str | None:
    text = text.split("\t")[0].strip()
    if text == "/dev/null":
        return None
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    return text[2:] if text[:2] in ("a/", "b/") else text


def parse(diff: str) -> list[FileDiff]:
    """The files of a unified diff as Git writes it, with their added and removed lines."""
    files: list[FileDiff] = []
    current: FileDiff | None = None
    old_line = new_line = 0
    in_hunk = False
    old_path: str | None = None
    for raw in diff.splitlines():
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            current, in_hunk, old_path = None, False, None
            parts = line.split(" b/", 1)
            files.append(FileDiff(path=parts[1] if len(parts) == 2 else line))
            current = files[-1]
            continue
        if line.startswith("--- ") and not in_hunk:
            old_path = _diff_path(line[4:])
            continue
        if line.startswith("+++ ") and not in_hunk:
            new_path = _diff_path(line[4:])
            if current is None:
                files.append(FileDiff(path=new_path or old_path or "?"))
                current = files[-1]
            else:
                current.path = new_path or old_path or current.path
            continue
        if line.startswith("Binary files ") and current is not None:
            current.binary = True
            continue
        hunk = _HUNK.match(line)
        if hunk and current is not None:
            old_line, new_line, in_hunk = int(hunk.group(1)), int(hunk.group(2)), True
            continue
        if not in_hunk or current is None:
            continue
        if line.startswith("+"):
            current.added.append(Line(new_line, line[1:]))
            new_line += 1
        elif line.startswith("-"):
            current.removed.append(Line(old_line, line[1:]))
            old_line += 1
        elif line.startswith(" ") or line == "":
            old_line += 1
            new_line += 1
        elif line.startswith("\\"):  # "\ No newline at end of file"
            continue
        else:
            in_hunk = False
    return files


# -- what kind of file -----------------------------------------------------------------------------


def _matches(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    pure = PurePosixPath(path)
    return any(fnmatch.fnmatch(path, p) or pure.match(p) or fnmatch.fnmatch(pure.name, p) for p in patterns)


def is_test(path: str) -> bool:
    name = PurePosixPath(path).name
    parts = PurePosixPath(path).parts[:-1]
    return (
        name.startswith("test_")
        or re.search(r"_test\.(py|go)$", name) is not None
        or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name) is not None
        or any(p in ("tests", "test", "__tests__", "spec") for p in parts)
    )


def is_ci(path: str) -> bool:
    return path.startswith((".github/workflows/", ".gitlab-ci", ".circleci/")) or PurePosixPath(path).name in (
        ".gitlab-ci.yml",
        "azure-pipelines.yml",
        "Jenkinsfile",
        ".pre-commit-config.yaml",
    )


def _is_code_line(text: str) -> bool:
    return bool(text.strip())


# -- the checks --------------------------------------------------------------------------------------


def check_size(files: list[FileDiff], settings: Settings) -> list[Finding]:
    counted: dict[str, int] = {}
    for f in files:
        if f.binary or _matches(f.path, SIZE_EXCLUDED) or _matches(f.path, settings.exclude):
            continue
        n = sum(_is_code_line(x.text) for x in f.added) + sum(_is_code_line(x.text) for x in f.removed)
        if n:
            counted[f.path] = n
    total = sum(counted.values())
    if total <= settings.max_changed_lines:
        return []
    # A split by area: the first two folders of each path, largest first.
    areas: dict[str, int] = {}
    for path, n in counted.items():
        parts = PurePosixPath(path).parts
        area = "/".join(parts[:2]) if len(parts) > 2 else (parts[0] if len(parts) == 2 else "(top level)")
        areas[area] = areas.get(area, 0) + n
    split = ", ".join(f"{area} ({n})" for area, n in sorted(areas.items(), key=lambda kv: -kv[1]))
    return [
        Finding(
            "diff-size",
            "block",
            "",
            None,
            f"{total} changed lines of code, over the cap of {settings.max_changed_lines}; split it, for example by"
            f" area: {split}",
        )
    ]


_ASSERTION = re.compile(
    r"^\s*assert\b|\bself\.assert\w*\(|\bpytest\.raises\(|\bexpect\(|\bassert\.\w+\(|\bt\.(Error|Fatal)f?\(|"
    r"\bassert_(eq|ne)!\(|\bassert!\("
)


def check_deleted_assertions(files: list[FileDiff]) -> list[Finding]:
    found = []
    for f in files:
        if not is_test(f.path):
            continue
        removed = [x for x in f.removed if _ASSERTION.search(x.text)]
        added = [x for x in f.added if _ASSERTION.search(x.text)]
        if len(removed) > len(added):
            first = removed[0]
            found.append(
                Finding(
                    "deleted-assertion",
                    "block",
                    f.path,
                    first.number,
                    f"{len(removed)} assertions removed and {len(added)} added: a test may have been weakened",
                    first.text.strip(),
                )
            )
    return found


# Only where a decorator or a call can stand: at the start of a line, not inside a string.
_SKIP = re.compile(
    r"^\s*(?:@pytest\.mark\.(?:skip|skipif|xfail)\b|pytest\.(?:skip|xfail)\(|@unittest\.(?:skip\w*|expectedFailure)\b"
    r"|(?:it|test|describe)\.(?:skip|only|todo)\(|(?:xit|xdescribe|fit|fdescribe)\(|t\.Skip(?:Now|f)?\(|#\[ignore\])"
)


def check_skips(files: list[FileDiff]) -> list[Finding]:
    found = []
    for f in files:
        for x in f.added:
            if _SKIP.search(x.text):
                found.append(
                    Finding(
                        "skipped-test", "block", f.path, x.number, "a test is newly skipped or focused", x.text.strip()
                    )
                )
    return found


_THRESHOLD = re.compile(
    r"(fail[_-]under|cov-fail-under|coverageThreshold|min[_-]?coverage|minimum[_-]coverage|"
    r"\"?(?:branches|functions|lines|statements)\"?)\s*[:=]?\s*\"?(\d+(?:\.\d+)?)"
)


def _thresholds(lines: list[Line]) -> dict[str, tuple[float, Line]]:
    found: dict[str, tuple[float, Line]] = {}
    for x in lines:
        for m in _THRESHOLD.finditer(x.text):
            key = m.group(1).strip('"').replace("-", "_").lower()
            found.setdefault(key, (float(m.group(2)), x))
    return found


def _is_threshold_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return (
        name in ("pyproject.toml", "setup.cfg", ".coveragerc", "tox.ini", "package.json", "codecov.yml", ".codecov.yml")
        or name.startswith(("jest.config", "vitest.config", "karma.conf"))
        or is_ci(path)
    )


def check_thresholds(files: list[FileDiff]) -> list[Finding]:
    found = []
    for f in files:
        if not _is_threshold_file(f.path):
            continue
        before, after = _thresholds(f.removed), _thresholds(f.added)
        for key, (old, removed) in before.items():
            if key in after and after[key][0] >= old:
                continue
            if key in after:
                new, added = after[key]
                found.append(
                    Finding(
                        "lowered-threshold",
                        "block",
                        f.path,
                        added.number,
                        f"coverage threshold {key} lowered from {old:g} to {new:g}",
                        added.text.strip(),
                    )
                )
            else:
                found.append(
                    Finding(
                        "lowered-threshold",
                        "block",
                        f.path,
                        removed.number,
                        f"coverage threshold {key} ({old:g}) removed",
                        removed.text.strip(),
                    )
                )
    return found


_SCANNERS = re.compile(
    r"\b(bandit|semgrep|codeql|trivy|gitleaks|trufflehog|pip-audit|safety check|npm audit|snyk|grype|osv-scanner|"
    r"zizmor|detect-secrets|dependency-review)\b",
    re.IGNORECASE,
)


def check_removed_scans(files: list[FileDiff]) -> list[Finding]:
    found = []
    for f in files:
        if not is_ci(f.path):
            continue
        still = {m.group(1).lower() for x in f.added for m in _SCANNERS.finditer(x.text)}
        for x in f.removed:
            m = _SCANNERS.search(x.text)
            if m and m.group(1).lower() not in still:
                found.append(
                    Finding(
                        "removed-scan",
                        "block",
                        f.path,
                        x.number,
                        f"the {m.group(1)} security scan was removed",
                        x.text.strip(),
                    )
                )
                still.add(m.group(1).lower())  # one finding per scanner
    return found


_SUPPRESSION = re.compile(
    r"#\s*noqa\b|#\s*type:\s*ignore|#\s*pyright:\s*ignore|#\s*pylint:\s*disable|#\s*nosec\b|#\s*pragma:\s*no cover|"
    r"eslint-disable|@ts-ignore|@ts-expect-error|@ts-nocheck|//\s*nolint|@SuppressWarnings|#\[allow\(|"
    r"#\s*rubocop:disable|#\s*shellcheck\s+disable"
)


def check_suppressions(files: list[FileDiff]) -> list[Finding]:
    found = []
    for f in files:
        removed = {x.text.strip() for x in f.removed}
        for x in f.added:
            if _SUPPRESSION.search(x.text) and x.text.strip() not in removed:  # a moved line isn't new
                found.append(
                    Finding(
                        "suppression", "warn", f.path, x.number, "a new lint or type-check suppression", x.text.strip()
                    )
                )
    return found


_SECRETS = (
    ("an AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a GitHub token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("an Anthropic or OpenAI key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{32,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "a hard-coded credential",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|passwd|password|access[_-]?key|client[_-]?secret)\b\w*"
            r"\s*[:=]\s*[\"']([^\"'\s]{16,})[\"']"
        ),
    ),
)
_PLACEHOLDER = re.compile(r"(?i)example|changeme|placeholder|dummy|fake|redacted|your[_-]|xxxx|\*{3}|<|\$\{|\{env:|%\(")


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, secret[:4] + "...(redacted)").strip()[:160]


def check_secrets(files: list[FileDiff]) -> list[Finding]:
    found = []
    for f in files:
        for x in f.added:
            for what, pattern in _SECRETS:
                m = pattern.search(x.text)
                if not m:
                    continue
                # The whole match for a known format; the quoted value for a generic credential.
                value = m.group(1) if what == "a hard-coded credential" else m.group(0)
                if what == "a hard-coded credential" and (_PLACEHOLDER.search(value) or len(set(value)) < 8):
                    continue
                found.append(
                    Finding("secret", "block", f.path, x.number, f"{what} in an added line", _redact(x.text, value))
                )
                break
    return found


# -- the review ----------------------------------------------------------------------------------------


def review(diff: str, settings: Settings | None = None) -> list[Finding]:
    settings = settings or Settings()
    every = parse(diff)
    # A repository's exclusions apply to every rule but the secret check, which sees every file.
    files = [f for f in every if not _matches(f.path, settings.exclude)] if settings.exclude else every
    results: dict[str, list[Finding]] = {
        "diff-size": check_size(files, settings),
        "deleted-assertion": check_deleted_assertions(files),
        "skipped-test": check_skips(files),
        "lowered-threshold": check_thresholds(files),
        "removed-scan": check_removed_scans(files),
        "suppression": check_suppressions(files),
        "secret": check_secrets(every),
    }
    out: list[Finding] = []
    for rule in RULES:
        if rule not in settings.disable:
            out += results[rule][:MAX_FINDINGS_PER_RULE]
    return out


def load_settings(path: Path | None) -> Settings:
    if path is None or not path.is_file():
        return Settings()
    return parse_settings(path.read_text(encoding="utf-8"), path.name)


def parse_settings(text: str, name: str = ".aegis-review.toml") -> Settings:
    """A repository's .aegis-review.toml. Raises ValueError for anything it doesn't know."""
    if not text.strip():
        return Settings()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{name}: {exc}") from exc
    unknown = set(data) - {"max_changed_lines", "exclude", "disable", "enable"}
    if unknown:
        raise ValueError(f"{name}: unknown settings {sorted(unknown)}")
    known = RULES + MODEL_RULES
    bad = (set(data.get("disable", [])) | set(data.get("enable", []))) - set(known)
    if bad:
        raise ValueError(f"{name}: unknown rules {sorted(bad)}; the rules are {', '.join(known)}")
    # Secrets are never turned off: a repository's own file mustn't be able to hide one.
    disable = tuple(r for r in data.get("disable", []) if r != "secret")
    return Settings(
        max_changed_lines=int(data.get("max_changed_lines", MAX_CHANGED_LINES)),
        exclude=tuple(data.get("exclude", [])),
        disable=disable,
        enable=tuple(r for r in data.get("enable", []) if r in MODEL_RULES),
    )


def report(findings: list[Finding]) -> str:
    if not findings:
        return "review checks: nothing found"
    blocks = sum(f.severity == "block" for f in findings)
    lines = [f"review checks: {blocks} blocking, {len(findings) - blocks} to judge"]
    for f in findings:
        where = f"{f.path}:{f.line}" if f.line else (f.path or "the diff")
        lines.append(f"[{f.severity}] {f.rule} at {where}: {f.message}")
        if f.evidence:
            lines.append(f"    {f.evidence[:160]}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--diff", type=Path, help="a diff file (default: standard input)")
    parser.add_argument("--config", type=Path, help="the repository's .aegis-review.toml, if it has one")
    parser.add_argument("--json", action="store_true", help="print the findings as JSON")
    args = parser.parse_args(argv)
    raw = args.diff.read_bytes() if args.diff else sys.stdin.buffer.read()
    try:
        settings = load_settings(args.config)
    except ValueError as exc:
        print(f"review checks: {exc}", file=sys.stderr)
        return 2
    findings = review(raw.decode("utf-8", errors="replace"), settings)
    print(json.dumps([asdict(f) for f in findings], indent=2) if args.json else report(findings))
    return 1 if any(f.severity == "block" for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())

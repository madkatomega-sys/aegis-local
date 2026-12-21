"""The diff against its task (R4 in docs/PLAN.md), for `aegis.py review --task`.

A task is a Markdown file: a GitHub issue's body, or a local file. Its acceptance criteria are the list
items under a heading such as "Acceptance criteria" or "Done when", or, with no such heading, its
checkbox items. Code, not the model, finds them and numbers them, so the model answers about each one
by number and can't add or drop any.

The model (tier 1, the router's `aegis-review-intent` alias, through a JSON schema) says what the change
does, which criteria each changed file serves, whether each criterion is met, and which changed lines
no criterion needs. Code then holds the answer to the diff: a file or line the diff doesn't change is
dropped, a criterion it didn't answer is "unclear", and a changed file it says serves no criterion is
reported as unrelated. Nothing here fails the review: a person reads it, starting where it says to.
"""

from __future__ import annotations

import re
import time
import urllib.error
from dataclasses import asdict, dataclass, field
from typing import Any

import aegis_reviewer as rv

INTENT = "aegis-review-intent"  # router alias: tier 1, schema review_intent
MAX_CRITERIA = 10  # the review_intent schema's limit in config/router.yaml
MAX_TASK_CHARS = 6000
STATUSES = ("met", "unmet", "unclear")

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?(.*\S)")
_CHECKBOX = re.compile(r"^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+\[[ xX]\]\s+(.*\S)")
_CRITERIA = re.compile(r"acceptance|criteria|done when|definition of done|requirements", re.IGNORECASE)
_DIFF_FILE = re.compile(r"^diff --git a/(.*) b/(.*)$", re.MULTILINE)


@dataclass
class Task:
    title: str
    text: str
    criteria: list[str]


def _label(line: str) -> str | None:
    """A line that names a section without a Markdown heading, such as "Done when:" or "**Acceptance:**"."""
    text = line.strip().strip("*_").strip()
    if _ITEM.match(line) or not text.endswith(":") or len(text) > 60:
        return None
    return text[:-1]


def parse_task(text: str) -> Task:
    """The task's title and its acceptance criteria, in order. Raises ValueError when it has none."""
    lines = text.splitlines()
    title = ""
    criteria: list[str] = []
    section = found = False
    for line in lines:
        heading = _HEADING.match(line)
        name = heading.group(1) if heading else _label(line)
        if name is not None:
            title = title or (name.strip() if heading else "")
            section = bool(_CRITERIA.search(name))
            found |= section
            continue
        item = _ITEM.match(line)
        if section and item:
            criteria.append(item.group(1).strip())
        elif section and criteria and line[:1] in (" ", "\t") and line.strip():
            criteria[-1] += " " + line.strip()  # a criterion wrapped onto the next line
    if not found:
        criteria = [m.group(1).strip() for line in lines if (m := _CHECKBOX.match(line))]
    if not criteria:
        raise ValueError(
            "the task has no acceptance criteria: list them under a heading such as "
            "'## Acceptance criteria' or 'Done when:', or as checkboxes ('- [ ] ...')"
        )
    if len(criteria) > MAX_CRITERIA:
        raise ValueError(f"the task has {len(criteria)} acceptance criteria; split it (at most {MAX_CRITERIA})")
    title = title or next((x.strip() for x in lines if x.strip()), "")
    return Task(title=title[:120], text=text[:MAX_TASK_CHARS], criteria=criteria)


@dataclass
class Criterion:
    n: int
    text: str
    status: str = "unclear"
    evidence: str = ""
    explanation: str = ""


@dataclass
class Unrelated:
    path: str
    line_start: int  # 0 for a whole file the change deletes
    line_end: int
    explanation: str


@dataclass
class Intent:
    model: str
    task: Task
    summary: str = ""
    read_first: str = ""
    criteria: list[Criterion] = field(default_factory=list)
    files: dict[str, list[int] | None] = field(default_factory=dict)  # path -> criteria it serves (None: not said)
    unrelated: list[Unrelated] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    seconds: float = 0.0
    error: str = ""


SYSTEM = """You are the reviewer, checking a change against the task it was made for. You don't fix \
anything, praise the change, or comment on style.

Answer in this order:
- summary: what the change does, in two or three plain sentences.
- criteria: one entry per numbered acceptance criterion, by its number. First, in explanation, say \
in one or two sentences what the changed code does for it, tracing the code for the criterion's input; \
then evidence, the path:line of that code; then status. status is met only if the code does what the \
criterion asks; unmet if the change doesn't do it, or does it wrongly; unclear only if the diff can't \
show it either way.
- files: every changed file, with the numbers of the criteria it serves. An empty list means it \
serves none of them.
- unrelated: changed lines that no criterion needs, such as an edit to other behaviour, a changed \
default or setting, or a reformat, with new-file line numbers from the diff. Tests and docs for a \
criterion serve it. Leave it empty if everything changed is for the task.
- read_first: the changed file a person should read first to understand the change."""


def changed_paths(diff: str) -> list[str]:
    """Every file the diff touches, under its new name (its old one if it is deleted)."""
    paths = []
    for a, b in _DIFF_FILE.findall(diff):
        path = b if f"+++ b/{b}" in diff or f"rename to {b}" in diff else a
        if path not in paths:
            paths.append(path)
    return paths


def user_prompt(task: Task, bundle: dict[str, Any]) -> str:
    criteria = "\n".join(f"{n}. {text}" for n, text in enumerate(task.criteria, 1))
    parts = [
        f"The task:\n{task.text.strip()}",
        f"\nIts acceptance criteria, numbered:\n{criteria}",
        "\nThe change, numbered with new-file lines:",
        bundle["numbered"],
    ]
    if bundle.get("files"):
        parts.append("\nThe changed files as they are after the change:")
        for path, text in bundle["files"].items():
            parts.append(f"--- {path}\n{text}")
    return "\n".join(parts)


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _path(value: Any) -> str:
    return str(value or "").strip().removeprefix("b/").removeprefix("./")


def sift(raw: dict[str, Any], bundle: dict[str, Any], task: Task, intent: Intent) -> None:
    """Hold the model's answer to the diff and the task's criteria."""
    paths = changed_paths(bundle["diff"])
    anchors = bundle["anchors"]
    count = len(task.criteria)
    said: dict[int, Criterion] = {}
    for item in raw.get("criteria", []):
        n = _int(item.get("n"))
        status = str(item.get("status", ""))
        if not 1 <= n <= count or status not in STATUSES:
            intent.dropped.append(f"criterion {item.get('n')!r} with status {status!r}: no such criterion or status")
        elif n not in said:
            said[n] = Criterion(n, task.criteria[n - 1], status, str(item.get("evidence", "")),
                                str(item.get("explanation", "")))  # fmt: skip
    intent.criteria = [
        said.get(n) or Criterion(n, text, "unclear", "", "the reviewer said nothing about it")
        for n, text in enumerate(task.criteria, 1)
    ]

    intent.files = dict.fromkeys(paths)
    for item in raw.get("files", []):
        path = _path(item.get("path"))
        if path not in intent.files:
            intent.dropped.append(f"file {path}: not in the diff")
        elif intent.files[path] is None:
            serves = {_int(n) for n in item.get("serves", [])}
            intent.files[path] = sorted(n for n in serves if 1 <= n <= count)

    seen = set()
    for item in raw.get("unrelated", []):
        path = _path(item.get("path"))
        start, end = sorted((_int(item.get("line_start")), _int(item.get("line_end"))))
        if not anchors.get(path) or not rv._overlaps(start, end, anchors[path]):
            intent.dropped.append(f"unrelated {path}:{start}-{end}: not a line the diff changes")
        elif (path, start) not in seen:
            seen.add((path, start))
            intent.unrelated.append(Unrelated(path, start, end, str(item.get("explanation", ""))))
    for path, serves in intent.files.items():
        if serves == [] and not any(u.path == path for u in intent.unrelated):
            first = anchors.get(path, [[0, 0]])[0]
            intent.unrelated.append(Unrelated(path, first[0], first[1], "the file serves none of the criteria"))

    first = _path(raw.get("read_first"))
    serving = [p for p, s in intent.files.items() if s]
    intent.read_first = first if first in intent.files else (serving or paths or [""])[0]
    intent.summary = str(raw.get("summary", ""))


def check(task: Task, bundle: dict[str, Any], model: str = INTENT, router: str = rv.ROUTER) -> Intent:
    intent = Intent(model=model, task=task)
    start = time.monotonic()
    try:
        raw = rv.chat(model, SYSTEM, user_prompt(task, bundle), router)
    except (OSError, urllib.error.URLError, ValueError, KeyError) as exc:
        intent.error = f"the reviewer didn't answer ({exc}); is the stack up with its models?"
        return intent
    intent.seconds = time.monotonic() - start
    sift(raw, bundle, task, intent)
    return intent


def report(intent: Intent) -> str:
    if intent.error:
        return f"task check: {intent.error}"
    unmet = sum(c.status == "unmet" for c in intent.criteria)
    lines = [
        f"task check ({intent.model}, {intent.seconds:.0f} s): {intent.task.title}",
        f"what changed: {' '.join(intent.summary.split())}",
        f"read first: {intent.read_first}",
        "files:",
    ]
    for path, serves in intent.files.items():
        which = "not said" if serves is None else (", ".join(map(str, serves)) if serves else "none")
        lines.append(f"  {path}: serves {which}")
    lines.append(f"criteria ({unmet} unmet):" if unmet else "criteria:")
    for c in intent.criteria:
        lines.append(f"  {c.n}. [{c.status}] {c.text}")
        if c.explanation:
            lines.append(f"       {' '.join(c.explanation.split())}")
        if c.evidence:
            lines.append(f"       evidence: {' '.join(c.evidence.split())[:200]}")
    if intent.unrelated:
        lines.append(f"unrelated to the task ({len(intent.unrelated)}):")
        for u in intent.unrelated:
            where = (
                u.path
                if not u.line_start
                else f"{u.path}:{u.line_start}" + (f"-{u.line_end}" if u.line_end != u.line_start else "")
            )
            lines.append(f"  {where}: {' '.join(u.explanation.split())}")
    if intent.dropped:
        lines.append(f"dropped from the answer: {len(intent.dropped)} (not in the diff or the task)")
    return "\n".join(lines)


def as_json(intent: Intent) -> dict[str, Any]:
    out = asdict(intent)
    out["task"] = {"title": intent.task.title, "criteria": intent.task.criteria}
    out["seconds"] = round(intent.seconds, 1)
    return out

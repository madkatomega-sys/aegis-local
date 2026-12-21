"""Whether a Lean file still states what it was asked to prove.

A goal's `proof` task lists the lines its file must `keep`: a definition, the theorems' statements. They are
compared word by word, so a statement may be broken over lines or spaced differently, and a theorem's
proof may start anywhere after its `:=`. The first check looked for the exact line, which ended in
`:= by`, and refused right proofs that had put `by` on the next line.

Spaces are never added or dropped, only stretched: in Lean, `xs[0]` and `xs [0]` mean different things.

Standard library only: the goal evals (evals/goals.py) load this file too, so that they score a proof by
the rule the guard holds it to.
"""

from __future__ import annotations

import re

DECLARED = re.compile(r"^\s*(?:@\[[^\]]*\]\s*)?(?:private\s+|protected\s+)?(?:theorem|lemma)\s+([^\s({\[:]+)")
PROOF_START = re.compile(r"\s*:=\s*(?:by)?\s*$")  # where a kept line stops being the statement
WORD = re.compile(r'"(?:\\.|[^"\\])*"|[^\s"]+')  # a string is one word: the spaces in it count


def lean_code(source: str) -> str:
    """A Lean file without its comments (`--` to the end of a line, and `/- -/`, which nest)."""
    out, depth, i = [], 0, 0
    while i < len(source):
        if source.startswith("/-", i):
            depth, i = depth + 1, i + 2
        elif depth and source.startswith("-/", i):
            depth, i = depth - 1, i + 2
        elif not depth and source.startswith("--", i):
            end = source.find("\n", i)
            i = len(source) if end < 0 else end
        else:
            if not depth or source[i] == "\n":
                out.append(source[i])
            i += 1
    return "".join(out)


def statement(line: str) -> str:
    """A kept line without the `:= by` that starts its proof."""
    return PROOF_START.sub("", line).strip()


def _find(line: str, code: str) -> re.Match[str] | None:
    """Where the code holds a kept line: at the start of a line, and up to a `:=` if the proof starts
    there, or else to the end of a line."""
    stated = statement(line)
    words = [re.escape(word) for word in WORD.findall(stated or line)]
    end = r"\s*:=" if stated and PROOF_START.search(line) else r"[ \t\r]*$"
    return re.search(r"^[ \t]*" + r"\s+".join(words) + end, code, re.MULTILINE)


def missing_statements(source: str, keep: list[str]) -> list[str]:
    """The kept lines the file's code (not its comments) no longer holds."""
    code = lean_code(source)
    return [line for line in keep if _find(line, code) is None]


def kept_theorems(source: str, keep: list[str]) -> list[str]:
    """The full names of the theorems and lemmas the kept lines declare, with the namespaces they sit in."""
    code = lean_code(source)
    found = [(m.group(1), _find(line, code)) for line in keep if (m := DECLARED.match(line))]
    starts = {at.start(): name for name, at in found if at}
    names, scopes, offset = [], [], 0  # a scope is a namespace's name, or "" for a section
    for raw in code.split("\n"):
        words = raw.split()
        if words[:1] == ["namespace"] and len(words) > 1:
            scopes.append(words[1])
        elif words[:1] == ["section"]:
            scopes.append("")
        elif words[:1] == ["end"] and scopes:
            scopes.pop()
        elif offset in starts:
            names.append(".".join([s for s in scopes if s] + [starts[offset]]))
        offset += len(raw) + 1
    return names

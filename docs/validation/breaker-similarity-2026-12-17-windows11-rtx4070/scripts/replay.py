"""Replay the breaker's near-miss rule over the guard's ledger (G4).

The ledger keeps each call's digest, not its arguments, so the arguments come from the eval OpenCode
store: the code each chat ran, with its `tools.aegis.<tool>(...)` calls. Literal arguments are parsed
and matched to ledger digests; arguments built in code can't be recovered and are skipped.

    python replay.py LEDGER OPENCODE_DB OUT.json

writes every point where the rule judges a chain (two failing calls to one tool, then a third call to
it) whose arguments are all known, with difflib's score for each pair, the third call's outcome, and
the five calls after it. `embed_pairs.py` adds the embedding scores.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "services" / "mcp-guard-proxy"))
from aegis_guard.breaker import text_similarity  # noqa: E402
from aegis_guard.canonical import call_digest, canonical_json  # noqa: E402

CALL = re.compile(r"tools\.aegis\.(\w+)\(")
WORD = re.compile(r"[A-Za-z_$][\w$]*")
ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'", "`": "`"}
PROGRESS = {"code__apply_patch", "code__replace_in_file", "code__reset_workspace", "goal__read",
            "goal__close_brief", "writing__index_vault"}  # fmt: skip
WINDOW, STREAK = 12, 3


def argument_source(code: str, start: int) -> str | None:
    """The source of a call's argument, from just after its "(" to the matching ")"."""
    depth, quote, i = 0, None, start
    while i < len(code):
        c = code[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return code[start:i]
            depth -= 1
        i += 1
    return None


def literal(source: str) -> Any:
    """A JavaScript object literal as a value, or None when it isn't one (variables, templates)."""
    source = source.strip()
    if not source:
        return {}
    if "${" in source:
        return None
    out, i = [], 0
    while i < len(source):
        c = source[i]
        if c in "\"'`":
            j, text = i + 1, []
            while j < len(source) and source[j] != c:
                if source[j] == "\\" and j + 1 < len(source):
                    text.append(ESCAPES.get(source[j + 1], "\\" + source[j + 1]))
                    j += 2
                    continue
                text.append(source[j])
                j += 1
            out.append(json.dumps("".join(text)))
            i = j + 1
            continue
        word = WORD.match(source, i)
        if word:
            name = word.group(0)
            if source[word.end() :].lstrip().startswith(":"):
                out.append(json.dumps(name))
            elif name in ("true", "false", "null"):
                out.append(name)
            else:
                return None
            i = word.end()
            continue
        out.append(c)
        i += 1
    try:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", "".join(out)))
    except ValueError:
        return None


def arguments_by_digest(opencode_db: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    db = sqlite3.connect(opencode_db)
    for (data,) in db.execute("SELECT data FROM session_part WHERE type = 'tool'"):
        part = json.loads(data)
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        given = state.get("input") if isinstance(state.get("input"), dict) else {}
        code = str(given.get("code") or "")
        for call in CALL.finditer(code):
            source = argument_source(code, call.end())
            value = literal(source) if source is not None else None
            if value is not None:
                found[call_digest(call.group(1), value)] = value
    return found


def chains(ledger: str, arguments: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    db = sqlite3.connect(ledger)
    sessions: dict[str, list[tuple]] = {}
    query = "SELECT session, tool, digest, decision, rule, ok FROM events ORDER BY session, id"
    for row in db.execute(query):
        sessions.setdefault(row[0], []).append(row)
    found, unknown = [], 0
    for events in sessions.values():
        calls = [e for e in events if e[3] in ("allow", "refuse")]
        history: list[tuple[str, str, int | None]] = []
        epoch, progressed = 0, set()
        for i, (_, tool, digest, decision, rule, ok) in enumerate(calls):
            window = history[epoch:][-WINDOW:]
            previous = window[-(STREAK - 1) :] if len(window) >= STREAK - 1 else []
            judged = decision == "allow" or rule == "near_miss"
            if judged and previous and all(t == tool and o == 0 for t, _, o in previous):
                digests = [d for _, d, _ in previous] + [digest]
                if all(d in arguments for d in digests):
                    texts = [canonical_json(arguments[d]) for d in digests]
                    pairs = zip(texts, texts[1:], strict=False)
                    found.append({
                        "tool": tool, "texts": texts, "ok": ok, "rule": rule if decision == "refuse" else None,
                        "after": [(e[1], e[5]) for e in calls[i + 1 : i + 6]],
                        "difflib": [round(text_similarity(a, b), 3) for a, b in pairs],
                    })  # fmt: skip
                else:
                    unknown += 1
            if decision == "allow":
                history.append((tool, digest, ok))
                if ok == 1 and tool in PROGRESS and digest not in progressed:
                    progressed.add(digest)
                    epoch = len(history)
    return found, unknown


def main() -> None:
    ledger, opencode_db, out = sys.argv[1:4]
    found, unknown = chains(ledger, arguments_by_digest(opencode_db))
    print(f"{len(found)} chains with every argument known, {unknown} without", file=sys.stderr)
    Path(out).write_text(json.dumps(found), encoding="utf-8")


if __name__ == "__main__":
    main()

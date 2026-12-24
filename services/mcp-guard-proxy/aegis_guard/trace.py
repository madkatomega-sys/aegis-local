"""One run as one list of lines (K7, docs/design/trace.md): what each chat asked for, what the guard decided and
why, approvals, taint, the goal's log, and events a module recorded, in the order they happened.

Each line is an event of contracts.py's format, so a module's lines need no change. The guard's own have the
source "guard" and a kind from GUARD_KINDS. Arguments aren't in it: a call has their digest.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from aegis_guard import __version__
from aegis_guard.contracts import EVENTS, GUARD, event_problems
from aegis_guard.goals import MAX_LOG, GoalStore
from aegis_guard.ledger import Ledger

CALL = ("chat", "parent", "role", "goal", "brief", "tool", "digest", "decision", "rule", "reason", "ok",
        "result_digest", "tainted", "marks", "approval")  # fmt: skip
ASKED = ("tool", "digest", "arguments", "reason", "taint_sources", "carrying")


class NoTrace(LookupError):
    """Nothing is recorded for what was asked."""


def _line(ts: float, kind: str, tree: str | None, turn: str | None, data: dict[str, Any]) -> dict[str, Any]:
    said = {key: value for key, value in data.items() if value not in (None, "", [], {})}
    return {"v": EVENTS, "ts": ts, "source": GUARD, "kind": kind, "tree": tree, "turn": turn, "data": said}


def _approvals(ledger: Ledger, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """When each held call was asked about, and when that was decided. Its use is a call's own line."""
    asked: dict[str, dict[str, Any]] = {}
    for call in calls:
        if call["approval"]:
            asked.setdefault(call["approval"], call)
    lines = []
    for row in ledger.approvals(asked):
        call = asked[row["id"]]
        base = {"approval": row["id"], "chat": call["chat"]}
        place = call["tree"], call["turn"]
        lines.append(
            _line(row["created"], "approval", *place, {**base, "status": "asked"} | {k: row[k] for k in ASKED})
        )
        if row["decided"] is not None:
            status = "approved" if row["status"] == "consumed" else row["status"]
            lines.append(_line(row["decided"], "approval", *place, {**base, "status": status, "note": row["note"]}))
    return lines


def _goal(
    goal_id: str, goal: dict[str, Any], calls: list[dict[str, Any]], only: set[str] | None
) -> list[dict[str, Any]]:
    """The goal's log. An entry was written during a call, so its message is that of the chat's next line.
    `only`: leave out entries of other trees' chats."""
    lines = []
    for entry in goal["log"]:
        chat = entry.get("chat", "")
        call = (
            next((c for c in calls if c["ts"] >= entry["at"] and chat in (c["chat"], c["tree"])), None)
            if chat
            else None
        )
        if only is not None and chat and chat not in only:
            continue
        data = {"goal": goal_id, **{k: v for k, v in entry.items() if k not in ("at", "kind")}, "entry": entry["kind"]}
        place = (call["tree"], call["turn"]) if call else (chat or None, None)
        lines.append(_line(entry["at"], "goal", *place, data))
    return lines


def _merged(events: Iterable[Any], trees: set[str], first: float, last: float) -> tuple[list[dict[str, Any]], int]:
    """A module's events that belong to this run, and how many didn't. One outside any chat belongs by its time."""
    mine, others = [], 0
    for number, event in enumerate(events, 1):
        if problems := event_problems(event):
            raise ValueError(f"event {number}: {'; '.join(problems)}")
        if event["source"] == GUARD:
            raise ValueError(f"event {number}: the source {GUARD} is the guard's own")
        if event["tree"] in trees if event["tree"] is not None else first <= event["ts"] <= last:
            mine.append(event)
        else:
            others += 1
    return mine, others


def build(
    ledger: Ledger, goals: GoalStore, *, goal: str = "", chat: str = "", events: Iterable[Any] = ()
) -> list[dict]:
    """The trace of a goal, or of the tree a chat is in. The first line says what it holds."""
    tree = "" if goal else ledger.tree_of(chat)
    calls = ledger.calls(goal=goal, tree=tree)
    if goal and goals.get(goal) is None:
        raise NoTrace(f"no goal {goal}")
    if not calls and not goal:
        raise NoTrace(
            f"no calls are recorded for the chat {chat}; ones from before 0.7 don't say which chat's they are"
        )
    seen = {c["chat"] for c in calls} | {c["tree"] for c in calls}
    lines, cut = [], []
    for goal_id in [goal] if goal else sorted({c["goal"] for c in calls if c["goal"]}):
        found = goals.get(goal_id)
        if found is not None:
            lines += _goal(goal_id, found, calls, None if goal else seen)
            cut += [goal_id] if len(found["log"]) >= MAX_LOG else []
    lines += _approvals(ledger, calls)
    for call in calls:
        lines.append(_line(call["ts"], "call", call["tree"], call["turn"], {key: call[key] for key in CALL}))
    times = [line["ts"] for line in lines]
    trees = {c["tree"] for c in calls}
    mine, others = _merged(events, trees, min(times), max(times))
    lines = sorted(lines + mine, key=lambda line: line["ts"])  # stable: what led to a call stays before it
    about = {
        "goal": goal, "chat": chat, "guard": __version__, "trees": sorted(trees), "calls": len(calls),
        "module_events": len(mine), "module_events_of_other_runs": others,
        "goal_logs_cut": cut,  # these have dropped their oldest entries
    }  # fmt: skip
    return [_line(lines[0]["ts"], "run", tree or None, None, about), *lines]

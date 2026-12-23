"""What a module can count on from the kernel, and the version of each part (K6, docs/design/modules.md).

A version goes up when something that worked under it would stop working: a field or a path goes away, or
changes its meaning. Adding one doesn't change it. tests/test_contracts.py holds each version to what it was.
"""

from __future__ import annotations

import re
from typing import Any

ADMIN = 1  # the /admin/ paths
CHAT_TAG = 2  # chat.py: "v2." tags; the two shorter forms from before it are still read
MANIFEST = 1  # config/modules/NAME.toml, its `format`
EVENTS = 1  # one JSON object to a line, below

VERSIONS = {"admin": ADMIN, "chat_tag": CHAT_TAG, "manifest": MANIFEST, "events": EVENTS}

# What a module can report. `data` says more, in the module's own words.
KINDS = {
    "progress": "something the goal needs has changed",
    "stall": "nothing has changed for longer than it should",
    "limit": "the module stopped something that was outside its limits",
    "surprise": "what happened is far from what the module predicted",
    "result": "a piece of work ended",
}
# What the guard's own lines in a trace report (trace.py). No module can use its name.
GUARD = "guard"
GUARD_KINDS = {
    "run": "the trace's first line: what it holds",
    "call": "a tool call, and what was decided",
    "approval": "a held call was asked about, or decided on",
    "goal": "an entry of a goal's log",
}
MAX_EVENT = 4096  # characters in a line
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_FIELDS = {"v", "ts", "source", "kind", "tree", "turn", "data"}


def event_problems(event: Any, source: str = "") -> list[str]:
    """What is wrong with one event; empty when nothing is. `source`: the module it has to come from."""
    if not isinstance(event, dict):
        return ["not a JSON object"]
    if event.get("v") != EVENTS or isinstance(event["v"], bool):
        return [f"v must be {EVENTS}"]
    problems = [f"{key} isn't a field" for key in sorted(event.keys() - _FIELDS)]
    problems += [f"missing {key}" for key in sorted(_FIELDS - event.keys())]
    if problems:
        return problems
    ts, name = event["ts"], event["source"]
    if isinstance(ts, bool) or not isinstance(ts, int | float) or not 0 < ts < 1e11:
        problems.append("ts must be seconds since 1970")
    if not isinstance(name, str) or not _NAME.fullmatch(name) or (source and name != source):
        problems.append(f"source must be {source or 'a module name'}")
    kinds = GUARD_KINDS if name == GUARD else KINDS
    if not isinstance(event["kind"], str) or event["kind"] not in kinds:
        problems.append(f"kind must be one of {', '.join(kinds)}")
    for key in ("tree", "turn"):  # the chat at the top of the tree, and the user's message; null outside a chat
        value = event[key]
        if value is not None and not (isinstance(value, str) and _ID.fullmatch(value)):
            problems.append(f"{key} must be an ID or null")
    if not isinstance(event["data"], dict):
        problems.append("data must be an object")
    return problems

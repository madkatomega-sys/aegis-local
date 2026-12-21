"""Each chat's guard state, kept in SQLite so that it survives a restart of the guard or of OpenCode.

A chat here is one with a signed chat tag (chat.py): its ID is OpenCode's own, and stays the same when
OpenCode reconnects with a new MCP connection, as it does after either side restarts. A connection's
untagged state isn't kept: the next connection is a new one, and can't claim it.

What is kept, as of each call's end and before each call reaches its server:
- the taint: whether the chat read untrusted content and from which sources, whether it read your own
  data or used a tool that isolates it, and the fingerprints of the untrusted text (hashes only);
- the breaker: its counts since the user's last message, whether it stopped the chat and why, and the
  recent calls the loop rules look at, by digest. Their arguments aren't kept, so the near-miss rule
  starts afresh after a restart;
- the user's latest message ID, so a stopped chat resumes only on a new message, as before.

A record that can't be read fails closed: the chat comes back marked as having read untrusted content
and your own data, with incomplete fingerprints, so everything that waits on those waits. Records not
changed for `sessions.keep_days` days are deleted when the guard starts.

Held calls aren't kept here: they are in the ledger, belong to the chat, and expire when the guard restarts.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aegis_guard.breaker import BreakerConfig, BreakerDecision, CallRecord, CycleBreaker
from aegis_guard.fingerprint import Fingerprints
from aegis_guard.policy import SessionTaint

log = logging.getLogger("aegis.guard")

VERSION = 1
UNREADABLE = "unreadable saved state"
SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    chat TEXT PRIMARY KEY,
    updated REAL NOT NULL,
    state TEXT NOT NULL
);
"""


@dataclass
class SessionState:
    breaker: CycleBreaker
    taint: SessionTaint = field(default_factory=SessionTaint)
    turn: str | None = None  # the user's latest message in a tagged chat, as its tag last said
    goal: str = ""  # the goal this chat works on, once it has read one (goals.py)
    parent: str = ""  # for a subagent's chat: the chat that started it (A3)
    root: str = ""  # for a subagent's chat: the chat at the top of its tree, whose taint it shares
    role: str = ""  # the OpenCode agent the chat runs as, from its signed tag
    brief: str = ""  # for a subagent of a lead on a goal: the brief it works to (A2)
    children: list[str] = field(default_factory=list)  # subagents started since the user's last message
    scope: list[str] = field(default_factory=list, compare=False)  # its brief's files, set on each call
    chat_id: str = field(default="", compare=False)  # its chat's ID, while the guard holds it in memory
    tier: str = ""  # "tier2" once too many of its calls failed (escalation.py); "" is tier 1
    outcomes: list[bool] = field(default_factory=list)  # its latest calls' outcomes, as escalation.py counts


def _strings(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{name} must be a list of strings")
    return value


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number, 0 or more")
    return value


def _text(value: Any, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    return value


def dump(state: SessionState, prints: dict[str, Any] | None = None) -> dict[str, Any]:
    """What is saved. The breaker's recent calls only as far back as its rules look, without arguments.

    `prints`: the fingerprints' dump, when the caller has it already."""
    breaker, taint = state.breaker, state.taint
    keep_from = max(breaker.epoch_start, len(breaker.history) - max(breaker.config.window, 0))
    tripped = breaker.tripped
    return {
        "version": VERSION,
        "turn": state.turn,
        "goal": state.goal,
        "tree": {
            "parent": state.parent,
            "root": state.root,
            "role": state.role,
            "brief": state.brief,
            "children": state.children,
        },
        "escalation": {"tier": state.tier, "outcomes": state.outcomes},
        "taint": {
            "tainted": taint.tainted,
            "sources": sorted(taint.sources),
            "private": taint.private,
            "isolated": taint.isolated,
            "fingerprints": prints if prints is not None else taint.fingerprints.dump(),
        },
        "breaker": {
            "attempts": breaker.attempts,
            "consecutive_failures": breaker.consecutive_failures,
            "progress_digests": sorted(breaker.progress_digests),
            "rounds": dict(sorted(breaker.rounds.items())),
            "recent": [{"tool": r.tool, "digest": r.digest, "ok": r.ok} for r in breaker.history[keep_from:]],
            "tripped": None
            if tripped is None
            else {
                "rule": tripped.rule,
                "reason": tripped.reason,
                "digest": tripped.digest,
                "stops_chat": tripped.stops_chat,
            },
        },
    }


def load(data: Any, config: BreakerConfig) -> SessionState:
    """From dump(). Raises ValueError (or KeyError, TypeError) on anything malformed."""
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError("not a saved chat state of this version")
    t, b = data["taint"], data["breaker"]
    taint = SessionTaint(
        tainted=_flag(t["tainted"], "tainted"),
        sources=set(_strings(t["sources"], "sources")),
        private=_flag(t["private"], "private"),
        isolated=_flag(t["isolated"], "isolated"),
        fingerprints=Fingerprints.load(t["fingerprints"]),
    )
    recent = []
    for r in b["recent"]:
        ok = r["ok"]
        if ok is not None:
            _flag(ok, "ok")
        tool, digest = _text(r["tool"], "tool"), _text(r["digest"], "digest")
        recent.append(CallRecord(tool=tool or "", args="", digest=digest or "", ok=ok))
    tripped = None
    if b["tripped"] is not None:
        d = b["tripped"]
        tripped = BreakerDecision(
            allowed=False,
            rule=_text(d["rule"], "rule"),
            reason=_text(d["reason"], "reason"),
            digest=_text(d["digest"], "digest"),
            stops_chat=_flag(d["stops_chat"], "stops_chat"),
        )
    rounds = b.get("rounds", {})  # absent in states saved before the cap existed
    if not isinstance(rounds, dict):
        raise ValueError("rounds must be a mapping")
    breaker = CycleBreaker(
        config=config,
        history=recent,
        attempts=_count(b["attempts"], "attempts"),
        consecutive_failures=_count(b["consecutive_failures"], "consecutive_failures"),
        tripped=tripped,
        progress_digests=set(_strings(b["progress_digests"], "progress_digests")),
        rounds={_text(k, "rounds") or "": _count(v, "rounds") for k, v in rounds.items()},
    )
    goal = _text(data.get("goal", ""), "goal") or ""  # absent in states saved before goals
    tree = data.get("tree") or {}  # absent in states saved before A3
    if not isinstance(tree, dict):
        raise ValueError("tree must be a mapping")
    links = {k: _text(tree.get(k, ""), k) or "" for k in ("parent", "root", "role", "brief")}
    children = tree.get("children", [])
    if not isinstance(children, list) or not all(isinstance(c, str) for c in children):
        raise ValueError("children must be a list of chat IDs")
    links["children"] = children
    escalation = data.get("escalation") or {}  # absent in states saved before tier 2
    if not isinstance(escalation, dict):
        raise ValueError("escalation must be a mapping")
    outcomes = escalation.get("outcomes", [])
    if not isinstance(outcomes, list):
        raise ValueError("outcomes must be a list")
    return SessionState(
        breaker=breaker,
        taint=taint,
        turn=_text(data["turn"], "turn"),
        goal=goal,
        tier=_text(escalation.get("tier", ""), "tier") or "",
        outcomes=[_flag(o, "outcome") for o in outcomes],
        **links,
    )


def unreadable(config: BreakerConfig) -> SessionState:
    """The state of a chat whose record can't be read: every high-water mark set."""
    taint = SessionTaint(tainted=True, sources={UNREADABLE}, private=True, isolated=True)
    taint.fingerprints.incomplete = True
    return SessionState(breaker=CycleBreaker(config=config), taint=taint)


class ChatStore:
    def __init__(self, path: str | Path, keep_days: float) -> None:
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._written: dict[str, str] = {}  # chat -> the state last written, to skip writing the same again
        self._prints: dict[str, tuple[tuple[int, int, bool], dict[str, Any]]] = {}  # chat -> its packed fingerprints
        with self._lock:
            self._db.execute("DELETE FROM chats WHERE updated < ?", (time.time() - keep_days * 86400,))

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def load(self, chat: str, config: BreakerConfig) -> SessionState | None:
        """The chat's saved state; None if it has none; every mark set if its record can't be read."""
        with self._lock:
            row = self._db.execute("SELECT state FROM chats WHERE chat = ?", (chat,)).fetchone()
        if row is None:
            return None
        try:
            return load(json.loads(row[0]), config)
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("chat %s: saved state unreadable (%s); it starts with every taint mark set", chat, exc)
            return unreadable(config)

    def save(self, chat: str, state: SessionState) -> None:
        size = state.taint.fingerprints.size()
        cached = self._prints.get(chat)
        if cached is None or cached[0] != size:  # packing a long record is the costly part; only when it grew
            cached = self._prints[chat] = (size, state.taint.fingerprints.dump())
        text = json.dumps(dump(state, cached[1]), separators=(",", ":"), sort_keys=True)
        if self._written.get(chat) == text:
            return
        with self._lock:
            self._db.execute(
                "INSERT INTO chats (chat, updated, state) VALUES (?, ?, ?) "
                "ON CONFLICT (chat) DO UPDATE SET updated = excluded.updated, state = excluded.state",
                (chat, time.time(), text),
            )
        self._written[chat] = text

    def chats(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT chat FROM chats ORDER BY chat")]

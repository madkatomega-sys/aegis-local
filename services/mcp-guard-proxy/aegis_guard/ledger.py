"""SQLite audit log and approval queue.

Every tool call the guard sees is recorded with its decision and a hash of its result. Calls
held for approval wait here until the user approves or denies them out of band
(`python aegis.py approve <id>`). An approval is good for exactly one execution of exactly the
call that was held.

A held call, and the approval of it, belong to whoever asked (`owner`): the chat, when the call has a
signed chat tag, and otherwise the connection. A chat can be continued on another connection, so its
held calls outlive the one it asked on; an untagged connection's expire when it closes. Both expire
when the guard restarts, which may bring another policy, and, if a maximum age is set, that long after
the call was held, approved or not. Expired calls stay in the table, with a note saying why.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    session TEXT NOT NULL,
    tool TEXT NOT NULL,
    digest TEXT NOT NULL,
    decision TEXT NOT NULL,
    rule TEXT,
    reason TEXT,
    ok INTEGER,
    result_digest TEXT,
    tainted INTEGER NOT NULL DEFAULT 0,
    role TEXT,
    chat TEXT,      -- the chat, or the connection when a call has no chat tag
    tree TEXT,      -- the chat at the top of its tree; the chat itself when it has no parent
    parent TEXT,
    turn TEXT,      -- the user's message it came after
    goal TEXT,
    brief TEXT,
    approval TEXT,  -- the approval it asked for, or used
    marks TEXT      -- JSON: what this call marked the tree with: private, isolated, untrusted:SOURCE
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    created REAL NOT NULL,
    decided REAL,
    session TEXT NOT NULL,
    tool TEXT NOT NULL,
    digest TEXT NOT NULL,
    arguments TEXT NOT NULL,
    reason TEXT NOT NULL,
    taint_sources TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'consumed', 'expired')),
    note TEXT,
    carrying TEXT  -- JSON: argument -> the untrusted sources whose text it carries (never the text)
);
CREATE INDEX IF NOT EXISTS approvals_lookup ON approvals (session, digest, status);
"""


# Columns added to `events` since it was first made, for ledgers from before them: `role` in A2, the rest in K7.
ADDED = ("role", "chat", "tree", "parent", "turn", "goal", "brief", "approval", "marks")
INDEXES = """
CREATE INDEX IF NOT EXISTS events_tree ON events (tree);
CREATE INDEX IF NOT EXISTS events_goal ON events (goal);
CREATE INDEX IF NOT EXISTS events_chat ON events (chat);
"""


@dataclass(frozen=True)
class Place:
    """Where in a run a call was made, as its verified tag and the guard's own state say."""

    chat: str
    tree: str
    parent: str = ""
    turn: str | None = None
    goal: str = ""
    brief: str = ""


def owner(connection: str, chat_id: str = "") -> str:
    """Whose approvals a call can use. `chat_id` must come from a verified tag; the prefix keeps a chat's ID
    from ever matching a connection's."""
    return f"chat:{chat_id}" if chat_id else connection


@dataclass(frozen=True)
class PendingApproval:
    id: str
    session: str  # its owner (see `owner`)
    tool: str
    arguments: dict[str, Any]
    reason: str
    taint_sources: list[str]
    status: str
    created: float
    waiting_seconds: float
    carrying: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    updated: bool
    status: str | None  # None: no call has this id
    note: str | None = None

    def __bool__(self) -> bool:
        return self.updated


# Approvals tables made before expiry existed can't hold the 'expired' status; they are rebuilt.
MIGRATE_APPROVALS = """
ALTER TABLE approvals RENAME TO approvals_old;
DROP INDEX IF EXISTS approvals_lookup;
{schema}
INSERT INTO approvals (id, created, decided, session, tool, digest, arguments, reason, taint_sources, status)
    SELECT id, created, decided, session, tool, digest, arguments, reason, taint_sources, status FROM approvals_old;
DROP TABLE approvals_old;
"""


class Ledger:
    def __init__(self, path: str | Path, max_age: float | None = None) -> None:
        """`max_age`: seconds a held call may wait for a decision before it expires (None: no limit)."""
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._max_age = max_age
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        old = self._db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'approvals'").fetchone()
        if old and "'expired'" not in old[0]:
            approvals = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS approvals") :]
            self._db.executescript("BEGIN;" + MIGRATE_APPROVALS.format(schema=approvals) + "COMMIT;")
        self._db.executescript(SCHEMA)
        columns = {r[1] for r in self._db.execute("PRAGMA table_info(approvals)")}
        if "carrying" not in columns:  # ledgers from before per-value taint
            self._db.execute("ALTER TABLE approvals ADD COLUMN carrying TEXT")
        there = {r[1] for r in self._db.execute("PRAGMA table_info(events)")}
        for column in ADDED:
            if column not in there:
                self._db.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
        self._db.executescript(INDEXES)

    def close(self) -> None:
        self._db.close()

    def log(
        self,
        *,
        session: str,
        tool: str,
        digest: str,
        decision: str,
        rule: str | None = None,
        reason: str | None = None,
        ok: bool | None = None,
        result_digest: str | None = None,
        tainted: bool = False,
        role: str | None = None,
        place: Place | None = None,
        approval: str | None = None,
        marks: Iterable[str] = (),
    ) -> None:
        """`role`: the agent the chat runs as, from its signed tag (A2: the ledger shows which role made a call).
        `place`, `approval` and `marks` are what a trace joins on (K7)."""
        at = place or Place("", "")
        with self._lock:
            self._db.execute(
                "INSERT INTO events (ts, session, tool, digest, decision, rule, reason, ok, result_digest, tainted, "
                "role, chat, tree, parent, turn, goal, brief, approval, marks) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    time.time(),
                    session,
                    tool,
                    digest,
                    decision,
                    rule,
                    reason,
                    None if ok is None else int(ok),
                    result_digest,
                    int(tainted),
                    role or None,
                    *(value or None for value in (at.chat, at.tree, at.parent, at.turn, at.goal, at.brief)),
                    approval,
                    json.dumps(list(marks)) if marks else None,
                ),
            )

    def tree_of(self, chat: str) -> str:
        """The tree a chat's calls were in; "" if it has none recorded."""
        with self._lock:
            row = self._db.execute(
                "SELECT tree FROM events WHERE chat = ? ORDER BY id DESC LIMIT 1", (chat,)
            ).fetchone()
            row = row or self._db.execute("SELECT tree FROM events WHERE tree = ? LIMIT 1", (chat,)).fetchone()
        return row[0] if row else ""

    def _rows(self, query: str, value: str) -> list[dict[str, Any]]:
        with self._lock:
            found = self._db.execute(query, (value,))
            names = [column[0] for column in found.description]
            return [dict(zip(names, row, strict=True)) for row in found]

    def calls(self, *, goal: str = "", tree: str = "") -> list[dict[str, Any]]:
        """A goal's calls, or a tree's, oldest first."""
        by_goal = "SELECT * FROM events WHERE goal = ? ORDER BY id"
        rows = self._rows(by_goal if goal else "SELECT * FROM events WHERE tree = ? ORDER BY id", goal or tree)
        for row in rows:
            row["ok"] = None if row["ok"] is None else bool(row["ok"])
            row["tainted"] = bool(row["tainted"])
            row["marks"] = json.loads(row["marks"]) if row["marks"] else []
        return rows

    def approvals(self, ids: Iterable[str]) -> list[dict[str, Any]]:
        """These approvals, whatever became of them, with their arguments' names and not the arguments."""
        rows = [row for i in ids for row in self._rows("SELECT * FROM approvals WHERE id = ?", i)]
        for row in rows:
            row["arguments"] = sorted(json.loads(row["arguments"]))
            row["taint_sources"] = json.loads(row["taint_sources"])
            row["carrying"] = json.loads(row["carrying"]) if row["carrying"] else {}
        return rows

    def request_approval(
        self,
        *,
        session: str,
        tool: str,
        digest: str,
        arguments: dict[str, Any],
        reason: str,
        taint_sources: list[str],
        carrying: dict[str, list[str]] | None = None,
    ) -> str:
        """Return the id of a pending approval for this call, creating one if needed."""
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM approvals WHERE session = ? AND digest = ? AND status = 'pending'", (session, digest)
            ).fetchone()
            if row:
                return row[0]
            approval_id = uuid.uuid4().hex[:8]
            self._db.execute(
                "INSERT INTO approvals "
                "(id, created, session, tool, digest, arguments, reason, taint_sources, status, carrying) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    approval_id,
                    time.time(),
                    session,
                    tool,
                    digest,
                    json.dumps(arguments, sort_keys=True),
                    reason,
                    json.dumps(sorted(taint_sources)),
                    json.dumps(carrying or {}, sort_keys=True),
                ),
            )
            return approval_id

    def consume_approval(self, session: str, digest: str) -> str | None:
        """If this exact call was approved, mark the approval used and return its ID."""
        self.expire_stale()  # an approval past its age isn't good, whether or not anyone has listed them since
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM approvals WHERE session = ? AND digest = ? AND status = 'approved' "
                "ORDER BY decided LIMIT 1",
                (session, digest),
            ).fetchone()
            if not row:
                return None
            self._db.execute("UPDATE approvals SET status = 'consumed' WHERE id = ?", (row[0],))
            return row[0]

    def expire(self, *, note: str, sessions: Iterable[str] = (), before: float | None = None, tools: str = "") -> int:
        """Expire undecided and unused approvals of these sessions, created before `before`, or for the tools
        whose names start with `tools`.

        Returns how many expired.
        """
        now = time.time()
        expired = 0
        with self._lock:
            for session in sessions:
                expired += self._db.execute(
                    "UPDATE approvals SET status = 'expired', decided = ?, note = ? "
                    "WHERE status IN ('pending', 'approved') AND session = ?",
                    (now, note, session),
                ).rowcount
            if tools:
                expired += self._db.execute(
                    "UPDATE approvals SET status = 'expired', decided = ?, note = ? "
                    "WHERE status IN ('pending', 'approved') AND substr(tool, 1, ?) = ?",
                    (now, note, len(tools), tools),
                ).rowcount
            if before is not None:
                expired += self._db.execute(
                    "UPDATE approvals SET status = 'expired', decided = ?, note = ? "
                    "WHERE status IN ('pending', 'approved') AND created < ?",
                    (now, note, before),
                ).rowcount
        return expired

    def expire_stale(self) -> int:
        """Expire calls that have waited longer than the maximum age, if one is set."""
        if self._max_age is None:
            return 0
        minutes = self._max_age / 60
        age = f"{minutes / 60:g} h" if minutes >= 60 else f"{minutes:g} min"
        return self.expire(note=f"nobody decided on it within {age}", before=time.time() - self._max_age)

    def decide(self, approval_id: str, approve: bool) -> Decision:
        self.expire_stale()
        with self._lock:
            cur = self._db.execute(
                "UPDATE approvals SET status = ?, decided = ? WHERE id = ? AND status = 'pending'",
                ("approved" if approve else "denied", time.time(), approval_id),
            )
            if cur.rowcount == 1:
                return Decision(True, "approved" if approve else "denied")
            row = self._db.execute("SELECT status, note FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return Decision(False, row[0], row[1]) if row else Decision(False, None)

    def pending(self) -> list[PendingApproval]:
        self.expire_stale()
        with self._lock:
            rows = self._db.execute(
                "SELECT id, session, tool, arguments, reason, taint_sources, status, created, carrying "
                "FROM approvals WHERE status = 'pending' ORDER BY created"
            ).fetchall()
        now = time.time()
        return [
            PendingApproval(
                id=r[0],
                session=r[1],
                tool=r[2],
                arguments=json.loads(r[3]),
                reason=r[4],
                taint_sources=json.loads(r[5]),
                status=r[6],
                created=r[7],
                waiting_seconds=round(max(0.0, now - r[7]), 1),
                carrying=json.loads(r[8]) if r[8] else {},
            )
            for r in rows
        ]

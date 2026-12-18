"""Circuit breaker for agent tool loops.

A language model can't reliably tell from inside its own reasoning that it is stuck. This module
watches the sequence of tool calls from outside and trips when the pattern shows no progress:

- budget:       too many attempted calls in one session
- failures:     too many failing results in a row
- repeat:       the same call (tool + canonical args) too often within the window
- retry:        repeating a call that already failed
- oscillation:  a short cycle of calls repeating (A,B,A,B or A,B,C,A,B,C)
- near-miss:    a streak of failing calls to one tool with nearly identical arguments
- rounds:       more calls to a capped tool than its rule allows per turn (a review loop's rounds)

A successful call to a tool that changes what later calls observe (a "progress" tool, such as
applying a patch) starts a new epoch: the repeat, retry, oscillation, and near-miss rules look only
at calls made since. Running the tests, fixing the code, and running the same tests again is how
work gets done, not a loop. Repeating a progress call with arguments it already succeeded with
doesn't count, so re-applying the same change can't be used to wipe the history. The budget and
the consecutive-failure count run from the user's last message, and a progress call doesn't break a
failure streak: five failed test runs in a row pause the chat even with a different patch before each.

A tool rule's `max_per_turn` caps one kind of call since the user's last message, however its
arguments change: a fix-and-review loop gets that many reviews, then has to hand its findings to
the user. Like the loop rules, it refuses only the call.

A loop rule (repeat, retry, oscillation, near-miss) refuses only the call that matches it; the chat
keeps its tools, and the refusal counts as a failure. The budget and the failure streak stop the
whole chat: every call is refused until the user's next message in it (`new_turn`), which starts
the counts and the history afresh. A call the user approved is exempt from that stop, since the
approval is the user's word.

The near-miss rule calls two calls' canonical arguments similar when difflib's ratio says so, or when
the embedding model does (G4). Embeddings catch a loop that rewords its arguments each time (tabs for
spaces in a replacement, a patch rewritten from scratch), which difflib misses. The guard asks the
writing auditor for those scores only when a streak is already there (`near_miss_chain`), and passes
them to `check`; without them, the rule is difflib's alone, so it is deterministic either way.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from aegis_guard.canonical import call_digest, canonical_json

Similarity = Callable[[str, str], float]


def text_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


@dataclass(frozen=True)
class BreakerConfig:
    max_tool_calls: int = 80
    max_consecutive_failures: int = 5
    window: int = 12
    max_identical_calls: int = 3
    max_identical_failures: int = 1
    oscillation_periods: tuple[int, ...] = (2, 3)
    oscillation_repeats: int = 2
    near_miss_similarity: float = 0.92
    near_miss_embedding: float = 0.0  # cosine similarity of embeddings; off unless the policy sets one
    near_miss_streak: int = 3

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> BreakerConfig:
        budgets = policy.get("budgets", {})
        breaker = policy.get("breaker", {})
        near = breaker.get("near_miss", {})
        return cls(
            max_tool_calls=int(budgets.get("max_tool_calls_per_session", cls.max_tool_calls)),
            max_consecutive_failures=int(budgets.get("max_consecutive_failures", cls.max_consecutive_failures)),
            window=int(breaker.get("window", cls.window)),
            max_identical_calls=int(breaker.get("max_identical_calls", cls.max_identical_calls)),
            max_identical_failures=int(breaker.get("max_identical_failures", cls.max_identical_failures)),
            oscillation_periods=tuple(int(p) for p in breaker.get("oscillation_periods", cls.oscillation_periods)),
            oscillation_repeats=int(breaker.get("oscillation_repeats", cls.oscillation_repeats)),
            near_miss_similarity=float(near.get("similarity", cls.near_miss_similarity)),
            near_miss_embedding=float(near.get("embedding_similarity", cls.near_miss_embedding)),
            near_miss_streak=int(near.get("failing_streak", cls.near_miss_streak)),
        )


@dataclass
class CallRecord:
    tool: str
    args: str
    digest: str
    ok: bool | None = None


@dataclass(frozen=True)
class BreakerDecision:
    allowed: bool
    rule: str | None = None
    reason: str | None = None
    digest: str | None = None
    stops_chat: bool = False  # True for the budget and failure rules, which hold until the user's next message


@dataclass
class CycleBreaker:
    config: BreakerConfig = field(default_factory=BreakerConfig)
    similarity: Similarity = text_similarity
    history: list[CallRecord] = field(default_factory=list)
    attempts: int = 0
    consecutive_failures: int = 0
    tripped: BreakerDecision | None = None
    epoch_start: int = 0
    progress_digests: set[str] = field(default_factory=set)
    rounds: dict[str, int] = field(default_factory=dict)  # calls this turn, per capped tool rule

    def check(
        self,
        tool: str,
        arguments: Any,
        approved: bool = False,
        cap: tuple[str, int] | None = None,
        embedding: dict[tuple[str, str], float] | None = None,
    ) -> BreakerDecision:
        """Decide whether a call may run. Allowed calls are added to the history.

        ``approved`` marks a call the user approved: the chat-wide stop doesn't apply to it, but the
        loop rules still do. ``cap`` is the call's tool rule and its `max_per_turn`, when it has one.
        ``embedding`` holds embedding similarities of canonical argument pairs, for the near-miss rule."""
        self.attempts += 1
        if self.tripped is not None and not approved:
            return self.tripped

        args = canonical_json(arguments or {})
        digest = call_digest(tool, arguments)
        if not approved:
            stop = self._stop(digest)
            if stop is not None:
                self.tripped = stop
                return stop
        decision = self._loop(tool, args, digest, embedding or {})
        if decision.allowed and cap is not None and self.rounds.get(cap[0], 0) >= cap[1]:
            reason = f"{tool} already ran {cap[1]} times since the user's last message, the most its rule allows"
            decision = self._trip("rounds", reason, digest)
        if not decision.allowed:
            self.consecutive_failures += 1  # a refused call is a failed step, so refusals can't go on forever
            return decision

        self.history.append(CallRecord(tool=tool, args=args, digest=digest))
        if cap is not None:
            self.rounds[cap[0]] = self.rounds.get(cap[0], 0) + 1
        return BreakerDecision(allowed=True, digest=digest)

    def record_result(self, digest: str, ok: bool, progress: bool = False) -> None:
        """Attach the outcome to the most recent pending call with this digest.

        ``progress`` marks a tool whose success changes what later calls observe. The first
        success of each distinct progress call starts a new epoch.
        """
        for record in reversed(self.history):
            if record.digest == digest and record.ok is None:
                record.ok = ok
                break
        if not ok:
            self.consecutive_failures += 1
        elif not progress:
            self.consecutive_failures = 0
        if ok and progress:
            self.note_progress(digest)

    def note_progress(self, digest: str) -> None:
        """A call changed what later calls see, made in this chat or by a subagent below it: repeating an
        earlier call is worth while again. Only the first success of each distinct call counts."""
        if digest not in self.progress_digests:
            self.progress_digests.add(digest)
            self.epoch_start = len(self.history)

    def charge(self, digest: str) -> BreakerDecision | None:
        """Count a call a chat below this one makes (A3): the tree's calls come out of this chat's budget.
        Returns the stop if this chat is stopped, or this call stops it; the call is then refused."""
        self.attempts += 1
        if self.tripped is None:
            self.tripped = self._stop(digest)
        return self.tripped

    def note_attempt(self) -> None:
        """Count an attempt that never reached check() (held for approval, denied by policy)."""
        self.attempts += 1

    def new_turn(self) -> None:
        """The user sent a new message in this chat: the stop, the counts and the history start afresh."""
        self.reset()

    def reset(self) -> None:
        self.history.clear()
        self.attempts = 0
        self.consecutive_failures = 0
        self.tripped = None
        self.epoch_start = 0
        self.progress_digests.clear()
        self.rounds.clear()

    @property
    def remaining_budget(self) -> int:
        return max(0, self.config.max_tool_calls - self.attempts)

    @property
    def stopped(self) -> bool:
        """Whether this chat's next call would be refused whatever it is, until the user's next message."""
        return (
            self.tripped is not None
            or self.remaining_budget <= 0
            or self.consecutive_failures >= self.config.max_consecutive_failures
        )

    # -- rules -----------------------------------------------------------------------------

    def _trip(self, rule: str, reason: str, digest: str) -> BreakerDecision:
        return BreakerDecision(allowed=False, rule=rule, reason=reason, digest=digest)

    def _stop(self, digest: str) -> BreakerDecision | None:
        cfg = self.config
        if self.attempts > cfg.max_tool_calls:
            reason = f"this chat used its budget of {cfg.max_tool_calls} tool calls since the user's last message"
            return BreakerDecision(allowed=False, rule="budget", reason=reason, digest=digest, stops_chat=True)
        if self.consecutive_failures >= cfg.max_consecutive_failures:
            reason = f"{self.consecutive_failures} tool calls failed or were refused in a row"
            return BreakerDecision(allowed=False, rule="failures", reason=reason, digest=digest, stops_chat=True)
        return None

    def near_miss_chain(self, tool: str, arguments: Any) -> list[str] | None:
        """The canonical arguments the near-miss rule would compare for this call, oldest first: the
        failing streak to the same tool before it, then its own. None when there is no such streak, or
        when difflib alone already finds every pair similar, so nothing is left for embeddings to decide."""
        cfg = self.config
        streak = cfg.near_miss_streak
        if streak < 2 or cfg.near_miss_embedding <= 0:
            return None
        epoch = self.history[self.epoch_start :]
        window = epoch[-cfg.window :] if cfg.window > 0 else []
        if len(window) < streak - 1:
            return None
        previous = window[-(streak - 1) :]
        if not all(r.tool == tool and r.ok is False for r in previous):
            return None
        chain = [r.args for r in previous] + [canonical_json(arguments or {})]
        pairs = zip(chain, chain[1:], strict=False)
        if all(self.similarity(a, b) >= cfg.near_miss_similarity for a, b in pairs):
            return None
        return chain

    def _similar(self, a: str, b: str, embedding: dict[tuple[str, str], float]) -> bool:
        cfg = self.config
        if self.similarity(a, b) >= cfg.near_miss_similarity:
            return True
        score = embedding.get((a, b))
        return cfg.near_miss_embedding > 0 and score is not None and score >= cfg.near_miss_embedding

    def _loop(self, tool: str, args: str, digest: str, embedding: dict[tuple[str, str], float]) -> BreakerDecision:
        cfg = self.config
        epoch = self.history[self.epoch_start :]
        window = epoch[-cfg.window :] if cfg.window > 0 else []
        same = [r for r in window if r.digest == digest]
        failed_same = sum(1 for r in same if r.ok is False)
        if failed_same >= cfg.max_identical_failures:
            return self._trip("retry", f"{tool} was already called with identical arguments and failed", digest)
        if len(same) + 1 > cfg.max_identical_calls:
            return self._trip(
                "repeat",
                f"{tool} called with identical arguments {len(same) + 1} times in the last {cfg.window} calls",
                digest,
            )

        sequence = [r.digest for r in window] + [digest]
        for period in cfg.oscillation_periods:
            if _is_oscillating(sequence, period, cfg.oscillation_repeats):
                return self._trip("oscillation", f"calls are cycling with period {period} without progress", digest)

        streak = cfg.near_miss_streak
        if streak >= 2 and len(window) >= streak - 1:
            previous = window[-(streak - 1) :]
            if all(r.tool == tool and r.ok is False for r in previous):
                chain = [r.args for r in previous] + [args]
                if all(self._similar(a, b, embedding) for a, b in zip(chain, chain[1:], strict=False)):
                    return self._trip(
                        "near_miss", f"{streak} near-identical calls to {tool}, the earlier ones all failing", digest
                    )

        return BreakerDecision(allowed=True, digest=digest)


def _is_oscillating(sequence: Sequence[str], period: int, repeats: int) -> bool:
    span = period * repeats
    if period < 2 or len(sequence) < span:
        return False
    tail = sequence[-span:]
    pattern = tail[:period]
    if len(set(pattern)) < 2:
        return False  # a single repeated call is the "repeat" rule's job
    return all(tail[i] == pattern[i % period] for i in range(span))

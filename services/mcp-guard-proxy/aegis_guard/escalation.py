"""Which tier a chat's model runs on: tier 1, or tier 2 once too many of the chat's calls have failed.

Tier 2 is a larger model that shares tier 1's GPU (docs/GUIDE.md, "When the model keeps failing"). The guard
sees each call's outcome, so it decides, in two ways:

- On a goal, once a task's check has failed `task_failures` times, the task moves up (goals.py), and so does
  the chat doing its work: the one that ran the check, or the subagent with the task's brief, and every later
  subagent briefed on it. A small model that goes round on one task fails its check now and then, with calls
  that work in between, so this is the count that catches it.
- Once `failures` of a chat's latest `window` calls that ran have failed, the chat moves up, and on a goal so
  does the task of its brief. A call fails when its tool returned an error, as a check does when its tests
  fail; a call the guard refused never ran, and neither counts.

A chat working alone, as one of the roles in `solo` (the builder), starts on tier 2 and stays there: with one
agent the larger model finished every task of the long-horizon evals, sooner than tier 1 moving up after three
failed checks (docs/GUIDE.md). A lead stays on tier 1, and so do the subagents it starts until their task moves:
with several on one GPU, the larger model's slower turns cost more than they saved.

A lead that hands a goal's tasks out stays on tier 1 either way: the task that failed moves, with the subagent
working on it, and a lead on tier 2 between subagents on tier 1 would swap the models at every turn. The briefs
the guard refused a lead are its rules at work, not a task failing, so they don't count. A chat that moves up stays up:
moving back would bring the same failures back. The router asks the guard which tier a chat is on before each
of its model requests (`GET /chats/{chat}/tier`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STRONG = "tier2"


@dataclass(frozen=True)
class EscalationConfig:
    enabled: bool = False  # on only when a tier 2 is running (AEGIS_TIER2_ENABLED)
    window: int = 8
    failures: int = 4
    task_failures: int = 3
    solo: tuple[str, ...] = ()  # roles whose chat starts on tier 2 when it has no parent

    @classmethod
    def from_policy(cls, policy: dict[str, Any], enabled: bool) -> EscalationConfig:
        raw = policy.get("escalation", {}) or {}
        window = int(raw.get("window", cls.window))
        failures = int(raw.get("failures", cls.failures))
        task_failures = int(raw.get("task_failures", cls.task_failures))
        if not 1 <= failures <= window:
            raise ValueError("escalation.failures must be between 1 and escalation.window")
        if task_failures < 1:
            raise ValueError("escalation.task_failures must be 1 or more")
        solo = raw.get("solo", []) or []
        if not isinstance(solo, list) or not all(isinstance(r, str) and r for r in solo):
            raise ValueError("escalation.solo must be a list of role names")
        on = enabled and bool(raw.get("enabled", True))
        return cls(enabled=on, window=window, failures=failures, task_failures=task_failures, solo=tuple(solo))


def starts_on_tier2(config: EscalationConfig, role: str, parent: str) -> bool:
    """Whether a chat runs on tier 2 from its first call: it works alone (no parent) as one of the solo roles."""
    return config.enabled and not parent and role in config.solo


def note(outcomes: list[bool], ok: bool, config: EscalationConfig) -> bool:
    """Add a call's outcome to a chat's latest ones (changed in place). True if they now call for tier 2."""
    outcomes.append(ok)
    del outcomes[: -config.window]
    return config.enabled and outcomes.count(False) >= config.failures


def moved_note(config: EscalationConfig) -> str:
    return (
        f"[AEGIS] {config.failures} of this chat's last {config.window} calls failed, so from your next step on "
        "this chat runs on the larger model (tier 2). Read the latest errors again, and take a different approach."
    )


def task_note(tasks: str) -> str:
    return (
        f"[AEGIS] The check for {tasks} has failed too often on tier 1, so the task moved to the larger model "
        "(tier 2), and so does this chat from your next step on. Read the failure again, and take a different approach."
    )


def lead_note(tasks: str) -> str:
    return (
        f"[AEGIS] The check for {tasks} has failed too often on tier 1, so the task moved to the larger model "
        "(tier 2): the subagent working to its brief moves with it, and so does the next one briefed on it."
    )

"""Tool policy and session taint.

Decides, for each tool call, whether it runs, is held for the user's approval, or is denied.
The inputs are the tool name, the policy file, and the session's taint state. No model is
involved, and anything that can't be evaluated is denied.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from aegis_guard.fingerprint import JOINED, Fingerprints


class Action(StrEnum):
    ALLOW = "allow"
    HOLD = "hold"
    DENY = "deny"


class Approval(StrEnum):
    ALWAYS = "always"
    WHEN_TAINTED = "when_tainted"
    # Mutating tools, opt-in: in a tainted session, only when the arguments carry untrusted text
    # (fingerprint.py). It misses influence without copying; see docs/design/per-value-taint.md.
    WHEN_CARRYING = "when_carrying"
    NEVER = "never"
    WHEN_PRIVATE = "when_private"  # outbound tools: after the session read the user's data
    WHEN_EXPOSED = "when_exposed"  # outbound tools: after it read both the user's data and untrusted content


MUTATING_APPROVALS = {Approval.ALWAYS, Approval.WHEN_TAINTED, Approval.WHEN_CARRYING, Approval.NEVER}
OUTBOUND_APPROVALS = {Approval.ALWAYS, Approval.WHEN_PRIVATE, Approval.WHEN_EXPOSED, Approval.NEVER}


class Trust(StrEnum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


@dataclass(frozen=True)
class ToolRule:
    match: str
    mutating: bool = False
    deny: bool = False
    approval: Approval | None = None
    progress: bool = False  # a success changes what later calls observe (see breaker.py)
    private: bool = False  # returns the user's own data: code, notes, repositories
    outbound: bool = False  # sends its arguments off the machine, so they can carry data out
    isolates: bool = False  # after this tool is used, private tools wait for approval
    max_per_turn: int = 0  # calls allowed since the user's last message (0: no cap); see breaker.py

    def matches(self, tool: str) -> bool:
        return fnmatch.fnmatchcase(tool, self.match)


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    rule: str | None = None
    carrying: dict[str, list[str]] = field(default_factory=dict)  # argument -> untrusted sources it carries


@dataclass
class SessionTaint:
    """High-water marks: once set, each stays set for the session."""

    tainted: bool = False
    sources: set[str] = field(default_factory=set)
    private: bool = False  # the session has read the user's own data
    isolated: bool = False  # the session has used a tool that keeps private data out
    fingerprints: Fingerprints = field(default_factory=Fingerprints)  # of the untrusted text it received

    def mark(self, source: str) -> None:
        self.tainted = True
        self.sources.add(source)

    def record(self, source: str, text: str) -> None:
        """Untrusted text this session received (or was shown in its place): mark, and fingerprint it."""
        self.mark(source)
        self.fingerprints.add(text, source)

    def unreadable(self, source: str) -> None:
        """An untrusted result that couldn't be read as text: what it carried is unknown."""
        self.mark(source)
        self.fingerprints.incomplete = True


@dataclass(frozen=True)
class TaintConfig:
    quarantine: bool = True
    extractor_alias: str = "aegis-extractor"
    max_verbatim_chars: int = 400
    max_input_chars: int = 40000
    on_extractor_failure: str = "deny"


@dataclass(frozen=True)
class Role:
    """What a subagent may do, by its role (A3): the tools it may call, and its own call budget."""

    name: str
    tools: tuple[str, ...]
    max_tool_calls: int

    def allows(self, tool: str) -> bool:
        return any(fnmatch.fnmatchcase(tool, pattern) for pattern in self.tools)


def _roles(raw: Any) -> dict[str, Role]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("roles must map each subagent role to its tools and max_tool_calls")
    roles = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict) or set(entry) != {"tools", "max_tool_calls"}:
            raise ValueError(f"roles.{name}: give exactly tools and max_tool_calls")
        tools, cap = entry["tools"], entry["max_tool_calls"]
        if not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools):
            raise ValueError(f"roles.{name}.tools must be a list of tool patterns")
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ValueError(f"roles.{name}.max_tool_calls must be a whole number above 0")
        roles[str(name)] = Role(str(name), tuple(tools), cap)
    return roles


@dataclass(frozen=True)
class Policy:
    rules: tuple[ToolRule, ...]
    default_for_mutating: Approval
    taint: TaintConfig
    roles: dict[str, Role] = field(default_factory=dict)  # a subagent's tools, by role (A3)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Policy:
        rules = []
        for entry in raw.get("tools", []):
            approval = Approval(entry["approval"]) if entry.get("approval") else None
            mutating, outbound = bool(entry.get("mutating", False)), bool(entry.get("outbound", False))
            if mutating and outbound:
                raise ValueError(f"{entry['match']}: a tool is either mutating or outbound; changes are held anyway")
            allowed = OUTBOUND_APPROVALS if outbound else MUTATING_APPROVALS
            if approval is not None and approval not in allowed:
                raise ValueError(f"{entry['match']}: approval {approval} doesn't apply to this kind of tool")
            cap = entry.get("max_per_turn", 0)
            if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
                raise ValueError(f"{entry['match']}: max_per_turn must be a whole number, 0 for no cap")
            rules.append(
                ToolRule(
                    match=str(entry["match"]),
                    mutating=mutating,
                    deny=bool(entry.get("deny", False)),
                    approval=approval,
                    progress=bool(entry.get("progress", False)),
                    private=bool(entry.get("private", False)),
                    outbound=outbound,
                    isolates=bool(entry.get("isolates", False)),
                    max_per_turn=cap,
                )
            )
        approvals = raw.get("approvals", {})
        taint = raw.get("taint", {})
        on_failure = str(taint.get("on_extractor_failure", "deny"))
        if on_failure not in {"deny", "raw_with_warning"}:
            raise ValueError(f"unknown on_extractor_failure: {on_failure}")
        default = Approval(approvals.get("default_for_mutating", "when_tainted"))
        if default not in {Approval.ALWAYS, Approval.WHEN_TAINTED, Approval.NEVER}:
            raise ValueError(f"default_for_mutating can't be {default}: set when_carrying on a tool rule instead")
        return cls(
            rules=tuple(rules),
            roles=_roles(raw.get("roles")),
            default_for_mutating=default,
            taint=TaintConfig(
                quarantine=bool(taint.get("quarantine", True)),
                extractor_alias=str(taint.get("extractor_alias", "aegis-extractor")),
                max_verbatim_chars=int(taint.get("max_verbatim_chars", 400)),
                max_input_chars=int(taint.get("max_input_chars", 40000)),
                on_extractor_failure=on_failure,
            ),
        )

    def rule_for(self, tool: str) -> ToolRule | None:
        for rule in self.rules:
            if rule.matches(tool):
                return rule
        return None

    def is_visible(self, tool: str) -> bool:
        """Tools with no rule, or a deny rule, are hidden from tools/list."""
        rule = self.rule_for(tool)
        return rule is not None and not rule.deny

    def decide(self, tool: str, session: SessionTaint, arguments: dict[str, Any] | None = None) -> Decision:
        decision = self._decide(tool, session, arguments or {})
        if decision.action is Action.HOLD and not decision.carrying and session.tainted:
            # Whatever the mode, a held call says which of its arguments carry untrusted text.
            carrying = session.fingerprints.carried_by(arguments or {})
            if carrying:
                return Decision(decision.action, decision.reason, decision.rule, carrying)
        return decision

    def _decide(self, tool: str, session: SessionTaint, arguments: dict[str, Any]) -> Decision:
        rule = self.rule_for(tool)
        if rule is None:
            return Decision(Action.DENY, f"no policy rule matches {tool}")
        if rule.deny:
            return Decision(Action.DENY, f"{tool} is denied by policy", rule.match)
        if rule.private and session.isolated:
            return Decision(Action.HOLD, f"{tool} reads your own data and this session has used the web", rule.match)
        if rule.outbound:
            return self._decide_outbound(tool, rule, session)
        if not rule.mutating:
            return Decision(Action.ALLOW, "read-only tool", rule.match)

        approval = rule.approval or self.default_for_mutating
        if approval is Approval.ALWAYS:
            return Decision(Action.HOLD, f"{tool} always requires approval", rule.match)
        if approval is Approval.WHEN_TAINTED and session.tainted:
            sources = ", ".join(sorted(session.sources)) or "unknown"
            return Decision(
                Action.HOLD,
                f"{tool} changes state and this session has read untrusted content from: {sources}",
                rule.match,
            )
        if approval is Approval.WHEN_CARRYING and session.tainted:
            sources = ", ".join(sorted(session.sources)) or "unknown"
            if session.fingerprints.incomplete:
                return Decision(
                    Action.HOLD,
                    f"{tool} changes state, and this session's record of the untrusted content it read "
                    f"(from: {sources}) is incomplete, so its arguments can't be cleared",
                    rule.match,
                )
            carrying = session.fingerprints.carried_by(arguments)
            if carrying:
                where = "; ".join(
                    f"{'its arguments together' if arg == JOINED else arg} carry text from {', '.join(found)}"
                    for arg, found in carrying.items()
                )
                return Decision(Action.HOLD, f"{tool} changes state and {where}", rule.match, carrying)
            return Decision(
                Action.ALLOW, "mutating tool whose arguments carry no untrusted text (when_carrying)", rule.match
            )
        return Decision(Action.ALLOW, "mutating tool allowed in an untainted session", rule.match)

    @staticmethod
    def _decide_outbound(tool: str, rule: ToolRule, session: SessionTaint) -> Decision:
        approval = rule.approval or Approval.WHEN_PRIVATE
        if approval is Approval.ALWAYS:
            return Decision(Action.HOLD, f"{tool} sends its arguments off this machine", rule.match)
        exposed = session.private and (approval is Approval.WHEN_PRIVATE or session.tainted)
        if approval is not Approval.NEVER and exposed:
            return Decision(
                Action.HOLD,
                f"{tool} sends its arguments off this machine and this session has read your own data",
                rule.match,
            )
        return Decision(Action.ALLOW, "outbound tool allowed in this session", rule.match)

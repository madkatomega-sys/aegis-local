"""MCP guard proxy: the only MCP server the IDE talks to.

Speaks Streamable HTTP MCP to the client (JSON responses, no server-initiated streams) and fans
out to upstream servers: the loaded modules', and those in mcp-servers.yaml. Every tools/call passes through, in order:

    policy (deny / hold / allow)  ->  circuit breaker  ->  upstream  ->  taint + quarantine  ->  ledger

Two bearer tokens protect it. The client token (given to OpenCode) is required on /mcp and
/status; the admin token (held only by aegis.py) is required to approve calls or reset sessions.
Sandbox containers can reach this service over their networks but hold neither token.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hmac
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from aegis_guard import __version__, chat, contracts, escalation, trace
from aegis_guard.breaker import BreakerConfig, CycleBreaker
from aegis_guard.canonical import call_digest, content_digest
from aegis_guard.chatstore import ChatStore, SessionState
from aegis_guard.escalation import STRONG, EscalationConfig
from aegis_guard.goals import (
    FAILURE_KEY,
    GoalError,
    GoalServer,
    GoalStore,
    _with_note,
    in_scope,
    named_paths,
    summary,
    written_paths,
)
from aegis_guard.goals import SOURCE as GOAL_NOTES
from aegis_guard.ledger import Ledger, Place, owner
from aegis_guard.modules import ModuleError, Modules
from aegis_guard.policy import Action, Policy, SessionTaint, Trust
from aegis_guard.quarantine import (
    build_extraction_request,
    content_to_text,
    neutralize,
    parse_extraction,
    render_origins,
    render_quarantined,
    split_origins,
)
from aegis_guard.upstream import ServerSpec, UpstreamClient, UpstreamError

log = logging.getLogger("aegis.guard")

SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")


def _read_yaml(path: str) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _max_age(raw_policy: dict[str, Any]) -> float | None:
    """Seconds a held call may wait for a decision, from `approvals.expire_after_minutes` (0: no limit)."""
    minutes = (raw_policy.get("approvals") or {}).get("expire_after_minutes", 1440)
    if isinstance(minutes, bool) or not isinstance(minutes, int | float) or minutes < 0:
        raise ValueError(f"approvals.expire_after_minutes must be a number of minutes, 0 or more, not {minutes!r}")
    return minutes * 60 if minutes else None


def _keep_days(raw_policy: dict[str, Any]) -> float:
    """Days a chat's saved state is kept after its last change, from `sessions.keep_days` (0: not saved)."""
    days = (raw_policy.get("sessions") or {}).get("keep_days", 30)
    if isinstance(days, bool) or not isinstance(days, int | float) or days < 0:
        raise ValueError(f"sessions.keep_days must be a number of days, 0 or more, not {days!r}")
    return days


def _require_token(name: str) -> str:
    token = os.environ.get(name, "")
    if len(token) < 24:
        raise RuntimeError(f"{name} is missing or too short; start the stack with `python aegis.py up`")
    return token


@asynccontextmanager
async def lifespan(app: FastAPI):
    raw_policy = _read_yaml(os.environ.get("AEGIS_POLICY", "/config/policy.yaml"))
    raw_servers = _read_yaml(os.environ.get("AEGIS_SERVERS", "/config/mcp-servers.yaml"))
    app.state.client_token = _require_token("AEGIS_CLIENT_TOKEN")
    app.state.admin_token = _require_token("AEGIS_ADMIN_TOKEN")
    kernel_policy = Policy.from_dict(raw_policy)
    app.state.breaker_config = BreakerConfig.from_policy(raw_policy)
    # Tier 2 is there only when aegis.py started one; without it no chat moves up (escalation.py).
    tier2 = os.environ.get("AEGIS_TIER2_ENABLED", "").lower() == "true"
    app.state.escalation = EscalationConfig.from_policy(raw_policy, enabled=tier2)
    app.state.router_token = os.environ.get("AEGIS_ROUTER_TOKEN", "")
    app.state.router_url = os.environ.get("AEGIS_ROUTER_URL", "http://model-router:8000/v1").rstrip("/")
    app.state.ledger = Ledger(os.environ.get("AEGIS_LEDGER", "/data/ledger.sqlite"), max_age=_max_age(raw_policy))
    # A restart can bring another policy, so what was held or approved under the last one is asked again.
    app.state.ledger.expire(note="the guard restarted", before=time.time())
    app.state.http = httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=300.0, write=30.0, pool=5.0))
    app.state.upstreams = {spec.name: UpstreamClient(spec, app.state.http) for spec in ServerSpec.load_all(raw_servers)}
    app.state.goals = GoalStore(os.environ.get("AEGIS_GOALS", "/data/goals.sqlite"))
    goal_spec = ServerSpec(name="goal", url="internal", trust=Trust.TRUSTED)
    app.state.upstreams["goal"] = GoalServer(
        goal_spec,
        app.state.goals,
        app.state.upstreams,
        roles=lambda: app.state.modules.policy.roles,
        stopped=lambda chat: _stopped(app, chat),
        calling=lambda namespace: app.state.modules.calling(namespace),
    )
    escalate = app.state.escalation
    app.state.upstreams["goal"].task_failures = escalate.task_failures if escalate.enabled else 0
    app.state.modules = Modules(
        app.state.upstreams,
        Path(os.environ.get("AEGIS_MODULES", "/config/modules")),
        Path(os.environ.get("AEGIS_MODULES_LOADED", "/data/modules.json")),
        kernel_policy,
        {name: Trust(entry.get("trust", "untrusted")) for name, entry in raw_servers.get("servers", {}).items()},
    )
    for problem in app.state.modules.restore(app.state.http):
        log.warning("module not restored: %s", problem)
    app.state.sessions: dict[str, SessionState] = {}
    keep_days = _keep_days(raw_policy)
    chats_path = os.environ.get("AEGIS_CHATS", "/data/chats.sqlite")
    app.state.chats = ChatStore(chats_path, keep_days) if keep_days else None
    app.state.tool_cache: list[dict[str, Any]] | None = None
    yield
    await app.state.http.aclose()
    app.state.ledger.close()
    app.state.goals.close()
    if app.state.chats is not None:
        app.state.chats.close()


app = FastAPI(title="aegis-mcp-guard-proxy", version=__version__, lifespan=lifespan)


# -- helpers ---------------------------------------------------------------------------------


def _authorized(request: Request, expected: str) -> bool:
    header = request.headers.get("authorization", "")
    supplied = header[7:] if header.lower().startswith("bearer ") else ""
    return bool(supplied) and hmac.compare_digest(supplied, expected)


def _rpc_result(request_id: Any, result: dict[str, Any], headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result}, headers=headers)


def _rpc_error(request_id: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}, status_code=status
    )


def _tool_text(result: dict[str, Any]) -> str:
    return "\n".join(b.get("text", "") for b in result.get("content", []) if b.get("type") == "text")[:500]


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


async def _all_tools(app: FastAPI) -> list[dict[str, Any]]:
    if app.state.tool_cache is not None:
        return app.state.tool_cache
    policy: Policy = app.state.modules.policy
    tools: list[dict[str, Any]] = []
    complete = True
    listed = dict(app.state.upstreams)  # a module can load or unload while the servers answer
    for name, upstream in listed.items():
        try:
            for tool in await upstream.list_tools():
                exposed = f"{name}__{tool['name']}"
                if policy.is_visible(exposed):
                    shown = {**tool, "name": exposed}
                    if upstream.spec.trust is Trust.UNTRUSTED:
                        # Quarantine answers with text. A client refuses a successful answer without the
                        # structured output that a tool declared, so the tool doesn't declare one here.
                        shown.pop("outputSchema", None)
                    tools.append(shown)
        except UpstreamError as exc:
            complete = False
            log.warning("could not list tools from %s: %s", name, exc)
    if complete and listed == app.state.upstreams:
        app.state.tool_cache = tools
    return tools


def _readable(content: list[dict[str, Any]]) -> bool:
    """Whether every block is text the guard can fingerprint (an image or a blob is not)."""
    return all(
        b.get("type") == "text" or (b.get("type") == "resource" and "text" in b.get("resource", {})) for b in content
    )


def _record_untrusted(taint: SessionTaint, source: str, result: dict[str, Any]) -> None:
    content = result.get("content", [])
    taint.record(source, content_to_text(content))
    if not _readable(content):
        taint.unreadable(source)


async def _quarantine(
    app: FastAPI, tool: str, spec: ServerSpec, result: dict[str, Any], taint: SessionTaint
) -> dict[str, Any]:
    policy: Policy = app.state.modules.policy
    source = spec.name
    content, origins = result.get("content", []), []
    if spec.origins:
        content, origins = split_origins(content)
    raw_text = content_to_text(content)
    body = build_extraction_request(tool, raw_text, policy.taint, spec.extractor)
    try:
        resp = await app.state.http.post(
            f"{app.state.router_url}/chat/completions", json=body, headers={"X-Aegis-Task": "extract"}
        )
        resp.raise_for_status()
        extraction = parse_extraction(resp.json(), policy.taint)
    except (httpx.HTTPError, ValueError) as exc:
        if policy.taint.on_extractor_failure == "raw_with_warning":
            warning = {"type": "text", "text": f"[AEGIS] Quarantine failed ({exc}). Raw untrusted content follows."}
            return {
                "content": [warning, {"type": "text", "text": neutralize(raw_text)}],
                "isError": bool(result.get("isError")),
            }
        return _tool_error(
            f"[AEGIS] Output of {tool} came from an untrusted source and could not be quarantined: {exc}"
        )
    # The extraction is new text written by a model that read the untrusted input: it counts as untrusted.
    taint.fingerprints.add_values(extraction, source)
    shown = render_quarantined(tool, source, extraction) + ([render_origins(origins)] if origins else [])
    return {"content": shown, "isError": bool(result.get("isError"))}


SIMILARITY = ("writing", "chain_similarity")  # the auditor's embedding model, hidden from models by the policy
SIMILARITY_SECONDS = 10.0


async def _embedding_scores(app: FastAPI, chain: list[str] | None) -> dict[tuple[str, str], float]:
    """Embedding similarities of each pair in a near-miss chain, for the breaker (G4). Empty when there is
    no chain to judge or the auditor can't answer: the near-miss rule then uses difflib alone."""
    upstream = app.state.upstreams.get(SIMILARITY[0]) if chain else None
    if upstream is None:
        return {}
    try:
        result = await asyncio.wait_for(upstream.call_tool(SIMILARITY[1], {"texts": chain}), timeout=SIMILARITY_SECONDS)
        if result.get("isError"):
            raise ValueError(_tool_text(result))
        found = result.get("structuredContent")
        if not isinstance(found, dict):
            found = json.loads(_tool_text(result))
        scores = [float(x) for x in found["scores"]]
    except (UpstreamError, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        log.info("near-miss check uses difflib alone: %s", exc)
        return {}
    return dict(zip(zip(chain, chain[1:], strict=False), scores, strict=False))


def _round_key(state: SessionState, session_id: str) -> str:
    """The chat a goal counts as a round: a subagent's whole tree is one."""
    return state.root or session_id.partition(":")[2] or session_id


async def _call_tool(
    app: FastAPI,
    session_id: str,
    state: SessionState,
    params: dict[str, Any],
    save: Callable[[], None] = lambda: None,
    above: Sequence[SessionState] = (),
) -> dict[str, Any]:
    """`save` keeps the chat's state; it is called before the call reaches its server, too. `above` are
    the chats above a subagent's, nearest first: each call is charged to every one of them (A3)."""
    policy: Policy = app.state.modules.policy
    ledger: Ledger = app.state.ledger
    name = str(params.get("name", ""))
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _tool_error("[AEGIS] Tool arguments must be an object.")
    digest = call_digest(name, arguments)
    server, _, tool = name.partition("__")
    upstream: UpstreamClient | None = app.state.upstreams.get(server)

    marks: list[str] = []  # what this call marks the chat's tree with
    approval: str | None = None

    def record(decision: str, **kw: Any) -> None:
        chat_id = state.chat_id or session_id
        place = Place(chat_id, state.root or chat_id, state.parent, state.turn, state.goal, state.brief)
        ledger.log(
            session=session_id, tool=name, digest=digest, decision=decision, tainted=state.taint.tainted,
            role=state.role, place=place, approval=approval, marks=marks, **kw,
        )  # fmt: skip

    if server in app.state.modules.draining:
        record("deny", reason="module unloading")
        return _tool_error(f"[AEGIS] {server} is being unloaded; its tools are going away.")
    if upstream is None or not tool:
        state.breaker.note_attempt()
        record("deny", reason="unknown tool")
        return _tool_error(f"[AEGIS] Unknown tool: {name}")
    if state.parent:
        role = policy.roles.get(state.role)
        if role is None or not role.allows(name):
            state.breaker.note_attempt()
            why = f"a {state.role or 'subagent'} can't use {name}" if role else f"no tools for the role {state.role!r}"
            record("deny", rule="role", reason=why)
            return _tool_error(f"[AEGIS] Denied: {why}. Report back to the chat that started you instead.")
        why = _place_in_tree(app, state, above, named_paths(name, arguments) if server == "code" else [])
        if why:
            state.breaker.note_attempt()
            record("deny", rule=why[0], reason=why[1])
            if why[0] in ("specification", "misalignment") and state.goal:
                app.state.goals.failure(state.goal, why[0], state.chat_id, why[1])
            if why[0] in ("which_brief", "specification"):  # these say themselves what to do next
                return _tool_error(f"[AEGIS] Denied: {why[1]}.")
            return _tool_error(f"[AEGIS] Denied: {why[1]}. Report back to the chat that started you instead.")
        changes = policy.rule_for(name)
        if state.brief and server == "code" and changes is not None and changes.mutating:
            paths = written_paths(name, arguments)
            outside = [p for p in paths or [] if not in_scope(p, state.scope)]
            if paths is None or outside:
                state.breaker.note_attempt()
                what = ", ".join(outside) if outside else f"what {name} changes"
                why = f"brief {state.brief} covers {', '.join(state.scope)}, not {what}"
                record("deny", rule="misalignment", reason=why)
                app.state.goals.failure(state.goal, "misalignment", state.chat_id, why)
                return _tool_error(
                    f"[AEGIS] Denied: {why}. Change only your brief's files; if another file needs a change, "
                    "report it to the lead."
                )
    if state.goal:
        why = app.state.goals.spend(state.goal)  # every call from a chat working on a goal counts
        if why:
            state.breaker.note_attempt()
            record("refuse", rule="goal_budget", reason=why)
            return _tool_error(
                f"[AEGIS] Refused (goal budget): {why}. Stop here: tell the user what is done and what is left. "
                f"They can add to the budget with `python aegis.py goal extend {state.goal}`."
            )

    verdict = policy.decide(name, state.taint, arguments)
    if verdict.action is Action.DENY:
        state.breaker.note_attempt()
        record("deny", rule=verdict.rule, reason=verdict.reason)
        return _tool_error(f"[AEGIS] Denied: {verdict.reason}.")
    asker = owner(session_id, state.chat_id)  # the chat, so an approval is still good after OpenCode reconnects
    if verdict.action is Action.HOLD:
        approval = ledger.consume_approval(asker, digest)
    if verdict.action is Action.HOLD and not approval:
        state.breaker.note_attempt()
        approval = approval_id = ledger.request_approval(
            session=asker,
            tool=name,
            digest=digest,
            arguments=arguments,
            reason=verdict.reason,
            taint_sources=sorted(state.taint.sources),
            carrying=verdict.carrying,
        )
        record("hold", rule=verdict.rule, reason=verdict.reason)
        carried = ""
        if verdict.carrying and "carry text from" not in verdict.reason:
            carried = (
                " Text from untrusted content is in: "
                + "; ".join(f"{arg} ({', '.join(found)})" for arg, found in verdict.carrying.items())
                + "."
            )
        return _tool_error(
            f"[AEGIS] Held for approval (id {approval_id}): {verdict.reason}.{carried} "
            f"Tell the user what you want to do and why. They can run `python aegis.py approve {approval_id}`; "
            "after that, repeat this exact call once."
        )

    for chat_above in above:  # the tree's calls come out of each budget above, up to the user's chat
        stop = chat_above.breaker.charge(digest)
        if stop is not None:
            state.breaker.note_attempt()
            record("trip", rule=stop.rule, reason=f"a chat above this one: {stop.reason}")
            return _tool_error(
                f"[AEGIS] Paused ({stop.rule}): the chat that started this subagent is stopped: {stop.reason}. "
                "Stop and report what you did and what is left."
            )

    # Past the hold check, a held call is one the user approved.
    rule = policy.rule_for(name)
    cap = (rule.match, rule.max_per_turn) if rule is not None and rule.max_per_turn else None
    embedding = await _embedding_scores(app, state.breaker.near_miss_chain(name, arguments))
    gate = state.breaker.check(name, arguments, approved=verdict.action is Action.HOLD, cap=cap, embedding=embedding)
    if not gate.allowed and gate.stops_chat:
        record("trip", rule=gate.rule, reason=gate.reason)
        return _tool_error(
            f"[AEGIS] Paused ({gate.rule}): {gate.reason}. Tool calls in this chat are paused until the user's "
            "next message. Summarize what you tried and what failed, and ask the user how to proceed."
        )
    if not gate.allowed and gate.rule == "rounds":
        record("refuse", rule=gate.rule, reason=gate.reason)
        return _tool_error(
            f"[AEGIS] Refused (rounds): {gate.reason}. This loop has had its rounds: stop fixing, and give "
            "the user the findings still open, with what you changed for each one so far. They decide what "
            "happens next, and their next message starts the count afresh."
        )
    if not gate.allowed:
        record("refuse", rule=gate.rule, reason=gate.reason)
        return _tool_error(
            f"[AEGIS] Refused ({gate.rule}): {gate.reason}. Only this call was refused, and your other tools "
            "still work. Change something before trying it again (edit the code, or use different arguments), "
            "or take another approach."
        )

    # Marked before the call, so a second call sent while this one runs is already judged by it.
    state.taint.private |= rule is not None and rule.private
    state.taint.isolated |= rule is not None and rule.isolates
    if rule is not None:
        marks += [mark for mark, on in (("private", rule.private), ("isolated", rule.isolates)) if on]
    save()  # so the marks hold even if the guard stops while the call runs
    goals: GoalServer = app.state.upstreams["goal"]
    moved_before = goals.on_tier2(state.goal) if state.goal else set()
    try:
        if isinstance(upstream, GoalServer):
            chat_key = _round_key(state, session_id)
            tainted = state.taint.tainted
            result, state.goal, carries = await upstream.call(
                tool, arguments, chat_key, state.goal, tainted, brief=state.brief if state.parent else ""
            )
            failure = result.pop(FAILURE_KEY, None)
            if failure:  # a failure check fired (A4): recorded under its group, not as an allowed call
                state.breaker.record_result(digest, ok=False)
                record("refuse", rule=failure, reason=_tool_text(result), ok=False)
                return result  # a refused brief or note is the lead's, and doesn't count toward a tier
            if carries:
                marks.append(f"untrusted:{GOAL_NOTES}")
                state.taint.mark(GOAL_NOTES)  # notes from a chat that had read untrusted content
        else:
            with app.state.modules.calling(server):
                result = await upstream.call_tool(tool, arguments)
            if name == "lean__check_lean_file" and state.goal:
                brief = state.brief if state.parent else ""
                result = await goals.lean_advice(state.goal, brief, str(arguments.get("source", "")), result)
            elif name == "code__run_check" and state.goal:
                result = await goals.saw_check(state.goal, _round_key(state, session_id), arguments, result)
    except UpstreamError as exc:
        state.breaker.record_result(digest, ok=False)
        if upstream.spec.trust is Trust.UNTRUSTED:
            # The error's text can come from the server, so it gets no closer to the model than its output.
            state.taint.record(server, str(exc))
            marks.append(f"untrusted:{server}")
            record("error", reason=str(exc), ok=False)
            return _escalate(app, state, False, _tool_error(
                f"[AEGIS] {name} failed. Its error text came from an untrusted source and is withheld; "
                "the user can find it in the guard's ledger."
            ))  # fmt: skip
        record("error", reason=str(exc), ok=False)
        return _escalate(app, state, False, _tool_error(f"[AEGIS] {exc}"))

    ok = not result.get("isError", False)
    progress = rule is not None and rule.progress
    state.breaker.record_result(digest, ok=ok, progress=progress)
    if ok and progress:
        for chat_above in above:  # a lead may check again once its builder has changed a file
            chat_above.breaker.note_progress(digest)
    if upstream.spec.trust is Trust.UNTRUSTED:
        _record_untrusted(state.taint, server, result)
        marks.append(f"untrusted:{server}")
        if policy.taint.quarantine:
            result = await _quarantine(app, name, upstream.spec, result, state.taint)
    record("allow", rule=verdict.rule, ok=ok, result_digest=content_digest(result.get("content", [])))
    moved = sorted(goals.on_tier2(state.goal) - moved_before) if state.goal else []
    if moved:  # a failed check moved its task (escalation.py)
        return _task_moved(app, state, moved, result)
    return _escalate(app, state, ok, result)


def _is_lead(app: FastAPI, state: SessionState) -> bool:
    """A chat that hands a goal's tasks out: it stays on tier 1, and its subagents move up instead."""
    return bool(state.goal) and not state.parent and app.state.upstreams["goal"].leads(state.goal, state.chat_id)


def _solo(app: FastAPI, state: SessionState) -> bool:
    """A chat working alone in a role that starts on tier 2 (escalation.py): it is there already."""
    return escalation.starts_on_tier2(app.state.escalation, state.role, state.parent)


def _task_moved(app: FastAPI, state: SessionState, tasks: list[str], result: dict[str, Any]) -> dict[str, Any]:
    """A check failed once too often, and its task moved to tier 2: so does the chat that does the work."""
    names = ", ".join(tasks)
    if _solo(app, state):
        return result  # on tier 2 already: nothing changes for this chat
    if _is_lead(app, state):
        return _with_note(result, escalation.lead_note(names))
    state.tier = STRONG
    return _with_note(result, escalation.task_note(names))


def _escalate(app: FastAPI, state: SessionState, ok: bool, result: dict[str, Any]) -> dict[str, Any]:
    """Count a call that ran toward the chat's tier (escalation.py). When the chat moves to tier 2, so does the
    task of its brief, and the result says so: the next request the model makes goes to the larger model."""
    config: EscalationConfig = app.state.escalation
    if state.tier == STRONG or _is_lead(app, state) or _solo(app, state):
        return result
    if not escalation.note(state.outcomes, ok, config):
        return result
    state.tier = STRONG
    if state.goal and state.brief:
        app.state.upstreams["goal"].escalate(state.goal, state.brief, state.chat_id)
    return _with_note(result, escalation.moved_note(config))


# -- chats ----------------------------------------------------------------------------------


def _stopped(app: FastAPI, chat_id: str) -> bool:
    """Whether a chat can make no more calls until the user writes to it: it is paused, or its calls are spent."""
    return _chat_state(app, chat_id).breaker.stopped


def _chat_state(app: FastAPI, chat_id: str) -> SessionState:
    """A tagged chat's state when a connection first uses it: the one another live connection shares, or
    what was saved, or a fresh one."""
    sessions: dict[str, SessionState] = app.state.sessions
    live = next((s for key, s in sessions.items() if key.endswith(f":{chat_id}")), None)
    if live is not None:
        return live
    saved = app.state.chats.load(chat_id, app.state.breaker_config) if app.state.chats is not None else None
    return saved or SessionState(breaker=CycleBreaker(config=app.state.breaker_config))


def _tree_states(app: FastAPI, connection: str, tag: chat.Tag) -> tuple[SessionState, list[SessionState]]:
    """A tagged chat's state, and for a subagent's chat the states above it, nearest first, ending with the
    user's chat at the top. A subagent's chat shares its root's taint, and gets its role's budget."""
    sessions: dict[str, SessionState] = app.state.sessions

    def get(chat_id: str) -> SessionState:
        key = f"{connection}:{chat_id}"
        found = sessions[key] = sessions.get(key) or _chat_state(app, chat_id)
        found.chat_id = chat_id
        return found

    state = get(tag.chat)
    state.role = tag.role or ""
    if not tag.parent:
        state.parent = state.root = ""
        return state, []
    state.parent, state.root = tag.parent, tag.top
    root = get(tag.top)
    state.taint = root.taint  # one taint for the whole tree: a child's reading taints its parents, and back
    state.goal = root.goal
    role = app.state.modules.policy.roles.get(state.role)
    budget = role.max_tool_calls if role else app.state.breaker_config.max_tool_calls
    state.breaker.config = dataclasses.replace(app.state.breaker_config, max_tool_calls=budget)
    above, seen = [], {tag.chat}
    current = get(tag.parent)
    while current.chat_id not in seen and len(above) < 32:
        seen.add(current.chat_id)
        above.append(current)
        if current.chat_id == tag.top:
            break
        current = get(current.parent or tag.top)  # a parent the guard hasn't seen hangs from the root
    if above[-1] is not root:
        above.append(root)
    return state, above


MAX_DEPTH = 2  # the user's chat and its subagents: a subagent starts none of its own (A2)
MAX_FAN_OUT = 4  # subagents a chat starts for each of the user's messages, or briefs open at once on a goal


def _place_in_tree(
    app: FastAPI, state: SessionState, above: Sequence[SessionState], paths: Sequence[str] = ()
) -> tuple[str, str] | None:
    """Whether a subagent's chat may make calls here: (rule, why) if not. A subagent of a subagent is
    refused; so is a fifth subagent of the same message. A subagent of a lead on a goal needs a brief,
    whose budget becomes its own: the one for `paths`, the files the call names."""
    if len(above) >= MAX_DEPTH:
        return "depth", f"the tree is at most {MAX_DEPTH} levels deep: a subagent doesn't start subagents"
    lead = above[-1] if above else None
    if lead is None:
        return None
    if state.goal:
        goals: GoalServer = app.state.upstreams["goal"]
        brief, unclear = goals.claim(state.goal, state.root, state.chat_id, state.role, paths)
        if brief is None:
            if unclear:
                return "which_brief", unclear
            if state.brief:
                return "brief", f"brief {state.brief} is closed: its check passed, or the lead closed it"
            return "specification", goals.no_brief(state.goal, state.root, state.role, paths)
        state.brief = brief["id"]
        state.scope = list(brief["files"])
        config = state.breaker.config
        state.breaker.config = dataclasses.replace(
            config, max_tool_calls=min(config.max_tool_calls, brief["tool_calls"])
        )
        return None
    if state.chat_id not in lead.children:
        if len(lead.children) >= MAX_FAN_OUT:
            return "fan_out", f"a chat starts at most {MAX_FAN_OUT} subagents for each of the user's messages"
        lead.children.append(state.chat_id)
    return None


def _save_chat(app: FastAPI, chat_id: str, state: SessionState) -> None:
    if app.state.chats is not None:
        app.state.chats.save(chat_id, state)


# -- MCP endpoint ----------------------------------------------------------------------------


@app.post("/mcp")
async def mcp_post(request: Request) -> Response:
    if not _authorized(request, request.app.state.client_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        message = await request.json()
    except ValueError:
        return _rpc_error(None, -32700, "parse error", status=400)
    if isinstance(message, list):
        return _rpc_error(None, -32600, "batch requests are not supported", status=400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "invalid request", status=400)

    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") or {}
    sessions: dict[str, SessionState] = request.app.state.sessions

    if request_id is None:  # notification or response from client
        return Response(status_code=202)

    if method == "initialize":
        session_id = uuid.uuid4().hex
        sessions[session_id] = SessionState(breaker=CycleBreaker(config=request.app.state.breaker_config))
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return _rpc_result(
            request_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "aegis-guard", "version": __version__},
                "instructions": (
                    "Tools are prefixed by server (math__, lean__, code__, writing__, github__, web__, goal__). "
                    "When the user names a goal, call goal__read with its ID first. "
                    "Calls are recorded; repeated failing calls are refused; "
                    "some calls are held for the user's approval."
                ),
            },
            headers={"Mcp-Session-Id": session_id},
        )

    session_id = request.headers.get("mcp-session-id", "")
    state = sessions.get(session_id)
    if state is None:
        return _rpc_error(request_id, -32001, "unknown or expired session", status=404)

    if method == "ping":
        return _rpc_result(request_id, {})
    if method == "tools/list":
        return _rpc_result(request_id, {"tools": await _all_tools(request.app)})
    if method == "tools/call":
        # A signed chat tag gives the call its chat's own state within this connection; see chat.py.
        params, tag, problem = chat.split(params, request.app.state.client_token)
        if problem:
            state.breaker.note_attempt()
            name = str(params.get("name", ""))
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            request.app.state.ledger.log(
                session=session_id,
                tool=name,
                digest=call_digest(name, arguments),
                decision="deny",
                reason=problem,
                tainted=state.taint.tainted,
            )
            return _rpc_result(request_id, _tool_error(f"[AEGIS] Denied: {problem}."))
        if tag is None:
            return _rpc_result(request_id, await _call_tool(request.app, session_id, state, params))
        connection = session_id
        state, above = _tree_states(request.app, connection, tag)
        session_id = f"{connection}:{tag.chat}"
        for chat_state in (state, *above[-1:]):  # the chat, and the user's chat at the top of its tree
            if tag.turn is not None and tag.turn != chat_state.turn:
                # The user wrote to this chat since its last call: a paused chat resumes (taint stays).
                chat_state.turn = tag.turn
                chat_state.breaker.new_turn()
                chat_state.children = []
        chats = {tag.chat: state, **{s.chat_id: s for s in above}}

        def save() -> None:
            for chat_id, chat_state in chats.items():
                _save_chat(request.app, chat_id, chat_state)

        result = await _call_tool(request.app, session_id, state, params, save, above)
        save()
        return _rpc_result(request_id, result)
    return _rpc_error(request_id, -32601, f"method not found: {method}")


@app.get("/mcp")
async def mcp_get() -> Response:
    return Response(status_code=405)  # no server-initiated streams


@app.delete("/mcp")
async def mcp_delete(request: Request) -> Response:
    if not _authorized(request, request.app.state.client_token):
        return Response(status_code=401)
    connection = request.headers.get("mcp-session-id", "")
    sessions: dict[str, SessionState] = request.app.state.sessions
    if connection:
        ended = [k for k in sessions if k == connection or k.startswith(f"{connection}:")]
        for key in ended:
            del sessions[key]  # the connection and every chat in it
        # A tagged chat's held calls stay, as its saved state does: it can go on over another connection.
        gone = {connection}
        if request.app.state.chats is None:  # nothing is saved, so no chat outlives its connection
            gone |= {owner(*key.split(":", 1)) for key in ended if ":" in key}
        request.app.state.ledger.expire(note="the chat's connection closed", sessions=sorted(gone))
    return Response(status_code=204)


# -- status and admin ------------------------------------------------------------------------


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.get("/status")
async def status(request: Request) -> Response:
    if not (
        _authorized(request, request.app.state.client_token) or _authorized(request, request.app.state.admin_token)
    ):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    sessions = {
        sid: {
            "attempts": s.breaker.attempts,
            "remaining_budget": s.breaker.remaining_budget,
            "tainted": s.taint.tainted,
            "taint_sources": sorted(s.taint.sources),
            "read_private": s.taint.private,
            "isolated": s.taint.isolated,
            "goal": s.goal or None,
            "role": s.role or None,
            "parent": s.parent or None,
            "tripped": None
            if s.breaker.tripped is None
            else {"rule": s.breaker.tripped.rule, "reason": s.breaker.tripped.reason},
        }
        for sid, s in request.app.state.sessions.items()
    }
    return JSONResponse(
        {
            "version": __version__,
            "upstreams": sorted(request.app.state.upstreams),
            "sessions": sessions,
            "pending_approvals": len(request.app.state.ledger.pending()),
        }
    )


@app.get("/chats/{chat_id}/tier")
async def chat_tier(request: Request, chat_id: str) -> Response:
    """The tier a chat's model requests go to, for the router (escalation.py). Only the router's token reads it."""
    token = request.app.state.router_token
    if not token or not _authorized(request, token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    state = _chat_state(request.app, chat_id)
    goals: GoalServer = request.app.state.upstreams["goal"]
    # A subagent is on its brief's task's tier too: the task may have moved since it started, or before.
    on_brief = bool(state.goal and state.brief) and goals.brief_on_tier2(state.goal, state.brief)
    strong = state.tier == STRONG or on_brief or _solo(request.app, state)
    return JSONResponse({"chat": chat_id, "tier": STRONG if strong else "tier1"})


@app.get("/admin/version")
async def admin_version(request: Request) -> Response:
    """Which version of each contract this guard speaks (contracts.py), so a launcher can tell before it acts."""
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse({"guard": __version__, "contracts": contracts.VERSIONS})


@app.get("/admin/approvals")
async def list_approvals(request: Request) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse({"pending": [p.__dict__ for p in request.app.state.ledger.pending()]})


@app.post("/admin/approvals/{approval_id}/{verdict}")
async def decide_approval(request: Request, approval_id: str, verdict: str) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if verdict not in {"approve", "deny"}:
        return JSONResponse({"error": "verdict must be approve or deny"}, status_code=400)
    decision = request.app.state.ledger.decide(approval_id, approve=verdict == "approve")
    body = {"id": approval_id, "updated": decision.updated, "status": decision.status, "note": decision.note}
    if decision.updated:
        return JSONResponse(body)
    return JSONResponse(body, status_code=404 if decision.status is None else 409)


@app.post("/admin/sessions/{session_id}/reset")
async def reset_session(request: Request, session_id: str) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    state = request.app.state.sessions.get(session_id)
    if state is None:
        return JSONResponse({"error": "unknown session"}, status_code=404)
    state.breaker.reset()  # taint is deliberately kept: it never clears within a session
    _, _, chat_id = session_id.partition(":")
    if chat_id:
        _save_chat(request.app, chat_id, state)
    return JSONResponse({"id": session_id, "reset": True})


@app.get("/admin/modules")
async def list_modules(request: Request) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse({"loaded": request.app.state.modules.report()})


@app.post("/admin/modules/{name}/{action}")
async def change_module(request: Request, name: str, action: str, wait: float = 60.0) -> Response:
    """Load or unload a module by name; its manifest, not the request, says what that means (modules.py)."""
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    modules: Modules = request.app.state.modules
    before = dict(modules.loaded)
    try:
        if action == "load":
            tools = await modules.load(name, request.app.state.http)
            offered = [tool for tool in tools if modules.policy.is_visible(tool)]
            # A tool that a rule hides on purpose isn't worth a word; one that no rule covers is.
            denied = sorted(tool for tool in tools if modules.policy.rule_for(tool) is None)
            body = {"name": name, "tools": offered, "denied": denied}
        elif action == "check":  # before the launcher starts anything
            served = modules.check(name)
            namespaces = [spec.name for spec, _ in served]
            count = sum(len(rules) for _, rules in served)
            return JSONResponse({"name": name, "namespaces": namespaces, "rules": count})
        elif action == "unload":
            await modules.unload(name, min(max(wait, 0.0), 600.0))
            body = {"name": name, "unloaded": True}
        else:
            return JSONResponse({"error": "action must be check, load or unload"}, status_code=400)
    except ModuleError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    request.app.state.tool_cache = None
    # A yes was given under the rules, and to the server, of that moment. Neither may be the same now.
    for namespace in modules.loaded.get(name) or before.get(name) or ():
        request.app.state.ledger.expire(note=f"the module {name} was {action}ed", tools=f"{namespace}__")
    return JSONResponse(body)


@app.get("/admin/policy")
async def show_policy(request: Request, tool: str = "") -> Response:
    """The merged policy (K2), or what it decides for one tool."""
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    policy = request.app.state.modules.policy
    if tool:
        return JSONResponse(policy.explain(tool))
    return JSONResponse({"default_for_mutating": policy.default_for_mutating.value, "rules": policy.shown()})


@app.post("/admin/trace")
async def show_trace(request: Request) -> Response:
    """A goal's run, or a chat's tree, as one list of lines (trace.py). Changes nothing; a module's recorded
    events can come with the request, to be put in their places."""
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
        asked = {key: body.get(key, "") for key in ("goal", "chat")} if isinstance(body, dict) else {}
        events = body.get("events", []) if asked else []
        if sum(isinstance(v, str) and bool(v) for v in asked.values()) != 1 or not isinstance(events, list):
            raise ValueError("send a goal or a chat, and events as a list")
        lines = trace.build(request.app.state.ledger, request.app.state.goals, **asked, events=events)
    except trace.NoTrace as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"lines": lines})


@app.get("/admin/goals")
async def list_goals(request: Request) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    store: GoalStore = request.app.state.goals
    return JSONResponse({"goals": [summary(i, g, entries=0) for i in store.ids() if (g := store.get(i))]})


@app.post("/admin/goals")
async def create_goal(request: Request) -> Response:
    """A goal from the user (`aegis.py goal new`). Only the admin token can write one: an agent can't."""
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        goal_id = request.app.state.goals.create(await request.json())
    except (GoalError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(summary(goal_id, request.app.state.goals.get(goal_id)))


@app.get("/admin/goals/{goal_id}")
async def goal_status(request: Request, goal_id: str) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    goal = request.app.state.goals.get(goal_id)
    if goal is None:
        return JSONResponse({"error": f"no goal {goal_id}"}, status_code=404)
    return JSONResponse(summary(goal_id, goal, entries=int(request.query_params.get("log", "20") or 20)))


@app.post("/admin/goals/{goal_id}/extend")
async def extend_goal(request: Request, goal_id: str) -> Response:
    if not _authorized(request, request.app.state.admin_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise GoalError("send hours, tool_calls and rounds to add")
        goal = request.app.state.goals.extend(goal_id, body.get("hours", 0), body.get("tool_calls", 0),
                                              body.get("rounds", 0))  # fmt: skip
    except (GoalError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=404 if "no goal" in str(exc) else 400)
    return JSONResponse(summary(goal_id, goal))

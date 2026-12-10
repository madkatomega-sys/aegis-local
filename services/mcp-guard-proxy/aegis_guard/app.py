"""MCP guard proxy: the only MCP server the IDE talks to.

Speaks Streamable HTTP MCP to the client (JSON responses, no server-initiated streams) and fans
out to upstream servers listed in mcp-servers.yaml. Every tools/call passes through, in order:

    policy (deny / hold / allow)  ->  circuit breaker  ->  upstream  ->  taint + quarantine  ->  ledger

Two bearer tokens protect it. The client token (given to OpenCode) is required on /mcp and
/status; the admin token (held only by aegis.py) is required to approve calls or reset sessions.
Sandbox containers can reach this service over their networks but hold neither token.
"""

from __future__ import annotations

import hmac
import logging
import os
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from aegis_guard import __version__, chat
from aegis_guard.breaker import BreakerConfig, CycleBreaker
from aegis_guard.canonical import call_digest, content_digest
from aegis_guard.chatstore import ChatStore, SessionState
from aegis_guard.goals import SOURCE as GOAL_NOTES
from aegis_guard.goals import GoalError, GoalServer, GoalStore, summary
from aegis_guard.ledger import Ledger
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
    app.state.policy = Policy.from_dict(raw_policy)
    app.state.breaker_config = BreakerConfig.from_policy(raw_policy)
    app.state.router_url = os.environ.get("AEGIS_ROUTER_URL", "http://model-router:8000/v1").rstrip("/")
    app.state.ledger = Ledger(os.environ.get("AEGIS_LEDGER", "/data/ledger.sqlite"), max_age=_max_age(raw_policy))
    # Held calls belong to connections, which don't outlive the guard: none from before this start can be made.
    app.state.ledger.expire(note="the guard restarted, and the chat that asked is gone", before=time.time())
    app.state.http = httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=300.0, write=30.0, pool=5.0))
    app.state.upstreams = {spec.name: UpstreamClient(spec, app.state.http) for spec in ServerSpec.load_all(raw_servers)}
    app.state.goals = GoalStore(os.environ.get("AEGIS_GOALS", "/data/goals.sqlite"))
    goal_spec = ServerSpec(name="goal", url="internal", trust=Trust.TRUSTED)
    app.state.upstreams["goal"] = GoalServer(goal_spec, app.state.goals, app.state.upstreams)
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


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


async def _all_tools(app: FastAPI) -> list[dict[str, Any]]:
    if app.state.tool_cache is not None:
        return app.state.tool_cache
    policy: Policy = app.state.policy
    tools: list[dict[str, Any]] = []
    complete = True
    for name, upstream in app.state.upstreams.items():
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
    if complete:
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
    policy: Policy = app.state.policy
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


async def _call_tool(
    app: FastAPI,
    session_id: str,
    state: SessionState,
    params: dict[str, Any],
    save: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """`save` keeps the chat's state; it is called before the call reaches its server, too."""
    policy: Policy = app.state.policy
    ledger: Ledger = app.state.ledger
    name = str(params.get("name", ""))
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _tool_error("[AEGIS] Tool arguments must be an object.")
    digest = call_digest(name, arguments)
    server, _, tool = name.partition("__")
    upstream: UpstreamClient | None = app.state.upstreams.get(server)

    def record(decision: str, **kw: Any) -> None:
        ledger.log(session=session_id, tool=name, digest=digest, decision=decision, tainted=state.taint.tainted, **kw)

    if upstream is None or not tool:
        state.breaker.note_attempt()
        record("deny", reason="unknown tool")
        return _tool_error(f"[AEGIS] Unknown tool: {name}")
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
    if verdict.action is Action.HOLD and not ledger.consume_approval(session_id, digest):
        state.breaker.note_attempt()
        approval_id = ledger.request_approval(
            session=session_id,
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

    # Past the hold check, a held call is one the user approved.
    rule = policy.rule_for(name)
    cap = (rule.match, rule.max_per_turn) if rule is not None and rule.max_per_turn else None
    gate = state.breaker.check(name, arguments, approved=verdict.action is Action.HOLD, cap=cap)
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
    save()  # so the marks hold even if the guard stops while the call runs
    try:
        if isinstance(upstream, GoalServer):
            chat_key = session_id.partition(":")[2] or session_id
            tainted = state.taint.tainted
            result, state.goal, carries = await upstream.call(tool, arguments, chat_key, state.goal, tainted)
            if carries:
                state.taint.mark(GOAL_NOTES)  # notes from a chat that had read untrusted content
        else:
            result = await upstream.call_tool(tool, arguments)
    except UpstreamError as exc:
        state.breaker.record_result(digest, ok=False)
        if upstream.spec.trust is Trust.UNTRUSTED:
            # The error's text can come from the server, so it gets no closer to the model than its output.
            state.taint.record(server, str(exc))
            record("error", reason=str(exc), ok=False)
            return _tool_error(
                f"[AEGIS] {name} failed. Its error text came from an untrusted source and is withheld; "
                "the user can find it in the guard's ledger."
            )
        record("error", reason=str(exc), ok=False)
        return _tool_error(f"[AEGIS] {exc}")

    ok = not result.get("isError", False)
    state.breaker.record_result(digest, ok=ok, progress=rule is not None and rule.progress)
    if upstream.spec.trust is Trust.UNTRUSTED:
        _record_untrusted(state.taint, server, result)
        if policy.taint.quarantine:
            result = await _quarantine(app, name, upstream.spec, result, state.taint)
    record("allow", rule=verdict.rule, ok=ok, result_digest=content_digest(result.get("content", [])))
    return result


# -- chats ----------------------------------------------------------------------------------


def _chat_state(app: FastAPI, chat_id: str) -> SessionState:
    """A tagged chat's state when a connection first uses it: the one another live connection shares, or
    what was saved, or a fresh one."""
    sessions: dict[str, SessionState] = app.state.sessions
    live = next((s for key, s in sessions.items() if key.endswith(f":{chat_id}")), None)
    if live is not None:
        return live
    saved = app.state.chats.load(chat_id, app.state.breaker_config) if app.state.chats is not None else None
    return saved or SessionState(breaker=CycleBreaker(config=app.state.breaker_config))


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
        params, chat_id, turn, problem = chat.split(params, request.app.state.client_token)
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
        if chat_id is None:
            return _rpc_result(request_id, await _call_tool(request.app, session_id, state, params))
        session_id = f"{session_id}:{chat_id}"
        state = sessions[session_id] = sessions.get(session_id) or _chat_state(request.app, chat_id)
        if turn is not None and turn != state.turn:
            # The user wrote to this chat since its last call: a paused chat resumes (taint stays).
            state.turn = turn
            state.breaker.new_turn()

        def save() -> None:
            _save_chat(request.app, chat_id, state)

        result = await _call_tool(request.app, session_id, state, params, save)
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
        request.app.state.ledger.expire(note="the chat's connection closed", sessions=ended)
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

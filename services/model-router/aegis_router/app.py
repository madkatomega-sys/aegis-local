"""OpenAI-compatible router in front of the llama-server tiers."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from aegis_router import __version__
from aegis_router.control import without_control
from aegis_router.routing import RouterConfig, RoutingError, follows_chat, prepare_upstream_body, select_route
from aegis_router.streams import Relay

log = logging.getLogger("uvicorn.error")  # which uvicorn already prints

CONFIG_PATH = Path(os.environ.get("AEGIS_ROUTER_CONFIG", "/config/router.yaml"))
TIMEOUT = httpx.Timeout(connect=5.0, read=600.0, write=60.0, pool=5.0)
GUARD_URL = os.environ.get("AEGIS_GUARD_URL", "http://mcp-guard-proxy:8000").rstrip("/")
CHAT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def load_config() -> RouterConfig:
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return RouterConfig.from_dict(yaml.safe_load(fh))


def upstream_url(config: RouterConfig, tier_name: str) -> str:
    env = config.tiers[tier_name].upstream_env
    url = os.environ.get(env, "").rstrip("/")
    if not url:
        raise RoutingError(f"{tier_name} is not configured ({env} is empty)", status=503)
    return url


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.config = load_config()
    app.state.client = httpx.AsyncClient(timeout=TIMEOUT)
    yield
    await app.state.client.aclose()


app = FastAPI(title="aegis-model-router", version=__version__, lifespan=lifespan)


def error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": "aegis_router_error"}}, status_code=status)


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.get("/status")
async def status(request: Request) -> dict:
    config: RouterConfig = request.app.state.config
    client: httpx.AsyncClient = request.app.state.client
    tiers = {}
    named = {config.default_tier, *config.tasks.values(), *(a.tier for a in config.aliases.values())}
    for name, tier in config.tiers.items():
        if name not in named and not os.environ.get(tier.upstream_env):
            continue  # a tier only a chat's move reaches (tier2), and not set up here: nothing to check
        try:
            base = upstream_url(config, name)
            root = base[: -len("/v1")] if base.endswith("/v1") else base
            resp = await client.get(f"{root}/health", timeout=3.0)
            tiers[name] = {"url": base, "healthy": resp.status_code == 200}
        except (RoutingError, httpx.HTTPError) as exc:
            tiers[name] = {"healthy": False, "error": str(exc)}
    return {"version": __version__, "tiers": tiers, "aliases": sorted(config.aliases)}


@app.get("/v1/models")
async def models(request: Request) -> dict:
    config: RouterConfig = request.app.state.config
    return {
        "object": "list",
        "data": [{"id": name, "object": "model", "owned_by": "aegis-local"} for name in sorted(config.aliases)],
    }


GONE_SECONDS = 0.5  # how often to look whether the client is still there


async def unless_gone(request: Request, work: Coroutine[Any, Any, httpx.Response]) -> httpx.Response | None:
    """The result of `work`, or None if the client left first, and then the work is stopped.

    A tier takes one request at a time, so one that nobody is waiting for would hold up the rest."""
    task = asyncio.ensure_future(work)
    try:
        while not (await asyncio.wait({task}, timeout=GONE_SECONDS))[0]:
            if await request.is_disconnected():
                return None
        return task.result()
    finally:
        task.cancel()


async def chat_tier(request: Request, config: RouterConfig, body: dict[str, Any]) -> str:
    """The tier the guard has this request's chat on, if its alias follows its chat and a tier 2 is running.

    "" when that can't be told: no tier 2, no chat header, or no answer from the guard. Then tier 1 serves it,
    as it did before the chat moved, so a guard that is down costs the larger model, never the request."""
    token = os.environ.get("AEGIS_ROUTER_TOKEN", "")
    chat = request.headers.get("x-opencode-session", "")
    if not token or not follows_chat(config, body) or not CHAT_ID.match(chat):
        return ""
    if not os.environ.get(config.tiers["tier2"].upstream_env, ""):
        return ""  # this profile has no tier 2
    client: httpx.AsyncClient = request.app.state.client
    try:
        resp = await client.get(f"{GUARD_URL}/chats/{chat}/tier", headers={"authorization": f"Bearer {token}"},
                                timeout=3.0)  # fmt: skip
        resp.raise_for_status()
        return str(resp.json().get("tier", ""))
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        log.warning("couldn't ask the guard which tier chat %s is on: %s", chat, exc)
        return ""


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    config: RouterConfig = request.app.state.config
    client: httpx.AsyncClient = request.app.state.client
    try:
        body = await request.json()
    except ValueError:
        return error("request body must be JSON", 400)
    if not isinstance(body, dict):
        return error("request body must be a JSON object", 400)

    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        route = select_route(config, body, headers, await chat_tier(request, config, body))
        url = f"{upstream_url(config, route.tier.name)}/chat/completions"
    except RoutingError as exc:
        return error(str(exc), exc.status)

    payload = without_control(prepare_upstream_body(body, route))
    trace = {"x-aegis-tier": route.tier.name, "x-aegis-route": route.reason}

    if payload.get("stream"):

        async def send(body: dict[str, Any]) -> httpx.Response | None:
            upstream_req = client.build_request("POST", url, json=without_control(body))
            return await unless_gone(request, client.send(upstream_req, stream=True))

        try:
            upstream = await send(payload)
        except httpx.HTTPError as exc:
            return error(f"{route.tier.name} unavailable: {exc}", 502)
        if upstream is None:
            return error("the client left", 499)

        async def relay():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()

        # A schema bounds its own reply, and several replies at once aren't told apart here.
        watched = config.loops is not None and route.response_format is None and payload.get("n") in (None, 1)
        if watched and upstream.status_code == 200:
            body = Relay(send, payload, config.loops, lambda line: log.warning("%s: %s", route.reason, line))
            return StreamingResponse(body.stream(upstream), media_type="text/event-stream", headers=trace)

        return StreamingResponse(
            relay(),
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "text/event-stream"),
            headers=trace,
        )

    try:
        upstream = await unless_gone(request, client.post(url, json=payload))
    except httpx.HTTPError as exc:
        return error(f"{route.tier.name} unavailable: {exc}", 502)
    if upstream is None:
        return error("the client left", 499)
    try:
        data = upstream.json()
    except ValueError:
        snippet = upstream.text[:200]
        return error(f"{route.tier.name} returned HTTP {upstream.status_code} with a non-JSON body: {snippet}", 502)
    return JSONResponse(data, status_code=upstream.status_code, headers=trace)

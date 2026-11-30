"""Web reader MCP worker: headlines, searches and pages from a fixed list of sources.

Everything it returns was written by someone else. The guard treats it as untrusted: the text goes
through an extractor with no tools, and the chat is tainted. This container has no route out; it
reaches the listed sources through the egress gateway (egress.py).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Any

import fetch
import sources
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from reader import Reader, ReaderError
from starlette.requests import Request
from starlette.responses import JSONResponse

reader = Reader(sources.load(os.environ.get("AEGIS_WEB_SOURCES", "/config/web-sources.toml")))
GROUPS = sorted({s.group for s in reader.listed.values() if s.kind == "feed"})
SEARCHES = [f"{s.id} ({s.note})" if s.note else s.id for s in reader.listed.values() if s.kind == "search"]

mcp = MCPServer("web-reader")


async def _run(fn: Callable[..., str], *args: Any) -> str:
    try:
        return await asyncio.to_thread(fn, *args)
    except (ReaderError, fetch.FetchError, sources.SourceError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(
    description="Recent headlines from the listed news, science and release feeds. Words in `query` are matched "
    f"here and not sent anywhere. `source` is a group ({', '.join(GROUPS)}) or empty for all. "
    "Each result has an ID to pass to `read`."
)
async def headlines(query: str = "", source: str = "", days: int = 7) -> str:
    return await _run(reader.headlines, query, source, days)


@mcp.tool(
    description="Search one reference or research source. The query is sent to that source, so leave out anything "
    f"private. `source` is one of: {'; '.join(SEARCHES)}. Each result has an ID to pass to `read`."
)
async def search(source: str, query: str) -> str:
    return await _run(reader.search, source, query)


@mcp.tool(
    description="Read the text of one result, by the ID that headlines or search gave it. Results marked "
    "(listed only) can't be read here; give the user their address."
)
async def read(result: str) -> str:
    return await _run(reader.read, result)


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8000, stateless_http=True, json_response=True)

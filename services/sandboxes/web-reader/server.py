"""Web reader MCP worker: headlines, searches and pages from a fixed list of sources.

Everything it returns was written by someone else. The guard treats it as untrusted: the text goes
through an extractor with no tools, and the chat is tainted. This container has no route out; it
reaches the listed sources through the egress gateway (egress.py).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Annotated, Any

import fetch
import sources
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import TextContent
from pydantic import Field
from reader import Answer, Reader, ReaderError
from starlette.requests import Request
from starlette.responses import JSONResponse

reader = Reader(sources.load(os.environ.get("AEGIS_WEB_SOURCES", "/config/web-sources.toml")))
GROUPS = sorted({s.group for s in reader.listed.values() if s.kind == "feed"})
SEARCHES = [f"{s.id} ({s.note})" if s.note else s.id for s in reader.listed.values() if s.kind == "search"]

# A fixed choice in the tools' schemas, so a model is offered these sources and doesn't make one up.
Feeds = Annotated[str, Field(json_schema_extra={"enum": ["", *GROUPS]})]
Searches = Annotated[
    str, Field(json_schema_extra={"enum": [s.id for s in reader.listed.values() if s.kind == "search"]})
]

mcp = MCPServer("web-reader")


async def _run(fn: Callable[..., Answer], *args: Any) -> list[TextContent]:
    """The answer's text, then, as a block of its own, this worker's record of where it came from. Text
    from a site can't make a block."""
    try:
        answer = await asyncio.to_thread(fn, *args)
    except (ReaderError, fetch.FetchError, sources.SourceError) as exc:
        raise ToolError(str(exc)) from exc
    record = json.dumps({"aegis_origins": answer.origins})
    return [TextContent(type="text", text=answer.text), TextContent(type="text", text=record)]


@mcp.tool(
    structured_output=False,
    description="Recent headlines from the listed feeds: news, science, releases. Words in `query` are matched "
    f"here, against titles and summaries, and not sent anywhere. "
    f"`source` is a group ({', '.join(GROUPS)}) or empty for all: general is world news, "
    "releases is software releases. Choose one if the question is about it: all of them is many sites. "
    "Each result has an ID to pass to `read`.",
)
async def headlines(query: str = "", source: Feeds = "", days: int = 7) -> list[TextContent]:
    return await _run(reader.headlines, query, source, days)


@mcp.tool(
    structured_output=False,
    description="Search one reference or research source. The query is sent to that source, so leave out anything "
    f"private. `source` is one of: {'; '.join(SEARCHES)}. Each result has an ID to pass to `read`.",
)
async def search(source: Searches, query: str) -> list[TextContent]:
    return await _run(reader.search, source, query)


@mcp.tool(
    structured_output=False,
    description="Read the text of one result, by the ID that headlines or search gave it. Results marked "
    "(listed only) can't be read here; give the user their address.",
)
async def read(result: str) -> list[TextContent]:
    return await _run(reader.read, result)


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8000, stateless_http=True, json_response=True)

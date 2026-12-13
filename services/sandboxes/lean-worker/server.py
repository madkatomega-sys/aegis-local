"""Lean 4 MCP worker: check proofs with a pinned Lean toolchain, and Mathlib when it's been fetched.

The model writes a proof; Lean decides whether it holds. Errors come back with their line and
column, so the model can fix the step that failed rather than guess.
"""

from __future__ import annotations

import asyncio
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

import leancore

TIMEOUT = float(os.environ.get("AEGIS_LEAN_TIMEOUT", "120"))
MAX_CONCURRENT = int(os.environ.get("AEGIS_LEAN_CONCURRENCY", "1"))
_slots = asyncio.Semaphore(MAX_CONCURRENT)

mcp = MCPServer("lean")


async def _limited(fn, *args):
    async with _slots:
        try:
            return await asyncio.to_thread(fn, *args)
        except leancore.LeanError as exc:
            raise ToolError(str(exc)) from exc


@mcp.tool()
async def check_theorem(statement: str, proof: str, imports: list[str] | None = None) -> dict[str, object]:
    """Check that `proof` proves `statement` in Lean 4. The statement is what follows `theorem name :`
    (e.g. "∀ n : Nat, n + 0 = n"); the proof is a term or `by` followed by tactics. imports, e.g.
    ["Mathlib"], go at the top of the file. proved is true only if Lean accepts it with no sorry and no
    axiom beyond the standard three. Message lines count from the first line of the proof."""
    return await _limited(leancore.check_theorem, statement, proof, imports or [], TIMEOUT)


@mcp.tool()
async def check_lean_file(source: str) -> dict[str, object]:
    """Check a whole Lean 4 file and return Lean's messages with their line and column, and the theorem
    or definition each is "in". ok means no errors; uses_sorry says whether something was left unproved."""
    return await _limited(leancore.check_file, source, TIMEOUT)


@mcp.tool()
def lean_info() -> dict[str, object]:
    """The Lean version, and whether Mathlib is available (and which version)."""
    return {"lean": os.environ.get("AEGIS_LEAN_VERSION", "unknown"), "mathlib": leancore.mathlib_info()}


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "mathlib": leancore.mathlib_info().get("installed", False)})


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8000, stateless_http=True, json_response=True)

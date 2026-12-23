"""The conformance suite's second half: a real guard and the module's real workers (K6).

`aegis.py module check` runs this in the guard's image, in a Compose project of its own, after its checks of the
manifest and the containers. The guard runs inside this process, with its own empty data, and is driven only
through what a module can count on: the admin API, MCP and chat tags.

    python -m aegis_guard.conformance NAME [--events < recorded.jsonl]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

from aegis_guard import chat, contracts
from aegis_guard.app import app
from aegis_guard.upstream import UpstreamError

NO_SUCH = "aegis_no_such_tool"
TOOL = re.compile(r"[A-Za-z0-9_-]+")
LONGEST = 64 - len("aegis_")  # what model APIs take, less the prefix OpenCode adds


class Suite:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, what: str, ok: bool, why: Any = "") -> bool:
        self.failed += not ok
        print(f"  [{' ok ' if ok else 'FAIL'}] {what}" + (f": {why}" if why and not ok else ""), flush=True)
        return ok


def tool_problems(name: str, tool: dict[str, Any]) -> list[str]:
    """What is wrong with one tool as its server lists it; `name` has the namespace."""
    problems, schema = [], tool.get("inputSchema")
    if not TOOL.fullmatch(name) or len(name) > LONGEST:
        problems.append(f"its name must be letters, digits, _ and -, at most {LONGEST} with the namespace")
    if not str(tool.get("description") or "").strip():
        problems.append("it has no description")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        problems.append("its inputSchema must be an object's")
    elif chat.TAG_ARG in (schema.get("properties") or {}):
        problems.append(f"it takes {chat.TAG_ARG}, which is the guard's")
    return problems


def check_events(suite: Suite, name: str, text: str) -> None:
    lines = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    wrong = []
    for number, line in lines:
        try:
            problems = contracts.event_problems(json.loads(line), name)
        except ValueError:
            problems = ["not JSON"]
        if len(line) > contracts.MAX_EVENT:
            problems.append(f"over {contracts.MAX_EVENT} characters")
        wrong += [f"line {number}: {problem}" for problem in problems]
    suite.check(f"its {len(lines)} recorded event(s) are in format {contracts.EVENTS}", bool(lines) and not wrong,
                "; ".join(wrong[:5]) or "the file has none")  # fmt: skip


async def check_guard(suite: Suite, name: str) -> None:
    client_token, admin_token = app.state.client_token, app.state.admin_token
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://guard", timeout=120) as http:

        async def admin(method: str, path: str, token: str = admin_token) -> tuple[int, Any]:
            answer = await http.request(method, f"/admin/{path}", headers={"Authorization": f"Bearer {token}"})
            return answer.status_code, answer.json()

        session: dict[str, str] = {}

        async def rpc(method: str, **params: Any) -> dict[str, Any]:
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            headers = {"Authorization": f"Bearer {client_token}", **session}
            answer = await http.post("/mcp", json=body, headers=headers)
            if method == "initialize":
                session["Mcp-Session-Id"] = answer.headers["mcp-session-id"]
            return answer.json().get("result", {})

        async def call(tool: str, tag: str | None = None) -> str:
            arguments = {} if tag is None else {chat.TAG_ARG: tag}
            result = await rpc("tools/call", name=tool, arguments=arguments)
            return " ".join(str(block.get("text", "")) for block in result.get("content", []))

        async def offered() -> set[str]:
            return {tool["name"] for tool in (await rpc("tools/list"))["tools"]}

        print("admin API", flush=True)
        status, body = await admin("GET", "version")
        suite.check("the guard says which versions it speaks", body.get("contracts") == contracts.VERSIONS, body)
        status, _ = await admin("POST", f"modules/{name}/load", client_token)
        suite.check("an agent's token can't load it", status == 401, status)
        status, body = await admin("POST", f"modules/{name}/check")
        if not suite.check("the guard accepts its manifest and rules", status == 200, body):
            return
        namespaces = body["namespaces"]
        await rpc("initialize", protocolVersion="2025-06-18")
        before = await offered()
        status, body = await admin("POST", f"modules/{name}/load")
        if not suite.check("it loads, and no rule is looser than the kernel's", status == 200, body):
            return
        tools = set(body["tools"])

        print("tools", flush=True)
        suite.check("it offers at least one", bool(tools), "no rule allows any of them")
        if body["denied"]:
            print(f"  [note] no rule allows {', '.join(body['denied'])}", flush=True)
        suite.check("a chat sees them, and nothing else is new", await offered() - before == tools)
        for namespace in namespaces:
            upstream = app.state.upstreams[namespace]
            listed = await upstream.list_tools()
            names = [tool.get("name") for tool in listed]
            wrong = [f"{n}: {p}" for tool in listed for n in [f"{namespace}__{tool.get('name')}"]
                     for p in tool_problems(n, tool)]  # fmt: skip
            wrong += ["two tools have the same name"] if len(set(names)) < len(names) else []
            suite.check(f"{namespace}'s {len(listed)} are described well enough to use", not wrong, "; ".join(wrong))
            try:
                refused = (await upstream.call_tool(NO_SUCH, {})).get("isError") is True
            except UpstreamError:
                refused = True
            try:
                still = len(await upstream.list_tools()) == len(listed)
            except UpstreamError:
                still = False
            suite.check(f"{namespace} answers a call to a tool it doesn't have with an error, and goes on",
                        refused and still)  # fmt: skip

        print("chat tags", flush=True)
        # A tool the guard refuses by itself, so that no tool of the module's runs.
        probe, signed = f"goal__{NO_SUCH}", chat.sign_tree("conformance", client_token, role="builder", turn="msg_1")
        suite.check("a signed tag is taken", "chat tag" not in await call(probe, signed))
        forged = chat.sign_tree("conformance", "not-the-token")
        for namespace in namespaces:
            said = await call(f"{namespace}__{NO_SUCH}", forged)
            suite.check(f"a forged one is refused before {namespace} sees it", "chat tag isn't signed" in said, said)

        print("unloading", flush=True)
        status, body = await admin("POST", f"modules/{name}/unload?wait=5")
        suite.check("it unloads", status == 200, body)
        suite.check("its tools are gone, and only its", await offered() == before)
        if tools:
            said = await call(min(tools))
            suite.check("a call to one is refused", "Unknown tool" in said, said)
        status, body = await admin("POST", f"modules/{name}/load")
        suite.check("it loads again, with the same tools", status == 200 and set(body["tools"]) == tools, body)


async def run(name: str, events: str | None = None) -> int:
    """How many checks failed."""
    suite = Suite()
    if events is not None:
        print("events", flush=True)
        check_events(suite, name, events)
    async with app.router.lifespan_context(app):
        await check_guard(suite, name)
    return suite.failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name")
    parser.add_argument("--events", action="store_true", help="read recorded events from standard input")
    args = parser.parse_args()
    events = sys.stdin.read() if args.events else None
    with tempfile.TemporaryDirectory() as folder:  # its own empty data, never a running guard's
        for key, file in {"LEDGER": "ledger", "CHATS": "chats", "GOALS": "goals", "MODULES_LOADED": "modules"}.items():
            os.environ[f"AEGIS_{key}"] = str(Path(folder) / file)
        return 1 if asyncio.run(run(args.name, events)) else 0


if __name__ == "__main__":
    sys.exit(main())

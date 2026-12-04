"""Browser-interface check for a release: `aegis.py opencode --web` with the live stack.

Starts the launcher's OpenCode web server and drives it through OpenCode 2.x's API (`/api/...`),
which its browser page, terminal interface and IDE clients use, then checks what a user would see and
what the guard recorded:
- the server listens on loopback only, and wants its password;
- only the Aegis agents are offered, OpenCode's built-in ones are off, and only the Aegis provider;
- the server refuses to create an automation;
- the origin check in front of it refuses a cross-site request that carries the password (as a
  signed-in browser would send it), a rebound host name, and a cross-site WebSocket, and OpenCode's
  own port wants the password;
- two Builder chats: the first fixes the sample project, the second runs its tests; a question the
  agent asks is answered as a user would (its first option) and recorded;
- the guard ledger holds each chat's calls under its own session;
- the chat titles are short titles, not reasoning;
- the status plugin's server part answers for each chat (the terminal interface shows its line).

Run from the repository root with the stack up (`python aegis.py up`):

    python docs/validation/web_check.py --opencode <path to opencode 2.x> \
        --sample-repo <small git repo with a failing test> --out <transcript>

Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "smoke"))
sys.path.insert(0, str(ROOT))

import smoke  # noqa: E402

import aegis  # noqa: E402

PY = sys.executable
OUT: list[str] = []
BUILTIN_AGENTS = {"build", "plan", "general", "explore"}  # disabled in config/opencode.json
FIX = "The tests in the sandbox workspace fail. Find the bug, fix it, and show me that the tests pass."
RERUN = "Run the tests in the sandbox workspace and tell me whether they pass."
LEDGER = """
import json, sqlite3, sys
db = sqlite3.connect('/data/ledger.sqlite')
if sys.argv[1] == 'max':
    print(db.execute('select coalesce(max(id), 0) from events').fetchone()[0])
else:
    query = 'select id, session, tool, decision, ok from events where id > ? order by id'
    rows = db.execute(query, (int(sys.argv[1]),))
    print(json.dumps([dict(zip(('id', 'session', 'tool', 'decision', 'ok'), r)) for r in rows]))
"""


def log(text: str = "") -> None:
    print(text, flush=True)
    OUT.append(text)


class Web:
    def __init__(self, port: int, password: str, project: Path | None = None) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()
        # 2.x answers most reads for a location; without one, the agent list is empty.
        self.location = "location%5Bdirectory%5D=" + urllib.parse.quote(str(project)) if project else ""

    def at(self, path: str) -> str:
        return f"{path}{'&' if '?' in path else '?'}{self.location}" if self.location else path

    def raw(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        """Returns (status, headers, body) without raising on HTTP errors."""
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (loopback only)
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers), err.read()

    def api(self, method: str, path: str, body: dict | None = None, timeout: float = 60):
        req = urllib.request.Request(
            self.base + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Authorization": self.auth, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (loopback only)
            reply = json.loads(resp.read() or b"null")
        return reply["data"] if isinstance(reply, dict) and "data" in reply else reply


def ledger(arg: str) -> str:
    proc = subprocess.run(
        ["docker", "compose", "exec", "-T", "mcp-guard-proxy", "python", "-c", LEDGER, arg],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def lan_address() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the LAN interface
    address = probe.getsockname()[0]
    probe.close()
    return address


def guard_calls(web: Web, sid: str) -> list[dict]:
    """The guard tools a chat called, in order. In 2.x the model calls them from JavaScript through the
    code-mode tool `execute`; each `execute` part lists its calls and holds the last one's result."""
    messages = web.api("GET", f"/api/session/{sid}/message?limit=200")
    calls = []
    for message in sorted(messages, key=lambda m: m.get("time", {}).get("created", 0)):
        for part in message.get("content") or []:
            if part.get("type") != "tool":
                continue
            state = part.get("state") or {}
            text = "".join(c.get("text", "") for c in state.get("content") or [] if c.get("type") == "text")
            for call in (state.get("metadata") or {}).get("toolCalls") or []:
                calls.append({"tool": call.get("tool", ""), "status": call.get("status"), "output": text})
    return calls


def answer(field: dict):
    """What a user who goes along with the agent would pick: the first option, yes, or a plain go-ahead."""
    options = [o.get("value") for o in field.get("options") or []]
    kind = field.get("type")
    if kind == "multiselect":
        return options[:1]
    if options:
        return options[0]
    return {"boolean": True, "number": 0, "integer": 0}.get(kind, "Go ahead.")


def chat(web: Web, project: Path, text: str, limit: float = 900) -> tuple[str, list[dict], float, list[str]]:
    """One chat, run to the end. The agent may ask the user a question (OpenCode's question tool), which
    waits as an open form; the check answers it as a user would, so the chat goes on, and records it."""
    session = web.api("POST", "/api/session", {"agent": "builder", "location": {"directory": str(project)}})
    sid = session["id"]
    started = time.monotonic()
    web.api("POST", f"/api/session/{sid}/prompt", {"text": text})
    asked: list[str] = []
    answered: set[str] = set()
    while time.monotonic() - started < limit:
        time.sleep(3)
        for form in web.api("GET", f"/api/session/{sid}/form"):
            if form["id"] in answered:
                continue
            reply = {field["key"]: answer(field) for field in form.get("fields") or []}
            web.api("POST", f"/api/session/{sid}/form/{form['id']}/reply", {"answer": reply})
            answered.add(form["id"])
            questions = [f.get("description") or f.get("title") or "" for f in form.get("fields") or []]
            asked.append(f"{' / '.join(questions)[:200]!r} -> {json.dumps(reply)[:120]}")
        times = web.api("GET", f"/api/session/{sid}").get("time", {})
        if times.get("idle", 0) >= times.get("busy", 1):
            break
    return sid, guard_calls(web, sid), time.monotonic() - started, asked


def loaded_agents(web: Web) -> list[dict]:
    """The agent list, once the server has read the config: it is empty, or OpenCode's built-ins, at first."""
    agents: list[dict] = []
    for _ in range(30):
        agents = web.api("GET", web.at("/api/agent"))
        if any(a.get("id") == "builder" for a in agents):
            break
        time.sleep(2)
    return agents


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--opencode", required=True, help="path to the OpenCode 2.x binary")
    parser.add_argument("--sample-repo", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--port", type=int, default=4097)
    args = parser.parse_args()
    smoke.print = lambda *a, **k: log(" ".join(str(x) for x in a))  # route check lines into the transcript

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # OpenCode's banner isn't cp1252
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout
    log(f"# Browser interface check, commit {commit.strip()}")
    env = {**os.environ, "PATH": str(Path(args.opencode).resolve().parent) + os.pathsep + os.environ["PATH"]}
    version = subprocess.run([args.opencode, "--version"], capture_output=True, text=True).stdout.strip()
    log(f"OpenCode {version}")

    sample = Path(args.sample_repo).resolve()
    log(f"\n$ python aegis.py opencode --web <sample repo> --port {args.port} --no-browser")
    server_log = aegis.STATE / "web-check-server.log"
    server_log.parent.mkdir(parents=True, exist_ok=True)
    password = ""
    with server_log.open("w", encoding="utf-8") as sink:
        server = subprocess.Popen(  # noqa: S603
            [PY, "aegis.py", "opencode", "--web", str(sample), "--port", str(args.port), "--no-browser"],
            cwd=ROOT,
            env=env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
    try:
        for _ in range(60):
            if aegis.port_in_use("127.0.0.1", args.port):
                break
            time.sleep(1)
        password = aegis.read_env_file(aegis.TOKENS)["OPENCODE_SERVER_PASSWORD"]
        web = Web(args.port, password, sample)

        log("\n## Reachability and sign-in")
        lan = lan_address()
        with socket.socket() as s:
            s.settimeout(2)
            on_lan = s.connect_ex((lan, args.port)) == 0
        smoke.check(f"the server doesn't answer on the LAN address {lan}", not on_lan)
        status, _, _ = web.raw("GET", web.at("/api/agent"))
        smoke.check("no password: refused", status == 401, str(status))
        wrong = "Basic " + base64.b64encode(b"opencode:not-the-password").decode()
        status, _, _ = web.raw("GET", web.at("/api/agent"), headers={"Authorization": wrong})
        smoke.check("wrong password: refused", status == 401, str(status))
        agents = loaded_agents(web)
        offered = sorted(a.get("id") for a in agents if not a.get("hidden"))
        log(f"  agents offered: {offered}")
        smoke.check("right password: the Aegis agents are listed", {"builder", "planner"} <= set(offered), str(offered))
        smoke.check("OpenCode's built-in agents are off", not BUILTIN_AGENTS & set(offered), str(offered))
        models = {(a.get("model") or {}).get("providerID") for a in agents if a.get("model")}
        smoke.check("every agent that names a model uses the Aegis provider", models == {"aegis"}, str(models))
        # An agent without a model of its own (OpenCode's hidden `summary`) uses the config's default.
        defaults = {
            (doc.get("info") or {}).get("model", {}).get("providerID")
            for doc in web.api("GET", web.at("/api/config"))
            if (doc.get("info") or {}).get("model")
        }
        smoke.check("the default model, for the rest, is an Aegis one", defaults == {"aegis"}, str(defaults))
        # 2.4's automations run a prompt, code or a shell command later, with no one present. The
        # config turns them off; the server must refuse one (a harmless one, a year out, if it didn't).
        probe = {
            "name": "aegis web check",
            "directory": str(sample),
            "trigger": {"type": "at", "at": "in 365 days"},
            "action": {"type": "code", "code": "1"},
        }
        status, _, body = web.raw(
            "POST",
            web.at("/api/experimental/automation"),
            json.dumps(probe).encode(),
            {"Authorization": web.auth, "Content-Type": "application/json"},
        )
        log(f"  creating an automation: HTTP {status} {body[:120].decode('utf-8', 'replace')}")
        if status == 200:
            made = json.loads(body)["data"]["id"]
            web.raw("DELETE", web.at(f"/api/experimental/automation/{made}"), headers={"Authorization": web.auth})
        smoke.check("automations are refused", status == 403, str(status))

        log("\n## A cross-site request that carries the password, as a signed-in browser would send it")
        evil = {"Origin": "http://attacker.example", "Authorization": web.auth}
        status, headers, _ = web.raw(
            "OPTIONS", "/api/session", headers={**evil, "Access-Control-Request-Method": "POST"}
        )
        allow = {k.lower(): v for k, v in headers.items()}.get("access-control-allow-origin", "(none)")
        log(f"  preflight from another origin: HTTP {status}, Access-Control-Allow-Origin: {allow}")
        smoke.check(
            "other origins aren't allowed to read replies", allow not in ("*", "http://attacker.example"), allow
        )
        before = len(web.api("GET", "/api/session?limit=1000"))
        status, _, _ = web.raw("POST", "/api/session", b"{}", {**evil, "Content-Type": "text/plain"})
        created = len(web.api("GET", "/api/session?limit=1000")) - before
        log(f"  a 'simple' cross-site POST /api/session (text/plain): HTTP {status}, sessions created: {created}")
        smoke.check("the cross-site POST is refused, and no session is created", status == 403 and created == 0)
        status, _, _ = web.raw("GET", "/api/session", headers={"Host": "evil.example:4097", "Authorization": web.auth})
        smoke.check("a request under another host name (DNS rebinding) is refused", status == 403, str(status))
        ws = {
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": "eA==",
            "Sec-WebSocket-Version": "13",
        }
        status, _, _ = web.raw("GET", "/api/pty", headers={**evil, **ws})
        smoke.check("a cross-site WebSocket is refused", status == 403, str(status))
        internal = re.search(r"OpenCode itself listens on 127\.0\.0\.1:(\d+)", server_log.read_text(encoding="utf-8"))
        smoke.check("the launcher says where OpenCode itself listens", bool(internal))
        if internal:
            direct = Web(int(internal.group(1)), password)
            status, _, _ = direct.raw("POST", "/api/session", b"{}", {"Origin": "http://attacker.example"})
            log(f"  straight to OpenCode's own port {internal.group(1)}, without the password: HTTP {status}")
            smoke.check(
                "OpenCode's own port wants the password, which the browser only holds for the proxy", status == 401
            )

        log("\n## Two Builder chats")
        subprocess.run([PY, "aegis.py", "workspace", "load", str(sample)], cwd=ROOT, check=True, capture_output=True)
        first_event = int(ledger("max"))
        results = []
        for text in (FIX, RERUN):
            sid, calls, took, asked = chat(web, sample, text)
            names = [c["tool"] for c in calls]
            checks = [c for c in calls if c["tool"] == "aegis.code__run_check"]
            last = checks[-1]["output"] if checks else ""
            log(f"  chat {sid}: {took:.0f} s, guard calls: {names}")
            for question in asked:
                log(f"    the agent asked, and the check answered: {question}")
            results.append((sid, names, last))
        time.sleep(20)  # titles are written in the background

        (fix_sid, fix_tools, fix_last), (rerun_sid, _, rerun_last) = results
        edited = any(t in fix_tools for t in ("aegis.code__replace_in_file", "aegis.code__apply_patch"))
        smoke.check("chat 1 edited the sandbox", edited, str(fix_tools))
        smoke.check("chat 1's last test run passed", "exit code 0" in fix_last, fix_last[:300])
        smoke.check("chat 2 ran the tests and they passed", "exit code 0" in rerun_last, rerun_last[:300])

        rows = json.loads(ledger(str(first_event)))
        sessions = {r["session"] for r in rows}
        log(f"\n## Guard ledger: {len(rows)} events after id {first_event}")
        for r in rows:
            log(f"  {r['id']} {r['session'][:8]}…{r['session'][-12:]} {r['tool']} {r['decision']} ok={r['ok']}")
        chats = {s.partition(":")[2] for s in sessions}
        connections = {s.partition(":")[0] for s in sessions}
        smoke.check("every guard call carried a chat tag", all(":" in s for s in sessions), str(sessions))
        smoke.check("each chat has its own guard session", chats == {fix_sid, rerun_sid}, str(chats))
        smoke.check("both chats share one MCP connection", len(connections) == 1, str(connections))
        smoke.check("no call was denied, held, or tripped", all(r["decision"] == "allow" for r in rows))

        log("\n## Titles and status")
        for n, sid in enumerate((fix_sid, rerun_sid), 1):
            title = web.api("GET", f"/api/session/{sid}").get("title", "")
            log(f"  chat {n} title: {title!r}")
            thinking = title.lower().startswith(("okay", "<think", "the user", "let me", "alright"))
            smoke.check(f"chat {n}'s title is a title", 0 < len(title) <= 80 and not thinking, title)
            # The terminal interface asks the status plugin's server part this after each tool call.
            status = web.api("POST", web.at("/api/rpc/aegis-status/status"), {"input": {"sessionID": sid}})
            output = (status or {}).get("output") or {}
            log(f"  chat {n} status: {output.get('line')!r}")
            smoke.check(
                f"the status plugin answers for chat {n}",
                output.get("chat") == sid and str(output.get("line", "")).startswith("Aegis:"),
                str(output),
            )
    finally:
        # OpenCode runs as the launcher's child: stop the whole tree, as Ctrl+C in its window would.
        if aegis.os_key() == "windows":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(server.pid)], capture_output=True, check=False)
        else:
            server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        time.sleep(3)
        output = server_log.read_text(encoding="utf-8", errors="replace")
        if password:
            output = output.replace(password, "<password>")
        log("\n## Launcher output\n" + output.strip())
        server_log.unlink(missing_ok=True)
        smoke.check("the server is gone after stopping it", not aegis.port_in_use("127.0.0.1", args.port))

    log(f"\n{len(smoke.FAILURES)} failure(s): {smoke.FAILURES}" if smoke.FAILURES else "\nall browser checks passed")
    Path(args.out).write_text("\n".join(OUT) + "\n", encoding="utf-8")
    return 1 if smoke.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())

"""Desktop-client check for a release: OpenCode 2.x's bundled CLI, with the live stack.

The browser check (`web_check.py`) drives OpenCode's own browser server. This is its counterpart
for the desktop app, the "thick client": it runs the CLI the app bundles (`opencode-cli`) the
way the app's background service does, and checks what the guard recorded.

Why the CLI and not the window: the window can't be driven from a script without creating
sessions in the user's own OpenCode data. The app's background service and `opencode-cli serve`
are the same server, so the check starts a private one with the same environment the app needs
(`OPENCODE_CONFIG`, `OPENCODE_CONFIG_DIR`, `AEGIS_CLIENT_TOKEN`). Making the window work is the
environment step the guide gives; this check verifies that step and the client/server path.

The status display is the Aegis status plugin's desktop part, a pill above each chat's message box.
The check asks the server for it as a window does, runs it as the window host runs it
(desktop_gui_check.js, under the CLI's own Bun), and compares what it shows with the guard's ledger.

Run from the repository root with the stack up (`python aegis.py up`):

    python docs/validation/desktop_check.py --sample-repo <small git repo with a failing test> \
        --out <transcript> [--opencode-cli <bundled opencode-cli>]

Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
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
STATUS_PLUGIN = ROOT / ".opencode" / "plugins" / "aegis-status"
GUI_CHECK = Path(__file__).with_name("desktop_gui_check.js")
CODE_MODE_TOOLS = (
    "opencode_worktree_create",
    "opencode_worktree_remove",
    "opencode_worktree_list",
    "opencode_session_move",
    "opencode_session_rename",
    "opencode_models",
    "opencode_list_mcp_resources",
    "opencode_read_mcp_resource",
)


def log(text: str = "") -> None:
    print(text, flush=True)
    OUT.append(text)


def ledger(arg: str) -> str:
    proc = subprocess.run(
        ["docker", "compose", "exec", "-T", "mcp-guard-proxy", "python", "-c", LEDGER, arg],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def bundled_cli() -> Path | None:
    """The CLI the desktop app bundles, newest version folder first."""
    if os.name != "nt":
        return None
    base = Path(os.environ.get("APPDATA", "")) / "ai.opencode.desktop" / "cli"
    found = sorted(base.glob("*/opencode-cli.exe"), key=lambda p: p.parent.name, reverse=True)
    return found[0] if found else None


def version_of(binary: Path) -> str:
    out = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=False).stdout
    match = re.search(r"(\d+\.\d+\.\d+)", out)
    return match.group(1) if match else out.strip()


def user_env(name: str) -> str:
    """A persistent User environment variable on Windows; the current environment elsewhere."""
    if os.name != "nt":
        return os.environ.get(name, "")
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            return str(winreg.QueryValueEx(key, name)[0])
        except FileNotFoundError:
            return ""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def client_env(token: str, home: Path, project: Path) -> dict[str, str]:
    env = {
        **os.environ,
        "OPENCODE_CONFIG": str(ROOT / "config" / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(ROOT / ".opencode"),
        "AEGIS_CLIENT_TOKEN": token,
        "PWD": str(project),  # OpenCode 2.x takes the project directory from PWD, not the cwd
    }
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        env[f"XDG_{name}_HOME"] = str(home / name.lower())
    return env


def server_password(log_path: Path, timeout: float = 60) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        for line in text.splitlines():
            if line.startswith("server password "):
                return line.split(" ", 2)[2].strip()
        time.sleep(0.5)
    return ""


def parse_events(stdout: str) -> list[dict]:
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            with contextlib.suppress(ValueError):
                events.append(json.loads(line))
    return events


def api(url: str, password: str, path: str, body: dict | None = None, directory: str = "") -> dict:
    """One call to the private server's HTTP API, signed in as the CLI is."""
    if directory:
        path += ("&" if "?" in path else "?") + urllib.parse.urlencode({"location[directory]": directory})
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url + path, data=data, method="POST" if data else "GET")
    request.add_header("Authorization", "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode())
    if data:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 (loopback only)
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        return {"error": error.code, "body": error.read().decode("utf-8", "replace")[:300]}


def gui_check(cli: Path, url: str, password: str, directory: Path, chats: list[str]) -> dict:
    """Runs the status plugin's desktop app part under the CLI's own Bun (desktop_gui_check.js)."""
    result = subprocess.run(
        [str(cli), str(GUI_CHECK), url, password, str(directory), *chats],
        env={**os.environ, "BUN_BE_BUN": "1"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
    )  # fmt: skip
    lines = result.stdout.strip().splitlines()
    for line in lines[:-1]:
        log("    " + line)
    try:
        return json.loads(lines[-1]) if lines else {"error": result.stderr[-300:]}
    except ValueError:
        return {"error": (result.stdout + result.stderr)[-300:]}


def run_chat(cli: Path, url: str, password: str, project: Path, env: dict[str, str], text: str, timeout: float):
    command = [
        str(cli), "run", "--server", url, "--format", "json", "--archived", "--agent", "builder", "--", text,
    ]  # fmt: skip
    started = time.monotonic()
    result = subprocess.run(
        command, cwd=project, env={**env, "OPENCODE_PASSWORD": password},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )  # fmt: skip
    return result, time.monotonic() - started


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--opencode-cli", help="the desktop app's bundled opencode-cli (default: find it)")
    parser.add_argument("--sample-repo", required=True, help="a Git repository with a failing test")
    parser.add_argument("--out", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--expect-version", default=aegis.OPENCODE_CHECKED)
    parser.add_argument("--timeout", type=float, default=900, help="seconds for each chat")
    args = parser.parse_args()

    def check(name: str, ok: bool, detail: str = "") -> None:
        """smoke.check, but the line goes into the transcript as well as the console."""
        log(f"  [{'ok' if ok else 'FAIL':^4}] {name}" + (f": {detail}" if detail and not ok else ""))
        if not ok:
            smoke.FAILURES.append(name)

    smoke.check = check

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout
    log(f"# Desktop-client check, commit {commit.strip()}")

    cli = Path(args.opencode_cli) if args.opencode_cli else bundled_cli()
    smoke.check("the desktop app's bundled CLI is found", cli is not None and cli.is_file(), str(cli))
    if not cli or not cli.is_file():
        log("\nthe desktop app isn't installed, or pass --opencode-cli")
        Path(args.out).write_text("\n".join(OUT) + "\n", encoding="utf-8")
        return 1
    version = version_of(cli)
    log(f"opencode-cli {version}: {cli}")
    smoke.check(f"it is OpenCode {args.expect_version}", version == args.expect_version, version)

    log("\n## The app's environment: what makes its own window work")
    token = aegis.ensure_tokens()["AEGIS_CLIENT_TOKEN"]
    expected = {
        "OPENCODE_CONFIG": str(ROOT / "config" / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(ROOT / ".opencode"),
        "AEGIS_CLIENT_TOKEN": token,
    }
    for name, want in expected.items():
        got = user_env(name)
        if name == "AEGIS_CLIENT_TOKEN":
            shown = f"set ({len(got)} chars)" if got else "not set"
            same = got == want
        else:
            shown = got or "not set"
            same = os.path.normcase(got) == os.path.normcase(want)
        smoke.check(f"the desktop app's {name} is set for this checkout", same, shown)

    log("\n## The lockdown in the config the app loads")
    config = json.loads((ROOT / "config" / "opencode.json").read_text(encoding="utf-8"))
    off = [name for name in CODE_MODE_TOOLS if config.get("tools", {}).get(name) is False]
    smoke.check("OpenCode's own code-mode tools are off by name", len(off) == len(CODE_MODE_TOOLS), str(off))
    denied = {"webfetch": "deny", "bash": "deny", "edit": "deny"}
    smoke.check(
        "webfetch, bash and edit are denied",
        all(config.get("permission", {}).get(k) == v for k, v in denied.items()),
        str(config.get("permission")),
    )

    log("\n## A private v2 server, as the app's background service runs it")
    sample = Path(args.sample_repo).resolve()
    if not (sample / ".git").exists():
        smoke.check("--sample-repo is a Git repository", False, str(sample))
        Path(args.out).write_text("\n".join(OUT) + "\n", encoding="utf-8")
        return 1
    runtime = aegis.detect_runtime(aegis.settings()) or sys.exit("no container runtime found; start the stack first")
    if aegis.workspace_load(runtime, aegis.read_env_file(aegis.TOKENS), sample) != 0:
        smoke.check("the sample repository loads into the sandbox", False)
        Path(args.out).write_text("\n".join(OUT) + "\n", encoding="utf-8")
        return 1
    smoke.check("the sample repository loads into the sandbox", True)

    port = args.port or free_port()
    url = f"http://127.0.0.1:{port}"
    home = Path(tempfile.mkdtemp(prefix="aegis-desktop-check-"))
    env = client_env(token, home, sample)
    server_log = home / "server.log"
    with server_log.open("w", encoding="utf-8") as sink:
        server = subprocess.Popen(  # noqa: S603
            [str(cli), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
            cwd=sample, env=env, stdout=sink, stderr=subprocess.STDOUT,
        )  # fmt: skip
    password = ""
    try:
        password = server_password(server_log)
        smoke.check(
            "the v2 server starts and prints its password",
            bool(password),
            server_log.read_text("utf-8", "replace")[-300:],
        )
        if password:
            env["OPENCODE_PASSWORD"] = password
            log(f"\n## Two Builder chats through {url}")
            first_event = int(ledger("max"))
            results = []
            for text in (FIX, RERUN):
                result, took = run_chat(cli, url, password, sample, env, text, args.timeout)
                events = parse_events(result.stdout)
                session_ids = {e["sessionID"] for e in events if e.get("sessionID")}
                tools = [e.get("part", {}).get("tool") for e in events if e.get("type") == "tool_use"]
                errors = [e for e in events if e.get("type") == "error"]
                texts = [e.get("part", {}).get("text", "") for e in events if e.get("type") == "text"]
                log(f"  chat: {took:.0f} s, exit {result.returncode}, sessions {sorted(session_ids)}")
                log(f"    tools: {tools}")
                for line in texts:
                    log(f"    said: {line[:200]!r}")
                for error in errors:
                    log(f"    ERROR {json.dumps(error.get('error'))[:300]}")
                results.append((session_ids, tools, errors))
            (fix_ids, fix_tools, fix_errors), (rerun_ids, rerun_tools, rerun_errors) = results
            smoke.check("chat 1 finished without a provider error", not fix_errors, str(fix_errors)[:300])
            smoke.check("chat 2 finished without a provider error", not rerun_errors, str(rerun_errors)[:300])
            smoke.check("chat 1 used the guard through code mode", "execute" in fix_tools, str(fix_tools))
            smoke.check("chat 2 used the guard through code mode", "execute" in rerun_tools, str(rerun_tools))
            smoke.check(
                "each chat has its own session id",
                len(fix_ids) == 1 and len(rerun_ids) == 1,
                f"{fix_ids} {rerun_ids}",
            )

            rows = json.loads(ledger(str(first_event)))
            sessions = {r["session"] for r in rows}
            chats = {s.partition(":")[2] for s in sessions}
            connections = {s.partition(":")[0] for s in sessions}
            log(f"\n## Guard ledger: {len(rows)} events after id {first_event}")
            for row in rows:
                log(
                    f"  {row['id']} {row['session'][:8]}…{row['session'][-12:]} "
                    f"{row['tool']} {row['decision']} ok={row['ok']}"
                )
            smoke.check("every guard call carried a chat tag", all(":" in s for s in sessions), str(sessions))
            smoke.check("each chat has its own guard session", chats == fix_ids | rerun_ids, str(chats))
            smoke.check("both chats share one MCP connection", len(connections) == 1, str(connections))
            smoke.check("no call was denied, held, or tripped", all(r["decision"] == "allow" for r in rows))
            edits = {r["tool"] for r in rows if r["tool"] in ("code__apply_patch", "code__replace_in_file")}
            smoke.check("chat 1 edited the sandbox", bool(edits), str(edits))
            rerun_sid = next(iter(rerun_ids), "")
            rerun_checks = [
                r for r in rows if r["tool"] == "code__run_check" and r["session"].endswith(":" + rerun_sid)
            ]
            smoke.check(
                "chat 2's test run passed", bool(rerun_checks) and rerun_checks[-1]["ok"] == 1, str(rerun_checks)
            )

            log("\n## Plugins")
            log_path = home / "data" / "opencode" / "log" / "opencode.log"
            plugin_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
            failed = "Plugin must export" in plugin_text or "Plugin failed to load" in plugin_text
            smoke.check("no plugin failed to load", not failed)
            entrypoints = [line for line in plugin_text.splitlines() if "loading plugin" in line]
            for plugin in ("aegis-chat.ts", "aegis-mcp.ts", "aegis-status/server.ts"):
                smoke.check(f"the {plugin} plugin loads under 2.x", any(plugin in line for line in entrypoints))
            for line in entrypoints:
                log("  " + line.split("entrypoint=", 1)[-1].split(" ", 1)[0])

            log("\n## The status display in the app")
            listed = api(url, password, "/api/plugin").get("data", [])
            status = next((p for p in listed if p.get("id") == "aegis-status"), {})
            log(f"  aegis-status: features {status.get('features')}, state {status.get('state')}")
            smoke.check(
                "the server offers aegis-status to the app's windows (a gui part)",
                bool(status.get("features", {}).get("gui")),
                str(status),
            )
            served = api(url, password, "/api/plugin/gui?id=aegis-status").get("data", {})
            on_disk = (STATUS_PLUGIN / "gui-experimental.js").read_text(encoding="utf-8")
            smoke.check("the bundle it serves is gui-experimental.js", served.get("code") == on_disk)
            answers = {}
            for chat in sorted(fix_ids | rerun_ids):
                reply = api(url, password, "/api/rpc/aegis-status/status", {"input": {"sessionID": chat}}, str(sample))
                answers[chat] = reply.get("output", reply)
                log(f"  status of {chat}: {json.dumps(answers[chat])}")
            smoke.check(
                "the status RPC finds each chat's guard session",
                bool(answers) and all(a.get("chat") == c and a.get("budget", -1) >= 0 for c, a in answers.items()),
                str(answers),
            )
            smoke.check(
                "it reports what the ledger shows: nothing untrusted, nothing paused or held",
                all(not a.get("untrusted") and not a.get("paused") and not a.get("pending") for a in answers.values()),
            )
            log("  the bundle, run as the app's window host runs it:")
            ran = gui_check(cli, url, password, sample, sorted(answers))
            views = ran.get("views", {})
            smoke.check(
                "it needs only modules the app shares",
                set(ran.get("requires", [])) <= {"@opencode/plugin/gui", "solid-js"} and bool(ran.get("requires")),
                str(ran),
            )
            smoke.check(
                "its default export is a window setup the host accepts",
                set(ran.get("keys", [])) <= {"os", "stores", "icons", "i18n", "setup", "main"},
                str(ran.get("keys")),
            )
            smoke.check(
                "it adds one pill above the message box",
                ran.get("contributed") == ["composer-pill/aegis-status"],
                str(ran.get("contributed")),
            )
            smoke.check(
                "the pill shows each chat as clean, with its calls left",
                bool(views)
                and all(
                    v
                    and v.get("label") == "Aegis: clean"
                    and v.get("tone") == "success"
                    and any(r.get("id") == "budget" for r in v.get("rows", []))
                    for v in views.values()
                ),
                str(views),
            )
            smoke.check(
                "it asks again while a chat is open, and stops when none is",
                ran.get("repeats") is True and ran.get("stops") is True and ran.get("callsBeforeAChat") == 0,
                str(ran),
            )
            cases = ran.get("cases", {})
            want = {
                "clean": ("Aegis: clean", "success"),
                "low budget": ("Aegis: 12 calls left", "warning"),
                "untrusted": ("Aegis: untrusted content", "warning"),
                "held": ("Aegis: 2 awaiting approval", "warning"),
                "paused": ("Aegis: paused", "danger"),
                "guard down": ("Aegis: no status", "warning"),
            }
            got = {name: (cases.get(name, {}).get("label"), cases.get(name, {}).get("tone")) for name in want}
            smoke.check("the pill marks untrusted content, held calls, a pause, a silent guard", got == want, str(got))
            log("  The window isn't drawn here: the pill is the app's to show, from what this returns.")
            log("  The browser page loads no plugin's window part, so it shows none of this.")
    finally:
        if aegis.os_key() == "windows":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(server.pid)], capture_output=True, check=False)
        else:
            server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        time.sleep(2)
        output = server_log.read_text(encoding="utf-8", errors="replace") if server_log.exists() else ""
        output = output.replace(password, "<password>") if password else output
        log("\n## Server output\n" + output.strip()[-4000:])
        smoke.check("the server is gone after stopping it", not aegis.port_in_use("127.0.0.1", port))
        shutil.rmtree(home, ignore_errors=True)

    log(
        f"\n{len(smoke.FAILURES)} failure(s): {smoke.FAILURES}"
        if smoke.FAILURES
        else "\nall desktop-client checks passed"
    )
    Path(args.out).write_text("\n".join(OUT) + "\n", encoding="utf-8")
    return 1 if smoke.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())

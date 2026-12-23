import json
import re
import subprocess
import sys
import time

import pytest

import aegis
import aegis_web


@pytest.mark.parametrize("name", aegis.list_profiles())
def test_every_profile_is_valid(name):
    assert aegis.validate_profile(aegis.load_profile(name)) == []


@pytest.mark.parametrize("name", aegis.list_profiles())
def test_tier0_never_thinks(name):
    """tier0 writes titles, and serves the tier 0 eval's extractor; thinking would spend its budget first."""
    args = aegis.load_profile(name)["tiers"]["tier0"]["extra_args"]
    assert args[args.index("--reasoning-budget") + 1] == "0"


def test_workspace_commands_trust_the_read_only_mount():
    assert "safe.directory" in aegis.SAFE_DIRECTORY and "--global" in aegis.SAFE_DIRECTORY


def test_opencode_loads_the_chat_tag_plugin():
    """Without OPENCODE_CONFIG_DIR, OpenCode doesn't load .opencode/plugins, and all chats share a guard session."""
    env = aegis.opencode_env("token")
    assert env["OPENCODE_CONFIG"].endswith("opencode.json")
    plugins = aegis.Path(env["OPENCODE_CONFIG_DIR"]) / "plugins"
    assert (plugins / "aegis-chat.ts").is_file()
    assert env["AEGIS_CLIENT_TOKEN"] == "token"


class Calls(list):
    """How opencode was started, plus `proxies` and `opened` (what the browser was pointed at)."""


@pytest.fixture
def fake_opencode(monkeypatch, tmp_path):
    """aegis.py with its state in tmp_path and an `opencode` that records how it was started."""
    monkeypatch.setattr(aegis, "STATE", tmp_path / ".aegis")
    monkeypatch.setattr(aegis, "TOKENS", tmp_path / ".aegis" / "tokens.env")
    # The real run folder names the tiers running on this machine, if any; these tests start none.
    monkeypatch.setattr(aegis, "RUN", tmp_path / ".aegis" / "run")
    monkeypatch.setattr(aegis, "RUN_PROFILE", tmp_path / ".aegis" / "run" / "profile")
    monkeypatch.setattr(aegis.shutil, "which", lambda name: "opencode")
    version = {"value": "opencode v2.4.4"}
    calls = Calls()
    monkeypatch.setattr(aegis, "opencode_version", lambda binary: version["value"])

    def fake_call(command, env=None, cwd=None):
        calls.append({"command": command, "env": env, "cwd": cwd})
        return 0

    class FakeServer:
        def __init__(self, command, env=None, cwd=None):
            calls.append({"command": command, "env": env, "cwd": cwd})

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    class FakeProxy:
        def __init__(self, public, upstream):
            proxies.append((public, upstream))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            proxies.append("stopped")

    proxies: list = []
    opened: list = []
    monkeypatch.setattr(aegis.subprocess, "call", fake_call)
    monkeypatch.setattr(aegis.subprocess, "Popen", FakeServer)
    monkeypatch.setattr(aegis_web, "Proxy", FakeProxy)
    monkeypatch.setattr(aegis_web, "free_port", lambda: 51234)
    monkeypatch.setattr(aegis, "port_in_use", lambda host, port: True)
    monkeypatch.setattr(aegis.webbrowser, "open", opened.append)
    calls.proxies, calls.opened = proxies, opened
    return calls, version


def test_web_puts_opencode_behind_the_origin_check_on_loopback(fake_opencode, tmp_path, capsys):
    calls, _ = fake_opencode
    assert aegis.main(["opencode", "--web", str(tmp_path)]) == 0
    (started,) = calls
    # OpenCode serves on a spare loopback port; the user's port is the proxy in front of it.
    assert started["command"] == ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "51234"]
    assert calls.proxies == [(4096, 51234), "stopped"]
    assert calls.opened == ["http://127.0.0.1:4096/"]  # the browser opens the proxy, never OpenCode's port
    assert started["cwd"] == tmp_path.resolve()
    env = started["env"]
    password = env["OPENCODE_SERVER_PASSWORD"]
    assert len(password) >= 20
    assert env["OPENCODE_CONFIG_DIR"].endswith(".opencode")
    # A private OpenCode home under .aegis, so no other OpenCode setup leaks in.
    assert all(env[f"XDG_{n}_HOME"].startswith(str(tmp_path / ".aegis" / "opencode-web")) for n in ("CONFIG", "DATA"))
    assert password in capsys.readouterr().out
    # The password is kept and reused.
    assert aegis.main(["opencode", "--web", str(tmp_path)]) == 0
    assert calls[1]["env"]["OPENCODE_SERVER_PASSWORD"] == password
    assert aegis.read_env_file(tmp_path / ".aegis" / "tokens.env")["OPENCODE_SERVER_PASSWORD"] == password


def test_web_takes_a_port(fake_opencode, tmp_path):
    calls, _ = fake_opencode
    aegis.main(["opencode", "--web", "--port", "4300", str(tmp_path)])
    assert calls.proxies[0] == (4300, 51234)
    assert calls.opened == ["http://127.0.0.1:4300/"]


def test_web_can_leave_the_browser_closed(fake_opencode, tmp_path):
    calls, _ = fake_opencode
    assert aegis.main(["opencode", "--web", "--no-browser", str(tmp_path)]) == 0
    assert calls.opened == []
    assert calls.proxies == [(4096, 51234), "stopped"]


def test_web_signs_in_with_opencode_2s_own_password_page(fake_opencode, tmp_path, capsys):
    calls, _ = fake_opencode
    assert aegis.main(["opencode", "--web", str(tmp_path)]) == 0
    password = calls[0]["env"]["OPENCODE_SERVER_PASSWORD"]
    out = capsys.readouterr().out
    assert '"Use password"' in out and "server address http://127.0.0.1:4096," in out and password in out


@pytest.mark.parametrize("web", [True, False])
@pytest.mark.parametrize("version", ["1.19.5", "3.0.0", "0.9.1", "", "unknown"])
def test_opencode_refuses_anything_but_2x(fake_opencode, tmp_path, capsys, version, web):
    """1.x is no longer supported: its plugin API, web server and tools differ from 2.x's."""
    calls, current = fake_opencode
    current["value"] = version
    with pytest.raises(SystemExit):
        aegis.main(["opencode", *(["--web"] if web else []), str(tmp_path)])
    assert calls == []
    assert "releases/tag/v2.4.4" in capsys.readouterr().err


@pytest.mark.parametrize("printed", ["2.3.0", "opencode v2.4.4"])
def test_the_terminal_ui_gets_a_private_server(fake_opencode, tmp_path, printed):
    # Not the shared background service, which may be the desktop app's, started without the token.
    calls, current = fake_opencode
    current["value"] = printed
    aegis.main(["opencode", str(tmp_path)])
    assert calls[0]["command"] == ["opencode", "--standalone", str(tmp_path)]
    assert calls[0]["env"]["AEGIS_CLIENT_TOKEN"]
    assert "OPENCODE_SERVER_PASSWORD" not in calls[0]["env"] or calls[0]["env"]["OPENCODE_SERVER_PASSWORD"] == (
        aegis.os.environ.get("OPENCODE_SERVER_PASSWORD")
    )


@pytest.mark.parametrize(
    ("printed", "major"),
    [("1.19.5", 1), ("2.3.0", 2), ("opencode v2.4.4", 2), ("v3.1.0", 3), ("", 0), ("unknown", 0), ("opencode", 0)],
)
def test_opencode_major_reads_both_version_formats(printed, major):
    assert aegis.opencode_major(printed) == major


@pytest.mark.parametrize("name", ["aegis-chat", "aegis-mcp"])
def test_the_plugins_are_2x_plugins(repo_root, name):
    """OpenCode 2.x refuses a plugin file without a default `{ id, setup }`; nothing else is exported."""
    plugins = repo_root / ".opencode" / "plugins"
    assert sorted(p.name for p in plugins.iterdir()) == ["aegis-chat.ts", "aegis-mcp.ts", "aegis-status"]
    source = (plugins / f"{name}.ts").read_text(encoding="utf-8")
    exports = [line for line in source.splitlines() if line.startswith("export ")]
    assert exports == ["export default {"]
    default = source[source.index("export default {") :]
    assert f'id: "{name}"' in default and "setup:" in default and "server:" not in default
    assert "@opencode-ai/plugin" not in source  # nothing needs the plugin package at runtime
    # Over ACP, stdout carries the protocol: a plugin that printed there would break the IDE's session.
    assert "console.log" not in source


def test_the_mcp_plugin_keeps_only_the_guards_server(repo_root):
    """An IDE sends its own MCP servers over ACP, and OpenCode connects them as given; their tools
    would bypass the guard. The plugin removes every server but the guard's, before connecting."""
    source = (repo_root / ".opencode" / "plugins" / "aegis-mcp.ts").read_text(encoding="utf-8")
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    assert list(config["mcp"]) == ["aegis"] and 'const GUARD_SERVER = "aegis"' in source
    assert "await ctx.mcp.transform(" in source
    transform = source[source.index("await ctx.mcp.transform(") : source.index('ctx.tool.hook("execute.before"')]
    assert "if (name !== GUARD_SERVER) {" in transform and "servers.remove(name)" in transform
    # The backstop: a call to another server's tool is refused, and so is one it can't place.
    hook = source[source.index('ctx.tool.hook("execute.before"') :]
    assert "namespace === GUARD_SERVER) return" in hook and "throw new Error(" in hook
    assert "servers = undefined // can't tell: refuse" in hook


def test_opencode_loads_the_mcp_plugin():
    plugins = aegis.Path(aegis.opencode_env("token")["OPENCODE_CONFIG_DIR"]) / "plugins"
    assert (plugins / "aegis-mcp.ts").is_file()


def test_acp_starts_opencode_acp_wired_to_the_harness_and_prints_nothing(fake_opencode, capsys):
    """The IDE starts `aegis.py acp` and talks to it over stdin and stdout: nothing else goes there."""
    calls, _ = fake_opencode
    assert aegis.main(["acp"]) == 0
    assert calls[0]["command"] == ["opencode", "acp"]
    env = calls[0]["env"]
    assert env["AEGIS_CLIENT_TOKEN"] and env["OPENCODE_CONFIG"].endswith("opencode.json")
    assert (aegis.Path(env["OPENCODE_CONFIG_DIR"]) / "plugins" / "aegis-mcp.ts").is_file()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("version", ["1.19.5", "3.0.0", ""])
def test_acp_refuses_anything_but_2x_on_stderr(fake_opencode, capsys, version):
    calls, current = fake_opencode
    current["value"] = version
    with pytest.raises(SystemExit):
        aegis.main(["acp"])
    out = capsys.readouterr()
    assert calls == [] and out.out == "" and "releases/tag/v2.4.4" in out.err


def test_the_2x_status_plugin_has_server_terminal_and_desktop_parts_that_agree(repo_root):
    """OpenCode 2.x loads a folder in .opencode/plugins by its file names: `server`, `tui`, and
    `gui-experimental.js`, a CommonJS bundle the desktop app's windows run."""
    folder = repo_root / ".opencode" / "plugins" / "aegis-status"
    assert sorted(p.name for p in folder.iterdir()) == ["gui-experimental.js", "server.ts", "tui.ts"]

    def definition(name: str) -> str:
        source = (folder / name).read_text(encoding="utf-8")
        end = "} as const" if name.endswith(".ts") else "}\n\nconst EVERY_MS"
        return source[source.index("const AegisStatus = {") : source.index(end)]

    for name in ("server.ts", "tui.ts"):
        source = (folder / name).read_text(encoding="utf-8")
        assert [line for line in source.splitlines() if line.startswith("export ")] == ["export default {"]
    # The RPC all three parts use, copied in each.
    assert definition("server.ts") == definition("tui.ts") == definition("gui-experimental.js")
    server = (folder / "server.ts").read_text(encoding="utf-8")
    assert "ctx.rpc.register(AegisStatus" in server and "AEGIS_CLIENT_TOKEN" in server
    tui = (folder / "tui.ts").read_text(encoding="utf-8")
    assert "context.client.rpc(AegisStatus)" in tui and "AEGIS_CLIENT_TOKEN" not in tui  # the token stays in the server
    gui = (folder / "gui-experimental.js").read_text(encoding="utf-8")
    assert "ctx.client\n            .rpc(AegisStatus)" in gui and "AEGIS_CLIENT_TOKEN" not in gui
    # Only the modules the desktop app shares with a plugin's window part, and no import syntax:
    # the app runs the file as a CommonJS function.
    assert re.findall(r'require\("([^"]+)"\)', gui) == ["@opencode/plugin/gui", "solid-js"]
    assert not re.search(r"^\s*(import|export) ", gui, re.MULTILINE)
    assert gui.rstrip().endswith("module.exports = { default: { icons: { shield: SHIELD }, setup }, view }")


def test_the_chat_plugin_signs_what_the_guard_verifies(repo_root):
    """The plugin and aegis_guard.chat must agree on the message they sign and the tag's shape."""
    source = (repo_root / ".opencode" / "plugins" / "aegis-chat.ts").read_text(encoding="utf-8")
    assert "const signed = `aegis-chat2:${chat}:${parent}:${root}:${role}:${turn}`" in source
    assert "args[TAG_ARG] = `v2.${chat}.${parent}.${root}.${role}.${turn}.${mac}`" in source
    assert 'createHmac("sha256", TOKEN).update(signed).digest("hex")' in source
    # The turn comes from the user's messages and answers, and never from a subagent's chat.
    assert 'ctx.session.hook("prompt"' in source and source.count("await noteTurn(") == 2
    assert "!info.parentID" in source
    # An answer counts only when the question tool completed with one: not cancelled, not empty.
    assert 'ctx.tool.hook("execute.after"' in source
    assert "if (answered(event)) await noteTurn(event?.sessionID, event?.id, typedByUser, placeOf)" in source
    assert 'event?.tool !== "question" || event?.status !== "completed"' in source
    assert "event?.result?.output?.answers" in source
    # Every guard call is tagged; a chat's place comes from OpenCode's record of the session: its
    # parent, the session a fork came from, and the agent it runs as. The turn is the root's.
    assert source.count("await tag(") == 1
    assert "parent: info.parentID ?? null, fork: info.fork?.sessionID ?? null, agent: info.agent ?? null" in source
    assert "const turn = turns.get(root)" in source and "turns.set(place.root, messageID)" in source
    assert 'const TAG_ARG = "_aegis_chat"' in source


CRLF_DIFF = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\r\n+x = 2\r\n"


def test_workspace_export_keeps_crlf_lines(monkeypatch, tmp_path):
    """Text mode turned the diff's CRLF lines into LF, so a patch for a CRLF file no longer applied."""
    calls = []

    def fake_compose(runtime, *args, env, capture=False, text=True):
        calls.append(text)
        return subprocess.CompletedProcess(args, 0, stdout=CRLF_DIFF if not text else CRLF_DIFF.decode(), stderr=b"")

    monkeypatch.setattr(aegis, "compose", fake_compose)
    monkeypatch.setattr(aegis, "detect_runtime", lambda cfg: "docker")
    monkeypatch.setattr(aegis, "ROOT", tmp_path)
    assert aegis.workspace_diff("docker", {}) == CRLF_DIFF
    assert aegis.main(["workspace", "export"]) == 0
    assert calls == [False, False]
    (patch,) = (tmp_path / "exports").glob("*.patch")
    assert patch.read_bytes() == CRLF_DIFF


def test_profiles_exist():
    assert "cpu-only" in aegis.list_profiles()
    assert len(aegis.list_profiles()) >= 8


def test_validate_catches_port_collision():
    profile = aegis.load_profile("cpu-only")
    profile["tiers"]["tier1"]["port"] = profile["tiers"]["tier0"]["port"]
    assert any("used twice" in p for p in aegis.validate_profile(profile))


def test_validate_catches_guard_port():
    profile = aegis.load_profile("cpu-only")
    profile["tiers"]["tier0"]["port"] = 4100
    assert any("collides" in p for p in aegis.validate_profile(profile))


def test_read_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# comment\nA=1\nB="two"  # trailing\n\nC=\n', encoding="utf-8")
    assert aegis.read_env_file(env) == {"A": "1", "B": "two", "C": ""}


def test_opencode_config_points_at_loopback(repo_root):
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    assert config["provider"]["aegis"]["options"]["baseURL"].startswith("http://127.0.0.1:")
    assert config["mcp"]["aegis"]["url"].startswith("http://127.0.0.1:")
    for name, agent in config["agent"].items():
        if agent.get("disable") or name == "compaction":  # OpenCode's own, with its own prompt
            continue
        prompt = agent["prompt"].removeprefix("{file:").removesuffix("}")
        assert (repo_root / "config" / prompt).is_file()


def test_opencode_host_tools_and_builtin_agents_are_off(repo_root):
    """Every action goes through the guard: OpenCode's own tools that touch the host, the web, or
    other agents are denied, its built-in agents are disabled, and only local models are listed."""
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    host_tools = {"edit", "bash", "webfetch", "websearch", "codesearch", "read", "glob", "grep"}
    host_tools |= {"list", "lsp", "skill", "external_directory", "task"}
    assert {tool: config["permission"].get(tool) for tool in host_tools} == dict.fromkeys(host_tools, "deny")
    assert set(config["permission"].values()) == {"deny"}
    for builtin in ("build", "plan", "general", "explore"):
        assert config["agent"][builtin] == {"disable": True}
    assert set(config["agent"]["compaction"]) == {"model"}  # only its model: OpenCode gives it no tools
    assert config["enabled_providers"] == ["aegis"]
    assert config["default_agent"] == "planner"
    # Only the planner may delegate (A2: it leads), and only to the roles the guard knows.
    delegating = {name for name, agent in config["agent"].items() if "task" in agent.get("permission", {})}
    assert delegating == {"planner"}
    roles = {"builder", "verifier", "researcher", "reviewer"}
    assert config["agent"]["planner"]["permission"]["task"] == {"*": "deny", **dict.fromkeys(roles, "allow")}


OPENCODE2_CODE_MODE_TOOLS = (
    "worktree_create",
    "worktree_remove",
    "worktree_list",
    "session_move",
    "session_rename",
    "models",
    "list_mcp_resources",
    "read_mcp_resource",
    "list_mcp_events",  # new in 2.4
)


def test_opencode2_code_mode_tools_are_off(repo_root):
    """OpenCode 2.x's code-mode `execute` can call OpenCode's own tools, and the permission rules
    don't cover them: in the W8 audit `worktree_create` ran `git` on the host. They are turned off
    by name. A `"opencode_*"` wildcard made 2.3.0 hang while loading the config, so each is listed."""
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    assert {f"opencode_{name}": False for name in OPENCODE2_CODE_MODE_TOOLS}.items() <= config["tools"].items()
    assert "opencode_*" not in config["tools"]
    # `fetch` inside code mode is the webfetch permission, which must stay denied.
    assert config["tools"]["webfetch"] is False and config["permission"]["webfetch"] == "deny"


def test_opencode_automations_are_off(repo_root):
    """OpenCode 2.4 added automations: code mode's `tools.automation.create` schedules a prompt, code
    or shell action that later runs with no one at the keyboard. A scheduled prompt would also look
    like the user's next message and resume a chat the breaker paused. Checked on 2.4.4: with
    `"automations": false` the namespace is gone."""
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    assert config["automations"] is False


def test_planner_cannot_change_the_workspace(repo_root, code_worker_tools):
    """The planner keeps only the code worker's readers and run_check; every other worker tool is off.

    The tools come from the worker's MCP registry, so a new writer is caught whatever its policy rule says."""
    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    allowed = {"list_files", "read_file", "diff", "run_check", "review_checks"}
    assert allowed.issubset(code_worker_tools)
    planner = config["agent"]["planner"]["tools"]
    left_on = {tool for tool in code_worker_tools - allowed if planner.get(f"aegis_code__{tool}") is not False}
    assert left_on == set()


def test_versions_agree(repo_root):
    import tomllib

    from aegis_guard import __version__ as guard_version
    from aegis_router import __version__ as router_version

    with (repo_root / "pyproject.toml").open("rb") as fh:
        project_version = tomllib.load(fh)["project"]["version"]
    assert aegis.VERSION == project_version == guard_version == router_version
    changelog = (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{aegis.VERSION}]" in changelog


def test_pull_uses_the_release_images():
    assert aegis.image_settings(pull=True) == {"AEGIS_REGISTRY": aegis.REGISTRY, "AEGIS_VERSION": aegis.VERSION}
    assert aegis.image_settings(pull=False) == {}


def test_compose_images_follow_registry_and_version(repo_root):
    import yaml

    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    # workspace-prepare runs the code worker's image (its prepare.py), so the installed environment
    # matches the worker's Python exactly; it has no image or build of its own.
    shares = {"workspace-prepare": "code-worker", "web-egress": "web-reader", "lean-prepare": "lean-worker"}
    # Run as their makers publish them, pinned by digest, never rebuilt or republished (vLLM's is ~20 GB).
    upstream = {"vllm-tier1"}
    for name, service in compose["services"].items():
        if name in upstream:
            assert re.fullmatch(r"[a-z0-9./-]+:v[\d.]+@sha256:[0-9a-f]{64}", service["image"]), name
            assert "build" not in service
            continue
        image = shares.get(name, name)
        assert service["image"] == f"${{AEGIS_REGISTRY:-aegis-local}}/{image}:${{AEGIS_VERSION:-dev}}"
        assert ("build" in service) == (name not in shares)


def test_compose_publishes_only_to_loopback(repo_root):
    import yaml

    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port}"
    for name in ("code-worker", "math-physics-mcp", "writing-auditor", "web-reader"):
        service = compose["services"][name]
        assert "ports" not in service
        for network in service["networks"]:
            assert compose["networks"][network].get("internal") is True


# -- the running profile ---------------------------------------------------------------------


@pytest.fixture
def run_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(aegis, "RUN", tmp_path)
    monkeypatch.setattr(aegis, "RUN_PROFILE", tmp_path / "profile")
    monkeypatch.setattr(aegis, "pid_alive", lambda pid: pid == 111)
    for tier in aegis.TIERS:
        (tmp_path / f"{tier}.pid").write_text("111")
    return tmp_path


def test_running_profile_is_what_up_started(run_dir):
    assert aegis.running_profile() is None  # tiers from before the record existed
    aegis.record_profile("nvidia-8gb", left_running=False)
    assert aegis.running_profile() == "nvidia-8gb"


@pytest.mark.parametrize("pid", ["222", "", None])
def test_running_profile_is_unknown_when_a_tier_is_gone(run_dir, pid):
    aegis.record_profile("nvidia-8gb", left_running=False)
    if pid is None:
        (run_dir / "tier0.pid").unlink()
    else:
        (run_dir / "tier0.pid").write_text(pid)
    assert aegis.running_profile() is None


def test_a_vllm_tier_needs_no_process_of_its_own(run_dir):
    aegis.record_profile("nvidia-12gb-vllm", left_running=False)
    (run_dir / "tier1.pid").unlink()  # tier 1 runs in its container
    assert aegis.running_profile() == "nvidia-12gb-vllm"
    (run_dir / "tier0.pid").write_text("222")  # tier 0's llama-server is gone
    assert aegis.running_profile() is None


def test_a_tier_left_running_makes_another_profile_unknown(run_dir):
    aegis.record_profile("nvidia-12gb", left_running=False)
    aegis.record_profile("nvidia-12gb", left_running=True)  # one tier restarted, same profile
    assert aegis.running_profile() == "nvidia-12gb"
    aegis.record_profile("cpu-only", left_running=True)  # a mix of two profiles
    assert aegis.running_profile() is None


def test_stopping_the_tiers_forgets_the_profile(run_dir, monkeypatch):
    aegis.record_profile("nvidia-8gb", left_running=False)
    monkeypatch.setattr(aegis, "pid_alive", lambda pid: False)
    aegis.stop_tiers()
    assert not (run_dir / "profile").exists()


# -- llama-server on Linux -------------------------------------------------------------------


@pytest.fixture
def linux_docker(monkeypatch):
    """Linux with Docker, whose bridge gateway is 172.17.0.1."""
    monkeypatch.setattr(aegis, "IS_WINDOWS", False)
    monkeypatch.setattr(aegis.platform, "system", lambda: "Linux")
    gateway = aegis.subprocess.CompletedProcess([], 0, "172.17.0.1\n", "")
    monkeypatch.setattr(aegis.subprocess, "run", lambda *a, **k: gateway)


def test_llama_server_binds_the_bridge_when_this_machine_has_it(linux_docker, monkeypatch):
    monkeypatch.setattr(aegis, "is_local_address", lambda address: address == "172.17.0.1")
    assert aegis.llama_bind_host({}, "docker") == "172.17.0.1"


def test_llama_server_binds_loopback_when_the_bridge_is_docker_desktops(linux_docker, monkeypatch):
    monkeypatch.setattr(aegis, "is_local_address", lambda address: False)
    assert aegis.llama_bind_host({}, "docker") == "127.0.0.1"
    assert aegis.llama_bind_host({"AEGIS_LLAMA_HOST": "10.0.0.5"}, "docker") == "10.0.0.5"


def test_is_local_address():
    assert aegis.is_local_address("127.0.0.1")
    assert not aegis.is_local_address("192.0.2.1")  # reserved for documentation


def test_waiting_stops_when_llama_server_exits():
    proc = aegis.subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"])
    proc.wait()
    started = time.monotonic()
    assert not aegis.wait_healthy("127.0.0.1", 9, 60, proc)
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(
    "output, expected",
    [
        ("Available devices:\n  (none)\n", True),
        ("Available devices:\n", True),
        ("Available devices:\n  CUDA0: NVIDIA GeForce RTX 4070 (12281 MiB, 11090 MiB free)\n", False),
        ("error: unknown argument: --list-devices\n", False),
    ],
)
def test_sees_no_gpu(monkeypatch, output, expected):
    done = aegis.subprocess.CompletedProcess([], 0, output, "")
    monkeypatch.setattr(aegis.subprocess, "run", lambda *a, **k: done)
    assert aegis.sees_no_gpu("llama-server") is expected


# -- context limits --------------------------------------------------------------------------


@pytest.mark.parametrize("name", aegis.list_profiles())
def test_opencode_is_told_what_the_profile_holds(name):
    """Without limits OpenCode never summarizes a long chat, and it ends in an overflow error."""
    profile = aegis.load_profile(name)
    models = aegis.context_limits(profile)["provider"]["aegis"]["models"]
    for model, tier in (("aegis-reasoner", "tier1"), ("aegis-summary", "tier1"), ("aegis-fast", "tier0")):
        assert models[model]["limit"]["context"] == profile["tiers"][tier]["ctx"]
        assert 0 < models[model]["limit"]["output"] <= profile["tiers"][tier]["ctx"] // 4


def test_the_default_limits_fit_every_profile(repo_root):
    import json

    config = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))
    for model, tier in (("aegis-reasoner", "tier1"), ("aegis-summary", "tier1"), ("aegis-fast", "tier0")):
        limit = config["provider"]["aegis"]["models"][model]["limit"]
        smallest = min(aegis.load_profile(n)["tiers"][tier]["ctx"] for n in aegis.list_profiles())
        assert 0 < limit["context"] <= smallest and 0 < limit["output"] < limit["context"]
    assert config["compaction"]["auto"] is True
    assert config["agent"]["compaction"]["model"] == "aegis/aegis-summary"


def test_the_launcher_passes_the_limits():
    import json

    env = aegis.opencode_env("token", aegis.load_profile("nvidia-12gb"))
    content = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert content["provider"]["aegis"]["models"]["aegis-reasoner"]["limit"] == {"context": 32768, "output": 8192}
    assert set(content) == {"provider"} and set(content["provider"]) == {"aegis"}  # nothing but limits
    assert "OPENCODE_CONFIG_CONTENT" not in aegis.opencode_env("token")


def test_each_tier_takes_one_request_at_a_time():
    """With shared slots, 26,731 and 7,345 tokens at once overflowed a 32,768 context, and both failed."""
    assert aegis.slot_args({"extra_args": ["--jinja"]}) == ["--parallel", "1"]
    for own in (["--parallel", "2"], ["-np", "2"], ["--parallel=2"]):
        assert aegis.slot_args({"extra_args": own}) == []
    for name in aegis.list_profiles():
        for tier in aegis.TIERS:
            assert aegis.slot_args(aegis.load_profile(name)["tiers"][tier]) == ["--parallel", "1"], (name, tier)


# -- web sources -----------------------------------------------------------------------------


def test_the_web_reader_has_no_route_out_and_the_gateway_reaches_nothing_else(repo_root):
    import yaml

    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    services, networks = compose["services"], compose["networks"]
    reader, gateway = services["web-reader"], services["web-egress"]
    assert reader["profiles"] == gateway["profiles"] == ["web"]  # off unless asked for
    on = {name: {s for s, spec in services.items() if name in spec.get("networks", [])} for name in networks}
    assert on["sandbox-web"] == {"web-reader", "mcp-guard-proxy"}
    assert on["web-gateway"] == {"web-reader", "web-egress"}
    assert on["web-out"] == {"web-egress"}
    assert set(gateway["networks"]) == {"web-gateway", "web-out"}
    assert gateway["user"] == "0:0" and set(gateway["cap_add"]) == {"NET_ADMIN", "SETGID", "SETUID"}  # netblock.py
    others = {k: v for k, v in services.items() if k != "web-egress"}
    assert not any("cap_add" in v or v.get("privileged") for v in others.values())
    # Only the gateway runs as root; a service that sets a user sets one that isn't.
    assert all(str(v["user"]).split(":")[0] not in {"0", "root"} for v in others.values() if "user" in v)
    for spec in (reader, gateway):
        assert spec["cap_drop"] == ["ALL"] and "no-new-privileges:true" in spec["security_opt"]
        assert spec["read_only"] and "ports" not in spec and "extra_hosts" not in spec
        assert not any("TOKEN" in key or "PAT" in key for key in spec.get("environment", {}))
        assert all(str(v).endswith(":ro") for v in spec["volumes"])


def test_only_the_researcher_is_offered_the_web_and_nothing_private(repo_root):
    import json

    agents = json.loads((repo_root / "config" / "opencode.json").read_text(encoding="utf-8"))["agent"]
    for name, agent in agents.items():
        if agent.get("disable") or name == "compaction":  # a summary, with no tools at all
            continue
        tools = agent["tools"]
        assert tools.get("aegis_web__*", tools.get("aegis_*")) is (name == "researcher"), name
    researcher = agents["researcher"]["tools"]
    assert researcher["aegis_*"] is False
    assert {k for k, v in researcher.items() if v} == {"aegis_web__*", "aegis_math__*"}


@pytest.mark.parametrize("value, expected", [("true", True), ("1", True), ("YES", True), ("false", False), ("", False)])
def test_web_is_off_unless_asked_for(value, expected):
    assert aegis.web_enabled({"AEGIS_WEB_ENABLED": value}) is expected
    assert not aegis.web_enabled({})


def test_a_changed_config_file_recreates_the_services_that_read_it(repo_root, monkeypatch, tmp_path):
    """After an upgrade the router went on without the web extractor: Compose doesn't look inside mounted files."""
    import shutil

    import yaml

    services = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    for name, spec in services.items():
        mounts_config = any("./config/" in str(v) for v in spec.get("volumes", []))
        assert mounts_config == ("aegis.config" in spec.get("labels", {})), name
    shutil.copytree(repo_root / "config", tmp_path / "config")
    monkeypatch.setattr(aegis, "ROOT", tmp_path)
    before = aegis.config_hash()
    assert before == aegis.config_hash()
    for name in ("router.yaml", "policy.yaml", "mcp-servers.yaml", "web-sources.toml", "modules/workbench.toml"):
        with (tmp_path / "config" / name).open("a", encoding="utf-8") as fh:
            fh.write("\n# changed\n")
        assert (after := aegis.config_hash()) != before
        before = after


@pytest.mark.parametrize(
    ("seconds", "words"),
    [(5, "under a minute"), (125, "2 min"), (3 * 3600 + 7 * 60, "3 h 7 min"), (2 * 86400 + 5, "2 days")],
)
def test_pending_says_how_long_a_call_has_waited(seconds, words):
    assert aegis.waited(seconds) == words


@pytest.mark.parametrize(
    ("owner", "shown"), [("0123456789abcdef", "session 01234567,"), ("chat:ses_d6e31123affe", "chat ses_d6e31123,")]
)
def test_pending_names_the_chat_or_the_connection(monkeypatch, capsys, owner, shown):
    item = {"id": "a1", "tool": "code__apply_patch", "session": owner, "waiting_seconds": 5, "reason": "r",
            "taint_sources": [], "arguments": {}}  # fmt: skip
    monkeypatch.setattr(aegis, "_admin", lambda path: {"pending": [item]})
    aegis.main(["pending"])
    assert f"({shown} waiting under a minute)" in capsys.readouterr().out


def test_deciding_on_an_expired_call_says_why(monkeypatch, capsys):
    import io
    import urllib.error

    def expired(url, method="GET", token=None, **_):
        body = json.dumps({"status": "expired", "note": "the chat's connection closed"}).encode()
        raise urllib.error.HTTPError(url, 409, "Conflict", {}, io.BytesIO(body))

    monkeypatch.setattr(aegis, "settings", lambda: {"AEGIS_ADMIN_TOKEN": "x" * 32})
    monkeypatch.setattr(aegis, "http_json", expired)
    with pytest.raises(SystemExit):
        aegis._admin("/admin/approvals/abc12345/approve", method="POST")
    assert "abc12345 expired: the chat's connection closed" in capsys.readouterr().err


# -- the writing auditor's vector store ------------------------------------------------------


def test_qdrant_is_isolated_like_a_sandbox(repo_root):
    import yaml

    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    qdrant = compose["services"]["qdrant"]
    assert qdrant["profiles"] == ["embeddings"]  # off unless aegis.py turns it on
    assert qdrant["networks"] == ["sandbox-writing"] and "ports" not in qdrant
    assert compose["networks"]["sandbox-writing"]["internal"] is True
    assert qdrant["read_only"] is True and qdrant["cap_drop"] == ["ALL"]
    env = qdrant["environment"]
    assert env["QDRANT__SERVICE__API_KEY"] == "${AEGIS_QDRANT_KEY:-}"
    assert env["QDRANT__TELEMETRY_DISABLED"] == "true" and env["QDRANT__SERVICE__ENABLE_STATIC_CONTENT"] == "false"
    dockerfile = (repo_root / "services" / "qdrant" / "Dockerfile").read_text(encoding="utf-8")
    base = next(line for line in dockerfile.splitlines() if line.startswith("FROM "))
    assert re.fullmatch(r"FROM qdrant/qdrant:v[\d.]+@sha256:[0-9a-f]{64}", base)  # pinned by digest
    assert "\nUSER 10001\n" in dockerfile  # not the upstream image's root


def test_the_auditor_reads_its_models_and_nothing_else_new(repo_root):
    import yaml

    auditor = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))["services"][
        "writing-auditor"
    ]
    assert "./models/auditor:/models:ro" in auditor["volumes"]
    assert auditor["networks"] == ["sandbox-writing"]
    assert auditor["environment"]["AEGIS_QDRANT_URL"] == "http://qdrant:6333"


@pytest.fixture
def fake_up(monkeypatch, tmp_path):
    """`up --no-inference` with compose recorded instead of run, and state in tmp_path."""
    calls = []
    monkeypatch.setattr(aegis, "STATE", tmp_path / ".aegis")
    monkeypatch.setattr(aegis, "TOKENS", tmp_path / ".aegis" / "tokens.env")
    monkeypatch.setattr(aegis, "IMAGES", tmp_path / ".aegis" / "images.env")
    monkeypatch.setattr(aegis, "AUDITOR_MODELS", tmp_path / "models" / "auditor")
    monkeypatch.setattr(aegis, "EMBEDDINGS", tmp_path / "models" / "auditor" / "embeddings")
    monkeypatch.setattr(aegis, "MODULES_LOADED", tmp_path / ".aegis" / "modules.json")
    monkeypatch.setattr(aegis, "sync_modules", lambda modules: True)
    monkeypatch.setattr(aegis, "settings", lambda: {})
    monkeypatch.setattr(aegis, "detect_runtime", lambda cfg: "docker")

    def fake_compose(runtime, *args, env, capture=False, **kwargs):
        calls.append((args, dict(env)))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(aegis, "compose", fake_compose)
    return calls


def test_up_leaves_qdrant_off_without_the_model(fake_up, tmp_path):
    assert aegis.main(["up", "--no-inference", "--no-build"]) == 0
    up = next(env for args, env in fake_up if args[0] == "up")
    assert "embeddings" not in up.get("COMPOSE_PROFILES", "") and "AEGIS_QDRANT_KEY" not in up
    assert any(args[:4] == ("--profile", "embeddings", "rm", "--stop") for args, _ in fake_up)  # stopped if running
    assert (tmp_path / "models" / "auditor").is_dir()  # the mount's source exists


def test_up_starts_qdrant_with_a_kept_key_when_the_model_is_there(fake_up, tmp_path):
    folder = tmp_path / "models" / "auditor" / "embeddings"
    folder.mkdir(parents=True)
    (folder / "model.onnx").write_bytes(b"x")
    (folder / "model.json").write_text('{"id": "m", "files": ["model.onnx"]}', encoding="utf-8")
    assert aegis.main(["up", "--no-inference", "--no-build"]) == 0
    assert aegis.main(["up", "--no-inference", "--no-build"]) == 0
    ups = [env for args, env in fake_up if args[0] == "up"]
    assert all("embeddings" in env["COMPOSE_PROFILES"].split(",") for env in ups)
    assert ups[0]["AEGIS_QDRANT_KEY"] and ups[0]["AEGIS_QDRANT_KEY"] == ups[1]["AEGIS_QDRANT_KEY"]
    assert aegis.read_env_file(aegis.TOKENS)["AEGIS_QDRANT_KEY"] == ups[0]["AEGIS_QDRANT_KEY"]


def test_down_stops_qdrant_too(fake_up, monkeypatch):
    monkeypatch.setattr(aegis, "stop_tiers", lambda: None)
    assert aegis.main(["down"]) == 0
    down = [args for args, _ in fake_up if "down" in args]
    assert down and "embeddings" in down[0]


# -- the Lean worker ---------------------------------------------------------------------------


def test_the_lean_worker_is_isolated_like_a_sandbox(repo_root):
    import yaml

    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    worker, prepare = compose["services"]["lean-worker"], compose["services"]["lean-prepare"]
    assert worker["profiles"] == ["lean"]  # off unless enabled
    assert worker["networks"] == ["sandbox-lean"] and "ports" not in worker
    assert compose["networks"]["sandbox-lean"]["internal"] is True
    assert worker["read_only"] is True and worker["cap_drop"] == ["ALL"]
    assert worker["volumes"] == ["lean-mathlib:/mathlib:ro"]  # Mathlib, read-only, and nothing else
    assert "sandbox-lean" in compose["services"]["mcp-guard-proxy"]["networks"]
    # The fetcher has a network and the volume, but no tokens and no other network.
    assert prepare["profiles"] == ["lean-prepare"] and prepare["networks"] == ["lean-egress"]
    assert prepare["volumes"] == ["lean-mathlib:/mathlib"]
    assert all(
        "lean-egress" not in s.get("networks", []) for n, s in compose["services"].items() if n != "lean-prepare"
    )
    assert not any("TOKEN" in k or "KEY" in k or "PAT" in k for k in prepare.get("environment", {}))
    # `import Mathlib` peaked at 6.2 GB on Linux, where the mapped files count against the limit.
    assert worker["mem_limit"] == prepare["mem_limit"] == "8g"
    dockerfile = (repo_root / "services" / "sandboxes" / "lean-worker" / "Dockerfile").read_text(encoding="utf-8")
    assert len(re.findall(r"ADD --checksum=sha256:[0-9a-f]{64}", dockerfile)) == 2  # both architectures pinned
    assert "\nUSER 10001\n" in dockerfile


def test_the_guard_waits_for_no_module(repo_root):
    import yaml

    services = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    guard = services["mcp-guard-proxy"]
    assert guard["depends_on"] == ["model-router"]  # Compose refuses a dependency whose profile is off
    servers = yaml.safe_load((repo_root / "config" / "mcp-servers.yaml").read_text(encoding="utf-8"))["servers"]
    assert set(servers) == {"github", "web"}


def test_up_leaves_lean_off_unless_enabled(fake_up):
    assert aegis.main(["up", "--no-inference", "--no-build"]) == 0
    up = next(env for args, env in fake_up if args[0] == "up")
    assert "lean" not in up["COMPOSE_PROFILES"].split(",")
    assert any(args[:4] == ("--profile", "lean", "rm", "--stop") for args, _ in fake_up)  # stopped if running


def test_up_starts_lean_when_enabled(fake_up, monkeypatch):
    monkeypatch.setattr(aegis, "settings", lambda: {"AEGIS_LEAN_ENABLED": "true"})
    assert aegis.main(["up", "--no-inference", "--no-build"]) == 0
    up = next(env for args, env in fake_up if args[0] == "up")
    assert {"lean", "workbench"} <= set(up["COMPOSE_PROFILES"].split(","))


def test_lean_enable_and_disable_write_env(monkeypatch, tmp_path):
    monkeypatch.setattr(aegis, "ROOT", tmp_path)
    (tmp_path / ".env").write_bytes(b"AEGIS_PROFILE=cpu-only\n")
    assert aegis.main(["lean", "enable"]) == 0
    assert aegis.read_env_file(tmp_path / ".env") == {"AEGIS_PROFILE": "cpu-only", "AEGIS_LEAN_ENABLED": "true"}
    assert aegis.main(["lean", "disable"]) == 0
    assert aegis.read_env_file(tmp_path / ".env")["AEGIS_LEAN_ENABLED"] == "false"


def test_lean_mathlib_asks_first_and_fetches_in_the_prepare_container(fake_up, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert aegis.main(["lean", "mathlib"]) == 1
    assert fake_up == []
    assert aegis.main(["lean", "mathlib", "--yes", "--no-build"]) == 0
    assert [args for args, _ in fake_up] == [
        ("--profile", "lean-prepare", "run", "--rm", "--no-deps", "-T", "lean-prepare")
    ]


def test_down_stops_lean_too(fake_up, monkeypatch):
    monkeypatch.setattr(aegis, "stop_tiers", lambda: None)
    assert aegis.main(["down"]) == 0
    down = next(args for args, _ in fake_up if "down" in args)
    assert "lean" in down


# -- a vLLM tier -------------------------------------------------------------------------------


def test_the_vllm_tier_reaches_only_the_router(repo_root):
    import yaml

    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    vllm = compose["services"]["vllm-tier1"]
    assert vllm["profiles"] == ["vllm"]  # off unless aegis.py turns it on
    assert vllm["networks"] == ["tier-vllm"] and "ports" not in vllm
    assert compose["networks"]["tier-vllm"].get("internal") is True
    on = {name for name, spec in compose["services"].items() if "tier-vllm" in spec.get("networks", [])}
    assert on == {"vllm-tier1", "model-router"}
    assert vllm["read_only"] is True and vllm["cap_drop"] == ["ALL"]
    assert vllm["security_opt"] == ["no-new-privileges:true"] and vllm["user"] == "10001:10001"
    env = vllm["environment"]
    assert env["HF_HUB_OFFLINE"] == "1" and env["VLLM_NO_USAGE_STATS"] == "1" and env["DO_NOT_TRACK"] == "1"
    assert vllm["volumes"] == ["${AEGIS_VLLM_MODEL:-./models/none}:/model:ro"]
    assert "--served-model-name=tier1" in vllm["command"]  # the router names the tier as the model


def vllm_profile() -> dict:
    return aegis.load_profile("nvidia-12gb-vllm")


def test_the_vllm_profile_is_valid():
    assert aegis.validate_profile(vllm_profile()) == []
    assert aegis.vllm_tiers(vllm_profile()) == ["tier1"]
    assert aegis.vllm_tiers(aegis.load_profile("nvidia-12gb")) == []


@pytest.mark.parametrize(
    "change, problem",
    [
        (lambda p: p["tiers"]["tier0"].update(backend="vllm", gpu_memory=0.5, max_seqs=2), "only tier 1"),
        (lambda p: p["profile"].update(vendor="amd"), "only on NVIDIA"),
        (lambda p: p["tiers"]["tier1"].pop("gpu_memory"), "gpu_memory"),
        (lambda p: p["tiers"]["tier1"].update(gpu_memory=1.0), "gpu_memory"),
        (lambda p: p["tiers"]["tier1"].pop("max_seqs"), "max_seqs"),
        (lambda p: p["tiers"]["tier1"].update(backend="sglang"), "backend"),
    ],
)
def test_a_vllm_tier_that_cannot_run_is_refused(change, problem):
    profile = vllm_profile()
    change(profile)
    assert any(problem in p for p in aegis.validate_profile(profile))


@pytest.fixture
def vllm_up(fake_up, monkeypatch, tmp_path):
    """`up` with tier 1 on vLLM: tier 0's llama-server faked, the model folder in tmp_path."""
    started = []
    folder = tmp_path / "qwen-st"
    folder.mkdir()
    gguf = tmp_path / "tier0.gguf"
    gguf.write_bytes(b"gguf")
    cfg = {"AEGIS_PROFILE": "nvidia-12gb-vllm", "AEGIS_TIER0_MODEL": str(gguf), "AEGIS_TIER1_MODEL": str(folder)}
    monkeypatch.setattr(aegis, "settings", lambda: cfg)
    monkeypatch.setattr(aegis, "llama_binary", lambda cfg: "llama-server")
    monkeypatch.setattr(aegis, "llama_bind_host", lambda cfg, runtime: "127.0.0.1")
    monkeypatch.setattr(aegis, "port_in_use", lambda host, port: False)
    monkeypatch.setattr(aegis, "start_tier", lambda binary, tier, spec, model, host: started.append(tier) or FakeProc())
    monkeypatch.setattr(aegis, "wait_healthy", lambda *a, **k: True)
    monkeypatch.setattr(aegis, "record_profile", lambda name, left_running: None)
    return started, folder, cfg


class FakeProc:
    pid = 1
    returncode = None

    def poll(self):
        return None


def test_up_starts_tier1_in_the_vllm_container(vllm_up, fake_up):
    started, folder, _ = vllm_up
    (folder / aegis.MODEL_MANIFEST).write_text("{}", encoding="utf-8")
    assert aegis.main(["up", "--no-build"]) == 0
    assert started == ["tier0"]  # llama-server for tier 0 only
    args, env = next((a, e) for a, e in fake_up if a[0] == "up")
    assert "vllm" in env["COMPOSE_PROFILES"].split(",")
    assert env["AEGIS_TIER1_URL"] == "http://vllm-tier1:8000/v1"
    assert env["AEGIS_TIER0_URL"] == "http://host.docker.internal:8080/v1"
    assert env["AEGIS_VLLM_MODEL"] == folder.as_posix()
    assert (env["AEGIS_VLLM_CTX"], env["AEGIS_VLLM_GPU_MEMORY"], env["AEGIS_VLLM_MAX_SEQS"]) == ("32768", "0.8", "4")
    assert args[args.index("--wait-timeout") + 1] == "900"  # vLLM compiles for the GPU on its first start


def test_up_on_vllm_first_stops_the_llama_server_tier1_had(vllm_up, fake_up, monkeypatch, tmp_path):
    # Left running, it holds the GPU: on Linux vLLM then stops out of memory (the 0.6 Linux run's E13).
    started, folder, _ = vllm_up
    (folder / aegis.MODEL_MANIFEST).write_text("{}", encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(aegis, "RUN", run)
    monkeypatch.setattr(aegis, "RUN_PROFILE", run / "profile")
    (run / "tier1.pid").write_text("111", encoding="utf-8")
    alive, killed_at = {111}, []
    monkeypatch.setattr(aegis, "IS_WINDOWS", False)
    monkeypatch.setattr(aegis, "pid_alive", lambda pid: pid in alive)
    monkeypatch.setattr(aegis.os, "kill", lambda pid, sig: killed_at.append(len(fake_up)) or alive.discard(pid))
    assert aegis.main(["up", "--no-build"]) == 0
    assert killed_at and not (run / "tier1.pid").exists()
    assert not any(a[0] == "up" for a, _ in fake_up[: killed_at[0]])  # stopped before the stack starts
    assert started == ["tier0"]


def test_up_refuses_a_vllm_folder_that_was_not_finished(vllm_up, fake_up):
    with pytest.raises(SystemExit):
        aegis.main(["up", "--no-build"])  # no manifest: `models get` didn't finish
    assert not any(a[0] == "up" for a, _ in fake_up)


def test_up_with_no_inference_leaves_the_vllm_container_alone(vllm_up, fake_up):
    assert aegis.main(["up", "--no-inference", "--no-build"]) == 0
    _, env = next((a, e) for a, e in fake_up if a[0] == "up")
    assert "vllm" not in env.get("COMPOSE_PROFILES", "") and "AEGIS_VLLM_MODEL" not in env
    assert env["AEGIS_TIER1_URL"] == "http://vllm-tier1:8000/v1"
    assert not any("vllm-tier1" in a for a, _ in fake_up)  # not stopped either


def test_up_with_a_llama_profile_stops_a_vllm_tier_first(vllm_up, fake_up):
    _, _, cfg = vllm_up
    cfg["AEGIS_PROFILE"] = "nvidia-12gb"
    cfg["AEGIS_TIER1_MODEL"] = cfg["AEGIS_TIER0_MODEL"]
    assert aegis.main(["up", "--no-build"]) == 0
    calls = [a for a, _ in fake_up]
    stop = calls.index(("--profile", "vllm", "rm", "--stop", "--force", "vllm-tier1"))
    assert stop < next(i for i, a in enumerate(calls) if a[0] == "up")


def test_down_stops_the_vllm_tier_too(fake_up, monkeypatch):
    monkeypatch.setattr(aegis, "stop_tiers", lambda: None)
    assert aegis.main(["down"]) == 0
    down = next(a for a, _ in fake_up if "down" in a)
    assert "vllm" in down


# -- doctor ------------------------------------------------------------------------------------


@pytest.mark.parametrize("bind", ["172.17.0.1", "127.0.0.1"])
def test_doctor_checks_the_tier_ports_where_up_binds_them(monkeypatch, capsys, bind):
    # On Linux with Docker Engine the tiers listen on the bridge address, so a port taken there
    # is the one that matters; 0.5's doctor only looked at loopback.
    monkeypatch.setattr(aegis, "settings", lambda: {"AEGIS_PROFILE": "nvidia-12gb"})
    monkeypatch.setattr(aegis, "detect_runtime", lambda cfg: "docker")
    monkeypatch.setattr(aegis, "llama_binary", lambda cfg: "llama-server")
    monkeypatch.setattr(aegis, "sees_no_gpu", lambda binary: False)
    monkeypatch.setattr(aegis, "model_path", lambda cfg, profile, tier: f"{tier}.gguf")
    monkeypatch.setattr(aegis, "model_ready", lambda model, backend: True)
    binds = []
    monkeypatch.setattr(aegis, "llama_bind_host", lambda cfg, runtime: binds.append(runtime) or bind)
    asked = []
    monkeypatch.setattr(aegis, "port_in_use", lambda host, port: asked.append((host, port)) or host == bind)
    aegis.main(["doctor"])
    profile = aegis.load_profile("nvidia-12gb")
    ports = [profile["tiers"][tier]["port"] for tier in aegis.TIERS]
    assert [(h, p) for h, p in asked if p in ports] == [(bind, p) for p in ports]
    assert binds == ["docker"]  # worked out once, not per tier
    out = capsys.readouterr().out
    assert all(
        f"port {p} for {tier} is already in use on {bind}" in out for p, tier in zip(ports, aegis.TIERS, strict=True)
    )
    # The router and the guard publish on loopback whatever the OS, so those are still checked there.
    assert ("127.0.0.1", 4000) in asked and ("127.0.0.1", 4100) in asked


@pytest.fixture
def doctor_12gb(monkeypatch):
    """doctor on the 12 GB profile with everything but RAM and the llama.cpp build faked as fine."""
    monkeypatch.setattr(aegis, "settings", lambda: {"AEGIS_PROFILE": "nvidia-12gb"})
    monkeypatch.setattr(aegis, "detect_runtime", lambda cfg: "docker")
    monkeypatch.setattr(aegis, "llama_binary", lambda cfg: "llama-server")
    monkeypatch.setattr(aegis, "sees_no_gpu", lambda binary: False)
    monkeypatch.setattr(aegis, "model_path", lambda cfg, profile, tier: f"{tier}.gguf")
    monkeypatch.setattr(aegis, "model_ready", lambda model, backend: True)
    monkeypatch.setattr(aegis, "llama_bind_host", lambda cfg, runtime: "127.0.0.1")
    monkeypatch.setattr(aegis, "port_in_use", lambda host, port: False)
    monkeypatch.setattr(aegis, "TOKENS", aegis.ROOT / "no-such-tokens.env")


@pytest.mark.parametrize(
    "ram, build, code, line",
    [
        (31.9, 13333, 0, "[ ok ] RAM: 31.9 GB (nvidia-12gb needs 32)"),
        (15.9, 13333, 1, "[FAIL] RAM: 15.9 GB (nvidia-12gb needs 32); `python aegis.py models suggest`"),
        (31.9, 12361, 1, "[FAIL] llama-server build 12361 (nvidia-12gb needs 13150 or later)"),
        (31.9, None, 0, "[warn] llama-server: couldn't read its build number"),
    ],
)
def test_doctor_checks_the_ram_and_llama_build_qwen4_needs(doctor_12gb, monkeypatch, capsys, ram, build, code, line):
    monkeypatch.setattr(aegis, "system_ram_gb", lambda: ram)
    monkeypatch.setattr(aegis, "llama_build", lambda binary: build)
    assert aegis.main(["doctor"]) == code
    assert line in capsys.readouterr().out


def test_doctor_says_when_env_points_at_another_model_than_the_profile(doctor_12gb, monkeypatch, capsys):
    monkeypatch.setattr(aegis, "system_ram_gb", lambda: 32.0)
    monkeypatch.setattr(aegis, "llama_build", lambda binary: 13333)
    first = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
    models = {"tier0": "models/Qwen3-4B-Q4_K_M.gguf", "tier1": "models/Qwen3.5-9B-Q6_K.gguf"}
    monkeypatch.setattr(aegis, "model_path", lambda cfg, profile, tier: models[tier])
    assert aegis.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "tier1: the profile names Qwen4-35B-A3B UD-IQ4_XS" in out and "tier0: the profile names" not in out
    models["tier1"] = f"models/Qwen4-35B-A3B-UD-IQ4_XS/{first}"
    aegis.main(["doctor"])
    assert "the profile names" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "out, build",
    [
        ("version: 1.1.1-dev (build 13333, commit fdbe49388)\nbuilt with Clang", 13333),
        ("version: 13150 (a1b2c3d)\nbuilt with MSVC", 13150),
        ("something else", None),
    ],
)
def test_llama_build_reads_both_version_formats(monkeypatch, out, build):
    result = subprocess.CompletedProcess([], 0, stdout="", stderr=out)
    monkeypatch.setattr(aegis.subprocess, "run", lambda *a, **k: result)
    assert aegis.llama_build("llama-server") == build


def test_profile_minimums_must_be_positive_numbers():
    profile = aegis.load_profile("nvidia-12gb")
    assert aegis.validate_profile(profile) == []
    profile["profile"]["min_ram_gb"] = "32"
    profile["profile"]["min_llama_build"] = 0
    problems = aegis.validate_profile(profile)
    assert "profile.min_ram_gb must be a positive number" in problems
    assert "profile.min_llama_build must be a positive number" in problems


# -- tier 2: a larger model in tier 1's llama-server --------------------------------------------------


@pytest.fixture
def tier2_up(fake_up, monkeypatch, tmp_path):
    """`up` on the 12 GB profile with the 9B with both tiers' llama-servers faked and a tier 2 model file."""
    started, shared = [], []
    files = {}
    for tier in ("tier0", "tier1", "tier2"):
        files[tier] = tmp_path / f"{tier}.gguf"
        files[tier].write_bytes(b"gguf")
    cfg = {"AEGIS_PROFILE": "nvidia-12gb-9b", **{f"AEGIS_{t.upper()}_MODEL": str(p) for t, p in files.items()}}
    monkeypatch.setattr(aegis, "settings", lambda: cfg)
    monkeypatch.setattr(aegis, "RUN", tmp_path / ".aegis" / "run")
    monkeypatch.setattr(aegis, "llama_binary", lambda cfg: "llama-server")
    monkeypatch.setattr(aegis, "llama_bind_host", lambda cfg, runtime: "127.0.0.1")
    monkeypatch.setattr(aegis, "port_in_use", lambda host, port: False)
    monkeypatch.setattr(aegis, "start_tier", lambda binary, tier, spec, model, host: started.append(tier) or FakeProc())
    monkeypatch.setattr(aegis, "spawn", lambda tier, args: shared.append((tier, args)) or FakeProc())
    monkeypatch.setattr(aegis, "wait_healthy", lambda *a, **k: True)
    monkeypatch.setattr(aegis, "record_profile", lambda name, left_running: None)
    return started, shared, cfg, files


def test_up_runs_tier_2_in_tier_1s_llama_server_and_tells_the_router_and_guard(tier2_up, fake_up, tmp_path):
    started, shared, _, files = tier2_up
    assert aegis.main(["up", "--no-build"]) == 0
    assert started == ["tier0"]
    [(tier, args)] = shared
    assert tier == "tier1" and args[args.index("--models-max") + 1] == "1" and args[args.index("--port") + 1] == "8081"
    presets = aegis.Path(args[args.index("--models-preset") + 1]).read_text(encoding="utf-8")
    tier1, tier2 = presets.split("[tier2]")
    assert f"model = {files['tier1'].as_posix()}" in tier1 and "cache-type-k = q8_0" in tier1
    assert f"model = {files['tier2'].as_posix()}" in tier2 and "n-cpu-moe = 22" in tier2
    assert "jinja = true" in tier2 and "parallel = 1" in tier2 and "metrics = true" in tier2
    _, env = next((a, e) for a, e in fake_up if a[0] == "up")
    assert env["AEGIS_TIER2_URL"] == env["AEGIS_TIER1_URL"] == "http://host.docker.internal:8081/v1"
    assert env["AEGIS_TIER2_ENABLED"] == "true"
    assert env["AEGIS_ROUTER_TOKEN"] == aegis.read_env_file(aegis.TOKENS)["AEGIS_ROUTER_TOKEN"]


def test_without_a_tier_2_model_up_is_as_before(tier2_up, fake_up):
    started, shared, cfg, _ = tier2_up
    cfg["AEGIS_TIER2_MODEL"] = ""
    assert aegis.main(["up", "--no-build"]) == 0
    assert started == ["tier0", "tier1"] and shared == []
    _, env = next((a, e) for a, e in fake_up if a[0] == "up")
    assert "AEGIS_TIER2_URL" not in env and "AEGIS_TIER2_ENABLED" not in env and "AEGIS_ROUTER_TOKEN" not in env


def test_a_missing_tier_2_file_stops_up(tier2_up, fake_up, tmp_path):
    _, _, cfg, _ = tier2_up
    cfg["AEGIS_TIER2_MODEL"] = str(tmp_path / "gone.gguf")
    with pytest.raises(SystemExit):
        aegis.main(["up", "--no-build"])


def test_a_tier_2_needs_tier_1_on_llama_server():
    profile = aegis.load_profile("nvidia-12gb-vllm")
    profile["tiers"]["tier2"] = dict(aegis.load_profile("nvidia-12gb-9b")["tiers"]["tier2"])
    assert any("tier 1 must run on llama-server" in p for p in aegis.validate_profile(profile))
    del profile["tiers"]["tier2"]["ctx"]
    assert any("tiers.tier2.ctx" in p for p in aegis.validate_profile(profile))


def test_a_presets_section_writes_each_option_once():
    spec = {"ctx": 4096, "gpu_layers": 0, "extra_args": ["--jinja", "--reasoning-budget", "-1", "-np", "2"]}
    lines = aegis.preset_lines("tier1", spec, "C:\\models\\m.gguf")
    assert lines == ["[tier1]", "model = C:/models/m.gguf", "c = 4096", "ngl = 0", "metrics = true",
                     "jinja = true", "reasoning-budget = -1", "np = 2", ""]  # fmt: skip


def test_trace_writes_one_line_for_each_event(monkeypatch, tmp_path, capsys):
    asked = []
    lines = [
        {"kind": "run", "data": {"goal_logs_cut": ["g-1"], "module_events_of_other_runs": 2}},
        {"kind": "call", "data": {"decision": "hold"}},
        {"kind": "approval", "data": {}},
    ]
    monkeypatch.setattr(aegis, "_admin", lambda path, **kw: asked.append(kw["body"]) or {"lines": lines})
    monkeypatch.setattr(aegis, "TRACES", tmp_path / "traces")
    events = tmp_path / "events.jsonl"
    events.write_text('{"v": 1}\n\n', encoding="utf-8")
    assert aegis.main(["trace", "g-1", "--events", str(events)]) == 0
    written = (tmp_path / "traces" / "g-1.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in written] == lines
    out = capsys.readouterr().out
    assert "1 approval, 1 hold" in out and "dropped its oldest" in out and "2 module event(s)" in out
    assert aegis.main(["trace", "ses_1", "--out", "-"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 3
    assert asked == [{"goal": "g-1", "events": [{"v": 1}]}, {"chat": "ses_1", "events": []}]
    events.write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit):
        aegis.main(["trace", "g-1", "--events", str(events)])

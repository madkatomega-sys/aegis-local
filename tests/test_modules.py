"""Modules that load and unload while the stack runs (K1): the manifest, the budget, the launcher, the guard."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import io
import itertools
import json
import re
import subprocess
import tomllib
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

import aegis
import aegis_modules
from aegis_guard.app import app
from aegis_guard.goals import GoalServer, GoalStore
from aegis_guard.ledger import Ledger
from aegis_guard.modules import ModuleError, Modules, read_specs
from aegis_guard.policy import Action, Policy, SessionTaint, Trust, fragments

CLIENT = {"Authorization": "Bearer client-token-for-tests-0123456789"}
ADMIN = {"Authorization": "Bearer admin-token-for-tests-0123456789"}
LEAN = tomllib.loads((aegis.MODULES / "lean.toml").read_text(encoding="utf-8"))
MODEL = {"model": "", "ctx": 32768, "gpu_layers": 99, "extra_args": ["--jinja"], "peak_vram_gb": 8.8}


def manifest(name: str = "lean", **model: object) -> dict:
    made = copy.deepcopy(LEAN)
    made["module"]["name"] = name
    if model:
        made["model"] = {"nvidia-12gb": {**MODEL, **model}}
    return made


# -- the manifest ----------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(aegis.MODULES.glob("*.toml")), ids=lambda p: p.stem)
def test_shipped_manifests_are_valid_and_name_real_services(path, repo_root):
    module = aegis_modules.read(path, aegis.list_profiles())
    services = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    for service in module["workers"]["services"]:
        assert services[service]["profiles"] == [module["workers"]["compose_profile"]]
    for service in module["workers"].get("with_embeddings", []):
        assert services[service]["profiles"] == ["embeddings"]
    read = [spec.name for spec, _ in read_specs(path.parent, path.stem)]  # the guard reads it too
    assert read == [tools["namespace"] for tools in module["tools"]]


@pytest.mark.parametrize(
    ("section", "key", "value", "problem"),
    [
        ("module", "format", 2, "format"),
        ("module", "name", "other", "file's name"),
        ("module", "polcy", "x", "isn't a setting"),
        ("workers", "services", [], "empty"),
        ("workers", "vram_gb", -1, "negative"),
        ("workers", "vram_gb", True, "wrong type"),
        ("tools", "namespace", "goal", "namespace"),
        ("tools", "namespace", "a__b", "namespace"),
        ("tools", "url", "https://example.com/mcp", "internal"),
        ("tools", "url", "http://example.com/mcp", "internal"),
        ("tools", "url", "http://localhost:8000/mcp", "internal"),
        ("tools", "url", "http://user@lean-worker:8000/mcp", "internal"),
        ("tools", "trust", "maybe", "trust"),
    ],
)
def test_a_bad_manifest_is_refused(section, key, value, problem):
    bad = manifest()
    (bad["tools"][0] if section == "tools" else bad[section])[key] = value
    assert any(problem in p for p in aegis_modules.validate(bad, "lean", ["nvidia-12gb"]))


def test_a_manifest_names_each_server_once():
    bad = manifest()
    bad["tools"] *= 2
    assert any("same namespace" in p for p in aegis_modules.validate(bad, "lean", ["nvidia-12gb"]))
    bad["tools"] = LEAN["tools"][0]  # [tools] rather than [[tools]]
    assert any("missing [[tools]]" in p for p in aegis_modules.validate(bad, "lean", ["nvidia-12gb"]))


def test_a_model_needs_a_known_profile_and_its_settings():
    bad = manifest(ctx="big")
    bad["model"]["nvidia-13gb"] = MODEL
    problems = aegis_modules.validate(bad, "lean", ["nvidia-12gb"])
    assert any("no such profile" in p for p in problems) and any("ctx has the wrong type" in p for p in problems)


# -- the budget ------------------------------------------------------------------------------


def test_the_budget_counts_the_whole_card():
    profile = aegis.load_profile("nvidia-12gb")  # its own models peak at 11.0 of 12 GB
    assert aegis_modules.budget(profile, []) == (True, "the profile's models 11 GB, of 12 GB on nvidia-12gb")
    assert aegis_modules.budget(profile, [manifest()])[0]
    assert aegis_modules.budget(aegis.load_profile("nvidia-16gb"), [manifest()])[0]  # unmeasured, but it needs none
    heavy = manifest("heavy")
    heavy["workers"]["vram_gb"] = 1.5
    fits, why = aegis_modules.budget(profile, [heavy])
    assert not fits and "12.5 GB, of 12 GB" in why
    # With a module's model in tier 1's place, its peak counts instead of the profile's.
    assert aegis_modules.budget(profile, [heavy, manifest(peak_vram_gb=8.8)])[0]


def test_an_unmeasured_model_is_refused_unless_measuring():
    profile = aegis.load_profile("nvidia-12gb")
    module = manifest(peak_vram_gb=0)
    assert aegis_modules.budget(profile, [module]) == (False, "lean's model: GPU memory not measured on nvidia-12gb")
    assert aegis_modules.budget(profile, [module], measuring=True)[0]


def test_only_one_module_brings_a_model():
    profile = aegis.load_profile("nvidia-12gb")
    fits, why = aegis_modules.budget(profile, [manifest(peak_vram_gb=1), manifest("b", peak_vram_gb=1)])
    assert not fits and "only one" in why


# -- the launcher ----------------------------------------------------------------------------


@pytest.fixture
def stack(monkeypatch, tmp_path):
    """The launcher with Compose, the guard and tier 1 recorded instead of run."""
    folder = tmp_path / "modules"
    folder.mkdir()
    (folder / "lean.toml").write_text((aegis.MODULES / "lean.toml").read_text(encoding="utf-8"), encoding="utf-8")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"x")
    text = (folder / "lean.toml").read_text(encoding="utf-8").replace('"lean"', '"brain"')
    body = "\n".join(f"{k} = {json.dumps(v)}" for k, v in {**MODEL, "model": model.as_posix()}.items())
    (folder / "brain.toml").write_text(f"{text}\n[model.nvidia-12gb]\n{body}\n", encoding="utf-8")
    workbench = (aegis.MODULES / "workbench.toml").read_text(encoding="utf-8")
    (folder / "workbench.toml").write_text(workbench, encoding="utf-8")
    state = {"log": [], "guard": {"workbench"}, "busy": 0, "fail": None}
    log = state["log"]

    def fake_compose(runtime, *args, env, capture=False, **kwargs):
        log.append("workers " + ("up" if "up" in args else "rm"))
        return subprocess.CompletedProcess(args, 1 if state["fail"] == "workers" and "up" in args else 0, "", "")

    def fake_admin(path, method="GET", body=None, timeout=5.0):
        if path == "/admin/modules":
            return {
                "loaded": [{"name": n, "namespaces": [n], "in_flight": 0, "draining": False} for n in state["guard"]]
            }
        name, action = path.split("?")[0].split("/")[3:]
        if state["fail"] == action:
            aegis.die("no")
        if action == "check":
            return {}
        log.append(f"guard {action}")
        (state["guard"].add if action == "load" else state["guard"].discard)(name)
        return {"tools": [f"{name}__x"], "denied": []}

    def fake_swap(binary, spec, path, host, timeout):
        log.append(f"tier1 {'module' if Path(path) == model else 'own'}")
        return 1.0

    own = tmp_path / "own.gguf"
    own.write_bytes(b"x")
    for name, value in {
        "MODULES": folder,
        "MODULES_LOADED": tmp_path / "modules.json",
        "compose": fake_compose,
        "_admin": fake_admin,
        "swap_tier1": fake_swap,
        "tier1_busy": lambda host, port: state["busy"],
        "settings": lambda: {"AEGIS_TIER1_MODEL": str(own), "AEGIS_LLAMA_HOST": "127.0.0.1"},
        "detect_runtime": lambda cfg: "docker",
        "admin_api_problem": lambda token: state.get("old"),
        "running_profile": lambda: "nvidia-12gb",
        "llama_binary": lambda cfg: str(own),
    }.items():
        monkeypatch.setattr(aegis, name, value)
    return state


def test_load_and_unload_go_in_opposite_order(stack):
    assert aegis.main(["module", "load", "brain"]) == 0
    assert stack["log"] == ["workers up", "tier1 module", "guard load"]
    assert aegis.wanted_modules({}) == ["brain", "workbench"]
    stack["log"].clear()
    assert aegis.main(["module", "unload", "brain"]) == 0
    assert stack["log"] == ["guard unload", "tier1 own", "workers rm"]
    assert aegis.wanted_modules({}) == ["workbench"]


def test_a_guard_with_another_admin_api_is_left_alone(stack, capsys):
    stack["old"] = "the running guard speaks admin API 0"
    for command in (["module", "load", "lean"], ["module", "unload", "workbench"]):
        with pytest.raises(SystemExit):
            aegis.main(command)
    assert stack["log"] == [] and "admin API 0" in capsys.readouterr().err


def test_a_module_without_a_model_leaves_tier_1_alone(stack):
    stack["busy"] = 1
    assert aegis.main(["module", "load", "lean"]) == 0
    assert stack["log"] == ["workers up", "guard load"]


@pytest.mark.parametrize(
    ("fail", "log"),
    [
        ("check", []),
        ("workers", ["workers up", "workers rm"]),
        ("load", ["workers up", "tier1 module", "tier1 own", "workers rm"]),
    ],
)
def test_a_failed_load_is_undone(stack, fail, log):
    stack["fail"] = fail
    with pytest.raises(SystemExit):
        aegis.main(["module", "load", "brain"])
    assert stack["log"] == log
    assert not aegis.MODULES_LOADED.exists()


def test_a_busy_tier_1_is_not_swapped(stack):
    stack["busy"] = 1
    with pytest.raises(SystemExit):
        aegis.main(["module", "load", "brain", "--wait", "0"])
    assert stack["log"] == ["workers up", "workers rm"]


def test_an_unload_that_stopped_at_the_swap_can_be_finished(stack):
    aegis.main(["module", "load", "brain"])
    stack["busy"] = 1
    with pytest.raises(SystemExit):
        aegis.main(["module", "unload", "brain", "--wait", "0"])
    assert "brain" in aegis.wanted_modules({})
    stack["busy"] = 0
    assert aegis.main(["module", "unload", "brain"]) == 0
    assert stack["log"].count("guard unload") == 1 and stack["log"][-1] == "workers rm"


def test_a_load_over_the_budget_starts_nothing(stack, capsys):
    path = aegis.MODULES / "brain.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("8.8", "12.4"), encoding="utf-8")
    with pytest.raises(SystemExit):
        aegis.main(["module", "load", "brain"])
    out = capsys.readouterr()
    assert "12.4 GB, of 12 GB" in out.out + out.err
    assert stack["log"] == []


def test_a_broken_manifest_does_not_stop_down(stack, monkeypatch, capsys):
    (aegis.MODULES / "workbench.toml").write_text("[module]\n", encoding="utf-8")
    ran = []
    monkeypatch.setattr(aegis, "compose", lambda runtime, *args, **kw: ran.append(args))
    monkeypatch.setattr(aegis, "stop_tiers", lambda: None)
    assert aegis.main(["down"]) == 0
    assert "workbench is left out" in capsys.readouterr().out
    assert "workbench" in ran[0] and ran[0][-1] == "down"  # its workers are stopped all the same


def test_up_wants_the_workbench_until_it_is_unloaded(stack):
    """K3: the defaults, what was changed by hand, and `lean enable` from .env."""
    on = {"AEGIS_LEAN_ENABLED": "true"}
    assert aegis.wanted_modules({}) == ["workbench"] and aegis.wanted_modules(on) == ["lean", "workbench"]
    assert aegis.main(["module", "unload", "workbench"]) == 0
    assert stack["log"] == ["guard unload", "workers rm"] and aegis.wanted_modules(on) == ["lean"]
    assert aegis.main(["module", "load", "lean"]) == 0
    assert aegis.main(["module", "load", "workbench"]) == 0
    assert aegis.module_changes() == ({"lean"}, set())  # back to the default leaves nothing to remember
    # What .env turned on, it can turn off again.
    aegis.remember_module(on, "lean", on=True)
    assert aegis.wanted_modules(on) == ["lean", "workbench"] and aegis.wanted_modules({}) == ["workbench"]


def test_the_auditors_vector_store_goes_with_the_workbench(stack, monkeypatch):
    ran = []
    monkeypatch.setattr(aegis, "embeddings_installed", lambda: True)
    monkeypatch.setattr(aegis, "ensure_secret", lambda name: "key")

    def compose(runtime, *args, env, **kw):
        ran.append((args, env["AEGIS_QDRANT_KEY"]))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(aegis, "compose", compose)
    assert aegis.main(["module", "unload", "workbench"]) == 0
    assert aegis.main(["module", "load", "workbench"]) == 0
    for args, key in ran:
        assert args[-1] == "qdrant" and "embeddings" in args and key == "key"


def test_up_puts_the_guard_in_step_and_says_when_it_cannot(monkeypatch, capsys):
    asked, refuse = [], []

    def http_json(url, *, method="GET", token=None, timeout=5.0, body=None):
        if method == "GET":
            return {"loaded": [{"name": "lean"}, {"name": "kept"}], "contracts": {"admin": 1}}
        asked.append(url.partition("/admin/modules/")[2])
        if refuse:
            raise aegis.urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"error": "too loose"}'))
        return {}

    monkeypatch.setattr(aegis, "http_json", http_json)
    monkeypatch.setattr(aegis, "settings", lambda: {"AEGIS_ADMIN_TOKEN": "t"})
    modules = [manifest("kept"), manifest("workbench")]
    assert aegis.sync_modules(modules)
    assert asked == ["lean/unload?wait=0", "workbench/load"]  # `kept` keeps its waiting approvals
    refuse.append(True)
    assert not aegis.sync_modules(modules)
    assert "workbench: could not load it: too loose" in capsys.readouterr().out


def test_tier1_busy_reads_the_metrics(monkeypatch):
    class Page:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read(self):
            return b"# HELP x\nllamacpp:requests_processing 1\nllamacpp:requests_deferred 2\n"

    monkeypatch.setattr(aegis.urllib.request, "urlopen", lambda url, timeout: Page())
    assert aegis.tier1_busy("127.0.0.1", 8081) == 3
    monkeypatch.setattr(Page, "read", lambda self: b"")
    with pytest.raises(SystemExit):  # not knowing isn't the same as idle
        aegis.tier1_busy("127.0.0.1", 8081)


# -- the guard -------------------------------------------------------------------------------


def server(request: httpx.Request) -> httpx.Response:
    message = json.loads(request.content)
    if "id" not in message:
        return httpx.Response(202)
    if request.url.host == "down-worker":
        return httpx.Response(503)
    tools = [{"name": "check_lean_file", "inputSchema": {"type": "object"}}]
    result = {"tools/list": {"tools": tools}, "tools/call": {"content": [{"type": "text", "text": "fine"}]}}
    return httpx.Response(
        200, json={"jsonrpc": "2.0", "id": message["id"], "result": result.get(message["method"], {})}
    )


@pytest.fixture
def start(tmp_path, repo_root, monkeypatch):
    """Start the guard on tmp_path's data; twice in a row is a restart."""
    folder = tmp_path / "modules"
    folder.mkdir()
    text = (repo_root / "config" / "modules" / "lean.toml").read_text(encoding="utf-8")
    (folder / "lean.toml").write_text(text, encoding="utf-8")
    down = text.replace('name = "lean"', 'name = "down"').replace('namespace = "lean"', 'namespace = "down"')
    down = down.replace("lean__*", "down__*")
    (folder / "down.toml").write_text(down.replace("lean-worker:", "down-worker:"), encoding="utf-8")
    (tmp_path / "servers.yaml").write_text("servers: {}\n", encoding="utf-8")
    for key, value in {
        "AEGIS_POLICY": repo_root / "config" / "policy.yaml",
        "AEGIS_SERVERS": tmp_path / "servers.yaml",
        "AEGIS_LEDGER": tmp_path / "ledger.sqlite",
        "AEGIS_CHATS": tmp_path / "chats.sqlite",
        "AEGIS_GOALS": tmp_path / "goals.sqlite",
        "AEGIS_MODULES": folder,
        "AEGIS_MODULES_LOADED": tmp_path / "loaded.json",
        "AEGIS_CLIENT_TOKEN": CLIENT["Authorization"][7:],
        "AEGIS_ADMIN_TOKEN": ADMIN["Authorization"][7:],
    }.items():
        monkeypatch.setenv(key, str(value))
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(server)))
    return lambda: TestClient(app)


def rpc(client, method, params, session=None):
    headers = CLIENT | ({"Mcp-Session-Id": session} if session else {})
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp", json=body, headers=headers)


def lean_tools(client, session):
    tools = rpc(client, "tools/list", {}, session).json()["result"]["tools"]
    return [t["name"] for t in tools if t["name"].startswith("lean__")]


def use_lean(client, session):
    call = {"name": "lean__check_lean_file", "arguments": {"source": "x"}}
    return rpc(client, "tools/call", call, session).json()["result"]


def test_the_guard_loads_and_unloads_a_module_while_it_runs(start):
    with start() as client:
        session = rpc(client, "initialize", {}).headers["mcp-session-id"]
        assert lean_tools(client, session) == []
        assert use_lean(client, session)["isError"]
        loaded = client.post("/admin/modules/lean/load", headers=ADMIN)
        assert loaded.json()["tools"] == ["lean__check_lean_file"]
        assert lean_tools(client, session) == ["lean__check_lean_file"]
        assert not use_lean(client, session).get("isError")
        assert client.post("/admin/modules/lean/unload", headers=ADMIN).status_code == 200
        assert lean_tools(client, session) == []
        assert "Unknown tool" in use_lean(client, session)["content"][0]["text"]


def test_tools_without_a_policy_rule_are_named_as_denied(start, tmp_path):
    path = tmp_path / "modules" / "lean.toml"
    text = path.read_text(encoding="utf-8").split("[[policy]]")[0]
    path.write_text(text.replace('namespace = "lean"', 'namespace = "new"'), encoding="utf-8")
    with start() as client:
        loaded = client.post("/admin/modules/lean/load", headers=ADMIN).json()
        assert loaded["tools"] == [] and loaded["denied"] == ["new__check_lean_file"]


def test_a_loaded_module_survives_a_restart_and_an_unloaded_one_does_not_return(start):
    with start() as client:
        assert client.post("/admin/modules/lean/load", headers=ADMIN).status_code == 200
    with start() as client:
        assert [m["name"] for m in client.get("/admin/modules", headers=ADMIN).json()["loaded"]] == ["lean"]
        client.post("/admin/modules/lean/unload", headers=ADMIN)
    with start() as client:
        assert client.get("/admin/modules", headers=ADMIN).json() == {"loaded": []}


def test_only_the_admin_token_changes_modules(start):
    with start() as client:
        for headers in ({}, CLIENT):
            assert client.get("/admin/modules", headers=headers).status_code == 401
            assert client.post("/admin/modules/lean/load", headers=headers).status_code == 401
        assert client.get("/status", headers=CLIENT).json()["upstreams"] == ["goal"]


def test_what_the_guard_refuses_to_load(start, tmp_path):
    with start() as client:
        assert client.post("/admin/modules/nothere/load", headers=ADMIN).status_code == 404
        assert client.post("/admin/modules/Bad.name/load", headers=ADMIN).status_code == 400
        assert client.post("/admin/modules/down/load", headers=ADMIN).status_code == 502
        assert client.post("/admin/modules/lean/unload", headers=ADMIN).status_code == 404
        assert client.get("/admin/modules", headers=ADMIN).json() == {"loaded": []}
    configured = {"servers": {"lean": {"url": "http://lean-worker:8000/mcp", "trust": "trusted", "enabled": True}}}
    (tmp_path / "servers.yaml").write_text(yaml.safe_dump(configured), encoding="utf-8")
    with start() as client:
        assert client.post("/admin/modules/lean/load", headers=ADMIN).status_code == 409


@pytest.mark.parametrize("url", ["https://example.com/mcp", "http://example.com/mcp", "http://a@lean-worker/mcp"])
def test_the_guard_checks_the_address_itself(tmp_path, url):
    text = (aegis.MODULES / "lean.toml").read_text(encoding="utf-8")
    (tmp_path / "lean.toml").write_text(text.replace("http://lean-worker:8000/mcp", url), encoding="utf-8")
    with pytest.raises(ModuleError, match="internal"):
        read_specs(tmp_path, "lean")


def test_unload_waits_for_running_calls_and_takes_no_new_ones(tmp_path):
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as http:
            modules = Modules({}, aegis.MODULES, tmp_path / "loaded.json", Policy.from_dict({}))
            await modules.load("lean", http)
            with modules.calling("lean"):
                with pytest.raises(ModuleError, match="still has 1 call"):
                    await modules.unload("lean", 0)
                assert "lean" in modules.upstreams and not modules.draining  # kept, and usable again
                waiting = asyncio.create_task(modules.unload("lean", 5))
                await asyncio.sleep(0.01)
                assert modules.draining == {"lean"} and not waiting.done()
                with pytest.raises(Exception, match="being unloaded"), modules.calling("lean"):
                    pass
            await waiting
            assert modules.upstreams == {} and modules.loaded == {}

    asyncio.run(run())


# -- policy fragments (K2) -------------------------------------------------------------------


KERNEL = Policy.from_dict(
    {
        "tools": [
            {"match": "*__wipe", "deny": True},
            {"match": "kept__change", "mutating": True},
            {"match": "kept__read", "private": True, "max_per_turn": 3},
            {"match": "kept__send", "outbound": True},
            {"match": "kept__quick", "mutating": True, "approval": "never"},
        ]
    }
)


def merged(*rules: dict, namespace: str = "kept", trust: Trust = Trust.TRUSTED) -> Policy:
    return KERNEL.with_fragment(namespace, fragments(list(rules), {namespace: trust})[namespace])


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        ({"match": "code__*"}, "own tools"),
        ({"match": "*"}, "own tools"),
        ({"match": "ne*__x"}, "own tools"),
        ({"match": "new*"}, "own tools"),
        ({}, "own tools"),
        ({"match": "new__x", "trust": "trusted"}, "isn't a rule's setting"),
        ({"match": "new__x", "quarantine": False}, "isn't a rule's setting"),
        ({"match": "new__x", "mutating": "false"}, "true or false"),
        ({"match": "new__x", "mutating": True, "outbound": True}, "either"),
        ({"match": "new__x", "mutating": True, "approval": "maybe"}, "maybe"),
        ({"match": "new__x", "mutating": True, "approval": "never"}, "turn off taint"),
        ({"match": "new__x", "mutating": True, "approval": "when_carrying"}, "turn off taint"),
        ({"match": "new__x", "outbound": True, "approval": "never"}, "turn off taint"),
    ],
)
def test_a_fragment_is_checked_on_its_own(rule, problem):
    with pytest.raises(ValueError, match=problem):
        fragments([rule], {"new": Trust.UNTRUSTED})


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        ({"match": "kept__change"}, "would allow"),
        ({"match": "kept__*", "mutating": True, "approval": "never"}, "would allow"),
        ({"match": "kept__change", "mutating": True, "approval": "when_carrying"}, "would allow"),
        ({"match": "kept__change", "mutating": True, "progress": True}, "sets progress"),
        ({"match": "kept__quick"}, "leaves out mutating"),
        ({"match": "kept__read", "max_per_turn": 3}, "leaves out private|would allow"),
        ({"match": "kept__read", "private": True}, "more calls per turn"),
        ({"match": "kept__read", "private": True, "max_per_turn": 4}, "more calls per turn"),
        ({"match": "kept__send", "outbound": True, "approval": "when_exposed"}, "would allow"),
        ({"match": "kept__wipe", "mutating": True}, "would"),
        ({"match": "kept__other"}, "none allows"),
    ],
)
def test_a_rule_looser_than_the_kernels_is_found(rule, why):
    policy = merged(rule)
    tools = ["change", "read", "send", "wipe", "quick", "other"]
    found = [policy.loosened(f"kept__{tool}") or "" for tool in tools]
    assert any(re.search(why, reason) for reason in found), found


@pytest.mark.parametrize(
    "rule",
    [
        {"match": "kept__change", "mutating": True},
        {"match": "kept__change", "mutating": True, "approval": "always"},
        {"match": "kept__quick", "mutating": True, "approval": "never"},
        {"match": "kept__read", "private": True, "max_per_turn": 2},
        {"match": "kept__*", "deny": True},
        {"match": "kept__send", "outbound": True, "approval": "always"},
    ],
)
def test_a_rule_as_strict_as_the_kernels_or_stricter_is_fine(rule):
    policy = merged(rule)
    assert not [t for t in ("change", "read", "send", "wipe", "quick", "other") if policy.loosened(f"kept__{t}")]


def test_a_module_cannot_go_below_the_default_approvals_for_its_own_new_tools():
    for rule in (
        {"match": "new__x", "mutating": True, "approval": "never"},
        {"match": "new__x", "outbound": True, "approval": "when_exposed"},
    ):
        policy = merged(rule, namespace="new")
        assert "the default approval" in policy.loosened("new__x")
        exposed = SessionTaint(tainted=True, private=True)
        private = SessionTaint(private=True, tainted="mutating" in rule)
        assert policy.decide("new__x", exposed).action is Action.HOLD  # and not at run time either
        assert policy.decide("new__x", private).action is Action.HOLD


def test_the_stricter_decision_holds_whatever_the_rules_say():
    """Every pair of rules in every state: the merge is never looser than the kernel alone, even for a tool
    that appeared after the load, when nothing compared the two."""
    kinds = [{}, {"private": True}, {"deny": True}]
    kinds += [{"mutating": True, "approval": a} for a in ("always", "when_tainted", "when_carrying", "never")]
    kinds += [{"outbound": True, "approval": a} for a in ("always", "when_private", "when_exposed", "never")]
    order = [Action.ALLOW, Action.HOLD, Action.DENY]
    for own in kinds:
        kernel = Policy.from_dict({"tools": [{"match": "m__x", **own}]})
        for theirs in kinds:
            both = kernel.with_fragment("m", fragments([{"match": "m__*", **theirs}], {"m": Trust.TRUSTED})["m"])
            for tainted, private, isolated in itertools.product((False, True), repeat=3):
                state = SessionTaint(tainted=tainted, private=private, isolated=isolated)
                alone, now = kernel.decide("m__x", state).action, both.decide("m__x", state).action
                assert order.index(now) >= order.index(alone), (own, theirs, state)
            assert both.decide("m__unlisted", SessionTaint()).action is Action.DENY


def test_marks_and_caps_merge_at_their_stricter():
    rule = merged({"match": "kept__read", "isolates": True, "max_per_turn": 2, "progress": True}).rule_for("kept__read")
    assert rule.private and rule.isolates and not rule.progress
    assert (rule.match, rule.max_per_turn) == ("kept__read", 2)


def test_a_fragment_touches_no_other_namespace():
    policy = merged({"match": "new__*"}, namespace="new")
    for tool in ("kept__change", "kept__other", "other__x"):
        assert policy.rule_for(tool) == KERNEL.rule_for(tool)
    assert policy.without_fragment("new") == KERNEL


def write_module(tmp_path, *, rule: str, namespace: str = "lean", trust: str = "trusted") -> None:
    text = (aegis.MODULES / "lean.toml").read_text(encoding="utf-8").split("[[policy]]")[0]
    text = text.replace('namespace = "lean"', f'namespace = "{namespace}"').replace('"trusted"', f'"{trust}"')
    (tmp_path / "modules" / "lean.toml").write_text(f"{text}\n[[policy]]\n{rule}\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"rule": 'match = "code__*"'}, "own tools"),
        ({"rule": 'match = "math__*"\nprogress = true', "namespace": "math"}, "looser than the kernel's"),
        ({"rule": 'match = "new__*"\nmutating = true\napproval = "never"', "namespace": "new"}, "default approval"),
        (
            {"rule": 'match = "new__*"\nmutating = true\napproval = "never"', "namespace": "new", "trust": "untrusted"},
            "turn off taint",
        ),
    ],
)
def test_the_guard_refuses_a_loosening_module_and_keeps_its_policy(start, tmp_path, change, problem):
    with start() as client:
        before = client.get("/admin/policy", headers=ADMIN).json()
        write_module(tmp_path, **change)
        refused = client.post("/admin/modules/lean/load", headers=ADMIN)
        assert refused.status_code == 400 and problem in refused.json()["error"]
        assert client.get("/admin/policy", headers=ADMIN).json() == before
        assert client.get("/admin/modules", headers=ADMIN).json() == {"loaded": []}


def test_a_module_cannot_call_a_server_trusted_that_the_configuration_does_not(start, tmp_path):
    entry = {"url": "http://lean-worker:8000/mcp", "trust": "untrusted", "enabled": False}
    (tmp_path / "servers.yaml").write_text(yaml.safe_dump({"servers": {"lean": entry}}), encoding="utf-8")
    with start() as client:
        refused = client.post("/admin/modules/lean/check", headers=ADMIN)
        assert refused.status_code == 400 and "untrusted" in refused.json()["error"]


def test_a_modules_rules_come_and_go_with_it(start, tmp_path):
    write_module(tmp_path, rule='match = "new__*"\nmutating = true\napproval = "always"', namespace="new")

    def rules(client):
        return [r for r in client.get("/admin/policy", headers=ADMIN).json()["rules"] if r["from"] == "new"]

    def ask(client, session):
        call = {"name": "new__check_lean_file", "arguments": {}}
        return rpc(client, "tools/call", call, session).json()["result"]["content"][0]["text"]

    with start() as client:
        assert client.post("/admin/modules/lean/check", headers=ADMIN).json()["rules"] == 1
        assert rules(client) == []  # a check changes nothing
        assert client.post("/admin/modules/lean/load", headers=ADMIN).json()["denied"] == []
        assert rules(client) == [{"from": "new", "match": "new__*", "mutating": True, "approval": "always"}]
        told = client.get("/admin/policy?tool=new__check_lean_file", headers=ADMIN).json()
        assert told["kernel"] is None and {d["action"] for d in told["decisions"]} == {"hold"}
        session = rpc(client, "initialize", {}).headers["mcp-session-id"]
        assert "Held for approval" in ask(client, session)
        assert len(client.get("/admin/approvals", headers=ADMIN).json()["pending"]) == 1
    with start() as client:
        assert len(rules(client)) == 1  # back after a restart, with its rules
        session = rpc(client, "initialize", {}).headers["mcp-session-id"]
        assert "Held for approval" in ask(client, session)
        client.post("/admin/modules/lean/unload", headers=ADMIN)
        assert rules(client) == []
        assert client.get("/admin/approvals", headers=ADMIN).json()["pending"] == []  # its approvals go with it
        assert client.get("/admin/policy", headers=CLIENT).status_code == 401


def test_the_workbench_loads_and_unloads_as_one(start, tmp_path):
    """K3: three servers behind one module, with their rules in config/policy.yaml."""
    text = (aegis.MODULES / "workbench.toml").read_text(encoding="utf-8")
    path = tmp_path / "modules" / "workbench.toml"
    path.write_text(text.replace("http://writing-auditor:", "http://down-worker:"), encoding="utf-8")

    def offered(client):
        session = rpc(client, "initialize", {}).headers["mcp-session-id"]
        return {
            tool["name"].partition("__")[0] for tool in rpc(client, "tools/list", {}, session).json()["result"]["tools"]
        }

    with start() as client:
        refused = client.post("/admin/modules/workbench/load", headers=ADMIN)
        assert refused.status_code == 502 and offered(client) == {"goal"}  # one server down, so none is offered
        path.write_text(text, encoding="utf-8")
        assert client.post("/admin/modules/workbench/load", headers=ADMIN).json()["denied"] == []
        assert offered(client) == {"goal", "code", "math", "writing"}
        (report,) = client.get("/admin/modules", headers=ADMIN).json()["loaded"]
        assert report["namespaces"] == ["code", "math", "writing"]
        # Another module can't take one of its namespaces.
        write_module(tmp_path, rule='match = "math__*"', namespace="math")
        taken = client.post("/admin/modules/lean/load", headers=ADMIN)
        assert taken.status_code == 409 and "the module workbench" in taken.json()["error"]
    with start() as client:  # a restart brings all three back
        assert offered(client) == {"goal", "code", "math", "writing"}
        assert client.post("/admin/modules/workbench/unload", headers=ADMIN).status_code == 200
        assert offered(client) == {"goal"}


def test_a_tool_hidden_on_purpose_is_not_reported_as_uncovered(start, tmp_path):
    write_module(tmp_path, rule='match = "lean__*"\ndeny = true')
    with start() as client:
        loaded = client.post("/admin/modules/lean/load", headers=ADMIN).json()
        assert loaded["tools"] == [] and loaded["denied"] == []


def test_an_untrusted_workspace_taints_the_chat(start, tmp_path):
    """The setting for a repository you didn't write is in the manifest now."""
    text = (aegis.MODULES / "workbench.toml").read_text(encoding="utf-8")
    head, code, rest = text.partition('url = "http://code-worker:8000/mcp"')
    text = head + code + rest.replace('trust = "trusted"', 'trust = "untrusted"', 1)
    (tmp_path / "modules" / "workbench.toml").write_text(text, encoding="utf-8")
    trust = {spec.name: spec.trust for spec, _ in read_specs(tmp_path / "modules", "workbench")}
    assert trust == {"code": Trust.UNTRUSTED, "math": Trust.TRUSTED, "writing": Trust.TRUSTED}
    with start() as client:
        assert client.post("/admin/modules/workbench/load", headers=ADMIN).status_code == 200
        session = rpc(client, "initialize", {}).headers["mcp-session-id"]
        rpc(client, "tools/call", {"name": "code__read_file", "arguments": {"path": "a"}}, session)
        (chat,) = client.get("/status", headers=ADMIN).json()["sessions"].values()
        assert chat["tainted"] is True


def test_an_unload_waits_for_a_goals_check(tmp_path):
    """A goal's check calls the workers itself, so the unload has to count those calls too."""
    used = []

    @contextlib.contextmanager
    def calling(namespace):
        used.append(namespace)
        yield

    class Code:
        async def call_tool(self, name, arguments):
            assert used == ["code"]
            return {"content": [{"type": "text", "text": "ok"}]}

    server = GoalServer(None, GoalStore(":memory:"), {"code": Code()}, calling=calling)
    assert asyncio.run(server._run({"kind": "run_check", "check": "pytest"}))[0]


def test_expiring_a_namespace_leaves_the_others(tmp_path):
    ledger = Ledger(str(tmp_path / "ledger.sqlite"))
    for tool in ("lean__x", "leanx__y", "code__z"):
        ledger.request_approval(session="s", tool=tool, digest=tool, arguments={}, reason="r", taint_sources=[])
    assert ledger.expire(note="gone", tools="lean__") == 1
    assert sorted(p.tool for p in ledger.pending()) == ["code__z", "leanx__y"]
    ledger.close()


def test_policy_show_prints_the_merged_rules_and_one_tools(monkeypatch, capsys):
    policy = merged({"match": "kept__change", "mutating": True, "approval": "always"})
    everything = {"default_for_mutating": "when_tainted", "rules": policy.shown()}
    monkeypatch.setattr(aegis, "_admin", lambda path: policy.explain(path.split("=")[1]) if "=" in path else everything)
    assert aegis.main(["policy", "show"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^kernel +kept__change +mutating$", out, re.M)
    assert re.search(r"^kept +kept__change +mutating, approval: always$", out, re.M)
    assert aegis.main(["policy", "show", "kept__change"]) == 0
    out = capsys.readouterr().out
    assert "decision: hold, whatever the chat has read" in out
    assert aegis.main(["policy", "show", "kept__read"]) == 0
    out = capsys.readouterr().out
    assert "allow  when the chat is clean" in out and "hold   when the chat has used the web" in out

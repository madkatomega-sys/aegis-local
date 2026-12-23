"""The kernel's contracts and the conformance suite (K6).

The first tests hold each version to what it promised. If one fails because a contract changed for those who
use it, raise its version in aegis_guard/contracts.py. If something was only added, add it here."""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import tomllib
import urllib.error

import httpx
import pytest

import aegis
import aegis_modules
from aegis_guard import chat, conformance, contracts
from aegis_guard.app import app

TOKEN = "a-fixed-token-for-the-contract-0123"
EVENT = {"v": 1, "ts": 1789000000.5, "source": "lean", "kind": "stall", "tree": "ses_1", "turn": None, "data": {}}

# -- what each version promised --------------------------------------------------------------


def test_admin_api_1_has_these_paths():
    paths = {
        (method, route.path)
        for route in app.routes
        if route.path.startswith("/admin/")
        for method in route.methods
        if method != "HEAD"
    }
    assert contracts.ADMIN == aegis_modules.ADMIN_API == 1
    assert paths == {
        ("GET", "/admin/version"),
        ("GET", "/admin/approvals"),
        ("POST", "/admin/approvals/{approval_id}/{verdict}"),
        ("POST", "/admin/sessions/{session_id}/reset"),
        ("GET", "/admin/modules"),
        ("POST", "/admin/modules/{name}/{action}"),
        ("GET", "/admin/policy"),
        ("POST", "/admin/trace"),
        ("GET", "/admin/goals"),
        ("POST", "/admin/goals"),
        ("GET", "/admin/goals/{goal_id}"),
        ("POST", "/admin/goals/{goal_id}/extend"),
    }


def test_chat_tag_2_reads_tags_signed_before(repo_root):
    """The signatures are written out, so a change to what is signed can't pass by changing both sides."""
    assert contracts.CHAT_TAG == 2
    for tag, chat_id, role in (
        ("v2.kid.top.top.reviewer.msg_1.TREE", "kid", "reviewer"),
        ("top.msg_1.TURN", "top", None),
        ("top.PLAIN", "top", None),
    ):
        for name, mac in MACS.items():
            tag = tag.replace(name, mac)
        params, read, problem = chat.split({"arguments": {"_aegis_chat": tag, "x": 1}}, TOKEN)
        assert problem is None and (read.chat, read.role) == (chat_id, role)
        assert params == {"arguments": {"x": 1}}
    plugin = (repo_root / ".opencode" / "plugins" / "aegis-chat.ts").read_text(encoding="utf-8")
    assert "aegis-chat2:" in plugin and "`v2." in plugin


MACS = {
    "TREE": "9c56a99c3d5e28fb3f0b36e0cd0e90d822e2124795125f81bc766c14224ce77b",
    "TURN": "96d5b996871afa36e993f31ee03cea1f514be1ead105622b03fbc03c20ecaffb",
    "PLAIN": "f23f424cfdbe8c8cc9cb7462976fb450566e5f2ac99ac6453a38f079862244a8",
}


def test_manifest_format_1_has_these_settings():
    assert contracts.MANIFEST == aegis_modules.FORMAT == 1
    assert {name: set(keys) for name, keys in aegis_modules.KEYS.items()} == {
        "module": {"format", "name", "description"},
        "workers": {"compose_profile", "services", "with_embeddings", "vram_gb"},
    }
    assert set(aegis_modules.TOOL_KEYS) == {"namespace", "url", "trust", "extractor", "origins"}
    assert set(aegis_modules.MODEL_KEYS) == {"model", "ctx", "gpu_layers", "extra_args", "peak_vram_gb"}


def test_event_format_1():
    assert contracts.EVENTS == 1
    assert set(contracts.KINDS) == {"progress", "stall", "limit", "surprise", "result"}
    assert contracts.event_problems(EVENT, "lean") == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"v": 2}, "v must be 1"),
        ({"v": True}, "v must be 1"),
        ({"ts": "now"}, "ts must be"),
        ({"ts": float("nan")}, "ts must be"),
        ({"source": "other"}, "source must be lean"),
        ({"kind": "tick"}, "kind must be"),
        ({"kind": []}, "kind must be"),
        ({"tree": "a b"}, "tree must be"),
        ({"data": "text"}, "data must be"),
        ({"note": "x"}, "note isn't a field"),
    ],
)
def test_a_bad_event_is_named(change, problem):
    assert problem in "; ".join(contracts.event_problems({**EVENT, **change}, "lean"))


def test_an_event_has_every_field():
    assert contracts.event_problems({k: v for k, v in EVENT.items() if k != "turn"}) == ["missing turn"]
    assert contracts.event_problems([]) == ["not a JSON object"]


# -- the containers --------------------------------------------------------------------------

LEAN = tomllib.loads((aegis.MODULES / "lean.toml").read_text(encoding="utf-8"))
SERVICE = {
    "profiles": ["lean"],
    "read_only": True,
    "cap_drop": ["ALL"],
    "security_opt": ["no-new-privileges:true"],
    "mem_limit": "1",
    "pids_limit": 9,
    "healthcheck": {"test": ["CMD", "true"]},
    "networks": {"sandbox-lean": None},
}


def config(**change: object) -> dict:
    guard = {"networks": {"control": None, "sandbox-lean": None}}
    services = {"lean-worker": {**copy.deepcopy(SERVICE), **change}, "mcp-guard-proxy": guard}
    services["other"] = {"networks": {"shared": None}}
    networks = {"sandbox-lean": {"internal": True}, "shared": {"internal": True}, "control": {}}
    return {"services": services, "networks": networks}


def test_a_confined_container_has_no_problems():
    assert aegis_modules.container_problems(LEAN, config()) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"profiles": []}, "profiles must be"),
        ({"read_only": False}, "must be read_only"),
        ({"cap_drop": []}, "drop ALL"),
        ({"cap_add": ["NET_ADMIN"]}, "drop ALL"),
        ({"security_opt": []}, "no-new-privileges"),
        ({"privileged": True}, "privileged isn't allowed"),
        ({"ports": [{"target": 8000}]}, "ports isn't allowed"),
        ({"network_mode": "host"}, "network_mode isn't allowed"),
        ({"mem_limit": None}, "needs a mem_limit"),
        ({"healthcheck": None}, "needs a healthcheck"),
        ({"volumes": [{"type": "bind", "source": "/home", "target": "/x"}]}, "must be read-only"),
        ({"volumes": [{"type": "bind", "source": "/run/docker.sock", "read_only": True}]}, "runtime's socket"),
        ({"environment": {"AEGIS_ADMIN_TOKEN": "x"}}, "secret of the kernel's"),
        ({"gpus": [{"count": 1}]}, "vram_gb is 0"),
        ({"networks": {"sandbox-lean": None, "control": None}}, "control must be internal"),
        ({"networks": {"sandbox-lean": None, "shared": None}}, "also has other"),
        ({"networks": {}}, "no network to lean-worker"),
    ],
)
def test_a_container_that_can_do_more_is_named(change, problem):
    assert problem in "; ".join(aegis_modules.container_problems(LEAN, config(**change)))


def test_a_service_that_is_not_there_or_not_the_modules():
    missing = copy.deepcopy(LEAN)
    missing["workers"]["services"] = ["gone"]
    assert "not a service" in aegis_modules.container_problems(missing, config())[0]
    foreign = copy.deepcopy(LEAN)
    foreign["tools"][0]["url"] = "http://other:8000/mcp"
    assert "isn't one of the module's services" in aegis_modules.container_problems(foreign, config())[0]


# -- the suite against a guard ---------------------------------------------------------------

GOOD = {"name": "check", "description": "Checks a proof.", "inputSchema": {"type": "object", "properties": {}}}


@pytest.fixture
def suite(tmp_path, repo_root, monkeypatch, capsys):
    """Run the suite on Lean's manifest, with a stand-in for its worker."""
    folder = tmp_path / "modules"
    folder.mkdir()
    (tmp_path / "servers.yaml").write_text("servers: {}\n", encoding="utf-8")
    for key, value in {
        "AEGIS_POLICY": repo_root / "config" / "policy.yaml",
        "AEGIS_SERVERS": tmp_path / "servers.yaml",
        "AEGIS_LEDGER": tmp_path / "ledger.sqlite",
        "AEGIS_CHATS": tmp_path / "chats.sqlite",
        "AEGIS_GOALS": tmp_path / "goals.sqlite",
        "AEGIS_MODULES": folder,
        "AEGIS_MODULES_LOADED": tmp_path / "loaded.json",
        "AEGIS_CLIENT_TOKEN": "client-" + TOKEN,
        "AEGIS_ADMIN_TOKEN": "admin-" + TOKEN,
    }.items():
        monkeypatch.setenv(key, str(value))
    real = httpx.AsyncClient
    text = (repo_root / "config" / "modules" / "lean.toml").read_text(encoding="utf-8")

    def run(tools=(GOOD,), rule="mutating = false", unknown=True, events=None):
        def worker(request: httpx.Request) -> httpx.Response:
            message = json.loads(request.content)
            if "id" not in message:
                return httpx.Response(202)
            result = {"tools/list": {"tools": list(tools)}, "tools/call": {"content": [], "isError": unknown}}
            answer = {"jsonrpc": "2.0", "id": message["id"], "result": result.get(message["method"], {})}
            return httpx.Response(200, json=answer)

        (folder / "lean.toml").write_text(text.replace("mutating = false", rule), encoding="utf-8")
        with monkeypatch.context() as patch:
            mock = httpx.MockTransport(worker)
            patch.setattr(httpx, "AsyncClient", lambda **kw: real(**{"transport": mock, **kw}))
            failed = asyncio.run(conformance.run("lean", events))
        lines = [line for line in capsys.readouterr().out.splitlines() if "[FAIL]" in line]
        assert len(lines) == failed
        return "\n".join(lines)

    return run


def test_a_good_module_passes(suite):
    assert suite(events=json.dumps(EVENT) + "\n") == ""


@pytest.mark.parametrize(
    ("given", "problem"),
    [
        ({"tools": []}, "at least one"),
        ({"tools": [{**GOOD, "description": " "}]}, "no description"),
        ({"tools": [{**GOOD, "inputSchema": {}}]}, "inputSchema"),
        ({"tools": [{**GOOD, "name": "x" * 60}]}, "at most 58"),
        ({"tools": [{**GOOD, "name": "a b"}]}, "letters, digits"),
        ({"tools": [GOOD, GOOD]}, "same name"),
        ({"tools": [{**GOOD, "inputSchema": {"type": "object", "properties": {"_aegis_chat": {}}}}]}, "the guard's"),
        ({"unknown": False}, "a tool it doesn't have"),
        ({"rule": 'mutating = true\napproval = "never"'}, "looser than the kernel's"),
        ({"rule": "quarantine = false"}, "accepts its manifest and rules"),
        ({"rule": "deny = true"}, "at least one"),
        ({"events": ""}, "the file has none"),
        ({"events": "{"}, "line 1: not JSON"),
        ({"events": json.dumps({**EVENT, "data": {"x": "y" * 5000}})}, "over 4096"),
        ({"events": json.dumps({**EVENT, "source": "code"})}, "source must be lean"),
    ],
)
def test_what_the_suite_catches(suite, given, problem):
    assert problem in suite(**given)


# -- the launcher ----------------------------------------------------------------------------


@pytest.fixture
def checking(monkeypatch, tmp_path):
    """`module check` with Compose recorded; `answers` changes what a step returns."""
    log, answers = [], {}

    def compose(runtime, *args, env, capture=False, stdin=None, **kwargs):
        step = next(word for word in ("config", "up", "run", "down", "build") if word in args)
        log.append((step, args, env, stdin))
        code, out = answers.get(step, (0, json.dumps(config()) if step == "config" else "  [ ok ] all of it"))
        return subprocess.CompletedProcess(args, code, out, "")

    monkeypatch.setattr(aegis, "compose", compose)
    monkeypatch.setattr(aegis, "CHECKS", tmp_path / "checks")
    monkeypatch.setattr(aegis, "detect_runtime", lambda cfg: "docker")
    monkeypatch.setattr(aegis, "embeddings_installed", lambda: None)
    monkeypatch.setattr(aegis, "settings", lambda: {"AEGIS_ADMIN_TOKEN": "the-real-one", "GITHUB_PAT": "pat"})
    return log, answers


def test_a_check_runs_apart_from_the_users_stack(checking, tmp_path):
    log, _ = checking
    only = tmp_path / "checks" / "lean.yml"
    events = tmp_path / "events.jsonl"
    events.write_text("{}\n", encoding="utf-8")
    assert aegis.main(["module", "check", "lean", "--events", str(events)]) == 0
    assert [step for step, *_ in log] == ["config", "up", "run", "down"]
    for step, args, env, _ in log:
        assert env["AEGIS_ADMIN_TOKEN"] != "the-real-one" and env["GITHUB_PAT"] == ""
        assert step == "config" or args[:4] == ("-f", str(only), "-p", "aegis-check-lean")
    assert 'networks: !override ["sandbox-lean"]' in only.read_text(encoding="utf-8")
    assert log[2][3] == "{}\n" and "--events" in log[2][1]


@pytest.mark.parametrize("step", ["up", "run"])
def test_a_failed_check_is_cleaned_up(checking, capsys, step):
    log, answers = checking
    answers[step] = (1, "")
    assert aegis.main(["module", "check", "lean"]) == 1
    assert log[-1][0] == "down" and "[FAIL]" in capsys.readouterr().out


def test_nothing_starts_for_a_container_that_can_do_too_much(checking, capsys):
    log, answers = checking
    answers["config"] = (0, json.dumps(config(privileged=True)))
    assert aegis.main(["module", "check", "lean"]) == 1
    assert [step for step, *_ in log] == ["config"] and "privileged" in capsys.readouterr().out


def test_every_module_here_is_checked_by_default_and_a_bad_file_fails(checking, capsys, tmp_path):
    _, answers = checking
    answers["config"] = (1, "")
    assert aegis.main(["module", "check"]) == 1
    out = capsys.readouterr().out
    assert all(f"{path.stem}: does NOT conform" in out for path in aegis.MODULES.glob("*.toml"))
    (tmp_path / "bad.toml").write_text("[module]\n", encoding="utf-8")
    assert aegis.main(["module", "check", str(tmp_path / "bad.toml")]) == 1


@pytest.mark.parametrize(
    ("answer", "problem"),
    [({"admin": 1}, None), ({"admin": 2}, "admin API 2"), (404, "before 0.7"), (401, "HTTP 401"), ({}, "didn't say")],
)
def test_the_launcher_knows_a_guard_it_cannot_drive(monkeypatch, answer, problem):
    def http_json(url, **kw):
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "", {}, None)
        return {"contracts": answer}

    monkeypatch.setattr(aegis, "http_json", http_json)
    found = aegis.admin_api_problem("t")
    assert found is None if problem is None else problem in found

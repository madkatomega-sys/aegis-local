import asyncio
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


@pytest.fixture
def code_worker(repo_root):
    """A fresh copy of the code worker's module (services/sandboxes/code-worker/server.py)."""
    path = repo_root / "services" / "sandboxes" / "code-worker" / "server.py"
    spec = importlib.util.spec_from_file_location("code_worker_server", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def code_worker_tools(code_worker) -> set[str]:
    """The tool names the code worker registers, read from its MCP server rather than its source."""
    return {tool.name for tool in asyncio.run(code_worker.mcp.list_tools())}


@pytest.fixture(autouse=True)
def loop_state(tmp_path, monkeypatch):
    """`aegis.py review`'s rounds and follow-ups (R6), kept out of the real .aegis in every test."""
    import aegis

    state = tmp_path / "review-state"
    monkeypatch.setattr(aegis, "REVIEW_LOOPS", state / "loops.json")
    monkeypatch.setattr(aegis, "REVIEW_FOLLOWUPS", state / "followups.md")
    return state


@pytest.fixture(autouse=True)
def no_real_servers(tmp_path, monkeypatch):
    """Keep every test away from the pid files in the real .aegis/run. A test of `up` on vLLM once stopped
    the tier 1 that was running on the machine."""
    import aegis

    monkeypatch.setattr(aegis, "RUN", tmp_path / "no-real-run")
    monkeypatch.setattr(aegis, "RUN_PROFILE", tmp_path / "no-real-run" / "profile")
    monkeypatch.setattr(aegis, "LOGS", tmp_path / "no-real-logs")
    monkeypatch.setattr(aegis, "MODULES_LOADED", tmp_path / "no-real-modules.json")

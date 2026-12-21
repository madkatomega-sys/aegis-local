"""docs/validation/desktop_check.py: version parsing, event parsing, and the client environment."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def dc():
    spec = importlib.util.spec_from_file_location("desktop_check", ROOT / "docs" / "validation" / "desktop_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.OUT.clear()
    return module


def test_version_is_read_out_of_the_banner(dc, monkeypatch):
    def fake_run(cmd, *args, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="opencode v2.3.0\n", stderr="")

    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    assert dc.version_of(Path("opencode-cli.exe")) == "2.3.0"


def test_events_skip_noise_and_bad_json(dc):
    stdout = "\n".join(
        [
            "not json",
            '{"type": "text", "sessionID": "ses_1"}',
            "{bad",
            '  {"type": "error"}  ',
        ]
    )
    events = dc.parse_events(stdout)
    assert [event["type"] for event in events] == ["text", "error"]
    assert events[0]["sessionID"] == "ses_1"


def test_client_env_points_at_this_checkout_and_a_private_home(dc, tmp_path):
    env = dc.client_env("token", tmp_path / "home", tmp_path / "project")
    assert env["OPENCODE_CONFIG"] == str(ROOT / "config" / "opencode.json")
    assert env["OPENCODE_CONFIG_DIR"] == str(ROOT / ".opencode")
    assert env["AEGIS_CLIENT_TOKEN"] == "token"
    assert env["PWD"] == str(tmp_path / "project")
    assert env["XDG_DATA_HOME"] == str(tmp_path / "home" / "data")

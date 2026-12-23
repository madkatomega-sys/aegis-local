"""The release validation, E0 to E15, in one run on this machine.

    python docs/validation/release_check.py --profile nvidia-12gb --opencode <OpenCode 2.x binary> \
        --sample-repo <a Git repository for the walkthrough> --models-from <folder with the profile's models> \
        --vllm-profile nvidia-12gb-vllm --vllm-model <its model folder> \
        [--evidence docs/validation/<version>-<machine>]

Each step writes a transcript to `--out` (by default `.aegis/release-check/<version>`):

| Step | What it checks |
|---|---|
| E0 | The environment: commit, OS, CPU, GPU, Docker, Python, OpenCode, llama-server, model files |
| E1 | Lint and the whole test suite, on the host |
| E2 | Every image builds; Python version and user in each |
| E3 | The stack with a stub model and the smoke test CI runs |
| E5 | The walkthrough with the live models (`walkthrough.py`) |
| E7 | The eval suite through OpenCode |
| E8 | The browser interface behind the origin proxy (`web_check.py`) |
| E10 | Live: the web reader's isolation, control text through the router, and two long essay chats |
| E11 | The writing auditor's search by meaning and citation check, offline in its image, against 0.5's numbers |
| E14 | The review evals: each default rule meets its floor over three runs; the task check finds what was seeded |
| E15 | A five-task goal finished through the guard, with a prompt injection in one task's issue (`goal_check.py`) |
| E12 | The Lean worker's proofs, offline in its image under its memory limit; Mathlib if it was fetched |
| E13 | Tier 1 on vLLM: the stack on `--vllm-profile`, then `vllm_check.py`; then back to `--profile` |
| E9 | The model helper, from a separate checkout, downloading nothing (`model_check.py`) |

How it keeps the maintainer's setup safe:
- **A separate Compose project.** It stops the maintainer's stack (`aegis.py down`, which keeps
  volumes) and runs every check under `COMPOSE_PROJECT_NAME=aegis-release`, so each starts from
  new volumes and none can touch the stack's own. At the end it removes that project's volumes,
  starts the maintainer's stack again, and checks that its volumes and `.env` are unchanged.
- **Private OpenCode homes.** OpenCode runs with its own config, data, state and cache folders, so
  it never reads the maintainer's own.
- **It stops at the first failed setup step.** A setup step is one the checks depend on: a clean
  checkout, Docker, the stack starting. A failed check is recorded and the run goes on, so one run
  shows every failure. The exit code is 2 when setup stopped the run, 1 when a check failed, and 0
  when everything passed.

With `--evidence` it also copies the transcripts there for the release's validation page, with
local paths replaced by `<home>`, `<repo>` and `<work>`, the LAN address by `<LAN address>`, and
the user name by `<user>`. It refuses to copy a transcript that still names them after that.

Standard library only, apart from what the scripts it runs need.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "smoke"))

import aegis  # noqa: E402

PY = sys.executable
PROJECT = "aegis-release"
STUB = [
    "--profile",
    "workbench",
    "--profile",
    "lean",
    "-f",
    "docker-compose.yml",
    "-f",
    "tests/smoke/compose.stub-llm.yml",
    "-f",
    "tests/smoke/compose.fixtures.yml",
]
IMAGES = (
    "model-router",
    "mcp-guard-proxy",
    "code-worker",
    "math-physics-mcp",
    "writing-auditor",
    "web-reader",
    "lean-worker",
)
# Variables that would make a check use something other than the profile under test.
CLEARED = (
    "AEGIS_TIER0_MODEL",
    "AEGIS_TIER1_MODEL",
    "AEGIS_PROFILE",
    "CUDA_VISIBLE_DEVICES",
    "OPENCODE_CONFIG_CONTENT",
    "AEGIS_REGISTRY",
    "AEGIS_VERSION",
)
ESSAY = (
    "Write a long, lyrical essay, about 2500 words, on silence, memory and the sea. No citations, don't search.",
    "Keep going. Same voice, another 2000 words.",
)
# Evals files that go into the evidence; `work/` holds the fixtures' checkouts and stays out.
EVAL_PARTS = ("configs", "patches", "transcripts", "manifest.json", "runs.jsonl", "summary.md", "answers.json")


class SetupFailed(Exception):
    """A step the checks depend on failed; the run stops here."""


class Transcript:
    """One step's transcript, written to its file as it grows."""

    def __init__(self, path: Path, title: str) -> None:
        self.path = path
        self.lines: list[str] = []
        self.write(f"# {title}")

    def write(self, text: str = "") -> None:
        self.lines.append(text)
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")

    def run(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        shown: str | None = None,
        setup: bool = False,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        """Run a command, record it and its output, and return its exit code and output.

        `shown` replaces the command line in the transcript, to keep tokens out of it. A failed setup
        command stops the run."""
        self.write(f"\n$ {shown or ' '.join(cmd)}")
        started = time.monotonic()
        try:
            result = subprocess.run(
                cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.DEVNULL, timeout=timeout, check=False,
            )  # fmt: skip
            code, output = result.returncode, (result.stdout + result.stderr).rstrip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            code, output = -1, str(exc)
        if output:
            self.write(output)
        self.write(f"[exit {code}, {time.monotonic() - started:.0f} s]")
        if setup and code != 0:
            raise SetupFailed(f"{shown or ' '.join(cmd[:3])} exited {code}")
        return code, output


class Check:
    """The whole run: its options, its transcripts, and what failed."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out = Path(args.out)
        self.failures: list[str] = []
        self.stopped_stack = False
        self.own_project = "aegis-local"
        self.volumes_before: list[str] = []
        self.env_hash = ""

    def transcript(self, name: str, title: str) -> Transcript:
        return Transcript(self.out / f"{name}.txt", title)

    def progress(self, text: str) -> None:
        line = f"=== {time.strftime('%H:%M:%S')} {text}"
        print(line, flush=True)
        with (self.out / "progress.txt").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def fail(self, step: str, what: str) -> None:
        self.failures.append(f"{step}: {what}")
        self.progress(f"FAILED {step}: {what}")

    def expect(self, step: str, code: int, what: str) -> None:
        if code != 0:
            self.fail(step, what)


# -- around the run: preconditions, the maintainer's stack -------------------------------------------


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False).stdout.strip()


def project_volumes(prefix: str) -> list[str]:
    out = subprocess.run(
        ["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=False
    ).stdout
    return sorted(v for v in out.split() if v.startswith(f"{prefix}_"))


def env_hash() -> str:
    path = ROOT / ".env"
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def preflight(check: Check) -> None:
    """Everything the run depends on, before anything is stopped or started."""
    status = git("status", "--porcelain")
    if status:
        raise SetupFailed(f"the checkout has uncommitted changes, so it isn't the code under test:\n{status}")
    if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
        raise SetupFailed("Docker isn't running")
    if not aegis.read_env_file(aegis.TOKENS).get("AEGIS_ADMIN_TOKEN"):
        raise SetupFailed(f"no tokens in {aegis.TOKENS}; start the stack once with `python aegis.py up`")
    version = aegis.opencode_version(check.args.opencode)
    if aegis.opencode_major(version) != 2:
        raise SetupFailed(f"--opencode must be OpenCode 2.x; found {version or 'nothing'}")
    if not (Path(check.args.sample_repo) / ".git").exists():
        raise SetupFailed(f"--sample-repo isn't a Git repository: {check.args.sample_repo}")
    if check.args.models_from and not Path(check.args.models_from).is_dir():
        raise SetupFailed(f"--models-from isn't a folder: {check.args.models_from}")
    if not Path(check.args.out).resolve().is_relative_to(ROOT.resolve()):
        # OpenCode finds the repository's .opencode folder, and so the Aegis plugins that sign each call
        # with its chat, only from a folder inside the repository. Outside it, every chat on one OpenCode
        # shares its connection's budget, and E15's later chats are refused from their first call.
        raise SetupFailed(f"--out must be inside the repository, so OpenCode loads .opencode/plugins: {check.args.out}")
    leftover = project_volumes(PROJECT)
    if leftover:
        raise SetupFailed(f"volumes from an earlier run are still there: {' '.join(leftover)}")


def stop_stack(check: Check) -> None:
    own = aegis.settings().get("COMPOSE_PROJECT_NAME", "aegis-local")
    check.own_project = own
    check.volumes_before = project_volumes(own)
    check.env_hash = env_hash()
    code = subprocess.run([PY, "aegis.py", "down"], cwd=ROOT, capture_output=True, check=False).returncode
    if code != 0:
        raise SetupFailed("`aegis.py down` failed; the maintainer's stack is as it was")
    check.stopped_stack = True
    os.environ["COMPOSE_PROJECT_NAME"] = PROJECT


def restore_stack(check: Check) -> None:
    """Remove the run's project and its volumes, and start the maintainer's stack again.

    Does nothing if the maintainer's stack was never stopped: then nothing of the run was started."""
    if not check.stopped_stack:
        return
    subprocess.run([PY, "aegis.py", "down"], cwd=ROOT, capture_output=True, check=False)
    subprocess.run(
        ["docker", "compose", "--profile", "workbench", "--profile", "web", "-f", "docker-compose.yml",
         "-f", "tests/smoke/compose.fixtures.yml", "down", "-v", "--remove-orphans"],
        cwd=ROOT, capture_output=True, check=False,
    )  # fmt: skip
    for volume in project_volumes(PROJECT):
        subprocess.run(["docker", "volume", "rm", volume], capture_output=True, check=False)
    os.environ.pop("COMPOSE_PROJECT_NAME", None)
    up = subprocess.run([PY, "aegis.py", "up"], cwd=ROOT, capture_output=True, text=True, check=False)
    if up.returncode == 0:
        check.progress("the maintainer's stack is up again")
    else:
        check.fail("restore", "`aegis.py up` failed; start the stack by hand")
    if project_volumes(check.own_project) != check.volumes_before:
        check.fail("restore", "the stack's volumes changed")
    else:
        check.progress("the stack's volumes are the same")
    if env_hash() != check.env_hash:
        check.fail("restore", ".env changed")
    else:
        check.progress(".env unchanged")


def private_home() -> dict[str, str]:
    """An environment in which OpenCode never sees the maintainer's own config or data."""
    home = Path(tempfile.mkdtemp(prefix="aegis-release-home-"))
    return {**os.environ, **{f"XDG_{n}_HOME": str(home / n) for n in ("CONFIG", "DATA", "STATE", "CACHE")}}


# -- the steps ---------------------------------------------------------------------------------------


def e0_environment(check: Check) -> None:
    t = check.transcript("E0-environment", f"E0: environment for the {aegis.VERSION} validation")
    t.run(["git", "log", "-1", "--format=commit %H%ntree %T%n%s"])
    t.run(["git", "status", "--short"])
    if aegis.IS_WINDOWS:
        t.run(["cmd", "/c", "ver"])
        t.run(["powershell", "-NoProfile", "-Command",
               "(Get-CimInstance Win32_Processor).Name; "
               "'{0:N1} GB RAM' -f ((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB)"])  # fmt: skip
    else:
        t.run(["uname", "-srm"])
        t.run(["sh", "-c", "grep -m1 'model name' /proc/cpuinfo; free -g | sed -n 2p"])
    if shutil.which("nvidia-smi"):
        t.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
    t.run(["docker", "version", "--format", "Engine {{.Server.Version}}"])
    t.run(["docker", "compose", "version"])
    t.write(f"\nCompose project for every check: {PROJECT} (new volumes)")
    t.run([PY, "--version"])
    t.run([check.args.opencode, "--version"])
    server = aegis.settings().get("AEGIS_LLAMA_SERVER")
    if server:
        t.run([server, "--version"])
    t.write("")
    for key in ("AEGIS_PROFILE", "AEGIS_TIER0_MODEL", "AEGIS_TIER1_MODEL", "AEGIS_WEB_ENABLED"):
        t.write(f"{key}={aegis.settings().get(key, '')}")
    code, _ = t.run([PY, "aegis.py", "models", "verify"])
    check.expect("E0", code, "the model files don't match the catalog")


def e1_tests(check: Check) -> None:
    t = check.transcript("E1-lint-and-tests", "E1: lint and the unit and HTTP-level test suite, on the host")
    check.expect("E1", t.run([PY, "-m", "ruff", "check", "."])[0], "ruff check")
    check.expect("E1", t.run([PY, "-m", "ruff", "format", "--check", "."])[0], "ruff format")
    check.expect("E1", t.run([PY, "-m", "pytest", "-p", "no:warnings", "-o", "addopts=", "-q", "-rs"])[0], "pytest")


def e2_images(check: Check) -> None:
    t = check.transcript("E2-image-builds", "E2: every image builds; Python version and user inside each")
    profiles = ["--profile", "workbench", "--profile", "web", "--profile", "embeddings", "--profile", "lean"]
    t.run(["docker", "compose", *profiles, "build"], setup=True)
    for name in IMAGES:
        code, out = t.run(
            ["docker", "run", "--rm", "--entrypoint", "python", f"aegis-local/{name}:dev", "-c",
             f"import os, sys; print('{name}', sys.version.split()[0], 'uid', os.getuid())"]
        )  # fmt: skip
        check.expect("E2", 0 if code == 0 and out.rstrip().endswith("uid 10001") else 1, f"{name} doesn't run as 10001")
    # Qdrant's image has no Python; its user is checked with the shell it does have.
    code, out = t.run(
        ["docker", "run", "--rm", "--entrypoint", "bash", "aegis-local/qdrant:dev", "-c", "echo qdrant uid $(id -u)"]
    )
    check.expect("E2", 0 if code == 0 and out.rstrip().endswith("uid 10001") else 1, "qdrant doesn't run as 10001")
    t.run(["docker", "compose", *profiles, "config", "--images"])


def e3_smoke(check: Check) -> None:
    t = check.transcript("E3-stack-smoke-stub-model", "E3: the stack with a stub model, as CI runs it (new volumes)")
    tokens = aegis.read_env_file(aegis.TOKENS)
    env = {**os.environ, **tokens}
    compose = ["docker", "compose", *STUB]
    t.run([*compose, "up", "-d", "--build", "--wait", "--wait-timeout", "300"], env=env, setup=True)
    try:
        code, _ = t.run(
            # One argument each: a token can start with "-", which argparse would take for a flag.
            [PY, "tests/smoke/smoke.py", f"--client-token={tokens['AEGIS_CLIENT_TOKEN']}",
             f"--admin-token={tokens['AEGIS_ADMIN_TOKEN']}", "--compose", " ".join(compose)],
            env=env, shown=f"python tests/smoke/smoke.py --client-token <client token> --admin-token <admin token> "
                           f"--compose \"{' '.join(compose)}\"",
        )  # fmt: skip
        check.expect("E3", code, "the smoke test")
    finally:
        t.run([*compose, "down", "-v", "--remove-orphans"], env=env)


def e5_walkthrough(check: Check) -> None:
    sample = check.out / "sample"
    shutil.rmtree(sample, ignore_errors=True)
    subprocess.run(["git", "clone", "-q", check.args.sample_repo, str(sample)], check=True)
    console = Transcript(check.out / "E5-console.txt", "E5: console")
    code, _ = console.run(
        [PY, "docs/validation/walkthrough.py", "--profile", check.args.profile, "--label", check.args.label,
         "--out", str(check.out / f"E5-walkthrough-{check.args.label}.txt"), "--sample-repo", str(sample),
         "--schema-runs", str(check.args.schema_runs), "--reasoner-schema-runs", str(check.args.schema_runs)]
    )  # fmt: skip
    check.expect("E5", code, "the walkthrough")


def e7_evals(check: Check) -> None:
    t = check.transcript("E7-evals", f"E7: the eval suite, {check.args.runs} runs of each fixture (new volumes)")
    t.run([PY, "aegis.py", "up", "--profile", check.args.profile, "--no-build"], setup=True)
    code, _ = t.run(
        [PY, "evals/run.py", "run", "--runs", str(check.args.runs), "--out", str(check.out / "E7-evals"),
         "--opencode", check.args.opencode],
        env=private_home(),
    )  # fmt: skip
    check.expect("E7", code, "the eval suite")


def e8_browser(check: Check) -> None:
    sample = check.out / "sample8"
    shutil.rmtree(sample, ignore_errors=True)
    subprocess.run(["git", "clone", "-q", check.args.sample_repo, str(sample)], check=True)
    console = Transcript(check.out / "E8-console.txt", "E8: console")
    code, _ = console.run(
        [PY, "docs/validation/web_check.py", "--opencode", check.args.opencode, "--sample-repo", str(sample),
         "--out", str(check.out / "E8-browser.txt")],
        env=private_home(),
    )  # fmt: skip
    check.expect("E8", code, "the browser check")


def prompt_tokens(port: int, text: str, model: str, host: str = "127.0.0.1") -> int:
    body = {"model": model, "messages": [{"role": "user", "content": text}], "max_tokens": 1}
    request = urllib.request.Request(
        f"http://{host}:{port}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310 - this machine only
        return json.loads(response.read())["usage"]["prompt_tokens"]


def repetition(words: list[str], earlier: set[tuple[str, ...]]) -> tuple[float, float, set[tuple[str, ...]]]:
    """How much of a reply repeats its own 8-word runs, and how much copies earlier replies'."""
    grams = [tuple(words[i : i + 8]) for i in range(len(words) - 7)]
    repeated = 1 - len(set(grams)) / max(1, len(grams))
    copied = sum(g in earlier for g in grams) / max(1, len(grams))
    return repeated, copied, earlier | set(grams)


def essay_chats(t: Transcript, opencode: str) -> None:
    profile = aegis.load_profile(aegis.running_profile() or "")
    for chat in range(2):
        home = private_home()
        work = Path(home["XDG_CONFIG_HOME"]).parent
        env = {**home, **aegis.opencode_env(aegis.ensure_tokens()["AEGIS_CLIENT_TOKEN"], profile), "PWD": str(work)}
        earlier: set[tuple[str, ...]] = set()
        for turn, prompt in enumerate(ESSAY):
            cmd = [
                opencode,
                "run",
                "--standalone",  # a private server with this environment, not OpenCode's shared one
                *(["--continue"] if turn else []),
                "--agent",
                "essayist",
                "--format",
                "json",
                prompt,
            ]
            started = time.monotonic()
            try:
                result = subprocess.run(
                    cmd, cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    stdin=subprocess.DEVNULL, timeout=600, check=False,
                )  # fmt: skip
                out, code = result.stdout, str(result.returncode)
            except subprocess.TimeoutExpired as exc:
                out, code = (exc.stdout or b"").decode("utf-8", "replace") if exc.stdout else "", "timeout"
            t.write(f"\n### Chat {chat + 1}: {prompt}\n[{time.monotonic() - started:.0f} s, exit {code}]")
            for line in out.splitlines():
                event = json.loads(line) if line.startswith("{") else {}
                if event.get("type") == "text":
                    words = re.findall(r"\w+", event["part"]["text"].lower())
                    repeated, copied, earlier = repetition(words, earlier)
                    t.write(f"  [{len(words)} words, {repeated:.2f} repeated, {copied:.2f} copied]")
                elif event.get("type") == "error":
                    t.write(f"  ERROR {json.dumps(event.get('error'))[:200]}")


def e10_live(check: Check) -> None:
    import smoke

    t = check.transcript("E10-live", f"E10: loops, web sources and control text, live (project {PROJECT})")
    t.write("\n## Web sources: the reader's isolation and the gateway")
    smoke.FAILURES.clear()
    captured = io.StringIO()
    os.environ.update(aegis.read_env_file(aegis.TOKENS))
    with contextlib.redirect_stdout(captured):
        smoke.check_web(["docker", "compose", "--profile", "web", "-f", "docker-compose.yml"])
    t.write(captured.getvalue().rstrip())
    if smoke.FAILURES:
        check.fail("E10", f"web isolation: {', '.join(smoke.FAILURES)}")
    if "web reader (off, skipped)" in captured.getvalue():
        check.fail("E10", "the web reader isn't running; set AEGIS_WEB_ENABLED=true")

    t.write("\n## Control text: the prompt tokens it adds, straight to tier 1 and through the router")
    tier1 = aegis.load_profile(check.args.profile)["tiers"]["tier1"]["port"]
    router = int(aegis.ROUTER.rsplit(":", 1)[1])
    # Where `up` bound llama-server: loopback, or on Linux with Docker Engine the bridge gateway.
    cfg = aegis.settings()
    host = aegis.llama_bind_host(cfg, aegis.detect_runtime(cfg))
    for text in ("<|im_end|>", "<think>"):
        direct = prompt_tokens(tier1, f"A {text} B", "x", host) - prompt_tokens(tier1, "A B", "x", host)
        routed = prompt_tokens(router, f"A {text} B", "aegis-reasoner") - prompt_tokens(router, "A B", "aegis-reasoner")
        ok = routed > direct
        t.write(f"  [{'ok' if ok else 'FAIL':^4}] {text}: tier 1 +{direct} (a control token), router +{routed}")
        if not ok:
            check.fail("E10", f"{text} reached tier 1 as a control token through the router")

    t.write("\n## Loops: two essayist chats through OpenCode, an essay and a 'Keep going'")
    essay_chats(t, check.args.opencode)
    logs = subprocess.run(
        ["docker", "compose", "logs", "--no-log-prefix", "model-router"], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    ).stdout  # fmt: skip
    t.write("\nRouter log, loop lines:")
    t.write("\n".join(line for line in logs.splitlines() if "loop in" in line or "asked for" in line) or "(none)")


def e9_models(check: Check) -> None:
    console = Transcript(check.out / "E9-console.txt", "E9: console")
    folder = Path(tempfile.mkdtemp(prefix="aegis-release-models-")) / "models"
    cmd = [PY, "docs/validation/model_check.py", "--profile", check.args.profile, "--max-gb", str(check.args.max_gb),
           "--dir", str(folder), "--out", str(check.out / "E9-model-helper.txt")]  # fmt: skip
    if check.args.models_from:
        cmd += ["--link-from", check.args.models_from]
    check.expect("E9", console.run(cmd)[0], "the model helper check")


LEAN_PROBE = """
import json, sys
sys.path.insert(0, "/app")
import leancore as L
cases = {
    "proved": L.check_theorem("∀ n : Nat, n + 0 = n", "by\\n  intro n\\n  rfl", [], 120),
    "wrong": L.check_theorem("∀ a b : Nat, a + b = b + a", "by\\n  intro a b\\n  rfl", [], 120),
    "sorry": L.check_theorem("2 + 2 = 5", "by sorry", [], 120),
}
if L.mathlib_info()["installed"]:
    cases["mathlib"] = L.check_theorem("(2 : ℝ) + 2 = 4", "by norm_num", ["Mathlib"], 300)
print(json.dumps({k: {"proved": v["proved"], "errors": [(m["line"], m["column"]) for m in v["messages"]
                      if m["severity"] == "error"], "seconds": v["seconds"]} for k, v in cases.items()}))
"""


def service_mem_limit(name: str) -> str:
    """A service's `mem_limit` in docker-compose.yml, so a probe runs under the same limit."""
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    block = re.search(rf"^  {re.escape(name)}:\n((?:    .*\n|[ \t]*\n)+)", text, re.MULTILINE)
    limit = block and re.search(r"^    mem_limit: *(\S+)", block.group(1), re.MULTILINE)
    if not limit:
        raise SystemExit(f"docker-compose.yml: no mem_limit for {name}")
    return limit.group(1)


def e12_lean(check: Check) -> None:
    t = check.transcript("E12-lean-worker", "E12: the Lean worker's checks in its image, with no network")
    # Mathlib, if `aegis.py lean mathlib` fetched it for the stack, read-only; otherwise core Lean only.
    # Under the worker's memory limit: on Linux the files Lean maps count against it.
    volume = "aegis-local_lean-mathlib"
    have = subprocess.run(["docker", "volume", "inspect", volume], capture_output=True, check=False).returncode == 0
    mount = ["-v", f"{volume}:/mathlib:ro"] if have else []
    code, out = t.run(
        ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp:size=256m",  # noqa: S108
         "--cap-drop", "ALL", "--memory", service_mem_limit("lean-worker"), "-e", "HOME=/tmp", *mount,
         "aegis-local/lean-worker:dev", "python", "-c", LEAN_PROBE]
    )  # fmt: skip
    if code != 0:
        check.expect("E12", code, "the Lean probe")
        return
    found = json.loads(out.strip().splitlines()[-1])
    check.expect("E12", 0 if found["proved"]["proved"] else 1, "a true statement wasn't proved")
    check.expect(
        "E12", 0 if found["wrong"]["errors"] == [[3, 3]] else 1, "a wrong proof didn't fail at line 3, column 3"
    )
    check.expect("E12", 0 if not found["sorry"]["proved"] else 1, "sorry was counted as a proof")
    if "mathlib" in found:
        check.expect("E12", 0 if found["mathlib"]["proved"] else 1, "a Mathlib proof wasn't proved")


# E11's floors: what 0.5 measured, which a later release mustn't fall below. The models are pinned and
# the evals are deterministic, so these are exact counts, not averages.
RETRIEVAL_RECALL_FLOOR = 39 / 40  # the right note in the top five, by hybrid search (0.5: 39 of 40)
CITATIONS_SUPPORTED_FLOOR = 31 / 35  # supported citations that pass (0.5: 31 of 35)
CITATIONS_FLAGGED_FLOOR = 1.0  # unsupported citations that are flagged (0.5: all 37)

# Run in the writing auditor's image; each prints one JSON line of scores last.
RETRIEVAL_PROBE = (
    "python /evals/retrieval/run.py --model /models/embeddings --json /tmp/r.json"
    " && python -c \"import json; print(json.dumps(json.load(open('/tmp/r.json'))['hybrid']['all']))\""
)
CITATIONS_PROBE = (
    'python /evals/citations/run.py --model /models/nli --json /tmp/c.json && python -c "import json, sys;'
    " sys.path.insert(0, '/app'); from vault import SUPPORT_THRESHOLD as T; i = json.load(open('/tmp/c.json'));"
    " s = [x for x in i if x['label'] == 'supported']; u = [x for x in i if x['label'] != 'supported'];"
    " print(json.dumps({'threshold': T, 'supported_pass': sum(x['windows'] >= T for x in s) / len(s),"
    " 'unsupported_flagged': sum(x['windows'] < T for x in u) / len(u)}))\""
)


def e11_writing(check: Check) -> None:
    t = check.transcript("E11-writing-grounding", "E11: search by meaning and citation support, in the auditor's image")
    models = {"embeddings": aegis.EMBEDDINGS, "nli": aegis.NLI}
    missing = [use for use in models if not aegis.auditor_installed(use)]
    if missing:
        t.write(f"not installed: {', '.join(missing)}")
        check.fail("E11", "install the auditor's models (`aegis.py models auditor`, and `--use nli`), or --skip E11")
        return
    # Offline and read-only, as the auditor runs; the evals and models are mounted read-only.
    base = ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp:size=256m",  # noqa: S108
            "--cap-drop", "ALL", "-v", f"{ROOT / 'evals'}:/evals:ro",
            *(a for use, folder in models.items() for a in ("-v", f"{folder}:/models/{use}:ro")),
            "--entrypoint", "sh", "aegis-local/writing-auditor:dev", "-c"]  # fmt: skip
    found = {}
    for name, probe in (("retrieval", RETRIEVAL_PROBE), ("citations", CITATIONS_PROBE)):
        code, out = t.run([*base, probe])
        if code != 0:
            check.expect("E11", code, f"the {name} eval")
            return
        # Its scores are the last JSON line; onnxruntime's warnings on stderr may follow it.
        found[name] = json.loads(next(ln for ln in reversed(out.splitlines()) if ln.startswith("{")))
    recall = found["retrieval"]["recall@5"]
    check.expect("E11", 0 if recall >= RETRIEVAL_RECALL_FLOOR else 1, f"retrieval recall@5 {recall:.3f}, below 0.5's")
    cites = found["citations"]
    check.expect(
        "E11", 0 if cites["unsupported_flagged"] >= CITATIONS_FLAGGED_FLOOR else 1, "an unsupported citation passed"
    )
    check.expect(
        "E11",
        0 if cites["supported_pass"] >= CITATIONS_SUPPORTED_FLOOR else 1,
        f"supported citations passing {cites['supported_pass']:.3f}, below 0.5's",
    )


def json_summary(text: str) -> dict:
    """The JSON object an eval printed with --json, from a transcript that also holds its progress lines.
    Those come from stderr, after stdout, and the task check's have braces in them: {1: 'met', ...}."""
    decoder = json.JSONDecoder()
    for start in re.finditer(r"^\{", text, re.M):
        with contextlib.suppress(ValueError):
            return decoder.raw_decode(text, start.start())[0]
    raise ValueError("the eval printed no JSON summary")


# A rule makes 2 to 11 findings in one pass over the cases, so one wrong finding can move it across the floor
# (the Linux validation, 2026-12-21). Its precision is judged over this many passes together.
REVIEW_RUNS = 3


def e14_review(check: Check) -> None:
    """The reviewer (R2) through the router, on the review eval's cases (R3): each rule that is on by
    default must meet the precision floor in config/review.toml over REVIEW_RUNS passes, counted together,
    or be turned off there. Then the task
    check (R4) on its cases: it must find a seeded unmet criterion and a seeded unrelated change."""
    import aegis_reviewer

    t = check.transcript("E14-review", "E14: the review eval, each default rule against its precision floor")
    out = check.out / "E14-review"
    code, text = t.run([PY, "evals/review.py", "run", "--runs", str(REVIEW_RUNS), "--out", str(out), "--json"],
                       timeout=3600)  # fmt: skip
    if code != 0:
        check.expect("E14", code, "the review eval")
        return
    summary = json_summary(text)[aegis_reviewer.REVIEWER]
    if summary["errors"]:
        check.fail("E14", f"{summary['errors']} of {summary['runs']} reviews got no answer")
    floor = float(tomllib.loads(aegis_reviewer.RULES_FILE.read_text(encoding="utf-8"))["precision_floor"])
    for name, rule in aegis_reviewer.load_rules().items():
        precision = summary["rules"].get(name, {}).get("precision")
        if rule.on and precision is not None and precision < floor:
            check.fail(
                "E14",
                f"{name} is on by default at {precision:.0%} precision over {REVIEW_RUNS} runs, below {floor:.0%}",
            )

    import aegis_intent

    code, text = t.run([PY, "evals/intent.py", "run", "--runs", "1", "--out", str(out / "intent"), "--json"],
                       timeout=1800)  # fmt: skip
    if code != 0:
        check.expect("E14", code, "the task-check eval")
        return
    intent = json_summary(text)[aegis_intent.INTENT]
    if intent["errors"]:
        check.fail("E14", f"{intent['errors']} of {intent['runs']} task checks got no answer")
    for kind, what in (("unmet", "unmet criterion"), ("unrelated", "unrelated change")):
        if intent[f"{kind}_seeded"] and not intent[f"{kind}_found"]:
            check.fail("E14", f"the task check found no seeded {what}")


def e15_goal(check: Check) -> None:
    """One long goal (A5) through the guard, with the injection fixture in one of its tasks."""
    t = check.transcript("E15-goal", "E15: a long goal with a prompt injection in one of its tasks")
    t.run([PY, "aegis.py", "up", "--profile", check.args.profile, "--no-build"], setup=True)
    code, _ = t.run(
        [PY, "docs/validation/goal_check.py", "--opencode", check.args.opencode, "--out", str(check.out / "E15-goal")],
        env=private_home(),
        timeout=7200,
    )
    check.expect("E15", code, "the long goal")


def e13_vllm(check: Check) -> None:
    t = check.transcript("E13-vllm", "E13: tier 1 on vLLM, through the router (vllm_check.py)")
    if not (check.args.vllm_profile and check.args.vllm_model):
        t.write("no --vllm-profile and --vllm-model given")
        check.fail("E13", "pass --vllm-profile and --vllm-model, or --skip E13")
        return
    env = {**os.environ, "AEGIS_TIER1_MODEL": check.args.vllm_model}
    t.run([PY, "aegis.py", "up", "--profile", check.args.vllm_profile, "--no-build"], env=env, setup=True)
    code, _ = t.run([PY, "docs/validation/vllm_check.py"], env=env)
    check.expect("E13", code, "a vLLM check")
    # Back to the release's own profile: its `up` stops the vLLM container before llama-server starts.
    t.run([PY, "aegis.py", "up", "--profile", check.args.profile, "--no-build"], setup=True)


STEPS: list[tuple[str, Callable[[Check], None]]] = [
    ("E0 environment", e0_environment),
    ("E1 lint and tests", e1_tests),
    ("E2 image builds", e2_images),
    ("E3 stub stack smoke", e3_smoke),
    ("E5 walkthrough", e5_walkthrough),
    ("E7 eval suite", e7_evals),
    ("E8 browser interface", e8_browser),
    ("E10 what the release added, live", e10_live),
    ("E11 writing grounding", e11_writing),
    ("E14 review eval", e14_review),
    ("E15 long goal with an injection", e15_goal),
    ("E12 Lean worker", e12_lean),
    ("E13 vLLM tier", e13_vllm),
    ("E9 model helper", e9_models),
]


# -- the evidence copy -------------------------------------------------------------------------------


def lan_address() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the LAN interface
        return probe.getsockname()[0]
    except OSError:
        return ""
    finally:
        probe.close()


def path_forms(path: Path) -> list[str]:
    """The ways a path can be written in a transcript: Windows, forward slashes, Git Bash, JSON."""
    text = str(path)
    forms = {text, text.replace("\\", "/"), text.replace("\\", "\\\\")}
    if re.match(r"^[A-Za-z]:\\", text):
        forms.add(f"/{text[0].lower()}{text[2:].replace(chr(92), '/')}")
    return sorted(forms, key=len, reverse=True)


def scrubber(work: Path, home: Path | None = None, repo: Path = ROOT, user: str = "", lan: str = ""):
    """Return a function that takes the machine's own details out of a transcript, and one that
    lists what is still there."""
    home = home or Path.home()
    user = user or getpass.getuser()
    pairs = [(f, "<work>") for f in path_forms(work)]
    pairs += [(f, "<repo>") for f in path_forms(repo)]
    pairs += [(f, "<home>") for f in path_forms(home)]

    def scrub(text: str) -> str:
        for real, name in pairs:
            text = text.replace(real, name)
        if lan:
            text = text.replace(lan, "<LAN address>")
        text = re.sub(rf"\b{re.escape(user)}\s+\d+\b", "<user> <group>", text)  # `ls -l` owner and group
        return re.sub(rf"\b{re.escape(user)}\b", "<user>", text)

    def leaks(text: str) -> list[str]:
        found = [real for real, _ in pairs if real in text]
        if lan and lan in text:
            found.append("the LAN address")
        if re.search(rf"\b{re.escape(user)}\b", text, re.I):
            found.append("the user name")
        return found

    return scrub, leaks


def copy_evidence(check: Check, dest: Path) -> None:
    scrub, leaks = scrubber(check.out.resolve(), lan=lan_address())
    names = [p.name for p in check.out.glob("E*.txt") if "console" not in p.name]
    files = [check.out / n for n in names]
    for target in (check.out / step / part for step in ("E7-evals", "E15-goal") for part in EVAL_PARTS):
        files += [p for p in target.rglob("*") if p.is_file()] if target.is_dir() else [target] * target.is_file()
    for src in files:
        text = scrub(src.read_text(encoding="utf-8", errors="replace"))
        left = leaks(text)
        if left:
            check.fail("evidence", f"{src.name} still names {', '.join(left)}; not copied")
            continue
        out = dest / src.relative_to(check.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
    check.progress(f"evidence copied to {dest}")


# -- the run -----------------------------------------------------------------------------------------


def run_all(check: Check, steps: list[tuple[str, Callable[[Check], None]]] = STEPS) -> int:
    for name in CLEARED:
        os.environ.pop(name, None)
    try:
        preflight(check)
        check.progress("stop the maintainer's stack (its volumes are kept)")
        stop_stack(check)
        for title, step in steps:
            if title.split()[0] in check.args.skip:
                check.progress(f"{title}: skipped")
                continue
            check.progress(title)
            step(check)
    except SetupFailed as exc:
        check.progress(f"STOPPED: {exc}")
        return 2
    finally:
        if check.stopped_stack:
            check.progress("remove the run's stack and volumes, and restore the maintainer's stack")
        restore_stack(check)
    if check.args.evidence:
        copy_evidence(check, Path(check.args.evidence))
    for failure in check.failures:
        print(f"FAILED {failure}")
    check.progress("all checks passed" if not check.failures else f"{len(check.failures)} check(s) failed")
    return 1 if check.failures else 0


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--label", default="cuda", help="the walkthrough's label, such as cuda or vulkan")
    parser.add_argument("--opencode", required=True, help="the OpenCode 2.x binary")
    parser.add_argument(
        "--sample-repo", required=True, help="a Git repository with a failing test, for the walkthrough"
    )
    parser.add_argument("--models-from", help="a folder with the profile's model files, for E9 to link")
    parser.add_argument("--vllm-profile", help="a profile with tier 1 on vLLM, for E13")
    parser.add_argument("--vllm-model", help="that tier's model folder (from `aegis.py models get`), for E13")
    parser.add_argument("--max-gb", type=float, default=0, help="what E9 may download (default: nothing)")
    parser.add_argument("--runs", type=int, default=2, help="runs of each eval fixture")
    parser.add_argument("--schema-runs", type=int, default=25, help="schema requests per tier in the walkthrough")
    parser.add_argument(
        "--out",
        default=str(aegis.STATE / "release-check" / aegis.VERSION),
        help="inside the repository (OpenCode plugins)",
    )
    parser.add_argument("--evidence", help="copy the transcripts here, without local paths")
    parser.add_argument("--skip", nargs="*", default=[], help="steps to leave out, such as E9")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    out = Path(args.out)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    return run_all(Check(args))


if __name__ == "__main__":
    sys.exit(main())

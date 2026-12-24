#!/usr/bin/env python3
"""Aegis-Local launcher for Windows 11 and Linux.

Standard library only, so a fresh machine needs nothing but Python 3.11+ to run it.

    python aegis.py doctor                      check the machine and configuration
    python aegis.py profiles                    list hardware profiles
    python aegis.py up [--profile NAME] [--pull]
                                                start llama-server tiers and the container stack
                                                (--pull: use the published, signed images)
    python aegis.py down                        stop everything
    python aegis.py status                      show tiers, guard sessions, pending approvals
    python aegis.py pending                     list calls held for approval
    python aegis.py approve ID | deny ID        decide a held call
    python aegis.py reset SESSION               resume a paused session (only needed without the chat plugin)
    python aegis.py workspace load PATH         copy a repository's HEAD into the sandbox
    python aegis.py workspace prepare [--requirements FILE] [--allow-source-builds]
                                                install the loaded project's dependencies (wheels only)
    python aegis.py workspace export            write the sandbox's changes to exports/*.patch
    python aegis.py opencode [PROJECT]          start OpenCode wired to the harness
    python aegis.py opencode --web [PROJECT]    the same in OpenCode's browser interface
    python aegis.py acp                         OpenCode's Agent Client Protocol server, for IDEs
    python aegis.py env                         print shell lines that export the client token
    python aegis.py models suggest              detect the GPU and RAM; suggest a profile and its models
    python aegis.py models get [--profile NAME] download the profile's models, check SHA-256, set .env
    python aegis.py models list | verify        list the pinned model files; check the ones in .env
    python aegis.py models auditor [--use nli]  download a writing auditor model (search by meaning, or NLI)
    python aegis.py lean enable | disable       turn the Lean 4 proof checker on or off (the next `up`)
    python aegis.py lean mathlib [--yes]        fetch Mathlib for it, into the lean-mathlib volume
    python aegis.py lean status                 is it on, and which Lean and Mathlib it has
    python aegis.py module list | status        the modules there are; what is loaded, and the GPU budget
    python aegis.py policy show [TOOL]          the guard's rules, the loaded modules' included; or one tool's
    python aegis.py module load NAME | unload NAME
                                                start or stop one while the stack runs
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

VERSION = "0.6.0"
REGISTRY = "ghcr.io/madkatomega-sys/aegis-local"
ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".aegis"
REVIEW_LOOPS = STATE / "review" / "loops.json"  # each change's review rounds and follow-ups (R6)
REVIEW_FOLLOWUPS = STATE / "review" / "followups.md"
RUN = STATE / "run"
RUN_PROFILE = RUN / "profile"  # the profile the tiers were started with
LOGS = STATE / "logs"
TOKENS = STATE / "tokens.env"
IMAGES = STATE / "images.env"
PROFILES = ROOT / "config" / "profiles"
MODULES = ROOT / "config" / "modules"
TRACES = STATE / "traces"
CHECKS = STATE / "checks"  # what `module check` adds to docker-compose.yml, one file per module
MODULES_LOADED = STATE / "modules.json"  # what `module load` and `unload` changed; `up` keeps it, `down` forgets it
MODELS_FILE = ROOT / "config" / "models.toml"
MODELS_DIR = ROOT / "models"  # ignored by Git
# The writing auditor's models: mounted read-only into its sandbox at /models.
AUDITOR_MODELS = MODELS_DIR / "auditor"
EMBEDDINGS = AUDITOR_MODELS / "embeddings"
NLI = AUDITOR_MODELS / "nli"
AUDITOR_USES = ("embeddings", "nli")
HUGGING_FACE = "https://huggingface.co"
COMPOSE_FILE = ROOT / "docker-compose.yml"
ROUTER = "http://127.0.0.1:4000"
GUARD = "http://127.0.0.1:4100"
TIERS = ("tier0", "tier1")
# How a tier runs: llama-server on the host, or vLLM in a GPU container (tier 1 only; see the vllm-tier1 service).
TIER_BACKENDS = ("llama", "vllm")
VLLM_SERVICE = "vllm-tier1"
VLLM_URL = f"http://{VLLM_SERVICE}:8000/v1"  # on the router's own network; no port on the host
MODEL_MANIFEST = "aegis-model.json"  # written into a model folder once every file has checked out
BACKENDS = {"cuda", "hip", "rocm", "sycl", "vulkan", "metal", "cpu"}
# The mounted checkout belongs to a host user, not the worker's uid, so Git calls it "dubious
# ownership". Neither `git -c` nor GIT_CONFIG_* reach the upload-pack process a local clone spawns
# (Git strips them), so this writes the worker's global config, which lives in its private /tmp
# HOME and disappears with the container. The mount is read-only, so trusting it is safe.
SAFE_DIRECTORY = "git config --global safe.directory '*'"
IS_WINDOWS = os.name == "nt"
WEB_SERVICES = ("web-reader", "web-egress")


# -- small utilities -------------------------------------------------------------------------


def say(status: str, message: str) -> None:
    print(f"  [{status:^4}] {message}")


def die(message: str, code: int = 1) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(code)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def settings() -> dict[str, str]:
    """.env values, then generated tokens, then the real environment (which wins)."""
    merged = read_env_file(ROOT / ".env")
    merged.update({k: v for k, v in read_env_file(TOKENS).items() if v})
    merged.update({k: v for k, v in os.environ.items() if k.startswith(("AEGIS_", "GITHUB_PAT"))})
    return merged


def ensure_tokens() -> dict[str, str]:
    existing = read_env_file(TOKENS)
    if existing.get("AEGIS_CLIENT_TOKEN") and existing.get("AEGIS_ADMIN_TOKEN"):
        return existing
    STATE.mkdir(parents=True, exist_ok=True)
    tokens = {
        "AEGIS_CLIENT_TOKEN": secrets.token_urlsafe(32),
        "AEGIS_ADMIN_TOKEN": secrets.token_urlsafe(32),
    }
    TOKENS.write_text("".join(f"{k}={v}\n" for k, v in tokens.items()), encoding="utf-8")
    if not IS_WINDOWS:
        TOKENS.chmod(0o600)
    return tokens


def ensure_secret(name: str) -> str:
    """A random secret kept in .aegis/tokens.env under `name`, made the first time it's needed."""
    tokens = ensure_tokens()
    if tokens.get(name):
        return tokens[name]
    value = secrets.token_urlsafe(32)
    with TOKENS.open("a", encoding="utf-8") as sink:
        sink.write(f"{name}={value}\n")
    return value


def ensure_web_password() -> str:
    """The password for OpenCode's browser interface, kept beside the guard tokens and reused."""
    tokens = ensure_tokens()
    if tokens.get("OPENCODE_SERVER_PASSWORD"):
        return tokens["OPENCODE_SERVER_PASSWORD"]
    password = secrets.token_urlsafe(18)
    with TOKENS.open("a", encoding="utf-8") as sink:
        sink.write(f"OPENCODE_SERVER_PASSWORD={password}\n")
    return password


def http_json(
    url: str, *, method: str = "GET", token: str | None = None, timeout: float = 5.0, body: Any = None
) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "null")


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def os_key() -> str:
    return "windows" if IS_WINDOWS else "linux"


# -- profiles --------------------------------------------------------------------------------


def list_profiles() -> list[str]:
    return sorted(p.stem for p in PROFILES.glob("*.toml"))


def load_profile(name: str) -> dict[str, Any]:
    path = PROFILES / f"{name}.toml"
    if not path.is_file():
        die(f"unknown profile {name!r}; available: {', '.join(list_profiles())}")
    with path.open("rb") as fh:
        return tomllib.load(fh)


def validate_profile(profile: dict[str, Any]) -> list[str]:
    """Return a list of problems; empty means the profile is structurally valid."""
    problems = []
    for section in ("profile", "backend", "tiers"):
        if section not in profile:
            problems.append(f"missing [{section}]")
    if problems:
        return problems
    for key, kind in (("min_ram_gb", (int, float)), ("min_llama_build", int)):
        value = profile["profile"].get(key)
        if value is not None and (not isinstance(value, kind) or isinstance(value, bool) or value <= 0):
            problems.append(f"profile.{key} must be a positive number")
    for key in ("windows", "linux"):
        backend = profile["backend"].get(key)
        if backend not in BACKENDS:
            problems.append(f"backend.{key} must be one of {sorted(BACKENDS)}, got {backend!r}")
    ports = set()
    for tier in TIERS:
        spec = profile["tiers"].get(tier)
        if spec is None:
            problems.append(f"missing [tiers.{tier}]")
            continue
        backend = tier_backend(spec)
        if backend not in TIER_BACKENDS:
            problems.append(f"tiers.{tier}.backend must be one of {list(TIER_BACKENDS)}, got {backend!r}")
            continue
        fields: tuple[tuple[str, type], ...] = (("ctx", int), ("port", int), ("model", str))
        if backend == "llama":
            fields += (("gpu_layers", int), ("extra_args", list))
        else:
            fields += (("max_seqs", int),)
            if tier != "tier1":
                problems.append(f"tiers.{tier}: only tier 1 can run on vLLM")
            if profile["profile"].get("vendor") != "nvidia":
                problems.append(f"tiers.{tier}: vLLM runs only on NVIDIA GPUs here")
            memory = spec.get("gpu_memory")
            if not isinstance(memory, float) or not 0.1 <= memory <= 0.95:
                problems.append(f"tiers.{tier}.gpu_memory must be a fraction of the card, 0.1 to 0.95")
        for field, kind in fields:
            if not isinstance(spec.get(field), kind):
                problems.append(f"tiers.{tier}.{field} must be {kind.__name__}")
        port = spec.get("port")
        if port in ports:
            problems.append(f"tiers.{tier}.port {port} is used twice")
        ports.add(port)
        if port in (4000, 4100):
            problems.append(f"tiers.{tier}.port {port} collides with the router or guard")
    spec = profile["tiers"].get("tier2")
    if spec is not None:
        for field, kind in (("ctx", int), ("model", str), ("gpu_layers", int), ("extra_args", list)):
            if not isinstance(spec.get(field), kind):
                problems.append(f"tiers.tier2.{field} must be {kind.__name__}")
        if tier_backend(profile["tiers"].get("tier1", {})) != "llama":
            problems.append("tiers.tier2: a tier 2 shares tier 1's llama-server, so tier 1 must run on llama-server")
    return problems


def tier2_model(cfg: dict[str, str], profile: dict[str, Any]) -> str:
    """Tier 2's model file, or "" when the profile has no tier 2 or none is set: then nothing moves up."""
    if "tier2" not in profile["tiers"]:
        return ""
    return cfg.get("AEGIS_TIER2_MODEL") or profile["tiers"]["tier2"].get("model", "")


def model_path(cfg: dict[str, str], profile: dict[str, Any], tier: str) -> str:
    return cfg.get(f"AEGIS_{tier.upper()}_MODEL") or profile["tiers"][tier].get("model", "")


def tier_backend(spec: dict[str, Any]) -> str:
    return str(spec.get("backend", "llama"))


def vllm_tiers(profile: dict[str, Any]) -> list[str]:
    return [tier for tier in TIERS if tier_backend(profile["tiers"][tier]) == "vllm"]


def model_ready(model: str, backend: str) -> bool:
    """A GGUF file for llama-server; for vLLM, a folder `models get` finished (its manifest is written last)."""
    if not model:
        return False
    path = Path(model)
    return (path / MODEL_MANIFEST).is_file() if backend == "vllm" else path.is_file()


def entry_files(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """A catalog entry's files: one GGUF, a GGUF split into parts, or a folder of files (safetensors, config,
    tokenizer) for vLLM."""
    if "files" in entry:
        return [{**f, "repo": entry["repo"], "revision": entry["revision"]} for f in entry["files"]]
    if "parts" in entry:
        return [{**f, "repo": entry["repo"], "revision": entry["revision"]} for f in entry["parts"]]
    return [entry]


SPLIT_PART = re.compile(r"-\d{5}-of-\d{5}\.gguf$")  # llama.cpp's names for the parts of a split GGUF


def entry_target(entry: dict[str, Any], model_id: str, dest_dir: Path) -> Path:
    """What `models get` points .env at: a GGUF file; the first part of a split GGUF, in a folder named
    after the model (llama-server finds the other parts beside it); or a vLLM model's folder."""
    if "files" in entry:
        return dest_dir / model_id
    if "parts" in entry:
        first = Path(entry["parts"][0]["path"]).name
        return dest_dir / SPLIT_PART.sub("", first) / first
    return dest_dir / entry["path"]


def file_dest(entry: dict[str, Any], target: Path, file: dict[str, Any]) -> Path:
    """Where one of an entry's files goes, given its target."""
    if "files" in entry:
        return target / file["path"]
    if "parts" in entry:
        return target.parent / Path(file["path"]).name
    return target


def entry_size(entry: dict[str, Any]) -> int:
    return sum(f["size"] for f in entry_files(entry))


# -- models: detect the hardware, suggest a profile, fetch its model files --------------------


def load_catalog() -> dict[str, dict[str, Any]]:
    """config/models.toml: model files pinned by size and SHA-256."""
    return tomllib.loads(MODELS_FILE.read_text(encoding="utf-8"))["models"]


def load_auditor_catalog() -> dict[str, dict[str, Any]]:
    """config/models.toml's [auditor] models: a few files each, at a pinned revision."""
    return tomllib.loads(MODELS_FILE.read_text(encoding="utf-8")).get("auditor", {})


def auditor_folder(use: str) -> Path:
    """Where `models auditor` puts a model of this use: models/auditor/embeddings or models/auditor/nli."""
    return {"embeddings": EMBEDDINGS, "nli": NLI}[use]


def embeddings_installed() -> dict[str, Any] | None:
    """The embedding model in models/auditor/embeddings, if `models auditor` put a whole one there."""
    return auditor_installed("embeddings")


def auditor_installed(use: str) -> dict[str, Any] | None:
    """The model of this use under models/auditor, if `models auditor` put a whole one there."""
    folder = auditor_folder(use)
    manifest = folder / "model.json"
    if not manifest.is_file():
        return None
    try:
        info = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    files = info.get("files") if isinstance(info, dict) else None
    if not files or not all((folder / name).is_file() for name in files):
        return None
    return info


def gpu_vendor(name: str) -> str | None:
    lowered = name.lower()
    if "nvidia" in lowered or "geforce" in lowered or "quadro" in lowered or "rtx" in lowered:
        return "nvidia"
    if "amd" in lowered or "radeon" in lowered:
        return "amd"
    if "intel" in lowered and "arc" in lowered:
        return "intel"
    return None  # integrated Intel graphics and anything unknown: not a profile target


def parse_nvidia_smi(text: str) -> list[dict[str, Any]]:
    """`nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits` lines: name, MiB."""
    gpus = []
    for line in text.strip().splitlines():
        name, _, memory = line.rpartition(",")
        if name.strip() and memory.strip().isdigit():
            gpus.append({"vendor": "nvidia", "name": name.strip(), "memory_gb": round(int(memory) / 1024, 1)})
    return gpus


def parse_adapters(text: str) -> list[dict[str, Any]]:
    """`name|bytes` lines (Windows display-adapter registry, Linux sysfs): any vendor, memory if known."""
    gpus = []
    for line in text.strip().splitlines():
        name, _, size = line.partition("|")
        vendor = gpu_vendor(name)
        if vendor:
            memory = round(int(size) / 2**30, 1) if size.strip().isdigit() and int(size) > 0 else None
            gpus.append({"vendor": vendor, "name": name.strip(), "memory_gb": memory})
    return gpus


def detect_gpus() -> list[dict[str, Any]]:
    gpus: list[dict[str, Any]] = []
    if shutil.which("nvidia-smi"):
        query = ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]
        gpus += parse_nvidia_smi(subprocess.run(query, capture_output=True, text=True, check=False).stdout)
    if IS_WINDOWS:
        # The driver records each adapter's dedicated memory in the registry; WMI's AdapterRAM caps at 4 GB.
        script = (
            "Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\"
            "{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' -ErrorAction SilentlyContinue | "
            "ForEach-Object { \"$($_.DriverDesc)|$($_.'HardwareInformation.qwMemorySize')\" }"
        )
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=False
        ).stdout
    else:
        lines = []
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
            vram = card / "device" / "mem_info_vram_total"  # amdgpu
            label = card / "device" / "label"
            name = label.read_text().strip() if label.is_file() else ""
            if not name and shutil.which("lspci"):
                slot = (card / "device").resolve().name
                name = subprocess.run(["lspci", "-s", slot], capture_output=True, text=True, check=False).stdout
            lines.append(f"{name.strip()}|{vram.read_text().strip() if vram.is_file() else ''}")
        out = "\n".join(lines)
    seen = {g["name"] for g in gpus}  # nvidia-smi's reading wins over the registry's for the same card
    return gpus + [g for g in parse_adapters(out) if g["name"] not in seen]


def system_ram_gb() -> float:
    if IS_WINDOWS:
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("total", "avail", "page_total", "page_avail", "virt_total",
                                                   "virt_avail", "ext")
            ]  # fmt: skip

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined]
        return round(status.total / 2**30, 1)
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            return round(int(line.split()[1]) / 2**20, 1)
    return 0.0


def enough_ram(ram_gb: float, needed_gb: float) -> bool:
    """Whether a machine has the RAM a profile asks for. A 32 GB machine reports a little less than 32."""
    return ram_gb + 1 >= needed_gb


def suggest_profile(gpus: list[dict[str, Any]], ram_gb: float | None = None) -> tuple[str, str]:
    """The profile for the strongest supported GPU, and why. Memory thresholds sit between profile sizes.
    With `ram_gb`, a 12 GB NVIDIA card gets the 9B profile when there isn't the RAM for Qwen 4's experts."""
    ranked = sorted(gpus, key=lambda g: g["memory_gb"] or 0, reverse=True)
    for gpu in ranked:
        memory, vendor, name = gpu["memory_gb"], gpu["vendor"], gpu["name"]
        if memory is None:
            return "cpu-only", f"found {name}, but not how much memory it has; pick its profile by hand"
        if vendor == "nvidia":
            for limit, profile in ((7, None), (10, "nvidia-8gb"), (14, "nvidia-12gb"), (20, "nvidia-16gb")):
                if memory < limit:
                    if profile is None:
                        return "cpu-only", f"{name} has {memory} GB, less than the smallest GPU profile"
                    needed = load_profile(profile)["profile"].get("min_ram_gb") if ram_gb is not None else None
                    if profile == "nvidia-12gb" and needed and not enough_ram(ram_gb or 0.0, needed):
                        return "nvidia-12gb-9b", f"{name}, {memory} GB, with {ram_gb} GB of RAM (Qwen 4 needs {needed})"
                    return profile, f"{name}, {memory} GB"
            return "nvidia-24gb-plus", f"{name}, {memory} GB"
        if vendor == "amd":
            if memory >= 48:
                return "amd-unified-128gb", f"{name}, {memory} GB available to the GPU"
            if memory >= 20:
                return "amd-24gb", f"{name}, {memory} GB"
            if memory >= 14:
                return "amd-16gb", f"{name}, {memory} GB"
        if vendor == "intel":
            if memory >= 14:
                return "intel-arc-16gb", f"{name}, {memory} GB"
            if memory >= 10:
                return "intel-arc-12gb", f"{name}, {memory} GB"
    if ranked:
        return "cpu-only", "no supported GPU with enough memory for a GPU profile"
    return "cpu-only", "no supported GPU found"


def model_plan(profile: dict[str, Any], catalog: dict[str, dict[str, Any]], overrides: dict[str, str]) -> dict:
    """tier -> catalog entry id, from the profile's `download` keys and any --tier0/--tier1 overrides."""
    plan = {}
    for tier in TIERS:
        choice = overrides.get(tier) or profile["tiers"][tier].get("download")
        if not choice:
            die(f"profile {profile['profile']['name']} names no download for {tier}; pass --{tier} <id>")
        if choice not in catalog:
            die(f"{choice!r} is not in config/models.toml (see `python aegis.py models list`)")
        plan[tier] = choice
    return plan


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 22), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_model(entry: dict[str, Any], dest: Path, base_url: str = HUGGING_FACE) -> None:
    """Fetch one catalog file to `dest`, resuming a partial download, and refuse it unless size and SHA-256 match."""
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    have = 0
    if part.exists():
        with part.open("rb") as source:
            for chunk in iter(lambda: source.read(1 << 22), b""):
                digest.update(chunk)
                have += len(chunk)
    url = f"{base_url}/{entry['repo']}/resolve/{entry.get('revision', 'main')}/{entry['path']}"
    headers = {"User-Agent": f"aegis-local/{VERSION}"}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)
    started, shown = time.monotonic(), 0.0
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (https URL built from the catalog)
        if have and response.status != 206:  # the server ignored the range: start over
            digest, have = hashlib.sha256(), 0
        with part.open("ab" if have else "wb") as sink:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                sink.write(chunk)
                digest.update(chunk)
                have += len(chunk)
                now = time.monotonic()
                if now - shown >= 2 or have == entry["size"]:
                    shown = now
                    rate = have / max(now - started, 0.001) / 2**20
                    print(
                        f"\r    {have / 1e9:6.2f} of {entry['size'] / 1e9:.2f} GB  {rate:6.1f} MB/s",
                        end="",
                        flush=True,
                    )
    print()
    if have != entry["size"] or digest.hexdigest() != entry["sha256"]:
        part.unlink(missing_ok=True)
        die(f"{entry['path']}: the download doesn't match config/models.toml (size or SHA-256); nothing was kept")
    part.replace(dest)


def models_auditor(args: argparse.Namespace) -> int:
    """Download one of the writing auditor's models into models/auditor/<use> and check it."""
    catalog = load_auditor_catalog()
    use = getattr(args, "use", None) or "embeddings"
    model_id = args.model or next((k for k, v in catalog.items() if v.get("use") == use), None)
    if model_id not in catalog:
        die(f"{model_id!r} is not an auditor model in config/models.toml; there: {', '.join(catalog) or 'none'}")
    entry = catalog[model_id]
    use = entry.get("use", "")
    if use not in AUDITOR_USES:
        die(f"{model_id} is a {use!r} model; the auditor runs {' and '.join(AUDITOR_USES)} models")
    folder = auditor_folder(use)
    folder.mkdir(parents=True, exist_ok=True)
    plan = []
    for f in entry["files"]:
        dest = folder / Path(f["path"]).name
        present = dest.is_file() and dest.stat().st_size == f["size"]
        plan.append(({**f, "repo": entry["repo"], "revision": entry["revision"]}, dest, present))
    needed = sum(f["size"] for f, _, present in plan if not present)
    print(f"{entry['name']} from huggingface.co/{entry['repo']} at {entry['revision'][:12]} ({entry['license']})")
    print(f"  files go to {folder}; {needed / 1e6:.0f} MB to download")
    if needed and not args.yes:
        try:
            answer = input(f"download {needed / 1e6:.0f} MB? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
            print("nothing downloaded")
            return 1
    (folder / "model.json").unlink(missing_ok=True)  # not usable until every file checks out
    for f, dest, present in plan:
        if present:
            print(f"  checking {dest.name}")
            if sha256_of(dest) != f["sha256"]:
                die(f"{dest} has the right size but not the right SHA-256; move it aside and run again")
            continue
        print(f"  downloading {f['path']}")
        download_model(f, dest)
    manifest: dict[str, Any] = {"id": model_id, "name": entry["name"], "use": use}
    if use == "embeddings":
        manifest |= {"dimensions": entry["dimensions"], "query_prefix": entry.get("query_prefix", "")}
    else:
        manifest |= {"labels": entry["labels"]}
    manifest["files"] = [dest.name for _, dest, _ in plan]
    (folder / "model.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if use == "embeddings":
        print(
            "verified. The next `python aegis.py up` starts Qdrant and adds search by meaning to the writing auditor."
        )
    else:
        print("verified. After the next `python aegis.py up`, audit_draft checks cited chunks support their sentences.")
    return 0


def set_env_values(path: Path, values: dict[str, str]) -> None:
    """Set KEY=value lines in a .env file, keeping every other line (and comment) as it is."""
    text = path.read_bytes().decode("utf-8") if path.is_file() else ""
    newline = "\r\n" if "\r\n" in text else "\n"  # keep the file's own line endings
    lines = text.splitlines()
    pending = dict(values)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if key in pending and not line.lstrip().startswith("#"):
            lines[i] = f"{key}={pending.pop(key)}"
    lines += [f"{key}={value}" for key, value in pending.items()]
    path.write_bytes((newline.join(lines) + newline).encode("utf-8"))


def cmd_models(args: argparse.Namespace) -> int:
    catalog = load_catalog()
    if args.action == "list":
        print(f"{'id':26} {'size':>9}  {'license':11} measured  repository / file")
        for model_id, entry in catalog.items():
            mark = "yes" if entry.get("measured") else "-"
            if "files" in entry:
                where = f"{entry['repo']} ({len(entry['files'])} files, vLLM)"
            elif "parts" in entry:
                where = f"{entry['repo']}/{entry['parts'][0]['path']} ({len(entry['parts'])} parts)"
            else:
                where = f"{entry['repo']}/{entry['path']}"
            print(f"{model_id:26} {entry_size(entry) / 1e9:6.2f} GB  {entry['license']:11} {mark:9} {where}")
        return 0

    if args.action == "auditor":
        return models_auditor(args)

    cfg = settings()
    if args.action == "verify":
        # A GGUF is known by its file name (a split one by its first part's); a vLLM model by its folder,
        # which `models get` names after its id.
        by_file = {entry_target(entry, model_id, Path()).name: (model_id, entry) for model_id, entry in catalog.items()}
        bad = 0
        for tier in TIERS:
            configured = cfg.get(f"AEGIS_{tier.upper()}_MODEL", "")
            path = Path(configured) if configured else None
            if path is None or not path.exists():
                print(f"{tier}: no model file at {configured or '(unset in .env)'}")
                bad += 1
                continue
            known = by_file.get(path.name)
            if known is None:
                print(f"{tier}: {path.name} isn't in config/models.toml, so there is no hash to check it against")
                continue
            files = [(file_dest(known[1], path, f), f) for f in entry_files(known[1])]
            ok = all(
                where.is_file() and where.stat().st_size == f["size"] and sha256_of(where) == f["sha256"]
                for where, f in files
            )
            print(f"{tier}: {path.name} {'matches' if ok else 'DOES NOT MATCH'} {known[0]}")
            bad += 0 if ok else 1
        for use in AUDITOR_USES:
            info = auditor_installed(use)
            entry = load_auditor_catalog().get(info.get("id", "")) if info else None
            folder = auditor_folder(use)
            if info and entry:
                ok = all(
                    (folder / Path(f["path"]).name).stat().st_size == f["size"]
                    and sha256_of(folder / Path(f["path"]).name) == f["sha256"]
                    for f in entry["files"]
                )
                print(f"auditor {use}: {info['id']} {'matches' if ok else 'DOES NOT MATCH'} config/models.toml")
                bad += 0 if ok else 1
            elif info:
                print(f"auditor {use}: {info.get('id')} isn't in config/models.toml, so there is no hash to check")
        return 1 if bad else 0

    gpus, ram = detect_gpus(), system_ram_gb()
    suggested, reason = suggest_profile(gpus, ram)
    if args.action == "suggest":
        for gpu in gpus or [{"name": "none found", "memory_gb": None}]:
            memory = f"{gpu['memory_gb']} GB" if gpu.get("memory_gb") is not None else "memory unknown"
            print(f"GPU: {gpu['name']} ({memory})")
        print(f"RAM: {ram} GB")
        print(f"suggested profile: {suggested} ({reason})")
        profile = load_profile(suggested)
        for tier, model_id in model_plan(profile, catalog, {}).items():
            entry = catalog[model_id]
            print(f"  {tier}: {entry['name']}, {entry_size(entry) / 1e9:.2f} GB, {entry['license']}"
                  f"{', measured' if entry.get('measured') else ''}")  # fmt: skip
        current = cfg.get("AEGIS_PROFILE")
        if current and current != suggested:
            print(f"(.env currently sets AEGIS_PROFILE={current})")
        print(f"next: python aegis.py models get --profile {suggested}")
        return 0

    # get
    name = args.profile or cfg.get("AEGIS_PROFILE") or suggested
    profile = load_profile(name)
    plan = model_plan(profile, catalog, {"tier0": args.tier0, "tier1": args.tier1})
    if args.only:
        plan = {args.only: plan[args.only]}
    dest_dir = Path(args.dir).expanduser().resolve() if args.dir else MODELS_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    todo = []  # (tier, the path .env gets, [(file entry, where it goes, present)])
    print(f"profile {name}; files go to {dest_dir}")
    for tier, model_id in plan.items():
        entry = catalog[model_id]
        target = entry_target(entry, model_id, dest_dir)
        files = []
        for f in entry_files(entry):
            where = file_dest(entry, target, f)
            files.append((f, where, where.is_file() and where.stat().st_size == f["size"]))
        missing = sum(f["size"] for f, _, present in files if not present)
        note = f"{missing / 1e9:.2f} GB to download" if missing else "already there (will be checked)"
        print(f"  {tier}: {entry['name']} from huggingface.co/{entry['repo']} ({entry['license']}), {note}")
        todo.append((tier, model_id, target, files))
    # Both tiers may use the same file: fetch and check it once.
    unique = list({where: (f, where, present) for *_, files in todo for f, where, present in files}.values())
    needed = sum(f["size"] for f, _, present in unique if not present)
    free = shutil.disk_usage(dest_dir).free
    if needed > free:
        die(f"needs {needed / 1e9:.1f} GB, but {dest_dir} has {free / 1e9:.1f} GB free")
    if args.max_gb is not None and needed > args.max_gb * 1e9:
        die(f"this would download {needed / 1e9:.2f} GB, more than --max-gb {args.max_gb:g}; nothing downloaded")
    if needed and not args.yes:
        try:
            answer = input(f"download {needed / 1e9:.1f} GB? [y/N] ").strip().lower()
        except EOFError:  # no terminal to ask on: treat as "no"
            answer = ""
        if answer not in {"y", "yes"}:
            print("nothing downloaded")
            return 1
    for _, model_id, target, _ in todo:
        if "files" in catalog[model_id]:
            target.mkdir(parents=True, exist_ok=True)
            (target / MODEL_MANIFEST).unlink(missing_ok=True)  # not usable until every file checks out
    for entry, dest, present in unique:
        if present:
            print(f"  checking {dest.name}")
            if sha256_of(dest) == entry["sha256"]:
                continue
            die(f"{dest} has the right size but not the right SHA-256; move it aside and run again")
        print(f"  downloading {dest.name}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        download_model(entry, dest)
    for _, model_id, target, files in todo:
        if "files" in catalog[model_id]:
            manifest = {"id": model_id, "files": [f["path"] for f, _, _ in files]}
            (target / MODEL_MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    env_file = ROOT / ".env"
    if not env_file.is_file() and (ROOT / ".env.example").is_file():
        shutil.copyfile(ROOT / ".env.example", env_file)
    values = {f"AEGIS_{tier.upper()}_MODEL": target.as_posix() for tier, _, target, _ in todo}
    values["AEGIS_PROFILE"] = name
    set_env_values(env_file, values)
    print("verified, and .env now points at them:")
    for key, value in values.items():
        print(f"  {key}={value}")
    print("next: python aegis.py doctor")
    return 0


# -- container runtime -----------------------------------------------------------------------


def detect_runtime(cfg: dict[str, str]) -> str | None:
    wanted = cfg.get("AEGIS_RUNTIME", "auto") or "auto"
    candidates = ["docker", "podman"] if wanted == "auto" else [wanted]
    for name in candidates:
        if shutil.which(name):
            probe = subprocess.run([name, "compose", "version"], capture_output=True, text=True, check=False)
            if probe.returncode == 0:
                return name
    return None


def image_settings(pull: bool) -> dict[str, str]:
    """Image names for Compose: published release images, or ones built from this checkout."""
    return {"AEGIS_REGISTRY": REGISTRY, "AEGIS_VERSION": VERSION} if pull else {}


def config_hash() -> str:
    """Changes when a config file that containers mount does. Compose doesn't notice such a change itself, so a
    service would go on with the settings it started with."""
    digest = hashlib.sha256()
    folder = ROOT / "config"
    names = ("mcp-servers.yaml", "policy.yaml", "router.yaml", "web-sources.toml")
    for path in (*(folder / name for name in names), *sorted((folder / "modules").glob("*.toml"))):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def compose(
    runtime: str,
    *args: str,
    env: dict[str, str],
    capture: bool = False,
    text: bool = True,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[Any]:
    """Run compose with the image choice recorded by the last `up`, so later commands use the same images.

    With `text=False` captured output stays bytes, so line endings survive (text mode turns CRLF into LF)."""
    cmd = [runtime, "compose", "-f", str(COMPOSE_FILE), *args]
    full = {**os.environ, **read_env_file(IMAGES), "AEGIS_CONFIG_HASH": config_hash(), **env}
    return subprocess.run(cmd, env=full, cwd=ROOT, text=text, capture_output=capture, input=stdin, check=False)


def web_enabled(cfg: dict[str, str]) -> bool:
    """As the guard reads it (aegis_guard/upstream.py), so the two can't disagree."""
    return cfg.get("AEGIS_WEB_ENABLED", "").lower() in {"1", "true", "yes"}


def lean_enabled(cfg: dict[str, str]) -> bool:
    """As the guard reads it, like web_enabled."""
    return cfg.get("AEGIS_LEAN_ENABLED", "").lower() in {"1", "true", "yes"}


def is_local_address(address: str) -> bool:
    """Whether a server on this machine could listen on `address`."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((address, 0))
        except OSError:
            return False
    return True


def llama_bind_host(cfg: dict[str, str], runtime: str | None) -> str:
    if cfg.get("AEGIS_LLAMA_HOST"):
        return cfg["AEGIS_LLAMA_HOST"]
    if IS_WINDOWS or platform.system() == "Darwin":
        return "127.0.0.1"
    # Linux: containers reach the host through the bridge gateway, not loopback. Binding there
    # keeps llama-server reachable from the host and containers but not from the LAN.
    if runtime == "docker":
        probe = subprocess.run(
            ["docker", "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        gateway = probe.stdout.strip()
        if probe.returncode == 0 and gateway:
            # With Docker Desktop (WSL2 integration, for one) the bridge is inside its own VM, so this
            # machine doesn't have that address. There, containers reach this machine's loopback.
            return gateway if is_local_address(gateway) else "127.0.0.1"
    print("warning: could not determine the container bridge address; binding llama-server to 127.0.0.1.")
    print("         Containers may not reach it. Set AEGIS_LLAMA_HOST in .env (see docs/PLATFORMS.md).")
    return "127.0.0.1"


# -- llama-server processes ------------------------------------------------------------------


def llama_binary(cfg: dict[str, str]) -> str | None:
    explicit = cfg.get("AEGIS_LLAMA_SERVER")
    if explicit:
        return explicit if Path(explicit).is_file() else None
    return shutil.which("llama-server")


def llama_build(binary: str) -> int | None:
    """The build number `llama-server --version` prints: "version: 13150 (abc)", or "(build 13333, ...)"."""
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = out.stdout + out.stderr
    found = re.search(r"\(build (\d+)", text) or re.search(r"version:\s*(\d+)\b", text)
    return int(found.group(1)) if found else None


def sees_no_gpu(binary: str) -> bool:
    """Whether llama-server itself lists no GPU, as a CUDA build does when it can't load its runtime."""
    try:
        out = subprocess.run([binary, "--list-devices"], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    _, found, devices = (out.stdout + out.stderr).partition("Available devices:")
    return out.returncode == 0 and bool(found) and devices.strip() in ("", "(none)")


def pid_alive(pid: int) -> bool:
    if IS_WINDOWS:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False)
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def slot_args(spec: dict[str, Any]) -> list[str]:
    """One request at a time, unless the profile says otherwise.

    llama-server's default is several slots that share the context, so two requests that each fit could
    overflow it together, and both failed. With one slot the second waits, and each has all of it."""
    given = {str(a).split("=")[0] for a in spec.get("extra_args", [])}
    return [] if given & {"-np", "--parallel"} else ["--parallel", "1"]


def start_tier(binary: str, tier: str, spec: dict[str, Any], model: str, host: str) -> subprocess.Popen[bytes]:
    args = [
        binary,
        "-m",
        model,
        "-c",
        str(spec["ctx"]),
        "-ngl",
        str(spec["gpu_layers"]),
        "--host",
        host,
        "--port",
        str(spec["port"]),
        *slot_args(spec),
        # Token counters at /metrics, which the long-horizon eval (evals/goals.py) reads.
        "--metrics",
        *[str(a) for a in spec.get("extra_args", [])],
    ]
    return spawn(tier, args)


def spawn(tier: str, args: list[str]) -> subprocess.Popen[bytes]:
    """Start a tier's llama-server in the background, with its log in .aegis/logs and its pid in .aegis/run."""
    RUN.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    log = (LOGS / f"{tier}.log").open("ab")
    kwargs: dict[str, Any] = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if IS_WINDOWS:
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0x8)
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(args, **kwargs)
    (RUN / f"{tier}.pid").write_text(str(proc.pid), encoding="utf-8")
    return proc


def preset_lines(name: str, spec: dict[str, Any], model: str) -> list[str]:
    """One model's section of a llama-server presets file: its command line's options as `key = value`."""
    model = model.replace("\\", "/")  # llama-server reads either; the same on every OS, so a test can match it
    lines = [f"[{name}]", f"model = {model}", f"c = {spec['ctx']}", f"ngl = {spec['gpu_layers']}"]
    args = [str(a) for a in [*slot_args(spec), "--metrics", *spec.get("extra_args", [])]]
    i = 0
    while i < len(args):
        key = args[i].lstrip("-")
        value = args[i + 1] if i + 1 < len(args) and not args[i + 1].startswith("--") else None
        lines.append(f"{key} = {value if value is not None else 'true'}")
        i += 1 if value is None else 2
    return [*lines, ""]


def start_shared(
    binary: str, specs: dict[str, tuple[dict[str, Any], str]], host: str, port: int
) -> subprocess.Popen[bytes]:
    """Tier 1 and tier 2 in one llama-server that holds one model at a time and swaps them as requests ask
    for each (its router mode): both fit on the GPU only one after the other. The router names the model."""
    RUN.mkdir(parents=True, exist_ok=True)
    presets = RUN / "tier1-models.ini"
    lines = ["version = 1", ""]
    for name, (spec, model) in specs.items():
        lines += preset_lines(name, spec, model)
    presets.write_text("\n".join(lines), encoding="utf-8")
    args = [binary, "--models-preset", str(presets), "--models-max", "1", "--host", host, "--port", str(port)]
    return spawn("tier1", args)


def record_profile(name: str, left_running: bool) -> None:
    """Remember which profile the tiers were started with. A tier that was already running may
    belong to another profile, so then the record is kept only if it already names this one."""
    recorded = RUN_PROFILE.read_text(encoding="utf-8").strip() if RUN_PROFILE.is_file() else None
    if left_running and recorded != name:
        RUN_PROFILE.unlink(missing_ok=True)
        return
    RUN.mkdir(parents=True, exist_ok=True)
    RUN_PROFILE.write_text(name + "\n", encoding="utf-8")


def running_profile() -> str | None:
    """The profile the running tiers were started with, or None if `up` didn't start them all.

    A vLLM tier runs in its container, not as a process `up` started, so only llama-server tiers are checked."""
    if not RUN_PROFILE.is_file():
        return None
    name = RUN_PROFILE.read_text(encoding="utf-8").strip()
    on_vllm = vllm_tiers(load_profile(name)) if (PROFILES / f"{name}.toml").is_file() else []
    for tier in TIERS:
        if tier in on_vllm:
            continue
        try:
            pid = int((RUN / f"{tier}.pid").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        if not pid_alive(pid):
            return None
    return RUN_PROFILE.read_text(encoding="utf-8").strip() or None


def wait_healthy(host: str, port: int, timeout: float, proc: subprocess.Popen[bytes] | None = None) -> bool:
    """Wait for llama-server to answer; give up at once if `proc`, the server we started, has exited."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=3) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(2)
    return False


def stop_tier(pid_file: Path, wait: float = 0) -> None:
    """Stop the llama-server `up` recorded in pid_file, if it is still running. With wait, give it that many
    seconds to exit, so the GPU memory it held is free for whatever starts next."""
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if pid and pid_alive(pid):
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        else:
            os.kill(pid, signal.SIGTERM)
        print(f"stopped {pid_file.stem} (pid {pid})")
        deadline = time.monotonic() + wait
        while pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.5)
    pid_file.unlink(missing_ok=True)


def stop_tiers() -> None:
    for pid_file in sorted(RUN.glob("*.pid")) if RUN.is_dir() else []:
        stop_tier(pid_file)
    RUN_PROFILE.unlink(missing_ok=True)


# -- commands --------------------------------------------------------------------------------


def docker_has_nvidia(runtime: str) -> bool:
    """Whether containers can be given the NVIDIA GPU (Docker's nvidia runtime, as Docker Desktop and the
    NVIDIA Container Toolkit set up)."""
    try:
        out = subprocess.run(
            [runtime, "info", "--format", "{{json .Runtimes}}"], capture_output=True, text=True, timeout=30, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "nvidia" in out


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = settings()
    failures = 0
    print(f"Aegis-Local doctor ({platform.system()} {platform.release()}, Python {platform.python_version()})")

    ok = sys.version_info >= (3, 11)
    say("ok" if ok else "FAIL", f"Python {platform.python_version()} (3.11+ required)")
    failures += not ok

    say(
        "ok" if (ROOT / ".env").is_file() else "warn",
        ".env present" if (ROOT / ".env").is_file() else "no .env; copy .env.example to .env",
    )

    runtime = detect_runtime(cfg)
    say("ok" if runtime else "FAIL", f"container runtime: {runtime or 'docker or podman with compose not found'}")
    failures += runtime is None

    binary = llama_binary(cfg)
    say("ok" if binary else "FAIL", f"llama-server: {binary or 'not found (set AEGIS_LLAMA_SERVER or add it to PATH)'}")
    failures += binary is None

    name = args.profile or cfg.get("AEGIS_PROFILE") or "cpu-only"
    if not (args.profile or cfg.get("AEGIS_PROFILE")):
        say("warn", "no AEGIS_PROFILE in .env, so using cpu-only; `python aegis.py models suggest` picks one")
    profile = load_profile(name)
    problems = validate_profile(profile)
    say(
        "ok" if not problems else "FAIL",
        f"profile {name}: backend {profile.get('backend', {}).get(os_key(), '?')} on {os_key()}",
    )
    for problem in problems:
        say("", problem)
    failures += bool(problems)
    if binary and not problems and profile["backend"][os_key()] != "cpu" and sees_no_gpu(binary):
        say("warn", "llama-server lists no GPU, so it would run on the CPU; a CUDA build also needs its runtime files")
    needed_build = profile.get("profile", {}).get("min_llama_build")
    if binary and needed_build:
        build = llama_build(binary)
        if build is None:
            say("warn", f"llama-server: couldn't read its build number; {name} needs build {needed_build} or later")
        else:
            ok = build >= needed_build
            say("ok" if ok else "FAIL", f"llama-server build {build} ({name} needs {needed_build} or later)")
            failures += not ok
    needed_ram = profile.get("profile", {}).get("min_ram_gb")
    if needed_ram:
        ram = system_ram_gb()
        ok = enough_ram(ram, needed_ram)
        hint = "" if ok else "; `python aegis.py models suggest` picks a profile for this machine"
        say("ok" if ok else "FAIL", f"RAM: {ram} GB ({name} needs {needed_ram}){hint}")
        failures += not ok

    if not problems:
        catalog = load_catalog()
        host = None  # where `up` would bind llama-server: the bridge address on Linux with Docker Engine
        for tier in TIERS:
            backend = tier_backend(profile["tiers"][tier])
            model = model_path(cfg, profile, tier)
            exists = model_ready(model, backend)
            label = model or f"not set (AEGIS_{tier.upper()}_MODEL)"
            say(
                "ok" if exists else "FAIL", f"{tier} model ({'vLLM' if backend == 'vllm' else 'llama-server'}): {label}"
            )
            failures += not exists
            named = profile["tiers"][tier].get("download")
            entry = catalog.get(named) if named else None
            if exists and entry and Path(model).name != entry_target(entry, named, Path()).name:
                say("info", f"{tier}: the profile names {entry['name']}; `python aegis.py models get` fetches it")
            if backend == "vllm":
                gpu = runtime is not None and docker_has_nvidia(runtime)
                say(
                    "ok" if gpu else "FAIL",
                    f"{tier}: the container runtime {'has' if gpu else 'lacks'} NVIDIA GPU support",
                )
                failures += not gpu
                continue
            port = profile["tiers"][tier]["port"]
            host = host or llama_bind_host(cfg, runtime)
            if port_in_use(host, port):
                say("warn", f"port {port} for {tier} is already in use on {host}")

    for port, what in ((4000, "router"), (4100, "guard")):
        if port_in_use("127.0.0.1", port):
            say("warn", f"port {port} ({what}) is in use (fine if the stack is already up)")

    say(
        "ok" if TOKENS.is_file() else "info",
        "guard tokens generated" if TOKENS.is_file() else "guard tokens will be generated on first `up`",
    )
    print("ready" if failures == 0 else f"{failures} problem(s) found")
    return 0 if failures == 0 else 1


def cmd_profiles(args: argparse.Namespace) -> int:
    bad = 0
    print(f"{'profile':<20} {'vendor':<8} {'vram':>5}  {'backend (' + os_key() + ')':<18} tested")
    for name in list_profiles():
        profile = load_profile(name)
        problems = validate_profile(profile)
        bad += bool(problems)
        meta = profile.get("profile", {})
        backend = profile.get("backend", {}).get(os_key(), "?")
        flag = "yes" if meta.get("tested") else "no"
        print(f"{name:<20} {meta.get('vendor', '?'):<8} {meta.get('vram_gb', '?'):>5}  {backend:<18} {flag}")
        for problem in problems:
            print(f"    invalid: {problem}")
    return 1 if bad else 0


def cmd_up(args: argparse.Namespace) -> int:
    cfg = settings()
    tokens = ensure_tokens()
    runtime = detect_runtime(cfg)
    if runtime is None:
        die("no container runtime with compose support found (Docker or Podman)")
    name = args.profile or cfg.get("AEGIS_PROFILE") or "cpu-only"
    profile = load_profile(name)
    if problems := validate_profile(profile):
        die(f"profile {name} is invalid: " + "; ".join(problems))

    host = llama_bind_host(cfg, runtime)
    env = {**tokens}
    passed = ("AEGIS_VAULT_PATH", "AEGIS_GITHUB_ENABLED", "GITHUB_PAT", "AEGIS_WEB_ENABLED", "AEGIS_WEB_CONTACT")
    for key in passed:
        if cfg.get(key):
            env[key] = cfg[key]
    compose_profiles = ["web"] if web_enabled(cfg) else []
    modules = [read_module(name) for name in wanted_modules(cfg)]
    compose_profiles += [m["workers"]["compose_profile"] for m in modules]
    module_tier1 = next((m for m in modules if name in m.get("model", {})), None)
    AUDITOR_MODELS.mkdir(parents=True, exist_ok=True)  # mounted read-only into the writing auditor
    if embeddings_installed() and any(m["workers"].get("with_embeddings") for m in modules):
        # Qdrant holds the writing auditor's vectors; it runs only when there's a model to make them.
        compose_profiles.append("embeddings")
        env["AEGIS_QDRANT_KEY"] = ensure_secret("AEGIS_QDRANT_KEY")
    on_vllm = vllm_tiers(profile)
    for tier in TIERS:
        env[f"AEGIS_{tier.upper()}_URL"] = f"http://host.docker.internal:{profile['tiers'][tier]['port']}/v1"
    strong = tier2_model(cfg, profile)
    if strong and not Path(strong).is_file():
        die(f"tier2 model file not found: {strong}; set AEGIS_TIER2_MODEL in .env, or leave it empty for no tier 2")
    if strong:
        # Tier 2 is served by tier 1's llama-server; the router asks the guard which one each chat is on.
        env |= {"AEGIS_TIER2_URL": env["AEGIS_TIER1_URL"], "AEGIS_TIER2_ENABLED": "true"}
        env["AEGIS_ROUTER_TOKEN"] = ensure_secret("AEGIS_ROUTER_TOKEN")
    for tier in on_vllm:
        env[f"AEGIS_{tier.upper()}_URL"] = VLLM_URL
    if on_vllm and not args.no_inference:
        spec = profile["tiers"][on_vllm[0]]
        model = model_path(cfg, profile, on_vllm[0])
        if not model_ready(model, "vllm"):
            die(f"{on_vllm[0]} model folder not ready: {model or '(unset)'}; run `python aegis.py models get`")
        for tier in on_vllm:
            # A llama-server `up` started for this tier under a llama.cpp profile would hold the GPU vLLM needs.
            # Windows can spill GPU memory into RAM and get by; Linux can't, and vLLM stops out of memory.
            stop_tier(RUN / f"{tier}.pid", wait=60)
        compose_profiles.append("vllm")
        env |= {
            "AEGIS_VLLM_MODEL": Path(model).as_posix(),
            "AEGIS_VLLM_CTX": str(spec["ctx"]),
            "AEGIS_VLLM_GPU_MEMORY": str(spec["gpu_memory"]),
            "AEGIS_VLLM_MAX_SEQS": str(spec["max_seqs"]),
        }
    elif not args.no_inference:
        # A vLLM tier from another profile would hold the GPU llama-server is about to use.
        compose(runtime, "--profile", "vllm", "rm", "--stop", "--force", VLLM_SERVICE, env=env, capture=True)
    if compose_profiles:
        env["COMPOSE_PROFILES"] = ",".join(compose_profiles)

    if not args.no_inference:
        binary = llama_binary(cfg)
        if binary is None:
            die("llama-server not found; set AEGIS_LLAMA_SERVER in .env")
        started: dict[str, subprocess.Popen[bytes]] = {}
        left = []
        for tier in TIERS:
            spec = profile["tiers"][tier]
            if tier in on_vllm:
                continue  # its container starts with the stack below
            model = model_path(cfg, profile, tier)
            if tier == "tier1" and module_tier1:
                spec, model = module_model(cfg, profile, module_tier1)
            if not model or not Path(model).is_file():
                die(f"{tier} model file not found: {model or '(unset)'}; set AEGIS_{tier.upper()}_MODEL in .env")
            if port_in_use(host, spec["port"]):
                print(f"{tier}: something is already listening on {host}:{spec['port']}; leaving it")
                left.append(tier)
                continue
            if tier == "tier1" and strong:
                shared = {"tier1": (spec, model), "tier2": (profile["tiers"]["tier2"], strong)}
                started[tier] = proc = start_shared(binary, shared, host, spec["port"])
                print(f"tier2: {Path(strong).name}, in tier 1's llama-server; it swaps in for chats that fail often")
            else:
                started[tier] = proc = start_tier(binary, tier, spec, model, host)
            where = f"{host}:{spec['port']}"
            print(f"{tier}: starting llama-server (pid {proc.pid}) on {where}; log in .aegis/logs/{tier}.log")
        if started:
            record_profile(name, left_running=bool(left))
        for tier in TIERS:
            if tier in on_vllm:
                continue
            port = profile["tiers"][tier]["port"]
            proc = started.get(tier)
            if not wait_healthy(host, port, args.timeout, proc):
                if proc is not None and proc.poll() is not None:
                    die(f"{tier}: llama-server exited (code {proc.returncode}); see .aegis/logs/{tier}.log")
                die(f"{tier} did not become healthy within {args.timeout:.0f}s; see .aegis/logs/{tier}.log")
            print(f"{tier}: healthy")

    images = image_settings(args.pull)
    STATE.mkdir(parents=True, exist_ok=True)
    IMAGES.write_text("".join(f"{k}={v}\n" for k, v in images.items()), encoding="utf-8")
    env.update(images)
    if args.pull:
        print(f"using published images {REGISTRY}/*:{VERSION} (verify them with cosign; see SECURITY.md)")
        if compose(runtime, "pull", "--ignore-buildable", env=env).returncode != 0:
            die("could not pull the release images")
        up_args = ["up", "-d", "--no-build"]
    else:
        up_args = ["up", "-d"] + ([] if args.no_build else ["--build"])
    if not web_enabled(cfg):
        # It may be running from when it was on: Compose leaves services of an inactive profile alone.
        compose(runtime, "--profile", "web", "rm", "--stop", "--force", *WEB_SERVICES, env=env, capture=True)
    if "embeddings" not in compose_profiles:
        compose(runtime, "--profile", "embeddings", "rm", "--stop", "--force", "qdrant", env=env, capture=True)
    for unwanted in manifests():
        if (profile_of := unwanted["workers"]["compose_profile"]) not in compose_profiles:
            services = unwanted["workers"]["services"]
            compose(runtime, "--profile", profile_of, "rm", "--stop", "--force", *services, env=env, capture=True)
    # --wait returns once every container's health check passes, so the stack is usable on return.
    # vLLM loads the model and compiles for this GPU on start: minutes, the first time.
    wait = str(int(max(args.timeout, 900))) if "vllm" in compose_profiles else "180"
    if "vllm" in compose_profiles:
        print(f"{on_vllm[0]}: starting vLLM in the {VLLM_SERVICE} container; up to {wait}s for it to load")
    if compose(runtime, *up_args, "--wait", "--wait-timeout", wait, env=env).returncode != 0:
        hint = f"; `docker compose logs {VLLM_SERVICE}` for vLLM" if "vllm" in compose_profiles else ""
        die(f"container stack failed to start or become healthy; see `docker compose logs`{hint}")
    in_step = sync_modules(modules)
    print(f"router: {ROUTER}/v1    guard: {GUARD}/mcp")
    print("next: python aegis.py opencode   (or run `python aegis.py env` and start opencode yourself)")
    return 0 if in_step else 1


def cmd_down(args: argparse.Namespace) -> int:
    cfg = settings()
    runtime = detect_runtime(cfg)
    if runtime:
        # The shipped ones by name too, so a manifest that can't be read any more doesn't leave its workers running.
        names = {"web", "embeddings", "vllm", "workbench", "lean"}
        names |= {module["workers"]["compose_profile"] for module in manifests()}
        compose(
            runtime,
            *(part for name in sorted(names) for part in ("--profile", name)),
            "down",
            env=read_env_file(TOKENS),
        )
    MODULES_LOADED.unlink(missing_ok=True)
    stop_tiers()
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = settings()
    for pid_file in sorted(RUN.glob("*.pid")) if RUN.is_dir() else []:
        pid = int(pid_file.read_text(encoding="utf-8").strip() or 0)
        print(f"{pid_file.stem}: pid {pid} {'running' if pid_alive(pid) else 'not running'}")
    for label, url, token in (
        ("router", f"{ROUTER}/status", None),
        ("guard", f"{GUARD}/status", cfg.get("AEGIS_ADMIN_TOKEN")),
    ):
        try:
            print(f"{label}: " + json.dumps(http_json(url, token=token), indent=2))
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            print(f"{label}: unreachable ({exc})")
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    """What the web reader looked up, newest last."""
    cfg = settings()
    runtime = detect_runtime(cfg) or die("no container runtime found")
    out = compose(
        runtime, "--profile", "web", "logs", "--no-log-prefix", "--timestamps", "web-reader", env={}, capture=True
    )
    rows = [line for line in out.stdout.splitlines() if " web " in line]
    print("\n".join(rows[-args.last :]) or "no lookups since the web reader started")
    return 0


def _admin(path: str, method: str = "GET", body: Any = None, timeout: float = 5.0) -> Any:
    token = settings().get("AEGIS_ADMIN_TOKEN")
    if not token:
        die("no admin token; has the stack been started with `python aegis.py up`?")
    try:
        return http_json(f"{GUARD}{path}", method=method, token=token, body=body, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if path.startswith(("/admin/goals", "/admin/modules", "/admin/policy", "/admin/trace")):
            try:
                message = json.loads(exc.read() or b"{}").get("error")
            except ValueError:
                message = None
            older = "; `python aegis.py up` rebuilds an older guard" if exc.code == 404 else ""
            die(message or f"guard returned HTTP {exc.code} for {path}{older}")
        if exc.code in (404, 409) and path.startswith("/admin/approvals/"):
            approval_id = path.split("/")[3]
            try:
                body = json.loads(exc.read() or b"{}")
            except ValueError:
                body = {}
            if body.get("status") == "expired":
                die(f"{approval_id} expired: {body.get('note') or 'its chat is gone'}. The agent can ask again")
            if body.get("status"):
                die(f"{approval_id} is no longer waiting: it was {body['status']}")
            die(f"no waiting call has the ID {approval_id!r}; `python aegis.py pending` lists them")
        die(f"guard returned HTTP {exc.code} for {path}")
    except urllib.error.URLError as exc:
        die(f"guard unreachable: {exc}")


def waited(seconds: float) -> str:
    """How long a held call has waited, in words."""
    if seconds < 60:
        return "under a minute"
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h {int(seconds % 3600 // 60)} min"
    return f"{int(seconds // 86400)} days"


MATHLIB_GB = 7.3  # what Mathlib takes in the volume once fetched and unpacked, measured at v4.36.0


def cmd_lean(args: argparse.Namespace) -> int:
    """The Lean 4 worker: on or off, Mathlib for it, and what it has."""
    env_file = ROOT / ".env"
    if args.action in {"enable", "disable"}:
        if not env_file.is_file() and (ROOT / ".env.example").is_file():
            shutil.copyfile(ROOT / ".env.example", env_file)
        on = args.action == "enable"
        set_env_values(env_file, {"AEGIS_LEAN_ENABLED": "true" if on else "false"})
        then = "loads the Lean module (its image is about 4.5 GB)." if on else "unloads it. Mathlib stays."
        print(f"AEGIS_LEAN_ENABLED={'true' if on else 'false'} in .env; `python aegis.py up` {then}")
        return 0
    cfg = settings()
    runtime = detect_runtime(cfg)
    if runtime is None:
        die("no container runtime with compose support found (Docker or Podman)")
    env = {**read_env_file(TOKENS), **image_settings(False)}
    if args.action == "status":
        print(f"Lean worker: {'on' if lean_enabled(cfg) else 'off'} (AEGIS_LEAN_ENABLED in .env)")
        probe = (
            "import json, leancore, os; "
            "print(json.dumps({'lean': os.environ.get('AEGIS_LEAN_VERSION'), 'mathlib': leancore.mathlib_info()}))"
        )
        found = compose(runtime, "--profile", "lean", "run", "--rm", "--no-deps", "-T", "--entrypoint", "python",
                        "lean-worker", "-c", probe, env=env, capture=True)  # fmt: skip
        if found.returncode != 0:
            print("could not run the Lean worker's image; `python aegis.py up` builds it once Lean is enabled")
            return found.returncode
        print(found.stdout.strip().splitlines()[-1])
        return 0
    # mathlib
    print("Mathlib, at the tag matching the worker's Lean, from github.com/leanprover-community/mathlib4 and")
    print(f"Mathlib's cache of compiled files: about {MATHLIB_GB} GB, into the lean-mathlib volume.")
    if not args.yes:
        try:
            answer = input(f"download about {MATHLIB_GB} GB? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
            print("nothing downloaded")
            return 1
    if not args.no_build and compose(runtime, "--profile", "lean", "build", "lean-worker", env=env).returncode != 0:
        die("could not build the Lean worker's image")
    result = compose(runtime, "--profile", "lean-prepare", "run", "--rm", "--no-deps", "-T", "lean-prepare", env=env)
    if result.returncode == 0 and not lean_enabled(cfg):
        print("next: python aegis.py lean enable, then python aegis.py up")
    return result.returncode


# -- modules ---------------------------------------------------------------------------------


def read_module(name: str) -> dict[str, Any]:
    import aegis_modules

    path = MODULES / f"{name}.toml"
    if not aegis_modules.NAME.fullmatch(name) or not path.is_file():
        die(f"no module {name!r}; `python aegis.py module list` shows them")
    try:
        return aegis_modules.read(path, list_profiles())
    except ValueError as exc:
        die(str(exc))


def manifests() -> list[dict[str, Any]]:
    """Every manifest that can be read; one that can't be is named and left out."""
    import aegis_modules

    found = []
    for path in sorted(MODULES.glob("*.toml")):
        try:
            found.append(aegis_modules.read(path, list_profiles()))
        except ValueError as exc:
            print(f"module {path.stem} is left out: {exc}")
    return found


def default_modules(cfg: dict[str, str]) -> set[str]:
    """What `up` loads when nobody has said otherwise since the last `down`."""
    return {"workbench", *(["lean"] if lean_enabled(cfg) else [])}


def module_changes() -> tuple[set[str], set[str]]:
    """What was loaded, and unloaded, by hand since the last `down`."""
    try:
        saved = json.loads(MODULES_LOADED.read_text(encoding="utf-8"))
        return set(saved["loaded"]), set(saved["unloaded"])
    except (OSError, ValueError, KeyError, TypeError):
        return set(), set()


def wanted_modules(cfg: dict[str, str]) -> list[str]:
    loaded, unloaded = module_changes()
    return sorted((default_modules(cfg) | loaded) - unloaded)


def remember_module(cfg: dict[str, str], name: str, on: bool) -> None:
    """Keep only what differs from the defaults, so `lean disable` still turns off a Lean that .env turned on."""
    loaded, unloaded = module_changes()
    loaded.discard(name)
    unloaded.discard(name)
    if on != (name in default_modules(cfg)):
        (loaded if on else unloaded).add(name)
    MODULES_LOADED.parent.mkdir(parents=True, exist_ok=True)
    changes = {"loaded": sorted(loaded), "unloaded": sorted(unloaded)}
    MODULES_LOADED.write_text(json.dumps(changes), encoding="utf-8")


def module_model(cfg: dict[str, str], profile: dict[str, Any], module: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The module's llama-server settings, on tier 1's port, and its model file."""
    spec = {**module["model"][profile["profile"]["name"]], "port": profile["tiers"]["tier1"]["port"]}
    key = "AEGIS_MODULE_" + module["module"]["name"].upper().replace("-", "_") + "_MODEL"
    return spec, cfg.get(key) or spec.get("model", "")


def module_services(module: dict[str, Any], env: dict[str, str]) -> tuple[list[str], list[str]]:
    """The Compose flags and services a module's workers need here; adds what they need to `env`."""
    workers = module["workers"]
    flags, services = ["--profile", workers["compose_profile"]], [*workers["services"]]
    if embeddings_installed() and workers.get("with_embeddings"):
        flags += ["--profile", "embeddings"]
        services += workers["with_embeddings"]
        env["AEGIS_QDRANT_KEY"] = ensure_secret("AEGIS_QDRANT_KEY")
    return flags, services


def admin_api_problem(token: str | None) -> str | None:
    """Why this launcher can't drive the running guard, if the two speak different admin APIs."""
    import aegis_modules

    try:
        speaks = http_json(f"{GUARD}/admin/version", token=token)["contracts"]["admin"]
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return f"the guard returned HTTP {exc.code} for /admin/version"
        speaks = "a version from before 0.7"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"the guard didn't say which admin API it speaks ({exc})"
    if speaks == aegis_modules.ADMIN_API:
        return None
    return (
        f"the running guard speaks admin API {speaks}, and this launcher {aegis_modules.ADMIN_API}; "
        "`python aegis.py up` rebuilds the guard"
    )


def sync_modules(modules: list[dict[str, Any]]) -> bool:
    """After `up`, have the guard offer these modules' tools and no others: its volume still has the last ones it
    had. False, with the reason printed, when it can't."""
    token = settings().get("AEGIS_ADMIN_TOKEN")
    wanted = {m["module"]["name"] for m in modules}
    if problem := admin_api_problem(token):
        print(f"modules: {problem}")
        return False
    try:
        there = {m["name"] for m in http_json(f"{GUARD}/admin/modules", token=token)["loaded"]}
    except (OSError, ValueError, KeyError) as exc:
        print(f"modules: the guard didn't say what is loaded ({exc}); see `python aegis.py module status`")
        return False
    in_step = True
    # One that is there already is left alone: loading it again would end the approvals waiting for its tools.
    changes = [(name, "unload?wait=0") for name in sorted(there - wanted)]
    for name, action in [*changes, *((name, "load") for name in sorted(wanted - there))]:
        try:
            http_json(f"{GUARD}/admin/modules/{name}/{action}", method="POST", token=token, timeout=60)
        except (OSError, ValueError) as exc:
            why = str(exc)
            if isinstance(exc, urllib.error.HTTPError):
                with contextlib.suppress(OSError, ValueError, AttributeError):
                    why = json.loads(exc.read()).get("error") or why
            print(f"module {name}: could not {action.partition('?')[0]} it: {why}")
            in_step = False
    if in_step:
        print(f"modules: {', '.join(sorted(wanted)) or 'none'}")
    return in_step


def tier1_busy(host: str, port: int) -> int:
    """How many requests tier 1's llama-server is running or has waiting. A server that is gone has none."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/metrics", timeout=5) as page:
            text = page.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        die(f"tier 1 doesn't report whether it's busy (HTTP {exc.code}); start it with `python aegis.py up`")
    except OSError:
        return 0
    counts = re.findall(r"^llamacpp:requests_(?:processing|deferred)\s+([\d.e+]+)", text, re.M)
    if not counts:
        die("tier 1's metrics don't say whether it's busy; it wasn't touched")
    return int(sum(float(count) for count in counts))


def wait_idle(host: str, port: int, wait: float) -> None:
    deadline = time.monotonic() + wait
    while busy := tier1_busy(host, port):
        if time.monotonic() >= deadline:
            die(f"tier 1 still has {busy} request(s) after {wait:g}s; it wasn't swapped")
        time.sleep(0.5)


def swap_tier1(binary: str, spec: dict[str, Any], model: str, host: str, timeout: float) -> float:
    """Put another model in tier 1's place; wait_idle comes first. Returns the seconds it was away."""
    began = time.monotonic()
    stop_tier(RUN / "tier1.pid", wait=60)
    if port_in_use(host, spec["port"]):
        die(f"port {spec['port']} is still in use, by a server `up` didn't start; nothing was started")
    proc = start_tier(binary, "tier1", spec, model, host)
    if not wait_healthy(host, spec["port"], timeout, proc):
        stop_tier(RUN / "tier1.pid", wait=60)
        die(f"{Path(model).name} didn't start; see .aegis/logs/tier1.log")
    return time.monotonic() - began


def card_used_gb() -> float | None:
    """GPU memory in use on the first NVIDIA card, by everything."""
    query = ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
    try:
        out = subprocess.run(query, capture_output=True, text=True, timeout=15, check=True).stdout
        return int(out.splitlines()[0]) / 1024
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def measure_model(host: str, port: int) -> None:
    """Print the card's use with the module's model loaded and after it has answered once."""
    body = {"prompt": "Count from one to twenty in words.", "max_tokens": 64}
    seen = [card_used_gb()]
    http_json(f"http://{host}:{port}/v1/completions", method="POST", body=body, timeout=120)
    seen.append(card_used_gb())
    peak = max((gb for gb in seen if gb is not None), default=None)
    print(f"peak_vram_gb = {peak:.1f}" if peak else "no nvidia-smi: read the card's use from its own tool")


def check_module(cfg: dict[str, str], runtime: str, manifest: str, events: str | None, build: bool) -> bool:
    """The conformance suite (K6) on one manifest: a name, or a file. Its workers and a guard run in a Compose
    project of their own, with new tokens and empty volumes, so a stack that is running isn't touched."""
    import aegis_modules

    path = (Path(manifest) if manifest.endswith(".toml") else MODULES / f"{manifest}.toml").resolve()
    print(f"{path.stem}: manifest and containers")
    try:
        module = aegis_modules.read(path, list_profiles())
    except ValueError as exc:
        print(f"  [FAIL] {exc}")
        return False
    print(f"  [ ok ] the manifest is in format {aegis_modules.FORMAT}")
    env = {k: v for k, v in cfg.items() if k.startswith("AEGIS_")}
    env |= {name: secrets.token_urlsafe(32) for name in ("AEGIS_CLIENT_TOKEN", "AEGIS_ADMIN_TOKEN")}
    env |= {"AEGIS_ROUTER_TOKEN": "", "GITHUB_PAT": "", "AEGIS_GITHUB_ENABLED": "false", "AEGIS_WEB_ENABLED": "false"}
    env["AEGIS_VAULT_PATH"] = "./vault-example"
    flags, services = module_services(module, env)
    shown = compose(runtime, "--profile", "*", "config", "--format", "json", env=env, capture=True)
    try:
        config = json.loads(shown.stdout) if shown.returncode == 0 else None
    except ValueError:
        config = None
    if config is None:
        print(f"  [FAIL] `{runtime} compose config` didn't answer in JSON: {shown.stderr.strip()[-300:]}")
        return False
    if problems := aegis_modules.container_problems(module, config):
        print("\n".join(f"  [FAIL] {problem}" for problem in problems))
        return False
    print("  [ ok ] its containers are confined, and only the guard reaches them")
    # The guard joins the module's networks and no others: Docker has addresses for only about thirty.
    reach = sorted({n for name in module["workers"]["services"] for n in config["services"][name]["networks"]})
    CHECKS.mkdir(parents=True, exist_ok=True)
    only = CHECKS / f"{path.stem}.yml"
    only.write_text(f"services:\n  mcp-guard-proxy:\n    networks: !override {json.dumps(reach)}\n", encoding="utf-8")
    project = ["-f", str(only), "-p", f"aegis-check-{path.stem}", *flags]
    try:
        up = [*project, "up", "-d", "--no-deps", "--wait", "--wait-timeout", "180", "--quiet-pull"]
        started = compose(runtime, *up, "--build" if build else "--no-build", *services, env=env, capture=True)
        if started.returncode != 0:
            print(
                f"  [FAIL] its workers didn't start (--build builds a missing image): {started.stderr.strip()[-600:]}"
            )
            return False
        print("  [ ok ] its workers start and are healthy")
        if build and compose(runtime, *project, "build", "-q", "mcp-guard-proxy", env=env).returncode != 0:
            print("  [FAIL] the guard's image didn't build")
            return False
        suite = ["run", "--rm", "--no-deps", "-T", "-v", f"{path.parent}:/check:ro", "-e", "AEGIS_MODULES=/check"]
        suite += ["mcp-guard-proxy", "python", "-m", "aegis_guard.conformance", path.stem]
        suite += ["--events"] if events is not None else []
        ran = compose(runtime, *project, *suite, env=env, stdin=events or "", capture=True)
        print(ran.stdout.rstrip())
        if ran.returncode != 0 and "[FAIL]" not in ran.stdout:
            print(f"  [FAIL] the suite didn't finish (--build updates the guard's image): {ran.stderr.strip()[-600:]}")
        return ran.returncode == 0
    finally:
        gone = compose(runtime, *project, "down", "-v", "--remove-orphans", env=env, capture=True)
        if gone.returncode != 0:
            print(f"couldn't remove the project aegis-check-{path.stem}: {gone.stderr.strip()[-300:]}")


def cmd_module_check(args: argparse.Namespace) -> int:
    cfg = settings()
    runtime = detect_runtime(cfg) or die("no container runtime with compose support found (Docker or Podman)")
    chosen = args.manifest or sorted(path.stem for path in MODULES.glob("*.toml"))
    events = None
    if args.events:
        if len(chosen) != 1:
            die("--events goes with one manifest")
        try:
            events = Path(args.events).read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            die(f"can't read {args.events}: {exc}")
    passed = {name: check_module(cfg, runtime, name, events, args.build) for name in chosen}
    for name, ok in passed.items():
        print(f"{name}: {'conforms' if ok else 'does NOT conform'}")
    return 0 if all(passed.values()) else 1


def cmd_module(args: argparse.Namespace) -> int:
    """Start or stop a module while the guard and router run (docs/design/modules.md)."""
    import aegis_modules

    cfg = settings()
    names = wanted_modules(cfg)
    if args.action == "list":
        for module in manifests():
            name = module["module"]["name"]
            print(f"{name:12} {'on' if name in names else 'off':4} {module['module']['description']}")
        return 0
    loaded = [m for m in manifests() if m["module"]["name"] in names]
    profile_name = running_profile() or cfg.get("AEGIS_PROFILE") or "cpu-only"
    profile = load_profile(profile_name)
    if args.action == "status":
        for entry in _admin("/admin/modules")["loaded"]:
            state = "unloading" if entry["draining"] else "loaded"
            tools = ", ".join(f"{namespace}__*" for namespace in entry["namespaces"])
            print(f"{entry['name']}: {state}, tools {tools}, {entry['in_flight']} call(s) running")
        print("GPU budget: " + aegis_modules.budget(profile, loaded)[1])
        return 0

    module = read_module(args.name)
    runtime = detect_runtime(cfg) or die("no container runtime with compose support found (Docker or Podman)")
    host = llama_bind_host(cfg, runtime)
    env = {k: v for k, v in cfg.items() if k.startswith("AEGIS_")}
    flags, services = module_services(module, env)
    has_model = profile_name in module.get("model", {})
    own = profile["tiers"]["tier1"], model_path(cfg, profile, "tier1")
    binary = llama_binary(cfg) or ""

    def stop_workers() -> None:
        if compose(runtime, *flags, "rm", "--stop", "--force", *services, env=env, capture=True).returncode != 0:
            print(f"couldn't stop {', '.join(services)}; see `docker compose ps`")

    def restore_tier1() -> None:
        print(f"tier1: back to {Path(own[1]).name} in {swap_tier1(binary, *own, host, args.timeout):.1f}s")

    if args.action == "unload":
        if args.name not in names:
            die(f"{args.name} isn't loaded")
        if problem := admin_api_problem(cfg.get("AEGIS_ADMIN_TOKEN")):
            die(problem)
        # The guard may have let go of it already, if an earlier unload stopped at the swap.
        if args.name in {m["name"] for m in _admin("/admin/modules")["loaded"]}:
            _admin(f"/admin/modules/{args.name}/unload?wait={args.wait:g}", method="POST", timeout=args.wait + 30)
        if has_model:
            wait_idle(host, own[0]["port"], args.wait)
            restore_tier1()
        stop_workers()
        remember_module(cfg, args.name, on=False)
        print(f"{args.name}: unloaded")
        return 0

    if args.name in names:
        die(f"{args.name} is already on; `python aegis.py up` starts it if the stack is down")
    fits, why = aegis_modules.budget(profile, [*loaded, module], measuring=args.measure)
    if not fits:
        die(f"{args.name} doesn't fit: {why}")
    print(f"GPU budget: {why}")
    spec, model = module_model(cfg, profile, module) if has_model else ({}, "")
    if has_model:
        if running_profile() is None:
            die("tier 1 isn't running from `python aegis.py up`, so it can't be swapped")
        if tier2_model(cfg, profile) or vllm_tiers(profile):
            die(f"{args.name} brings a model, which can't replace a tier 1 on vLLM or one that serves tier 2 too")
        if spec["ctx"] < own[0]["ctx"]:
            die(f"{args.name}: its ctx, {spec['ctx']}, is under tier 1's {own[0]['ctx']}, which chats count on")
        for file in (binary, model, own[1]):
            if not file or not Path(file).is_file():
                die(f"file not found: {file or '(unset)'}")
    if problem := admin_api_problem(cfg.get("AEGIS_ADMIN_TOKEN")):
        die(problem)
    before = {m["name"] for m in _admin("/admin/modules")["loaded"]}  # and the guard is up, and knows modules
    if args.name in before:
        die(f"the guard already has {args.name}; run `python aegis.py up --no-build` to put the two in step")
    _admin(f"/admin/modules/{args.name}/check", method="POST")  # its rules, before anything starts
    undo: list[Callable[[], None]] = [stop_workers]
    try:
        began = time.monotonic()
        up = [*flags, "up", "-d", "--no-deps", "--wait", "--wait-timeout", "180"]
        up.append("--build" if args.build else "--no-build")
        if compose(runtime, *up, *services, env=env).returncode != 0:
            die(f"{args.name}'s workers didn't start (--build builds a missing image)")
        print(f"workers: healthy in {time.monotonic() - began:.1f}s")
        if has_model:
            wait_idle(host, spec["port"], args.wait)
            undo.append(restore_tier1)
            seconds = swap_tier1(binary, spec, model, host, args.timeout)
            print(f"tier1: {Path(model).name} in {seconds:.1f}s")
            if args.measure:
                measure_model(host, spec["port"])
        answer = _admin(f"/admin/modules/{args.name}/load", method="POST", timeout=60)
        remember_module(cfg, args.name, on=True)
    except BaseException:  # die() and Ctrl+C too: whatever started is stopped again
        print(f"{args.name}: not loaded; putting back what was there")
        for step in reversed(undo):
            with contextlib.suppress(SystemExit):  # it said why; the other steps still run
                step()
        raise
    print(f"{args.name}: loaded, {len(answer['tools'])} tool(s): {', '.join(answer['tools'])}")
    if answer["denied"]:
        print(f"no policy rule allows {', '.join(answer['denied'])}; the module's manifest can have one")
    print("An open chat may not see them; a new one does.")
    return 0


def rule_text(rule: dict[str, Any]) -> str:
    said = [key if value is True else f"{key}: {value}" for key, value in rule.items() if key not in ("match", "from")]
    return ", ".join(said) or "read-only"


def cmd_policy(args: argparse.Namespace) -> int:
    """The policy the guard applies: config/policy.yaml's rules, then the loaded modules'."""
    if args.tool:
        found = _admin(f"/admin/policy?tool={urllib.parse.quote(args.tool)}")
        for source in ("kernel", "module"):
            rule = found[source]
            print(f"{source + ':':8} " + (f"{rule['match']}  ({rule_text(rule)})" if rule else "no rule"))
        actions = {row["action"] for row in found["decisions"]}
        if len(actions) == 1:
            print(f"decision: {actions.pop()}, whatever the chat has read")
        else:
            for row in found["decisions"]:
                print(f"  {row['action']:6} when the chat {'is clean' if row['chat'] == 'clean' else row['chat']}")
        if any((found[source] or {}).get("approval") == "when_carrying" for source in ("kernel", "module")):
            print("  hold   whenever its arguments carry untrusted text (when_carrying)")
        return 0
    policy = _admin("/admin/policy")
    print("The first matching rule wins. A module's rules come after the kernel's, and where both match, the")
    print(f"stricter decision holds. A change with no approval setting is held: {policy['default_for_mutating']}.")
    for rule in policy["rules"]:
        print(f"{rule['from']:10} {rule['match']:28} {rule_text(rule)}")
    print("Any other tool is denied. `python aegis.py policy show TOOL` explains one.")
    return 0


def cmd_pending(args: argparse.Namespace) -> int:
    pending = _admin("/admin/approvals")["pending"]
    if not pending:
        print("nothing is waiting for approval")
    for item in pending:
        waiting = waited(item["waiting_seconds"])
        chat = item["session"].removeprefix("chat:")
        who = f"session {chat[:8]}" if chat == item["session"] else f"chat {chat[:12]}"
        print(f"[{item['id']}] {item['tool']}  ({who}, waiting {waiting})")
        print(f"    why held: {item['reason']}")
        if item["taint_sources"]:
            print(f"    session read untrusted content from: {', '.join(item['taint_sources'])}")
        for argument, sources in (item.get("carrying") or {}).items():
            print(f"    {argument} carries text from: {', '.join(sources)}")
        print("    arguments: " + json.dumps(item["arguments"], indent=2).replace("\n", "\n    "))
    return 0


def show_goal(goal: dict[str, Any], log: bool = True) -> None:
    left = goal["budget_left"]
    print(f"{goal['goal']}: {goal['objective'].splitlines()[0]}")
    budget = f"{left['hours']:g} h, {left['tool_calls']} tool calls, {left['rounds']} rounds"
    print(f"  {goal['progress']}; budget left: {budget}")
    if goal["budget_spent"]:
        print(f"  budget spent: {goal['budget_spent']}. `python aegis.py goal extend {goal['goal']}` adds to it")
    for task in goal["tasks"]:
        check = task["check"]
        what = f"{check.get('check', 'lean')} {check.get('path', '')}".strip()
        last = task["last_check"]
        when = (
            "not checked yet"
            if last is None
            else f"{'passed' if last['ok'] else 'failed'} {time.strftime('%Y-%m-%d %H:%M', time.localtime(last['at']))}"
        )
        print(f"  [{'x' if task['done'] else ' '}] {task['id']}: {task['title']}  ({what}; {when})")
    fired = goal.get("failure_checks") or {}
    if any(fired.values()):
        print("  failure checks fired: " + ", ".join(f"{mode} {n}" for mode, n in fired.items()))
    for brief in goal.get("open_briefs", []):
        taken = "taken" if brief["child"] else "not taken yet"
        print(f"  brief {brief['id']}: {brief['role']} on {brief['task']}, {brief['tool_calls']} tool calls, {taken}")
    if log and goal["log"]:
        print("  log:")
        for entry in goal["log"]:
            mark = " (from a chat that had read untrusted content)" if entry.get("tainted") else ""
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["at"]))
            print(f"    {stamp}  {entry['kind']}: {entry['text']}{mark}")


def cmd_goal(args: argparse.Namespace) -> int:
    """Goals that outlive a chat: the guard keeps them, runs their checks, and holds their budget."""
    if args.action == "new":
        try:
            spec = tomllib.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            die(f"{args.file}: {exc}")
        goal = _admin("/admin/goals", method="POST", body=spec)
        show_goal(goal, log=False)
        goal_id = goal["goal"]
        print(f'\nIn a new chat, ask: "Work on goal {goal_id}." The agent reads it with goal__read first.')
        return 0
    if args.action == "list":
        goals = _admin("/admin/goals")["goals"]
        if not goals:
            print("no goals; `python aegis.py goal new FILE` writes one")
        for goal in goals:
            show_goal(goal, log=False)
        return 0
    if args.action == "extend":
        added = {"hours": args.hours, "tool_calls": args.tool_calls, "rounds": args.rounds}
        if not any(added.values()):
            die("add --hours, --tool-calls or --rounds")
        show_goal(_admin(f"/admin/goals/{args.id}/extend", method="POST", body=added), log=False)
        return 0
    show_goal(_admin(f"/admin/goals/{args.id}?log={args.log}"))
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    """Write one run as JSONL (K7, docs/design/trace.md): a goal's, or a chat's with its subagents."""
    events = []
    for file in args.events:
        try:
            text = Path(file).read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            die(f"can't read {file}: {exc}")
        for number, line in enumerate(text.splitlines(), 1):
            try:
                events += [json.loads(line)] if line.strip() else []
            except ValueError:
                die(f"{file}, line {number}: not JSON")
    subject = {"goal" if args.id.startswith("g-") else "chat": args.id}
    lines = _admin("/admin/trace", method="POST", body={**subject, "events": events}, timeout=60)["lines"]
    text = "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)
    if args.out == "-":
        sys.stdout.write(text)
        return 0
    out = Path(args.out) if args.out else TRACES / f"{re.sub(r'[^A-Za-z0-9_-]', '_', args.id)}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    about, counts = lines[0]["data"], {}
    for line in lines[1:]:
        what = line["data"]["decision"] if line["kind"] == "call" else line["kind"]
        counts[what] = counts.get(what, 0) + 1
    print(f"{out}: {len(lines)} lines; " + ", ".join(f"{count} {what}" for what, count in sorted(counts.items())))
    if about.get("goal_logs_cut"):
        print(f"the log of {', '.join(about['goal_logs_cut'])} has dropped its oldest entries")
    if about.get("module_events_of_other_runs"):
        print(f"{about['module_events_of_other_runs']} module event(s) belong to other runs and were left out")
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    verdict = "approve" if args.command == "approve" else "deny"
    result = _admin(f"/admin/approvals/{args.id}/{verdict}", method="POST")
    done = "approved" if verdict == "approve" else "denied"
    print(f"{args.id}: {done}" if result.get("updated") else f"{args.id}: not pending")
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    _admin(f"/admin/sessions/{args.session}/reset", method="POST")
    print(f"session {args.session}: breaker reset (taint is kept)")
    return 0


def workspace_load(runtime: str, env: dict[str, str], source: Path) -> int:
    """Replace the sandbox's workspace with a clone of `source`'s committed HEAD. Returns compose's exit code."""
    script = f"{SAFE_DIRECTORY} && rm -rf /workspace/repo && git clone --quiet --no-hardlinks /src /workspace/repo"
    # Compose reads a relative path as a named volume, so the mount needs an absolute one.
    mount = f"{source.resolve().as_posix()}:/src:ro"
    run = ("run", "--rm", "--no-deps", "-v", mount, "--entrypoint", "sh", "code-worker", "-c", script)
    return compose(runtime, *run, env=env).returncode


def workspace_diff(runtime: str, env: dict[str, str]) -> bytes:
    """The sandbox's changes against the loaded commit, as Git wrote them (CRLF lines stay CRLF)."""
    script = (
        f"{SAFE_DIRECTORY} && cd /workspace/repo && git add -A --intent-to-add >/dev/null 2>&1; git diff HEAD --binary"
    )
    run = ("run", "--rm", "--no-deps", "--entrypoint", "sh", "code-worker", "-c", script)
    result = compose(runtime, *run, env=env, capture=True, text=False)
    if result.returncode != 0:
        die(result.stderr.decode("utf-8", errors="replace").strip() or "export failed")
    return result.stdout


def workspace_prepare(
    runtime: str, env: dict[str, str], requirement_files: list[str], allow_source_builds: bool
) -> int:
    """Install the loaded project's declared dependencies where the code worker's checks can use them.

    Two containers, so none has both the repository and the network: the code worker (no network)
    reads the dependency list out of the repository, then workspace-prepare (network, no
    repository) installs that list into the aegis-venv volume, which the worker mounts read-only."""
    collect = ["run", "--rm", "--no-deps", "--entrypoint", "python", "code-worker", "/app/prepare.py", "collect"]
    collect += [f"--requirements={name}" for name in requirement_files]
    found = compose(runtime, *collect, env=env, capture=True)
    if found.returncode != 0:
        print(found.stderr.strip().splitlines()[-1] if found.stderr.strip() else "could not read the workspace")
        return found.returncode
    sources: dict[str, list[str]] = json.loads(found.stdout.strip().splitlines()[-1])
    if not any(sources.values()):
        print("no dependencies declared (looked at requirements*.txt and pyproject.toml); clearing any old ones")
    for name, lines in sources.items():
        print(f"{name}: {', '.join(lines) or '(none)'}")
    mode = "allowing source builds" if allow_source_builds else "wheels only"
    print(f"installing into the sandbox's environment ({mode})")
    install = ["run", "--rm", "--no-deps", "-T", "workspace-prepare", "install"]
    install += ["--allow-source-builds"] if allow_source_builds else []
    return compose(runtime, *install, env=env, stdin=json.dumps(sources)).returncode


def cmd_workspace(args: argparse.Namespace) -> int:
    cfg = settings()
    runtime = detect_runtime(cfg) or die("no container runtime found")
    env = read_env_file(TOKENS)
    if args.action == "load":
        source = Path(args.path).resolve()
        if not (source / ".git").exists():
            die(f"{source} is not a Git repository")
        code = workspace_load(runtime, env, source)
        if code == 0:
            print(f"loaded the committed HEAD of {source} into the sandbox (uncommitted changes are not copied)")
            print("if its tests need packages, run: python aegis.py workspace prepare")
        return code
    if args.action == "prepare":
        return workspace_prepare(runtime, env, args.requirements or [], args.allow_source_builds)
    diff = workspace_diff(runtime, env)
    if not diff.strip():
        print("no changes in the sandbox")
        return 0
    out_dir = ROOT / "exports"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"aegis-{time.strftime('%Y%m%d-%H%M%S')}.patch"
    out.write_bytes(diff)
    print(f"wrote {out}\nreview it, then: git -C <your repo> apply {out}")
    return 0


def repo_diff(repo: Path, base: str) -> tuple[str, list[str], str]:
    """A local repository's changes since `base` (its merge-base with HEAD), uncommitted ones
    included; the untracked files the diff can't show; and the commit compared against.
    Reads only: the index isn't touched."""

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)

    since = "HEAD"
    if base != "HEAD":
        found = git("merge-base", base, "HEAD")
        if found.returncode != 0:
            die(f"no common history between {base} and HEAD in {repo}")
        since = found.stdout.decode().strip()
    diff = git("diff", since)
    if diff.returncode != 0:
        die(diff.stderr.decode("utf-8", errors="replace").strip() or "git diff failed")
    untracked = git("ls-files", "--others", "--exclude-standard").stdout.decode("utf-8", errors="replace").split()
    return diff.stdout.decode("utf-8", errors="replace"), untracked, since


def sandbox_bundle(runtime: str, env: dict[str, str]) -> dict[str, Any]:
    """The sandbox's changes and what the reviewer reads with them, from the code worker."""
    script = (
        f"{SAFE_DIRECTORY} && cd /workspace/repo && git add -A --intent-to-add >/dev/null 2>&1;"
        " git diff HEAD | python /app/review_context.py bundle --root /workspace/repo"
    )
    run = ("run", "--rm", "--no-deps", "--entrypoint", "sh", "code-worker", "-c", script)
    result = compose(runtime, *run, env=env, capture=True)
    if result.returncode != 0:
        die(result.stderr.strip() or "couldn't read the sandbox's changes")
    return json.loads(result.stdout)


def confirm_in_sandbox(
    runtime: str, env: dict[str, str], tests: list[dict[str, Any]], repo: Path | None, base: str
) -> list[dict[str, Any]]:
    """Run the reviewer's tests in the code worker: never on the host, since a model wrote them.
    A local repository is mounted read-only and copied; the sandbox's own is copied too."""
    mount = ("-v", f"{repo}:/review:ro") if repo else ()
    root = "/review" if repo else "/workspace/repo"
    run = ("run", "--rm", "--no-deps", *mount, "--entrypoint", "python", "code-worker")
    run += ("/app/review_context.py", "confirm", "--root", root, "--base", base)
    result = compose(runtime, *run, env=env, capture=True, stdin=json.dumps(tests))
    if result.returncode != 0:
        say("warn", f"the reviewer's tests didn't run: {result.stderr.strip()[-300:]}")
        return []
    return json.loads(result.stdout)


def review_open(args: argparse.Namespace) -> int:
    """Open pull requests that collide: overlaps, what needs what, and an order. Only reads GitHub."""
    import aegis_open as ao

    if args.repo or args.task:
        die("--open compares a repository's pull requests; it takes no --repo or --task")
    try:
        result, merged, notes = ao.run(args.open, settings().get("GITHUB_PAT", ""), args.merged)
    except (ValueError, ao.GitHubError) as exc:
        die(str(exc))
    if args.json:
        print(json.dumps(ao.as_json(result, notes), indent=2))
        return 0
    print(ao.report(result))
    if merged is not None:
        print(ao.notes_report(merged, notes))
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    """Review before a pull request: the deterministic checks, then the reviewer model, and with --task
    the change against its task. On a local repository's changes with --repo, otherwise on the sandbox's."""
    if args.open:
        return review_open(args)
    if args.merged is not None:
        die("--merged goes with --open OWNER/NAME")

    import aegis_intent as ai
    import aegis_reviewer as rv

    task = None
    if args.task:
        try:
            task = ai.parse_task(Path(args.task).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            die(f"--task {args.task}: {exc}")
    checks = rv.worker_module("review")
    cfg = settings()
    env = read_env_file(TOKENS)
    repo: Path | None = None
    untracked: list[str] = []
    base = "HEAD"
    loop = "sandbox"
    if args.repo:
        repo = Path(args.repo).resolve()
        if not (repo / ".git").exists():
            die(f"{repo} is not a Git repository")
        diff, untracked, base = repo_diff(repo, args.base)
        branch = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False
        ).stdout.strip()
        loop = f"{repo.as_posix()} ({branch or 'no branch'})"
        bundle = rv.worker_module("review_context").bundle(repo, diff)  # reads files; runs nothing
    else:
        runtime = detect_runtime(cfg) or die("no container runtime found")
        bundle = sandbox_bundle(runtime, env)
    try:
        rules = checks.parse_settings(bundle["settings"])
    except ValueError as exc:
        die(str(exc))
    findings = checks.review(bundle["diff"], rules)
    blocked = any(f.severity == "block" for f in findings)

    review = None
    intent = None
    skipped = ""
    limit = rv.max_rounds() if args.max_rounds is None else max(0, args.max_rounds)
    counted = not args.checks_only and bool(bundle["diff"].strip())
    round_no = rv.next_round(REVIEW_LOOPS, loop, new_loop=args.new_loop) if counted else 0
    over = bool(limit) and round_no > limit
    if args.checks_only:
        skipped = "skipped (--checks-only)"
    elif not bundle["diff"].strip():
        skipped = "nothing to review"
    elif over:
        skipped = (
            f"round {round_no} is past the limit of {limit}: hand this change and its open findings to a "
            "person (exit code 3). `--new-loop` starts the count afresh"
        )
    elif blocked:
        skipped = "skipped until the blocking checks pass" + (
            ": split the change first" if any(f.rule == "diff-size" for f in findings) else ""
        )
    else:
        intent = ai.check(task, bundle) if task else None
        model_rules = rv.load_rules()
        active = rv.active_rules(model_rules, rules.enable, rules.disable)
        review = rv.run_review(bundle, active, model_rules, model=args.model)
        claims = [] if (args.no_tests or review.error) else rv.testable(review)
        for finding in claims:
            finding.test = rv.write_test(finding, bundle)
            finding.verdict = "unconfirmed" if finding.test else "no test written"
        tests = [{"id": n, "test": f.test} for n, f in enumerate(claims) if f.test]
        if tests:
            runtime = detect_runtime(cfg) or die("no container runtime found")
            for result in confirm_in_sandbox(runtime, env, tests, repo, base):
                claims[result["id"]].verdict = result["verdict"]
        rv.set_aside(review)
        rv.save_followups(REVIEW_LOOPS, REVIEW_FOLLOWUPS, loop, review.followups)

    confirmed = review is not None and any(f.verdict == "confirmed" for f in review.findings)
    if args.json:
        out = {
            "checks": [vars(f) for f in findings],
            "reviewer": rv.as_json(review) if review else skipped,
            "task": ai.as_json(intent) if intent else (skipped if task else None),
            "round": round_no,
            "max_rounds": limit,
        }
        print(json.dumps(out, indent=2))
    else:
        print(checks.report(findings))
        if task:
            print(ai.report(intent) if intent else f"task check: {skipped}")
        print(rv.report(review) if review else f"reviewer: {skipped}")
        if review is not None and review.followups:
            print(f"follow-ups kept in {REVIEW_FOLLOWUPS}")
        if counted and not over:
            print(f"review round {round_no}" + (f" of {limit}" if limit else ""))
        if untracked:
            print(f"not checked: {len(untracked)} untracked file(s); `git add` them to include them")
    if over:
        return 3
    return 1 if blocked or confirmed else 0


def context_limits(profile: dict[str, Any]) -> dict[str, Any]:
    """How much each tier of this profile holds, as OpenCode config.

    OpenCode summarizes a chat before it outgrows `context` less `output`. Without limits it waits for an
    error, and by then the summary request may not fit either. config/opencode.json has limits that are
    safe on every profile, for an OpenCode started by hand."""

    def limit(tier: str) -> dict[str, int]:
        ctx = int(profile["tiers"][tier]["ctx"])
        return {"context": ctx, "output": min(8192, ctx // 4)}

    models = {"aegis-reasoner": "tier1", "aegis-summary": "tier1", "aegis-fast": "tier0"}
    return {"provider": {"aegis": {"models": {m: {"limit": limit(t)} for m, t in models.items()}}}}


def opencode_env(token: str, profile: dict[str, Any] | None = None) -> dict[str, str]:
    """What OpenCode needs to use the harness: the config, the plugin folder, and the client token.

    OPENCODE_CONFIG_DIR loads the plugins in .opencode/plugins: aegis-chat.ts, which tags each guard
    call with its chat so chats in one OpenCode server don't share guard state, and aegis-mcp.ts,
    which keeps OpenCode from connecting to any MCP server but the guard."""
    return {
        "OPENCODE_CONFIG": str(ROOT / "config" / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(ROOT / ".opencode"),
        "AEGIS_CLIENT_TOKEN": token,
        **({"OPENCODE_CONFIG_CONTENT": json.dumps(context_limits(profile))} if profile else {}),
    }


def opencode_version(binary: str) -> str:
    result = subprocess.run([binary, "--version"], capture_output=True, text=True, check=False)
    return result.stdout.strip().splitlines()[-1].strip() if result.stdout.strip() else ""


OPENCODE_CHECKED = "2.4.4"  # the OpenCode version this release was checked with
OPENCODE_INSTALL = (
    f"install OpenCode {OPENCODE_CHECKED} from https://github.com/anomalyco/opencode/releases/tag/v{OPENCODE_CHECKED}"
)


def opencode_major(version: str) -> int:
    """The major version from `opencode --version`: the release builds print "opencode v2.4.4", and
    1.x printed "1.19.5". 0 when it isn't recognized."""
    found = re.match(r"(?:opencode\s+)?v?(\d+)\.\d+", version.strip())
    return int(found.group(1)) if found else 0


def require_opencode_2(binary: str) -> str:
    """The version `binary` prints, if it is OpenCode 2.x; otherwise stop. 1.x is no longer supported:
    its plugin API, web server and tools differ, and the config turns off 2.x's tools by name."""
    version = opencode_version(binary)
    if opencode_major(version) != 2:
        die(f"Aegis needs OpenCode 2.x; found {version or 'an unknown version'} at {binary}. {OPENCODE_INSTALL}.")
    return version


def cmd_acp(args: argparse.Namespace) -> int:
    """OpenCode's Agent Client Protocol server, for IDEs: the IDE starts this command and talks to it
    over stdin and stdout, so this prints nothing there; errors go to stderr.

    `opencode acp` runs its own server in this process, with this environment, rather than attaching
    to OpenCode's shared background service. The IDE sends its own MCP servers with each session;
    the aegis-mcp.ts plugin keeps OpenCode from connecting to any of them."""
    binary = shutil.which("opencode") or die(f"opencode not found; {OPENCODE_INSTALL}")
    require_opencode_2(binary)
    name = running_profile() or settings().get("AEGIS_PROFILE")
    env = {**os.environ, **opencode_env(ensure_tokens()["AEGIS_CLIENT_TOKEN"], load_profile(name) if name else None)}
    return subprocess.call([binary, "acp"], env=env)


def cmd_opencode(args: argparse.Namespace) -> int:
    binary = shutil.which("opencode") or die(f"opencode not found; {OPENCODE_INSTALL}")
    version = require_opencode_2(binary)
    name = running_profile() or settings().get("AEGIS_PROFILE")
    env = {**os.environ, **opencode_env(ensure_tokens()["AEGIS_CLIENT_TOKEN"], load_profile(name) if name else None)}
    if not args.web:
        # The terminal interface attaches to OpenCode's shared background service when one is
        # running, such as the desktop app's. That service keeps the environment it started with, so
        # it may have no token for the guard and no Aegis config. --standalone gives the terminal a
        # private server started with this environment.
        return subprocess.call([binary, "--standalone", *([args.project] if args.project else [])], env=env)

    # The browser interface runs from `opencode serve`, started here as a private server, not
    # through OpenCode's shared background service.
    project = Path(args.project).resolve() if args.project else Path.cwd()
    if not project.is_dir():
        die(f"{project} is not a folder")
    password = ensure_web_password()
    env["OPENCODE_SERVER_PASSWORD"] = password
    # A private OpenCode home, so the browser interface uses only this harness's config and keeps
    # its sessions apart from any other OpenCode setup on the machine.
    home = STATE / "opencode-web"
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        env[f"XDG_{name}_HOME"] = str(home / name.lower())
    # OpenCode listens on a spare loopback port; the user's port is an origin-checking proxy in front
    # of it (aegis_web.py), because OpenCode's server doesn't check where a request comes from.
    # `serve` serves the same page as `web` but doesn't open a browser on its own port.
    import aegis_web

    internal = aegis_web.free_port()
    url = f"http://127.0.0.1:{args.port}/"
    try:
        proxy = aegis_web.Proxy(args.port, internal)
    except OSError as exc:
        die(f"can't listen on 127.0.0.1:{args.port} ({exc}); pick another with --port")
    print(f"OpenCode {version} browser interface: {url}")
    print(f'sign in with "Use password": server address {url.rstrip("/")}, password {password}')
    print("  (the password is also in .aegis/tokens.env; the page remembers both)")
    print(f"project folder: {project}   stop with Ctrl+C")
    print(f"(OpenCode itself listens on 127.0.0.1:{internal}, behind an origin check on {args.port})")
    sys.stdout.flush()
    command = [binary, "serve", "--hostname", "127.0.0.1", "--port", str(internal)]
    with proxy:
        server = subprocess.Popen(command, env=env, cwd=project)
        try:
            if not args.no_browser:
                for _ in range(60):
                    if server.poll() is not None or port_in_use("127.0.0.1", internal):
                        break
                    time.sleep(0.5)
                if server.poll() is None:
                    webbrowser.open(url)
            return server.wait()
        except KeyboardInterrupt:
            server.terminate()
            try:
                return server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                return 130


def cmd_env(args: argparse.Namespace) -> int:
    env = opencode_env(ensure_tokens()["AEGIS_CLIENT_TOKEN"])
    print("# PowerShell")
    print("; ".join(f'$env:{k} = "{v}"' for k, v in env.items()))
    print("# bash / zsh")
    posix = {k: (Path(v).as_posix() if k != "AEGIS_CLIENT_TOKEN" else v) for k, v in env.items()}
    print("export " + " ".join(f"{k}='{v}'" for k, v in posix.items()))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aegis", description="Aegis-Local launcher")
    parser.add_argument("--version", action="version", version=f"aegis-local {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="check the machine and configuration")
    p.add_argument("--profile")
    p.set_defaults(func=cmd_doctor)

    sub.add_parser("profiles", help="list hardware profiles").set_defaults(func=cmd_profiles)

    p = sub.add_parser("up", help="start inference tiers and the container stack")
    p.add_argument("--profile")
    p.add_argument(
        "--no-inference", action="store_true", help="don't start or stop the tiers (llama-server, vLLM): use what runs"
    )
    p.add_argument("--no-build", action="store_true", help="don't rebuild container images")
    p.add_argument("--pull", action="store_true", help=f"use the published {VERSION} images instead of building")
    p.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for each tier to load")
    p.set_defaults(func=cmd_up)

    sub.add_parser("down", help="stop everything").set_defaults(func=cmd_down)
    sub.add_parser("status", help="show tiers, sessions, and approvals").set_defaults(func=cmd_status)
    p = sub.add_parser("web", help="list what the web reader looked up")
    p.add_argument("--last", type=int, default=50, help="how many (default 50)")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("lean", help="the Lean 4 proof checker: enable, disable, mathlib, status")
    lean = p.add_subparsers(dest="action", required=True)
    lean.add_parser("enable", help="load the Lean module at every `up`")
    lean.add_parser("disable", help="stop doing that (Mathlib stays)")
    lean.add_parser("status", help="whether it's on, and which Lean and Mathlib it has")
    ml = lean.add_parser("mathlib", help="fetch Mathlib into the lean-mathlib volume")
    ml.add_argument("--yes", action="store_true", help="don't ask before downloading")
    ml.add_argument("--no-build", action="store_true", help="use the Lean worker's image as it is")
    p.set_defaults(func=cmd_lean)
    p = sub.add_parser("module", help="modules: list, status, load, unload, check (docs/design/modules.md)")
    module = p.add_subparsers(dest="action", required=True)
    module.add_parser("list", help="the modules there are, and which are on")
    module.add_parser("status", help="what the guard has loaded, and the GPU budget")
    for verb in ("load", "unload"):
        m = module.add_parser(verb, help=f"{verb} a module while the stack runs")
        m.add_argument("name")
        m.add_argument("--wait", type=float, default=60, help="seconds to let running calls finish (default 60)")
        m.add_argument("--timeout", type=float, default=300, help="seconds for a model to load (default 300)")
        if verb == "load":
            m.add_argument("--build", action="store_true", help="build the workers' images first")
            m.add_argument("--measure", action="store_true", help="load an unmeasured model; print its peak_vram_gb")
    p.set_defaults(func=cmd_module)
    m = module.add_parser("check", help="run the conformance suite on a module, apart from the running stack")
    m.add_argument("manifest", nargs="*", help="a module's name or its .toml file (default: every module here)")
    m.add_argument("--build", action="store_true", help="build the workers' and the guard's images first")
    m.add_argument("--events", metavar="FILE", help="check events the module recorded, one JSON object to a line")
    m.set_defaults(func=cmd_module_check)
    p = sub.add_parser("policy", help="the policy the guard applies, the loaded modules' rules included")
    show = p.add_subparsers(dest="action", required=True).add_parser("show", help="every rule, or one tool's")
    show.add_argument("tool", nargs="?", help="a tool as the guard names it, such as code__apply_patch")
    p.set_defaults(func=cmd_policy)
    sub.add_parser("pending", help="list calls held for approval").set_defaults(func=cmd_pending)
    for verb in ("approve", "deny"):
        p = sub.add_parser(verb, help=f"{verb} a held call")
        p.add_argument("id")
        p.set_defaults(func=cmd_decide)

    p = sub.add_parser("goal", help="goals that outlive a chat: write one, see its progress, add to its budget")
    goal = p.add_subparsers(dest="action", required=True)
    g = goal.add_parser("new", help="write a goal from a TOML file: objective, tasks with checks, budget")
    g.add_argument("file")
    goal.add_parser("list", help="every goal and its progress")
    g = goal.add_parser("status", help="a goal's tasks, their last checks, the budget left, and its log")
    g.add_argument("id")
    g.add_argument("--log", type=int, default=20, help="how many log entries to show")
    g = goal.add_parser("extend", help="add to a goal's budget")
    g.add_argument("id")
    g.add_argument("--hours", type=float, default=0)
    g.add_argument("--tool-calls", type=int, default=0)
    g.add_argument("--rounds", type=int, default=0)
    p.set_defaults(func=cmd_goal)

    p = sub.add_parser("trace", help="write one run, a goal's or a chat's, as a JSONL file (docs/design/trace.md)")
    p.add_argument("id", help="a goal's ID (g-...), or a chat's: its whole tree is in the trace")
    p.add_argument("--out", help="the file to write, or - for the terminal (default: .aegis/traces/ID.jsonl)")
    p.add_argument("--events", metavar="FILE", action="append", default=[], help="add events a module recorded")
    p.set_defaults(func=cmd_trace)

    p = sub.add_parser("reset", help="resume a paused session (only needed without the chat plugin)")
    p.add_argument("session")
    p.set_defaults(func=cmd_reset)

    p = sub.add_parser("review", help="review a change before a pull request: rule checks, then a reviewer model")
    p.add_argument("--repo", help="a local Git repository to check, instead of the sandbox's changes")
    p.add_argument(
        "--base",
        default="HEAD",
        help="with --repo: check changes since this branch, such as main (default: uncommitted)",
    )
    p.add_argument("--json", action="store_true", help="print the findings as JSON")
    p.add_argument("--checks-only", action="store_true", help="only the deterministic checks, no model")
    p.add_argument("--no-tests", action="store_true", help="don't write and run tests for the reviewer's claims")
    p.add_argument("--model", default="aegis-reviewer", help="the router alias the reviewer uses")
    p.add_argument(
        "--task", help="a Markdown file with the change's task and acceptance criteria, to check the change against"
    )
    p.add_argument("--new-loop", action="store_true", help="start this change's count of review rounds afresh")
    p.add_argument(
        "--max-rounds", type=int, help="reviews of one change before it goes to a person (config/review.toml: 3)"
    )
    p.add_argument(
        "--open",
        metavar="OWNER/NAME",
        help="compare a GitHub repository's open pull requests instead: overlaps and a merge order (only reads)",
    )
    p.add_argument(
        "--merged", type=int, metavar="N", help="with --open: what to tell the other pull requests once N merges"
    )
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("workspace", help="move code into and out of the sandbox")
    ws = p.add_subparsers(dest="action", required=True)
    load = ws.add_parser("load", help="copy a repository's committed HEAD into the sandbox")
    load.add_argument("path")
    ws.add_parser("export", help="write sandbox changes to exports/*.patch")
    prepare = ws.add_parser("prepare", help="install the loaded project's dependencies for the sandbox's checks")
    prepare.add_argument(
        "--requirements",
        action="append",
        metavar="FILE",
        help="a requirements file in the repository (repeatable; default: requirements*.txt and pyproject.toml)",
    )
    prepare.add_argument(
        "--allow-source-builds",
        action="store_true",
        help="let pip build packages that have no wheel (runs their build scripts, with network access)",
    )
    p.set_defaults(func=cmd_workspace)

    p = sub.add_parser("opencode", help="start OpenCode wired to the harness")
    p.add_argument("project", nargs="?")
    p.add_argument("--web", action="store_true", help="open OpenCode's browser interface on 127.0.0.1")
    p.add_argument("--port", type=int, default=4096, help="port for --web (default 4096)")
    p.add_argument("--no-browser", action="store_true", help="with --web, don't open a browser")
    p.set_defaults(func=cmd_opencode)

    p = sub.add_parser("acp", help="OpenCode's Agent Client Protocol server, for IDEs (set this as the IDE's agent)")
    p.set_defaults(func=cmd_acp)

    sub.add_parser("env", help="print shell lines exporting the client token").set_defaults(func=cmd_env)

    p = sub.add_parser("models", help="suggest a profile for this machine and fetch its model files")
    models = p.add_subparsers(dest="action", required=True)
    models.add_parser("suggest", help="detect the GPU and RAM, and suggest a profile and its models")
    models.add_parser("list", help="list the model files in config/models.toml")
    get = models.add_parser("get", help="download the profile's model files, check them, and set .env")
    get.add_argument("--profile", help="profile to fetch for (default: .env's, else the suggested one)")
    get.add_argument("--dir", help=f"where to put the files (default: {MODELS_DIR.name}/ in this checkout)")
    get.add_argument("--tier0", help="a model id from `models list`, instead of the profile's")
    get.add_argument("--tier1", help="a model id from `models list`, instead of the profile's")
    get.add_argument("--only", choices=TIERS, help="fetch and set only this tier's file")
    get.add_argument(
        "--max-gb", type=float, help="refuse, before downloading anything, if the download would exceed this"
    )
    get.add_argument("--yes", action="store_true", help="don't ask before downloading")
    models.add_parser("verify", help="check .env's model files against their SHA-256 in config/models.toml")
    aud = models.add_parser("auditor", help="download a writing auditor model: embeddings (search) or nli (citations)")
    aud.add_argument(
        "--use", choices=AUDITOR_USES, default="embeddings", help="which kind of model (default: embeddings)"
    )
    aud.add_argument("--model", help="an [auditor] id from config/models.toml (default: the first of that use)")
    aud.add_argument("--yes", action="store_true", help="don't ask before downloading")
    p.set_defaults(func=cmd_models)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())

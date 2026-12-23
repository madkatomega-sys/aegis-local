"""Module manifests and the VRAM budget, for `aegis.py module` (K1, docs/design/modules.md).

What a manifest may say and whether a module fits the card are worked out here, from plain data. Its policy
rules, [[policy]], are the guard's to check (aegis_guard/policy.py). Starting and stopping things is in
aegis.py; offering a module's tools is the guard's (aegis_guard/modules.py). What its containers are allowed is
checked here too, for `module check` (K6).

Standard library only.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

FORMAT = 1
ADMIN_API = 1  # the guard's admin API that aegis.py speaks (aegis_guard/contracts.py)
NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
NAMESPACE = re.compile(r"[a-z][a-z0-9]{0,31}")
ADDRESS = re.compile(r"http://(?!localhost\b)[a-z][a-z0-9-]*(:\d+)?/\S*")  # a service on the internal networks

# section -> key -> (type, required)
KEYS: dict[str, dict[str, tuple[Any, bool]]] = {
    "module": {"format": (int, True), "name": (str, True), "description": (str, True)},
    "workers": {
        "compose_profile": (str, True),
        "services": (list, True),
        "with_embeddings": (list, False),  # started too when the writing auditor's embedding model is installed
        "vram_gb": ((int, float), True),
    },
}
TOOL_KEYS: dict[str, tuple[Any, bool]] = {  # of each [[tools]], one per server
    "namespace": (str, True),
    "url": (str, True),
    "trust": (str, True),
    "extractor": (str, False),
    "origins": (bool, False),
}
MODEL_KEYS: dict[str, tuple[Any, bool]] = {
    "model": (str, False),
    "ctx": (int, True),
    "gpu_layers": (int, True),
    "extra_args": (list, True),
    "peak_vram_gb": ((int, float), False),
}


def _check(where: str, table: Any, keys: dict[str, tuple[Any, bool]]) -> list[str]:
    if not isinstance(table, dict):
        return [f"missing [{where}]"]
    problems = [f"{where}.{key} isn't a setting" for key in table if key not in keys]
    for key, (kind, required) in keys.items():
        value = table.get(key)
        if value is None:
            if required:
                problems.append(f"missing {where}.{key}")
        elif not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
            problems.append(f"{where}.{key} has the wrong type")
        elif kind == (int, float) and value < 0:
            problems.append(f"{where}.{key} can't be negative")
    return problems


def validate(manifest: dict[str, Any], stem: str, profiles: list[str]) -> list[str]:
    """What is wrong with a manifest; empty when nothing is. `stem` is its file's name."""
    problems = [f"[{key}] isn't a section" for key in manifest if key not in (*KEYS, "tools", "model", "policy")]
    for section, keys in KEYS.items():
        problems += _check(section, manifest.get(section), keys)
    servers = manifest.get("tools")
    if not isinstance(servers, list) or not servers:
        return [*problems, "missing [[tools]], one for each server"]
    for number, tools in enumerate(servers, 1):
        problems += _check(f"tools {number}", tools, TOOL_KEYS)
    models = manifest.get("model", {})
    if not isinstance(models, dict):
        return [*problems, "[model] must hold one table per profile"]
    for profile, spec in models.items():
        if profile not in profiles:
            problems.append(f"model.{profile}: no such profile")
        problems += _check(f"model.{profile}", spec, MODEL_KEYS)
    if problems:
        return problems
    if manifest["module"]["format"] != FORMAT:
        problems.append(f"module.format must be {FORMAT}")
    if manifest["module"]["name"] != stem or not NAME.fullmatch(stem):
        problems.append(f"module.name must be the file's name, {stem!r}, in lower case")
    if stem == "guard":
        problems.append("module.name can't be guard: a trace's own lines have that name")
    if not manifest["workers"]["services"]:
        problems.append("workers.services is empty")
    names = [tools["namespace"] for tools in servers]
    if len(set(names)) < len(names):
        problems.append("two [[tools]] have the same namespace")
    for tools in servers:
        name = tools["namespace"]
        if not NAMESPACE.fullmatch(name) or name == "goal":
            problems.append(f"a [[tools]] namespace can't be {name!r}")
        if not ADDRESS.fullmatch(tools["url"]):
            problems.append(f"{name}: url must be http:// and a service on the internal networks")
        if tools["trust"] not in ("trusted", "untrusted"):
            problems.append(f"{name}: trust must be trusted or untrusted")
    return problems


def read(path: Path, profiles: list[str]) -> dict[str, Any]:
    """A checked manifest, or ValueError with everything that is wrong with it."""
    try:
        manifest = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name}: {exc}") from None
    if problems := validate(manifest, path.stem, profiles):
        raise ValueError(f"{path.name}: " + "; ".join(problems))
    return manifest


KERNEL_SECRETS = ("AEGIS_CLIENT_TOKEN", "AEGIS_ADMIN_TOKEN", "AEGIS_ROUTER_TOKEN", "GITHUB_PAT")


def container_problems(manifest: dict[str, Any], config: dict[str, Any], guard: str = "mcp-guard-proxy") -> list[str]:
    """What a module's containers have that they may not, or lack. `config`: `docker compose config`, every profile."""
    workers, services, networks = manifest["workers"], config.get("services", {}), config.get("networks", {})
    own = [*workers["services"], *workers.get("with_embeddings", [])]
    problems = [f"{name}: not a service in docker-compose.yml" for name in own if name not in services]
    if problems:
        return problems
    for name in own:
        service = services[name]
        wrong = []
        if name in workers["services"] and service.get("profiles") != [workers["compose_profile"]]:
            wrong.append(f"its profiles must be [{workers['compose_profile']}], so nothing else starts it")
        if not service.get("read_only"):
            wrong.append("its root filesystem must be read_only")
        if service.get("cap_drop") != ["ALL"] or service.get("cap_add"):
            wrong.append("it must drop ALL capabilities and add none")
        if "no-new-privileges:true" not in service.get("security_opt", []):
            wrong.append("it needs no-new-privileges:true")
        wrong += [f"{key} isn't allowed" for key in ("privileged", "ports", "network_mode", "pid", "ipc", "devices",
                                                     "volumes_from", "extra_hosts") if service.get(key)]  # fmt: skip
        wrong += [f"it needs a {key}" for key in ("mem_limit", "pids_limit", "healthcheck") if not service.get(key)]
        for mount in service.get("volumes", []):
            if mount.get("type") == "bind" and not mount.get("read_only"):
                wrong.append(f"the host's folder at {mount.get('target')} must be read-only")
            if "docker.sock" in str(mount.get("source")) or "podman.sock" in str(mount.get("source")):
                wrong.append("it can't have the container runtime's socket")
        wrong += [f"it is given {key}, a secret of the kernel's" for key in KERNEL_SECRETS
                  if key in (service.get("environment") or {})]  # fmt: skip
        reserved = service.get("deploy", {}).get("resources", {}).get("reservations", {}).get("devices")
        if (service.get("gpus") or reserved) and not workers["vram_gb"]:
            wrong.append("it uses a GPU, and workers.vram_gb is 0")
        for network in service.get("networks") or {}:
            if not networks.get(network, {}).get("internal"):
                wrong.append(f"its network {network} must be internal")
            others = [n for n, s in services.items() if network in (s.get("networks") or {}) and n not in (*own, guard)]
            if others:
                wrong.append(f"its network {network} also has {', '.join(sorted(others))}")
        problems += [f"{name}: {problem}" for problem in wrong]
    reach = set(services.get(guard, {}).get("networks") or {})
    for tools in manifest["tools"]:
        host = re.match(r"http://([a-z0-9-]+)", tools["url"]).group(1)  # validate() has checked its form
        if host not in workers["services"]:
            problems.append(f"{tools['namespace']}: {host} isn't one of the module's services")
        elif not reach & set(services[host].get("networks") or {}):
            problems.append(f"{tools['namespace']}: the guard has no network to {host}")
    return problems


def budget(profile: dict[str, Any], loaded: list[dict[str, Any]], measuring: bool = False) -> tuple[bool, str]:
    """Whether these modules fit the profile's card together, and the sum that says so.

    A model stands in for tier 1, so its whole-card peak replaces the profile's; what workers use adds to it."""
    name, card = profile["profile"]["name"], float(profile["profile"]["vram_gb"])
    base, source = float(profile.get("measured", {}).get("peak_vram_gb", 0)), "the profile's models"
    with_model = [m for m in loaded if name in m.get("model", {})]
    if len(with_model) > 1:
        names = " and ".join(m["module"]["name"] for m in with_model)
        return False, f"{names} each bring a model, and only one can take tier 1's place"
    if with_model:
        source = f"{with_model[0]['module']['name']}'s model"
        base = float(with_model[0]["model"][name].get("peak_vram_gb", 0))
    workers = {m["module"]["name"]: float(m["workers"]["vram_gb"]) for m in loaded if m["workers"]["vram_gb"]}
    needs = bool(with_model or workers)  # a module that uses no GPU memory always fits
    if not base:
        return measuring or not needs, f"{source}: GPU memory not measured on {name}"
    total = base + sum(workers.values())
    parts = [f"{source} {base:g} GB", *(f"{who}'s workers {gb:g} GB" for who, gb in workers.items())]
    return (
        total <= card or not needs,
        f"{' + '.join(parts)}{f' = {total:g} GB' if len(parts) > 1 else ''}, of {card:g} GB on {name}",
    )

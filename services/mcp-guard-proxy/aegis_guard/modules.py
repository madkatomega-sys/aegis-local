"""Modules: tool servers that join and leave while the guard runs (K1, docs/design/modules.md).

The launcher starts a module's worker, then asks the guard to load the module by name. The guard reads the
manifest itself, from a folder mounted read-only, so no address ever arrives over the admin API.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aegis_guard.contracts import MANIFEST
from aegis_guard.policy import Policy, ToolRule, Trust, fragments
from aegis_guard.upstream import ServerSpec, UpstreamClient, UpstreamError

NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
NAMESPACE = re.compile(r"[a-z][a-z0-9]{0,31}")


class ModuleError(ValueError):
    """Why a module can't be loaded or unloaded, and the HTTP status that says so."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


Served = list[tuple[ServerSpec, tuple[ToolRule, ...]]]  # each of a module's servers, with its rules


def _server(name: str, tools: Any) -> ServerSpec:
    """One [[tools]] of a manifest."""
    try:
        namespace, url, trust = str(tools["namespace"]), str(tools["url"]), Trust(tools["trust"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ModuleError(f"{name}: a [[tools]] in its manifest is missing or misstates {exc}") from None
    if not NAMESPACE.fullmatch(namespace):
        raise ModuleError(f"{name}: not a tool namespace: {namespace!r}")
    host = urlsplit(url).hostname or ""
    if not url.startswith("http://") or not NAME.fullmatch(host) or host == "localhost" or "@" in url:
        raise ModuleError(f"{name}: its address must be a service on the internal networks, not {url!r}")
    return ServerSpec(namespace, url, trust, origins=tools.get("origins") is True, extractor=tools.get("extractor"))


def read_specs(folder: Path, name: str) -> Served:
    """A module's servers and their policy rules, from its manifest."""
    if not NAME.fullmatch(name):
        raise ModuleError(f"not a module name: {name!r}")
    try:
        raw = tomllib.loads((folder / f"{name}.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ModuleError(f"no module {name!r}", 404) from None
    except (OSError, ValueError) as exc:
        raise ModuleError(f"{name}: can't read its manifest: {exc}") from None
    module, servers = raw.get("module"), raw.get("tools")
    if not isinstance(module, dict) or module.get("format") != MANIFEST or module.get("name") != name:
        raise ModuleError(f"{name}: its manifest must have format = {MANIFEST} and name = {name!r}")
    if not isinstance(servers, list) or not servers:
        raise ModuleError(f"{name}: its manifest has no [[tools]]")
    specs = {spec.name: spec for spec in (_server(name, tools) for tools in servers)}
    if len(specs) < len(servers):
        raise ModuleError(f"{name}: two of its [[tools]] have the same namespace")
    try:
        rules = fragments(raw.get("policy", []), {spec.name: spec.trust for spec in specs.values()})
    except ValueError as exc:
        raise ModuleError(f"{name}: {exc}") from None
    return [(spec, rules[spec.name]) for spec in specs.values()]


class Modules:
    """Which modules are loaded, and which calls to them are still running."""

    def __init__(
        self,
        upstreams: dict[str, Any],
        folder: Path,
        store: Path,
        policy: Policy,
        configured: dict[str, Trust] | None = None,
    ) -> None:
        self.upstreams = upstreams  # the guard's own table, changed in place: the goal server holds it too
        self.folder = folder
        self.store = store
        self.policy = policy  # the kernel's, with the loaded modules' rules merged in
        self.configured = configured or {}  # the trust mcp-servers.yaml gives each server, on or off
        self.loaded: dict[str, tuple[str, ...]] = {}  # module -> its servers' namespaces
        self.draining: set[str] = set()  # namespaces that take no new calls
        self.in_flight: Counter[str] = Counter()
        self._lock = asyncio.Lock()

    def restore(self, http: Any) -> list[str]:
        """Bring back what was loaded before a restart; returns what couldn't be."""
        try:
            names = json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        failed = []
        for name in names if isinstance(names, list) else []:
            try:
                served = self.check(str(name))
            except ModuleError as exc:
                failed.append(str(exc))
                continue
            # Its servers may not be up yet, so their tools can't be compared with the kernel's rules as in load.
            # The stricter of the two decides each call all the same.
            self._take(str(name), [(UpstreamClient(spec, http), rules) for spec, rules in served])
        return failed

    def _take(self, name: str, served: list[tuple[UpstreamClient, tuple[ToolRule, ...]]]) -> None:
        for client, rules in served:
            self.upstreams[client.spec.name] = client
            self.policy = self.policy.with_fragment(client.spec.name, rules)
        self.loaded[name] = tuple(client.spec.name for client, _ in served)

    def check(self, name: str) -> Served:
        """What can be checked before its servers run."""
        served = read_specs(self.folder, name)
        names = tuple(spec.name for spec, _ in served)
        if name in self.loaded and self.loaded[name] != names:
            had = ", ".join(f"{namespace}__*" for namespace in self.loaded[name])
            raise ModuleError(f"{name} is loaded as {had}; unload it first", 409)
        for spec, _ in served:
            if name not in self.loaded and spec.name in self.upstreams:
                owner = next((n for n, held in self.loaded.items() if spec.name in held), None)
                where = f"the module {owner}" if owner else "config/mcp-servers.yaml; take its entry out"
                raise ModuleError(f"{name}: the tools {spec.name}__* are already on, from {where}", 409)
            if spec.trust is Trust.TRUSTED and self.configured.get(spec.name) is Trust.UNTRUSTED:
                raise ModuleError(
                    f"{name}: mcp-servers.yaml calls {spec.name} untrusted, so its module can't call it trusted"
                )
        return served

    def _save(self) -> None:
        part = self.store.with_suffix(".part")
        part.write_text(json.dumps(sorted(self.loaded)), encoding="utf-8")
        os.replace(part, self.store)

    async def load(self, name: str, http: Any) -> list[str]:
        """Offer the module's tools, once all its servers have answered; returns their names."""
        async with self._lock:
            served = [(UpstreamClient(spec, http), rules) for spec, rules in self.check(name)]
            policy, tools = self.policy, []
            for client, rules in served:
                try:
                    tools += [f"{client.spec.name}__{tool['name']}" for tool in await client.list_tools()]
                except UpstreamError as exc:
                    raise ModuleError(f"its server didn't answer: {exc}", 502) from None
                policy = policy.with_fragment(client.spec.name, rules)
            looser = [f"{tool}: {why}" for tool in tools if (why := policy.loosened(tool))]
            if looser:
                raise ModuleError(f"{name}'s policy is looser than the kernel's. " + "; ".join(looser))
            self._take(name, served)
            self._save()
            return tools

    async def unload(self, name: str, wait: float) -> None:
        async with self._lock:
            namespaces = self.loaded.get(name)
            if namespaces is None:
                raise ModuleError(f"{name} isn't loaded", 404)
            self.draining.update(namespaces)
            try:
                deadline = asyncio.get_running_loop().time() + wait
                while count := self._running(namespaces):
                    if asyncio.get_running_loop().time() >= deadline:
                        raise ModuleError(f"{name} still has {count} call(s) running after {wait:g}s; kept loaded", 409)
                    await asyncio.sleep(0.05)
                del self.loaded[name]
                for namespace in namespaces:
                    del self.upstreams[namespace]
                    self.policy = self.policy.without_fragment(namespace)
                self._save()
            finally:
                self.draining.difference_update(namespaces)

    def _running(self, namespaces: tuple[str, ...]) -> int:
        return sum(self.in_flight[namespace] for namespace in namespaces)

    @contextlib.contextmanager
    def calling(self, namespace: str) -> Iterator[None]:
        """Around a call to a server, so an unload waits for it."""
        if namespace in self.draining or namespace not in self.upstreams:
            raise UpstreamError(f"{namespace} is being unloaded")
        self.in_flight[namespace] += 1
        try:
            yield
        finally:
            self.in_flight[namespace] -= 1

    def report(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "namespaces": list(namespaces),
                "in_flight": self._running(namespaces),
                "draining": not self.draining.isdisjoint(namespaces),
            }
            for name, namespaces in sorted(self.loaded.items())
        ]

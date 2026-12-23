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

from aegis_guard.policy import Policy, ToolRule, Trust, fragment
from aegis_guard.upstream import ServerSpec, UpstreamClient, UpstreamError

NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
NAMESPACE = re.compile(r"[a-z][a-z0-9]{0,31}")


class ModuleError(ValueError):
    """Why a module can't be loaded or unloaded, and the HTTP status that says so."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def read_spec(folder: Path, name: str) -> tuple[ServerSpec, tuple[ToolRule, ...]]:
    """A module's server and its policy rules, from its manifest."""
    if not NAME.fullmatch(name):
        raise ModuleError(f"not a module name: {name!r}")
    try:
        raw = tomllib.loads((folder / f"{name}.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ModuleError(f"no module {name!r}", 404) from None
    except (OSError, ValueError) as exc:
        raise ModuleError(f"{name}: can't read its manifest: {exc}") from None
    try:
        module, tools = raw["module"], raw["tools"]
        if module["format"] != 1 or module["name"] != name:
            raise ModuleError(f"{name}: its manifest must have format = 1 and name = {name!r}")
        namespace, url, trust = str(tools["namespace"]), str(tools["url"]), Trust(tools["trust"])
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ModuleError):
            raise
        raise ModuleError(f"{name}: its manifest is missing or misstates {exc}") from None
    if not NAMESPACE.fullmatch(namespace):
        raise ModuleError(f"{name}: not a tool namespace: {namespace!r}")
    host = urlsplit(url).hostname or ""
    if not url.startswith("http://") or not NAME.fullmatch(host) or host == "localhost" or "@" in url:
        raise ModuleError(f"{name}: its address must be a service on the internal networks, not {url!r}")
    extractor = tools.get("extractor")
    try:
        rules = fragment(raw.get("policy", []), namespace, trust)
    except ValueError as exc:
        raise ModuleError(f"{name}: {exc}") from None
    return ServerSpec(namespace, url, trust, origins=tools.get("origins") is True, extractor=extractor), rules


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
        self.loaded: dict[str, str] = {}  # module -> its tools' namespace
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
                spec, rules = self.check(str(name))
            except ModuleError as exc:
                failed.append(str(exc))
                continue
            self.upstreams[spec.name] = UpstreamClient(spec, http)
            self.loaded[str(name)] = spec.name
            # Its server may not be up yet, so its tools can't be compared with the kernel's rules as in load.
            # The stricter of the two decides each call all the same.
            self.policy = self.policy.with_fragment(spec.name, rules)
        return failed

    def check(self, name: str) -> tuple[ServerSpec, tuple[ToolRule, ...]]:
        """What can be checked before its server runs."""
        spec, rules = read_spec(self.folder, name)
        if name in self.loaded and self.loaded[name] != spec.name:
            raise ModuleError(f"{name} is loaded as {self.loaded[name]}__*; unload it first", 409)
        if name not in self.loaded and spec.name in self.upstreams:
            raise ModuleError(f"{name}: the tools {spec.name}__* are already on, from the configuration", 409)
        if spec.trust is Trust.TRUSTED and self.configured.get(spec.name) is Trust.UNTRUSTED:
            raise ModuleError(
                f"{name}: mcp-servers.yaml calls {spec.name} untrusted, so its module can't call it trusted"
            )
        return spec, rules

    def _save(self) -> None:
        part = self.store.with_suffix(".part")
        part.write_text(json.dumps(sorted(self.loaded)), encoding="utf-8")
        os.replace(part, self.store)

    async def load(self, name: str, http: Any) -> list[str]:
        """Offer the module's tools, once its server has answered; returns their names."""
        async with self._lock:
            spec, rules = self.check(name)
            client = UpstreamClient(spec, http)
            try:
                tools = [f"{spec.name}__{tool['name']}" for tool in await client.list_tools()]
            except UpstreamError as exc:
                raise ModuleError(f"its server didn't answer: {exc}", 502) from None
            policy = self.policy.with_fragment(spec.name, rules)
            looser = [f"{tool}: {why}" for tool in tools if (why := policy.loosened(tool))]
            if looser:
                raise ModuleError(f"{name}'s policy is looser than the kernel's. " + "; ".join(looser))
            self.policy = policy
            self.upstreams[spec.name] = client
            self.loaded[name] = spec.name
            self._save()
            return tools

    async def unload(self, name: str, wait: float) -> None:
        async with self._lock:
            namespace = self.loaded.get(name)
            if namespace is None:
                raise ModuleError(f"{name} isn't loaded", 404)
            self.draining.add(namespace)
            try:
                deadline = asyncio.get_running_loop().time() + wait
                while self.in_flight[namespace]:
                    if asyncio.get_running_loop().time() >= deadline:
                        count = self.in_flight[namespace]
                        raise ModuleError(f"{name} still has {count} call(s) running after {wait:g}s; kept loaded", 409)
                    await asyncio.sleep(0.05)
                del self.upstreams[namespace], self.loaded[name]
                self.policy = self.policy.without_fragment(namespace)
                self._save()
            finally:
                self.draining.discard(namespace)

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
            {"name": n, "namespace": ns, "in_flight": self.in_flight[ns], "draining": ns in self.draining}
            for n, ns in sorted(self.loaded.items())
        ]

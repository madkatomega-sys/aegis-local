"""The web reader's only way out: a CONNECT gateway to the listed hosts.

The worker that parses pages has no route to the internet. It asks this gateway, which:

- accepts only `CONNECT <host>:443`, for a host in the source list, matched exactly;
- resolves the name itself, refuses it unless every address is public, and connects to the address
  it checked (so a second lookup can't answer differently);
- limits how much and how long each connection may carry.

TLS runs between the worker and the site, through the gateway, so this code never parses content.
Should this code be taken over all the same, netblock.py has already cut the container off from
private networks, with privileges it no longer has.
Standard library only.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import re
import select
import socket
import socketserver
import time
from collections.abc import Callable

import netblock
import sources

MAX_BYTES = 8 * 1024 * 1024
MAX_SECONDS = 60.0
CONNECT_SECONDS = 10.0
REQUEST = re.compile(rb"CONNECT ([A-Za-z0-9.-]{1,253}):443 HTTP/1\.[01]\r\n")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
SIX_TO_FOUR = ipaddress.ip_network("2002::/16")
TEREDO = ipaddress.ip_network("2001::/32")


class Refused(Exception):
    pass


def is_public(address: str) -> bool:
    """Whether an address is on the public internet, not this machine, its networks or a tunnel to them."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in NAT64 or ip in SIX_TO_FOUR or ip in TEREDO:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


def public_addresses(host: str, lookup: Callable = socket.getaddrinfo) -> list[str]:
    """The addresses of `host`. One that isn't public refuses the whole name."""
    try:
        found = list(dict.fromkeys(info[4][0] for info in lookup(host, 443, type=socket.SOCK_STREAM)))
    except OSError as exc:
        raise Refused(f"{host} can't be resolved") from exc
    if not found or not all(is_public(address) for address in found):
        raise Refused(f"{host} doesn't resolve to public addresses only")
    return found


def requested_host(head: bytes, allowed: frozenset[str]) -> str:
    match = REQUEST.match(head)
    if not match:
        raise Refused("only CONNECT <host>:443 is accepted")
    host = match.group(1).decode("ascii").lower()
    if host not in allowed:
        raise Refused(f"{host} isn't a listed source")
    return host


def connect(host: str) -> socket.socket:
    error: OSError | None = None
    for address in public_addresses(host):
        try:
            return socket.create_connection((address, 443), timeout=CONNECT_SECONDS)
        except OSError as exc:
            error = exc
    raise Refused(f"{host} didn't answer: {error}")


def relay(a: socket.socket, b: socket.socket) -> None:
    deadline, left = time.monotonic() + MAX_SECONDS, MAX_BYTES
    other = {a: b, b: a}
    while left > 0 and (wait := deadline - time.monotonic()) > 0:
        ready, _, _ = select.select([a, b], [], [], wait)
        if not ready:
            return
        for sock in ready:
            data = sock.recv(min(65536, left))
            if not data:
                return
            other[sock].sendall(data)
            left -= len(data)


class Handler(socketserver.BaseRequestHandler):
    server: Gateway

    def handle(self) -> None:
        self.request.settimeout(CONNECT_SECONDS)
        head = b""
        with contextlib.suppress(OSError):
            while b"\r\n\r\n" not in head and len(head) < 4096:
                data = self.request.recv(1024)
                if not data:
                    return
                head += data
            if head.startswith(b"GET /healthz "):
                self.request.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok")
                return
            try:
                upstream = self.server.dial(requested_host(head, self.server.allowed))
            except Refused as exc:
                print(f"refused: {exc}", flush=True)
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            with upstream:
                self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.request.settimeout(MAX_SECONDS)
                upstream.settimeout(MAX_SECONDS)
                relay(self.request, upstream)


class Gateway(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self, address: tuple[str, int], allowed: frozenset[str], dial: Callable[[str], socket.socket] = connect
    ) -> None:
        self.allowed, self.dial = allowed, dial
        super().__init__(address, Handler)


if __name__ == "__main__":
    netblock.apply()
    listed = sources.load(os.environ.get("AEGIS_WEB_SOURCES", "/config/web-sources.toml"))
    with Gateway(("0.0.0.0", 8080), sources.all_hosts(listed)) as gateway:
        gateway.serve_forever()

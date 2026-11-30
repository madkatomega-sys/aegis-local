"""Fetch one page from a listed source, through the egress gateway.

GET only, HTTPS only, no cookies, no scripts, no compression, and limits on size, time and
redirects. Each redirect is checked like the first URL. Standard library only.
"""

from __future__ import annotations

import http.client
import os
import re
import ssl
import time
import urllib.parse
from collections.abc import Callable

import sources

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = 20.0
TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/xml", "application/xml", "application/json",
         "application/rss+xml", "application/atom+xml", "application/rdf+xml")  # fmt: skip
CONTACT = re.sub(r"[^A-Za-z0-9 ._@:/+-]", "", os.environ.get("AEGIS_WEB_CONTACT", ""))[:120].strip()
USER_AGENT = "local-feed-reader/1.0" + (f" ({CONTACT})" if CONTACT else "")
HEADERS = {"User-Agent": USER_AGENT, "Accept": ", ".join(TYPES), "Accept-Encoding": "identity"}


class FetchError(RuntimeError):
    pass


def through_gateway(host: str) -> http.client.HTTPConnection:
    proxy = os.environ.get("AEGIS_WEB_GATEWAY", "web-egress:8080")
    name, _, port = proxy.partition(":")
    conn = http.client.HTTPSConnection(name, int(port or 8080), timeout=TIMEOUT, context=ssl.create_default_context())
    conn.set_tunnel(host, 443)
    return conn


def get(
    url: str, hosts: frozenset[str], connect: Callable[[str], http.client.HTTPConnection] = through_gateway
) -> tuple[str, bytes]:
    """The content type and body of `url`, which may only lead to `hosts`."""
    deadline = time.monotonic() + TIMEOUT
    for _ in range(MAX_REDIRECTS + 1):
        try:
            host = sources.host_of(url)
        except sources.SourceError as exc:
            raise FetchError(str(exc)) from exc
        if host not in hosts:
            raise FetchError(f"{host} isn't one of this source's hosts")
        parts = urllib.parse.urlsplit(url)
        target = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        conn = connect(host)
        try:
            conn.request("GET", target, headers=HEADERS)
            reply = conn.getresponse()
            if reply.status in (301, 302, 303, 307, 308) and reply.headers.get("Location"):
                url = urllib.parse.urljoin(url, reply.headers["Location"])
                continue
            if reply.status != 200:
                raise FetchError(f"{host} answered {reply.status}")
            kind = reply.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if kind not in TYPES:
                raise FetchError(f"{host} sent a type that isn't read: {kind[:60]!r}")
            if reply.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
                raise FetchError(f"{host} sent compressed content, which isn't read")
            return kind, _body(reply, deadline, host)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise FetchError(f"{host} couldn't be read: {type(exc).__name__}") from exc
        finally:
            conn.close()
    raise FetchError("too many redirects")


def _body(reply: http.client.HTTPResponse, deadline: float, host: str) -> bytes:
    data = bytearray()
    while chunk := reply.read1(65536):
        data += chunk
        if len(data) > MAX_BYTES:
            raise FetchError(f"{host} sent more than {MAX_BYTES} bytes")
        if time.monotonic() > deadline:
            raise FetchError(f"{host} took too long")
    return bytes(data)

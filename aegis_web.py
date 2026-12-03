"""An origin-checking proxy in front of OpenCode's browser server, for `aegis.py opencode --web`.

OpenCode 1.19.5's server checks its password but not where a request comes from. A web page open
in another tab of a signed-in browser could therefore send it a "simple" cross-site POST, and the
browser would attach the cached password (the 0.3.0 validation saw one create a session). This
proxy sits on the port the user opens and refuses, before anything reaches OpenCode:

- a `Host` other than this port on `127.0.0.1`, `localhost` or `[::1]` (DNS rebinding);
- an `Origin` that isn't this port on those hosts, including `null`;
- `Sec-Fetch-Site` other than `same-origin` or `none`, when there is no `Origin`;
- a cross-origin `Referer`, when there is neither;
- a request that changes state (POST, PUT, PATCH, DELETE) without `Content-Type: application/json`
  and without a same-origin `Origin`, the shape of a request a page can send without a preflight.

Everything else passes through unchanged, the password included, so OpenCode still checks it:
plain requests, the `/event` stream (streamed as it arrives), and WebSocket upgrades (the
terminal), tunnelled both ways. OpenCode itself listens on another loopback port. The browser
caches the password for the proxy's origin only, so a page reaching OpenCode's port directly
carries no password and gets a 401.

A refused page load gets a small page with a link to the start page. After a canceled sign-in,
Chrome shows its own error page; that page's Reload button sends a cross-site request, and so does
every refresh after it. Without a way on, the user would be locked out. Nothing is let through:
following the link is a new request from this origin, checked like any other.

The proxy also shows the Aegis status messages, which OpenCode's page doesn't: the plugin sends them as
`tui.toast.show` events, which only the terminal interface displays. Into each HTML page it adds one script of its
own, `/__aegis/status.js`, served from this origin (the page's own policy allows scripts from it). The script reads
the event stream with the browser's own sign-in and shows each message in a corner of the page.

Standard library only.
"""

from __future__ import annotations

import contextlib
import html
import http.client
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")
STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}
# Hop-by-hop headers (RFC 9110 7.6.1) are about one connection, so they aren't passed on.
HOP_BY_HOP = {"connection", "keep-alive", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade"}
CHUNK = 64 * 1024
# How long, and how much, to read of a request that was refused before its body was read.
DRAIN_SECONDS = 2.0
DRAIN_BYTES = 1024 * 1024
STATUS_PATH = "/__aegis/status.js"
STATUS_TAG = f'<script src="{STATUS_PATH}" defer></script>'.encode()
PAGE_LIMIT = 4 * 1024 * 1024  # a bigger page is passed on without the script
# Shows the plugin's status messages. Text only (textContent), so a message can't add markup.
STATUS_JS = rb"""(() => {
  if (window.__aegisStatus) return;
  window.__aegisStatus = true;
  const box = document.createElement("div");
  box.setAttribute("role", "status");
  box.setAttribute("aria-live", "polite");
  box.title = "Aegis status. Click to hide.";
  box.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647;" +
    "max-width:min(420px,calc(100vw - 32px));padding:8px 12px;border-radius:8px;" +
    "font:13px/1.4 system-ui,sans-serif;" +
    "box-shadow:0 2px 8px rgba(0,0,0,.25);" +
    "cursor:pointer;display:none;white-space:pre-wrap;word-break:break-word";
  let timer = 0;
  const hide = () => { box.style.display = "none"; };
  box.addEventListener("click", hide);
  const show = (p) => {
    if (!p || typeof p.message !== "string") return;
    const warning = p.variant === "warning" || p.variant === "error";
    const dark = matchMedia("(prefers-color-scheme: dark)").matches;
    box.style.background = warning ? (dark ? "#4a2a00" : "#fff4e0") : (dark ? "#222" : "#fff");
    box.style.color = dark ? "#eee" : "#111";
    box.style.border = "1px solid " + (warning ? "#d98a00" : (dark ? "#555" : "#ccc"));
    box.textContent = p.message;
    if (!box.isConnected) document.body.appendChild(box);
    box.style.display = "block";
    clearTimeout(timer);
    timer = setTimeout(hide, Math.min(Math.max(Number(p.duration) || 5000, 2000), 60000));
  };
  const listen = () => {
    const events = new EventSource("/global/event");
    events.onmessage = (e) => {
      let data;
      try { data = JSON.parse(e.data); } catch { return; }
      const event = data && data.payload ? data.payload : data;
      if (event && event.type === "tui.toast.show") show(event.properties);
    };
  };
  if (document.body) listen(); else addEventListener("DOMContentLoaded", listen);
})();
"""


def allowed_hosts(port: int) -> set[str]:
    return {f"{name}:{port}" for name in LOOPBACK_NAMES}


def allowed_origins(port: int) -> set[str]:
    return {f"http://{host}" for host in allowed_hosts(port)}


def origin_of(url: str) -> str | None:
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


def refusal(method: str, headers: dict[str, str], port: int) -> str | None:
    """Why this request must not reach OpenCode, or None if it may. `headers` keys are lowercase."""
    host = headers.get("host", "").strip().lower()
    if host not in allowed_hosts(port):
        return f"Host {host or '(none)'!r} isn't this server; open http://127.0.0.1:{port}/"
    origin = headers.get("origin", "").strip().lower()
    if origin:
        if origin not in allowed_origins(port):
            return f"requests from {origin} aren't allowed"
    else:
        site = headers.get("sec-fetch-site", "").strip().lower()
        if site and site not in ("same-origin", "none"):
            return f"a {site} request isn't allowed"
        referer = headers.get("referer", "").strip()
        if referer and origin_of(referer) not in allowed_origins(port):
            return "a request from another site isn't allowed"
    if method.upper() in STATE_CHANGING and not origin:
        content_type = headers.get("content-type", "").split(";")[0].strip().lower()
        length = headers.get("content-length", "0").strip() or "0"
        if content_type != "application/json" and length != "0":
            return f"{method.upper()} needs Content-Type: application/json"
    return None


def is_page_load(method: str, headers: dict[str, str], port: int) -> bool:
    """A browser tab loading a page from this server's own address (not a frame, script or fetch)."""
    return (
        method == "GET"
        and headers.get("host", "").strip().lower() in allowed_hosts(port)
        and headers.get("sec-fetch-mode", "").strip().lower() == "navigate"
        and headers.get("sec-fetch-dest", "").strip().lower() == "document"
    )


def _with_status(body: bytes) -> bytes:
    """The page with the status script added at the end of its head."""
    at = body.lower().find(b"</head>")
    return body[:at] + STATUS_TAG + body[at:] if at >= 0 else body + STATUS_TAG


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class _Handler(BaseHTTPRequestHandler):
    # HTTP/1.0: each response ends when its connection closes, so streamed bodies (the event
    # stream, chunked replies) need no re-framing.
    protocol_version = "HTTP/1.0"
    server: _Server

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - the stdlib's own signature
        pass  # OpenCode logs requests itself

    def _headers(self) -> dict[str, str]:
        return {k.lower(): v for k, v in self.headers.items()}

    def _refuse(self, reason: str) -> None:
        text, kind = f"Aegis refused this request: {reason}\n", "text/plain"
        if is_page_load(self.command, self._headers(), self.server.public_port):
            # A link, never a redirect: the next request has to come from the user, on this page.
            kind = "text/html"
            text = (
                "<!doctype html><meta charset=utf-8><title>Aegis refused this request</title>"
                f"<p>{html.escape(text)}</p>"
                "<p>This can happen when you reload after canceling the sign-in, or come from another site.</p>"
                '<p><a href="/">Go to sign-in</a></p>\n'
            )
        body = text.encode()
        self.send_response(403)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(body)
        self._drain()

    def _drain(self) -> None:
        """Read what the client is still sending, within limits. Closing a connection with unread
        data resets it, and the client can lose the answer it was just sent."""
        deadline, left = time.monotonic() + DRAIN_SECONDS, DRAIN_BYTES
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_WR)
            while left > 0 and (wait := deadline - time.monotonic()) > 0:
                self.connection.settimeout(wait)
                data = self.connection.recv(min(CHUNK, left))
                if not data:
                    break
                left -= len(data)

    def _handle(self) -> None:
        headers = self._headers()
        reason = refusal(self.command, headers, self.server.public_port)
        if reason:
            self._refuse(reason)
            return
        if "upgrade" in headers.get("connection", "").lower() and "upgrade" in headers:
            self._tunnel()
            return
        if self.command in ("GET", "HEAD") and urlsplit(self.path).path == STATUS_PATH:
            self._status_script()
            return
        self._forward()

    def _status_script(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript; charset=utf-8")
        self.send_header("Content-Length", str(len(STATUS_JS)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "GET":
            with contextlib.suppress(OSError):
                self.wfile.write(STATUS_JS)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _handle  # noqa: N815

    def _forward(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if self.headers.get("Transfer-Encoding"):
            self.send_error(411, "send a Content-Length")
            self._drain()
            return
        body = self.rfile.read(length) if length else None
        upstream = http.client.HTTPConnection("127.0.0.1", self.server.upstream_port, timeout=None)
        out = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP | {"host"}}
        out["Host"] = f"127.0.0.1:{self.server.upstream_port}"
        page = self.command == "GET" and self.headers.get("Sec-Fetch-Dest", "").lower() == "document"
        if page:
            for key in [k for k in out if k.lower() == "accept-encoding"]:
                del out[key]
            out["Accept-Encoding"] = "identity"  # so that the script can be added
        try:
            upstream.request(self.command, self.path, body=body, headers=out)
            reply = upstream.getresponse()
        except OSError as exc:
            self.send_error(502, f"OpenCode isn't answering: {exc}")
            return
        html_page = (
            page
            and self.server.status
            and reply.status == 200
            and reply.getheader("Content-Type", "").lower().startswith("text/html")
            and not reply.getheader("Content-Encoding")
        )
        added, whole = b"", False
        if html_page:
            try:
                read = reply.read(PAGE_LIMIT + 1)
                whole = len(read) <= PAGE_LIMIT
                added = _with_status(read) if whole else read
            except OSError as exc:
                self.send_error(502, f"OpenCode isn't answering: {exc}")
                upstream.close()
                return
        try:
            self.send_response_only(reply.status, reply.reason)
            for key, value in reply.getheaders():
                if key.lower() in HOP_BY_HOP or (whole and key.lower() == "content-length"):
                    continue
                if key.lower() == "location":
                    value = self._public_location(value)
                self.send_header(key, value)
            if whole:
                self.send_header("Content-Length", str(len(added)))
            self.send_header("Connection", "close")
            self.end_headers()
            if added:
                self.wfile.write(added)
            while chunk := reply.read1(CHUNK):
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass  # the browser went away (a closed tab ends the event stream this way)
        finally:
            upstream.close()

    def _public_location(self, value: str) -> str:
        for name in LOOPBACK_NAMES:
            value = value.replace(f"//{name}:{self.server.upstream_port}", f"//{name}:{self.server.public_port}")
        return value

    def _tunnel(self) -> None:
        try:
            upstream = socket.create_connection(("127.0.0.1", self.server.upstream_port))
        except OSError as exc:
            self.send_error(502, f"OpenCode isn't answering: {exc}")
            return
        lines = [f"{self.command} {self.path} HTTP/1.1"]
        for key, value in self.headers.items():
            if key.lower() == "host":
                value = f"127.0.0.1:{self.server.upstream_port}"
            lines.append(f"{key}: {value}")
        upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        client = self.connection

        def pump(read, sink: socket.socket) -> None:
            try:
                while data := read(CHUNK):
                    sink.sendall(data)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    sink.shutdown(socket.SHUT_WR)

        to_upstream = threading.Thread(target=pump, args=(self.rfile.read1, upstream), daemon=True)
        to_upstream.start()
        pump(upstream.recv, client)
        to_upstream.join(timeout=5)
        upstream.close()
        self.close_connection = True


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, public_port: int, upstream_port: int, status: bool = True) -> None:
        self.upstream_port = upstream_port
        self.status = status
        super().__init__(("127.0.0.1", public_port), _Handler)
        self.public_port = self.server_address[1]  # the real port, when 0 asked for any free one


class Proxy:
    """`with Proxy(public, upstream):` serves the origin check on 127.0.0.1:public until the block ends."""

    def __init__(self, public_port: int, upstream_port: int, status: bool = True) -> None:
        """`status`: add the status script to pages. It reads OpenCode 1.x's event stream; a 2.x page
        signs its own requests in, so the script has no way to read 2.x's."""
        self.server = _Server(public_port, upstream_port, status)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Proxy:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

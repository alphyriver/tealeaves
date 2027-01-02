"""Refuse requests that did not come through the proxy that signs people in.

An extra check in front of the sign-in (#6), for a reverse proxy with forward auth.
On a flat LAN anyone can skip the proxy and open the container's address directly, so set:

  API_TRUSTED_PROXIES  comma-separated addresses or networks the proxy connects from (10.20.0.1,10.0.0.0/24).
                       A request from anywhere else gets 403. Through the proxy, the limit on password tries
                       counts the client's address from X-Forwarded-For (client_address).
  API_AUTH_HEADER      a header the proxy sets once someone has signed in (such as X-Forwarded-User). A request
                       without it, or with it empty, gets 403.

Both unset: no check; the pages still need a signed-in session. The header without the proxy addresses is
refused at start, since anything on the LAN could send it. Requests from the
container itself (loopback, such as a health check) are always let through.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
from urllib.parse import urlparse

log = logging.getLogger(__name__)

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_networks(text: str | None) -> list[Network]:
    nets = []
    for part in (text or "").split(","):
        part = part.strip()
        if part:
            nets.append(ipaddress.ip_network(part, strict=False))  # a bad entry fails at start, not silently
    return nets


def client_address(scope, trusted: list[Network]) -> str:
    """The address a request came from, for limits and logs (#211). When the connection is from a trusted proxy,
    the client is the right-most address in X-Forwarded-For that isn't a trusted proxy, since the proxy appends
    the address it saw and anything to its left is the client's own claim. Otherwise, or when the header is missing
    or malformed, it is the connecting address. uvicorn's own forwarded-header handling isn't used for this:
    it would change the address ProxyGuard checks, so requests through the proxy would look like they skipped it."""
    client = scope.get("client")
    peer = client[0] if client else "unknown"
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not any(ip in net for net in trusted):
        return peer
    forwarded = b", ".join(v for k, v in scope.get("headers") or [] if k == b"x-forwarded-for").decode("latin-1")
    hops = [h.strip() for h in forwarded.split(",") if h.strip()]
    for hop in reversed(hops):
        try:
            hop_ip = ipaddress.ip_address(hop)
        except ValueError:
            return peer
        if not any(hop_ip in net for net in trusted):
            return str(hop_ip)
    return str(ipaddress.ip_address(hops[0])) if hops else peer


# What a proxy says about where a request came from, and headers that only a service on the internet sets
_FROM = (b"x-forwarded-for", b"x-real-ip", b"x-client-ip", b"true-client-ip", b"cf-connecting-ip", b"cf-connecting-ipv6", b"fly-client-ip")
_FROM_OUTSIDE = (b"cf-ray", b"cdn-loop", b"tailscale-funnel-request", b"tailscale-user-login")


def from_home(scope, at_home) -> bool:
    """Whether nothing about a request says that it came from outside the home network: the address it connects from and each one in its
    headers is at home, whoever wrote them. One that can't be read counts as outside. It proves nothing: a proxy may say nothing."""
    client, headers = scope.get("client"), scope.get("headers") or []
    if any(k in _FROM_OUTSIDE for k, _ in headers):
        return False
    said = [client[0] if client else ""]
    for k, v in headers:
        text = v.decode("latin-1")
        if k in _FROM:
            said += text.split(",")
        elif k == b"forwarded":
            said += [part.split("=", 1)[1] for hop in text.split(",") for part in hop.split(";") if part.strip().lower().startswith("for=")] or [""]
    return all(_reads_as_home(a.strip().strip('"'), at_home) for a in said)


def _reads_as_home(address: str, at_home) -> bool:
    if m := re.fullmatch(r"\[([^\]]+)\](?::\d+)?|(\d+\.\d+\.\d+\.\d+):\d+", address):  # with a port
        address = m[1] or m[2]
    try:
        return at_home(ipaddress.ip_address(address))
    except ValueError:
        return False


def from_env() -> dict:
    conf = {"trusted": parse_networks(os.environ.get("API_TRUSTED_PROXIES")),
            "header": (os.environ.get("API_AUTH_HEADER") or "").strip() or None}
    if conf["header"] and not conf["trusted"]:
        # anything on the LAN can send the header itself, so it proves nothing without the proxy's address (#6)
        raise RuntimeError("API_AUTH_HEADER is set without API_TRUSTED_PROXIES: set the proxy's address too, "
                           "or unset the header")
    return conf


class ProxyGuard:
    """ASGI middleware; see the module docstring."""

    def __init__(self, app, trusted: list[Network] | None = None, header: str | None = None):
        self.app = app
        self.trusted = trusted or []
        self.header = header.lower().encode("latin-1") if header else None
        if self.trusted or self.header:
            log.info("web UI only through the proxy: from %s, with header %s",
                     ", ".join(map(str, self.trusted)) or "anywhere", header or "(none)")

    def allowed(self, scope) -> bool:
        client = scope.get("client")
        try:
            ip = ipaddress.ip_address(client[0]) if client else None
        except ValueError:
            ip = None
        if ip is not None and ip.is_loopback:
            return True
        if self.trusted and (ip is None or not any(ip in net for net in self.trusted)):
            return False
        if self.header:
            value = dict(scope.get("headers") or []).get(self.header, b"").strip()
            if not value:
                return False
        return True

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or self.allowed(scope):
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        log.warning("refused %s %s from %s: not through the signing-in proxy",
                    scope.get("method", "WS"), scope.get("path"), client[0] if client else "unknown")
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b"Forbidden: open this page through the sign-in proxy.\n"
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


_LOCAL_PATH = re.compile(r"/(?!/)[^\x00-\x1f\x7f-\x9f]*")


def local_path(value: str | None, default: str) -> str:
    """value when it is an address on this site, else default (#320). Used wherever part of the address a page sends
    someone to came with the request. A browser reads a backslash as a slash and drops tabs and line breaks, so an
    address with any of them is refused."""
    path = (value or "").replace("\\", "")
    # the last two conditions are the form CodeQL knows as a guard
    if path == value and _LOCAL_PATH.fullmatch(path) and not urlparse(path).netloc and not urlparse(path).scheme:
        return path
    return default


UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def same_origin(headers: dict[bytes, bytes]) -> bool:
    """A form post must come from a page of this site. Browsers send Origin (or at least Referer) on
    every cross-site post; a request with neither is a script or curl, not another site's page."""
    from urllib.parse import urlsplit

    host = (headers.get(b"x-forwarded-host") or headers.get(b"host") or b"").decode("latin-1").split(",")[0].strip()
    for name in (b"origin", b"referer"):
        value = headers.get(name, b"").decode("latin-1").strip()
        if value:
            return value != "null" and urlsplit(value).netloc.lower() == host.lower()
    return True


class SameOriginPosts:
    """ASGI middleware: refuses form posts made by another site's page (cross-site request forgery).
    The Import page can log your account in and out, so this matters more than it did."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") not in UNSAFE_METHODS or \
                same_origin(dict(scope.get("headers") or [])):
            await self.app(scope, receive, send)
            return
        log.warning("refused %s %s: posted from another site", scope.get("method"), scope.get("path"))
        body = b"Forbidden: this form was sent from another site.\n"
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


# ---------------------------------------------------------------- response headers (#6)

def csp(form_targets: tuple[str, ...] = ()) -> str:
    """The Content-Security-Policy for every page: scripts only from /static, no frames, forms post only here.

    style-src keeps 'unsafe-inline' for the style="" attributes on charts and htmx's indicator style. form_targets
    adds origins a form may lead to: Settings, Account, Sign-in posts Test sign-in and is sent on to the provider."""
    action = " ".join(("'self'", *form_targets))
    return ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; "
            "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            f"form-action {action}")


HEADERS = [
    (b"content-security-policy", csp().encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    # same-origin, not no-referrer: under no-referrer browsers send Origin: null on form posts, which
    # SameOriginPosts would refuse
    (b"referrer-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
]


class SecurityHeaders:
    """Adds HEADERS to every response that doesn't set its own (a page can widen form-action with csp())."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                have = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in HEADERS if k not in have]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, with_headers)

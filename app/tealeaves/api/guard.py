"""Refuse requests that did not come through the proxy that signs people in.

An extra check in front of the sign-in (#6), for a reverse proxy with forward auth (Authentik, oauth2-proxy, ...).
On a flat LAN anyone can skip the proxy and open the container's address directly, so set:

  API_TRUSTED_PROXIES  comma-separated addresses or networks the proxy connects from (10.20.0.1,10.0.0.0/24).
                       A request from anywhere else gets 403.
  API_AUTH_HEADER      a header the proxy sets once someone has signed in (X-Authentik-Username). A request
                       without it, or with it empty, gets 403.

Both unset: no check; the pages still need a signed-in session. The header without the proxy addresses is
refused at start, since anything on the LAN could send it. Requests from the
container itself (loopback, such as a health check) are always let through.
"""
from __future__ import annotations

import ipaddress
import logging
import os

log = logging.getLogger(__name__)

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_networks(text: str | None) -> list[Network]:
    nets = []
    for part in (text or "").split(","):
        part = part.strip()
        if part:
            nets.append(ipaddress.ip_network(part, strict=False))  # a bad entry fails at start, not silently
    return nets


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
    The Telegram page can log your account in and out, so this matters more than it did."""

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
    adds origins a form may lead to: Settings, Sign-in posts Test sign-in and is sent on to the provider."""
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

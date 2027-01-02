"""Sign-in pages and the gate in front of every other page (#6).

Every request needs a session except the sign-in pages, the sign-in provider's callback, static files and the health
check. Without one, a page load is sent to /sign-in (and comes back to the same page afterwards); a request made
by a page that is already open (htmx, or live.js refreshing the page) gets 401, and the page says it was signed
out instead of showing an error. An account from the sign-in provider that an admin hasn't let in yet reaches only the waiting
page and Sign out. A user (from its groups, #190) reads every page but the admin ones and changes nothing, except how many
rows its own lists show (#600) and its own recent searches (#295).
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from urllib.parse import quote, urlparse, urlsplit

import anyio
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import auth, db
from .. import config as cfg
from . import guard, oidc

log = logging.getLogger(__name__)
router = APIRouter()

WAITING_OK = ("/waiting", "/sign-out")
READ_ONLY = ("GET", "HEAD")
# The only posts a user may make (#190, #600). A search changes nothing but the account's own recent ones (#295)
USER_POSTS = ("/sign-out", "/rows", "/search", "/search/meaning", "/search/recent/remove", "/search/recent/clear", "/search/recent/keep")
ADMIN_PAGES = re.compile(r"^/(settings|apps|integrations|status/recovery)(/|$)|^/chats/\d+/delete$|^/people/\d+/merge(/|$)|^/follow-ups/reminder(/|$)")
USER_REFUSED = b"Only an admin can change tealeaves. This account can read every page.\n"


def user_may(method: str, path: str) -> bool:
    """A user (#190) reads every page except the admin ones, and changes nothing but its own session, lists and recent searches."""
    if method in READ_ONLY:
        return not ADMIN_PAGES.match(path)
    return path in USER_POSTS


def lookup(token: str | None) -> tuple[dict | None, bool]:
    """The account signed in with this cookie, and whether its session was just renewed. Tests replace this."""
    if not token:
        return None, False
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        return auth.session(conn, token, auth.session_days(c), auth.session_max_days(c))


def _cookies(headers: dict) -> dict:
    out = {}
    for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
        k, _, v = part.strip().partition("=")
        if k:
            out[k] = v
    return out


def is_public(path: str) -> bool:
    return path in ("/healthz", "/sign-in") or path.startswith(("/static/", "/auth/"))


def secure(headers: dict, scheme: str) -> bool:
    """Whether the browser reached us over HTTPS (directly or through the proxy), so the cookie is Secure."""
    proto = headers.get(b"x-forwarded-proto", b"").decode("latin-1").split(",")[0].strip().lower()
    return scheme == "https" or proto == "https"


def cookie_header(name: str, value: str, max_age: int, is_secure: bool, path: str = "/") -> bytes:
    parts = [f"{name}={value}", f"Path={path}", f"Max-Age={max_age}", "HttpOnly", "SameSite=Lax"]
    if is_secure:
        parts.append("Secure")
    return "; ".join(parts).encode("latin-1")


class SignInGate:
    """ASGI middleware; see the module docstring."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or is_public(scope["path"]):
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        token = _cookies(headers).get(auth.COOKIE)
        account, renewed = await anyio.to_thread.run_sync(lookup, token)
        path = scope["path"]
        from_page = b"hx-request" in headers or headers.get(b"x-tealeaves-live") == b"1"
        if account is None or (account["access"] == "waiting" and not path.startswith(WAITING_OK)):
            if from_page:
                await _send(send, 401, b"Signed out.\n", [(b"content-type", b"text/plain; charset=utf-8")])
                return
            if account is None:
                q = scope.get("query_string", b"").decode("latin-1")
                back = path + ("?" + q if q else "")
                where = "/sign-in" + ("?next=" + quote(back, safe="") if scope.get("method") == "GET" and
                                      back != "/" else "")
            else:
                where = "/waiting"
            await _send(send, 303, b"", [(b"location", where.encode("latin-1"))])
            return
        if account["access"] == "user" and not user_may(scope.get("method", "GET"), path):
            if scope.get("method") in READ_ONLY and not from_page:
                await _send(send, 303, b"", [(b"location", b"/?msg=" + quote("Only an admin can open that page.")
                                              .encode("latin-1"))])
            else:
                await _send(send, 403, USER_REFUSED, [(b"content-type", b"text/plain; charset=utf-8")])
            return
        scope.setdefault("state", {})["account"] = account

        async def send_renewed(message):
            if message["type"] == "http.response.start":
                with_cookie = [h for h in message.get("headers", []) if h[0].lower() != b"set-cookie"
                               or not h[1].startswith(auth.COOKIE.encode() + b"=")]
                days = await anyio.to_thread.run_sync(_days)
                with_cookie.append((b"set-cookie", cookie_header(auth.COOKIE, token, days * 86400,
                                                                 secure(headers, scope.get("scheme", "http")))))
                message = {**message, "headers": with_cookie}
            await send(message)

        await self.app(scope, receive, send_renewed if renewed else send)


def _days() -> int:
    with db.tx() as conn:
        return auth.session_days(cfg.Config.load(conn))


async def _send(send, status: int, body: bytes, headers: list) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": headers + [(b"content-length", str(len(body)).encode()),
                                      (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


def origin(url: str) -> str:
    """https://sign-in.example.net/realm/x/ -> https://sign-in.example.net, for a CSP source; "" if not a plain host."""
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", p.netloc):
        return ""  # not a plain host: nothing extra, so the header can't be bent by what was typed
    return f"{p.scheme}://{p.netloc}"


def safe_next(value: str | None) -> str:
    """Where to go after signing in: a page on this site, and not one of the sign-in's own."""
    path = guard.local_path(value, "/")
    return "/" if path.startswith(("/sign-in", "/auth/", "/sign-out")) else path


def _from_proxy(request: Request) -> bool:
    """Whether the connection comes from a proxy in API_TRUSTED_PROXIES, whose forwarded headers are believed (#252)."""
    import ipaddress

    client = request.scope.get("client")
    try:
        ip = ipaddress.ip_address(client[0]) if client else None
    except ValueError:
        return False
    return ip is not None and any(ip in net for net in guard.parse_networks(os.environ.get("API_TRUSTED_PROXIES")))


def base_url(request: Request) -> str:
    """This site's address as the browser sees it. The forwarded headers count only from a trusted proxy (#252), as
    for the client's address: anyone else could name another host."""
    h = request.headers
    trusted = _from_proxy(request)
    proto = ((h.get("x-forwarded-proto") if trusted else None) or request.url.scheme).split(",")[0].strip()
    host = ((h.get("x-forwarded-host") if trusted else None) or h.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


def redirect_uri(request: Request) -> str:
    return base_url(request) + "/auth/callback"


def _signed_in(request: Request, account: dict, next_path: str) -> RedirectResponse:
    with db.tx() as conn:
        days = auth.session_days(cfg.Config.load(conn))
        token = auth.start_session(conn, account["id"], _device(request), days)
    to = "/waiting" if account["access"] == "waiting" else safe_next(next_path)
    r = RedirectResponse(to, status_code=303)
    r.headers.append("set-cookie", cookie_header(auth.COOKIE, token, days * 86400,
                                                 secure(_raw(request), request.url.scheme)).decode("latin-1"))
    return r


def _raw(request: Request) -> dict:
    return dict(request.scope.get("headers") or [])


def _device(request: Request) -> str:
    """A few words on the browser, for "Signed in now": never the full user agent string."""
    ua = request.headers.get("user-agent", "")
    browser = next((b for b in ("Firefox", "Edg", "Chrome", "Safari") if b in ua), "A browser")
    system = next((s for s in ("Android", "iPhone", "iPad", "Windows", "Mac OS", "Linux") if s in ua), "")
    browser = {"Edg": "Edge"}.get(browser, browser)
    return f"{browser} on {system.replace('Mac OS', 'macOS')}" if system else browser


def _templates():
    from .app import templates
    return templates


MESSAGES = {
    "wrong": "That username and password don't match. Check both and try again.",
    "off": "Signing in as the built-in admin is turned off. Sign in with {provider}.",
    "unreachable": "The sign-in provider isn't answering at {host}. Sign in as the built-in admin for now; tealeaves "
                   "tries it again on the next sign-in.",
    "expired": "The sign-in started more than 10 minutes ago, or in another browser, so it was cancelled. "
               "Start it again.",
    "refused": "The sign-in provider didn't sign you in. Start again, or ask its admin to check the tealeaves "
               "client.",
    "invalid": "The sign-in provider answered, but its answer couldn't be checked, so nobody was signed in. Ask the admin "
               "to run Test sign-in in Settings, Account, Sign-in.",
    "needs_key": "The sign-in provider signs its answers with the client secret, and this server has none, so "
                 "nobody was signed in. Ask its admin to choose a signing key for the tealeaves client.",
    "not_allowed": "The sign-in provider signed you in as {who}, but that account may not use this server. Ask "
                   "its admin to add it.",
    "turned_away": "An admin turned this account away. Ask them if you think that's wrong.",
    "oidc_off": "Single sign-on is turned off. Sign in as the built-in admin.",
}


def sign_in_context(conn) -> dict:
    c = auth.oidc_config(conn)
    on = c["enabled"] and bool(c["issuer"] and c["client_id"])
    return {"oidc_on": on, "provider": oidc.provider_name(c["issuer"], c["provider_name"]) if c["issuer"] else oidc.DEFAULT_NAME,
            "host": urlsplit(c["issuer"]).hostname or "", "builtin_on": c["builtin_enabled"],
            "builtin_ready": auth.builtin_password() is not None}


@router.get("/sign-in", response_class=HTMLResponse)
def sign_in_page(request: Request, next: str = "/", error: str = "", who: str = "", out: str = ""):
    token = request.cookies.get(auth.COOKIE)
    if token and lookup(token)[0]:
        return RedirectResponse(safe_next(next), status_code=303)
    with db.tx() as conn:
        ctx = sign_in_context(conn)
    msg = MESSAGES.get(error, "").format(provider=ctx["provider"], host=ctx["host"], who=who[:100] or "that user")
    return _templates().TemplateResponse(request, "sign_in.html", {**ctx, "next": safe_next(next), "error": msg,
                                                                    "out": bool(out)},
                                         headers={"cache-control": "no-store"})


@router.post("/sign-in")
def sign_in(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    address = guard.client_address(request.scope, guard.parse_networks(os.environ.get("API_TRUSTED_PROXIES")))
    with db.tx() as conn:
        result, value = auth.check_password(conn, username[:200], password[:1000], address)
        ctx = sign_in_context(conn)
        tz = cfg.tz(cfg.Config.load(conn))
    if result == "ok":
        log.info("signed in: the built-in admin")
        return _signed_in(request, value, next)
    if result == "locked":
        until = value.astimezone(tz)
        msg = (f"Too many tries from this device or for this username. Signing in as the built-in admin opens "
               f"again at {until:%H:%M}." + (f" {ctx['provider']} sign-in still works." if ctx["oidc_on"] else ""))
        status = 429
    else:
        log.warning("sign-in refused (%s) from %s", result, address)
        msg = MESSAGES[result].format(provider=ctx["provider"], host=ctx["host"], who="")
        status = 401
    return _templates().TemplateResponse(request, "sign_in.html",
                                         {**ctx, "next": safe_next(next), "error": msg, "out": False,
                                          "username": username[:200]},
                                         status_code=status, headers={"cache-control": "no-store"})


def _again(next_path: str, error: str) -> RedirectResponse:
    """Back to the page that asked to sign in again, with why that didn't work."""
    return RedirectResponse(f"{safe_next(next_path)}?error={quote(error)}", status_code=303)


def _not_again(kind: str) -> str:
    words = "it took longer than 10 minutes" if kind == "expired" else TEST_WORDS[kind]
    return f"Nothing was changed, as signing in again didn't work: {words}."


def sign_in_again(request: Request, next_path: str):
    """Send someone who is signed in with single sign-on to the provider once more, for what asks who they are (#595)."""
    return _oidc_redirect(request, "confirm", next_path)


def _oidc_redirect(request: Request, purpose: str, next_path: str):
    with db.tx() as conn:
        try:
            url, cookie = oidc.start(conn, redirect_uri(request), purpose, safe_next(next_path))
        except oidc.OidcError as e:
            if purpose == "confirm":
                return _again(next_path, _not_again(e.kind))
            if purpose == "test":
                auth.record_test(conn, False, None, e.kind)
                return RedirectResponse("/settings/signin#test", status_code=303)
            return RedirectResponse(f"/sign-in?error={'oidc_off' if e.kind == 'off' else e.kind}", status_code=303)
    r = RedirectResponse(url, status_code=303)
    r.headers.append("set-cookie", cookie_header(oidc.COOKIE, cookie, oidc.TTL,
                                                 secure(_raw(request), request.url.scheme), "/auth/").decode())
    return r


@router.get("/auth/oidc/start")
def oidc_start(request: Request, next: str = "/"):
    return _oidc_redirect(request, "sign_in", next)


TEST_WORDS = {"unreachable": "the provider isn't answering", "expired": "the test took longer than 10 minutes",
              "refused": "the provider refused the sign-in", "invalid": "its answer couldn't be checked",
              "needs_key": "the provider signs with the client secret (HS256) and none is set; choose a signing key "
                           "in the provider, or add the secret",
              "not_allowed": "that account may not sign in", "off": "the issuer URL or client ID is missing",
              "not_asked": "the provider doesn't say that you signed in just now. Use the built-in admin, or the line in .env", "someone_else": "that was another user than the one here"}


@router.get("/auth/callback")
def oidc_callback(request: Request):
    params = dict(request.query_params)
    p = oidc.pending(request.cookies.get(oidc.COOKIE))
    purpose = (p or {}).get("purpose", "sign_in")
    with db.tx() as conn:
        try:
            p, claims = oidc.finish(conn, params, request.cookies.get(oidc.COOKIE))
            who = oidc.username(claims)
            c = auth.oidc_config(conn)
            role = oidc.group_access(c, claims) if c["by_groups"] else None
            if not (role is not None if c["by_groups"] else oidc.allowed(conn, claims)):
                if c["by_groups"] and purpose != "test":
                    auth.turn_away_subject(conn, str(claims["sub"]))   # out of every group: it can't stay in
                raise oidc.OidcError("not_allowed", username=who)
        except oidc.OidcError as e:
            log.warning("OIDC %s refused: %s", purpose, e.kind)
            if purpose == "confirm":
                return _clear(_again((p or {}).get("next", "/"), _not_again(e.kind)))
            if purpose == "test":
                auth.record_test(conn, False, e.username, e.kind)
                return _clear(RedirectResponse("/settings/signin#test", status_code=303))
            q = f"error={e.kind}" + (f"&who={quote(e.username)}" if e.username else "")
            return _clear(RedirectResponse(f"/sign-in?{q}", status_code=303))
        if purpose == "test":
            auth.record_test(conn, True, who, "")
            return _clear(RedirectResponse("/settings/signin#test", status_code=303))
        if purpose == "confirm":
            if (at := oidc.signed_in_again(p, claims)) is None:
                return _clear(_again(p["next"], _not_again("not_asked")))
            if not auth.confirm_session(conn, request.cookies.get(auth.COOKIE), str(claims["sub"]), at):
                return _clear(_again(p["next"], _not_again("someone_else")))
            if role is not None:  # its groups may say something else by now
                auth.oidc_account(conn, str(claims["sub"]), who, role)
            return _clear(RedirectResponse(safe_next(p["next"]), status_code=303))
        account = auth.oidc_account(conn, str(claims["sub"]), who, role)
    if account["access"] == "turned_away":
        return _clear(RedirectResponse("/sign-in?error=turned_away", status_code=303))
    log.info("signed in with OIDC: account %s (%s)", account["id"], account["access"])
    return _clear(_signed_in(request, account, p.get("next", "/")))


def _clear(r):
    r.headers.append("set-cookie", f"{oidc.COOKIE}=; Path=/auth/; Max-Age=0; HttpOnly; SameSite=Lax")
    return r


@router.post("/sign-out")
def sign_out(request: Request):
    with db.tx() as conn:
        auth.end_session(conn, request.cookies.get(auth.COOKIE))
    r = RedirectResponse("/sign-in?out=1", status_code=303)
    r.headers.append("set-cookie", f"{auth.COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
    return r


@router.get("/waiting", response_class=HTMLResponse)
def waiting(request: Request):
    account = request.state.account
    if account["access"] != "waiting":
        return RedirectResponse("/", status_code=303)
    return _templates().TemplateResponse(request, "waiting.html", {"account": account},
                                         headers={"cache-control": "no-store"})


@router.get("/waiting/status")
def waiting_status(request: Request):
    return JSONResponse({"access": request.state.account["access"]}, headers={"cache-control": "no-store"})


# ---------------------------------------------------------------- Settings, Account, Sign-in

def settings_context(request: Request, conn, tz) -> dict:
    c = auth.oidc_config(conn)
    me = request.state.account
    test = c["last_test"]
    if test:
        at = datetime.fromisoformat(test["at"]).astimezone(tz)
        test = {**test, "when": f"{at:%H:%M}" if at.date() == datetime.now(tz).date() else f"{at:%-d %b %H:%M}",
                "words": TEST_WORDS.get(test.get("reason") or "", "")}
    sessions = [{**s, "last_seen_at": s["last_seen_at"].astimezone(tz)} for s in auth.sessions_of(conn, me["id"])]
    accounts = [{**a, "created_at": a["created_at"].astimezone(tz)} for a in auth.accounts(conn)]
    return {"oidc": c, "test": test, "accounts": accounts, "me": me, "sessions": sessions,
            "redirect_uri": redirect_uri(request), "oidc_admins": auth.oidc_admins(conn),
            "builtin_ready": auth.builtin_password() is not None,
            "days": auth.session_days(cfg.Config.load(conn)),
            "max_days": auth.session_max_days(cfg.Config.load(conn)),
            "provider": oidc.provider_name(c["issuer"], c["provider_name"]) if c["issuer"] else oidc.DEFAULT_NAME}


def summary(conn) -> str:
    """Sign-in in a few words, for its row under Account."""
    n, waiting = conn.execute("""SELECT count(*) FILTER (WHERE access IN ('admin', 'user')),
                                        count(*) FILTER (WHERE access = 'waiting') FROM accounts""").fetchone()
    return (f"{n} account{'s' if n != 1 else ''}, single sign-on {'on' if auth.oidc_config(conn)['enabled'] else 'off'}"
            + (f", {waiting} waiting" if waiting else ""))


def _back(msg: str = "", error: str = "", anchor: str = "") -> RedirectResponse:
    q = f"?msg={quote(msg)}" if msg else (f"?error={quote(error)}" if error else "")
    return RedirectResponse(f"/settings/signin{q}{'#' + anchor if anchor else ''}", status_code=303)


@router.post("/settings/signin/oidc")
def save_oidc(request: Request, enabled: str = Form(""), issuer: str = Form(""), client_id: str = Form(""),
              client_secret: str = Form(""), allow_kind: str = Form("group"), allow_value: str = Form("")):
    with db.tx() as conn:
        try:
            auth.save_oidc(conn, enabled=bool(enabled), issuer=issuer[:500], client_id=client_id[:200],
                           allow_kind=allow_kind, allow_value=allow_value[:200],
                           secret=client_secret[:1000] or None)
        except auth.AuthError as e:
            return _back(error=str(e), anchor="sso")
    oidc.forget_cache()
    return _back(msg="Single sign-on settings saved.", anchor="sso")


@router.post("/settings/signin/test")
def test_oidc(request: Request):
    return _oidc_redirect(request, "test", "/settings/signin")


@router.post("/settings/signin/accounts/{account_id}")
def decide(account_id: int, action: str = Form("")):
    with db.tx() as conn:
        try:
            acc = auth.decide(conn, account_id,
                              {"admin": "admin", "user": "user", "turn_away": "turned_away"}.get(action, ""))
        except auth.AuthError as e:
            return _back(error=str(e), anchor="accounts")
    done = {"admin": "is an admin now", "user": "is a user now, reading only"}.get(acc["access"], "was turned away")
    return _back(msg=f"{acc['username']} {done}.", anchor="accounts")


@router.post("/settings/signin/builtin")
def builtin(request: Request, on: str = Form("1")):
    turn_on = on == "1"
    with db.tx() as conn:
        try:
            auth.set_builtin(conn, turn_on)
        except auth.AuthError as e:
            return _back(error=str(e), anchor="builtin")
    if not turn_on and request.state.account["provider"] == "builtin":
        return RedirectResponse("/sign-in?out=1", status_code=303)
    return _back(msg="The built-in admin is " + ("on." if turn_on else "off. Only single sign-on signs in now."),
                 anchor="builtin")


@router.post("/settings/signin/sign-out-others")
def sign_out_others(request: Request):
    with db.tx() as conn:
        n = auth.end_other_sessions(conn, request.state.account["id"], request.cookies.get(auth.COOKIE))
    return _back(msg=f"Signed out on {n} other device{'s' if n != 1 else ''}.", anchor="sessions")

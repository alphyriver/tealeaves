"""Sign in with Authentik, or any OpenID Connect provider (#6): the authorization code flow with PKCE.

start() sends the browser to the provider with a fresh state, nonce and PKCE verifier, kept in a short-lived
cookie encrypted with secrets/session.key (so nothing is written to the database for a sign-in that is never
finished). finish() checks the state, swaps the code for tokens, and checks the ID token: its signature (keys
from the provider's JWKS, or the client secret for HS256), issuer, audience, expiry and nonce. Then the user must
be the allowed user or in the allowed group.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken

from .. import auth
from .. import config as cfg

COOKIE = "tl_oidc"
TTL = 600                              # seconds a sign-in may take before it is cancelled
ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256", "HS256"]
_DISCOVERY: dict[str, tuple[float, dict]] = {}
_JWKS: dict[str, tuple[float, dict]] = {}
CACHE = 3600


class OidcError(Exception):
    """Sign-in with the provider didn't work. kind says which message the sign-in page shows."""

    def __init__(self, kind: str, detail: str = "", username: str | None = None):
        super().__init__(detail or kind)
        self.kind = kind            # unreachable, expired, refused, invalid, needs_key, not_allowed, off
        self.username = username


def client() -> httpx.Client:
    """The HTTP client for the provider; tests swap it for one with a fake provider."""
    return httpx.Client(timeout=10, follow_redirects=False)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _fernet() -> Fernet:
    return Fernet(cfg.read_secret("session.key").encode())


def discovery(issuer: str) -> dict:
    hit = _DISCOVERY.get(issuer)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        with client() as h:
            r = h.get(issuer.rstrip("/") + "/.well-known/openid-configuration")
            r.raise_for_status()
            doc = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OidcError("unreachable", type(e).__name__) from None
    if not isinstance(doc, dict):
        raise OidcError("invalid", "the discovery document isn't an object")
    if str(doc.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
        raise OidcError("invalid", "the discovery document names another issuer")
    for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not doc.get(k):
            raise OidcError("invalid", f"the discovery document has no {k}")
    _DISCOVERY[issuer] = (time.monotonic() + CACHE, doc)
    return doc


def forget_cache() -> None:
    _DISCOVERY.clear()
    _JWKS.clear()


def provider_name(issuer: str) -> str:
    """What the button says: Authentik for an Authentik issuer, else the issuer's host."""
    from urllib.parse import urlsplit
    if "/application/o/" in issuer:
        return "Authentik"
    return urlsplit(issuer).hostname or "your sign-in provider"


def start(conn, redirect_uri: str, purpose: str = "sign_in", next_path: str = "/") -> tuple[str, str]:
    """(the provider's sign-in URL, the value for the tl_oidc cookie)."""
    c = auth.oidc_config(conn)
    if not (c["issuer"] and c["client_id"]) or (purpose == "sign_in" and not c["enabled"]):
        raise OidcError("off")
    doc = discovery(c["issuer"])
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    query = {"response_type": "code", "client_id": c["client_id"], "redirect_uri": redirect_uri,
             "scope": "openid profile email", "state": state, "nonce": nonce,
             "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
    if purpose == "test":
        query["prompt"] = "login"  # a test signs in afresh, so it shows who the provider returns
    pending = {"state": state, "nonce": nonce, "verifier": verifier, "purpose": purpose,
               "next": next_path, "redirect_uri": redirect_uri}
    cookie = _fernet().encrypt(json.dumps(pending).encode()).decode()
    return doc["authorization_endpoint"] + "?" + urlencode(query), cookie


def pending(cookie: str | None) -> dict | None:
    """The sign-in started in this browser, if it is less than TTL seconds old."""
    if not cookie:
        return None
    try:
        return json.loads(_fernet().decrypt(cookie.encode(), ttl=TTL))
    except (InvalidToken, ValueError):
        return None


def _jwks(uri: str, refresh: bool = False) -> dict:
    hit = _JWKS.get(uri)
    if hit and hit[0] > time.monotonic() and not refresh:
        return hit[1]
    try:
        with client() as h:
            r = h.get(uri)
            r.raise_for_status()
            keys = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OidcError("unreachable", type(e).__name__) from None
    _JWKS[uri] = (time.monotonic() + CACHE, keys)
    return keys


def _signing_key(token: str, doc: dict, secret: str):
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise OidcError("invalid", "the ID token isn't a JWT") from None
    alg = header.get("alg")
    if alg not in ALGORITHMS:
        raise OidcError("invalid", "the ID token is signed with an algorithm tealeaves doesn't accept")
    if alg == "HS256":
        if not secret:
            raise OidcError("needs_key", "an HS256 ID token can't be checked without a client secret")
        return secret, alg
    kid = header.get("kid")
    for refresh in (False, True):  # the provider may have rotated its keys since they were cached
        for k in _jwks(doc["jwks_uri"], refresh).get("keys", []):
            if kid is None or k.get("kid") == kid:
                try:
                    return jwt.PyJWK(k, algorithm=alg).key, alg
                except jwt.PyJWTError:
                    raise OidcError("invalid", "the provider's key doesn't fit the ID token's algorithm") from None
    raise OidcError("invalid", "the ID token is signed with a key the provider doesn't list")


def finish(conn, params: dict, cookie: str | None) -> tuple[dict, dict]:
    """Check the provider's answer. Returns (the pending sign-in, the ID token's claims), or raises OidcError."""
    p = pending(cookie)
    if p is None:
        raise OidcError("expired")
    if not hmac.compare_digest(str(params.get("state", "")), p["state"]):
        raise OidcError("expired", "the state doesn't match this browser's sign-in")
    if params.get("error"):
        raise OidcError("refused", str(params.get("error"))[:80])
    code = params.get("code")
    if not code:
        raise OidcError("invalid", "no code")
    c = auth.oidc_config(conn)
    secret = auth.client_secret(conn) or ""
    doc = discovery(c["issuer"])
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect_uri"],
            "code_verifier": p["verifier"], "client_id": c["client_id"]}
    methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    basic = None
    if not secret:
        pass  # a public client (#189): client_id and the PKCE verifier are the whole proof
    elif "client_secret_basic" in methods:
        basic = (c["client_id"], secret)
    else:
        form["client_secret"] = secret
    try:
        with client() as h:
            r = h.post(doc["token_endpoint"], data=form, auth=basic, headers={"Accept": "application/json"})
            tokens = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OidcError("unreachable", type(e).__name__) from None
    if r.status_code != 200 or "id_token" not in tokens:
        raise OidcError("refused", str(tokens.get("error", r.status_code))[:80])
    token = tokens["id_token"]
    key, alg = _signing_key(token, doc, secret)
    try:
        claims = jwt.decode(token, key, algorithms=[alg], audience=c["client_id"], issuer=doc["issuer"],
                            options={"require": ["exp", "iat", "sub"]}, leeway=60)
    except jwt.PyJWTError as e:
        raise OidcError("invalid", type(e).__name__) from None
    if not hmac.compare_digest(str(claims.get("nonce", "")), p["nonce"]):
        raise OidcError("invalid", "the nonce doesn't match")
    return p, claims


def username(claims: dict) -> str:
    return str(claims.get("preferred_username") or claims.get("email") or claims["sub"])[:100]


def allowed(conn, claims: dict) -> bool:
    c = auth.oidc_config(conn)
    want = c["allow_value"].strip().lower()
    if not want:
        return False
    if c["allow_kind"] == "user":
        return username(claims).lower() == want
    groups = claims.get("groups") or []
    return isinstance(groups, list) and want in (str(g).lower() for g in groups)

"""Sign-in (#6): every page needs a session; the built-in admin signs in with the admin_password secret; single sign-on
accounts (OIDC, against a fake provider here) wait until an admin lets them in; the built-in admin can be turned
off only while an OIDC account is an admin. Against a real Postgres, through the real sign-in gate."""
import base64
import hashlib
import os
import re
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa

from test_run_pins import _run

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")

ISSUER = "https://auth.example.net/application/o/tealeaves"
PASSWORD = "correct horse battery staple"


@pytest.fixture()
def secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    (tmp_path / "admin_password").write_text(PASSWORD + "\n")
    (tmp_path / "session.key").write_text(Fernet.generate_key().decode())
    return tmp_path


@pytest.fixture()
def app(conn, secrets, real_sign_in):
    from tealeaves import auth
    from tealeaves.api import oidc
    from tealeaves.api.app import app
    auth.ensure_builtin(conn)
    conn.commit()
    oidc.forget_cache()
    yield app
    oidc.forget_cache()


def client(app, **kw):
    from fastapi.testclient import TestClient
    return TestClient(app, follow_redirects=False, **kw)


def admin(app):
    c = client(app)
    r = c.post("/sign-in", data={"username": "admin", "password": PASSWORD, "next": "/"})
    assert r.status_code == 303, r.text
    return c


# ---------------------------------------------------------------- the gate

def test_pages_need_a_session(app):
    c = client(app)
    r = c.get("/people?page=2")
    assert r.status_code == 303 and r.headers["location"] == "/sign-in?next=%2Fpeople%3Fpage%3D2"
    assert c.get("/").headers["location"] == "/sign-in"
    assert c.post("/settings/account").status_code == 303            # a form post too
    assert c.get("/people", headers={"HX-Request": "true"}).status_code == 401   # htmx gets 401, not a page
    assert c.get("/", headers={"X-Tealeaves-Live": "1"}).status_code == 401      # live.js too
    assert c.get("/healthz").status_code == 200
    assert c.get("/static/tealeaves.css").status_code == 200
    assert c.get("/sign-in").status_code == 200


def test_built_in_admin_signs_in_and_out(app, conn):
    c = client(app)
    r = c.post("/sign-in", data={"username": "Admin", "password": PASSWORD, "next": "/people"})
    assert r.status_code == 303 and r.headers["location"] == "/people"
    cookie = r.headers["set-cookie"]
    assert "tl_session=" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie
    assert "Secure" not in cookie                                  # plain http on the LAN
    page = c.get("/people")
    assert page.status_code == 200 and "Signed in as admin" in page.text
    assert c.get("/sign-in?next=/chats").headers["location"] == "/chats"   # already signed in
    token = c.cookies.get("tl_session")
    stored = conn.execute("SELECT token_hash FROM auth_sessions").fetchone()[0]
    assert bytes(stored) == hashlib.sha256(token.encode()).digest()       # only the hash is kept
    r = c.post("/sign-out")
    assert r.headers["location"] == "/sign-in?out=1" and "Max-Age=0" in r.headers["set-cookie"]
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM auth_sessions").fetchone()[0] == 0
    assert "You're signed out." in c.get("/sign-in?out=1").text
    assert c.get("/people").status_code == 303


def test_secure_cookie_behind_https(app):
    r = client(app).post("/sign-in", data={"username": "admin", "password": PASSWORD},
                         headers={"X-Forwarded-Proto": "https"})
    assert "Secure" in r.headers["set-cookie"]


def test_wrong_tries_say_the_same_and_then_wait(app, conn):
    c = client(app)
    wrong_pw = c.post("/sign-in", data={"username": "admin", "password": "not the password"})
    wrong_user = c.post("/sign-in", data={"username": "root", "password": PASSWORD})
    assert wrong_pw.status_code == wrong_user.status_code == 401
    msg = "That username and password don&#39;t match. Check both and try again."
    assert msg in wrong_pw.text and msg in wrong_user.text
    assert PASSWORD not in wrong_user.text and 'value="root"' in wrong_user.text   # the username is kept
    for _ in range(4):
        c.post("/sign-in", data={"username": "admin", "password": "still wrong"})
    r = c.post("/sign-in", data={"username": "admin", "password": PASSWORD})   # right, but too many tries
    assert r.status_code == 429 and "opens again at" in r.text
    conn.rollback()
    conn.execute("UPDATE auth_failures SET at = at - interval '16 minutes'")
    conn.commit()
    assert client(app).post("/sign-in", data={"username": "admin", "password": PASSWORD}).status_code == 303


def test_tries_per_address(app, conn):
    from tealeaves import auth
    for _ in range(auth.ADDRESS_TRIES):
        conn.execute("INSERT INTO auth_failures (key) VALUES (%s)", ("ip:testclient",))
    conn.commit()
    assert client(app).post("/sign-in", data={"username": "admin", "password": PASSWORD}).status_code == 429


def test_tries_per_client_behind_a_trusted_proxy(app, conn, monkeypatch):
    """Through the proxy, each client has its own count (#211), and the header counts only from the proxy."""
    from tealeaves import auth
    monkeypatch.setenv("API_TRUSTED_PROXIES", "10.20.0.1")
    proxy = client(app, client=("10.20.0.1", 4000))
    wrong = {"username": "admin", "password": "wrong"}
    for _ in range(auth.ADDRESS_TRIES):
        conn.execute("INSERT INTO auth_failures (key) VALUES ('ip:192.168.1.9')")
    conn.commit()
    assert proxy.post("/sign-in", data=wrong, headers={"x-forwarded-for": "192.168.1.9"}).status_code == 429
    assert proxy.post("/sign-in", data=wrong, headers={"x-forwarded-for": "192.168.1.10"}).status_code == 401
    keys = [r[0] for r in conn.execute("SELECT key FROM auth_failures WHERE key LIKE 'ip:%' AND key <> "
                                       "'ip:192.168.1.9'")]
    assert keys == ["ip:192.168.1.10"]
    # from anywhere else the header is ignored: the count is the connecting address's
    direct = client(app, client=("192.168.1.50", 4000))
    assert direct.post("/sign-in", data=wrong, headers={"x-forwarded-for": "192.168.1.9"}).status_code == 401
    assert conn.execute("SELECT count(*) FROM auth_failures WHERE key = 'ip:192.168.1.50'").fetchone()[0] == 1


def test_no_or_short_secret_means_no_sign_in(app, secrets):
    (secrets / "admin_password").unlink()
    r = client(app).post("/sign-in", data={"username": "admin", "password": ""})
    assert r.status_code == 401
    assert "has no password of at least 12 characters" in client(app).get("/sign-in").text
    page = client(app).get("/sign-in").text   # the setup that keeps it elsewhere
    assert "app/secrets/admin_password" in page and "tealeaves-demo" not in page
    (secrets / "admin_password").write_text("short")
    assert client(app).post("/sign-in", data={"username": "admin", "password": "short"}).status_code == 401


def test_sessions_expire_and_renew(app, conn):
    c = admin(app)
    conn.rollback()
    conn.execute("UPDATE auth_sessions SET last_seen_at = now() - interval '2 hours'")
    conn.commit()
    r = c.get("/people")
    assert r.status_code == 200 and "tl_session=" in r.headers.get("set-cookie", "")   # renewed, a new Max-Age
    assert "Max-Age=604800" in r.headers["set-cookie"]
    conn.rollback()
    left = conn.execute("SELECT expires_at - now() FROM auth_sessions").fetchone()[0]
    assert left > timedelta(days=6, hours=23)
    assert "set-cookie" not in c.get("/people").headers                     # not again within the hour
    conn.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 second'")
    conn.commit()
    assert c.get("/people").status_code == 303


def test_next_stays_on_this_site():
    from tealeaves.api.signin import safe_next
    assert safe_next("/people?page=2") == "/people?page=2"
    for bad in ("//evil.example", "https://evil.example/", "/\\evil.example", "people", "", None,
                "/sign-in?next=/x", "/auth/callback", "/\t/evil.example", "/sign-out"):
        assert safe_next(bad) == "/"


def test_device_words():
    from types import SimpleNamespace
    from tealeaves.api.signin import _device
    req = SimpleNamespace(headers={"user-agent": "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko Firefox/140.0"})
    assert _device(req) == "Firefox on Linux"
    assert _device(SimpleNamespace(headers={})) == "A browser"


# ---------------------------------------------------------------- single sign-on (a fake OIDC provider)

class Provider:
    """An OIDC provider in a box: discovery, JWKS and a token endpoint that checks the PKCE verifier."""

    def __init__(self, alg="RS256", groups=("tealeaves",), username="sam", sub="sub-1", secret="client-secret-0123"):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.alg, self.groups, self.username, self.sub, self.secret = alg, list(groups), username, sub, secret
        self.challenge = self.nonce = None
        self.claims = {}
        self.down = False
        self.token_calls = 0

    def authorize(self, url: str) -> str:
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["code_challenge_method"] == "S256" and q["response_type"] == "code"
        self.challenge, self.nonce = q["code_challenge"], q["nonce"]
        return q["state"]

    def id_token(self) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER + "/", "aud": "tealeaves", "sub": self.sub, "iat": now, "exp": now + 300,
                  "nonce": self.nonce, "preferred_username": self.username, "groups": self.groups, **self.claims}
        if self.alg == "HS256":
            return jwt.encode(claims, self.secret or "a-secret-only-the-provider-has", algorithm="HS256")
        return jwt.encode(claims, self.key, algorithm=self.alg, headers={"kid": "k1"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={
                "issuer": ISSUER + "/", "authorization_endpoint": "https://auth.example.net/application/o/authorize/",
                "token_endpoint": "https://auth.example.net/application/o/token/",
                "jwks_uri": ISSUER + "/jwks/", "token_endpoint_auth_methods_supported": ["client_secret_basic"]})
        if path.endswith("/jwks/"):
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "use": "sig"}]})
        if path.endswith("/token/"):
            self.token_calls += 1
            form = parse_qs(request.content.decode())
            if self.secret:
                basic = base64.b64decode(request.headers["authorization"].split()[1]).decode()
                ok = basic == f"tealeaves:{self.secret}"
            else:   # a public client: no secret anywhere, the client ID in the form
                ok = "authorization" not in request.headers and "client_secret" not in form \
                    and form["client_id"] == ["tealeaves"]
            if not ok or form["code"][0] != "the-code":
                return httpx.Response(400, json={"error": "invalid_grant"})
            verifier = form["code_verifier"][0].encode()
            if base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode() != self.challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": self.id_token(), "access_token": "x", "token_type": "Bearer"})
        return httpx.Response(404)


@pytest.fixture()
def provider(monkeypatch):
    from tealeaves.api import oidc
    p = Provider()
    monkeypatch.setattr(oidc, "client", lambda: httpx.Client(transport=httpx.MockTransport(p.handle)))
    return p


def set_up_oidc(c, **over):
    form = {"enabled": "1", "issuer": ISSUER + "/", "client_id": "tealeaves", "client_secret": "client-secret-0123",
            "allow_kind": "group", "allow_value": "tealeaves", **over}
    r = c.post("/settings/signin/oidc", data=form)
    assert r.status_code == 303 and "error" not in r.headers["location"], r.headers["location"]


def oidc_sign_in(app, provider, code="the-code", state=None):
    c = client(app)
    r = c.get("/auth/oidc/start?next=/chats")
    assert r.status_code == 303 and r.headers["location"].startswith("https://auth.example.net/application/o/authorize/")
    got_state = provider.authorize(r.headers["location"])
    return c, c.get(f"/auth/callback?code={code}&state={state or got_state}")


def test_sso_account_waits_then_gets_in(app, conn, provider):
    a = admin(app)
    set_up_oidc(a)
    page = client(app).get("/sign-in").text
    assert "Sign in with SSO" in page and "or as the built-in admin" in page
    c, r = oidc_sign_in(app, provider)
    assert r.status_code == 303 and r.headers["location"] == "/waiting"
    assert "tl_oidc=;" in r.headers["set-cookie"] or "tl_oidc=; " in str(r.headers.get_list("set-cookie"))
    assert c.get("/people").headers["location"] == "/waiting"          # nothing else opens
    assert c.get("/people", headers={"HX-Request": "true"}).status_code == 401
    w = c.get("/waiting")
    assert w.status_code == 200 and "sam" in w.text and "tealeaves auth make-admin sam" in w.text
    assert c.get("/waiting/status").json() == {"access": "waiting"}
    settings = a.get("/settings/signin").text
    assert "Make admin" in settings and "Waiting since" in settings
    conn.rollback()
    acc = conn.execute("SELECT id, access FROM accounts WHERE provider = 'oidc'").fetchone()
    assert acc[1] == "waiting"
    r = a.post(f"/settings/signin/accounts/{acc[0]}", data={"action": "admin"})
    assert "sam+is+an+admin+now" in r.headers["location"] or "sam%20is%20an%20admin%20now" in r.headers["location"]
    assert c.get("/waiting/status").json() == {"access": "admin"}
    assert c.get("/waiting").headers["location"] == "/"
    assert c.get("/people").status_code == 200
    # signing in again goes straight to where it was going
    c2, r2 = oidc_sign_in(app, provider)
    assert r2.headers["location"] == "/chats"


def test_hs256_tokens_signed_with_the_client_secret(app, provider):
    provider.alg = "HS256"
    set_up_oidc(admin(app))
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/waiting"


def test_public_client_signs_in_without_a_secret(app, conn, provider):
    """#189: a provider set up as a public client has no secret; PKCE is the proof."""
    provider.secret = ""
    a = admin(app)
    set_up_oidc(a, client_secret="")
    page = a.get("/settings/signin").text
    assert "public client" in page and "Ends in" not in page
    assert '<button disabled>Test sign-in' not in page
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/waiting" and provider.token_calls == 1


def test_hs256_without_a_secret_is_refused(app, conn, provider):
    provider.secret, provider.alg = "", "HS256"
    set_up_oidc(admin(app), client_secret="")
    c, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=needs_key"
    assert "choose a signing key" in c.get(r.headers["location"]).text
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM accounts WHERE provider = 'oidc'").fetchone()[0] == 0


@pytest.mark.parametrize("change,kind", [
    ({"aud": "someone-else"}, "invalid"), ({"iss": "https://evil.example/"}, "invalid"),
    ({"exp": int(time.time()) - 3600}, "invalid"), ({"nonce": "another"}, "invalid")])
def test_bad_id_tokens_sign_nobody_in(app, conn, provider, change, kind):
    set_up_oidc(admin(app))
    provider.claims = change
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == f"/sign-in?error={kind}"
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM accounts WHERE provider = 'oidc'").fetchone()[0] == 0


def test_answers_that_dont_fit_this_sign_in(app, provider):
    set_up_oidc(admin(app))
    _, r = oidc_sign_in(app, provider, state="not-the-state")
    assert r.headers["location"] == "/sign-in?error=expired"
    _, r = oidc_sign_in(app, provider, code="wrong-code")
    assert r.headers["location"] == "/sign-in?error=refused"
    c = client(app)
    assert c.get("/auth/callback?code=the-code&state=x").headers["location"] == "/sign-in?error=expired"  # no cookie
    c, _ = client(app), None
    r = c.get("/auth/oidc/start")
    state = provider.authorize(r.headers["location"])
    assert c.get(f"/auth/callback?error=access_denied&state={state}").headers["location"] == "/sign-in?error=refused"
    msg = client(app).get("/sign-in?error=expired").text
    assert "more than 10 minutes ago" in msg


def test_only_the_allowed_group_or_user(app, conn, provider):
    a = admin(app)
    set_up_oidc(a)
    provider.groups = ["family"]
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=not_allowed&who=sam"
    assert "signed you in as sam, but that account may not use this server" in client(app).get(r.headers["location"]).text
    set_up_oidc(a, allow_kind="user", allow_value="SAM")
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/waiting"


def test_turned_away_accounts_stay_out(app, conn, provider):
    a = admin(app)
    set_up_oidc(a)
    c, _ = oidc_sign_in(app, provider)
    conn.rollback()
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'").fetchone()[0]
    a.post(f"/settings/signin/accounts/{acc}", data={"action": "turn_away"})
    assert c.get("/waiting/status").status_code == 303                   # its session ended
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=turned_away"


def test_provider_down(app, provider):
    set_up_oidc(admin(app))
    provider.down = True
    from tealeaves.api import oidc
    oidc.forget_cache()
    r = client(app).get("/auth/oidc/start")
    assert r.headers["location"] == "/sign-in?error=unreachable"
    assert "isn&#39;t answering at auth.example.net" in client(app).get(r.headers["location"]).text


def test_oidc_settings_checks(app, conn, secrets):
    a = admin(app)
    for form, words in (({"issuer": "http://auth.example.net"}, "https"),
                        ({"client_id": ""}, "Fill+in"), ({"allow_kind": "anyone"}, "group")):
        r = a.post("/settings/signin/oidc", data={"enabled": "1", "issuer": ISSUER, "client_id": "tealeaves",
                                                   "allow_kind": "group", "allow_value": "x", "client_secret": "s" * 20,
                                                   **form})
        assert "error=" in r.headers["location"] and words.replace("+", "%20") in r.headers["location"] \
            or words in r.headers["location"]
    r = a.post("/settings/signin/oidc", data={"enabled": "1", "issuer": ISSUER, "client_id": "tealeaves",
                                               "allow_kind": "group", "allow_value": "x"})
    assert "error=" not in r.headers["location"]                          # no secret is a public client (#189)
    set_up_oidc(a, client_secret="abcdefghijklmnop-k7Qz")
    page = a.get("/settings/signin").text
    assert "…k7Qz" in page and "abcdefghijklmnop" not in page
    assert "http://testserver/auth/callback" in page
    conn.rollback()
    enc = conn.execute("SELECT client_secret_enc FROM auth_config").fetchone()[0]
    assert "k7Qz" not in enc                                             # encrypted with session.key
    (secrets / "oidc_client_secret").write_text("from-the-secret-file-9xYz")
    page = a.get("/settings/signin").text
    assert "…9xYz" in page and "wins over one entered here" in page


def test_test_sign_in_records_without_signing_in(app, conn, provider):
    a = admin(app)
    set_up_oidc(a, enabled="")
    r = a.post("/settings/signin/test")
    assert r.status_code == 303 and "prompt=login" in r.headers["location"]
    state = provider.authorize(r.headers["location"])
    r = a.get(f"/auth/callback?code=the-code&state={state}")
    assert r.headers["location"] == "/settings/signin#test"
    assert "Passed at" in a.get("/settings/signin").text and "returned sam, who may sign in" in a.get("/settings/signin").text
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM accounts WHERE provider = 'oidc'").fetchone()[0] == 0
    provider.groups = []
    r = a.post("/settings/signin/test")
    state = provider.authorize(r.headers["location"])
    a.get(f"/auth/callback?code=the-code&state={state}")
    assert "Failed at" in a.get("/settings/signin").text and "may not sign in (sam)" in a.get("/settings/signin").text
    provider.down = True
    from tealeaves.api import oidc
    oidc.forget_cache()
    assert a.post("/settings/signin/test").headers["location"] == "/settings/signin#test"
    assert "isn&#39;t answering" in a.get("/settings/signin").text
    # with single sign-on off, the sign-in page offers only the built-in admin
    assert "Sign in with SSO" not in client(app).get("/sign-in").text
    assert client(app).get("/auth/oidc/start").headers["location"] == "/sign-in?error=oidc_off"


# ---------------------------------------------------------------- turning the built-in admin off

def test_built_in_admin_off_only_with_an_sso_admin(app, conn, provider):
    a = admin(app)
    r = a.post("/settings/signin/builtin", data={"on": "0"})
    assert "error=" in r.headers["location"]
    set_up_oidc(a)
    c, _ = oidc_sign_in(app, provider)
    conn.rollback()
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'").fetchone()[0]
    a.post(f"/settings/signin/accounts/{acc}", data={"action": "admin"})
    r = a.post("/settings/signin/builtin", data={"on": "0"})
    assert r.headers["location"] == "/sign-in?out=1"
    assert a.get("/people").status_code == 303                           # its session ended
    r = client(app).post("/sign-in", data={"username": "admin", "password": PASSWORD})
    assert r.status_code == 401 and "turned off" in r.text
    page = client(app).get("/sign-in").text
    assert 'name="password"' not in page and "tealeaves auth admin on" in page
    # the only admin can't be turned away while the built-in admin is off
    r = c.post(f"/settings/signin/accounts/{acc}", data={"action": "turn_away"})
    assert "only%20admin" in r.headers["location"] or "only+admin" in r.headers["location"]
    r = c.post("/settings/signin/builtin", data={"on": "1"})
    assert "msg=" in r.headers["location"]
    assert client(app).post("/sign-in", data={"username": "admin", "password": PASSWORD}).status_code == 303


def test_sign_out_on_other_devices(app, conn):
    a, b = admin(app), admin(app)
    page = a.get("/settings/signin").text
    assert "Sign out on other devices" in page
    r = a.post("/settings/signin/sign-out-others")
    assert "1%20other%20device" in r.headers["location"] or "1+other+device" in r.headers["location"]
    assert b.get("/people").status_code == 303 and a.get("/people").status_code == 200


# ---------------------------------------------------------------- the CLI

def test_cli(app, conn, provider, capsys):
    from tealeaves.__main__ import main
    a = admin(app)
    set_up_oidc(a)
    oidc_sign_in(app, provider)
    main(["auth", "accounts"])
    out = capsys.readouterr().out
    assert "admin" in out and "sam" in out and "waiting" in out and "built-in admin: on" in out
    main(["auth", "make-admin", "sam"])
    assert "sam is an admin now" in capsys.readouterr().out
    main(["auth", "admin", "off"])
    main(["auth", "admin", "on"])
    assert "built-in admin: on" in capsys.readouterr().out
    main(["auth", "turn-away", "sam"])
    assert "turned away" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="First make an account from single sign-on an admin"):
        main(["auth", "admin", "off"])
    with pytest.raises(SystemExit, match="no account"):
        main(["auth", "make-admin", "nobody"])
    with pytest.raises(SystemExit, match="built-in admin is turned on or off"):
        main(["auth", "make-admin", "1"])
    with pytest.raises(SystemExit, match="usage"):
        main(["auth", "admin", "maybe"])
    with pytest.raises(SystemExit, match="usage"):
        main(["auth", "make-admin"])


def test_tokens_that_cant_be_checked(app, conn, provider, monkeypatch):
    """A malformed token, an algorithm tealeaves doesn't take, a key the provider doesn't list or a key that doesn't
    fit: each signs nobody in and says the answer couldn't be checked, never an error page."""
    set_up_oidc(admin(app))
    for token in ("not-a-jwt", jwt.encode({"sub": "x"}, None, algorithm="none")):
        monkeypatch.setattr(provider, "id_token", lambda token=token: token)
        _, r = oidc_sign_in(app, provider)
        assert r.headers["location"] == "/sign-in?error=invalid"
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    claims = {"iss": ISSUER + "/", "aud": "tealeaves", "sub": "s", "iat": now, "exp": now + 60}
    monkeypatch.setattr(provider, "id_token", lambda: jwt.encode({**claims, "nonce": provider.nonce}, other,
                                                                 algorithm="RS256", headers={"kid": "k9"}))
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=invalid"          # a key the provider doesn't list
    monkeypatch.setattr(provider, "id_token", lambda: jwt.encode({**claims, "nonce": provider.nonce}, other,
                                                                 algorithm="RS256", headers={"kid": "k1"}))
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=invalid"          # listed, but not the key that signed it
    from cryptography.hazmat.primitives.asymmetric import ec
    eckey = ec.generate_private_key(ec.SECP256R1())
    monkeypatch.setattr(provider, "id_token", lambda: jwt.encode({**claims, "nonce": provider.nonce}, eckey,
                                                                 algorithm="ES256", headers={"kid": "k1"}))
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=invalid"          # the RSA key can't check an ES256 token
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM accounts WHERE provider = 'oidc'").fetchone()[0] == 0


def test_discovery_that_doesnt_fit(app, provider, monkeypatch):
    from tealeaves.api import oidc
    a = admin(app)
    set_up_oidc(a)
    for doc in ([1, 2], {"issuer": "https://elsewhere.example/"}, {"issuer": ISSUER + "/"}):
        oidc.forget_cache()
        monkeypatch.setattr(oidc, "client", lambda doc=doc: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=doc))))
        assert client(app).get("/auth/oidc/start").headers["location"] == "/sign-in?error=invalid"


def test_waiting_and_turned_away_words():
    from tealeaves.api.signin import MESSAGES
    assert "turned this account away" in MESSAGES["turned_away"]


def test_small_cases(app, conn, secrets, provider, monkeypatch):
    """The edges: a bad session length, decisions that can't be made, a replaced session.key, another provider's
    name, a callback with no code, a provider that takes the secret in the form, and an empty allow list."""
    from types import SimpleNamespace

    from tealeaves import auth
    from tealeaves.api import oidc
    assert auth.session_days(SimpleNamespace(get=lambda k: "a week")) == 7
    assert auth.session(conn, None) == (None, False)
    with pytest.raises(auth.AuthError, match="Make admin, Make user or Turn away"):
        auth.decide(conn, 1, "viewer")
    with pytest.raises(auth.AuthError, match="no longer exists"):
        auth.decide(conn, 999, "admin")
    assert oidc.provider_name("https://login.example.org/realms/home") == "SSO"       # no product named
    assert oidc.provider_name(ISSUER) == "SSO"
    assert oidc.provider_name(ISSUER, "Home sign-in") == "Home sign-in"
    assert oidc.pending("not a cookie") is None
    assert isinstance(oidc.client(), httpx.Client)
    a = admin(app)
    set_up_oidc(a)
    (secrets / "session.key").write_text(Fernet.generate_key().decode())   # the stored secret can't be read now
    conn.rollback()
    assert auth.client_secret(conn) is None
    set_up_oidc(a)
    c = client(app)
    state = provider.authorize(c.get("/auth/oidc/start").headers["location"])
    assert c.get(f"/auth/callback?state={state}").headers["location"] == "/sign-in?error=invalid"   # no code
    # a provider that takes the client secret in the form, and a token endpoint that isn't answering
    real = provider.handle

    def form_secret(request):
        if request.url.path.endswith("/.well-known/openid-configuration"):
            doc = real(request).json()
            return httpx.Response(200, json={**doc, "token_endpoint_auth_methods_supported": ["client_secret_post"]})
        if request.url.path.endswith("/token/"):
            assert "client_secret=client-secret-0123" in request.content.decode()
            raise httpx.ConnectError("down")
        return real(request)
    oidc.forget_cache()
    monkeypatch.setattr(oidc, "client", lambda: httpx.Client(transport=httpx.MockTransport(form_secret)))
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=unreachable"
    # keys that can't be fetched
    oidc.forget_cache()
    monkeypatch.setattr(oidc, "client", lambda: httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(500) if r.url.path.endswith("/jwks/") else real(r))))
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=unreachable"
    conn.execute("UPDATE auth_config SET allow_value = ''")
    assert oidc.allowed(conn, {"sub": "s", "groups": ["tealeaves"]}) is False
    conn.rollback()


# ---------------------------------------------------------------- from the deploy config, with groups (#190)

@pytest.fixture()
def deploy(monkeypatch, tmp_path):
    """Single sign-on set up from the environment: a public client, admins and users from groups."""
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "none.yaml"))
    for k, v in {"ISSUER": ISSUER + "/", "CLIENT_ID": "tealeaves", "ADMIN_GROUPS": "Home Admins, ops",
                 "USER_GROUPS": "readers"}.items():
        monkeypatch.setenv("TEALEAVES_OIDC_" + k, v)
    return monkeypatch


def test_deploy_config_env_wins_over_yaml(monkeypatch, tmp_path, secrets):
    from tealeaves import auth
    y = tmp_path / "config.yaml"
    y.write_text("auth:\n  oidc:\n    issuer: https://yaml.example.net/application/o/x/\n    client_id: from-yaml\n"
                 "    admin_groups: [Owners]\n    groups_claim: roles\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(y))
    for k in auth.DEPLOY_KEYS.values():
        monkeypatch.delenv(k, raising=False)
    d = auth.deploy_oidc()
    assert d["issuer"] == "https://yaml.example.net/application/o/x" and d["client_id"] == "from-yaml"
    assert d["admin_groups"] == ["owners"] and d["user_groups"] == [] and d["groups_claim"] == "roles"
    monkeypatch.setenv("TEALEAVES_OIDC_CLIENT_ID", "from-env")
    monkeypatch.setenv("TEALEAVES_OIDC_ADMIN_GROUPS", " A ,b,, ")
    d = auth.deploy_oidc()
    assert d["client_id"] == "from-env" and d["admin_groups"] == ["a", "b"] and d["groups_claim"] == "roles"
    y.write_text("auth:\n  session_days: 7\n")
    monkeypatch.delenv("TEALEAVES_OIDC_CLIENT_ID")
    monkeypatch.delenv("TEALEAVES_OIDC_ADMIN_GROUPS")
    assert auth.deploy_oidc() is None                                   # no issuer: Settings decides, as before
    # a secret file named by the deploy config
    monkeypatch.setenv("TEALEAVES_OIDC_ISSUER", ISSUER)
    f = tmp_path / "oidc_secret"
    f.write_text("a-deploy-secret-from-a-file-Q3vX\n")
    monkeypatch.setenv("TEALEAVES_OIDC_CLIENT_SECRET_FILE", str(f))
    assert auth.client_secret(None) == "a-deploy-secret-from-a-file-Q3vX"
    monkeypatch.setenv("TEALEAVES_OIDC_CLIENT_SECRET_FILE", str(tmp_path / "missing"))
    assert auth.client_secret(None) is None


def test_groups_decide_access_at_every_sign_in(app, conn, provider, deploy):
    provider.secret = ""
    page = client(app).get("/sign-in").text
    assert "Sign in with SSO" in page                              # on with no step in Settings
    provider.groups = ["home admins"]                                     # case doesn't matter
    c, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/chats"                              # straight in, no waiting
    assert c.get("/settings").status_code == 200
    conn.rollback()
    assert conn.execute("SELECT access, from_groups FROM accounts WHERE provider = 'oidc'").fetchone() == ("admin", True)
    # moved to the readers group: a user at the next sign-in
    provider.groups = ["readers", "other"]
    c, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/chats"
    conn.rollback()
    assert conn.execute("SELECT access FROM accounts WHERE provider = 'oidc'").fetchone()[0] == "user"
    # out of every group: turned away, and its sessions end, so the earlier browser is signed out too
    provider.groups = ["other"]
    _, r = oidc_sign_in(app, provider)
    assert r.headers["location"].startswith("/sign-in?error=not_allowed")
    conn.rollback()
    assert conn.execute("SELECT access FROM accounts WHERE provider = 'oidc'").fetchone()[0] == "turned_away"
    assert c.get("/people").status_code == 303
    # someone new in no group gets no account at all
    provider.sub, provider.username = "sub-2", "kim"
    _, r = oidc_sign_in(app, provider)
    assert "not_allowed" in r.headers["location"]
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM accounts WHERE provider = 'oidc'").fetchone()[0] == 1


def _matches(selector: str, form: dict) -> bool:
    """Whether a selector of the read-only rule is for this form of the page's main part."""
    where, _, last = selector.rpartition(" ")
    tag, conditions = re.fullmatch(r"(\w*)((?:\[[^\]]+\]|:not\(\[[^\]]+\]\))*)", last).groups()
    assert where == "body.read-only main", f"a new kind of selector to read here: {selector}"
    return tag in ("", "form") and all(
        (form.get(name) == value if value else name in form) != bool(no)
        for no, name, value in re.findall(r'(:not\()?\[([\w-]+)(?:="([^"]*)")?\]', conditions))


def test_a_user_reads_but_changes_nothing(app, conn, provider, deploy):
    from tealeaves.api import signin
    provider.secret, provider.groups = "", ["readers"]
    c, _ = oidc_sign_in(app, provider)
    for path in ("/", "/status", "/people", "/chats", "/requests", "/findings"):
        assert c.get(path).status_code == 200, path
    home = c.get("/").text
    assert 'class="read-only"' in home and "can read tealeaves but not change it" in home
    assert 'href="/settings"' not in home and 'href="/apps"' not in home
    for path in ("/settings", "/settings/signin", "/apps", "/integrations", "/chats/1/delete", "/people/1/merge", "/follow-ups/reminder"):
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/?msg="), path
    assert c.get("/settings", headers={"HX-Request": "true"}).status_code == 403
    assert "/follow-ups/calendar" in c.get("/follow-ups/next").text and "/follow-ups/reminder" not in c.get("/follow-ups/next").text  # (#593)
    for path in ("/settings/signin/builtin", "/settings/signin/oidc", "/import", "/chats/pulling", "/requests/waiting/1",
                 "/settings/signin/accounts/1", "/settings/signin/sign-out-others", "/people/1/merge/2"):
        r = c.post(path, data={"on": "0"})
        assert r.status_code == 403 and b"Only an admin" in r.content, path
    conn.rollback()
    assert conn.execute("SELECT builtin_enabled FROM auth_config").fetchone()[0] in (True, None)
    # the forms it may not send aren't shown, the choice of rows is: what the stylesheet hides there, against the forms on a page
    for _ in range(21):
        _run(conn)
    conn.commit()
    css = re.sub(r"/\*.*?\*/", "", c.get("/static/tealeaves.css").text, flags=re.S)
    hiding = [s.strip() for rule in re.findall(r"([^{}]+)\{[^{}]*display: none[^{}]*\}", css) if "body.read-only" in rule for s in rule.split(",")]
    assert 'body.read-only main a.button-link[href^="/settings"]' in hiding  # nor the buttons that lead where it may not go (#511)
    assert 'body.read-only main a.button-link[href="/follow-ups/reminder"]' in hiding
    hiding = [s for s in hiding if " a.button-link" not in s]
    main = c.get("/runs").text.split("<main", 1)[1].split("</main>")[0]
    forms = [dict(re.findall(r'([\w-]+)="([^"]*)"', tag)) for tag in re.findall(r"<form\b[^>]*>", main)]
    shown = {f.get("action") for f in forms if not any(_matches(s, f) for s in hiding)}
    posts = {f["action"] for f in forms if f.get("method") == "post"}
    assert len(posts) > 1 and posts & shown == {"/rows"} == posts & set(signin.USER_POSTS)
    # and how many rows its own lists show is its to choose (#600), and it stays chosen after signing in again
    conn.execute("INSERT INTO imports (platform, source, status) SELECT 'telegram', 'api', 'done' FROM generate_series(1, 30)")
    conn.commit()
    assert c.get("/import/history").text.count("data-import=") == 20
    r = c.post("/rows", data={"rows": "50", "back": "/import/history?page=2&rows=20#imports"})
    assert r.status_code == 303 and r.headers["location"] == "/import/history#imports"
    c, _ = oidc_sign_in(app, provider)
    assert c.get("/import/history").text.count("data-import=") == 30
    assert admin(app).get("/import/history").text.count("data-import=") == 20
    r = c.post("/sign-out")
    assert r.status_code == 303 and r.headers["location"] == "/sign-in?out=1"


def test_deploy_settings_are_read_only(app, conn, provider, deploy):
    a = admin(app)
    page = a.get("/settings/signin").text
    assert "deploy config" in page and 'action="/settings/signin/oidc"' not in page
    assert "Admins: home admins, ops" in page and "Users: readers" in page and "public client" in page
    assert "Change its groups in the sign-in provider" not in page                   # no single sign-on account yet
    r = a.post("/settings/signin/oidc", data={"enabled": "1", "issuer": "https://other.example.net",
                                               "client_id": "x", "allow_kind": "group", "allow_value": "x"})
    assert "deploy%20config" in r.headers["location"] or "deploy+config" in r.headers["location"]
    provider.secret, provider.groups = "", ["readers"]
    oidc_sign_in(app, provider)
    page = a.get("/settings/signin").text
    assert "User, reads only" in page and "(from groups)" in page and "Change its groups in the sign-in provider" in page
    conn.rollback()
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'").fetchone()[0]
    r = a.post(f"/settings/signin/accounts/{acc}", data={"action": "admin"})
    assert "error=" in r.headers["location"] and "groups" in r.headers["location"]
    # the built-in admin stays until a group makes someone an admin
    assert a.post("/settings/signin/builtin", data={"on": "0"}).headers["location"].startswith("/settings/signin?error=")
    provider.groups = ["ops"]
    oidc_sign_in(app, provider)
    r = a.post("/settings/signin/builtin", data={"on": "0"})
    assert r.headers["location"] == "/sign-in?out=1"


def test_deploy_config_without_groups_lets_anyone_wait(app, conn, provider, deploy):
    deploy.delenv("TEALEAVES_OIDC_ADMIN_GROUPS")
    deploy.delenv("TEALEAVES_OIDC_USER_GROUPS")
    deploy.setenv("TEALEAVES_OIDC_PROVIDER_NAME", "Home sign-in")
    provider.secret, provider.groups = "", []
    assert "Sign in with Home sign-in" in client(app).get("/sign-in").text
    c, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/waiting"
    a = admin(app)
    page = a.get("/settings/signin").text
    assert "who then waits until an admin lets them in" in page and "Make user" in page
    conn.rollback()
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'").fetchone()[0]
    r = a.post(f"/settings/signin/accounts/{acc}", data={"action": "user"})
    assert "reading%20only" in r.headers["location"] or "reading+only" in r.headers["location"]
    assert c.get("/waiting").headers["location"] == "/"
    assert c.post("/settings/signin/builtin", data={"on": "0"}).status_code == 403


def test_a_session_ends_after_the_longest_a_sign_in_lasts(app, conn):
    """#250: however much it is used, a session ends auth.session_max_days after sign-in."""
    c = admin(app)
    assert c.get("/people").status_code == 200
    conn.rollback()
    conn.execute("UPDATE auth_sessions SET created_at = now() - interval '31 days', last_seen_at = now()")
    conn.commit()
    assert c.get("/people").status_code == 303
    assert "Longest a sign-in lasts" in admin(app).get("/settings/signin").text


def test_sessions_from_single_sign_on_end_when_it_is_turned_off(app, conn, provider):
    """#250: turning single sign-on off ends its sessions, and one that is left (a database edited by hand) is
    refused while it is off."""
    a = admin(app)
    set_up_oidc(a)
    c, _ = oidc_sign_in(app, provider)
    conn.rollback()
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'").fetchone()[0]
    a.post(f"/settings/signin/accounts/{acc}", data={"action": "admin"})
    assert c.get("/people").status_code == 200
    conn.rollback()
    token_rows = conn.execute("SELECT token_hash, account_id, expires_at FROM auth_sessions WHERE account_id = %s",
                              (acc,)).fetchall()
    set_up_oidc(a, enabled="")
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM auth_sessions WHERE account_id = %s", (acc,)).fetchone()[0] == 0
    assert c.get("/people").status_code == 303
    for h, account, expires in token_rows:  # put back by hand: still no session while single sign-on is off
        conn.execute("INSERT INTO auth_sessions (token_hash, account_id, expires_at) VALUES (%s, %s, %s)",
                     (h, account, expires))
    conn.commit()
    assert c.get("/people").status_code == 303
    assert a.get("/people").status_code == 200  # the built-in admin isn't touched


# ---------------------------------------------------------------- small fixes from the review (#252)

def test_forwarded_host_counts_only_from_a_trusted_proxy(monkeypatch):
    from types import SimpleNamespace

    from tealeaves.api.signin import base_url
    headers = {"host": "tealeaves.lan:8080", "x-forwarded-host": "elsewhere.example", "x-forwarded-proto": "https"}

    def request(peer):
        return SimpleNamespace(headers=headers, scope={"client": (peer, 5000)},
                               url=SimpleNamespace(scheme="http", netloc="tealeaves.lan:8080"))
    monkeypatch.setenv("API_TRUSTED_PROXIES", "10.0.0.0/8")
    assert base_url(request("192.168.1.7")) == "http://tealeaves.lan:8080"   # anyone: the forwarded headers don't count
    assert base_url(request("10.1.2.3")) == "https://elsewhere.example"     # the proxy says what the browser used
    monkeypatch.delenv("API_TRUSTED_PROXIES")
    assert base_url(request("10.1.2.3")) == "http://tealeaves.lan:8080"
    assert base_url(SimpleNamespace(headers=headers, scope={"client": ("not-an-ip", 1)},
                                    url=SimpleNamespace(scheme="http", netloc="x"))) == "http://tealeaves.lan:8080"


def test_without_a_kid_the_key_that_fits_is_found(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import ec

    from tealeaves.api import oidc
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode({"sub": "x"}, key, algorithm="RS256")  # no kid in the header
    ec_jwk = jwt.algorithms.ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP256R1()).public_key(), as_dict=True)
    rsa_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    monkeypatch.setattr(oidc, "_jwks", lambda uri, refresh=False: {"keys": [ec_jwk, rsa_jwk]})
    found, alg = oidc._signing_key(token, {"jwks_uri": "u"}, "")
    assert alg == "RS256" and found.public_numbers() == key.public_key().public_numbers()
    monkeypatch.setattr(oidc, "_jwks", lambda uri, refresh=False: {"keys": [ec_jwk]})
    with pytest.raises(oidc.OidcError, match="doesn't fit"):
        oidc._signing_key(token, {"jwks_uri": "u"}, "")


def test_a_token_answer_that_isnt_an_object_is_refused(app, conn, provider, monkeypatch):
    from tealeaves.api import oidc
    set_up_oidc(admin(app))
    real = provider.handle

    def handle(request):
        if request.url.path.endswith("/token/"):
            return httpx.Response(200, json=["not", "an", "object"])
        return real(request)
    oidc.forget_cache()
    monkeypatch.setattr(oidc, "client", lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    _c, r = oidc_sign_in(app, provider)
    assert r.headers["location"] == "/sign-in?error=invalid"


def test_ended_sessions_are_deleted_as_new_ones_start(conn):
    from tealeaves import auth
    auth.ensure_builtin(conn)
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'builtin'").fetchone()[0]
    old = auth.start_session(conn, acc)
    conn.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 minute'")
    auth.start_session(conn, acc)
    assert conn.execute("SELECT count(*) FROM auth_sessions").fetchone()[0] == 1
    assert auth.session(conn, old) == (None, False)


def test_tries_that_come_at_once_are_counted_one_by_one(app, conn):
    from concurrent.futures import ThreadPoolExecutor

    from tealeaves import auth, db

    def one(n):
        with db.tx() as c:
            return auth.check_password(c, "admin" if n % 2 else "Admin ", "wrong", f"192.0.2.{n}")[0]
    with db.tx() as c:
        c.execute("DELETE FROM auth_failures")
    with ThreadPoolExecutor(12) as pool:
        said = list(pool.map(one, range(24)))
    assert said.count("wrong") == auth.USER_TRIES and said.count("locked") == 24 - auth.USER_TRIES

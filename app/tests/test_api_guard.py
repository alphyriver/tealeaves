"""Unit tests for the web UI's proxy guard (tealeaves/api/guard.py). Pure ASGI: no server or database.

Run from app/:  python -m pytest tests
"""
import asyncio

import pytest

from tealeaves.api import guard


async def _inner(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def call(mw, client="10.20.0.1", headers=None, path="/", kind="http"):
    sent = []

    async def send(msg):
        sent.append(msg)

    async def receive():
        return {"type": "http.request"}

    scope = {"type": kind, "method": "GET", "path": path, "client": (client, 50000) if client else None,
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]}
    asyncio.run(mw(scope, receive, send))
    return sent[0].get("status", sent[0].get("code"))


def guard_with(trusted="", header=None):
    return guard.ProxyGuard(_inner, trusted=guard.parse_networks(trusted), header=header)


def test_no_settings_lets_everything_through():
    assert call(guard_with(), client="192.168.5.5") == 200


def test_only_trusted_proxy_addresses_get_in():
    mw = guard_with("10.20.0.1, 10.20.0.101/32")
    assert call(mw, client="10.20.0.1") == 200
    assert call(mw, client="10.20.0.101") == 200
    assert call(mw, client="10.20.100.174") == 403      # a LAN client going straight to the container
    assert call(mw, client=None) == 403


def test_networks_and_ipv6():
    mw = guard_with("10.0.0.0/24,fd00::/8")
    assert call(mw, client="10.0.0.200") == 200
    assert call(mw, client="fd00::5") == 200
    assert call(mw, client="10.0.1.1") == 403


def test_signed_in_header_is_required_and_not_empty():
    mw = guard_with("10.20.0.1", header="X-Forwarded-User")
    assert call(mw, headers={"X-Forwarded-User": "alph"}) == 200
    assert call(mw, headers={"x-forwarded-user": "alph"}) == 200     # header names are case-insensitive
    assert call(mw) == 403
    assert call(mw, headers={"X-Forwarded-User": "  "}) == 403


def test_loopback_always_gets_in_for_health_checks():
    mw = guard_with("10.20.0.1", header="X-Forwarded-User")
    assert call(mw, client="127.0.0.1", path="/healthz") == 200
    assert call(mw, client="::1", path="/healthz") == 200


def test_refused_websocket_is_closed():
    assert call(guard_with("10.20.0.1"), client="10.9.9.9", kind="websocket") == 1008


def test_non_ip_client_is_refused_when_restricted():
    assert call(guard_with("10.20.0.1"), client="testclient") == 403


def test_bad_trusted_entry_fails_at_start():
    with pytest.raises(ValueError):
        guard.parse_networks("10.20.0.1, not-an-address")


def test_from_env(monkeypatch):
    monkeypatch.setenv("API_TRUSTED_PROXIES", "10.20.0.1")
    monkeypatch.setenv("API_AUTH_HEADER", " X-Forwarded-User ")
    conf = guard.from_env()
    assert [str(n) for n in conf["trusted"]] == ["10.20.0.1/32"]
    assert conf["header"] == "X-Forwarded-User"
    monkeypatch.delenv("API_TRUSTED_PROXIES")
    monkeypatch.delenv("API_AUTH_HEADER")
    assert guard.from_env() == {"trusted": [], "header": None}


def test_header_without_proxy_addresses_is_refused(monkeypatch):
    """The header alone proves nothing on a LAN, so the API won't start with it but no proxy addresses (#6)."""
    monkeypatch.delenv("API_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("API_AUTH_HEADER", "X-Forwarded-User")
    with pytest.raises(RuntimeError, match="API_TRUSTED_PROXIES"):
        guard.from_env()


def _scope(peer, forwarded=None):
    headers = [(b"x-forwarded-for", f.encode()) for f in ([forwarded] if isinstance(forwarded, str)
                                                          else forwarded or [])]
    return {"type": "http", "client": (peer, 5000) if peer else None, "headers": headers}


def test_client_address_is_the_peer_unless_the_peer_is_a_trusted_proxy():
    proxy = guard.parse_networks("10.20.0.1,fd00::/64")
    assert guard.client_address(_scope("192.168.1.9"), proxy) == "192.168.1.9"
    # a client can't pick its own address by sending the header straight to the app
    assert guard.client_address(_scope("192.168.1.9", "203.0.113.7"), proxy) == "192.168.1.9"
    assert guard.client_address(_scope("10.20.0.1", "203.0.113.7"), []) == "10.20.0.1"
    assert guard.client_address(_scope(None), proxy) == "unknown"
    assert guard.client_address(_scope("testclient"), proxy) == "testclient"


def test_client_address_through_the_proxy_is_the_right_most_untrusted_hop():
    proxy = guard.parse_networks("10.20.0.1,10.30.0.0/24")
    assert guard.client_address(_scope("10.20.0.1", "192.168.1.9"), proxy) == "192.168.1.9"
    # the left part is the client's own claim; the proxy appended what it saw
    assert guard.client_address(_scope("10.20.0.1", "1.2.3.4, 192.168.1.9"), proxy) == "192.168.1.9"
    assert guard.client_address(_scope("10.20.0.1", "192.168.1.9, 10.30.0.4"), proxy) == "192.168.1.9"
    assert guard.client_address(_scope("10.20.0.1", ["1.2.3.4", "192.168.1.9"]), proxy) == "192.168.1.9"
    assert guard.client_address(_scope("10.20.0.1", "10.30.0.4"), proxy) == "10.30.0.4"
    assert guard.client_address(_scope("10.20.0.1", "fd00::5"), proxy) == "fd00::5"
    # nothing usable in the header: the proxy's own address
    for bad in (None, "", " , ", "not-an-address", "192.168.1.9, unknown"):
        assert guard.client_address(_scope("10.20.0.1", bad), proxy) == "10.20.0.1"


# ---------------------------------------------------------------- addresses to go back to

def test_only_addresses_on_this_site_are_opened():
    from tealeaves.api.guard import local_path
    for ok in ("/", "/people?page=2&q=a%20b#done", "/findings#runs", "/ask?q=caf\u00e9", "/a//b", "/people?to=https://example.org"):
        assert local_path(ok, "/x") == ok
    for bad in (None, "", "people", "https://evil.example/", "javascript:alert(1)", "//evil.example", "///evil.example",
                "/\\evil.example", "\\\\evil.example", "/people\\1", "/\t/evil.example", "/\n/evil.example", "/\r/evil.example",
                "/\x0b/evil.example", "/\x00/evil.example", "/\x85/evil.example", " /people", "/people\n", "//[evil"):
        assert local_path(bad, "/x") == "/x", bad

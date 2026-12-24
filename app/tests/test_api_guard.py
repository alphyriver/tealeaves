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
    mw = guard_with("10.20.0.1", header="X-Authentik-Username")
    assert call(mw, headers={"X-Authentik-Username": "alph"}) == 200
    assert call(mw, headers={"x-authentik-username": "alph"}) == 200     # header names are case-insensitive
    assert call(mw) == 403
    assert call(mw, headers={"X-Authentik-Username": "  "}) == 403


def test_loopback_always_gets_in_for_health_checks():
    mw = guard_with("10.20.0.1", header="X-Authentik-Username")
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
    monkeypatch.setenv("API_AUTH_HEADER", " X-Authentik-Username ")
    conf = guard.from_env()
    assert [str(n) for n in conf["trusted"]] == ["10.20.0.1/32"]
    assert conf["header"] == "X-Authentik-Username"
    monkeypatch.delenv("API_TRUSTED_PROXIES")
    monkeypatch.delenv("API_AUTH_HEADER")
    assert guard.from_env() == {"trusted": [], "header": None}


def test_header_without_proxy_addresses_is_refused(monkeypatch):
    """The header alone proves nothing on a LAN, so the API won't start with it but no proxy addresses (#6)."""
    monkeypatch.delenv("API_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("API_AUTH_HEADER", "X-Authentik-Username")
    with pytest.raises(RuntimeError, match="API_TRUSTED_PROXIES"):
        guard.from_env()

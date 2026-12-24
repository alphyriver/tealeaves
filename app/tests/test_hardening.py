"""#6 hardening: response headers on every page, and no inline script for the Content-Security-Policy to allow."""
import os
import re
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[1] / "tealeaves" / "api"


def test_no_inline_scripts_or_event_handlers_in_the_templates():
    """script-src 'self' blocks both, so behaviour lives in /static (page.js for confirms and the contents)."""
    for t in sorted((API / "templates").glob("*.html")):
        src = t.read_text()
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", src), t.name
        assert not re.search(r"\son[a-z]+\s*=", src), t.name
        assert "javascript:" not in src, t.name


def test_page_js_carries_what_the_inline_scripts_did():
    js = (API / "static" / "page.js").read_text()
    assert "getElementById('contents')" in js and "form.dataset.confirm" in js and "#together .mirror" in js
    assert "asset('page.js')" in (API / "templates" / "base.html").read_text()
    for name in ("ask.html", "ask_question.html", "log.html", "person.html", "privacy.html", "_telegram_connected.html"):
        assert "data-confirm=" in (API / "templates" / name).read_text(), name


def test_the_policy_and_the_origin_helper():
    from tealeaves.api import guard, signin
    p = guard.csp()
    for part in ("script-src 'self';", "frame-ancestors 'none'", "base-uri 'none'", "object-src 'none'",
                 "form-action 'self'"):
        assert part in p
    assert guard.csp(("https://auth.example.net",)).endswith("form-action 'self' https://auth.example.net")
    assert signin.origin("https://auth.example.net/application/o/tealeaves/") == "https://auth.example.net"
    assert signin.origin("http://localhost:9000/x") == "http://localhost:9000"
    for odd in ("https://a;b/", "https://a b/", "ftp://auth.example.net/", "https://user@auth.example.net/", ""):
        assert signin.origin(odd) == "", odd


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def test_every_response_gets_the_headers_even_a_refusal():
    c = _client()
    for res in (c.get("/healthz"), c.get("/static/tealeaves.css"),
                c.post("/sign-out", headers={"origin": "https://elsewhere.example"})):
        h = res.headers
        assert h["content-security-policy"].startswith("default-src 'self'"), res.url
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "same-origin"  # not no-referrer: that makes form posts send Origin: null


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_settings_sign_in_lets_test_sign_in_reach_the_provider(conn):
    conn.execute("INSERT INTO auth_config DEFAULT VALUES ON CONFLICT DO NOTHING")
    conn.execute("UPDATE auth_config SET issuer = 'https://auth.example.net/application/o/tealeaves/' WHERE id = 1")
    conn.commit()
    c = _client()
    assert c.get("/settings/signin").headers["content-security-policy"].endswith(
        "form-action 'self' https://auth.example.net")
    assert c.get("/settings/you").headers["content-security-policy"].endswith("form-action 'self'")

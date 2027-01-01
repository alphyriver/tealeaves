"""Who raises a privacy level and how (#595): the password or a new sign-in, one press back to Careful, a line in .env, and what
the pages say. Invented names only. Needs DATABASE_URL (see conftest.py)."""
import json
import os
import time
from datetime import timedelta

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_sign_in import PASSWORD, admin, app, client, oidc_sign_in, provider, secrets, set_up_oidc  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg  # noqa: E402
from tealeaves.privacy import gate, level  # noqa: E402

OUTSIDE, APPS = level.WAYS["outside"], level.WAYS["apps"]
RAISED = "My own decision is on for "
PAGE = "/settings/privacy-level/"


def _now(conn) -> dict:
    conn.rollback()
    c = cfg.Config.load(conn)
    return {way: level.NAMES[level.of(c, way)] for way in level.WAYS}


def _page(c, path) -> str:
    from html import unescape
    return unescape(" ".join(c.get(path).text.split()))


def test_raising_takes_the_password_and_going_back_one_press(app, conn):
    a = admin(app)
    for way, to in level.TITLES.items():
        page = _page(a, PAGE + way)
        assert "Careful is on now." in page and "Switch to My own decision" in page and "autocomplete=\"current-password\"" in page
        for data in ({}, {"to": "own_decision"}, {"to": "own_decision", "password": "not it"}, {"to": "as written", "password": PASSWORD},
                     {"to": "careful", "password": PASSWORD}):
            assert a.post(PAGE + way, data=data).status_code == 303
            assert _now(conn)[way] == "Careful", data
        assert "That password isn't right" in _page(a, a.post(PAGE + way, data={"to": "own_decision", "password": "x"}).headers["location"])
        r = a.post(PAGE + way, data={"to": "own_decision", "password": PASSWORD})
        assert r.headers["location"].startswith("/settings/sharing?msg=") and _now(conn)[way] == "My own decision"
        for page in ("/settings", "/settings/analysis", "/requests", "/status"):
            assert f"{RAISED}{to}." in _page(a, page), page
        assert "Back to Careful" in _page(a, PAGE + way) and "password" not in _page(a, PAGE + way)
        for back, where in (("requests", "/requests"), ("status", "/status"), ("https://example.com", "/settings/sharing")):
            a.post(PAGE + way, data={"to": "own_decision", "password": PASSWORD})
            r = a.post(PAGE + way + "/careful", data={"page": back})
            assert r.headers["location"].startswith(where + "?msg=") and _now(conn)[way] == "Careful"
    for page in ("/settings", "/requests", "/status"):
        assert RAISED not in _page(a, page)


def test_wrong_passwords_are_counted_as_at_a_sign_in(app, conn):
    a = admin(app)
    for _ in range(5):
        a.post(PAGE + "outside", data={"to": "own_decision", "password": "no"})
    r = a.post(PAGE + "outside", data={"to": "own_decision", "password": PASSWORD})
    assert "Too+many+tries" in r.headers["location"] and _now(conn)["outside"] == "Careful"


def test_a_user_who_only_reads_and_another_site_change_nothing(app, conn, monkeypatch):
    from conftest import SIGNED_IN
    from tealeaves.api import signin
    a = admin(app)
    form = {"to": "own_decision", "password": PASSWORD}
    assert a.post(PAGE + "apps", data=form, headers={"origin": "https://example.com"}).status_code == 403
    assert client(app).post(PAGE + "apps", data=form).headers["location"].startswith("/sign-in")
    a.post(PAGE + "apps", data=form)
    monkeypatch.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
    u = client(app)
    assert u.post(PAGE + "outside", data=form).status_code == 403 and u.post(PAGE + "apps/careful").status_code == 403
    for page in ("/requests", "/status"):
        said = _page(u, page)
        assert f"{RAISED}connected apps." in said and "Back to Careful" not in said, page
    assert u.get(PAGE + "apps").status_code == 303
    assert _now(conn) == {"outside": "Careful", "apps": "My own decision"}


def test_saving_or_resetting_settings_cannot_raise_a_level(app, conn, tmp_path, monkeypatch):
    a = admin(app)
    for key in (OUTSIDE, APPS):
        a.post("/settings/sharing", data={key: "own_decision", "anonymiser.presidio": "on"})
    (tmp_path / "config.yaml").write_text("analysis: {outside: {privacy_level: own_decision}}\nmcp: {privacy_level: own_decision}\n")
    a.post(PAGE + "outside/careful")
    a.post(PAGE + "apps/careful")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    a.post("/settings/sharing/reset")
    for key in (OUTSIDE, APPS):
        a.post(f"/settings/sharing/reset/{key}")
    assert _now(conn) == {"outside": "Careful", "apps": "Careful"}


@pytest.fixture()
def sam(app, conn, provider):
    """An admin from single sign-on."""
    a = admin(app)
    set_up_oidc(a)
    c, _ = oidc_sign_in(app, provider)
    conn.rollback()
    acc = conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'").fetchone()[0]
    a.post(f"/settings/signin/accounts/{acc}", data={"action": "admin"})
    return c


def _sign_in_again(c, provider, way="outside", to=""):
    r = c.get(f"{PAGE}{way}/sign-in{to}")
    assert "prompt=login" in r.headers["location"] and "max_age=0" in r.headers["location"]
    return c.get(f"/auth/callback?code=the-code&state={provider.authorize(r.headers['location'])}")


def test_with_single_sign_on_you_sign_in_again(app, conn, provider, sam):
    form = {"to": "own_decision", "password": PASSWORD}
    assert "Sign in again" in _page(sam, PAGE + "outside") and "password" not in _page(sam, PAGE + "outside")
    assert "Sign+in+again+first" in sam.post(PAGE + "outside", data=form).headers["location"]   # signing in just now isn't it
    provider.claims = {"auth_time": int(time.time())}
    r = _sign_in_again(sam, provider)
    assert r.headers["location"] == PAGE + "outside" and "Switch to My own decision" in _page(sam, PAGE + "outside")
    other, _ = oidc_sign_in(app, provider)     # the same user on another device hasn't
    assert "error=" in other.post(PAGE + "outside", data=form).headers["location"]
    conn.rollback()
    conn.execute("UPDATE auth_sessions SET confirmed_at = confirmed_at - %s", (timedelta(minutes=11),))
    conn.commit()
    assert "error=" in sam.post(PAGE + "outside", data=form).headers["location"] and _now(conn)["outside"] == "Careful"
    _sign_in_again(sam, provider)
    sam.post(PAGE + "outside", data=form)
    assert _now(conn) == {"outside": "My own decision", "apps": "Careful"}


NOT_SAID = "the provider doesn't say that you signed in just now. Use the built-in admin, or the line in .env"


@pytest.mark.parametrize("what, said", [
    ("another user", "that was another user than the one here"), ("not asked", NOT_SAID), ("no time", NOT_SAID), ("not a time", NOT_SAID),
    ("tomorrow", NOT_SAID), ("milliseconds", NOT_SAID), ("a huge number", NOT_SAID), ("infinite", NOT_SAID), ("NaN", NOT_SAID),
    ("out of the group", "that account may not sign in"), ("down", "the provider isn't answering")])
def test_a_second_sign_in_that_proves_nothing(app, conn, provider, sam, what, said):
    r = sam.get(PAGE + "outside/sign-in")
    state = provider.authorize(r.headers["location"])
    if what == "another user":
        provider.sub, provider.username, provider.claims = "sub-2", "kim", {"auth_time": int(time.time())}
    elif what == "not asked":
        provider.claims = {"auth_time": int(time.time()) - 3600}
    elif what == "no time":
        provider.claims = {}
    elif what == "not a time":
        provider.claims = {"auth_time": "just now"}
    elif what in (times := {"tomorrow": int(time.time()) + 86400, "milliseconds": int(time.time() * 1000), "a huge number": 10 ** 400,
                            "infinite": float("inf"), "NaN": float("nan")}):
        provider.claims = {"auth_time": times[what]}
    elif what == "out of the group":
        provider.groups = []
    else:
        provider.down = True
    page = _page(sam, sam.get(f"/auth/callback?code=the-code&state={state}").headers["location"])
    assert f"Nothing was changed, as signing in again didn't work: {said}." in page
    assert "error=" in sam.post(PAGE + "outside", data={"to": "own_decision"}).headers["location"]
    assert _now(conn)["outside"] == "Careful"


# ---------------------------------------------------------------- the third level, As written

def test_the_page_says_what_goes_and_asks_for_the_password(app, conn):
    a = admin(app)
    for way, to in level.TITLES.items():
        assert f'href="{PAGE}{way}/as-written"' in _page(a, PAGE + way)
        page = _page(a, f"{PAGE}{way}/as-written")
        assert "Careful is on now." in page and "what other people wrote to you" in page and "can't be taken back" in page
        r = a.post(PAGE + way, data={"to": "as_written", "password": "not it"})
        assert r.headers["location"].startswith(f"{PAGE}{way}/as-written?error=") and _now(conn)[way] == "Careful"
        a.post(PAGE + way, data={"to": "as_written", "password": PASSWORD})
        assert _now(conn)[way] == "As written"
        for where in ("/settings", "/requests", "/status"):
            said = _page(a, where)
            assert f"As written is on for {to}. Real names and messages leave as they are." in said.replace("</p> <p>", " ").replace("</p><p>", " "), where
        assert a.get(f"{PAGE}{way}/as-written").headers["location"] == PAGE + way
        assert "uses stand-ins" not in _page(a, "/requests") and "nothing is checked" in _page(a, "/requests/checks")
        a.post(f"{PAGE}{way}/careful")
        assert _now(conn)[way] == "Careful"
    for path in ("email/as-written", "email/sign-in?to=as_written"):
        assert a.get(PAGE + path).status_code == 303


def test_with_single_sign_on_you_come_back_to_the_page_you_were_on(app, conn, provider, sam):
    assert "/sign-in?to=as_written" in _page(sam, PAGE + "outside/as-written")
    provider.claims = {"auth_time": int(time.time())}
    assert _sign_in_again(sam, provider, "outside", "?to=as_written").headers["location"] == PAGE + "outside/as-written"
    sam.post(PAGE + "outside", data={"to": "as_written"})
    assert _now(conn)["outside"] == "As written"


# ---------------------------------------------------------------- switching a check off on My own decision

CHECKS = {"anonymiser.presidio": "on", "anonymiser.llm_sweep": "on", "anonymiser.llm_sweep_mcp": ""}
ASKS = "More names can leave then, as My own decision is on for "


def _checks(conn) -> dict:
    conn.rollback()
    c = cfg.Config.load(conn)
    return {k: "on" if c.get(k) else "" for k in CHECKS}


def test_switching_a_check_off_asks_for_the_password_where_a_level_is_raised(app, conn):
    a = admin(app)
    save = "/settings/sharing"
    a.post(save, data=CHECKS)
    a.post(save, data=CHECKS | {"anonymiser.llm_sweep": ""})
    assert _checks(conn)["anonymiser.llm_sweep"] == ""        # on Careful nothing leaves without it
    a.post(save, data=CHECKS)
    a.post(PAGE + "outside", data={"to": "own_decision", "password": PASSWORD})
    for key, words in (("anonymiser.llm_sweep", "the extra check"), ("anonymiser.presidio", "Presidio, the name finder")):
        off = CHECKS | {key: ""}
        page = " ".join(a.post(save, data=off).text.split())
        assert f"Switch {words} off?" in page and f"{ASKS}the outside model." in page and _checks(conn) == CHECKS
        page = " ".join(a.post(save, data=off | {"password": "not it"}).text.split())
        assert "That password isn&#39;t right" in page and "not it" not in page and _checks(conn) == CHECKS
        a.post(save, data=off | {"password": PASSWORD})
        assert _checks(conn) == off
        a.post(save, data=CHECKS)                             # switching one on asks nothing
        assert _checks(conn) == CHECKS
    a.post(save, data=CHECKS | {"anonymiser.llm_sweep_mcp": "on"})
    a.post(save, data=CHECKS)                                 # only connected apps have that one, and they are on Careful
    assert _checks(conn) == CHECKS
    a.post(PAGE + "outside", data={"to": "as_written", "password": PASSWORD})
    a.post(save, data=off)                                    # As written has none of them
    assert _checks(conn) == off
    a.post(save, data=CHECKS)
    a.post(PAGE + "apps", data={"to": "as_written", "password": PASSWORD})  # but for the label tasks of apps, with stand-ins on every level
    page = " ".join(a.post(save, data=off).text.split())
    assert "More names can leave then, as the label tasks of connected apps go with the checks that are on." in page and _checks(conn) == CHECKS
    a.post(PAGE + "outside", data={"to": "careful"})
    a.post(PAGE + "outside", data={"to": "own_decision", "password": PASSWORD})
    assert f"{ASKS}the outside model and the label tasks of connected apps go" in " ".join(a.post(save, data=off).text.split())
    a.post(save, data=off | {"password": PASSWORD})
    assert _checks(conn) == off


def test_going_back_to_the_file_asks_too(app, conn, tmp_path, monkeypatch):
    a = admin(app)
    (tmp_path / "config.yaml").write_text("anonymiser: {llm_sweep: false}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    a.post("/settings/sharing", data=CHECKS)
    a.post(PAGE + "apps", data={"to": "own_decision", "password": PASSWORD})
    for path in ("/settings/sharing/reset", "/settings/sharing/reset/anonymiser.llm_sweep"):
        assert f"{ASKS}connected apps." in " ".join(a.post(path).text.split()) and _checks(conn) == CHECKS
    a.post(path, data={"password": PASSWORD})
    assert _checks(conn)["anonymiser.llm_sweep"] == ""


def test_with_single_sign_on_you_sign_in_again_to_switch_one_off(app, conn, provider, sam):
    sam.post("/settings/sharing", data=CHECKS)
    cfg.set_ui_setting(conn, OUTSIDE, "own_decision")
    conn.commit()
    off = CHECKS | {"anonymiser.llm_sweep": ""}
    page = sam.post("/settings/sharing", data=off).text
    assert "/settings/privacy-level/sign-in/sharing" in page and 'type="password"' not in page and _checks(conn) == CHECKS
    provider.claims = {"auth_time": int(time.time())}
    r = sam.get(PAGE + "sign-in/sharing")
    r = sam.get(f"/auth/callback?code=the-code&state={provider.authorize(r.headers['location'])}")
    assert r.headers["location"] == "/settings/sharing"
    sam.post("/settings/sharing", data=off)
    assert _checks(conn) == off


# ---------------------------------------------------------------- a line in .env

def test_a_line_in_env_wins_and_the_pages_say_so(app, conn, monkeypatch):
    a = admin(app)
    monkeypatch.setenv(cfg.env_name(APPS), "own_decision")
    assert _now(conn) == {"outside": "Careful", "apps": "My own decision"}
    for page in ("/settings", "/requests", "/status", PAGE + "apps"):
        said = _page(a, page)
        assert cfg.env_name(APPS) in said and "Back to Careful" not in said, page
    a.post(PAGE + "apps/careful")
    assert _now(conn)["apps"] == "My own decision"
    monkeypatch.setenv(cfg.env_name(APPS), "careful")
    assert "Switch to" not in _page(a, PAGE + "apps")
    a.post(PAGE + "apps", data={"to": "own_decision", "password": PASSWORD})
    monkeypatch.delenv(cfg.env_name(APPS))
    assert _now(conn)["apps"] == "Careful"       # nothing was stored under the line


@pytest.mark.parametrize("line", ["Own_decision", "2", "my own decision", "true", "as written"])
def test_a_line_that_cannot_be_read_is_careful_and_status_says_so(app, conn, monkeypatch, line):
    for key in (OUTSIDE, APPS):
        cfg.set_ui_setting(conn, key, "own_decision")
    conn.commit()
    for key in (OUTSIDE, APPS):
        monkeypatch.setenv(cfg.env_name(key), line)
    assert set(_now(conn).values()) == {"Careful"}
    page = _page(admin(app), "/status")
    for key in (OUTSIDE, APPS):
        assert f"{key} counts as careful. It takes careful, own_decision or as_written." in page and RAISED not in page
    monkeypatch.setenv(cfg.env_name(OUTSIDE), "")       # as if it weren't there
    assert _now(conn) == {"outside": "My own decision", "apps": "Careful"}


# ---------------------------------------------------------------- what the pages say

def test_the_page_says_what_was_caught_and_which_checks_are_off(app, conn, monkeypatch):
    from datetime import datetime, timezone
    a = admin(app)
    assert "Nobody knows yet how many names the checks catch on your chats." in _page(a, PAGE + "outside")
    st = {"open": False, "checks": [{"key": "recall", "ok": False, "state": "low", "mentions": 400, "recall": 0.93,
                                     "at": datetime(2020, 12, 20, 12, tzinfo=timezone.utc)}]}
    monkeypatch.setattr(gate, "status", lambda conn, c: st)
    page = _page(a, PAGE + "outside")
    assert "On 20 Dec 2020 the checks caught 372 of 400 names on your own chats, so about 1 in 14 can slip through. That was with the name model on." in page
    assert "Off now, and not asked for: the name model." in page
    for key, on in (("llm_sweep", False), ("name_model.enabled", True)):
        conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')", (f"anonymiser.{key}", json.dumps(on)))
    conn.commit()
    page = _page(a, PAGE + "outside")
    assert "Off now, and not asked for: the extra check." in page and "That was with the extra check on." in page
    st["checks"][0].update(recall=1.0)
    assert "caught 400 of 400 names on your own chats." in _page(a, PAGE + "outside")
    st["checks"][0].update(state="old")
    assert gate.REASONS[("recall", "old")] in _page(a, PAGE + "outside")


def test_privacy_checks_says_where_your_own_model_reads_the_text_once_more(app, conn, monkeypatch):
    from tealeaves.api.pages import requests
    a = admin(app)
    monkeypatch.setattr(requests, "_sample", lambda *a: {"stored": "lunch", "sent": "lunch", "replaced": 0})

    def said():
        conn.commit()
        return _page(a, "/requests/checks?text=lunch+at+noon")
    once = "only after your own model has read it once more"
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.llm_sweep', 'false', 'ui')")
    assert f"to an outside model or a connected app {once}" in said() and "without that" not in said()
    cfg.set_ui_setting(conn, OUTSIDE, "own_decision")
    assert f"to connected apps {once}" in said() and "To the outside model it goes without that." in said()
    cfg.set_ui_setting(conn, APPS, "own_decision")
    assert once not in said() and "Your own model doesn't read it once more for names now" in said()
    cfg.set_ui_setting(conn, "anonymiser.llm_sweep_mcp", True)
    assert f"to connected apps {once}" in said()
    cfg.set_ui_setting(conn, "anonymiser.llm_sweep", True)
    assert f"to an outside model or a connected app {once}" in said() and "without that" not in said()
    cfg.set_ui_setting(conn, APPS, "as_written")
    assert f"to the outside model {once}" in said() and "To connected apps it goes without that." in said()


def test_a_way_out_that_is_not_there(app):
    a = admin(app)
    for r in (a.get(PAGE + "email"), a.post(PAGE + "email", data={"to": "own_decision"}), a.post(PAGE + "email/careful")):
        assert r.headers["location"] == "/settings/sharing"


def test_the_demo_has_no_level_to_change(conn, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    c = TestClient(app, follow_redirects=False)
    assert "nothing is sent from it" in _page(c, PAGE + "outside")
    for path in ("outside", "outside/careful"):
        assert c.post(PAGE + path, data={"to": "own_decision"}).status_code == 403
    assert _now(conn)["outside"] == "Careful"

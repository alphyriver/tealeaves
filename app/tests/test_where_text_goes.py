"""The table of where text from your chats can go, on Settings, Sharing, and the monthly budget with No limit as a choice (#595)."""
import os
import re
from datetime import datetime, timedelta, timezone
from html import unescape

import pytest

from tealeaves import config as cfg
from tealeaves.api import settings_page as sp, where_text_goes as wg
from tealeaves.privacy import gate

from test_settings_page import _client, _ui

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

LIMIT = "analysis.outside.monthly_token_budget"
FIELD = sp.FIELDS[LIMIT]


def _rows(conn, monkeypatch, place="lan", model=True):
    monkeypatch.setattr(wg.models, "has_reader", lambda conn, c: model)
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    return {r["id"]: r for r in wg.rows(conn, cfg.Config.load(conn))}


def _used(conn, route, tokens, job="session_summary", ago="0 days"):
    conn.execute("INSERT INTO llm_usage (route, model, job_type, prompt_tokens, completion_tokens, at) VALUES (%s, 'm', %s, %s, 1, now() - %s::interval)",
                 (route, job, tokens - 1, ago))
    conn.commit()


@needs_db
def test_a_new_install_sends_nothing_out(conn, monkeypatch):
    r = _rows(conn, monkeypatch, model=False)
    assert [r[i]["gets"] for i in ("own", "outside", "apps")] == [
        "Nothing, as none is set up", "Nothing, as sending is off", "Nothing, as none is connected"]
    assert not any(r[i]["limit"] for i in r)
    assert _rows(conn, monkeypatch)["own"]["used"] == "None counted"  # some servers give no count with their answers


@needs_db
@pytest.mark.parametrize("place,at,names", [("lan", "On your network", True), ("outside", "Outside your network", False),
                                            ("unknown", "Where it runs isn't known", False)])
def test_your_own_model_has_no_limit_here_and_says_so_where_it_can_cost_money(conn, monkeypatch, place, at, names):
    _used(conn, "local", 1500)
    _used(conn, "local", 900, job="embed")     # the search model's, which is never asked outside your network
    _used(conn, "local", 7000, ago="40 days")  # another month's
    own = _rows(conn, monkeypatch, place)["own"]
    assert own["at"] == at and own["gets"] == f"Your chats, with {'the real names' if names else 'stand-ins'}" and own["used"] == "1,500 tokens"
    assert own["limit"] == ("None" if names else "None here. The monthly budget doesn't count it, so set a limit with its provider.")
    cfg.set_ui_setting(conn, "analysis.own_model_reads", "stand_ins")
    assert _rows(conn, monkeypatch, place)["own"]["gets"] == "Your chats, with stand-ins"


@needs_db
def test_the_outside_model_says_its_jobs_its_level_and_the_budget(conn, monkeypatch):
    _used(conn, "outside", 2000)
    assert _rows(conn, monkeypatch)["outside"]["used"] == "2,000 tokens"  # also after sending was switched off
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    assert _rows(conn, monkeypatch)["outside"]["gets"] == "Nothing, as no job is set to use it"
    for job in ("session_summary", "open_loops", "topics"):
        cfg.set_ui_setting(conn, f"analysis.routes.{job}", "outside")
    out = _rows(conn, monkeypatch)["outside"]
    assert out["gets"] == "What these jobs read, with stand-ins: Summaries, Follow-ups and Topics"
    assert (out["at"], out["limit"]) == ("Privacy level: Careful", "2,000,000 tokens a month")
    cfg.set_ui_setting(conn, "analysis.outside.privacy_level", "as_written")
    cfg.set_ui_setting(conn, LIMIT, 0)
    out = _rows(conn, monkeypatch)["outside"]
    assert "with the real names" in out["gets"] and (out["at"], out["limit"]) == ("Privacy level: As written", "No limit")


@needs_db
def test_connected_apps_say_their_level_and_how_often_they_may_ask(conn, monkeypatch):
    conn.execute("INSERT INTO mcp_tokens (name, token_hash, last4, scope) VALUES ('Laptop', 'x', 'abcd', '{people}')")
    for status, ago in (("ok", "0 days"), ("ok", "0 days"), ("refused", "0 days"), ("ok", "40 days")):
        conn.execute("INSERT INTO mcp_calls (tool, args, status, at) VALUES ('list_people', '{}', %s, now() - %s::interval)", (status, ago))
    conn.commit()
    apps = _rows(conn, monkeypatch)["apps"]
    assert (apps["at"], apps["gets"], apps["used"]) == ("Privacy level: Careful", "What they ask for, with stand-ins", "2 answers")
    assert apps["limit"] == "60 requests a minute for each token"
    cfg.set_ui_setting(conn, "mcp.privacy_level", "as_written")
    assert _rows(conn, monkeypatch)["apps"]["gets"] == "What they ask for, with the real names"
    monkeypatch.setenv("TEALEAVES__MCP__ENABLED", "false")
    cfg.set_state(conn, "mcp_heartbeat", datetime.now(timezone.utc).isoformat())  # it still runs, as nobody restarted it
    assert _rows(conn, monkeypatch)["apps"]["gets"] == "What they ask for, with the real names"
    cfg.set_state(conn, "mcp_heartbeat", (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    assert _rows(conn, monkeypatch)["apps"]["gets"] == "Nothing, as their server is off"
    monkeypatch.delenv("TEALEAVES__MCP__ENABLED")
    conn.execute("UPDATE mcp_tokens SET expires_at = now() - interval '1 day'")
    assert _rows(conn, monkeypatch)["apps"]["gets"] == "Nothing, as none is connected"


@needs_db
@pytest.mark.parametrize("began,said", [(20, "3 answers in the last 7 days"), (2, "2 answers")])
def test_records_that_are_kept_for_less_than_the_month_say_so(conn, monkeypatch, began, said):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(wg, "month_start", lambda conn, c: now - timedelta(days=began))
    for ago in (0, 1, 6):
        conn.execute("INSERT INTO mcp_calls (tool, args, status, at) VALUES ('list_people', '{}', 'ok', %s)", (now - timedelta(days=ago),))
    monkeypatch.setenv("TEALEAVES__MCP__CALLS_KEEP_DAYS", "7")
    assert _rows(conn, monkeypatch)["apps"]["used"] == said


@needs_db
@pytest.mark.parametrize("value", ["soon", ".inf", "[1]", "'60/min'", "0"])
def test_a_number_that_cant_be_read_doesnt_stop_the_page(conn, tmp_path, monkeypatch, value):
    (tmp_path / "config.yaml").write_text(f"mcp:\n  calls_keep_days: {value}\n  rate_limit_per_minute: {value}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(cfg, "read_secret", lambda name, **k: "x" if name == "mcp_token" else None)  # the server token alone
    assert _rows(conn, monkeypatch)["apps"]["limit"] == "60 requests a minute for each token"
    assert _client().get("/settings/sharing").status_code == 200


@needs_db
def test_the_number_of_the_budget_goes_along_when_the_page_asks_something_first(conn):
    page = _client().post("/settings/sharing", data={"analysis.own_model_reads": "stand_ins", LIMIT: "up_to", LIMIT + ".most": "7,000"}).text
    assert f'name="{LIMIT}.most" value="7,000"' in page and LIMIT not in _ui(conn)


@needs_db
def test_a_budget_set_on_the_server_cant_be_changed_on_the_page(conn, monkeypatch):
    monkeypatch.setenv("TEALEAVES__ANALYSIS__OUTSIDE__MONTHLY_TOKEN_BUDGET", "0")
    client = _client()
    assert len(re.findall(rf'name="{re.escape(LIMIT)}[^>]* disabled>', client.get("/settings/sharing").text)) == 3
    client.post("/settings/sharing", data={"analysis.outside.enabled": "False", LIMIT: "up_to", LIMIT + ".most": "7000"})
    assert LIMIT not in _ui(conn)


@needs_db
def test_the_table_is_on_the_page_and_follows_what_is_saved(conn, monkeypatch):
    client = _client()
    def row(way):
        return unescape(re.sub(r"<[^>]+>", " ", re.search(rf'<tr id="where-{way}">(.*?)</tr>', client.get("/settings/sharing").text, re.S)[1]))
    assert "Nothing, as sending is off" in row("outside")
    client.post("/settings/sharing", data={"analysis.outside.enabled": "True", "analysis.routes.topics": "outside", LIMIT: "none"})
    assert "with stand-ins: Topics" in row("outside") and "No limit" in row("outside") and _ui(conn)[LIMIT] == 0


@needs_db
def test_no_limit_is_a_choice_and_not_a_number(conn):
    client = _client()
    def save(**form):
        return client.post("/settings/sharing", data={LIMIT + k.replace("_", "."): v for k, v in form.items()} | {"analysis.outside.enabled": "False"},
                           follow_redirects=False).headers["location"]
    def ticked():
        return re.search(rf'name="{re.escape(LIMIT)}" value="(\w+)" checked', client.get("/settings/sharing").text)[1]
    assert ticked() == "up_to"
    assert "choose+No+limit" in save(**{"": "up_to", "_most": "0"}) and LIMIT not in _ui(conn)
    assert "choose+No+limit" in save(**{"": "up_to", "_most": ""}) and "choose+No+limit" in save(**{"": "up_to"})
    save(**{"": "up_to", "_most": "500,000 tokens"})
    assert _ui(conn)[LIMIT] == 500_000 and ticked() == "up_to"
    save(**{"": "none", "_most": "500,000 tokens"})
    page = client.get("/settings/sharing").text
    assert _ui(conn)[LIMIT] == 0 and ticked() == "none" and "no limit here, 2,000,000 tokens by default" in page
    assert 'value="2,000,000 tokens"' in page  # the number that is offered with At most
    save(**{"": "1,000 tokens"})  # a page that was open over the update had one field
    assert _ui(conn)[LIMIT] == 1000


def test_a_budget_of_0_in_a_file_stays_no_limit():
    assert sp.words(FIELD, 0) == "no limit" and sp.words(FIELD, 5000) == "5,000 tokens" and wg.limit(0) == "No limit"

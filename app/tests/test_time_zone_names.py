"""The name in timezone is checked once, against the zones that Postgres knows (#625): an older name counts as the current
one for the same zone, and one that names no zone as UTC, which Status says with the line to correct.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
from __future__ import annotations

import html
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, available_timezones

import pytest

from tealeaves import config as cfg, db

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

# Each hands the zone to Postgres or shows days in it; /people and /settings failed on an older name
PAGES = ("/", "/people", "/you", "/chats", "/events", "/search", "/ask", "/requests", "/apps", "/findings", "/import", "/runs",
         "/settings/schedules", "/settings/sharing", "/settings/analysis", "/settings/server", "/status")


@pytest.fixture(autouse=True)
def nothing_looked_up_yet(monkeypatch):
    monkeypatch.setattr(cfg, "_zones", {})
    monkeypatch.setattr(cfg, "_warned_env", set())


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).strip())


def _someone(conn):
    """A tracked person with messages and a call to a model this month, so that every page has days to count."""
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Robin', true) RETURNING id").fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'z1', 'direct', %s) RETURNING id""", (pid,)).fetchone()[0]
    for n in range(3):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body)
                        VALUES (%s, %s, %s, now() - make_interval(days => %s), 'hi')""", (chat, str(n), n % 2 == 0, n))
    conn.execute("INSERT INTO llm_usage (at, route, model, prompt_tokens, completion_tokens) VALUES (now(), 'outside', 'm', 5, 0)")
    conn.commit()
    return pid


def _opens(conn, pid):
    client = _client()
    for page in (*PAGES, f"/people/{pid}"):
        assert client.get(page).status_code == 200, page
    return client


def test_every_name_that_python_knows_has_one_that_postgres_knows_with_the_same_clock(conn):
    known = {r[0] for r in conn.execute("SELECT name FROM pg_timezone_names")}
    older = available_timezones() - known
    assert {"US/Eastern", "Asia/Calcutta"} <= older  # the image leaves them out, which is what this is about
    now = datetime.now(timezone.utc)
    for name in older:
        current = cfg.known_zone(conn, name)
        assert current in known, name
        for at in (now, now + timedelta(days=182)):
            assert at.astimezone(ZoneInfo(name)).utcoffset() == at.astimezone(ZoneInfo(current)).utcoffset(), name


def test_an_older_name_counts_as_the_current_one_everywhere(conn, monkeypatch, caplog):
    pid = _someone(conn)
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "US/Eastern")
    with caplog.at_level(logging.WARNING, logger="tealeaves.config"):
        client = _opens(conn, pid)
    assert not caplog.records
    c = cfg.Config.load(conn)
    assert (cfg.tz_name(c), cfg.tz(c), cfg.unknown_zone(c)) == ("America/New_York", ZoneInfo("America/New_York"), "")
    assert "America/New_York , where it is" in _text(client.get("/settings/schedules").text)
    assert "America/New_York From the server's environment" in _text(client.get("/settings/server").text)
    assert "zone-unknown" not in client.get("/status").text
    db.note_timezone(conn)  # what the dashboards read
    assert conn.execute("SELECT now() AT TIME ZONE name = now() AT TIME ZONE 'America/New_York' FROM grafana.app_timezone"
                        ).fetchone()[0]


def test_a_name_that_is_no_zone_is_utc_and_status_shows_the_line(conn, monkeypatch, caplog):
    pid = _someone(conn)
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Europe/Berln")
    with caplog.at_level(logging.WARNING, logger="tealeaves.config"):
        client = _opens(conn, pid)
    assert [r.getMessage() for r in caplog.records] == [  # once, not for each page
        "timezone is Europe/Berln, which is no time zone that tealeaves knows, so every date and time is in UTC. Use a "
        "name such as Europe/Berlin."]
    page = client.get("/status").text
    assert ("The time zone Europe/Berln isn't known, so every date and time is in UTC. In .env, correct this line to a "
            "name such as Europe/Berlin or America/New_York, then run docker compose up -d: TEALEAVES__TIMEZONE=Europe/Berln"
            ) in _text(page)
    assert 'data-key="zone"' not in page  # one is set, so not also that none is
    schedules = _text(client.get("/settings/schedules").text)
    assert "UTC , where it is" in schedules
    assert "Europe/Berln, set in the server's environment, isn't a time zone that tealeaves knows, so it uses UTC." in schedules
    assert "UTC, as Europe/Berln isn't known From the server's environment" in _text(client.get("/settings/server").text)
    db.note_timezone(conn)
    assert conn.execute("SELECT name FROM grafana.app_timezone").fetchone()[0] == "UTC"


def test_the_line_to_correct_in_config_yaml(conn, monkeypatch, tmp_path):
    p = tmp_path / "config.yaml"
    monkeypatch.setenv("TEALEAVES_CONFIG", str(p))
    p.write_text("timezone: Mars/Olympus\n")
    said = "In config.yaml, correct this line to a name such as Europe/Berlin or America/New_York, then run docker compose restart: "
    assert said + "timezone: Mars/Olympus" in _text(_client().get("/status").text)
    p.write_text("timezone: 8\n")  # not even text
    assert said + "timezone: 8" in _text(_client().get("/status").text)
    p.write_text("timezone: Europe/Berlin\n")
    assert "zone-unknown" not in _client().get("/status").text


@pytest.mark.parametrize("empty", ["", "  "])
def test_an_empty_name_is_utc_and_status_says_that_none_is_set(conn, monkeypatch, empty):
    pid = _someone(conn)
    monkeypatch.setenv("TEALEAVES__TIMEZONE", empty)
    page = _opens(conn, pid).get("/status").text
    assert "Every date and time is in UTC, because no time zone is set." in _text(page) and "zone-unknown" not in page
    assert cfg.tz_name(cfg.Config.load(conn)) == cfg.tz_name(cfg.Config.load()) == "UTC"


def test_postgres_is_asked_once_for_each_name(conn, monkeypatch):
    asked = []

    class Counted:
        def execute(self, query, *args):
            asked.append("pg_timezone_names" in query)
            return conn.execute(query, *args)
    for name in ("Asia/Calcutta", "Asia/Calcutta", "Europe/Berln", "Europe/Berln"):
        monkeypatch.setenv("TEALEAVES__TIMEZONE", name)
        cfg.Config.load(Counted())
    assert sum(asked) == 2


def test_without_a_database_the_name_stays_as_it_is_written(monkeypatch):
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Europe/Berln")
    c = cfg.Config.load()
    assert cfg.tz_name(c) == "Europe/Berln" and cfg.unknown_zone(c) == ""

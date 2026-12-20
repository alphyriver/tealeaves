"""Short conversations (#89): the setting that leaves conversations of a few messages without a summary (unless a
message asks a question or names a day or a time), what it saves on Settings, how Status counts them, and the
check on the Checks page that they hold nothing a summary should keep.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
from datetime import timedelta

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _cfg(**analysis):
    from tealeaves import config as cfg
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": analysis}))


def test_min_messages_reads_the_setting_safely():
    from tealeaves.analysis import tiny
    assert tiny.min_messages(_cfg()) == 1 and tiny.skipped_sql(_cfg()) == "false"
    assert tiny.min_messages(_cfg(summary_min_messages=4)) == 4
    assert tiny.min_messages(_cfg(summary_min_messages="x")) == 1
    assert tiny.min_messages(_cfg(summary_min_messages=-3)) == 1
    assert "s.message_count < 4" in tiny.skipped_sql({"analysis.summary_min_messages": 4})
    assert "x.message_count < 3" in tiny.skipped_sql({"analysis.summary_min_messages": 3}, alias="x")


def _short_archive(conn):
    """Ana's chat: a six-message conversation, two-message ones without and with a question or a time, and one in
    Chinese naming tomorrow."""
    from test_checks import T0, _chat, _msg, _people, _session
    me, ana, _ben = _people(conn)
    chat = _chat(conn, ana, "a")
    out = {}
    specs = {"long": ["hi", "hey", "dinner was great", "yes it was", "let's go again", "sure"],
             "plain": ["ok", "omw"], "question": ["you there?", "yes"], "time": ["see you at 7:30", "ok"],
             "chinese": ["明天见", "好"], "day": ["free on sat", "yup"]}
    i = 0
    for k, (name, lines) in enumerate(specs.items()):
        start = T0 + timedelta(days=k)
        ids = []
        for j, line in enumerate(lines):
            i += 1
            ids.append(_msg(conn, chat, me, ana, i, line, is_me=j % 2 == 0, at=start + timedelta(minutes=j)))
        out[name] = _session(conn, chat, ids, start)
    conn.commit()
    return chat, out


@needs_db
def test_only_plain_short_conversations_are_skipped(conn):
    from tealeaves.analysis import llm_jobs, tiny
    chat, s = _short_archive(conn)
    c = _cfg(summary_min_messages=4)
    todo = {r[0] for r in llm_jobs.sessions_needing_summary(conn, chat, "1", "m", tiny.skipped_sql(c))}
    assert todo == {s["long"], s["question"], s["time"], s["chinese"], s["day"]}
    assert {r[0] for r in llm_jobs.sessions_needing_summary(conn, chat, "1", "m")} == set(s.values())
    e = tiny.effect(conn, c)
    assert (e["min"], e["total"], e["skipped"], e["seconds_each"]) == (4, 6, 1, 13.0)
    conn.execute("""INSERT INTO llm_usage (route, model, job_type, seconds) VALUES ('local', 'm', 'session_summary',
                    7200), ('local', 'm', 'session_summary', 3600)""")
    assert tiny.effect(conn, c)["hours_saved"] == 1.5
    assert tiny.effect_words(conn, c) == ("Now: 1 of 6 conversations get no summary, about 1.5 hours of model time "
                                          "at 5400 s each.")
    assert tiny.effect_words(conn, _cfg()).startswith("At 4 messages, 1 of 6 conversations would get no summary")
    conn.execute("UPDATE persons SET excluded = true")
    assert tiny.effect_words(conn, c) == "No conversations to summarise yet."


@needs_db
def test_status_counts_short_conversations_as_needing_none(conn):
    from datetime import date
    from tealeaves.analysis import tiny
    from tealeaves.api import figures
    from tealeaves import config as cfg
    chat, s = _short_archive(conn)
    st = figures.pipeline(conn)
    assert st["summaries_want"] == 6 and "short ones" not in st["steps"][3]["note"]
    cfg.set_ui_setting(conn, "analysis.summary_min_messages", 4)
    conn.commit()
    assert tiny.min_messages(cfg.Config.load(conn)) == 4
    st = figures.pipeline(conn)
    assert st["summaries_want"] == 5 and st["steps"][3]["note"] == "0 of 5; 1 short one needs none"
    grid = figures.coverage(conn, date(2026, 11, 20), months=3)
    (row,) = grid["rows"]
    assert row["squares"][-1]["title"] == "Nov 2026: 0 of 5 conversations summarised; 1 short one needs none"


@needs_db
def test_short_conversation_check_on_the_checks_page(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from tealeaves import checks
    from tealeaves.api.app import app
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    client = TestClient(app)
    page = client.get("/checks").text
    assert 'action="/checks/start/short_sessions"' in page and "Short conversations: 100" in page
    r = client.post("/checks/start/short_sessions", follow_redirects=False)
    assert "would+go+without+a+summary" in r.headers["location"]
    chat, s = _short_archive(conn)
    with pytest.raises(checks.CheckError, match="fewer than 2 messages"):
        checks.create_short_batch(conn, below=2)
    r = client.post("/checks/start/short_sessions", follow_redirects=False)
    bid = int(r.headers["location"].rsplit("/", 1)[1])
    batch = checks.get_batch(conn, bid)
    assert (batch["kind"], batch["total"], batch["title"], batch["rule"]) == \
        ("short_sessions", 1, "Short conversations: 1", {"below": 4})
    page = client.get(f"/checks/{bid}").text
    assert "Short conversation 1: a conversation with Ana Example" in page and "omw" in page
    assert "Does it hold anything a summary should keep?" in page and 'name="plan" value="yes"' in page
    item = checks.next_item(conn, bid)
    client.post(f"/checks/{bid}/items/{item['id']}", data={"plan": "yes", "personal": "no"})
    conn.rollback()
    assert conn.execute("SELECT answer FROM check_items WHERE id = %s", (item["id"],)).fetchone()[0] == \
        {"plan": True, "personal": False, "disagreement": False}
    page = client.get(f"/checks/{bid}").text
    assert "1 of 1 short conversations held something a summary should keep: a plan, a promise or an open " \
           "question in 1." in page
    assert "Some would be lost, so leave Shortest conversation summarised below 4 messages for now." in page
    conn.execute("UPDATE check_items SET answer = '{\"plan\": false}' WHERE id = %s", (item["id"],))
    conn.commit()
    assert "None so far, so a minimum of 4 messages loses nothing" in client.get(f"/checks/{bid}").text
    assert 'action="/checks/start/short_sessions"' not in client.get(f"/checks/{bid}").text


@needs_db
def test_settings_shows_what_the_minimum_saves(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    _short_archive(conn)
    page = TestClient(app).get("/settings/analysis").text
    assert "Shortest conversation summarised" in page and "analysis.summary_min_messages" in page
    assert "At 4 messages, 1 of 6 conversations would get no summary, about 0 hours" in page

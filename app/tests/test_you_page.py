"""The You page (#162): your own messages, the app's profile of you, your style with each person and what you owe,
with the full tables 50 to a page, the nav entry and the Status runs table linking a self_profile run to the
page. Synthetic data only. Needs DATABASE_URL (see conftest.py) and skips without it.
"""
import json
import os

import pytest

from test_messaging_share import _client, _direct, _import, _rebuild

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

PROFILE = {"big_five": {"openness": {"score": 4, "confidence": 0.6}, "agreeableness": {"score": 3.5}},
           "communication_style": {"warmth": {"score": 4, "quote": "see you soon"}},
           "interests": ["food"], "values": [{"value": "family"}], "words_in_window": 4321,
           "style_by_contact": [{"person": "Person 0", "note": "Longer messages."}, "not a dict"]}


def _profile(conn, me, payload=PROFILE):
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload, confidence)
                    VALUES ('self_profile', 'self_profile|self|180d', %s, 'local', 'local-reader', 'v3', %s::jsonb, 0.6)""",
                 (me, json.dumps(payload)))


def _people(conn, n):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(700 + i, f"Person {i}", [f"word {'x ' * i}"] * (20 - i)) for i in range(n)])
    me = _rebuild(conn)
    return me, {name: pid for pid, name in conn.execute("SELECT id, display_name FROM persons").fetchall()}


@needs_db
def test_an_empty_page_says_what_fills_it(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    conn.commit()
    html = _client().get("/you").text
    assert "Nothing you&#39;ve sent has been read yet" in html or "Nothing you've sent has been read yet" in html
    assert "hasn&#39;t written your profile yet" in html or "hasn't written your profile yet" in html
    assert "Your style with each person" not in html and "What you owe" not in html
    assert 'href="/you"' in html  # the nav entry


@needs_db
def test_the_profile_counts_and_style_table(conn):
    me, ids = _people(conn, 3)
    _profile(conn, me)
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (ids["Person 2"],))
    conn.commit()
    html = _client().get("/you").text
    assert "You&#39;ve sent <b>" in html or "You've sent <b>" in html
    assert "one to one with 2 people" in html  # the excluded person isn't counted
    assert "Open to new ideas" in html and "4 of 5" in html and "3.5 of 5" in html
    assert '<div class="traitgrid mine">' in html  # the reading of you is drawn green
    assert '<td data-label="Your typical reply">' in html  # each figure carries its label for the phone stack
    assert "<q>see you soon</q>" in html and "Interests: food." in html
    assert "as the local model read it: family" in html
    assert "<b>Person 0</b>: Longer messages." in html
    assert "Read from 4,321 words you wrote" in html and "confidence 60%" in html
    assert html.index(">Person 0</a>") < html.index(">Person 1</a>")  # more messages first
    assert ">Person 2</a>" not in html
    assert "See all" not in html  # two people: no full table needed
    assert "(-0.0)" not in html and ">-0.0<" not in html  # a difference that rounds to nothing shows as +0.0


@needs_db
def test_long_lists_link_to_their_full_tables(conn):
    from tealeaves.api import figures
    me, ids = _people(conn, 10)
    for i in range(10):
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                        VALUES ('open_loop', %s, %s, 'local', 'local-reader', 'v1', %s::jsonb)""",
                     (f"loop{i}", ids[f"Person {i}"], json.dumps({"text": f"Send thing {i}", "owner": "me"})))
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('open_loop', 'theirs', %s, 'local', 'local-reader', 'v1',
                            '{"text": "Their promise", "owner": "them"}'::jsonb)""", (ids["Person 0"],))
    rows, total = figures.self_style(conn)
    assert total == 10 and len(rows) == figures.YOU_ROWS and rows[0]["name"] == "Person 0"
    assert figures.owed(conn)[1] == 10
    conn.commit()
    c = _client()
    html = c.get("/you").text
    assert '<a href="/you/style">See all 10 people</a>' in html
    assert '<a href="/you/owed">See all 10 things you owe</a>' in html and "Their promise" not in html
    style = c.get("/you/style").text
    assert "Your style with each person" in style and ">Person 9</a>" in style and "1–10 of 10" in style
    owed = c.get("/you/owed?page=7").text  # past the end: the last page
    assert "What you owe" in owed and "Send thing 9" in owed


@needs_db
def test_empty_full_tables(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    conn.commit()
    c = _client()
    assert "Nothing is waiting on you." in c.get("/you/owed").text
    assert "No one yet" in c.get("/you/style").text


@needs_db
def test_the_status_runs_table_links_your_profile_to_the_page(conn):
    from tealeaves import config as cfg
    from tealeaves import runs
    run = runs.start(conn, "self_profile", cfg.Config.load(conn))
    runs.finish(conn, run, "done", {})
    other = runs.start(conn, "topics", cfg.Config.load(conn))
    runs.finish(conn, other, "done", {})
    conn.commit()
    html = _client().get("/runs").text
    assert '<a href="/you">Your own profile</a>' in html
    assert '<a href="/you">Finding topics</a>' not in html

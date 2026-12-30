"""The You page (#162): your own messages, the app's profile of you, your style with each person and your follow-ups,
with the full tables on pages of their own, the nav entry and the Status runs table linking a self_profile run to the
page. Synthetic data only. Needs DATABASE_URL (see conftest.py) and skips without it.
"""
import json
import os
from datetime import datetime, timezone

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
    assert "Your style" not in html and "Your follow-ups" not in html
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
    assert "<span>Openness</span>" in html and "4 of 5" in html and "3.5 of 5" in html
    assert '<div class="traitgrid mine">' in html  # the reading of you is drawn green
    assert '<td data-label="Your typical reply">' in html  # each figure carries its label for the phone stack
    assert "<q>see you soon</q>" in html and "Interests: food." in html
    assert "as the local model read it: family" in html
    assert "<b>Person 0</b>: Longer messages." in html
    assert "Read from 4,321 words you wrote" in html and "The model's own confidence, averaged over its ratings: 0.6, on a scale from 0 to 1" in html
    assert "A model made these readings, and they aren't checked against how you see yourself." in html
    assert "your labels" not in html  # nobody is asked for any (#605)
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
    rows = figures.self_style(conn)
    assert len(rows) == 10 and rows[0]["name"] == "Person 0"
    assert figures.follow_up_counts(conn) == {"": 11, "offered": 10, "waiting": 1, "plans": 0}
    conn.commit()
    c = _client()
    html = c.get("/you").text
    assert '<a href="/you/style">See all 10 people</a>' in html and html.split('id="style"')[1].count('<td class="name">') == figures.YOU_ROWS
    assert ('<a href="/you/follow-ups?show=offered">See all 10<span class="visually-hidden"> under Your next step</span></a>'
            in html and html.count("Send thing") == figures.FOLLOW_UP_ROWS)
    style = c.get("/you/style").text
    assert "Your style" in style and ">Person 9</a>" in style and 'aria-label="Pages"' not in style
    owed = c.get("/you/follow-ups?page=7").text  # past the end: the last page
    assert "Your follow-ups" in owed and "Send thing 9" in owed and 'aria-label="Pages"' not in owed


@needs_db
def test_follow_ups_come_first_and_a_plan_counts_under_who_would_act_as_on_the_other_pages(conn):
    """#559: a plan was in a group of its own here, so "Your next step" had fewer than on Overview and the person's page.
    Its row still says that it is only a possible plan (#288)."""
    from tealeaves.api import figures
    me, ids = _people(conn, 1)
    _profile(conn, me)
    pid = ids["Person 0"]
    sid = conn.execute("SELECT max(id) FROM sessions").fetchone()[0]
    for text, owner, kind in (("Send the photos", "me", "promise"), ("Say which day", "me", "question"),
                              ("Share the address", "them", "promise"), ("Get coffee", "me", "plan"),
                              ("See the exhibition", "them", "plan"), ("From before kinds", "me", None)):
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version, payload)
                        VALUES ('open_loop', %s, %s, %s, 'local', 'local-reader', 'v2', %s::jsonb)""",
                     (text, pid, sid, json.dumps({"text": text, "owner": owner, **({"kind": kind} if kind else {})})))
    conn.commit()
    c = _client()
    html = c.get("/you").text
    assert html.index("Your follow-ups</h2>") < html.index("Your style</h2>") < html.index("How you come across</h2>")
    part = html.split('id="follow-ups"')[1].split("</section>")[0]
    groups = {g.split("</h3>")[0]: g for g in part.split("<h3>")[1:]}
    assert list(groups) == ["Your next step", "What you&#39;re waiting on"]
    assert all(t in groups["Your next step"] for t in ("Send the photos", "Say which day", "From before kinds", "Get coffee"))
    assert "A possible plan. Next step: you." in _row(groups["Your next step"], "Get coffee")
    assert "Possible follow-up for you." in _row(groups["Your next step"], "Send the photos")
    assert "Share the address" in groups["What you&#39;re waiting on"] and "Possible follow-up for Person 0." in groups["What you&#39;re waiting on"]
    assert "A possible plan. Next step: Person 0." in _row(groups["What you&#39;re waiting on"], "See the exhibition")
    assert "owe" not in part
    today = datetime.now(timezone.utc).date()
    assert figures.open_totals(conn, today, [pid])[pid] == (4, 2)  # what Overview says about them
    assert [g["total"] for g in figures.open_with(conn, pid, "Person 0", today)] == [4, 2]  # and their own page
    assert "Suggestions" in part and "excerpts of your conversations" in part and "conversation summaries" not in part
    plans = c.get("/you/follow-ups?show=plans").text
    assert "See the exhibition" in plans and "Send the photos" not in plans
    assert '<option value="plans" selected>Possible plans (2)</option>' in plans and "All suggestions (6)</option>" in plans
    assert "Your next step (4)</option>" in plans and "What you&#39;re waiting on (2)</option>" in plans  # as on /you
    assert all(t in c.get("/you/follow-ups?show=offered").text for t in ("Get coffee", "Send the photos"))
    assert "All suggestions (6)</option>" in c.get("/you/follow-ups?show=nonsense").text


def _row(html, text):
    """The list item with this follow-up in it."""
    [row] = [li for li in html.split("<li")[1:] if li.split("</span>")[0].split(">", 1)[1].startswith(text)]
    return row


@needs_db
def test_the_lists_old_address_leads_to_the_new_one(conn):
    res = _client().get("/you/owed?page=2", follow_redirects=False)
    assert res.status_code == 308 and res.headers["location"] == "/you/follow-ups?page=2"


@needs_db
def test_empty_full_tables(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    conn.commit()
    c = _client()
    assert "No follow-ups here." in c.get("/you/follow-ups").text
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

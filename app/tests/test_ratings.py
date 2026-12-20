"""Your closeness and trait ratings (#54): TIPI scoring with every reverse-scored item, history, ranks only from
5 people, the person page before and after, and the ratings staying inside the app (Forget, merging, the Grafana
role). The scoring tests need nothing; the rest need DATABASE_URL (see conftest.py) and skip without it.
"""
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from tealeaves import ratings

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NEUTRAL = [4] * 10


# Scoring ---------------------------------------------------------------------------------------------------------

def test_all_fours_score_four_everywhere():
    assert ratings.score_tipi(NEUTRAL) == {t: 4.0 for t in ratings.TRAITS}


@pytest.mark.parametrize("item, trait", [
    (2, "agreeableness"),        # critical, quarrelsome
    (4, "emotional_stability"),  # anxious, easily upset
    (6, "extraversion"),         # reserved, quiet
    (8, "conscientiousness"),    # disorganised, careless
    (10, "openness"),            # conventional, uncreative
])
def test_each_reverse_scored_item_pulls_its_trait_down(item, trait):
    answers = list(NEUTRAL)
    answers[item - 1] = 7  # agreeing strongly with the reversed item: (4 + 8 - 7) / 2
    scored = ratings.score_tipi(answers)
    assert scored[trait] == 2.5
    assert all(v == 4.0 for t, v in scored.items() if t != trait)


@pytest.mark.parametrize("item, trait", [
    (1, "extraversion"), (3, "conscientiousness"), (5, "openness"), (7, "agreeableness"), (9, "emotional_stability"),
])
def test_each_plain_item_pushes_its_trait_up(item, trait):
    answers = list(NEUTRAL)
    answers[item - 1] = 7
    assert ratings.score_tipi(answers)[trait] == 5.5


def test_the_extremes_reach_one_and_seven():
    low = [1, 7, 1, 7, 1, 7, 1, 7, 1, 7]
    assert ratings.score_tipi(low) == {t: 1.0 for t in ratings.TRAITS}
    assert ratings.score_tipi([8 - v for v in low]) == {t: 7.0 for t in ratings.TRAITS}


def test_every_item_belongs_to_exactly_one_trait():
    used = sorted(i for pair in ratings.TIPI_KEY.values() for i in pair)
    assert used == list(range(1, 11)) and len(ratings.TIPI_ITEMS) == 10


def test_bad_answers_are_refused():
    with pytest.raises(ratings.RatingError):
        ratings.score_tipi([4] * 9)
    with pytest.raises(ratings.RatingError):
        ratings.score_tipi([4] * 9 + [8])


def test_the_apps_scale_moves_onto_seven_points():
    assert [ratings.model_on_seven(s) for s in (1, 2, 3, 4, 5)] == [1, 2.5, 4, 5.5, 7]


def test_ordinals():
    assert [ratings.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th"]


def test_ranks_share_a_place_on_the_same_score():
    values = {1: 6.0, 2: 5.0, 3: 5.0, 4: 2.0}
    assert ratings._rank(values, 1) == "1st"
    assert ratings._rank(values, 2) == "joint 2nd"
    assert ratings._rank(values, 4) == "4th"


def test_the_apps_big_five_ignores_other_and_broken_entries():
    labels = {"big_five": {"openness": {"score": 9}, "extraversion": {"score": "high"}, "warmth": {"score": 3},
                           "agreeableness": "4"}}
    assert ratings.model_big_five(labels) == {"openness": 5.0}
    assert ratings.model_big_five(None) == {}


def test_closeness_is_due_after_three_months():
    today = date(2026, 12, 20)
    at = lambda d: datetime.combine(today - timedelta(days=d), datetime.min.time(), timezone.utc)  # noqa: E731
    assert ratings.ios_due(at(91), today) and not ratings.ios_due(at(90), today)
    assert not ratings.ios_due(None, today)


# Storage ---------------------------------------------------------------------------------------------------------

def _person(conn, name, labels=None):
    pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
    if labels is not None:
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                        VALUES ('label', %s, %s, 'local', 'local-reader', 'v1', %s::jsonb)""",
                     (f"label|{pid}", pid, json.dumps({"big_five": labels})))
    return pid


def _labels(o, c, e, a, s):
    return {t: {"score": v} for t, v in zip(ratings.TRAITS, (o, c, e, a, s))}


@needs_db
def test_saving_keeps_every_rating(conn):
    pid = _person(conn, "Ana")
    ratings.save_closeness(conn, pid, "3")
    ratings.save_closeness(conn, pid, 5)
    ratings.save_tipi(conn, pid, NEUTRAL)
    got = ratings.history(conn, pid, "ios")
    assert [items for items, _ in got] == [[5], [3]]
    assert ratings.history(conn, pid, "tipi")[0][0] == NEUTRAL


@needs_db
def test_bad_ratings_say_what_to_fix(conn):
    pid = _person(conn, "Ana")
    with pytest.raises(ratings.RatingError, match="Pick the pair of circles"):
        ratings.save_closeness(conn, pid, "8")
    with pytest.raises(ratings.RatingError, match="Pick the pair of circles"):
        ratings.save_closeness(conn, pid, "")
    with pytest.raises(ratings.RatingError, match="for lines 2 and 9."):
        ratings.save_tipi(conn, pid, [4, None, 4, 4, 4, 4, 4, 4, "0", 4])
    with pytest.raises(ratings.RatingError, match="for line 10."):
        ratings.save_tipi(conn, pid, [4] * 9 + ["x"])
    with pytest.raises(ratings.RatingError, match="ten answers"):
        ratings.save_tipi(conn, pid, [4] * 9)
    assert ratings.history(conn, pid, "tipi") == []


@needs_db
def test_nobody_yourself_or_the_forgotten_cannot_be_rated(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    me = db.me_person_id(conn)
    gone = _person(conn, "Gone")
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (gone,))
    for pid in (me, gone, 999999):
        with pytest.raises(LookupError):
            ratings.save_closeness(conn, pid, 4)


@needs_db
def test_ranks_show_only_from_five_people(conn):
    people = [_person(conn, f"P{i}", _labels(1 + i % 5, 3, 3, 3, 3)) for i in range(5)]
    for i, pid in enumerate(people[:4]):
        ratings.save_tipi(conn, pid, [1 + i, 4, 4, 4, 1 + i, 4, 4, 4, 4, 4])
    rk, n = ratings.ranks(conn, people[0])
    assert rk == {} and n == 4
    ratings.save_tipi(conn, people[4], [7, 4, 4, 4, 7, 4, 4, 4, 4, 4])
    rk, n = ratings.ranks(conn, people[0])
    assert n == 5
    # Openness: you put P0 lowest (item 5 = 1), the app too (score 1 of 5).
    assert rk["openness"] == {"n": 5, "you": "5th", "app": "5th"}
    # Conscientiousness: everyone on 4 by you and 3 by the app, so all share first place.
    assert rk["conscientiousness"] == {"n": 5, "you": "joint 1st", "app": "joint 1st"}


@needs_db
def test_only_the_latest_tipi_and_current_reading_count(conn):
    people = [_person(conn, f"P{i}", _labels(3, 3, 3, 3, 3)) for i in range(5)]
    for pid in people:
        ratings.save_tipi(conn, pid, NEUTRAL)
    ratings.save_tipi(conn, people[0], [7, 4, 4, 4, 4, 4, 4, 4, 4, 4])  # a later rating replaces the first
    rk, _ = ratings.ranks(conn, people[0])
    assert rk["extraversion"]["you"] == "1st"
    unread = _person(conn, "No reading yet")
    ratings.save_tipi(conn, unread, NEUTRAL)
    assert ratings.ranks(conn, unread) == ({}, 5)  # rated by you, but the app hasn't read them


@needs_db
def test_the_section_before_and_after_rating(conn):
    today = date(2026, 12, 20)
    pid = _person(conn, "Ana", _labels(5, 3, 3, 3, 1))
    labels = {"big_five": _labels(5, 3, 3, 3, 1)}
    before = ratings.section(conn, pid, labels, today)
    assert before["tipi"] is None and before["closeness"] is None and before["has_model"]
    assert [r["you"] for r in before["rows"]] == [None] * 5
    assert before["rows"][0]["app"] == 7 and before["rows"][4]["app"] == 1
    ratings.save_tipi(conn, pid, NEUTRAL)
    ratings.save_closeness(conn, pid, 2)
    after = ratings.section(conn, pid, labels, today)
    assert after["tipi"] == NEUTRAL and after["tipi_times"] == 1 and after["closeness"] == 2
    assert all(r["you"] == 4.0 for r in after["rows"])
    assert not after["closeness_due"] and after["closeness_before"] == []


@needs_db
def test_without_the_apps_reading_your_rating_still_shows(conn):
    pid = _person(conn, "Ana")
    assert ratings.section(conn, pid, None, date(2026, 12, 20))["rows"] == []
    ratings.save_tipi(conn, pid, NEUTRAL)
    rows = ratings.section(conn, pid, None, date(2026, 12, 20))["rows"]
    assert len(rows) == 5 and all(r["app"] is None for r in rows)


# Privacy ---------------------------------------------------------------------------------------------------------

@needs_db
def test_forget_deletes_their_ratings(conn):
    from tealeaves.privacy import forget
    pid, other = _person(conn, "Ana"), _person(conn, "Ben")
    ratings.save_closeness(conn, pid, 4)
    ratings.save_tipi(conn, pid, NEUTRAL)
    ratings.save_closeness(conn, other, 4)
    forget.forget(conn, pid)
    assert conn.execute("SELECT count(*) FROM ratings WHERE person_id = %s", (pid,)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM ratings WHERE person_id = %s", (other,)).fetchone()[0] == 1


@needs_db
def test_merging_people_keeps_both_histories(conn):
    from tealeaves import config as cfg
    from tealeaves import db, people_merge
    db.ensure_me(conn, cfg.Config.load(conn))
    keep, gone = _person(conn, "Ana"), _person(conn, "Ana T")
    ratings.save_closeness(conn, keep, 3)
    ratings.save_closeness(conn, gone, 5)
    people_merge.merge(conn, keep, gone)
    assert sorted(i[0] for i, _ in ratings.history(conn, keep, "ios")) == [3, 5]


@needs_db
def test_the_grafana_role_cannot_read_ratings(conn):
    ok = conn.execute("SELECT has_table_privilege('grafana_ro', 'ratings', 'SELECT')").fetchone()[0]
    assert ok is False


def test_no_connected_app_tool_reads_ratings():
    from pathlib import Path
    from tealeaves import mcp_server
    src = "".join(p.read_text() for p in Path(mcp_server.__file__).parent.glob("*.py"))
    assert "FROM ratings" not in src and "tealeaves import ratings" not in src and "import ratings" not in src


# The person page -------------------------------------------------------------------------------------------------

def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@needs_db
def test_the_page_asks_first_and_keeps_the_apps_reading_folded(conn):
    pid = _person(conn, "Ana", _labels(4, 3, 3, 3, 3))
    conn.commit()
    html = _client().get(f"/people/{pid}").text
    assert "How you see them" in html and "Which pair of circles" in html and "I see Ana as:" in html
    assert html.count('name="closeness"') == 7 and html.count('name="tipi1"') == 7
    assert "Show the app&#39;s reading of these traits" in html or "Show the app's reading of these traits" in html
    assert "stays folded until you" in html
    assert "Open to new ideas" in html  # inside the fold, not in How they come across
    assert "by the app" not in html


@needs_db
def test_rating_from_the_page_then_seeing_the_comparison(conn):
    pid = _person(conn, "Ana", _labels(4, 3, 3, 3, 3))
    conn.commit()
    c = _client()
    r = c.post(f"/people/{pid}/closeness", data={"closeness": "5"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/people/{pid}?rated=closeness#ratings"
    form = {f"tipi{i}": "4" for i in range(1, 11)}
    r = c.post(f"/people/{pid}/traits", data=form, follow_redirects=False)
    assert r.headers["location"] == f"/people/{pid}?rated=traits#ratings"
    html = c.get(f"/people/{pid}?rated=traits").text
    assert "Saved. Earlier ratings stay" in html and "<b>5 of 7</b>" in html
    assert "you 4, the app 5.5 of 7" in html  # openness: TIPI 4, the app's 4 of 5 on 1-7
    assert "Rate the five traits again" in html and "Rate closeness again" in html
    assert "1 so far" in html  # ranks wait for 5 people


@needs_db
def test_page_errors_and_unknown_people(conn):
    pid = _person(conn, "Ana")
    conn.commit()
    c = _client()
    r = c.post(f"/people/{pid}/closeness", data={}, follow_redirects=False)
    assert "rating_error=" in r.headers["location"]
    assert "Pick the pair of circles" in c.get(r.headers["location"]).text
    r = c.post(f"/people/{pid}/traits", data={"tipi1": "4"}, follow_redirects=False)
    assert "rating_error=" in r.headers["location"]
    for path, data in (("closeness", {"closeness": "4"}), ("traits", {f"tipi{i}": "4" for i in range(1, 11)})):
        r = c.post(f"/people/999999/{path}", data=data, follow_redirects=False)
        assert r.headers["location"].startswith("/people?error=")


@needs_db
def test_closeness_asks_again_after_three_months(conn):
    pid = _person(conn, "Ana")
    conn.execute("INSERT INTO ratings (person_id, instrument, items, created_at) VALUES (%s, 'ios', '{6}', %s)",
                 (pid, datetime.now(timezone.utc) - timedelta(days=100)))
    conn.execute("INSERT INTO ratings (person_id, instrument, items, created_at) VALUES (%s, 'ios', '{4}', %s)",
                 (pid, datetime.now(timezone.utc) - timedelta(days=200)))
    conn.commit()
    html = _client().get(f"/people/{pid}").text
    assert "It&#39;s been 3 months since you rated closeness (6 of 7" in html or \
        "It's been 3 months since you rated closeness (6 of 7" in html

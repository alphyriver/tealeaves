"""Tie strength (#92): the cues and the equal-weight score on synthetic counts, the rebuild against a real
database, the rank and cues the person page shows, the rank agreement with closeness ratings once ten people
are rated, and the page itself, folded until you've rated closeness. Synthetic data only.

The cue and score tests need nothing; the rest need DATABASE_URL (see conftest.py) and skip without it.
"""
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tealeaves.analysis import stats
from test_messaging_share import _client, _direct, _import, _rebuild

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TZ = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def _words(pid, per, start, sent, received=0.0):
    return {("person", pid, per, start, "words.sent"): sent, ("person", pid, per, start, "words.received"): received}


def test_cues_from_the_counts_and_spans():
    sums = {}
    sums.update(_words(1, "month", date(2026, 11, 1), 100, 50))
    sums.update(_words(1, "month", date(2025, 1, 1), 1000))
    sums.update(_words(1, "day", date(2026, 11, 20), 30, 20))
    sums.update(_words(1, "day", date(2026, 8, 1), 999))  # more than 90 days before the newest message
    sums.update({("person", 1, "month", date(2026, 11, 1), "sessions"): 4,
                 ("person", 1, "month", date(2026, 11, 1), "sessions_started_by_me"): 3,
                 ("person", 1, "week", date(2026, 11, 16), "sessions"): 99,  # weeks repeat the months
                 ("all", None, "month", date(2026, 11, 1), "words.sent"): 5000,
                 ("person", 9, "month", date(2026, 11, 1), "words.sent"): 7})  # no span: not one to one
    spans = {1: (NOW - timedelta(days=400), NOW - timedelta(days=2)), 2: (NOW - timedelta(days=10), NOW)}
    feats = stats.tie_features(sums, spans, {1: (4, 1), 2: (2, 2)}, TZ)
    assert set(feats) == {1, 2}
    one = feats[1]
    assert one["days_since_last"] == pytest.approx(2) and one["days_known"] == pytest.approx(400)
    assert one["words_all"] == 1150 and one["words_90d"] == 50
    assert one["disclosure_share"] == 0.25 and one["started_by_me"] == 0.75
    two = feats[2]
    assert two["days_since_last"] == 0 and two["words_all"] == 0
    assert "disclosure_share" not in two  # two summaries: too few
    assert "started_by_me" not in two  # no conversations counted
    assert stats.tie_features(sums, {}, {}, TZ) == {}


def test_the_score_is_the_mean_of_standardised_cues():
    feats = {
        1: {"days_since_last": 1, "days_known": 1000, "words_90d": 5000, "words_all": 90000,
            "disclosure_share": 0.5, "started_by_me": 0.5},
        2: {"days_since_last": 30, "days_known": 300, "words_90d": 200, "words_all": 4000, "started_by_me": 0.9},
        3: {"days_since_last": 300, "days_known": 30, "words_90d": 0, "words_all": 100,
            "disclosure_share": 0.0, "started_by_me": 1.0},
    }
    scores = stats.tie_scores(feats)
    assert scores[1] > scores[2] > scores[3]
    # a cue someone lacks is left out of their mean rather than counted as average
    only_disclosure = {pid: {"disclosure_share": f.get("disclosure_share")} for pid, f in feats.items()
                       if "disclosure_share" in f}
    assert set(stats.tie_scores({**only_disclosure, 4: {"disclosure_share": 0.25}})) == {1, 3, 4}
    # recency turned round: the more recent ranks higher, with all else equal
    same = {"days_known": 100, "words_90d": 10, "words_all": 100}
    pair = stats.tie_scores({1: {**same, "days_since_last": 1}, 2: {**same, "days_since_last": 100},
                             3: {**same, "days_since_last": 50}})
    assert pair[1] > pair[3] > pair[2]
    # taking turns at starting counts as higher than one side always starting
    turns = stats.tie_scores({1: {"started_by_me": 0.5}, 2: {"started_by_me": 0.0}, 3: {"started_by_me": 1.0}})
    assert turns[1] > turns[2] == turns[3]


def test_too_few_people_or_cues_that_never_vary_give_no_score():
    assert stats.tie_scores({1: {"words_all": 1}, 2: {"words_all": 2}}) == {}
    flat = {pid: {"words_all": 10, "days_known": 5} for pid in (1, 2, 3)}
    assert stats.tie_scores(flat) == {}
    lone = stats.tie_scores({1: {"words_all": 10}, 2: {"days_known": 5}, 3: {"days_known": 7}})
    assert set(lone) == {2, 3} and lone[2] == pytest.approx(-1) and lone[3] == pytest.approx(1)


def test_the_cues_as_the_page_writes_them():
    from tealeaves.api.figures import tie_shown
    assert tie_shown("days_since_last", 0.2) == "Under a day"
    assert tie_shown("days_since_last", 1) == "1 day" and tie_shown("days_since_last", 12.4) == "12 days"
    assert tie_shown("days_known", 200) == "7 months" and tie_shown("days_known", 1000) == "2.7 years"
    assert tie_shown("words_all", 12345.6) == "12,346"
    assert tie_shown("disclosure_share", 0.354) == "35%"
    assert tie_shown("started_by_me", 0.6) == "You start 60%"
    assert tie_shown("disclosure_share", None) == "Too few summaries"
    assert tie_shown("started_by_me", None) == "Too few conversations"
    assert tie_shown("words_90d", None) == "None"


# Against a database ----------------------------------------------------------------------------------------------

def _people(conn, n=4):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(600 + i, f"Person {i}", ["word " * (30 - 5 * i)] * (4 - i)) for i in range(n)])
    me = _rebuild(conn)
    ids = {name: pid for pid, name in conn.execute(
        "SELECT id, display_name FROM persons WHERE display_name LIKE 'Person %'").fetchall()}
    return me, ids


def _value(conn, pid, metric):
    row = conn.execute("""SELECT value, run_id FROM metric_rollups WHERE scope = 'person' AND period = 'all'
                          AND person_id = %s AND metric = %s""", (pid, metric)).fetchone()
    return row[0] if row else None


@needs_db
def test_rebuild_writes_the_score_and_cues(conn):
    _me, ids = _people(conn)
    scores = {name: _value(conn, pid, "tie_strength") for name, pid in ids.items()}
    assert all(v is not None for v in scores.values())
    assert scores["Person 0"] == max(scores.values())  # most words exchanged
    assert _value(conn, ids["Person 0"], "tie_words_all") > _value(conn, ids["Person 3"], "tie_words_all")
    assert _value(conn, ids["Person 0"], "tie_disclosure_share") is None  # no summaries
    assert int(stats.STATS_VERSION) >= 4  # 4 added tie strength


@needs_db
def test_summaries_with_counts_give_the_share_with_something_personal(conn):
    _me, ids = _people(conn)
    pid = ids["Person 0"]
    from tealeaves.analysis.sessions import build_sessions
    build_sessions(conn, conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (pid,)).fetchone()[0], 3)
    sid, chat = conn.execute("""SELECT s.id, s.chat_id FROM sessions s JOIN chats ch ON ch.id = s.chat_id
                                WHERE ch.counterpart_person_id = %s LIMIT 1""", (pid,)).fetchone()
    for i, counts in enumerate(({"self_disclosure_me": 1}, {"self_disclosure_them": 0}, {}, None)):
        payload = '{"summary": "x"' + (f', "counts": {__import__("json").dumps(counts)}' if counts is not None
                                       else "") + "}"
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model,
                                              prompt_version, payload)
                        VALUES ('summary', %s, %s, %s, %s, 'local', 'local-reader', 'v1', %s::jsonb)""",
                     (f"t{i}", pid, chat, sid, payload))
    _rebuild(conn)
    assert _value(conn, pid, "tie_disclosure_share") == pytest.approx(1 / 3)  # the summary without counts is left out


@needs_db
def test_excluded_people_are_left_out(conn):
    _me, ids = _people(conn)
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (ids["Person 1"],))
    _rebuild(conn)
    assert _value(conn, ids["Person 1"], "tie_strength") is None
    assert _value(conn, ids["Person 0"], "tie_strength") is not None


@needs_db
def test_the_figure_ranks_and_compares_with_the_middle(conn):
    _me, ids = _people(conn)
    t = _tie(conn, ids["Person 0"])
    assert t["rank"] == "1st" and t["n"] == 4
    words = next(f for f in t["features"] if f["key"] == "words_all")
    assert words["value"] > words["middle"] and words["name"] == "Words exchanged, all time"
    assert next(f for f in t["features"] if f["key"] == "disclosure_share")["shown"] == "Too few summaries"
    assert t["agreement"] is None and t["rated"] == 0
    assert _tie(conn, 10**9) is None
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (ids["Person 3"],))
    assert _tie(conn, ids["Person 0"])["n"] == 3


@needs_db
def test_since_you_last_talked_counts_to_today_as_the_top_of_the_page_does(conn):
    """#433: the newest message in the archive is another person's, so the two counts would differ."""
    _me, ids = _people(conn)
    pid = ids["Person 0"]
    for person, days in ((ids["Person 0"], 30), (ids["Person 1"], 26)):
        conn.execute("""UPDATE messages SET sent_at = now() - make_interval(days => %s, hours => 1) WHERE chat_id IN
                        (SELECT id FROM chats WHERE counterpart_person_id = %s)""", (days, person))
    conn.execute("""UPDATE messages SET sent_at = now() - interval '90 days' WHERE chat_id IN
                    (SELECT id FROM chats WHERE counterpart_person_id = ANY(%s))""", ([ids["Person 2"], ids["Person 3"]],))
    _rebuild(conn)
    since = next(f for f in _tie(conn, pid)["features"] if f["key"] == "days_since_last")
    assert since["shown"] == "30 days" and since["middle_shown"] == "2 months"  # the middle counts to today too
    conn.commit()
    html = _client().get(f"/people/{pid}").text
    assert "The last was 30 days ago" in html
    assert re.search(r"Since you last talked</th><td>30 days</td>", html)


@needs_db
def test_since_your_first_message_counts_to_today_and_not_to_the_last_one(conn):
    """#555: for someone you last talked to a year ago, the row read a year too short."""
    _me, ids = _people(conn)
    pid = ids["Person 0"]
    for person, first, last in ((pid, 1100, 400), (ids["Person 1"], 800, 20), (ids["Person 2"], 40, 30), (ids["Person 3"], 30, 21)):
        conn.execute("""UPDATE messages m SET sent_at = now() - make_interval(days => CASE WHEN m.id = (
                          SELECT min(x.id) FROM messages x WHERE x.chat_id = m.chat_id) THEN %s ELSE %s END, hours => 1)
                        WHERE m.chat_id IN (SELECT id FROM chats WHERE counterpart_person_id = %s)""", (first, last, person))
    _rebuild(conn)
    assert _value(conn, pid, "tie_days_known") == pytest.approx(1080)  # the rank's: to the newest message in the archive
    known = next(f for f in _tie(conn, pid)["features"] if f["key"] == "days_known")
    assert known["shown"] == "3.0 years" and known["middle"] == 420  # the middle counts to today too
    conn.commit()
    html = _client().get(f"/people/{pid}").text
    assert re.search(r"Since you last talked</th><td>13 months</td>", html)
    assert re.search(r"Since your first message</th><td>3.0 years</td>", html)


@needs_db
def test_rank_agreement_with_the_models_closeness_once_ten_are_read(conn):
    _me, ids = _people(conn, n=4)
    pids = []
    for i in range(10):
        pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (f"Rated {i}",)).fetchone()[0]
        conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                        VALUES ('person', %s, 'all', '1970-01-01', 'tie_strength', %s)""", (pid, float(i)))
        pids.append(pid)
    for i, pid in enumerate(pids[:9]):
        _read_closeness(conn, pid, 1 + i % 7)
    assert _tie(conn, pids[0])["agreement"] is None  # nine read
    _read_closeness(conn, pids[9], 7)
    _read_closeness(conn, pids[0], 7)  # the newest reading counts
    t = _tie(conn, pids[0])
    assert t["rated"] == 10 and -1 <= t["agreement"] <= 1
    from tealeaves.agreement import spearman
    latest = [7] + [1 + i % 7 for i in range(1, 9)] + [7]
    assert t["agreement"] == pytest.approx(spearman([float(i) for i in range(10)], [float(v) for v in latest]))


@needs_db
def test_the_person_page_shows_it_beside_the_models_closeness(conn):
    _me, ids = _people(conn)
    pid = ids["Person 0"]
    conn.commit()
    html = _client().get(f"/people/{pid}").text
    assert "Show the tie strength" not in html and "stays folded" not in html
    assert "Tie strength from your messages: <b>1st of 4</b>" in html
    assert "Once 10 people have the local model's closeness reading" in html and "0 so far" in html
    assert "hasn't read how close you and Person 0 are yet" in html
    assert 'data-status="descriptive">Counted exactly from the messages' in html
    _read_closeness(conn, pid, 5)
    conn.commit()
    html = _client().get(f"/people/{pid}").text
    assert "<b>5 of 7</b> by the local model." in html
    assert "<th scope=\"row\">Words exchanged, last 90 days</th>" in html
    assert "1 so far" in html


@needs_db
def test_no_score_no_section(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(700, "Solo", ["hello there"] * 2)])
    _rebuild(conn)
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Solo'").fetchone()[0]
    conn.commit()
    assert "Tie strength" not in _client().get(f"/people/{pid}").text  # one person: nothing to rank against


def _tie(conn, pid, now=None):
    from tealeaves.api import figures
    return figures.tie_strength(conn, pid, figures.talked(conn), now or datetime.now(timezone.utc))


def _read_closeness(conn, pid, score):
    """The local model's closeness reading of pid (person_labels v4, #39); a newer one replaces the earlier."""
    new = conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
           VALUES ('label', 'label|' || %s || '|' || gen_random_uuid(), %s, 'local', 'local-reader', 'v4', %s::jsonb)
           RETURNING id""", (pid, pid, json.dumps({"closeness": {"score": score, "confidence": 0.6}}))).fetchone()[0]
    conn.execute("""UPDATE findings SET superseded_by = %s WHERE kind = 'label' AND person_id = %s AND id <> %s
                      AND superseded_by IS NULL""", (new, pid, new))

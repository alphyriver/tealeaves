"""Your share of messaging per person, with Dunbar's layers (#91): the rollups on synthetic counts, the rebuild
against a real database, the People section and Circle column, and the monthly series pushed for Grafana.
The rollup tests need nothing; the rest need DATABASE_URL (see conftest.py) and skip without it.
"""
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from tealeaves.analysis.stats import share_rollups

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ME = 1
M = date(2026, 11, 1)
Q = date(2026, 10, 1)


def _sums(words: dict, me_words: float, per="month", start=M, msgs=None):
    s = {}
    for pid, w in words.items():
        s[("person", pid, per, start, "words.sent")] = w
        s[("person", pid, per, start, "messages.sent")] = (msgs or {}).get(pid, w / 10)
        s[("person", pid, per, start, "words.received")] = 999  # their side never counts
    s[("self", ME, per, start, "words.sent")] = me_words
    return s


def _by(rows):
    return {(r[0], r[1], r[2], r[3], r[4]): r[5] for r in rows}


def test_each_persons_share_of_your_words_and_messages():
    out = _by(share_rollups(_sums({10: 600, 11: 300, 12: 100}, 1000, msgs={10: 1, 11: 1, 12: 2}), ME))
    assert out[("person", 10, "month", M, "share_of_my_words")] == 0.6
    assert out[("person", 12, "month", M, "share_of_my_words")] == 0.1
    assert out[("person", 12, "month", M, "share_of_my_messages")] == 0.5
    assert sum(v for k, v in out.items() if k[4] == "share_of_my_words") == pytest.approx(1.0)


def test_top_shares_and_groups():
    words = {pid: w for pid, w in zip(range(100, 120), [50, 40, 30, 20, 10] + [5] * 10 + [1] * 5)}  # 20 people
    total = sum(words.values())  # 205
    out = _by(share_rollups(_sums(words, total + 95), ME))  # 95 words went to groups
    assert out[("self", ME, "month", M, "top5_share")] == pytest.approx(150 / 205)
    assert out[("self", ME, "month", M, "top15_share")] == pytest.approx(200 / 205)
    assert out[("self", ME, "month", M, "top50_share")] == 1.0  # fewer than 50 people: all of it
    assert out[("self", ME, "month", M, "group_share")] == pytest.approx(95 / 300)


def test_ties_and_order_do_not_change_the_top_share():
    a = _by(share_rollups(_sums({1: 10, 2: 10, 3: 10, 4: 10, 5: 10, 6: 10}, 60), ME))
    assert a[("self", ME, "month", M, "top5_share")] == pytest.approx(50 / 60)
    assert a[("self", ME, "month", M, "group_share")] == 0.0


def test_only_groups_in_a_period():
    out = _by(share_rollups({("self", ME, "month", M, "words.sent"): 40.0}, ME))
    assert out == {("self", ME, "month", M, "group_share"): 1.0}


def test_quarters_count_and_days_and_weeks_do_not():
    s = _sums({1: 30, 2: 10}, 40, per="quarter", start=Q)
    s.update(_sums({1: 5}, 5, per="day", start=M))
    s.update(_sums({1: 5}, 5, per="week", start=M))
    out = share_rollups(s, ME)
    assert {r[2] for r in out} == {"quarter"}
    assert _by(out)[("person", 1, "quarter", Q, "share_of_my_words")] == 0.75


def test_nothing_sent_nothing_written():
    assert share_rollups({("person", 1, "month", M, "words.received"): 10.0}, ME) == []


# Against a database ----------------------------------------------------------------------------------------------

T0 = datetime(2026, 11, 3, 9, tzinfo=timezone.utc)


def _import(conn, chats):
    from tealeaves import config as cfg
    from tealeaves.importers.common import finish_import, start_import, write_chats
    iid = start_import(conn, "telegram", "api", None, None)
    write_chats(conn, "telegram", "api", chats, "user1", iid, cfg.Config.load(conn))
    finish_import(conn, iid, {}, "done")


def _direct(uid, name, mine: list[str], theirs: int = 1):
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage(f"{uid}-{i}", T0 + timedelta(minutes=i), "user1", "Me", body)
            for i, body in enumerate(mine)]
    msgs += [ParsedMessage(f"{uid}-t{i}", T0 + timedelta(minutes=100 + i), f"user{uid}", name, "ok")
             for i in range(theirs)]
    return ParsedChat(str(uid), "direct", name, 2, "api", f"user{uid}", name, msgs)


def _group(mine_words: int):
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage("g1", T0, "user1", "Me", " ".join(["word"] * mine_words)),
            ParsedMessage("g2", T0 + timedelta(minutes=1), "user901", "Zed", "hello all")]
    return ParsedChat("900", "group", "Club", 3, "api", messages=msgs)


def _rebuild(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis.stats import rebuild_rollups
    c = cfg.Config.load(conn)
    db.ensure_me(conn, c)
    me = db.me_person_id(conn)
    rebuild_rollups(conn, c, me)
    return me


def _rollup(conn, scope, metric, pid=None, period="month"):
    row = conn.execute(
        """SELECT value FROM metric_rollups WHERE scope = %s AND metric = %s AND period = %s
             AND period_start = '2026-11-01' AND (%s::bigint IS NULL OR person_id = %s)""",
        (scope, metric, period, pid, pid)).fetchone()
    return row[0] if row else None


@needs_db
def test_rebuild_writes_the_shares(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(501, "Ana", ["one two three"] * 2), _direct(502, "Ben", ["one two three four"]),
                   _group(10)])
    me = _rebuild(conn)
    ana = conn.execute("SELECT id FROM persons WHERE display_name = 'Ana'").fetchone()[0]
    assert _rollup(conn, "person", "share_of_my_words", ana) == pytest.approx(6 / 10)
    assert _rollup(conn, "person", "share_of_my_messages", ana) == pytest.approx(2 / 3)
    assert _rollup(conn, "self", "top5_share", me) == 1.0
    assert _rollup(conn, "self", "group_share", me) == pytest.approx(10 / 20)
    assert _rollup(conn, "self", "top5_share", me, "quarter") is None  # quarter starts 1 Oct, not 1 Nov
    from tealeaves.analysis.stats import STATS_VERSION
    assert int(STATS_VERSION) >= 3  # 3 added the shares


def _seed_rollups(conn, words: dict, mine: float, today: date):
    """Monthly words.sent rollups for people (created as needed) and you, in the current month."""
    from tealeaves.api.figures import month_start
    ids = {}
    for name, w in words.items():
        pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
        ids[name] = pid
        conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                        VALUES ('person', %s, 'month', %s, 'words.sent', %s)""", (pid, month_start(today), w))
    conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                    VALUES ('self', NULL, 'month', %s, 'words.sent', %s)""", (month_start(today), mine))
    return ids


@needs_db
def test_spread_over_the_last_twelve_months(conn):
    from tealeaves.api import figures
    today = date(2026, 12, 20)
    assert figures.spread(conn, today) is None
    words = {f"P{i:02d}": w for i, w in enumerate([400, 200, 100, 100, 50, 50, 30, 20, 20, 10, 10, 5, 5])}
    ids = _seed_rollups(conn, words, 1000 + 250, today)
    # Older than 12 months: left out.
    conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                    VALUES ('person', %s, 'month', '2025-11-01', 'words.sent', 5000)""", (ids["P12"],))
    sp = figures.spread(conn, today)
    assert sp["people"] == 13
    assert sp["top"][5] == pytest.approx(850 / 1000)
    assert sp["top"][15] == 1.0 and sp["top"][50] == 1.0
    assert sp["groups"] == pytest.approx(250 / 1250)
    assert sp["circles"][ids["P00"]] == {"rank": 1, "circle": 5}
    assert sp["circles"][ids["P05"]] == {"rank": 6, "circle": 15}
    assert [(g["label"], round(g["share"], 3)) for g in sp["segments"]] == [("Closest 5", 0.85), ("Next 10", 0.15)]
    assert [(d["n"], d["left"]) for d in sp["dunbar"]] == [(5, 40.0), (15, 60.0)]
    assert sp["spark5"] is None  # no quarterly rollups yet


@needs_db
def test_spread_leaves_out_the_excluded_and_forgotten(conn):
    from tealeaves.api import figures
    today = date(2026, 12, 20)
    ids = _seed_rollups(conn, {"Ana": 300, "Ben": 100, "Cy": 100}, 500, today)
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (ids["Ben"],))
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (ids["Cy"],))
    sp = figures.spread(conn, today)
    assert sp["people"] == 1 and set(sp["circles"]) == {ids["Ana"]}


@needs_db
def test_spread_sparklines_by_quarter(conn):
    from tealeaves.api import figures
    today = date(2026, 12, 20)
    _seed_rollups(conn, {"Ana": 300}, 300, today)
    for i, (q, v5, v15) in enumerate([("2026-01-01", 0.5, 0.7), ("2026-04-01", 0.6, 0.8), ("2026-07-01", 0.4, 0.75),
                                      ("2026-10-01", 0.55, 0.9)]):
        for metric, v in (("top5_share", v5), ("top15_share", v15)):
            conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                            VALUES ('self', NULL, 'quarter', %s, %s, %s)""", (q, metric, v))
    sp = figures.spread(conn, today)
    assert sp["spark5"] and sp["spark15"] and sp["quarters"] == 4


def test_the_bar_parts():
    from tealeaves.api.figures import _segments
    shares = [i / 60 for i in range(1, 61)]  # 60 people, equal words each
    got = [(g["label"], round(g["share"], 4)) for g in _segments(shares)]
    assert got == [("Closest 5", round(5 / 60, 4)), ("Next 10", round(10 / 60, 4)), ("Next 35", round(35 / 60, 4)),
                   ("Everyone else", round(10 / 60, 4))]
    assert [g["label"] for g in _segments([0.7, 1.0])] == ["Closest 5"]


def test_circles():
    from tealeaves.api.figures import _circle
    assert [_circle(r) for r in (1, 5, 6, 15, 16, 50, 51, 150, 151)] == [5, 5, 15, 15, 50, 50, 150, 150, None]


# The People page -------------------------------------------------------------------------------------------------

def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@needs_db
def test_people_shows_the_spread_and_circles(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(500 + i, f"Person {i}", ["word " * (40 - 2 * i)] * 3) for i in range(7)] + [_group(30)])
    _rebuild(conn)
    conn.commit()
    c = _client()
    html = c.get("/people").text
    assert "How your messaging is spread" in html
    assert "your closest 5 got <b>" in html and "your closest 15 got" not in html  # 7 people: 15 is everyone
    assert "Group chats took" in html
    assert "Dunbar 2020" in html and "a reference, not a target" in html
    assert "Once 10 people have the local model's closeness reading, this shows how closely each person's share of your words matches it" in html
    assert "<th class=\"circle\">Circle</th>" in html
    rows = c.get("/people?sort=circle").text
    order = [rows.index(f">Person {i}<") for i in range(7)]
    assert order == sorted(order)  # closest first: Person 0 wrote to most
    assert "Closest circle first" in rows


@needs_db
def test_tracked_people_say_their_circle(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(501, "Ana", ["one two three"] * 2)])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name = 'Ana'")
    _rebuild(conn)
    conn.commit()
    assert "In your closest 5 over the last 12 months." in _client().get("/people?tracked=all").text


@needs_db
def test_people_without_one_to_one_words_has_no_spread(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_group(10)])
    _rebuild(conn)
    conn.commit()
    assert "How your messaging is spread" not in _client().get("/people").text


# Grafana ---------------------------------------------------------------------------------------------------------

@needs_db
def test_the_monthly_shares_are_pushed(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.metrics import push
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, [_direct(501, "Ana", ["one two three"] * 12, theirs=12), _group(10)])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name = 'Ana'")
    _rebuild(conn)
    lines = push.build_lines(conn, cfg.Config.load(conn))
    names = {ln.split("{")[0] for ln in lines}
    assert {"tealeaves_top5_share", "tealeaves_top15_share", "tealeaves_top50_share", "tealeaves_group_share",
            "tealeaves_share_of_my_words"} <= names
    top5 = [ln for ln in lines if ln.startswith("tealeaves_top5_share")]
    assert all('person="self"' in ln and 'period="month"' in ln for ln in top5)


def test_the_dashboards_show_the_shares():
    dash = Path(__file__).resolve().parents[1] / "grafana" / "dashboards"
    overview = json.loads((dash / "tealeaves-overview.json").read_text())
    person = json.loads((dash / "tealeaves-person.json").read_text())
    exprs = [t["expr"] for p in overview["panels"] for t in p.get("targets", []) if "expr" in t]
    assert any("tealeaves_top5_share" in e for e in exprs) and any("tealeaves_top15_share" in e for e in exprs)
    exprs = [t["expr"] for p in person["panels"] for t in p.get("targets", []) if "expr" in t]
    assert any('tealeaves_share_of_my_words{person="$person"' in e for e in exprs)


@needs_db
def test_the_spread_is_set_against_the_models_closeness_once_ten_are_read(conn):
    """#198, #39: each person's share of your words against the local model's closeness reading, from 10 people."""
    from tealeaves.agreement import spearman
    from tealeaves.api import figures
    today = date(2026, 12, 20)
    ids = _seed_rollups(conn, {f"P{i}": 10 * (i + 1) for i in range(11)}, 700, today)
    unshared = conn.execute("INSERT INTO persons (display_name) VALUES ('No words') RETURNING id").fetchone()[0]
    _read_closeness(conn, unshared, 7)  # read, but no share: left out
    for i in range(9):
        _read_closeness(conn, ids[f"P{i}"], 1 + i % 7)
    sp = figures.spread(conn, today)
    assert sp["agreement"] is None and sp["rated"] == 9
    _read_closeness(conn, ids["P9"], 7)
    _read_closeness(conn, ids["P0"], 6)  # the newest reading counts
    sp = figures.spread(conn, today)
    assert sp["rated"] == 10
    latest = [6] + [1 + i % 7 for i in range(1, 9)] + [7]
    assert sp["agreement"] == pytest.approx(spearman([float(10 * (i + 1)) for i in range(10)], [float(v) for v in latest]))
    conn.commit()
    html = _client().get("/people").text
    assert "Across the 10 people the local model has read for closeness" in html
    assert f"<b>{sp['agreement']:.2f}</b>" in html


def _read_closeness(conn, pid, score):
    """The local model's closeness reading of pid (person_labels v4, #39); a newer one replaces the earlier."""
    new = conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
           VALUES ('label', 'label|' || %s || '|' || gen_random_uuid(), %s, 'local', 'local-reader', 'v4', %s::jsonb)
           RETURNING id""", (pid, pid, json.dumps({"closeness": {"score": score, "confidence": 0.6}}))).fetchone()[0]
    conn.execute("""UPDATE findings SET superseded_by = %s WHERE kind = 'label' AND person_id = %s AND id <> %s
                      AND superseded_by IS NULL""", (new, pid, new))

"""Style matching turn by turn (#93): rLSM per reply on hand-made turns, a synthetic dialogue where one side copies
the other (the copier's direction scores higher), Singlish particles reported apart, the two checks (turn against
session, earlier against later half), the series pushed for Grafana and the person dashboard panel.

The pure tests need nothing; the rebuild tests need DATABASE_URL (see conftest.py) and skip without it.
"""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tealeaves.analysis import stats

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _turn(text):
    f = stats.features(text)
    return f["fw"], f["words"], {"particles": f["particles"]}


def test_a_reply_that_uses_the_same_function_words_matches():
    prev = _turn("I think the cat is on the mat and it is not happy")
    assert stats.rlsm(prev[0], prev[1], prev[0], prev[1]) == pytest.approx(1, abs=1e-3)
    other = _turn("lunch tomorrow sounds good")
    assert stats.rlsm(prev[0], prev[1], other[0], other[1]) == pytest.approx(0, abs=1e-2)  # no function words back


def test_categories_neither_turn_used_are_left_out():
    a = {"article": 1}
    assert stats.rlsm(a, 4, {"article": 1}, 4) == pytest.approx(1, abs=1e-3)  # the eight unused don't count as matches
    assert stats.rlsm({}, 3, {}, 3) is None  # nothing used at all
    assert stats.rlsm(a, 0, a, 4) is None and stats.rlsm(a, 4, a, 0) is None
    half = stats.rlsm({"article": 2}, 10, {"article": 1}, 10)
    assert half == pytest.approx(1 - 0.1 / 0.3001)


def test_particles_count_as_their_own_category():
    f = stats.features("ok lah see you later leh, wah so late sia")
    assert f["particles"] == 3
    p = _turn("can lah")
    r = _turn("sure lah")
    assert stats.rlsm(p[2], p[1], r[2], r[1], ("particles",)) == pytest.approx(1, abs=1e-3)
    assert stats.rlsm(p[2], p[1], {"particles": 0}, 2, ("particles",)) == pytest.approx(0, abs=1e-2)


def test_the_two_checks_need_enough_people_and_pairs():
    when = [datetime(2026, 1, 1) + timedelta(days=i) for i in range(40)]
    pairs = {pid: [(w, 0.1 * pid + (0.01 if i % 2 else 0)) for i, w in enumerate(when[:20])] for pid in range(1, 6)}
    sessions = {pid: 0.5 + 0.05 * pid for pid in range(1, 6)}
    out = stats.turn_checks(pairs, sessions)
    assert out["style_matching_turn_vs_session"] == pytest.approx(1)
    assert out["style_matching_turn_halves"] == pytest.approx(1)
    assert out["style_matching_turn_vs_session_people"] == 5 and out["style_matching_turn_halves_people"] == 5
    # four people, or too few pairs per half: nothing written
    assert stats.turn_checks({p: v for p, v in pairs.items() if p < 5}, sessions) == {}
    short = {pid: v[:15] for pid, v in pairs.items()}  # 15 pairs: enough as a whole, 7 and 8 per half
    out = stats.turn_checks(short, sessions)
    assert "style_matching_turn_vs_session" in out and "style_matching_turn_halves" not in out
    # every person on the same score: rank agreement says nothing, so nothing is written
    flat = {pid: [(w, 0.5) for w in when[:20]] for pid in range(1, 6)}
    assert stats.turn_checks(flat, sessions) == {}


# Against a database ----------------------------------------------------------------------------------------------

T0 = datetime(2026, 11, 3, 9, tzinfo=timezone.utc)
THEIRS = ["I went to the market and it was very busy", "we should try that new place on the corner",
          "are you coming with us or not", "maybe I can bring something for the party",
          "she said that it would be ready before noon", "honestly I never liked those shoes",
          "can you send me the photos from the trip", "there is a lot of food left over"]


def _dialogue(uid, name, copy=True):
    """Alternating turns: they write, you answer. With copy, your answer repeats their turn word for word, so
    your replies match theirs; their next turn is new, so it matches yours less."""
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs, t = [], T0
    for i, text in enumerate(THEIRS):
        msgs.append(ParsedMessage(f"{uid}-t{i}", t, f"user{uid}", name, text))
        t += timedelta(minutes=2)
        msgs.append(ParsedMessage(f"{uid}-m{i}", t, "user1", "Me",
                                  text if copy else "ok sounds good lah"))
        t += timedelta(minutes=2)
    return ParsedChat(str(uid), "direct", name, 2, "api", f"user{uid}", name, msgs)


def _rebuild_with_sessions(conn, chats):
    from test_messaging_share import _import, _rebuild
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis.sessions import build_sessions
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, chats)
    for (chat_id,) in conn.execute("SELECT id FROM chats").fetchall():
        build_sessions(conn, chat_id, 3)
    return _rebuild(conn)


def _value(conn, scope, pid, period, metric):
    row = conn.execute("""SELECT value FROM metric_rollups WHERE scope = %s AND coalesce(person_id, 0) = %s
                          AND period = %s AND metric = %s""", (scope, pid or 0, period, metric)).fetchone()
    return row[0] if row else None


@needs_db
def test_the_side_that_copies_scores_higher_in_its_direction(conn):
    _rebuild_with_sessions(conn, [_dialogue(801, "Copier")])
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Copier'").fetchone()[0]
    mine = _value(conn, "person", pid, "all", "style_matching_turn.sent")
    theirs = _value(conn, "person", pid, "all", "style_matching_turn.received")
    assert mine == pytest.approx(1, abs=1e-3)  # each of your replies repeats the turn it answers
    assert theirs < 0.8
    assert _value(conn, "person", pid, "week", "style_matching_turn.sent") == pytest.approx(mine)
    assert _value(conn, "person", pid, "month", "style_matching_turn.sent") == pytest.approx(mine)
    assert _value(conn, "all", None, "all", "style_matching_turn.sent") == pytest.approx(mine)
    # the per-session score is still written beside it
    assert _value(conn, "person", pid, "week", "style_matching") is not None
    assert int(stats.STATS_VERSION) >= 5  # 5 added turn-by-turn matching


@needs_db
def test_particles_are_reported_apart(conn):
    _rebuild_with_sessions(conn, [_dialogue(802, "Plain", copy=False)])
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Plain'").fetchone()[0]
    # your "lah" answers turns without particles: no match; their turns after it have none: no match either
    assert _value(conn, "person", pid, "all", "style_matching_particles.sent") == pytest.approx(0, abs=1e-2)
    assert _value(conn, "person", pid, "all", "style_matching_particles.received") == pytest.approx(0, abs=1e-2)
    # "ok sounds good lah" shares no function word with their turns
    assert _value(conn, "person", pid, "all", "style_matching_turn.sent") == pytest.approx(0, abs=1e-2)


@needs_db
def test_the_checks_are_written_once_five_people_have_enough_turns(conn):
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    chats = []
    for k in range(5):
        msgs, t = [], T0
        for i in range(24):  # 24 turns each side in one conversation: 47 scored pairs, halves of 23 and 24
            for side, text in (("them", THEIRS[(i + k) % len(THEIRS)]), ("me", "the " * (k + 1) + "I am here and it is fine")):
                msgs.append(ParsedMessage(f"{k}-{i}-{side}", t, "user1" if side == "me" else f"user{900 + k}",
                                          "Me" if side == "me" else f"Friend {k}", text))
                t += timedelta(minutes=3)
        chats.append(ParsedChat(str(900 + k), "direct", f"Friend {k}", 2, "api", f"user{900 + k}", f"Friend {k}", msgs))
    me = _rebuild_with_sessions(conn, chats)
    rho = _value(conn, "self", me, "all", "style_matching_turn_halves")
    assert rho is not None and -1 <= rho <= 1
    assert _value(conn, "self", me, "all", "style_matching_turn_halves_people") == 5
    assert _value(conn, "self", me, "all", "style_matching_turn_vs_session_people") == 5


@needs_db
def test_the_turn_series_is_pushed_each_way(conn):
    from tealeaves import config as cfg
    from tealeaves.metrics.push import build_lines
    _rebuild_with_sessions(conn, [_dialogue(803, "Pushed")])
    conn.execute("UPDATE persons SET tracked = true WHERE display_name = 'Pushed'")
    lines = build_lines(conn, cfg.Config.load(conn))
    turn = [x for x in lines if x.startswith("tealeaves_style_matching_turn{")]
    assert any('direction="sent"' in x and 'period="week"' in x for x in turn)
    assert any('direction="received"' in x for x in turn)
    assert not any(x.startswith("tealeaves_style_matching_particles") for x in lines)  # reported, not charted


def test_the_person_dashboard_shows_both_directions():
    path = Path(__file__).resolve().parents[1] / "grafana" / "dashboards" / "tealeaves-person.json"
    panels = json.loads(path.read_text())["panels"]
    panel = next(p for p in panels if "turn by turn" in p.get("title", ""))
    exprs = [t["expr"] for t in panel["targets"]]
    assert any("tealeaves_style_matching{" in e for e in exprs)
    assert any('direction="sent"' in e for e in exprs) and any('direction="received"' in e for e in exprs)

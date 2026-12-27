"""#19: the emotion mix. One emotion per message from a multi-label model, counted per quarter and over all time,
shown on the person page as shares of each side's scored messages. Synthetic messages only."""
from __future__ import annotations

import os

import pytest

from tealeaves.analysis import classifier

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def test_the_strongest_emotion_counts_only_when_clear():
    assert classifier.strongest_emotion([{"label": "Joy", "score": 0.91}, {"label": "love", "score": 0.6}]) == "joy"
    assert classifier.strongest_emotion([{"label": "anger", "score": 0.3}, {"label": "fear", "score": 0.2}]) == "neutral"
    assert classifier.strongest_emotion({"label": "SADNESS", "score": 0.5}) == "sadness"  # the threshold counts


def _scored(conn, emotions: dict[str, str]):
    """Give each message whose body is a key the sentiment model's score and the emotion named."""
    for body, emotion in emotions.items():
        conn.execute(
            """INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, emotion,
                                          language)
               SELECT id, 'xlm-t', '1', 0, 'neutral', %s, 'en' FROM messages WHERE body = %s""", (emotion, body))


def _rebuild(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis.stats import rebuild_rollups
    rebuild_rollups(conn, cfg.Config.load(conn), db.me_person_id(conn))


def _people(conn, chats):
    from test_messaging_share import _import
    from tealeaves import config as cfg
    from tealeaves import db
    db.ensure_me(conn, cfg.Config.load(conn))
    _import(conn, chats)
    return {n: p for p, n in conn.execute("SELECT id, display_name FROM persons").fetchall()}


def _value(conn, pid, metric, period="all"):
    row = conn.execute("""SELECT value FROM metric_rollups WHERE scope = 'person' AND person_id = %s
                          AND period = %s AND metric = %s""", (pid, period, metric)).fetchone()
    return row[0] if row else None


@needs_db
def test_rollups_count_each_emotion_per_quarter_and_all_time(conn):
    from test_wording import _chat
    ids = _people(conn, [_chat(951, "Fay", ["yay we won", "thanks a lot", "ok noted", "unscored one"],
                               ["so scary", "great news", "fine"])])
    _scored(conn, {"yay we won": "joy", "thanks a lot": "gratitude", "ok noted": "neutral",
                   "so scary": "fear", "great news": "joy", "fine": "neutral"})
    _rebuild(conn)
    fay = ids["Fay"]
    assert _value(conn, fay, "emotion_scored.sent") == 3  # the unscored message isn't counted
    assert _value(conn, fay, "emotion_joy_count.sent") == 1 and _value(conn, fay, "emotion_neutral_count.sent") == 1
    assert _value(conn, fay, "emotion_fear_count.received") == 1
    assert _value(conn, fay, "emotion_anger_count.sent") is None  # only emotions that came up are stored
    assert _value(conn, fay, "emotion_scored.sent", "quarter") == 3
    assert _value(conn, fay, "emotion_scored.sent", "month") is None  # not kept per month or week
    from tealeaves.analysis.stats import STATS_VERSION
    assert int(STATS_VERSION) >= 7  # 7 added emotions


@needs_db
def test_no_emotion_model_no_emotion_rows(conn):
    from test_wording import _chat
    ids = _people(conn, [_chat(952, "Gus", ["hello"], ["hi"])])
    conn.execute("""INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, language)
                    SELECT id, 'xlm-t', '1', 0, 'neutral', 'en' FROM messages""")
    _rebuild(conn)
    assert _value(conn, ids["Gus"], "emotion_scored.sent") is None


@needs_db
def test_the_figure_and_the_person_page(conn):
    from test_messaging_share import _client
    from test_wording import _chat
    from tealeaves.api import figures
    mine = ["m1", "m2", "m3", "m4", "m5", "m6", "m7", "m8"]
    ids = _people(conn, [_chat(953, "Hal", mine, ["t1", "t2", "t3", "t4"])])
    _scored(conn, dict(zip(mine, ["joy", "joy", "gratitude", "love", "surprise", "sadness", "anger", "neutral"])))
    _scored(conn, {"t1": "joy", "t2": "fear", "t3": "neutral", "t4": "neutral"})
    _rebuild(conn)
    hal = ids["Hal"]
    e = figures.emotions(conn, hal)
    assert (e["you"], e["them"]) == (8, 4)
    assert e["rows"][0] == {"key": "joy", "name": "Joy", "them": 0.25, "you": 0.25}  # most shown by the two of you
    assert e["neutral"] == {"them": 0.5, "you": 0.125}
    assert "neutral" not in [r["key"] for r in e["rows"]] and len(e["rows"]) == 7
    assert figures.emotions(conn, 10**9) is None
    conn.commit()
    html = " ".join(_client().get(f"/people/{hal}").text.split())
    assert "Emotions in the messages" in html
    assert "Hal: 4 messages, 50% with no clear emotion." in html and "You: 8, 12% with none." in html
    assert '<th scope="row">Joy</th><td>25%</td><td>25%</td>' in html
    assert "Show all 7: " in html and "is the most common across the two of you, in " in html
    assert 'data-status="unchecked">Model, not checked: made by a classifier model' in html  # #36


@needs_db
def test_no_emotions_no_section(conn):
    from test_messaging_share import _client
    from test_wording import _chat
    ids = _people(conn, [_chat(954, "Ivy", ["hello"], ["hi"])])
    _rebuild(conn)
    conn.commit()
    assert "Emotions in the messages" not in _client().get(f"/people/{ids['Ivy']}").text

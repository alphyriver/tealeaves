"""Politeness in English messages and values words (#94): each politeness strategy on hand-made messages, the
message score, reading a LIWC-format values dictionary (a made-up one: the Personal Values Dictionary isn't in the
repository), the rollups, and the person page. Synthetic text only.

The pure tests need nothing; the rest need DATABASE_URL (see conftest.py) and skip without it.
"""
import os
from datetime import timedelta
from pathlib import Path

import pytest

from tealeaves.analysis import wording

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
DEMO = Path(__file__).resolve().parents[1] / "e2e" / "demo_values_synthetic.dic"


@pytest.mark.parametrize("text, strategy", [
    ("thanks for the help", "gratitude"), ("I really appreciate it", "gratitude"),
    ("Nice work on the slides. Can you send them", "deference"), ("hey, are you around", "greeting"),
    ("sorry to bother you", "apologizing"), ("could you please check", "please"),
    ("Please stop. It is late", "please_start"), ("btw where did you park", "indirect_btw"),
    ("what time is it", "direct_question"), ("so are you coming or not", "direct_start"),
    ("would you mind waiting", "counterfactual_modal"), ("can you call me", "indicative_modal"),
    ("I sent the file", "first_person_start"), ("we could meet later", "first_person_plural"),
    ("it is my view that it works", "first_person"), ("did you see it", "second_person"),
    ("you forgot the keys", "second_person_start"), ("maybe we should go", "hedges"),
    ("in fact it was there", "factuality"),
])
def test_each_strategy(text, strategy):
    assert strategy in wording.strategies(text)


def test_sentence_starts_and_their_plain_forms_count_apart():
    assert "please" not in wording.strategies("Please come")
    assert {"please_start", "please"} <= wording.strategies("Please come. Bring snacks please")
    assert "first_person" not in wording.strategies("I left")
    assert {"first_person_start", "first_person"} <= wording.strategies("I think I left")
    assert "second_person" not in wording.strategies("you left")
    assert "greeting" not in wording.strategies("they said hello to me")  # only as the message opens
    assert wording.strategies("") == set() and wording.strategies(None) == set()


def test_a_message_scores_the_ratings_of_its_strategies():
    assert wording.politeness({"gratitude", "please"}) == pytest.approx(0.87 + 0.49)
    assert wording.politeness(wording.strategies("so what now")) == pytest.approx(-0.43)  # "what" isn't the opener
    assert wording.politeness(wording.strategies("what now")) == pytest.approx(-0.27)
    assert wording.politeness(set()) == 0
    assert set(wording.STRATEGIES) == set(wording.STRATEGY_NAMES)


def test_reading_a_values_dictionary(tmp_path):
    d = wording.ValuesDictionary.load(DEMO)
    counts = d.count(["family", "friends", "helping", "fun", "unknown", "funny"])
    assert counts == {"tradition": 1, "benevolence": 2, "hedonism": 1}  # "funny" isn't "fun", which has no star
    odd = tmp_path / "odd.dic"
    odd.write_text("%\n1 Self-Direction\n2 Benevolence\n3 Leisure\n%\nfree* 1 2\nown 1\nbeach 3\nbad\n")
    d = wording.ValuesDictionary.load(odd)
    assert d.count(["freedom", "own", "beach"]) == {"self_direction": 2, "benevolence": 1}
    longest = tmp_path / "longest.dic"
    longest.write_text("%\n1\tpower\n2\tsecurity\n%\nsaf*\t1\nsafe*\t2\n")
    assert wording.ValuesDictionary.load(longest).count(["safety"]) == {"security": 1}  # the longest stem wins
    assert wording.load_values(None) is None and wording.load_values("") is None


def test_a_dictionary_that_cant_be_read_says_why(tmp_path):
    with pytest.raises(wording.DictionaryError, match="can't read"):
        wording.ValuesDictionary.load(tmp_path / "missing.dic")
    bad = tmp_path / "bad.dic"
    bad.write_text("family 1\n")
    with pytest.raises(wording.DictionaryError, match="no category header"):
        wording.ValuesDictionary.load(bad)
    bad.write_text("%\n1 posemo\n%\nhappy 1\n")
    with pytest.raises(wording.DictionaryError, match="none of the dictionary's categories"):
        wording.ValuesDictionary.load(bad)


# Against a database ----------------------------------------------------------------------------------------------

def _chat(uid, name, mine, theirs):
    from test_messaging_share import T0
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage(f"{uid}-m{i}", T0 + timedelta(minutes=2 * i), "user1", "Me", body)
            for i, body in enumerate(mine)]
    msgs += [ParsedMessage(f"{uid}-t{i}", T0 + timedelta(minutes=2 * i + 1), f"user{uid}", name, body)
             for i, body in enumerate(theirs)]
    return ParsedChat(str(uid), "direct", name, 2, "api", f"user{uid}", name, msgs)


def _rebuild(conn, chats, dictionary=DEMO):
    from test_messaging_share import _import
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis.stats import rebuild_rollups
    c = cfg.Config.load(conn)
    db.ensure_me(conn, c)
    _import(conn, chats)
    c = cfg.Config(cfg._deep_merge(c.data, {"analysis": {"values_dictionary": str(dictionary) if dictionary else None}}))
    rebuild_rollups(conn, c, db.me_person_id(conn))
    return {n: p for p, n in conn.execute("SELECT id, display_name FROM persons").fetchall()}


def _value(conn, pid, metric, period="all"):
    row = conn.execute("""SELECT value FROM metric_rollups WHERE scope = 'person' AND person_id = %s
                          AND period = %s AND metric = %s""", (pid, period, metric)).fetchone()
    return row[0] if row else None


@needs_db
def test_rollups_score_english_messages_only(conn):
    ids = _rebuild(conn, [_chat(901, "Ana", ["thanks so much", "could you please check", "我们明天去吃饭"],
                                ["so what now", "ok lah can"])])
    ana = ids["Ana"]
    assert _value(conn, ana, "politeness_messages.sent") == 2  # the Chinese message isn't scored
    assert _value(conn, ana, "politeness.sent") == pytest.approx((0.87 + 0.47 + 0.49 + 0.05) / 2)  # "you" counts too
    assert _value(conn, ana, "politeness_messages.received") == 1  # the Singlish one isn't either
    assert _value(conn, ana, "politeness.received") == pytest.approx(-0.43)
    assert _value(conn, ana, "politeness_gratitude.sent") == 1
    assert _value(conn, ana, "politeness_gratitude.sent", "month") is None  # strategies are kept for all time only
    assert _value(conn, ana, "politeness.sent", "month") == pytest.approx(_value(conn, ana, "politeness.sent"))
    from tealeaves.analysis.stats import STATS_VERSION
    assert int(STATS_VERSION) >= 5  # 5 added politeness and values


@needs_db
def test_values_words_per_thousand(conn):
    ids = _rebuild(conn, [_chat(902, "Ben", ["my family and friends", "work work work today ok", "我的家人 family"],
                                ["fun trip"])])
    ben = ids["Ben"]
    assert _value(conn, ben, "values_tradition.sent") == pytest.approx(1000 * 1 / 9)  # the Chinese message isn't counted
    assert _value(conn, ben, "values_achievement.sent") == pytest.approx(1000 * 3 / 9)
    assert _value(conn, ben, "values_power.sent") == 0
    assert _value(conn, ben, "values_hedonism.received") == pytest.approx(500)


@needs_db
def test_no_dictionary_no_values(conn):
    ids = _rebuild(conn, [_chat(903, "Cy", ["family"], ["thanks"])], dictionary=None)
    assert _value(conn, ids["Cy"], "values_tradition.sent") is None
    assert _value(conn, ids["Cy"], "politeness.received") == pytest.approx(0.87)


@needs_db
def test_the_figure_and_the_person_page(conn):
    from test_messaging_share import _client
    from tealeaves.api import figures
    ids = _rebuild(conn, [_chat(904, "Dee", ["thanks", "thank you", "sorry about that", "my family"],
                                ["so what", "can you help", "fun food party"])])
    dee = ids["Dee"]
    w = figures.wording(conn, dee)
    assert w["you"]["messages"] == 4 and w["them"]["messages"] == 3
    assert w["strategies"][0]["key"] == "gratitude" and w["strategies"][0]["you"] == 0.5
    assert [v["key"] for v in w["value_rows"][:2]] == ["benevolence", "hedonism"]  # most used by the two of you, then by name
    assert figures.wording(conn, 10**9) is None
    conn.commit()
    html = _client().get(f"/people/{dee}").text
    assert "Politeness, values and topics in the words" in html
    assert "Dee: <b>" in html and "You: <b>" in html
    assert "<th scope=\"row\">Thanks</th>" in html and "Show the other 4 values" in html
    assert "haven&#39;t been checked against your labels yet" in html or "haven't been checked" in html


@needs_db
def test_the_page_says_how_to_count_values(conn):
    from test_messaging_share import _client
    ids = _rebuild(conn, [_chat(905, "Eve", ["我们明天去吃饭"], ["好的"])], dictionary=None)
    conn.commit()
    html = _client().get(f"/people/{ids['Eve']}").text
    assert "Politeness, values and topics" not in html  # nothing English and no values list: no section


@needs_db
def test_a_dictionary_that_cant_be_read_leaves_the_other_counts(conn, tmp_path):
    from test_messaging_share import _client
    from tealeaves import config as cfg
    ids = _rebuild(conn, [_chat(906, "Fay", ["thanks a lot"], ["family"])], dictionary=tmp_path / "missing.dic")
    assert _value(conn, ids["Fay"], "politeness.sent") == pytest.approx(0.87)  # everything else is still counted
    assert _value(conn, ids["Fay"], "values_tradition.received") is None
    assert "can't read the values dictionary" in cfg.get_state(conn, "values_dictionary_error")
    conn.commit()
    html = _client().get(f"/people/{ids['Fay']}").text
    assert "Values words aren't counted: can&#39;t read the values dictionary" in html
    _rebuild(conn, [], dictionary=DEMO)  # a readable one clears the reason
    assert cfg.get_state(conn, "values_dictionary_error") is None

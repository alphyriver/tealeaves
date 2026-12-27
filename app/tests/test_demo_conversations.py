"""The ten written conversations in the demo (#434): each different, and every quote, summary and follow-up the demo shows
rests on a line that is really in them."""
from __future__ import annotations

import os
import re

import pytest

from tealeaves import demo_conversations as demo

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")


def _lines(who, person=None):
    return {text for c in demo.CONVERSATIONS if person in (None, c["person"]) for w, _, text in c["lines"] if w == who}


def test_ten_conversations_and_nothing_said_twice():
    assert len(demo.CONVERSATIONS) == 10
    for key in ("summary", "brief"):
        assert len({c[key] for c in demo.CONVERSATIONS}) == 10
    loops = [loop["text"] for c in demo.CONVERSATIONS for loop in c["loops"]]
    assert len(set(loops)) == len(loops) >= 10
    assert {loop["kind"] for c in demo.CONVERSATIONS for loop in c["loops"]} == {"promise", "question", "plan"}
    lines = [text for c in demo.CONVERSATIONS for _, _, text in c["lines"]]
    assert len(set(lines)) == len(lines)
    assert len({topic for c in demo.CONVERSATIONS for topic in c["topics"]}) >= 9
    assert {c["mood"] for c in demo.CONVERSATIONS} == {"positive", "neutral", "negative", "mixed"}


def test_each_quote_is_a_line_that_person_wrote():
    for person, reading in demo.READINGS.items():
        for key in ("agreeableness", "warmth", "directness"):
            assert any(reading[key] in line for line in _lines(demo.THEM, person)), (person, key)
    for quote in demo.OWN_READING.values():
        assert quote in _lines(demo.ME)


def test_each_persons_conversations_run_newest_first_and_days_apart():
    for person in demo.READINGS:
        days = [c["days"] for c in demo.of(person)]
        assert len(days) >= 3 and days == sorted(set(days)) and days[-1] < demo.QUIET_DAYS
        assert set(demo.TOPICS[person]) >= {t for c in demo.of(person) for t in c["topics"]}
    assert len({demo.told(c, length) for c in demo.CONVERSATIONS for length in range(3)}) == 30


def test_what_the_model_writes_guesses_no_ones_gender():
    text = " ".join([c[key] for c in demo.CONVERSATIONS for key in ("summary", "brief")]
                    + [loop["text"] for c in demo.CONVERSATIONS for loop in c["loops"]] + list(demo.WITH_EVENT.values()))
    assert not re.search(r"\b(he|she|him|her|his|hers)\b", text, re.I)


def test_stand_ins_leave_no_tracked_name():
    text = " ".join(demo.stand_ins(c["summary"] + " ".join(line for _, _, line in c["lines"])) for c in demo.CONVERSATIONS)
    assert "Person_001" in text and "Person_003" in text
    assert not any(part in text for part in ("Mei Ling", "Darren", "Priya", "Tan", "Koh", "Nair"))


@pytest.fixture()
def seeded(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from tealeaves.demo import seed
    return seed()


@needs_db
def test_the_demo_shows_each_conversation_with_its_own_summary_and_messages(seeded, conn):
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    c = TestClient(app)
    rows = conn.execute(
        """SELECT p.display_name, f.payload->>'summary', s.id, s.message_count
           FROM findings f JOIN persons p ON p.id = f.person_id JOIN sessions s ON s.id = f.session_id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL ORDER BY p.display_name, s.started_at DESC""").fetchall()
    want = [(talk["person"], talk["summary"], len(talk["lines"]))
            for person in sorted(demo.READINGS) for talk in demo.of(person)]
    assert [(name, summary, count) for name, summary, _, count in rows] == want
    page = c.get(f"/conversations/{seeded['conversation']}").text
    assert "starting Monday 30 Nov 2026 at 20:12" in " ".join(page.split())
    assert "I got the keys today!!" in page and "Mei Ling collected the keys to the new flat" in page
    assert page.count('<li id="m') == len(demo.CONVERSATIONS[0]["lines"])

    # with those the demo has decided about, which are lists of their own (#289)
    follow_ups = "".join(c.get("/you/follow-ups" + show).text for show in ("", "?show=kept", "?show=snoozed", "?show=closed"))
    for talk in demo.CONVERSATIONS:
        for loop in talk["loops"]:
            shown = loop["text"].replace("'", "&#39;") in follow_ups
            assert shown == (loop.get("status") != "done"), loop["text"]
    kept = c.get("/you/follow-ups?show=kept").text
    assert "Possibly done" in kept and "Your bicycle shop was good by the way" in kept and "Written by you" in kept
    person = c.get(f"/people/{seeded['people']['Priya Nair']}").text
    assert "Send me a picture, even if it&#39;s ugly!" in person and "cooking" in person
    assert "The shelves need to be up" in c.get("/ask/1").text

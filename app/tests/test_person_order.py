"""A person's page (#286): what you talked about and what is left to do first, then the years, topics and patterns, and
the models' readings last, each heading with a tag that says how it was made."""
from __future__ import annotations

import re

import pytest

from test_overview import _ana, _client, _flat, _loop
from test_run_pins import needs_db, seeded  # noqa: F401 - the demo seed, as a fixture

ORDER = ["left-off", "follow-ups", "recent", "together", "topics", "patterns", "readings"]


def _ids(html):
    return re.findall(r'<section class="wide" id="([\w-]+)">', html)


def _part(html, sid):
    return html.split(f'<section class="wide" id="{sid}">')[1].split("</section>")[0]


@pytest.fixture
def ana(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.commit()
    return _ana(conn)


@needs_db
def test_conversations_and_follow_ups_come_first_and_the_models_readings_last(seeded):  # noqa: F811
    from fastapi.testclient import TestClient
    from tealeaves import db
    from tealeaves.api.app import app
    with db.connect() as conn:
        mei = conn.execute("SELECT id FROM persons WHERE display_name = 'Mei Ling Tan'").fetchone()[0]
    page = TestClient(app).get(f"/people/{mei}").text
    assert _ids(page) == ORDER
    follow = _part(page, "follow-ups")
    assert follow.index("Your next step</h3>") < follow.index("What you&#39;re waiting on</h3>")
    patterns, readings = _part(page, "patterns"), _part(page, "readings")
    for title in ("When you talk", "Give and take", "Politeness, in English messages", "Values words", "What the words are about"):
        assert f"<h3>{title}</h3>" in patterns  # nothing was dropped on the way (#286)
    for title in ("Closeness", "Five traits", "How they come across", "Emotions in the messages"):
        assert f"<h3>{title}</h3>" in readings
    assert "Tie strength from your messages" in readings and "What seems to matter to them" in readings
    # every heading that shows a figure or a reading wears one tag, and the rest of how it was made is folded under it
    tags = re.findall(r'<div class="titled"><h[234]>([^<]+)</h[234]><span class="tagline"><span class="tag \w+">([^<]+)</span>', page)
    made = re.findall(r'How this was made<span class="visually-hidden">: ([^<]+)</span>', page)
    assert dict(tags)["The years together"] == dict(tags)["Give and take"] == dict(tags)["Values words"] == "Counted"
    assert dict(tags)["Where you left off"] == dict(tags)["Emotions in the messages"] == "Model, not checked"
    assert dict(tags)["Five traits"] == dict(tags)["Politeness, in English messages"] == "Models disagreed on sampled examples"
    assert re.search(r'Five traits</h3>.*?<span class="basis">over \d+ people, last checked on \d+ \w+ \d{4}</span>', readings, re.S)
    assert len(tags) == 15 and len(made) == len(set(made)) == 15  # the tie strength's tag stands in its own line
    assert re.search(r'Interests and values</h4><span class="tagline"><span class="tag \w+">Model, not checked</span>', readings)
    assert "not on Mei Ling Tan alone" in page
    # the long ones fold, each with a line that says what is in it (#225)
    folds = dict(re.findall(r'data-fold="(\w+)"><summary>([^<]+)</summary>', readings))
    assert re.fullmatch(r"Show all 5: from [A-Z][a-z ]+ \([\d.]+ of 5\) to [A-Z][a-z ]+ \([\d.]+ of 5\)", folds["five"])
    assert re.fullmatch(r"Show all \d+: from [A-Z][a-z ]+ \(\d of 5\) to [A-Z][a-z ]+ \(\d of 5\)", folds["across"])
    assert re.fullmatch(r"Show all \d+: [a-z]+ is the most common across the two of you, in \d+% of Mei Ling Tan's messages and \d+% of yours", folds["emotions"])


def test_a_folded_section_says_its_highest_and_lowest():
    from tealeaves.api.pages.people import _span
    assert _span([("Warm", 5), ("Direct", 2), ("Formal", 3)]) == "from Warm (5 of 5) to Direct (2 of 5)"
    assert _span([("Openness", 3.5), ("Extraversion", 3.5)]) == "each 3.5 of 5"
    assert _span([("Openness", 4)]) == "4 of 5" and _span([]) == ""


@needs_db
def test_where_you_left_off_is_the_newest_conversation_summarised_or_not(conn, ana):
    c = _client()
    first = _part(c.get(f"/people/{ana}").text, "left-off")
    newest, summary = conn.execute(
        """SELECT s.id, f.payload->>'summary' FROM sessions s JOIN chats ch ON ch.id = s.chat_id
           JOIN findings f ON f.session_id = s.id AND f.kind = 'summary'
           WHERE ch.counterpart_person_id = %s ORDER BY s.started_at DESC LIMIT 1""", (ana,)).fetchone()
    assert summary in _flat(first) and f'href="/conversations/{newest}"' in first
    page = c.get(f"/people/{ana}").text
    assert 'id="recent"' not in page or f'href="/conversations/{newest}"' not in _part(page, "recent")  # said once
    conn.execute("DELETE FROM findings WHERE kind = 'summary' AND session_id = %s", (newest,))
    conn.commit()
    first = _part(c.get(f"/people/{ana}").text, "left-off")
    assert "Not summarised yet." in first and f'href="/conversations/{newest}"' in first
    conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (ana,))
    conn.commit()
    first = _part(c.get(f"/people/{ana}").text, "left-off")
    assert "Not summarised." in first and "yet" not in first  # none will come while they aren't tracked
    assert "class=\"tag" not in first and "How this was made" not in first  # nothing was read by a model
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (ana,))
    conn.commit()
    assert "left-off" not in _ids(c.get(f"/people/{ana}").text)


@needs_db
def test_a_phone_can_jump_to_what_the_page_has(conn, ana):
    def jumps(pid):
        nav = re.search(r'<nav class="jump".*?</nav>', _client().get(f"/people/{pid}").text, re.S)
        return re.findall(r'href="#([\w-]+)">([^<]+)</a>', nav[0]) if nav else []
    page = _client().get(f"/people/{ana}").text
    assert [name for _id, name in jumps(ana)] == ["Conversations", "Follow-ups", "Timeline"]
    assert all(f'id="{i}"' in page for i, _name in jumps(ana))
    conn.execute("DELETE FROM findings WHERE kind = 'open_loop'")
    conn.commit()
    assert [name for _id, name in jumps(ana)] == ["Conversations", "Timeline"]
    alone = conn.execute("INSERT INTO persons (display_name) VALUES ('Nobody Yet') RETURNING id").fetchone()[0]
    conn.commit()
    assert jumps(alone) == []


@needs_db
def test_follow_ups_say_whose_step_is_next_and_fold_after_six(conn, ana):
    conn.execute("DELETE FROM findings WHERE kind = 'open_loop'")
    for _ in range(8):
        _loop(conn, ana)
    part = _part(_client().get(f"/people/{ana}").text, "follow-ups")
    flat = _flat(part)
    assert "Suggestions, newest conversation first" in flat
    assert "Show 2 more under Your next step" in flat and "The newest" not in flat
    assert "What you're waiting on Nothing for Ana to follow up was found." in flat
    assert part.count("<li") == 8 and 'class="theirs"' not in part


@needs_db
def test_a_chat_that_is_kept_out_is_not_where_you_left_off(conn, ana):
    c = _client()
    assert "left-off" in _ids(c.get(f"/people/{ana}").text)
    conn.execute("UPDATE chats SET excluded = true WHERE counterpart_person_id = %s", (ana,))
    conn.commit()
    assert not {"left-off", "recent", "follow-ups"} & set(_ids(c.get(f"/people/{ana}").text))


@needs_db
def test_a_plan_neither_has_settled_is_marked_as_possible(conn, ana):
    conn.execute("DELETE FROM findings WHERE kind = 'open_loop'")
    _loop(conn, ana)
    c = _client()
    assert "possible plan" not in _part(c.get(f"/people/{ana}").text, "follow-ups")
    conn.execute("""UPDATE findings SET payload = payload || '{"kind": "plan"}' WHERE kind = 'open_loop'""")
    conn.commit()
    assert "A possible plan" in _part(c.get(f"/people/{ana}").text, "follow-ups")


@needs_db
def test_only_the_model_that_rated_is_credited_with_the_five_traits(conn, ana, monkeypatch):
    from tealeaves.api import figures
    made = {"models": ["local-reader"], "prompts": ["v1"], "runs": [], "count": 1, "latest": None, "unrecorded": 0}
    from tealeaves import runs
    real = runs.person_provenance
    monkeypatch.setattr(runs, "person_provenance", lambda *a: {**real(*a), "label": made})

    def shown(local):
        monkeypatch.setattr(figures, "model_readings", lambda *a: {
            "five": [{"key": "openness", "name": "Openness", "local": local, "reviewer": 4, "quote": None}],
            "closeness": {"local": None, "confidence": None, "reviewer": None}, "reviewer": True,
            "reviewer_model": "reviewer-test", "reviewer_at": None})
        readings = _part(_client().get(f"/people/{ana}").text, "readings")
        return readings.split('<div class="five">')[1].split('id="across"')[0].split('id="emotions"')[0]

    assert "Made by local-reader" in shown(3)
    assert "Made by local-reader" not in shown(None)


@needs_db
def test_a_conversation_with_no_text_never_waits_for_a_summary(conn, ana):
    sid = conn.execute("""SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id
                          WHERE ch.counterpart_person_id = %s ORDER BY s.started_at DESC LIMIT 1""", (ana,)).fetchone()[0]
    conn.execute("DELETE FROM findings WHERE kind = 'summary' AND session_id = %s", (sid,))
    conn.commit()
    c = _client()
    assert "Not summarised yet." in _part(c.get(f"/people/{ana}").text, "left-off")
    conn.execute("""UPDATE messages m SET body = NULL FROM sessions s WHERE s.id = %s AND m.chat_id = s.chat_id
                    AND m.sent_at BETWEEN s.started_at AND s.ended_at""", (sid,))   # stickers and photos only
    conn.execute("""UPDATE messages SET body = 'phone_call', media_type = 'service' WHERE id = (SELECT min(m.id) FROM messages m
                    JOIN sessions s ON s.id = %s AND m.chat_id = s.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at)""",
                 (sid,))   # and a call, whose text is Telegram's own
    conn.commit()
    first = _part(c.get(f"/people/{ana}").text, "left-off")
    assert "Not summarised." in first and "yet" not in first


@needs_db
def test_every_day_is_in_your_time_zone(conn, ana, monkeypatch):
    """A conversation late in the evening in UTC is on the next day in Singapore, whatever the database's own zone is."""
    _loop(conn, ana)
    conn.execute("""UPDATE sessions s SET started_at = date_trunc('day', s.started_at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
                    + interval '23 hours' FROM chats ch WHERE ch.id = s.chat_id AND ch.counterpart_person_id = %s""", (ana,))
    conn.commit()
    day = conn.execute("""SELECT to_char(max(s.started_at) AT TIME ZONE 'Asia/Singapore', 'FMDD Mon YYYY') FROM sessions s
                          JOIN chats ch ON ch.id = s.chat_id WHERE ch.counterpart_person_id = %s""", (ana,)).fetchone()[0]
    before = conn.execute("""SELECT to_char(max(s.started_at) AT TIME ZONE 'UTC', 'FMDD Mon YYYY') FROM sessions s
                             JOIN chats ch ON ch.id = s.chat_id WHERE ch.counterpart_person_id = %s""", (ana,)).fetchone()[0]
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Asia/Singapore")
    page = _client().get(f"/people/{ana}").text
    first = _part(page, "left-off")
    assert day in first and before not in first
    assert day in _part(page, "follow-ups") and before not in _part(page, "follow-ups")


def test_a_section_is_agreed_on_only_when_every_reading_in_it_was_compared(monkeypatch):
    from tealeaves import check_status
    agreed = {"status": "agree", "figure": {"checks": []}}
    never = {k: {"status": "unchecked"} for k in ("interests", "values")}   # no second model reads these two
    every = {k: agreed for k in check_status.STYLE} | never   # so they have a tag of their own
    for statuses, tag in (({**every, "warmth": {"status": "unchecked"}}, "Model, not checked"),
                          (every, "Models agreed on sampled examples")):
        monkeypatch.setattr(check_status, "latest", lambda conn, tz=None, s=statuses: s)
        lines = check_status.person_lines(None)
        assert lines["traits"]["tag"][0] == tag and "interests" not in lines["traits"]["text"]
        assert lines["leanings"]["tag"][0] == "Model, not checked"

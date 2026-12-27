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
    tags = re.findall(r'<div class="titled"><h[23]>([^<]+)</h[23]><span class="tagline"><span class="tag \w+">([^<]+)</span>', page)
    made = re.findall(r'How this was made<span class="visually-hidden">: ([^<]+)</span>', page)
    assert dict(tags)["The years together"] == dict(tags)["Give and take"] == dict(tags)["Values words"] == "Counted"
    assert dict(tags)["Where you left off"] == dict(tags)["Emotions in the messages"] == "Model, not checked"
    assert dict(tags)["Five traits"] == dict(tags)["Politeness, in English messages"] == "Models disagreed on sampled examples"
    assert re.search(r'Five traits</h3>.*?<span class="basis">over \d+ people, last checked on \d+ \w+ \d{4}</span>', readings, re.S)
    assert len(tags) == 14 and len(made) == len(set(made)) == 14  # the tie strength's tag stands in its own line
    assert "not on Mei Ling Tan alone" in page
    # the long ones fold, each with a line that says what is in it (#225)
    folds = dict(re.findall(r'data-fold="(\w+)"><summary>([^<]+)</summary>', readings))
    assert re.fullmatch(r"Show all 5: from [A-Z][a-z ]+ \([\d.]+ of 5\) to [A-Z][a-z ]+ \([\d.]+ of 5\)", folds["five"])
    assert re.fullmatch(r"Show all \d+: from [A-Z][a-z ]+ \(\d of 5\) to [A-Z][a-z ]+ \(\d of 5\)", folds["across"])
    assert re.fullmatch(r"Show all \d+: [a-z]+ is the most common, in \d+% of Mei Ling Tan's messages and \d+% of yours", folds["emotions"])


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
    assert "class=\"tag" not in first and "How this was made" not in first  # nothing was read by a model
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (ana,))
    conn.commit()
    assert "left-off" not in _ids(c.get(f"/people/{ana}").text)


@needs_db
@pytest.mark.parametrize("out", ["excluded = true", "skipped_reason = 'size'", "deleted_at = now()"])
def test_a_chat_kept_out_or_skipped_isnt_where_you_left_off_nor_recent(conn, ana, out):
    """The person isn't kept out, only one of their two chats, and it has the newest conversations."""
    (allowed,) = conn.execute("""SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id
                                 WHERE ch.counterpart_person_id = %s ORDER BY s.started_at DESC LIMIT 1""", (ana,)).fetchone()
    (other,) = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                               VALUES ('telegram', '556', 'direct', %s) RETURNING id""", (ana,)).fetchone()
    newer = [conn.execute(f"""INSERT INTO sessions (chat_id, started_at, ended_at, message_count, first_message_id,
                                                    last_message_id, gap_hours, content_hash)
                              SELECT %s, now() - make_interval(hours => %s), now(), message_count, {first},
                                     last_message_id, 3, '' FROM sessions WHERE id = %s RETURNING id""",
                          (other, hours, allowed)).fetchone()[0]
             for hours, first in ((1, "first_message_id"), (2, "last_message_id"))]
    for sid in newer:
        conn.execute("""INSERT INTO findings (kind, job_key, chat_id, session_id, route, model, prompt_version, payload)
                        VALUES ('summary', %s, %s, %s, 'local', 'local-reader', 'v1', '{"summary": "From the other chat."}')""",
                     (f"other|{sid}", other, sid))
    conn.commit()
    page = _client().get(f"/people/{ana}").text
    assert f'href="/conversations/{newer[0]}"' in _part(page, "left-off")
    assert f'href="/conversations/{newer[1]}"' in _part(page, "recent")
    conn.execute(f"UPDATE chats SET {out} WHERE id = %s", (other,))
    conn.commit()
    page = _client().get(f"/people/{ana}").text
    assert f'href="/conversations/{allowed}"' in _part(page, "left-off")
    assert "From the other chat." not in page and not any(f'href="/conversations/{sid}"' in page for sid in newer)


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
def test_a_follow_up_whose_conversation_is_gone_says_so_on_a_line_of_its_own(conn, ana):
    conn.execute("UPDATE findings SET session_id = NULL WHERE kind = 'open_loop'")
    conn.commit()
    part = _part(_client().get(f"/people/{ana}").text, "follow-ups")
    assert re.search(r'display:block">Possible follow-up</span>\s*<span class="muted">The conversation is no longer available.</span>', part)

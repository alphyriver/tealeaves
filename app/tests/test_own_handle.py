"""Your own account id, once known, claims back what an earlier import gave to someone else
(tealeaves.people_merge.claim_own_handle, called by every import that knows your id).

The case: an export without the owner's id is imported before me.telegram_user_id is set, so your own messages
land on a new person with your id. A later import that knows the id makes that person you: their messages become
yours, and the conversations they sit in are summarised again. Needs DATABASE_URL (see conftest.py).
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


def _import(conn, chats, me_id):
    from tealeaves import config as cfg
    from tealeaves.importers.common import finish_import, start_import, write_chats
    iid = start_import(conn, "telegram", "api", None, None)
    stats = write_chats(conn, "telegram", "api", chats, me_id, iid, cfg.Config.load(conn))
    finish_import(conn, iid, stats, "done")
    conn.commit()
    return stats


def _direct(first=1, n=4, offset=0):
    """A chat with Ana (user555); every other message is yours (user1)."""
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage(str(first + i), T0 + timedelta(minutes=offset + i),
                          "user1" if i % 2 else "user555", "Alph" if i % 2 else "Ana", f"line {first + i}")
            for i in range(n)]
    return ParsedChat("555", "direct", "Ana", 2, "api", "user555", "Ana", msgs)


def _group():
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage("1", T0, "user555", "Ana", "hello"),
            ParsedMessage("2", T0 + timedelta(minutes=1), "user1", "Alph", "hi all")]
    return ParsedChat("900", "group", "Book club", 3, "api", messages=msgs)


def _me(conn):
    from tealeaves import db
    return db.me_person_id(conn)


def _seed_before_id_known(conn):
    """Import without your id, so user1 becomes a person of its own, then give that person a summary."""
    _import(conn, [_direct(), _group()], None)
    other = conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user1'").fetchone()[0]
    assert other != _me(conn)
    direct = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '555'").fetchone()[0]
    from tealeaves.analysis.sessions import build_sessions
    build_sessions(conn, direct, 3)
    sid = conn.execute("SELECT id FROM sessions WHERE chat_id = %s", (direct,)).fetchone()[0]
    conn.execute(
        """INSERT INTO findings (kind, job_key, chat_id, session_id, route, model, prompt_version, payload)
           VALUES ('summary', 's', %s, %s, 'local', 'm', 'v1', '{}')""", (direct, sid))
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', 'Moved house')",
                 (T0, other))
    conn.commit()
    return other, direct, sid


def test_your_messages_from_before_your_id_was_known_become_yours(conn):
    other, direct, sid = _seed_before_id_known(conn)
    me = _me(conn)
    assert conn.execute("SELECT count(*) FROM messages WHERE is_me").fetchone()[0] == 0

    _import(conn, [_direct(first=5, offset=10)], "user1")

    assert conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user1'").fetchone()[0] == me
    assert conn.execute("SELECT count(*) FROM persons WHERE id = %s", (other,)).fetchone()[0] == 0
    # 2 of the first 4 direct messages, 1 in the group, and 2 of the 4 new ones.
    assert conn.execute("SELECT count(*) FROM messages WHERE is_me AND sender_person_id = %s", (me,)).fetchone()[0] == 5
    assert conn.execute("SELECT count(*) FROM messages WHERE sender_person_id = %s AND NOT is_me", (me,)).fetchone()[0] == 0
    members = {r[0] for r in conn.execute("SELECT person_id FROM chat_members")}
    assert other not in members and me in members
    # The conversation was summarised with you as someone else: its summary goes, and it is queued again.
    assert conn.execute("SELECT count(*) FROM findings WHERE session_id = %s", (sid,)).fetchone()[0] == 0
    queued = conn.execute("SELECT scope FROM jobs WHERE type = 'post_import' AND scope->>'reason' = 'own_handle'").fetchone()
    assert queued and direct in queued[0]["chat_ids"]
    # Their life event was yours: it has no person now.
    assert conn.execute("SELECT person_id FROM annotations WHERE text = 'Moved house'").fetchone()[0] is None


def test_the_name_they_went_by_becomes_your_nickname_but_a_placeholder_does_not(conn):
    from tealeaves import people_merge
    _seed_before_id_known(conn)
    me = _me(conn)
    people_merge.claim_own_handle(conn, "telegram", "user1", me)
    assert "Alph" in conn.execute("SELECT nicknames FROM persons WHERE id = %s", (me,)).fetchone()[0]

    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Unknown 42') RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user42')", (pid,))
    people_merge.claim_own_handle(conn, "telegram", "user42", me)
    assert "Unknown 42" not in conn.execute("SELECT nicknames FROM persons WHERE id = %s", (me,)).fetchone()[0]


def test_follow_ups_you_saved_with_them_are_kept_and_shown(conn):
    from fastapi.testclient import TestClient
    from tealeaves import follow_ups, people_merge
    from tealeaves.api.app import app
    other, _direct_chat, sid = _seed_before_id_known(conn)
    finding = conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version, payload)
           VALUES ('open_loop', 'k', %s, %s, 'local', 'm', 'v1', '{"text": "Book a table", "owner": "me"}') RETURNING id""",
        (other, sid)).fetchone()[0]
    fid = follow_ups.save(conn, finding, "kept", T0.date())["id"]
    conn.commit()
    me = _me(conn)
    people_merge.claim_own_handle(conn, "telegram", "user1", me)
    conn.commit()
    assert conn.execute("SELECT id, person_id, state FROM follow_ups").fetchall() == [(fid, me, "kept")]
    page = TestClient(app).get("/you/follow-ups?show=kept")
    assert page.status_code == 200 and "Book a table" in page.text


def test_a_session_started_by_them_is_now_started_by_you(conn):
    from tealeaves import people_merge
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage("1", T0, "user1", "Alph", "you first"),
            ParsedMessage("2", T0 + timedelta(minutes=1), "user555", "Ana", "then Ana")]
    _import(conn, [ParsedChat("555", "direct", "Ana", 2, "api", "user555", "Ana", msgs)], None)
    chat = conn.execute("SELECT id FROM chats").fetchone()[0]
    build_sessions(conn, chat, 3)
    me = _me(conn)
    people_merge.claim_own_handle(conn, "telegram", "user1", me)
    assert conn.execute("SELECT initiator_person_id, initiator_is_me FROM sessions").fetchone() == (me, True)


def test_nothing_to_claim(conn):
    from tealeaves import people_merge
    _import(conn, [_direct()], "user1")  # your id known from the start
    me = _me(conn)
    before = conn.execute("SELECT count(*) FROM persons").fetchone()[0]
    assert people_merge.claim_own_handle(conn, "telegram", "user1", me) is None    # already yours
    assert people_merge.claim_own_handle(conn, "telegram", "user999", me) is None  # never seen
    assert conn.execute("SELECT count(*) FROM persons").fetchone()[0] == before
    assert conn.execute("SELECT count(*) FROM jobs WHERE scope->>'reason' = 'own_handle'").fetchone()[0] == 0


def test_a_forgotten_persons_handle_is_left_alone(conn):
    from tealeaves import people_merge
    other, _, _ = _seed_before_id_known(conn)
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (other,))
    assert people_merge.claim_own_handle(conn, "telegram", "user1", _me(conn)) is None
    assert conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user1'").fetchone()[0] == other


def test_a_second_import_claims_nothing_more(conn):
    _seed_before_id_known(conn)
    _import(conn, [_direct(first=5, offset=10)], "user1")
    persons = conn.execute("SELECT count(*) FROM persons").fetchone()[0]
    _import(conn, [_direct(first=9, offset=20)], "user1")
    assert conn.execute("SELECT count(*) FROM persons").fetchone()[0] == persons
    assert conn.execute("SELECT count(*) FROM jobs WHERE scope->>'reason' = 'own_handle'").fetchone()[0] == 1

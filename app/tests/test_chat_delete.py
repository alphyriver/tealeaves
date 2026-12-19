"""Deleting a chat (tealeaves.chats) against a real Postgres.

Seeds the case the feature is for: the same contact imported twice, once from an uploaded HTML export
(sender id "name:<display name>", so a person of its own) and once from the Telegram pull (a numeric
user id). Deleting the uploaded copy must take its duplicate person with it, leave the pulled copy alone
and, with keep_out, keep the chat out of later imports.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


def _chat(chat_id, title, sender_id, counterpart_id, n=4):
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = []
    for i in range(n):
        mine = i % 2 == 1
        msgs.append(ParsedMessage(platform_message_id=str(i + 1), sent_at=T0 + timedelta(minutes=i),
                                  sender_platform_id="user1" if mine else sender_id,
                                  sender_name="Me" if mine else title, body=f"message {i}"))
    return ParsedChat(platform_chat_id=chat_id, kind="direct", title=title, member_count=2,
                      member_count_source="api", counterpart_platform_id=counterpart_id,
                      counterpart_name=title, messages=msgs)


def _import(conn, source, chats, file_hash=None):
    from tealeaves import config as cfg
    from tealeaves.importers.common import finish_import, start_import, write_chats
    c = cfg.Config.load(conn)
    iid = start_import(conn, "telegram", source, None, file_hash)
    stats = write_chats(conn, "telegram", source, chats, "user1", iid, c)
    finish_import(conn, iid, stats, "done", None)
    conn.commit()
    return iid, stats


def _seed(conn):
    """The same contact twice: uploaded HTML copy (chat 1) and pulled copy (chat 2)."""
    html_iid, _ = _import(conn, "desktop_html", [_chat("h-abc", "Ana", "name:Ana", "name:Ana")], "hash-1")
    _import(conn, "api", [_chat("555", "Ana", "user555", "user555")])
    html_chat = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = 'h-abc'").fetchone()
    api_chat = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = '555'").fetchone()
    assert html_chat[1] != api_chat[1], "the HTML copy should have made a person of its own"
    # Analysis hanging off the HTML copy: a session with a summary and an embedding, a message embedding,
    # a waiting summary job, and a rollup.
    sid = conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash)
           SELECT %s, min(sent_at), max(sent_at), min(id), max(id), count(*), 0, 'x' FROM messages WHERE chat_id = %s
           RETURNING id""", (html_chat[0], html_chat[0])).fetchone()[0]
    conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version, payload)
           VALUES ('summary', 'k', %s, %s, %s, 'local', 'm', 'v1', '{}')""", (html_chat[1], html_chat[0], sid))
    vec = "[" + ",".join(["0.1"] * 1024) + "]"
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'e', %s)", (sid, vec))
    mid = conn.execute("SELECT min(id) FROM messages WHERE chat_id = %s", (html_chat[0],)).fetchone()[0]
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', %s, 'e', %s)", (mid, vec))
    from tealeaves import jobs
    jobs.enqueue(conn, "session_summary", {"chat_id": html_chat[0]}, priority=40)
    jobs.enqueue(conn, "session_summary", {"chat_id": api_chat[0]}, priority=40)
    conn.execute(
        """INSERT INTO metric_rollups (person_id, chat_id, scope, period, period_start, metric, value)
           VALUES (%s, %s, 'person', 'day', '2026-12-01', 'messages', 2)""", (html_chat[1], html_chat[0]))
    conn.commit()
    return {"html_chat": html_chat[0], "html_person": html_chat[1], "api_chat": api_chat[0],
            "api_person": api_chat[1], "html_import": html_iid, "message_id": mid, "session_id": sid}


def count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def test_preview_lists_what_goes(conn):
    from tealeaves import chats
    s = _seed(conn)
    p = chats.preview(conn, s["html_chat"])
    assert (p["messages"], p["sessions"], p["findings"]) == (4, 1, 1)
    assert p["people"] == ["Ana"]          # the HTML duplicate; "Me" and the pulled Ana stay
    assert p["sources"] == "uploaded exports"
    assert chats.preview(conn, 999) is None


def test_delete_keep_out_removes_the_copy_and_its_duplicate_person(conn):
    from tealeaves import chats
    s = _seed(conn)
    res = chats.delete(conn, s["html_chat"], keep_out=True)
    conn.commit()
    assert res == {"messages": 4, "people": [s["html_person"]], "kept_out": True}

    hc = s["html_chat"]
    assert count(conn, "SELECT count(*) FROM messages WHERE chat_id = %s", hc) == 0
    assert count(conn, "SELECT count(*) FROM sessions WHERE chat_id = %s", hc) == 0
    assert count(conn, "SELECT count(*) FROM findings WHERE chat_id = %s", hc) == 0
    assert count(conn, "SELECT count(*) FROM metric_rollups WHERE chat_id = %s", hc) == 0
    assert count(conn, "SELECT count(*) FROM chat_members WHERE chat_id = %s", hc) == 0
    assert count(conn, "SELECT count(*) FROM embeddings") == 0
    assert count(conn, "SELECT count(*) FROM persons WHERE id = %s", s["html_person"]) == 0
    assert count(conn, "SELECT count(*) FROM handles WHERE platform_user_id = 'name:Ana'") == 0
    # The stub stays, excluded and nameless, so importers skip it.
    excluded, reason, counterpart, title, members, deleted_at = conn.execute(
        "SELECT excluded, skipped_reason, counterpart_person_id, title, member_count, deleted_at FROM chats WHERE id = %s",
        (hc,)).fetchone()
    assert (excluded, reason, counterpart, title, members) == (True, "deleted", None, None, None)
    assert deleted_at is not None
    # The waiting summary for the deleted chat is gone; the pulled chat's is not.
    assert count(conn, "SELECT count(*) FROM jobs WHERE type = 'session_summary' AND scope->>'chat_id' = %s",
                 str(hc)) == 0
    assert count(conn, "SELECT count(*) FROM jobs WHERE type = 'session_summary' AND scope->>'chat_id' = %s",
                 str(s["api_chat"])) == 1
    assert count(conn, "SELECT count(*) FROM jobs WHERE type = 'rollups' AND status = 'pending'") == 1
    # The import has nothing left, so the same file can be uploaded again.
    assert conn.execute("SELECT status FROM imports WHERE id = %s", (s["html_import"],)).fetchone()[0] == "emptied"

    # The pulled copy, its person and you are untouched.
    assert count(conn, "SELECT count(*) FROM messages WHERE chat_id = %s", s["api_chat"]) == 4
    assert count(conn, "SELECT count(*) FROM persons WHERE id = %s", s["api_person"]) == 1
    from tealeaves import db
    assert count(conn, "SELECT count(*) FROM persons WHERE id = %s", db.me_person_id(conn)) == 1


def test_kept_out_chat_is_skipped_by_a_later_import(conn):
    from tealeaves import chats
    s = _seed(conn)
    chats.delete(conn, s["html_chat"], keep_out=True)
    conn.commit()
    _, stats = _import(conn, "desktop_html", [_chat("h-abc", "Ana", "name:Ana", "name:Ana")], "hash-1")
    assert stats.chats_skipped == 1 and stats.messages_new == 0
    assert count(conn, "SELECT count(*) FROM messages WHERE chat_id = %s", s["html_chat"]) == 0
    # The import doesn't write the name back onto the stub.
    assert conn.execute("SELECT title FROM chats WHERE id = %s", (s["html_chat"],)).fetchone()[0] is None


def test_include_again_lets_the_chat_back(conn):
    from tealeaves import chats
    s = _seed(conn)
    chats.delete(conn, s["html_chat"], keep_out=True)
    conn.execute("UPDATE chats SET deleted_at = NULL, excluded = false, skipped_reason = NULL WHERE id = %s",
                 (s["html_chat"],))  # what POST /chats/{id}/include-again does
    conn.commit()
    _, stats = _import(conn, "desktop_html", [_chat("h-abc", "Ana", "name:Ana", "name:Ana")], "hash-1")
    assert stats.messages_new == 4
    assert conn.execute("SELECT title FROM chats WHERE id = %s", (s["html_chat"],)).fetchone()[0] == "Ana"


def test_deleted_api_chat_loses_its_title_in_the_telegram_list(conn):
    from tealeaves import chats
    from tealeaves.telegram_account import record_dialog
    s = _seed(conn)
    record_dialog(conn, "555", "direct", "Ana", None, None)
    conn.execute("UPDATE telegram_dialogs SET include = true WHERE platform_chat_id = '555'")
    chats.delete(conn, s["api_chat"], keep_out=True)
    assert conn.execute("SELECT title, include FROM telegram_dialogs WHERE platform_chat_id = '555'").fetchone() \
        == (None, True)
    record_dialog(conn, "555", "direct", "Ana", None, None)  # the next pull or refresh lists it again
    assert conn.execute("SELECT title FROM telegram_dialogs WHERE platform_chat_id = '555'").fetchone()[0] is None


def test_delete_without_keep_out_lets_a_later_import_bring_it_back(conn):
    from tealeaves import chats
    s = _seed(conn)
    res = chats.delete(conn, s["html_chat"], keep_out=False)
    conn.commit()
    assert res["kept_out"] is False
    assert count(conn, "SELECT count(*) FROM chats WHERE id = %s", s["html_chat"]) == 0
    assert count(conn, "SELECT count(*) FROM embeddings") == 0
    _, stats = _import(conn, "desktop_html", [_chat("h-abc", "Ana", "name:Ana", "name:Ana")], "hash-1")
    assert stats.messages_new == 4


def test_person_in_another_chat_is_kept(conn):
    """Deleting a group keeps a member who also has a direct chat."""
    from tealeaves import chats
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    _import(conn, "api", [_chat("555", "Ana", "user555", "user555")])
    group = ParsedChat(platform_chat_id="900", kind="group", title="Book club", member_count=3,
                       member_count_source="api", messages=[
                           ParsedMessage("1", T0, "user555", "Ana", "hi"),
                           ParsedMessage("2", T0 + timedelta(minutes=1), "user777", "Ben", "hello")])
    _import(conn, "api", [group])
    gid = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '900'").fetchone()[0]
    assert chats.preview(conn, gid)["people"] == ["Ben"]
    chats.delete(conn, gid, keep_out=False)
    conn.commit()
    assert count(conn, "SELECT count(*) FROM persons WHERE display_name = 'Ana'") == 1
    assert count(conn, "SELECT count(*) FROM persons WHERE display_name = 'Ben'") == 0


def test_delete_missing_chat_raises(conn):
    from tealeaves import chats
    with pytest.raises(LookupError):
        chats.delete(conn, 12345)

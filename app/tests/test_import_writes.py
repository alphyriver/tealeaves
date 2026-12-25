"""An import that meets the same chats again writes only what changed (#161): the chat, its members and your own
person row keep their row versions when nothing about them is new, and still change when something is.
Needs DATABASE_URL (see conftest.py).
"""
import os
from datetime import timedelta

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")


def _versions(conn):
    return {
        "chats": conn.execute("SELECT array_agg(xmin::text ORDER BY id) FROM chats").fetchone()[0],
        "members": conn.execute("SELECT array_agg(xmin::text ORDER BY chat_id, person_id) FROM chat_members").fetchone()[0],
        "persons": conn.execute("SELECT array_agg(xmin::text ORDER BY id) FROM persons").fetchone()[0],
    }


def test_the_same_import_again_rewrites_no_chat_member_or_person_row(conn):
    from test_people_page import _direct, _group, _import
    chats = [_direct("10", "Ann Example", 4), _group("20", "Book club", [("u21", "Ben Sample"), ("u22", "Cy Test")], 6)]
    _import(conn, chats)
    before = _versions(conn)
    _import(conn, chats)
    assert _versions(conn) == before


def test_a_new_title_a_later_message_or_a_new_count_is_still_written(conn):
    from test_people_page import _group, _import
    chat = _group("20", "Book club", [("u21", "Ben Sample")], 4)
    _import(conn, [chat])
    first_at = conn.execute("SELECT member_count_at FROM chats").fetchone()[0]
    chat.title = "Book club 2"
    _import(conn, [chat])
    assert conn.execute("SELECT title, member_count_at FROM chats").fetchone() == ("Book club 2", first_at)
    chat.member_count += 3
    _import(conn, [chat])
    count, at = conn.execute("SELECT member_count, member_count_at FROM chats").fetchone()
    assert count == chat.member_count and at > first_at  # when the count was last seen to change
    last = conn.execute("SELECT max(last_seen) FROM chat_members").fetchone()[0]
    later = chat.messages[-1]
    later.platform_message_id = "later"
    later.sent_at = later.sent_at + timedelta(days=3)
    _import(conn, [chat])
    assert conn.execute("SELECT max(last_seen) FROM chat_members").fetchone()[0] == last + timedelta(days=3)


def test_your_own_row_changes_only_when_your_name_does(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"me": {"display_name": "Me"}}))
    pid = db.ensure_me(conn, c)
    v = conn.execute("SELECT xmin::text FROM persons WHERE id = %s", (pid,)).fetchone()[0]
    conn.commit()
    db.ensure_me(conn, c)
    conn.commit()
    assert conn.execute("SELECT xmin::text FROM persons WHERE id = %s", (pid,)).fetchone()[0] == v
    db.ensure_me(conn, cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"me": {"display_name": "Owner"}})))
    assert conn.execute("SELECT display_name, tracked FROM persons WHERE id = %s", (pid,)).fetchone() == ("Owner", True)

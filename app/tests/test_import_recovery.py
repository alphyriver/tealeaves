"""An import the importer never finished (container restart, OOM kill) is closed at startup and its
chats are queued for analysis. Needs DATABASE_URL (see conftest.py); skipped without it."""
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


def _pull_pages(conn, iid, chats):
    """What a pull writes before it is killed: pages for some chats, and no finish_import."""
    from tealeaves import config as cfg
    from tealeaves.importers.common import ParsedChat, ParsedMessage, write_chats
    c = cfg.Config.load(conn)
    for cid, n in chats:
        msgs = [ParsedMessage(str(i + 1), T0 + timedelta(minutes=i), f"user{cid}", f"P{cid}", f"m{i}")
                for i in range(n)]
        write_chats(conn, "telegram", "api", [ParsedChat(cid, "direct", f"P{cid}", 2, "api", f"user{cid}",
                                                         f"P{cid}", msgs)], "user1", iid, c)
    conn.commit()


def test_interrupted_import_is_closed_and_its_chats_queued(conn):
    from tealeaves.importers.common import finish_import, recover_interrupted, start_import
    done = start_import(conn, "telegram", "api", None, None)
    _pull_pages(conn, done, [("10", 2)])
    finish_import(conn, done, None, "done")
    killed = start_import(conn, "telegram", "api", None, None)
    _pull_pages(conn, killed, [("20", 3), ("30", 4)])

    out = recover_interrupted(conn)
    conn.commit()
    assert out == [{"import_id": killed, "messages": 7, "chats": 2}]
    status, new, error = conn.execute("SELECT status, messages_new, error FROM imports WHERE id = %s",
                                      (killed,)).fetchone()
    assert (status, new) == ("failed", 7) and error.startswith("interrupted")
    assert conn.execute("SELECT status FROM imports WHERE id = %s", (done,)).fetchone()[0] == "done"
    scope = conn.execute("SELECT scope FROM jobs WHERE type = 'post_import' AND status = 'pending'").fetchone()[0]
    expected = [r[0] for r in conn.execute(
        "SELECT id FROM chats WHERE platform_chat_id IN ('20', '30') ORDER BY id")]
    assert scope == {"import_id": killed, "chat_ids": expected}
    # Run again: nothing is left running, so nothing more is queued.
    assert recover_interrupted(conn) == []


def test_interrupted_before_any_message_queues_nothing(conn):
    from tealeaves.importers.common import recover_interrupted, start_import
    iid = start_import(conn, "telegram", "api", None, None)
    conn.commit()
    assert recover_interrupted(conn) == [{"import_id": iid, "messages": 0, "chats": 0}]
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'post_import'").fetchone()[0] == 0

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


# --- edits (#277) -------------------------------------------------------------------------------------------------
# An edited message keeps the import_id of the import that first stored it, so recovery can't find an interrupted
# import's edit-only chats from messages.import_id. Each import records the chats it changed instead.

def _write(conn, iid, cid, msgs):
    from tealeaves import config as cfg
    from tealeaves.importers.common import ParsedChat, write_chats
    write_chats(conn, "telegram", "api", [ParsedChat(cid, "direct", f"P{cid}", 2, "api", f"user{cid}", f"P{cid}",
                                                     msgs)], "user1", iid, c=cfg.Config.load(conn))
    conn.commit()


def _msg(i, body, edited=None, cid="40"):
    from tealeaves.importers.common import ParsedMessage
    return ParsedMessage(str(i), T0 + timedelta(minutes=i), f"user{cid}", f"P{cid}", body, edited_at=edited)


def _chat(conn, cid):
    return conn.execute("SELECT id FROM chats WHERE platform_chat_id = %s", (cid,)).fetchone()[0]


def _queued(conn):
    return [r[0] for r in conn.execute(
        "SELECT scope FROM jobs WHERE type = 'post_import' AND status = 'pending' ORDER BY id")]


def _done_import(conn, chats):
    from tealeaves.importers.common import finish_import, start_import
    iid = start_import(conn, "telegram", "api", None, None)
    for cid, msgs in chats:
        _write(conn, iid, cid, msgs)
    finish_import(conn, iid, None, "done")
    conn.commit()


def test_an_interrupted_import_that_only_edited_a_message_rebuilds_that_chat(conn):
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import recover_interrupted, start_import
    _done_import(conn, [("40", [_msg(1, "first")])])
    chat = _chat(conn, "40")
    # A finished import keeps no record of its chats: the table only holds running imports.
    assert conn.execute("SELECT count(*) FROM import_chats").fetchone()[0] == 0
    build_sessions(conn, chat, 6)
    conn.commit()

    killed = start_import(conn, "telegram", "api", None, None)
    _write(conn, killed, "40", [_msg(1, "first, edited", edited=T0 + timedelta(hours=1))])
    assert conn.execute("SELECT body FROM messages WHERE chat_id = %s", (chat,)).fetchone()[0] == "first, edited"

    out = recover_interrupted(conn)
    conn.commit()
    assert out == [{"import_id": killed, "messages": 0, "chats": 1}]
    assert conn.execute("SELECT count(*) FROM import_chats").fetchone()[0] == 0
    assert _queued(conn) == [{"import_id": killed, "chat_ids": [chat]}]
    assert build_sessions(conn, chat, 6)["changed"] == 1


def test_recovery_rebuilds_edited_and_new_chats_once_and_leaves_the_rest(conn):
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import recover_interrupted, start_import
    edited_at = T0 + timedelta(hours=1)
    _done_import(conn, [("41", [_msg(1, "a", cid="41"), _msg(2, "b", cid="41")]),
                        ("43", [_msg(1, "untouched", cid="43")])])
    edit_only, untouched = _chat(conn, "41"), _chat(conn, "43")
    for chat in (edit_only, untouched):
        build_sessions(conn, chat, 6)
    conn.commit()

    killed = start_import(conn, "telegram", "api", None, None)
    _write(conn, killed, "41", [_msg(2, "b, edited", edited=edited_at, cid="41")])  # an edit, nothing new
    _write(conn, killed, "42", [_msg(1, "new", cid="42"), _msg(2, "newer", cid="42")])  # new messages only
    _write(conn, killed, "43", [_msg(1, "untouched", cid="43")])  # seen again, unchanged
    insert_only = _chat(conn, "42")

    out = recover_interrupted(conn)
    conn.commit()
    assert out == [{"import_id": killed, "messages": 2, "chats": 2}]
    assert _queued(conn) == [{"import_id": killed, "chat_ids": sorted([edit_only, insert_only])}]
    # A second restart finds nothing running, so nothing is queued twice.
    assert recover_interrupted(conn) == []
    conn.commit()
    assert len(_queued(conn)) == 1

    # The queued chats rebuild to what a clean import gives; the untouched chat needed nothing.
    assert build_sessions(conn, edit_only, 6)["changed"] == 1
    assert build_sessions(conn, insert_only, 6)["created"] == 1
    quiet = build_sessions(conn, untouched, 6)
    assert (quiet["created"], quiet["changed"]) == (0, 0)
    rebuilt = conn.execute("SELECT content_hash FROM sessions WHERE chat_id = %s", (edit_only,)).fetchone()[0]
    conn.execute("DELETE FROM sessions WHERE chat_id = %s", (edit_only,))
    build_sessions(conn, edit_only, 6)
    assert conn.execute("SELECT content_hash FROM sessions WHERE chat_id = %s", (edit_only,)).fetchone()[0] == rebuilt


# --- an upload that raises (#483) ---------------------------------------------------------------------------------


def _breaking_upload(conn, tmp_path, monkeypatch, fmt, at):
    """Import two invented chats, of one message and two, and raise at the at-th message. Returns the error's text."""
    from test_cov_desktop_import import _config, _direct, _export, _m, _write
    from tealeaves import config as cfg
    from tealeaves.importers import common, telegram_desktop as td, telegram_html as th

    chats = _export(_direct(cid=7, name="Kai Moreau", messages=[_m(1, 0, sender=(7, "Kai Moreau"))]),
                    _direct(cid=8, name="Robin Vale", messages=[_m(2, 0, sender=(8, "Robin Vale")),
                                                                _m(3, 1, sender=(8, "Robin Vale"))]))
    real, seen = common.word_count, []

    def word_count(body):
        seen.append(body)
        if len(seen) == at:
            raise RuntimeError("the export broke here")
        return real(body)

    monkeypatch.setattr(common, "word_count", word_count)
    path = _write(tmp_path, chats, "a.json")
    with pytest.raises(RuntimeError, match="the export broke here"):
        if fmt == "json":
            td.import_file(conn, path, _config())
        else:  # the same chats, however they were read
            parsed, me = td.parse_export(chats, cfg.tz(_config()), None)
            monkeypatch.setattr(th, "parse_html_export", lambda *a: (parsed, me))
            th.import_dir(conn, tmp_path, _config())


def _queued(conn):
    return [r[0] for r in conn.execute("SELECT scope FROM jobs WHERE type = 'post_import'")]


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_an_upload_that_breaks_queues_the_chats_it_stored(conn, tmp_path, monkeypatch, fmt):
    _breaking_upload(conn, tmp_path, monkeypatch, fmt, at=3)
    iid = conn.execute("SELECT max(id) FROM imports").fetchone()[0]
    first = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '7'").fetchone()[0]
    assert _queued(conn) == [{"import_id": iid, "chat_ids": [first]}]


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_an_upload_that_breaks_on_its_first_chat_queues_nothing(conn, tmp_path, monkeypatch, fmt):
    _breaking_upload(conn, tmp_path, monkeypatch, fmt, at=1)
    assert _queued(conn) == []


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_an_upload_reports_its_own_error_when_the_queueing_fails_too(conn, tmp_path, monkeypatch, caplog, fmt):
    from tealeaves import jobs
    # A real database error, which leaves the transaction unusable unless it is kept apart
    monkeypatch.setattr(jobs, "enqueue", lambda conn, *a, **k: conn.execute("SELECT no_such_column"))
    _breaking_upload(conn, tmp_path, monkeypatch, fmt, at=3)
    status, error, new = conn.execute(
        "SELECT status, error, messages_new FROM imports ORDER BY id DESC LIMIT 1").fetchone()
    assert (status, new) == ("failed", 1) and "the export broke here" in error
    assert _queued(conn) == [] and "could not queue the analysis" in caplog.text

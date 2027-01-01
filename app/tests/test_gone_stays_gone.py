"""What is deleted or forgotten stays gone: nobody is made for a chat that isn't stored (#583), Forget leaves no plain id
of the person in any table (#584), and the log has no name, title or search (#585). Invented names and ids.

Needs DATABASE_URL (see conftest.py); the tests of the log's format alone don't.
"""
import asyncio
import gc
import io
import json
import logging
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone

import httpx
import pytest
from test_cov_api_import import FakeTelegram, _msg, secrets, telegram  # noqa: F401  (fixtures)
from test_cov_html_import import _msg as _html, _page
from test_cov_importer_service import _zip

from tealeaves import chats, config as cfg, db, importer_service as svc, logs, people_merge, telegram_account as tg
from tealeaves.importers import telegram_api as ta, telegram_desktop
from tealeaves.importers.common import ParsedChat, ParsedMessage, recover_interrupted, start_import
from tealeaves.privacy import forget

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ANA, BEN, CLUB, BOT = 5550001234, 5550005678, 5550009012, 5550003456
T0 = datetime(2026, 11, 1, 10, tzinfo=timezone.utc)


def _one(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    return row and row[0]


def _json_chat(cid, name, kind="personal_chat", senders=None):
    return {"type": kind, "id": cid, "name": name, "messages": [
        {"id": i, "type": "message", "date": "2026-11-01T10:00:00", "date_unixtime": str(int(T0.timestamp()) + i), "from": who,
         "from_id": f"user{uid}", "text": f"line {i}"}
        for i, (uid, who) in enumerate(senders or [(cid, name), (1, "Me")], 1)]}


ONE_TO_ONE = (ANA, "Ana Vell")
GROUP = (CLUB, "Quill Club", "private_group", [(ANA, "Ana Vell"), (BEN, "Ben Orlo"), (1, "Me")])


def _export(folder, *listed, name="result.json", owner=True):
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(json.dumps({**({"personal_information": {"user_id": 1}} if owner else {}),
                                "chats": {"list": [_json_chat(*x) for x in listed]}, "made": time.time_ns()}))
    return path


def _import(conn, path):
    res = telegram_desktop.import_file(conn, path, cfg.Config.load(conn))
    conn.commit()
    return res


def _entity(cid, name=None, **kw):
    from telethon.tl.types import Chat, User
    if name is None:
        return Chat(id=CLUB, title="Quill Club", photo=None, participants_count=3, date=None, version=1)
    return User(id=cid, first_name=name, is_self=False, **{"bot": False, **kw})


def _pull(conn, telegram, *dialogs, histories=None):  # noqa: F811
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    fake = telegram(FakeTelegram(list(dialogs), histories or {}))
    asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    return fake


def _people(conn):
    return (conn.execute("SELECT id, display_name FROM persons ORDER BY id").fetchall(),
            conn.execute("SELECT person_id, platform_user_id FROM handles ORDER BY id").fetchall())


# ---------- #583: nobody is made for a chat that isn't stored ----------

@needs_db
@pytest.mark.parametrize("gone", [ONE_TO_ONE, GROUP], ids=["one-to-one", "group"])
def test_an_import_and_a_pull_bring_nobody_back_from_a_deleted_chat(conn, tmp_path, telegram, gone):  # noqa: F811
    _import(conn, _export(tmp_path, gone))
    chat = _one(conn, "SELECT id FROM chats")
    assert chats.delete(conn, chat, keep_out=True)["people"]
    conn.commit()
    before = _people(conn)
    assert len(before[0]) == 1  # you

    _import(conn, _export(tmp_path, gone))
    assert _people(conn) == before
    fake = _pull(conn, telegram, _entity(ANA, "Ana Vell") if gone is ONE_TO_ONE else _entity(CLUB),
                 histories={gone[0]: [_msg(1, sid=ANA)]})
    assert _people(conn) == before and not fake.min_ids
    # a page that a running pull still had in hand
    c, iid = cfg.Config.load(conn), start_import(conn, "telegram", "api", None, None)
    direct = gone is ONE_TO_ONE
    ta._write_page(conn, ParsedChat(str(gone[0]), "direct" if direct else "group", gone[1], 3, "api",
                                    f"user{ANA}" if direct else None, "Ana Vell"),
                   [ParsedMessage("9", T0, f"user{ANA}", "Ana Vell", "late")], "user1", iid, c, ta.ImportStats())
    assert _people(conn) == before
    assert conn.execute("SELECT title, skipped_reason, counterpart_person_id FROM chats").fetchall() == [(None, "deleted", None)]
    assert _one(conn, "SELECT count(*) FROM messages") == 0


@needs_db
def test_an_html_export_brings_nobody_back_from_a_deleted_chat(conn, tmp_path):
    root = tmp_path / "ChatExport"
    root.mkdir()

    def again(text):
        (root / "messages.html").write_text(_page("Ana Vell", _html(1, "Ana Vell", text), _html(2, "Me", "ok")))
        svc.import_path(root, cfg.Config.load(conn), tmp_path)
        conn.commit()
    again("first")
    assert _one(conn, "SELECT count(*) FROM persons") == 2
    chats.delete(conn, _one(conn, "SELECT id FROM chats"), keep_out=True)
    conn.commit()
    before = _people(conn)
    again("second")
    assert _people(conn) == before and _one(conn, "SELECT count(*) FROM messages") == 0


@needs_db
def test_someone_who_is_also_in_another_chat_stays_as_they_are(conn, tmp_path):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    direct = _one(conn, "SELECT id FROM chats WHERE kind = 'direct'")
    chats.delete(conn, direct, keep_out=True)
    conn.commit()
    before = _people(conn)
    assert (f"user{ANA}" in [h[1] for h in before[1]]) and len(before[0]) == 3
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    assert _people(conn) == before


@needs_db
def test_a_chat_you_keep_out_makes_nobody_but_links_someone_known(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", f"[{ANA}, {BEN}]")
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    assert _one(conn, "SELECT count(*) FROM persons") == 1
    assert conn.execute("SELECT title, skipped_reason, counterpart_person_id FROM chats").fetchone() == ("Ana Vell", "excluded", None)

    _import(conn, _export(tmp_path, GROUP))  # now both are known, from a chat that is stored
    _import(conn, _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo")))
    linked = conn.execute("""SELECT ch.platform_chat_id, p.display_name FROM chats ch
                             JOIN persons p ON p.id = ch.counterpart_person_id ORDER BY 1""").fetchall()
    assert linked == [(str(ANA), "Ana Vell"), (str(BEN), "Ben Orlo")] and _one(conn, "SELECT count(*) FROM persons") == 3


@needs_db
def test_a_chat_included_again_gets_its_person_at_the_next_import(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", f"[{ANA}]")
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    monkeypatch.delenv("TEALEAVES__FILTERS__EXCLUDE__CHATS")
    chats.let_in(conn, _one(conn, "SELECT id FROM chats"))
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    assert _one(conn, """SELECT p.display_name FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id""") == "Ana Vell"
    assert _one(conn, "SELECT count(*) FROM messages") == 2


@needs_db
def test_who_you_are_is_told_by_a_deleted_chat_without_the_name_in_it(conn, tmp_path):
    """An export without account information, whose only sign of who you are is a chat that you deleted or forgot."""
    for end in ("deleted", "forgotten"):
        conn.execute("TRUNCATE persons, chats, imports, settings RESTART IDENTITY CASCADE")
        _import(conn, _export(tmp_path, ONE_TO_ONE, owner=False))
        if end == "deleted":
            chats.delete(conn, _one(conn, "SELECT id FROM chats"), keep_out=True)
        else:
            forget.forget(conn, _one(conn, "SELECT counterpart_person_id FROM chats"))
        conn.execute("DELETE FROM handles WHERE platform_user_id = 'user1'")  # as if no import had shown it yet
        conn.execute("DELETE FROM imports")
        conn.commit()
        _import(conn, _export(tmp_path, ONE_TO_ONE, owner=False))
        guess = _one(conn, "SELECT report->'owner_guess' FROM imports")
        assert guess == {"id": "user1", "kind": "direct", "chat": str(ANA) if end == "deleted"
                         else forget.chat_key("telegram", str(ANA))}


@needs_db
@pytest.mark.parametrize("end", ["delete", "forget"])
def test_an_import_waits_for_a_delete_that_is_running(conn, tmp_path, end):
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    chat, ana = conn.execute("SELECT id, counterpart_person_id FROM chats").fetchone()
    path = _export(tmp_path, ONE_TO_ONE)
    chats.delete(conn, chat) if end == "delete" else forget.forget(conn, ana)  # not committed yet

    def reads():
        with db.tx() as other:
            telegram_desktop.import_file(other, path, cfg.Config.load(other))
    importer = threading.Thread(target=reads)
    importer.start()
    importer.join(0.7)
    waited = importer.is_alive()
    conn.commit()
    importer.join(20)
    assert waited and not importer.is_alive()
    assert conn.execute("SELECT title FROM chats").fetchall() == [(None,)]
    assert _one(conn, "SELECT count(*) FROM messages") == 0
    assert _one(conn, "SELECT count(*) FROM persons WHERE display_name = 'Ana Vell'") == 0


# ---------- #584: Forget leaves only hashes ----------

def _tables_with(conn, said: str) -> list[str]:
    """Every table with a row that has said in any column, whatever its type; a number only as a whole one."""
    tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")]
    pattern = f"(?<![0-9]){said}(?![0-9])" if said.isdecimal() else said
    return [t for t in tables if _one(conn, f'SELECT EXISTS (SELECT 1 FROM "{t}" t WHERE to_jsonb(t)::text ~ %s)', pattern)]


def _run(conn):
    from tealeaves import runs
    run = runs.start(conn, "rollups", cfg.Config.load(conn))
    return _one(conn, "SELECT config->'filters'->'exclude'->'chats' FROM analysis_runs WHERE id = %s", run)


@needs_db
def test_forget_leaves_no_plain_id_and_the_chat_is_still_recognised(conn, tmp_path, telegram, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TEALEAVES__FILTERS__INCLUDE_BOTS", "true")
    # the chat that shows who you are, a group with both, a bot, and Telegram's own list
    _import(conn, _export(tmp_path, ONE_TO_ONE, owner=False))
    bot = (BOT, "Tide Bot", "bot_chat", [(BOT, "Tide Bot"), (1, "Me")])
    _import(conn, _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo"), GROUP, bot))
    _pull(conn, telegram, _entity(ANA, "Ana Vell"), _entity(BEN, "Ben Orlo"), histories={ANA: [_msg(1, sid=ANA)]})
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", f"[{ANA}, 77]")
    assert _run(conn) == [ANA, 77]
    conn.execute("UPDATE imports SET current_chat = %s WHERE id = 1", (str(ANA),))  # a pull that was cut off
    conn.execute("UPDATE imports SET status = 'failed', error = %s WHERE id = 2",
                 (f"ValueError('Could not find the input entity for PeerUser(user_id={ANA})')",))
    # deleted before they were forgotten: no longer linked to them
    ben = _one(conn, "SELECT counterpart_person_id FROM chats WHERE platform_chat_id = %s", str(BEN))
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE platform_chat_id = %s", str(BEN)), keep_out=True)
    conn.commit()
    everywhere = {"chats", "handles", "imports", "analysis_runs", "telegram_dialogs"}
    assert everywhere <= set(_tables_with(conn, str(ANA)))

    ids = [_one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{x}") for x in (ANA, BOT)]
    for pid in (ids[0], ben, ids[1]):
        forget.forget(conn, pid)
    conn.commit()

    def nothing():
        for said in (str(ANA), str(BEN), str(BOT), "Ana Vell", "Ben Orlo", "Tide Bot"):
            assert _tables_with(conn, said) == [], said
    nothing()
    assert _one(conn, "SELECT config->'filters'->'exclude'->'chats' FROM analysis_runs") == \
        [forget.chat_key("telegram", str(ANA)), 77]
    assert "PeerUser(user_id=(an id))" in _one(conn, "SELECT error FROM imports WHERE id = 2")
    assert _one(conn, "SELECT count(*) FROM chats WHERE skipped_reason = 'forgotten' AND deleted_at IS NOT NULL") == 3

    people = _people(conn)
    again = _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo"), GROUP, bot)
    _import(conn, again)
    svc.import_path(_zip(tmp_path / "again.zip", {"x/result.json": _export(tmp_path, ONE_TO_ONE, bot).read_bytes()}),
                    cfg.Config.load(conn), tmp_path)
    _import(conn, _export(tmp_path, ONE_TO_ONE, owner=False))
    fake = _pull(conn, telegram, _entity(ANA, "Ana Vell"), _entity(BEN, "Ben Orlo"), _entity(BOT, "Tide Bot", bot=True),
                 histories={ANA: [_msg(2, sid=ANA)]})
    assert not fake.min_ids and _people(conn) == people
    assert _one(conn, "SELECT report->'not_pulled' FROM imports ORDER BY id DESC LIMIT 1") == {"forgotten": 3}
    assert _run(conn)[1] == 77
    nothing()


@needs_db
def test_the_chat_list_leaves_a_forgotten_person_out(conn, tmp_path, monkeypatch):
    _import(conn, _export(tmp_path, GROUP))  # they have no one-to-one chat here, but Telegram lists one
    for _ in range(2):
        tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
        pid = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = ANY(%s)",
                   [f"user{ANA}", forget.suppression_key("telegram", f"user{ANA}")])
        forget.forget(conn, pid)
        assert _one(conn, "SELECT count(*) FROM telegram_dialogs") == 0
    tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
    assert _one(conn, "SELECT count(*) FROM telegram_dialogs") == 0
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", f"[{ANA}]")
    assert _run(conn) == [forget.chat_key("telegram", str(ANA))]  # a chat that no import has met
    tg.record_dialog(conn, str(CLUB), "group", "Quill Club", 3, None)
    assert _one(conn, "SELECT title FROM telegram_dialogs") == "Quill Club"


@needs_db
def test_a_chat_kept_out_before_it_was_stored_is_forgotten_too(conn, tmp_path):
    _import(conn, _export(tmp_path, GROUP))
    tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
    chat = chats.keep_out_unstored(conn, str(ANA))
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{ANA}"))
    assert conn.execute("SELECT title, skipped_reason FROM chats WHERE id = %s", (chat,)).fetchone() == (None, "forgotten")
    assert _tables_with(conn, str(ANA)) == []


@needs_db
def test_an_html_exports_forgotten_chat_is_still_recognised(conn, tmp_path):
    from tealeaves.importers.telegram_html import title_hash
    root = tmp_path / "ChatExport"
    root.mkdir()

    def again(text):
        (root / "messages.html").write_text(_page("Ana Vell", _html(1, "Ana Vell", text), _html(2, "Me", "ok")))
        res = svc.import_path(root, cfg.Config.load(conn), tmp_path)
        conn.commit()
        return res
    again("first")
    forget.forget(conn, _one(conn, "SELECT counterpart_person_id FROM chats"))
    conn.commit()
    assert _tables_with(conn, title_hash("Ana Vell")) == [] and _tables_with(conn, "Ana Vell") == []
    before = _people(conn)
    assert again("second")["chats_skipped"] == 1
    assert _people(conn) == before and _one(conn, "SELECT count(*) FROM messages") == 0
    assert _tables_with(conn, "Ana Vell") == []


@needs_db
def test_include_again_brings_back_a_deleted_chat_and_never_a_forgotten_ones(conn, tmp_path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    _import(conn, _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo")))
    ana, ben = [_one(conn, "SELECT id FROM chats WHERE platform_chat_id = %s", str(x)) for x in (ANA, BEN)]
    forget.forget(conn, _one(conn, "SELECT counterpart_person_id FROM chats WHERE id = %s", ana))
    chats.delete(conn, ben, keep_out=True)
    conn.commit()
    web = TestClient(app)
    for chat in (ana, ben):
        web.post(f"/chats/{chat}/include-again")
    _import(conn, _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo")))
    assert conn.execute("SELECT id, title FROM chats ORDER BY id").fetchall() == [(ana, None), (ben, "Ben Orlo")]


def _ana(conn):
    return _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{ANA}")


def _forget_before(monkeypatch, conn, cid):
    """Someone forgets Ana in the web app when the running import has stored a chat and comes to the one with this id."""
    real, done = chats.hold_people, []
    stored = []

    def hold(c, alone=False, **kw):
        if not alone and c is conn and not done and _one(c, "SELECT count(*) FROM chats") >= cid:
            stored.append(1)
            if len(stored) == 1:
                done.append(1)
                with db.tx() as other:
                    forget.forget(other, _ana(other))
        return real(c, alone, **kw)
    monkeypatch.setattr(chats, "hold_people", hold)
    return done


@needs_db
def test_forgetting_someone_during_an_import_leaves_their_group_messages_out(conn, tmp_path, monkeypatch):
    done = _forget_before(monkeypatch, conn, 1)
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    assert done and _one(conn, "SELECT count(*) FROM messages") == 2  # Ben's and yours, in the group
    assert _one(conn, "SELECT count(*) FROM messages m JOIN persons p ON p.id = m.sender_person_id WHERE p.forgotten_at IS NOT NULL") == 0


@needs_db
def test_forget_waits_for_the_chat_that_an_import_is_storing(conn, tmp_path, monkeypatch):
    from tealeaves.importers import common
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    ana, real, ran = _ana(conn), common.word_count, {}

    def forgets():
        with db.tx() as other:
            forget.forget(other, ana)

    def count(text):
        if text == "line 3" and not ran:  # the group is half stored, in an open transaction
            ran["t"] = threading.Thread(target=forgets)
            ran["t"].start()
            ran["t"].join(0.7)
            ran["waited"] = ran["t"].is_alive()
        return real(text)
    monkeypatch.setattr(common, "word_count", count)
    _import(conn, _export(tmp_path, GROUP))
    ran["t"].join(20)
    assert ran["waited"] and not ran["t"].is_alive()
    assert _one(conn, "SELECT count(*) FROM messages WHERE sender_person_id = %s", ana) == 0
    assert _one(conn, "SELECT count(*) FROM messages") == 2


@needs_db
def test_a_page_that_waits_too_long_for_an_import_says_so_and_deletes_nothing(conn, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves import model_errors
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    monkeypatch.setattr(model_errors, "clear_stored", lambda: pytest.fail("the older errors went, though nothing else did"))
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    chat, ana, web = _one(conn, "SELECT id FROM chats"), _ana(conn), TestClient(app)
    chats.hold_people(conn)  # as an import has them, in the middle of a chat
    chats.hold(conn, "telegram", str(ANA))
    for path, said in ((f"/people/{ana}/forget", "forget"), (f"/chats/{chat}/delete", "Ana Vell")):
        page = web.post(path, data={"confirm": said, "keep_out": "1"})
        assert "nothing was deleted. Try again in a few minutes" in page.text, path
    conn.rollback()
    assert _one(conn, "SELECT count(*) FROM messages") == 2 and _ana(conn) == ana
    before = _one(conn, "SELECT current_setting('lock_timeout')")
    forget.forget(conn, ana)
    assert _one(conn, "SELECT current_setting('lock_timeout')") == before  # the rest of the transaction waits as ever


@needs_db
def test_a_merge_waits_for_an_import_and_says_so_when_it_takes_too_long(conn, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP, (BEN, "Ben Orlo")))
    ids = [_ana(conn), _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{BEN}")]
    keep, web = people_merge.keeper(conn, ids), TestClient(app)
    chats.hold_people(conn)  # as an import has them, in the middle of a chat
    for path in (f"/people/{ids[0]}/merge/{ids[1]}", "/people/merge"):
        assert "nothing was merged. Try again in a few minutes" in web.post(path, data={"id": ids, "keep": keep}).text, path
    conn.rollback()
    assert _one(conn, "SELECT count(*) FROM persons WHERE id = ANY(%s)", ids) == 2


@needs_db
def test_an_import_that_finds_you_among_the_others_waits_for_the_other_import(conn, tmp_path):
    """Your account's messages become yours, in rows that the other import may be changing right now."""
    from tealeaves.importers import common
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    ana, c = _ana(conn), cfg.Config.load(conn)
    iid = common.start_import(conn, "telegram", "desktop_json", None, None)
    conn.commit()
    chats.hold_people(conn)  # the other one, in the middle of a chat
    thread, errors = _elsewhere(lambda other: common.write_chats(other, "telegram", "desktop_json", [], f"user{ANA}", iid, c))
    thread.join(0.7)
    assert thread.is_alive() and _one(conn, "SELECT count(*) FROM messages WHERE sender_person_id = %s", ana)
    conn.commit()
    thread.join(20)
    assert not thread.is_alive() and not errors
    assert _one(conn, "SELECT count(*) FROM persons WHERE id = %s", ana) == 0


@needs_db
def test_who_you_are_is_checked_again_when_the_import_ends(conn, tmp_path, monkeypatch):
    """The chat that shows who you are is stored, then its person is forgotten while the next one is read."""
    for broken in (False, True):
        conn.execute("TRUNCATE persons, chats, imports, settings RESTART IDENTITY CASCADE")
        conn.commit()
        with monkeypatch.context() as m:
            done = _forget_before(m, conn, 1)
            path = _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo"), owner=False)
            if broken:
                m.setattr(telegram_desktop, "queue_post_import", lambda *a: 1 / 0)
                with pytest.raises(ZeroDivisionError):
                    _import(conn, path)
            else:
                _import(conn, path)
        assert done and _one(conn, "SELECT status FROM imports") == ("failed" if broken else "done")
        guess = _one(conn, "SELECT report->'owner_guess' FROM imports")
        assert guess == {"id": "user1", "kind": "direct", "chat": forget.chat_key("telegram", str(ANA))}
        assert _tables_with(conn, str(ANA)) == []


def _elsewhere(what):
    """what(conn) in another connection and thread, as the web app does it: (the thread, a list of the errors)."""
    errors = []

    def run():
        try:
            with db.tx() as other:
                what(other)
        except Exception as e:
            errors.append(e)
    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


@needs_db
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("end", ["forget", "delete", "drop"])
def test_a_guess_that_is_stored_already_is_cleaned_and_stays_clean(conn, tmp_path, monkeypatch, end, when):
    """The guess is stored before the messages. Someone is forgotten, or the chat deleted, before the import comes to the
    chat or after it, and neither waits for the other in a circle."""
    if when == "before" or end != "forget":  # known already, and so is the chat; who you are isn't
        _import(conn, _export(tmp_path, ONE_TO_ONE, owner=False))
        conn.execute("DELETE FROM handles WHERE platform_user_id = 'user1'")
        conn.execute("DELETE FROM imports")
        conn.commit()
    real, seen, stored = telegram_desktop.write_chats, [], "SELECT report->'owner_guess' FROM imports"

    def web(other):
        if end == "forget":
            forget.forget(other, _ana(other))
        else:
            chats.delete(other, _one(other, "SELECT id FROM chats WHERE kind = 'direct'"), keep_out=end == "delete")

    def write(*a, **k):
        def act():
            seen.append(_one(conn, stored))
            conn.commit()
            thread, errors = _elsewhere(web)
            thread.join(15)
            assert not thread.is_alive() and not errors
            seen.append(_one(conn, stored))
            conn.commit()
        if when == "before":
            act()
        real(*a, **k)
        if when == "after":
            act()
    monkeypatch.setattr(telegram_desktop, "write_chats", write)
    _import(conn, _export(tmp_path, ONE_TO_ONE, owner=False))
    chat = forget.chat_key("telegram", str(ANA)) if end == "forget" else str(ANA)
    clean = {"id": "user1", "kind": "direct", "chat": chat}
    assert seen == [{"id": "user1", "name": "Me", "kind": "direct", "chat": str(ANA)}, clean] and _one(conn, stored) == clean
    if end == "forget":
        assert _tables_with(conn, str(ANA)) == []


@needs_db
def test_a_guess_waits_for_a_forget_and_holds_nothing_it_needs(conn, tmp_path):
    _import(conn, _export(tmp_path, GROUP))  # Ana is known, and who you are isn't
    conn.execute("DELETE FROM handles WHERE platform_user_id = 'user1'")
    conn.commit()
    path = _export(tmp_path, ONE_TO_ONE, owner=False)
    chats.hold_people(conn, alone=True)  # a Forget that has just begun
    importer, errors = _elsewhere(lambda other: telegram_desktop.import_file(other, path, cfg.Config.load(other)))
    importer.join(0.7)
    assert importer.is_alive()
    conn.execute("SET LOCAL lock_timeout = '3s'")
    conn.execute("UPDATE imports SET current_chat = NULL")  # every import's row
    forget.forget(conn, _ana(conn))
    conn.commit()
    importer.join(20)
    assert not importer.is_alive() and not errors
    assert _one(conn, "SELECT report->'owner_guess' FROM imports ORDER BY id DESC LIMIT 1") == {
        "id": "user1", "kind": "direct", "chat": forget.chat_key("telegram", str(ANA))}
    assert _tables_with(conn, str(ANA)) == []


@needs_db
@pytest.mark.parametrize("before", [False, True])
def test_someone_forgotten_whom_a_stopped_import_took_as_you(conn, before):
    """Nothing but the guess was stored, so they came in as someone else later."""
    from tealeaves.api import import_report
    iid = start_import(conn, "telegram", "desktop_json", None, None)
    conn.execute("UPDATE imports SET report = %s WHERE id = %s", (json.dumps(
        {"read": {}, "owner_guess": {"id": f"user{ANA}", "name": "Ana Vell", "kind": "direct", "chat": str(BEN)}}), iid))
    if before:
        _older(conn, ANA)
        _migrate(conn)
    else:
        pid = _one(conn, "INSERT INTO persons (display_name) VALUES ('Ana Vell') RETURNING id")
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (pid, f"user{ANA}"))
        forget.forget(conn, pid)
    guess = _one(conn, "SELECT report->'owner_guess' FROM imports")
    assert guess == {"id": forget.suppression_key("telegram", f"user{ANA}"), "kind": "direct", "chat": str(BEN)}
    assert _tables_with(conn, str(ANA)) == [] and _tables_with(conn, "Ana Vell") == [] and import_report._guess(conn, guess) is None


@needs_db
def test_a_chat_list_that_is_being_read_doesnt_bring_the_row_back(conn, tmp_path):
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
    conn.commit()
    forget.forget(conn, _ana(conn))  # not committed yet

    def reads():
        with db.tx() as other:
            tg.record_dialog(other, str(ANA), "direct", "Ana Vell", None, None)
    reader = threading.Thread(target=reads)
    reader.start()
    reader.join(0.7)
    waited = reader.is_alive()
    conn.commit()
    reader.join(20)
    assert waited and _tables_with(conn, str(ANA)) == []
    # a row that is there all the same goes
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title) VALUES (%s, 'direct', 'Ana Vell')", (str(ANA),))
    tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
    assert _tables_with(conn, str(ANA)) == []


@needs_db
def test_the_chat_list_is_saved_row_by_row(conn, monkeypatch):
    """So a Forget doesn't wait until Telegram has sent the whole list."""
    seen = []

    class Client:
        async def connect(self): pass
        async def disconnect(self): pass

        async def iter_dialogs(self):
            for x in (_entity(ANA, "Ana Vell"), _entity(BEN, "Ben Orlo")):
                yield type("Dialog", (), {"entity": x, "date": None})
                with db.tx() as other:
                    seen.append(_one(other, "SELECT count(*) FROM telegram_dialogs"))
                    chats.hold_people(other, alone=True, wait_s=5)
    monkeypatch.setattr(tg, "logged_in_session", lambda conn: "a session")
    assert asyncio.run(tg.refresh_dialogs(conn, lambda session: Client())) == 2 and seen == [1, 2]


@needs_db
def test_a_contact_whose_chat_you_keep_out_is_still_a_known_name(conn, tmp_path, monkeypatch):
    """Nobody is added for a chat that isn't stored, but others can name them: everything that reads the known names has
    them as it would with the person (#583)."""
    from cryptography.fernet import Fernet
    from tealeaves.privacy import names_train
    from tealeaves.privacy.anonymiser import Anonymiser
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "pseudonym.key").write_bytes(Fernet.generate_key())
    monkeypatch.setattr(cfg, "secrets_dir", lambda: tmp_path / "secrets")
    monkeypatch.setenv("TEALEAVES_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", f"[{ANA}]")
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    text = "dinner with Ana Vell at eight, and ana is late"

    def known():
        anon = Anonymiser(conn, cfg.Config.load(conn))
        names = sorted((str(getattr(find, "pattern", find)), src, kind) for find, _tok, src, kind in anon._known_names())
        return names, set(names_train.name_forms(conn)), set(names_train.measured_names(conn)), \
            [(f, len(p)) for f, p in sorted(names_train.name_forms(conn).items())]
    by_title = known()
    anon = Anonymiser(conn, cfg.Config.load(conn))
    token = next(tok for _find, tok, _src, _kind in anon._known_names())
    assert token.startswith("Person_") and "ana vell" in by_title[1] and "ana" in by_title[2]
    assert anon.known_left(text) and anon.detokenise(f"with {token}") == "with Ana Vell"
    assert "Ana Vell" not in str(conn.execute("SELECT * FROM pseudonyms").fetchall())
    conn.commit()
    # as every version before made it: a person, linked to the chat
    pid = _one(conn, "INSERT INTO persons (display_name) VALUES ('Ana Vell') RETURNING id")
    conn.execute("UPDATE chats SET counterpart_person_id = %s", (pid,))
    assert known() == by_title
    conn.execute("UPDATE chats SET counterpart_person_id = NULL, title = NULL")
    conn.execute("DELETE FROM persons WHERE id = %s", (pid,))
    assert known()[1] == set() and anon.detokenise(f"with {token}") == f"with {token}"


@needs_db
def test_forget_takes_the_id_and_the_name_out_of_settings_errors_and_file_names(conn, tmp_path, monkeypatch):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP, name=f"chat_ANA-vell_{ANA}.json"))
    _import(conn, _export(tmp_path, (BEN, "Ben Orlo"), name="Diana Vella.json"))
    monkeypatch.setattr(cfg, "load_yaml", lambda *a, **k: {"filters": {"exclude": {"chats": [77, ANA, str(CLUB)]}}})
    cfg.sync_yaml_to_settings(conn)
    said = f"UniqueViolation: Key (platform, platform_chat_id)=(telegram, {ANA}) already exists for Ana Vell; 1{ANA}"
    conn.execute("""INSERT INTO analysis_runs (kind, status, code_version, config_hash, config, result)
                    VALUES ('rollups', 'failed', 'x', 'y', '{}', %s)""", (json.dumps({"error": said, "errors": [said, 3], "done": 2}),))
    conn.execute("INSERT INTO jobs (queue, type, status, dedupe_key, last_error) VALUES ('cpu', 'rollups', 'failed', 'x', %s)", (said,))
    conn.commit()
    forget.forget(conn, _ana(conn))
    cfg.sync_yaml_to_settings(conn)  # the next start, with the id still in the file
    conn.commit()
    assert _tables_with(conn, str(ANA)) == [] and _tables_with(conn, "(?i)ana.vell[^a]") == []
    clean = f"UniqueViolation: Key (platform, platform_chat_id)=(telegram, (an id)) already exists for (forgotten); 1{ANA}"
    assert _one(conn, "SELECT result FROM analysis_runs") == {"error": clean, "errors": [clean, 3], "done": 2}
    assert _one(conn, "SELECT last_error FROM jobs WHERE status = 'failed'") == clean
    assert [r[0] for r in conn.execute("SELECT file_name FROM imports ORDER BY id")] == ["chat_(forgotten)_(an id).json", "Diana Vella.json"]
    assert _one(conn, "SELECT value FROM settings WHERE key = 'filters.exclude'") == \
        {"chats": [77, forget.chat_key("telegram", str(ANA)), str(CLUB)]}


@needs_db
def test_forget_leaves_a_group_with_the_same_number(conn, tmp_path, telegram, monkeypatch):  # noqa: F811
    """Telegram numbers groups on their own. Ana is known from one group only, and another has her number."""
    same = (ANA, "Tern Club", "private_group", [(BEN, "Ben Orlo"), (1, "Me")])
    _import(conn, _export(tmp_path, GROUP, same))
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", f"[{ANA}]")
    forget.forget(conn, _ana(conn))
    conn.commit()
    assert _run(conn) == [ANA]
    monkeypatch.delenv("TEALEAVES__FILTERS__EXCLUDE__CHATS")
    _import(conn, _export(tmp_path, same))
    assert conn.execute("SELECT kind, skipped_reason FROM chats WHERE title = 'Tern Club'").fetchall() == [("group", None)]
    # and a group that comes after her one-to-one chat is gone
    conn.execute("TRUNCATE persons, chats, imports, settings RESTART IDENTITY CASCADE")
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    forget.forget(conn, _ana(conn))
    conn.commit()
    _import(conn, _export(tmp_path, same))
    assert _one(conn, "SELECT count(*) FROM messages") == 2 and _one(conn, "SELECT count(*) FROM chats") == 2


@needs_db
def test_forget_leaves_a_chat_of_someone_whose_name_differs_only_in_case(conn, tmp_path):
    root = tmp_path / "ChatExport"
    root.mkdir()
    (root / "messages.html").write_text(_page("Ana Vell", _html(1, "Ana Vell", "hello"), _html(2, "Me", "ok")))
    svc.import_path(root, cfg.Config.load(conn), tmp_path)
    other = _one(conn, "INSERT INTO persons (display_name) VALUES ('ana vell') RETURNING id")
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'name:ana vell')", (other,))
    chat = conn.execute("SELECT to_jsonb(c) FROM chats c").fetchall()
    assert forget.forget(conn, other)["chats"] == 0
    assert conn.execute("SELECT to_jsonb(c) FROM chats c").fetchall() == chat and _one(conn, "SELECT count(*) FROM messages") == 2


@needs_db
@pytest.mark.parametrize("name,nicks,other,files,error", [
    ("Ana", [], "Ana Vell", {"Ana Vell.json": None, "Ana.json": None}, "no row for Ana Vell"),
    ("Ana", [], "Ben Orlo", {"Ana Vell.json": None, "Ana (2).json": "(forgotten) (2).json"}, "no row for Ana Vell"),
    ("Ana Vell", [], "Ana Vell", {"Ana Vell.json": None}, "no row for Ana Vell"),
    ("Chat Wren", ["Chat"], "Ben Orlo", {"ChatExport.json": None, "Telegram_chat_2024.zip": None,
                                         "to chat-wren.zip": "to (forgotten).zip"}, "chat wrench"),
    ("明华", [], "陈明华", {"陈明华.json": None, "明华.json": None}, "陈明华"),
    ("明华", [], "Ben Orlo", {"陈明华.json": None, "明华.json": "(forgotten).json"}, "陈明华"),
    ("Max", [], "Ben Orlo", {"result max.json": None}, "max_tokens must be under 4096, max"),
    ("Dan Key", [], "Ben Orlo", {"Dan.json": None}, "Key (platform, id)=(1) already exists")])
def test_forget_cuts_nobody_elses_name_and_no_word(conn, name, nicks, other, files, error):
    pid = _one(conn, "INSERT INTO persons (display_name, nicknames) VALUES (%s, %s) RETURNING id", name, nicks)
    conn.execute("INSERT INTO persons (display_name) VALUES (%s)", (other,))
    for file in files:
        conn.execute("INSERT INTO imports (platform, source, file_name) VALUES ('telegram', 'desktop_json', %s)", (file,))
    conn.execute("INSERT INTO jobs (queue, type, status, dedupe_key, last_error) VALUES ('cpu', 'rollups', 'failed', 'x', %s)", (error,))
    forget.forget(conn, pid)
    assert [x[0] for x in conn.execute("SELECT file_name FROM imports ORDER BY id")] == [new or old for old, new in files.items()]
    assert _one(conn, "SELECT last_error FROM jobs WHERE status = 'failed'") == error


# ---------- the order in which the locks are taken ----------

@needs_db
def test_the_end_of_a_pull_and_a_forget_wait_for_each_other_in_turn(conn, telegram, monkeypatch):  # noqa: F811
    """Both change the pull's row: whoever comes second waits before touching it."""
    from tealeaves.privacy import outbound
    begun, ending, ran = threading.Event(), threading.Event(), []
    purge, end = outbound.purge_previews, ta._progress_end

    def slow(*a, **k):
        out = purge(*a, **k)
        begun.set()
        ending.wait(5)
        time.sleep(0.3)
        return out

    def ends(c, iid, done):
        if not ran:
            ran.append(_elsewhere(lambda other: forget.forget(other, _ana(other))))
            begun.wait(5)
            threading.Timer(0.2, ending.set).start()
        end(c, iid, done)
    monkeypatch.setattr(outbound, "purge_previews", slow)
    monkeypatch.setattr(ta, "_progress_end", ends)
    _pull(conn, telegram, _entity(ANA, "Ana Vell"), histories={ANA: [_msg(1, sid=ANA)]})
    thread, errors = ran[0]
    thread.join(20)
    assert not thread.is_alive() and not errors and _one(conn, "SELECT status FROM imports") == "done"
    assert _tables_with(conn, str(ANA)) == []


@needs_db
def test_an_import_that_finds_out_who_you_are_and_a_delete_dont_block_each_other(conn, tmp_path, monkeypatch):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP, owner=False))
    other_you = _one(conn, "INSERT INTO persons (display_name) VALUES ('Me too') RETURNING id")  # as if it hadn't been told
    conn.execute("UPDATE handles SET person_id = %s WHERE platform_user_id = 'user1'", (other_you,))
    conn.execute("UPDATE messages SET sender_person_id = %s, is_me = false WHERE is_me", (other_you,))
    chat, inside, claimed = _one(conn, "SELECT id FROM chats WHERE kind = 'direct'"), threading.Event(), threading.Event()
    conn.commit()
    here, claim = chats._people_only_here, people_merge.claim_own_handle

    def slow(*a):
        out = here(*a)
        inside.set()
        claimed.wait(1)
        return out

    def claims(*a):
        out = claim(*a)
        claimed.set()
        return out
    monkeypatch.setattr(chats, "_people_only_here", slow)
    monkeypatch.setattr(people_merge, "claim_own_handle", claims)
    thread, errors = _elsewhere(lambda other: chats.delete(other, chat))
    inside.wait(5)
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    thread.join(20)
    assert not thread.is_alive() and not errors
    assert conn.execute("SELECT DISTINCT kind FROM messages m JOIN chats c ON c.id = m.chat_id").fetchall() == [("group",)]


@needs_db
def test_a_forget_waits_for_a_merge_of_the_same_person(conn, tmp_path):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP, (BEN, "Ben Orlo")))
    ids = [_ana(conn), _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{BEN}")]
    keep = people_merge.keeper(conn, ids)
    conn.commit()
    people_merge.merge_all(conn, ids, keep)  # not committed yet
    thread, errors = _elsewhere(lambda other: forget.forget(other, keep))
    thread.join(0.7)
    assert thread.is_alive()
    conn.commit()
    thread.join(20)
    assert not thread.is_alive() and not errors
    for said in (str(ANA), str(BEN), "Ana Vell", "Ben Orlo"):
        assert _tables_with(conn, said) == [], said


@needs_db
def test_keeping_a_chat_out_while_its_person_is_forgotten_stores_nothing(conn, tmp_path):
    _import(conn, _export(tmp_path, GROUP))
    tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
    conn.commit()
    forget.forget(conn, _ana(conn))  # not committed yet
    got = []
    thread, errors = _elsewhere(lambda other: got.append(chats.keep_out_unstored(other, str(ANA))))
    thread.join(0.7)
    assert thread.is_alive()
    conn.commit()
    thread.join(20)
    assert got == [None] and not errors and _tables_with(conn, str(ANA)) == []


@needs_db
def test_an_import_goes_on_when_a_chat_it_stored_is_deleted_with_its_people(conn, tmp_path, monkeypatch):
    real, done = chats.hold_people, []

    def hold(c, alone=False, **kw):
        if c is conn and not alone and not done and _one(c, "SELECT count(*) FROM chats"):
            c.commit()
            done.append(1)
            with db.tx() as other:
                assert len(chats.delete(other, _one(other, "SELECT id FROM chats"))["people"]) == 1
        return real(c, alone, **kw)
    monkeypatch.setattr(chats, "hold_people", hold)
    assert _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))["status"] == "done" and done
    assert _one(conn, "SELECT count(*) FROM messages") == 3 and _one(conn, "SELECT count(*) FROM persons") == 3


# ---------- people forgotten before (061, allowed by the owner) ----------

def _migrate(conn):
    from importlib import resources

    from tealeaves.privacy import id_key
    conn.execute((resources.files("tealeaves.migrations") / "061_forgotten_ids.sql").read_text())
    id_key.update(conn)  # as the start does after it (#596)


def _older(conn, uid, name="Forgotten person"):
    """Someone forgotten with an older version: only the person's own id is hashed."""
    from tealeaves.privacy import id_key
    pid = _one(conn, "INSERT INTO persons (display_name, excluded, forgotten_at) VALUES (%s, true, now()) RETURNING id", name)
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                 (pid, id_key.plain("telegram", f"user{uid}")))
    return pid


def _chat(conn, cid, kind="direct", reason=None, title=None, deleted=False, person=None):
    return _one(conn, """INSERT INTO chats (platform, platform_chat_id, kind, title, member_count, excluded, skipped_reason,
                                            deleted_at, counterpart_person_id)
                         VALUES ('telegram', %s, %s, %s, 2, %s, %s, CASE WHEN %s THEN now() END, %s) RETURNING id""",
                str(cid), kind, title, reason is not None, reason, deleted, person)


@needs_db
def test_the_upgrade_hides_the_ids_and_names_of_people_forgotten_before(conn, tmp_path, telegram):  # noqa: F811
    from tealeaves.importers.telegram_html import title_hash
    dot, same, old_bot = 5550007777, 5550008888, 5550004444
    for uid in (ANA, BEN, dot, same, old_bot):
        _older(conn, uid)
    mine = _one(conn, "INSERT INTO persons (display_name) VALUES ('Cleo Marsh') RETURNING id")  # not forgotten
    cleo = 5550002222
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (mine, f"user{cleo}"))

    # what is theirs
    _chat(conn, ANA, reason="forgotten", deleted=True)
    _chat(conn, BEN, reason="deleted", deleted=True)
    _chat(conn, dot, reason="excluded", title="Dot Fenn")
    _chat(conn, title_hash("Ana Vell"), reason="forgotten", deleted=True)
    key = {x: forget.chat_key("telegram", str(x)) for x in (ANA, BEN, dot, same)}
    # what isn't: Cleo's, a group with the number of someone forgotten, a deleted HTML chat, a forgotten bot's with a message
    kept = [_chat(conn, cleo, title="Cleo Marsh", person=mine), _chat(conn, same, "group", title="Tern Club"),
            _chat(conn, title_hash("Someone Else"), reason="deleted", deleted=True), _chat(conn, old_bot, "bot", title="Tide Bot")]
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, sent_at, body) VALUES (%s, '1', now(), 'hello')", (kept[3],))
    for cid, kind, title in ((ANA, "direct", "Ana Vell"), (cleo, "direct", "Cleo Marsh"), (same, "group", "Tern Club")):
        conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title) VALUES (%s, %s, %s)", (str(cid), kind, title))

    def an_import(name, error=None, current=None, guess=None):
        return _one(conn, """INSERT INTO imports (platform, source, file_name, status, error, current_chat, report)
                             VALUES ('telegram', 'desktop_json', %s, 'failed', %s, %s, %s) RETURNING id""",
                    name, error, current, json.dumps({"read": {}, "owner_guess": guess}))
    guess = {"id": "user1", "name": "Ana Vell", "kind": "direct", "chat": str(ANA)}
    first = an_import("Dot_Fenn (2).json", f"PeerUser(user_id={ANA}) 1{ANA}", str(BEN), guess)
    second = an_import(f"ana vell {ANA}.zip")
    others = [an_import("Cleo Marsh.json", f"PeerUser(user_id={cleo})", str(cleo), {**guess, "name": "Me", "chat": str(cleo)}),
              an_import("Hana Vella.json", f"PeerChannel({same})", str(same), {**guess, "name": "Me", "kind": "group", "chat": str(same)})]
    listed = [cleo, ANA, str(BEN), 77, same, "x"]
    hidden = [cleo, key[ANA], key[BEN], 77, same, "x"]
    said = f"no entity {ANA}, {cleo}"
    conn.execute("""INSERT INTO analysis_runs (kind, status, code_version, config_hash, config, result)
                    VALUES ('rollups', 'failed', 'x', 'y', %s, %s), ('rollups', 'done', 'x', 'y', '{}', NULL)""",
                 (json.dumps({"filters": {"exclude": {"chats": listed}, "group_size_limit": 50}}),
                  json.dumps({"error": said, "errors": [said, 5], "n": ANA % 7})))
    conn.execute("INSERT INTO jobs (queue, type, status, dedupe_key, last_error) VALUES ('cpu', 'rollups', 'failed', 'x', %s)", (said,))
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('filters.exclude', %s, 'yaml')", (json.dumps({"chats": listed}),))
    conn.commit()

    def rows(table, ids):
        return conn.execute(f"SELECT to_jsonb(t) FROM {table} t WHERE id = ANY(%s) ORDER BY id", (ids,)).fetchall()

    def everything():
        return {t: conn.execute(f'SELECT to_jsonb(t)::text FROM "{t}" t ORDER BY 1').fetchall() for (t,) in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()}
    left = rows("chats", kept), rows("imports", others), conn.execute("SELECT to_jsonb(p) FROM persons p ORDER BY id").fetchall()
    _migrate(conn)
    conn.commit()
    assert (rows("chats", kept), rows("imports", others),
            conn.execute("SELECT to_jsonb(p) FROM persons p ORDER BY id").fetchall()) == left
    assert _one(conn, "SELECT count(*) FROM messages") == 1

    for said_before in (str(ANA), str(BEN), str(dot), "Ana Vell", "Dot.Fenn", title_hash("Ana Vell")):
        assert _tables_with(conn, said_before) == [], said_before
    stubs = conn.execute("""SELECT platform_chat_id, title, member_count, skipped_reason, excluded, deleted_at IS NOT NULL
                            FROM chats WHERE NOT id = ANY(%s) ORDER BY id""", (kept,)).fetchall()
    assert stubs == [(k, None, None, "forgotten", True, True) for k in
                     (key[ANA], key[BEN], key[dot], forget.chat_key("telegram", title_hash("Ana Vell")))]
    assert conn.execute("SELECT title FROM telegram_dialogs ORDER BY 1").fetchall() == [("Cleo Marsh",), ("Tern Club",)]
    assert conn.execute("SELECT file_name, error, current_chat, report->'owner_guess' FROM imports WHERE id = %s", (first,)).fetchone() == \
        ("(forgotten) (2).json", f"PeerUser(user_id=(an id)) 1{ANA}", None, {"id": "user1", "kind": "direct", "chat": key[ANA]})
    assert _one(conn, "SELECT file_name FROM imports WHERE id = %s", second) == "(forgotten) (an id).zip"
    assert conn.execute("SELECT config, result FROM analysis_runs ORDER BY id LIMIT 1").fetchone() == (
        {"filters": {"exclude": {"chats": hidden}, "group_size_limit": 50}},
        {"error": f"no entity (an id), {cleo}", "errors": [f"no entity (an id), {cleo}", 5], "n": ANA % 7})
    assert _one(conn, "SELECT last_error FROM jobs") == f"no entity (an id), {cleo}"
    assert _one(conn, "SELECT value FROM settings WHERE key = 'filters.exclude'") == {"chats": hidden}

    once = everything()
    _migrate(conn)
    conn.commit()
    assert everything() == once

    # still kept out, in both formats and by a pull
    people = _people(conn)
    _import(conn, _export(tmp_path, ONE_TO_ONE, (BEN, "Ben Orlo"), (dot, "Dot Fenn")))
    root = tmp_path / "ChatExport"
    root.mkdir()
    (root / "messages.html").write_text(_page("Ana Vell", _html(1, "Ana Vell", "hi")))
    svc.import_path(root, cfg.Config.load(conn), tmp_path)
    assert not _pull(conn, telegram, _entity(ANA, "Ana Vell"), histories={ANA: [_msg(1, sid=ANA)]}).min_ids
    assert [name for pid, name in _people(conn)[0] if (pid, name) not in people[0]] == ["Me"]
    assert _one(conn, "SELECT count(*) FROM messages") == 1


@needs_db
def test_the_upgrade_drops_an_empty_stub_whose_hash_is_there_already(conn):
    from tealeaves.privacy import id_key
    _older(conn, ANA)
    hashed = _chat(conn, id_key.plain("telegram", f"chat:{ANA}"), reason="forgotten", deleted=True)
    _chat(conn, ANA, reason="forgotten", deleted=True)
    _migrate(conn)
    assert conn.execute("SELECT id FROM chats").fetchall() == [(hashed,)]
    held = _chat(conn, ANA, reason="excluded", title="Ana Vell")
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, sent_at, body) VALUES (%s, '1', now(), 'hello')", (held,))
    _migrate(conn)
    assert _one(conn, "SELECT count(*) FROM chats") == 2 and _one(conn, "SELECT title FROM chats WHERE id = %s", held) == "Ana Vell"


@needs_db
def test_the_upgrade_leaves_a_file_named_after_someone_else_too(conn):
    _older(conn, ANA)
    _chat(conn, ANA, reason="excluded", title="Ana")
    conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Smithers')")
    conn.execute("INSERT INTO imports (platform, source, file_name) VALUES ('telegram', 'desktop_json', 'Ana Smithers.json')")
    _migrate(conn)
    assert _one(conn, "SELECT file_name FROM imports") == "Ana Smithers.json" and _one(conn, "SELECT title FROM chats") is None


@needs_db
@pytest.mark.parametrize("how", ["nickname", "username", "html", "nobody"])
def test_the_upgrade_leaves_a_file_named_after_someone_elses_other_name(conn, how):
    _older(conn, ANA)
    _chat(conn, ANA, reason="excluded", title="Kit")
    pid = _one(conn, "INSERT INTO persons (display_name, nicknames) VALUES ('Kate Moss', %s) RETURNING id", ["Kit"] if how == "nickname" else [])
    if how in ("username", "html"):
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id, username) VALUES (%s, 'telegram', %s, %s)",
                     (pid, "name:Kit" if how == "html" else "user9", "kit" if how == "username" else None))
    for name in ("Kit.json", "first kit.zip"):  # one word is no name inside another file's
        conn.execute("INSERT INTO imports (platform, source, file_name) VALUES ('telegram', 'desktop_json', %s)", (name,))
    _migrate(conn)
    assert [x[0] for x in conn.execute("SELECT file_name FROM imports ORDER BY id")] == \
        ["(forgotten).json" if how == "nobody" else "Kit.json", "first kit.zip"]


@needs_db
def test_the_last_error_of_a_stopped_upgrade_is_its_own(conn, monkeypatch):
    import psycopg
    monkeypatch.setattr(cfg, "sync_yaml_to_settings", lambda c: c.execute("SELECT 1 / 0"))
    with pytest.raises(psycopg.errors.DivisionByZero):
        db.migrate()


@needs_db
def test_an_error_of_the_upgrade_quotes_no_id(conn):
    import psycopg
    _older(conn, ANA)
    _chat(conn, ANA, reason="forgotten", deleted=True)
    conn.execute("ALTER TABLE chats ADD CONSTRAINT plain_only CHECK (platform_chat_id !~ '^forgotten')")
    with pytest.raises(psycopg.Error) as e:
        _migrate(conn)
    conn.rollback()
    assert "(23514)" in str(e.value) and str(ANA) not in str(e.value) and "forgotten:" not in str(e.value)


@needs_db
@pytest.mark.parametrize("keep_out", [True, False])
def test_a_forgotten_bots_chat_from_before_can_be_deleted_on_its_page(conn, tmp_path, monkeypatch, keep_out):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.privacy import id_key
    monkeypatch.setenv("TEALEAVES__FILTERS__INCLUDE_BOTS", "true")
    _older(conn, BOT)
    id_key.update(conn)
    chat = _chat(conn, BOT, "bot", title="Tide Bot")
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body) VALUES (%s, '1', true, now(), 'hello')", (chat,))
    conn.commit()
    web = TestClient(app)
    assert "Tide Bot" in web.get(f"/chats/{chat}/delete").text
    web.post(f"/chats/{chat}/delete", data={"confirm": "Tide Bot", **({"keep_out": "1"} if keep_out else {})})
    assert _tables_with(conn, str(BOT)) == [] and _tables_with(conn, "Tide Bot") == []
    _import(conn, _export(tmp_path, (BOT, "Tide Bot", "bot_chat", [(BOT, "Tide Bot"), (1, "Me")])))
    assert _one(conn, "SELECT count(*) FROM messages") == 0 and _tables_with(conn, "Tide Bot") == []


@needs_db
def test_a_pull_that_was_cut_off_no_longer_names_its_chat(conn):
    iid = start_import(conn, "telegram", "api", None, None)
    conn.execute("UPDATE imports SET current_chat = '5' WHERE id = %s", (iid,))
    recover_interrupted(conn)
    assert conn.execute("SELECT status, current_chat FROM imports").fetchone() == ("failed", None)


# ---------- #585: no name, title or search in the log ----------

@pytest.fixture
def container_log(capsys):
    """What the container's log gets, with the logging that every command sets up. Returns a function that reads it."""
    hooks = sys.excepthook, threading.excepthook, sys.unraisablehook
    factory, root, out = logging.getLogRecordFactory(), logging.getLogger(), io.StringIO()
    client, uvicorns = logging.getLogger("httpx"), [logging.getLogger(n) for n in ("uvicorn", "uvicorn.error", "uvicorn.access")]
    levels, handler = {lg: lg.level for lg in (root, client, *uvicorns)}, logging.StreamHandler(out)
    logs.setup()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    client.setLevel(logging.WARNING)  # the test's own requests, not the app's

    def read() -> str:
        said = out.getvalue() + "".join(capsys.readouterr())  # uvicorn has handlers of its own
        out.seek(0)
        out.truncate()
        return said
    yield read
    logging.setLogRecordFactory(factory)
    sys.excepthook, threading.excepthook, sys.unraisablehook = hooks
    root.removeHandler(handler)
    for lg, level in levels.items():
        lg.setLevel(level)
    for lg in uvicorns:
        lg.handlers.clear()
        lg.propagate = True


class _Serving:
    """An app behind the real server, as its container runs it."""

    def __init__(self, app, **kw):
        import uvicorn
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", **kw))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        until = time.monotonic() + 20
        while not self.server.started and time.monotonic() < until:
            time.sleep(0.02)
        assert self.server.started
        return self.url

    def __exit__(self, *_):
        self.server.should_exit = True
        self.thread.join(20)


@needs_db
def test_an_import_a_search_and_a_merge_log_no_name(conn, tmp_path, container_log, monkeypatch):
    from tealeaves.api.app import app
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    monkeypatch.setenv("TEALEAVES__IMPORT__INBOX_DIR", str(tmp_path / "inbox"))
    news = (77, "Tidewater News", "public_channel", [(77, "Tidewater News")])
    inbox = tmp_path / "inbox"
    _export(inbox, ONE_TO_ONE, GROUP, news, name="Ana Vell.json")
    svc.scan_inbox(cfg.Config.load(conn))
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE kind = 'direct'"), keep_out=True)
    conn.commit()
    _export(inbox, ONE_TO_ONE, GROUP, news, name="Ana Vell.json")
    (inbox / "Ben Orlo.json").write_text("{nope")
    svc.scan_inbox(cfg.Config.load(conn))
    said = container_log()
    assert "skipping a chat (direct): deleted" in said and "skipping a chat (channel): channel" in said
    assert "importing the JSON file that arrived" in said and "import of the JSON file that arrived" in said

    monkeypatch.undo()
    from tealeaves.api import signin
    monkeypatch.setattr(signin, "lookup", lambda token: ({"id": 0, "provider": "builtin", "username": "admin",
                                                          "access": "admin", "session_id": 0}, False))
    ana, ben = [_one(conn, "SELECT id FROM persons WHERE display_name = %s", n) for n in ("Ana Vell", "Ben Orlo")]
    keep, gone = people_merge.which_stays(conn, ana, ben)
    conn.commit()
    with _Serving(app) as url, httpx.Client(base_url=url, follow_redirects=True, trust_env=False) as web:
        assert web.get("/people", params={"q": "Ana Vell"}).status_code == 200
        assert web.get("/chats", params={"q": "Quill Club"}).status_code == 200
        merged = web.post(f"/people/{ana}/merge/{ben}", data={"name": "Ana Vell"}, headers={"Origin": url})
        assert "Merged into Ana Vell." in merged.text and "Ana" in str(merged.url)
    said += (served := container_log())
    assert '"GET /people HTTP/1.1" 200' in served and f'"POST /people/{ana}/merge/{ben} HTTP/1.1" 303' in served
    assert f'"GET /people/{keep} HTTP/1.1" 200' in served and gone
    for name in ("Ana", "Vell", "Ben", "Orlo", "Quill", "Tidewater"):
        assert name not in said, name


@needs_db
def test_a_pull_that_has_to_wait_logs_no_title(conn, telegram, container_log, monkeypatch):  # noqa: F811
    async def at_once(conn, seconds):
        pass
    monkeypatch.setattr(ta, "_wait_out_flood", at_once)
    telegram(FakeTelegram([_entity(ANA, "Ana Vell")], {ANA: [_msg(i, sid=ANA) for i in range(1, 5)]}, flood_on=ANA))
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    said = container_log()
    assert "FloodWait 5s on a chat (direct); sleeping" in said and "Vell" not in said


@needs_db
@pytest.mark.parametrize("which", ["names", "mcp"])
def test_the_other_servers_log_no_query_either(conn, container_log, which):
    from tealeaves.mcp_server import server
    from tealeaves.privacy import names
    with _Serving(names.build_app(None, "none") if which == "names" else server.build_app()) as url:
        httpx.get(f"{url}/{'health' if which == 'names' else 'mcp'}?q=Ana+Vell", trust_env=False)
    said = container_log()
    assert f'"GET /{"health" if which == "names" else "mcp"} HTTP/1.1"' in said
    assert "Vell" not in said


def test_an_error_in_the_log_has_its_kind_and_place_but_not_its_message(container_log):
    """A database error quotes the row, and the web server logs what a page didn't catch."""
    def fails(cause):
        try:
            raise KeyError("Ana " + "Vell")
        except KeyError as e:
            if cause:
                raise ValueError("Ben " + "Orlo") from e
            raise ValueError("Ben " + "Orlo")

    for cause in (True, False):
        try:
            fails(cause)
        except ValueError as e:
            logging.getLogger("uvicorn.error").error("Exception in ASGI application\n", exc_info=e)
            logging.getLogger("uvicorn.error").error("several", exc_info=ExceptionGroup("Ana " + "Vell", [e]))
    said = container_log()
    assert "Exception in ASGI application" in said and "in fails" in said and "ExceptionGroup" in said
    assert "\nKeyError\n\nThe above exception was the direct cause" in said
    assert "\nKeyError\n\nDuring handling of the above exception" in said and "\nValueError\n" in said
    assert "Ana Vell" not in said and "Ben Orlo" not in said


def test_an_export_that_is_gone_has_no_name_in_the_log_either(tmp_path):
    assert svc._called(tmp_path / "Ana Vell.json") == "an export that is gone or can't be looked at"
    assert svc._called(tmp_path).startswith("the folder that arrived 20")
    assert svc._called(_zip(tmp_path / "Ana Vell.zip", {})).startswith("the zip that arrived 20")


def test_what_asyncio_a_thread_and_telethon_log_quotes_nothing(container_log):
    async def fails():
        raise ValueError("Ana " + "Vell")

    async def main():
        task = asyncio.ensure_future(fails())
        await asyncio.sleep(0.01)
        del task
        gc.collect()
        asyncio.get_running_loop().call_soon(lambda who: 1 / 0, "Ana " + "Vell")
        await asyncio.sleep(0.01)
    asyncio.run(main())
    thread = threading.Thread(target=lambda: asyncio.run(fails()), name="reader")
    thread.start()
    thread.join()

    class Odd:
        def __del__(self):
            raise ValueError("Ana " + "Vell")
    Odd()
    gc.collect()
    telethon = logging.getLogger("telethon.client.updates")
    telethon.info("Got difference for channel %d updates", CLUB)
    telethon.warning("No access_hash in cache for channel %s, will not catch up", CLUB)
    said = container_log()
    assert "Task exception was never retrieved" in said and "Exception in callback" in said and "ZeroDivisionError" in said
    assert "Exception that nothing could catch:" in said and "Exception in thread reader:" in said and "\nValueError\n" in said
    assert "No access_hash in cache for channel %s" in said and "Got difference" not in said
    assert str(CLUB) not in said and "Ana Vell" not in said

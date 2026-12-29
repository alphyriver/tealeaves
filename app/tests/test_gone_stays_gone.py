"""What is deleted or forgotten stays gone: nobody is made for a chat that isn't stored (#583), Forget leaves no plain id
of the person in any table (#584), and the log has no name, title or search (#585). Invented names and ids.

Needs DATABASE_URL (see conftest.py); the tests of the log's format alone don't.
"""
import asyncio
import io
import json
import logging
import os
import socket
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


@needs_db
def test_a_stub_from_before_with_the_plain_id_is_left_and_still_known(conn, tmp_path, telegram):  # noqa: F811
    """Older versions left the id; those rows need the owner's OK, so nothing changes them."""
    person = _one(conn, "INSERT INTO persons (display_name, excluded, forgotten_at) VALUES ('Forgotten person', true, now()) RETURNING id")
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                 (person, forget.suppression_key("telegram", f"user{ANA}")))
    conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, excluded, skipped_reason, deleted_at)
                    VALUES ('telegram', %s, 'direct', true, 'forgotten', now())""", (str(ANA),))
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind) VALUES (%s, 'direct')", (str(ANA),))
    conn.commit()
    rows = "SELECT to_jsonb(t) FROM {} t"
    before = [conn.execute(rows.format(t)).fetchall() for t in ("chats", "telegram_dialogs")]
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    assert not _pull(conn, telegram, _entity(ANA, "Ana Vell"), histories={ANA: [_msg(1, sid=ANA)]}).min_ids
    assert [conn.execute(rows.format(t)).fetchall() for t in ("chats", "telegram_dialogs")] == before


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

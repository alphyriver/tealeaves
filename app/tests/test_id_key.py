"""The ids of the people you forgot are kept under a key made from pseudonym.key (#596): what an earlier version left is put
under it, and without it nothing is imported and nobody is forgotten. Invented names and ids. Needs DATABASE_URL."""
import asyncio
import json
import os
import re

import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from test_cov_api_import import FakeTelegram, secrets, telegram  # noqa: F401  (fixtures)
from test_cov_html_import import _msg as _html, _page
from test_cov_importer_service import _zip
from test_gone_stays_gone import ANA, BEN, CLUB, GROUP, ONE_TO_ONE, _entity, _export, _import, _one, _pull

from tealeaves import config as cfg, db, importer_service as svc, runs, telegram_account as tg
from tealeaves.importers import telegram_api as ta, telegram_desktop, telegram_html
from tealeaves.privacy import forget, id_key

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

KEYED = re.compile(r"forgotten:[0-9a-f]{12}:[0-9a-f]{64}")


@pytest.fixture()
def keys(tmp_path, monkeypatch):
    """The secrets folder of this test: put(None) takes the key away, put() makes another one and gives it back."""
    folder = tmp_path / "keys"
    folder.mkdir()
    monkeypatch.setenv("SECRETS_DIR", str(folder))

    def put(value=""):
        value = Fernet.generate_key().decode() if value == "" else value
        (folder / "pseudonym.key").unlink(missing_ok=True)
        if value is not None:
            (folder / "pseudonym.key").write_text(value)
        return value
    put.folder = folder
    put()
    return put


@pytest.fixture()
def as_0_13(monkeypatch):
    """Do something as 0.13.0 did it: with the hash alone, and with no check."""
    def run(step):
        with monkeypatch.context() as m:
            m.setattr(id_key, "hide", id_key.plain)
            m.setattr(id_key, "ready", lambda conn: None)
            m.setattr(id_key, "trouble", lambda conn: None)
            return step()
    return run


def _person(conn, name="Ana Vell"):
    return _one(conn, "SELECT id FROM persons WHERE display_name = %s", name)


def _forget(conn, name="Ana Vell"):
    forget.forget(conn, _person(conn, name))
    conn.commit()


def _everywhere(conn) -> str:
    """Every row of every table, as text."""
    tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")]
    out = "\n".join(f"{t}: {r[0]}" for t in tables for r in conn.execute(f'SELECT row_to_json(t)::text FROM "{t}" t'))
    conn.commit()
    return out


def _rows(conn) -> list[str]:
    """Every row with an id of someone forgotten in it."""
    return [line for line in _everywhere(conn).splitlines() if "forgotten:" in line]


def _nobody_is_back(conn):
    assert _person(conn) is None
    assert _one(conn, "SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'direct' AND m.body LIKE 'line%%'") == 0
    assert _one(conn, "SELECT count(*) FROM persons WHERE forgotten_at IS NOT NULL") == 1


def _five_places(conn, tmp_path, as_0_13, monkeypatch):
    """Someone forgotten with 0.13.0, whose hash is in each of the five places that can have one."""
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    (tmp_path / "config.yaml").write_text(f"filters:\n  exclude:\n    chats: ['{ANA}', '77']\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    cfg.sync_yaml_to_settings(conn)
    conf = {"filters": {"exclude": {"chats": [str(ANA), "77"]}, "history_from": None}, "analysis": {"session_gap_hours": 3}}
    conn.execute("INSERT INTO analysis_runs (kind, code_version, config_hash, config) VALUES ('rollups', 'x', %s, %s)", (runs.config_hash(conf), json.dumps(conf)))
    for guess in ({"id": f"user{ANA}", "name": "Ana Vell", "chat": "77", "kind": "direct"}, {"id": "user9", "name": "Zed", "chat": str(ANA), "kind": "direct"}):
        conn.execute("INSERT INTO imports (platform, source, status, report) VALUES ('telegram', 'desktop_json', 'done', %s)", (json.dumps({"owner_guess": guess}),))
    conn.commit()
    as_0_13(lambda: _forget(conn))
    found = {line.split(":")[0] for line in _everywhere(conn).splitlines() if id_key.PLAIN.search(line)}
    assert found == {"handles", "chats", "settings", "analysis_runs", "imports"}


def test_what_an_earlier_version_left_is_put_under_the_key(conn, tmp_path, keys, as_0_13, monkeypatch):
    _five_places(conn, tmp_path, as_0_13, monkeypatch)
    db.migrate()
    now = _everywhere(conn)
    assert not id_key.PLAIN.search(now)
    assert {line.split(":")[0] for line in now.splitlines() if KEYED.search(line)} == {"handles", "chats", "settings", "analysis_runs", "imports"}
    assert str(ANA) not in now
    stored, conf = conn.execute("SELECT config_hash, config FROM analysis_runs").fetchone()
    assert stored == runs.config_hash(conf) and conf["filters"]["exclude"]["chats"][1] == "77"
    assert id_key.trouble(conn) is None
    conn.commit()
    db.migrate()
    assert _everywhere(conn) == now
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _nobody_is_back(conn)


@pytest.mark.parametrize("stops_at", ["chats", "settings", "analysis_runs", "imports"])
def test_an_update_that_stops_halfway_changes_nothing_and_is_done_at_the_next_start(conn, tmp_path, keys, as_0_13, monkeypatch, stops_at):
    _five_places(conn, tmp_path, as_0_13, monkeypatch)
    before = _rows(conn)
    conn.execute(f"""CREATE FUNCTION pg_temp_stop() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'the disk is full'; END $$;
                     CREATE TRIGGER stop BEFORE UPDATE ON {stops_at} FOR EACH ROW WHEN (NEW::text LIKE '%forgotten:%:%') EXECUTE FUNCTION pg_temp_stop()""")
    conn.commit()
    try:
        db.migrate()  # the app starts all the same
        assert _rows(conn) == before
        assert id_key.trouble(conn).why == id_key.NOT_YET
        conn.commit()
        with pytest.raises(id_key.CantTell):
            _import(conn, _export(tmp_path, ONE_TO_ONE))
        conn.rollback()
    finally:
        conn.execute(f"DROP TRIGGER stop ON {stops_at}; DROP FUNCTION pg_temp_stop()")
        conn.commit()
    db.migrate()
    assert not id_key.PLAIN.search(_everywhere(conn))


def _as_html(conn, tmp_path):
    folder = tmp_path / "html"
    folder.mkdir()
    (folder / "messages.html").write_text(_page("Ana Vell", _html(1, "Ana Vell", "line 1") + _html(2, "Me", "line 2")))
    return lambda: telegram_html.import_dir(conn, folder, cfg.Config.load(conn))


@pytest.mark.parametrize("before", [False, True], ids=["forgotten now", "forgotten with 0.13.0"])
@pytest.mark.parametrize("how", ["json", "zip", "html", "pull"])
def test_no_import_brings_anyone_back(conn, tmp_path, secrets, telegram, as_0_13, how, before):  # noqa: F811
    c = cfg.Config.load(conn)
    if how == "html":
        cfg.set_ui_setting(conn, "me.names", ["Me"])
        conn.commit()
        bring = _as_html(conn, tmp_path)
        bring()
    else:
        _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))

        def bring():
            if how == "json":
                return _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
            if how == "zip":
                return svc.import_path(_zip(tmp_path / "export.zip", {"result.json": _export(tmp_path, ONE_TO_ONE, GROUP).read_text()}), c, tmp_path / "work")
            return _pull(conn, telegram, _entity(ANA, "Ana"), _entity(CLUB))
    conn.commit()
    if before:
        as_0_13(lambda: _forget(conn))
        db.migrate()
    else:
        _forget(conn)
    conn.execute("UPDATE imports SET file_hash = NULL")
    conn.commit()
    bring()
    conn.commit()
    _nobody_is_back(conn)
    assert not id_key.PLAIN.search(_everywhere(conn))


WRONG = {"missing": (None, id_key.NO_KEY), "empty": (" \n", id_key.NO_KEY), "cut short": ("c2hvcnQ=", id_key.NO_KEY), "another": ("", id_key.OTHER_KEY)}


@pytest.mark.parametrize("wrong", WRONG)
def test_with_another_key_or_none_nothing_is_imported_until_it_is_back(conn, tmp_path, keys, monkeypatch, wrong):
    value, why = WRONG[wrong]
    right = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    before = _everywhere(conn)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    _export(inbox, ONE_TO_ONE)
    monkeypatch.setenv("TEALEAVES__IMPORT__INBOX_DIR", str(inbox))
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    keys(value)
    _round(monkeypatch)
    assert [p.name for p in inbox.iterdir()] == ["result.json"]  # it waits, and isn't a failed one
    assert cfg.get_state(conn, id_key.PAUSED) == {"why": why, "people": 1}
    conn.execute("DELETE FROM settings WHERE key = %s", ("state." + id_key.PAUSED,))
    conn.commit()
    assert _everywhere(conn) == before
    with pytest.raises(id_key.CantTell):
        _import(conn, _export(tmp_path, ONE_TO_ONE))
    conn.rollback()
    conn.execute("DELETE FROM imports WHERE status = 'failed'")
    conn.commit()
    keys(right)
    _round(monkeypatch)
    assert cfg.get_state(conn, id_key.PAUSED) is None
    assert not (inbox / "result.json").exists() and len(list((inbox / "done").iterdir())) == 1
    _nobody_is_back(conn)


class _Stop(BaseException):
    pass


def _round(monkeypatch):
    """One round of the importer, without the start before it."""
    def stop(seconds):
        raise _Stop
    with monkeypatch.context() as m:
        m.setattr(svc, "_idle", stop)
        m.setattr(svc, "_housekeep_photos", lambda c: None)
        m.setattr(svc.signal, "signal", lambda *a: None)
        m.setattr(svc.db, "migrate", lambda: [])
        with pytest.raises(_Stop):
            svc.main()


def test_a_pull_asks_telegram_for_nothing_while_the_key_is_wrong(conn, tmp_path, secrets, telegram, monkeypatch):  # noqa: F811
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    (secrets / "pseudonym.key").write_text(Fernet.generate_key().decode())
    fake = telegram(FakeTelegram([], {}))
    monkeypatch.setattr(ta, "load_session", lambda conn: pytest.fail("Telegram was asked"))
    with pytest.raises(id_key.CantTell):
        asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    conn.rollback()
    svc.request_pull(conn)
    conn.commit()
    _round(monkeypatch)
    assert svc.pull_requested() is not None  # it is still to come
    monkeypatch.setattr(tg, "logged_in_session", lambda conn: "a session")
    with pytest.raises(tg.LoginError, match="can't tell who you forgot"):
        asyncio.run(tg.refresh_dialogs(conn, lambda session: fake))


def test_where_nobody_was_forgotten_nothing_asks_for_the_key(conn, tmp_path, keys):
    keys(None)
    assert id_key.trouble(conn) is None and id_key.for_pages(conn) is None
    assert _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))["status"] == "done"
    assert id_key.note_paused(conn) is None


def test_someone_forgotten_during_an_import_with_another_key_stops_it(conn, tmp_path, keys, monkeypatch):
    """The first person ever forgotten: as the import began, nothing was under any key."""
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    real, n = telegram_desktop.write_chats.__globals__["forgotten_ids"], []

    def forgotten_ids(c):
        n.append(1)
        if len(n) == 2:  # before its first chat
            _forget(c)
            keys()
        return real(c)
    monkeypatch.setitem(telegram_desktop.write_chats.__globals__, "forgotten_ids", forgotten_ids)
    with pytest.raises(id_key.CantTell):
        _import(conn, _export(tmp_path, ONE_TO_ONE))
    conn.rollback()
    _nobody_is_back(conn)


@pytest.mark.parametrize("value", [None, ""], ids=["no key", "another key"])
def test_forget_deletes_nothing_without_the_right_key(conn, tmp_path, keys, value):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys(value)
    before = _everywhere(conn)
    from tealeaves.api.app import app
    ben = _person(conn, "Ben Orlo")
    conn.commit()
    r = TestClient(app).post(f"/people/{ben}/forget", data={"confirm": "forget"}, follow_redirects=False)
    assert r.status_code == 303 and "Nobody+can+be+forgotten+now" in r.headers["location"]
    assert _everywhere(conn) == before


def test_the_first_person_isnt_forgotten_without_a_key(conn, tmp_path, keys):
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    keys(None)
    with pytest.raises(id_key.CantTell, match="missing"):
        forget.forget(conn, _person(conn))


def test_a_plain_hash_isnt_put_under_a_key_that_others_arent_under(conn, tmp_path, keys, as_0_13):
    """Or no single key could read them all."""
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    as_0_13(lambda: _forget(conn, "Ben Orlo"))
    first = (keys.folder / "pseudonym.key").read_text()
    keys()
    before = _rows(conn)
    db.migrate()
    assert id_key.trouble(conn).why == id_key.OTHER_KEY and _rows(conn) == before
    keys(first)
    db.migrate()
    assert id_key.trouble(conn) is None


def test_a_list_in_config_yaml_is_left_as_it_is_while_the_key_is_wrong(conn, tmp_path, keys, monkeypatch):
    """Nothing says then which of its ids are to be hashed."""
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    (tmp_path / "config.yaml").write_text(f"filters:\n  exclude:\n    chats: [{ANA}, 77]\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    _forget(conn)
    cfg.sync_yaml_to_settings(conn)
    conn.commit()
    kept = _one(conn, "SELECT value FROM settings WHERE key = 'filters.exclude'")
    assert KEYED.fullmatch(kept["chats"][0]) and kept["chats"][1] == 77
    keys()
    cfg.sync_yaml_to_settings(conn)
    runs.start(conn, "rollups", cfg.Config.load(conn))
    conn.commit()
    assert _one(conn, "SELECT value FROM settings WHERE key = 'filters.exclude'") == kept
    assert str(ANA) not in _everywhere(conn)


TABLES = {"chats": "INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', '5', 'direct')",
          "handles": "INSERT INTO handles (person_id, platform, platform_user_id) SELECT id, 'telegram', 'user5' FROM persons LIMIT 1",
          "imports": "INSERT INTO imports (platform, source) VALUES ('telegram', 'desktop_json')",
          "telegram_dialogs": "INSERT INTO telegram_dialogs (platform_chat_id, kind) VALUES ('5', 'direct')"}


@pytest.mark.parametrize("table", TABLES)
def test_an_older_version_can_add_nothing_once_an_id_is_under_the_key(conn, tmp_path, keys, table):
    """It would look for the plain hash, find nobody, and bring them back."""
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    with psycopg.connect(db.dsn()) as older:
        older.execute(TABLES[table])
        older.rollback()
    _forget(conn)
    with psycopg.connect(db.dsn()) as older, pytest.raises(psycopg.errors.RaiseException, match="does not know"):
        older.execute(TABLES[table])
    conn.execute(TABLES[table])
    conn.rollback()


def test_the_connection_keeps_the_options_of_an_address_of_your_own(conn, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", psycopg.conninfo.make_conninfo(db.dsn(), options="-c statement_timeout=1234"))
    with db.connect() as c:
        assert c.execute("SELECT current_setting('statement_timeout'), current_setting('tealeaves.forgotten_ids')").fetchone() == ("1234ms", "keyed")


def _text(path):
    from tealeaves.api.app import app
    r = TestClient(app).get(path)
    assert r.status_code == 200
    return " ".join(re.sub(r"<[^>]+>", " ", r.text).replace("&#39;", "'").split())


@pytest.mark.parametrize("path", ["/import", "/status"])
def test_the_pages_say_why_imports_are_paused_and_what_to_do(conn, tmp_path, keys, path):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    assert "Imports are paused" not in _text(path)
    right = (keys.folder / "pseudonym.key").read_text()
    keys()
    page = _text(path)
    assert "Imports are paused, because tealeaves can't tell who you forgot. The ids of 1 person you forgot were saved with a different pseudonym.key. Put the earlier key back." in page
    assert "docker compose restart api mcp worker importer" in page
    keys(None)
    assert "There is no pseudonym.key that works" in _text(path)
    # The web app has the key and the importer doesn't, as with the compose file of 0.13.0
    id_key.note_paused(conn)
    conn.commit()
    keys(right)
    page = _text(path)
    assert "The import service can't read pseudonym.key" in page and "docs/install/updating.md" in page and "restart api mcp" not in page
    id_key.note_paused(conn)
    conn.commit()
    assert "Imports are paused" not in _text(path)


def test_the_log_names_nobody(conn, tmp_path, keys, as_0_13, monkeypatch, caplog):
    _five_places(conn, tmp_path, as_0_13, monkeypatch)
    caplog.clear()
    caplog.set_level("INFO")
    db.migrate()
    keys()
    id_key.note_paused(conn)
    said = caplog.text
    assert "under a key now" in said and "nothing is imported" in said
    assert not any(x in said for x in ("Ana", str(ANA), "forgotten:"))


def test_ben_is_still_here(conn, tmp_path, keys):
    """Only those you forgot are recognised."""
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP, (BEN, "Ben Orlo")))
    assert _one(conn, "SELECT count(*) FROM messages m JOIN persons p ON p.id = m.sender_person_id WHERE p.display_name = 'Ben Orlo'") == 2

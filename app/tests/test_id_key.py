"""The ids of the people you forgot are kept under a key made from pseudonym.key (#596): what an earlier version left is put
under it, and without it nothing is imported and nobody is forgotten. Invented names and ids. Needs DATABASE_URL."""
import asyncio
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from test_cov_api_import import _msg, FakeTelegram, secrets, telegram  # noqa: F401  (fixtures)
from test_cov_html_import import _msg as _html, _page
from test_cov_importer_service import _zip
from test_gone_stays_gone import ANA, BEN, CLUB, GROUP, ONE_TO_ONE, _entity, _export, _import, _json_chat, _one, _pull

from tealeaves import chats as chat_store, config as cfg, db, importer_service as svc, runs, telegram_account as tg
from tealeaves.importers import common, telegram_api as ta, telegram_desktop, telegram_html
from tealeaves.privacy import forget, id_key

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

LONGER = (*GROUP[:3], [*GROUP[3], (ANA, "Ana Vell"), (BEN, "Ben Orlo")])   # the group, exported later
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


def _nobody_is_back(conn, times=1):
    assert _person(conn) is None
    assert _one(conn, "SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'direct' AND m.body LIKE 'line%%'") == 0
    assert _one(conn, "SELECT count(*) FROM persons WHERE forgotten_at IS NOT NULL") == times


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


def test_a_runs_fingerprint_is_that_of_its_settings_after_forget(conn, tmp_path, keys):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    conf = {"filters": {"exclude": {"chats": [str(ANA), "77"]}}}
    conn.execute("INSERT INTO analysis_runs (kind, code_version, config_hash, config) VALUES ('rollups', 'x', %s, %s)", (runs.config_hash(conf), json.dumps(conf)))
    _forget(conn)
    stored, now = conn.execute("SELECT config_hash, config FROM analysis_runs").fetchone()
    assert KEYED.search(json.dumps(now)) and stored == runs.config_hash(now) != runs.config_hash(conf)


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
    assert cfg.get_state(conn, id_key.PAUSED) .items() >= {"why": why, "people": 1}.items()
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
    real, n = chat_store.hold_people, []

    def hold_people(c, **k):
        n.append(1)
        if len(n) == 3:  # before its first chat
            with db.connect() as web:
                _forget(web)
            keys()
        return real(c, **k)
    monkeypatch.setattr(chat_store, "hold_people", hold_people)
    with pytest.raises(id_key.CantTell):
        _import(conn, _export(tmp_path, ONE_TO_ONE))
    assert len(n) >= 3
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


def test_an_update_waits_for_the_chat_that_an_import_is_storing(conn, tmp_path, keys):
    """The import that still runs has the chat's row and adds a person's id after it. The migration locks those tables the other way round."""
    for table in TABLES:
        conn.execute(f"DROP TRIGGER {table}_forgotten_ids ON {table}")
    conn.execute("DROP FUNCTION forgotten_ids_are_known")
    conn.execute("DELETE FROM schema_migrations WHERE name LIKE '071%'")
    ana = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Vell') RETURNING id").fetchone()[0]
    conn.commit()
    chat_store.hold_people(conn)
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', '900', 'group')")
    with ThreadPoolExecutor(1) as pool:
        update = pool.submit(db.migrate)
        with db.connect(autocommit=True) as look:
            for _ in range(100):
                if look.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone()[0]:
                    break
                time.sleep(0.05)
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user900')", (ana,))
        conn.commit()
        assert update.result(30) == ["071_forgotten_ids_key.sql"]


@pytest.mark.parametrize("how", ["address", "environment"])
def test_the_connection_keeps_the_options_of_your_own(conn, monkeypatch, how):
    if how == "address":
        monkeypatch.setenv("DATABASE_URL", psycopg.conninfo.make_conninfo(db.dsn(), options="-c statement_timeout=1234"))
    else:
        monkeypatch.setenv("PGOPTIONS", "-c statement_timeout=1234")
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


def _keep_a_name(conn):
    """A name found in a message, saved with the key that is there now."""
    f = Fernet((cfg.read_secret("pseudonym.key")).encode())
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) VALUES ('person', %s, 'x', 'Person_9', 'presidio')", (f.encrypt(b"Odalys Brem"),))
    conn.commit()


@pytest.mark.parametrize("forgotten", ["before", "never"])
def test_a_key_that_isnt_this_databases_takes_no_ids(conn, tmp_path, keys, as_0_13, forgotten):
    """As after a restore without your copy of the key: a new one was made. With the ids under it, none would fit once yours is back."""
    right = (keys.folder / "pseudonym.key").read_text()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _keep_a_name(conn)
    if forgotten == "before":
        as_0_13(lambda: _forget(conn))
    keys()
    db.migrate()
    if forgotten == "before":
        assert id_key.trouble(conn) == id_key.Trouble(id_key.NAMES, 1)
        page = _text("/import")
        assert "Put the earlier key back. If it is gone, retire those names on Names found" in page and "See Names found" in page
        assert id_key.PLAIN.search(_everywhere(conn))
    else:
        assert id_key.trouble(conn) is None
        before = _everywhere(conn)
        with pytest.raises(id_key.CantTell, match="names"):
            _forget(conn)
        conn.rollback()
        assert _everywhere(conn) == before
    keys(right)
    db.migrate()
    if forgotten == "never":
        _forget(conn)
    assert id_key.trouble(conn) is None
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _nobody_is_back(conn)


def test_once_you_retired_the_names_of_a_lost_key_the_new_one_takes_the_ids(conn, tmp_path, keys, as_0_13):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _keep_a_name(conn)
    as_0_13(lambda: _forget(conn))
    keys()
    db.migrate()
    conn.execute("UPDATE pseudonyms SET retired_at = now()")
    conn.commit()
    db.migrate()
    assert id_key.trouble(conn) is None
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _nobody_is_back(conn)


@pytest.mark.parametrize("why, where", [(None, "Requests, Names found"), ("names", "Requests, Names found"), ("other", "Import says")])
def test_a_forget_that_cant_be_done_says_where_the_steps_are(conn, tmp_path, keys, why, where):
    from urllib.parse import unquote_plus

    from tealeaves.api.app import app
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP, (BEN, "Ben Orlo")))
    if why == "names":
        _keep_a_name(conn)
    if why == "other":
        _forget(conn, "Ben Orlo")
    keys(None if why is None else "")
    r = TestClient(app).post(f"/people/{_person(conn)}/forget", data={"confirm": "forget"}, follow_redirects=False)
    assert where in unquote_plus(r.headers["location"]) and "nothing was deleted" in unquote_plus(r.headers["location"])
    page = _text("/import" if why == "other" else "/requests/names")
    assert "docker compose restart api mcp worker importer" in page
    assert _person(conn)


@pytest.mark.parametrize("to", ["", None])
@pytest.mark.parametrize("at", [1, 2, 3])
def test_a_key_that_changes_during_an_import_brings_nobody_back(conn, tmp_path, keys, monkeypatch, to, at):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    real, n = chat_store.hold, []

    def hold(*a, **k):
        n.append(1)
        if len(n) == at:
            keys(to)
        return real(*a, **k)
    monkeypatch.setattr(chat_store, "hold", hold)
    try:
        _import(conn, _export(tmp_path, (BEN, "Ben Orlo"), ONE_TO_ONE, GROUP))
    except id_key.CantTell:
        conn.rollback()
    assert len(n) >= at
    assert _person(conn) is None and str(ANA) not in _everywhere(conn)


@pytest.mark.parametrize("pulls", [True, False])
def test_someone_forgotten_during_a_pull_isnt_listed_by_an_importer_without_the_key(conn, tmp_path, secrets, telegram, monkeypatch, pulls):  # noqa: F811
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    key = secrets / "pseudonym.key"
    was = key.read_text()
    key.unlink()
    fake = FakeTelegram([_entity(BEN, "Ben"), _entity(ANA, "Ana Vell")], {BEN: [_msg(1, sid=BEN)]})
    telegram(fake)
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "ask")
    conn.commit()
    real = tg.record_dialog

    def record(c, pid, *a):
        if pid == str(ANA):  # meanwhile, in the web app
            key.write_text(was)
            with db.connect() as web:
                _forget(web)
            key.unlink()
        return real(c, pid, *a)
    monkeypatch.setattr(tg, "record_dialog", record)
    monkeypatch.setattr(tg, "logged_in_session", lambda conn: "s")
    with pytest.raises(id_key.CantTell if pulls else tg.LoginError):
        asyncio.run(ta.pull(conn, cfg.Config.load(conn)) if pulls else tg.refresh_dialogs(conn, lambda session: _Listing(fake)))
    conn.rollback()
    assert [r[0] for r in conn.execute("SELECT platform_chat_id FROM telegram_dialogs")] == [str(BEN)]


class _Listing:
    """What refresh_dialogs asks of Telegram."""
    def __init__(self, fake):
        self.fake = fake

    async def connect(self):
        pass

    disconnect = connect

    async def iter_dialogs(self):
        for ent in self.fake.dialogs:
            yield type("Dialog", (), {"entity": ent, "date": None})()


def _annas_own(path, named=True):
    """An export that the one you forgot made of their own account."""
    who = {"personal_information": {"user_id": ANA, "first_name": "Ana", "last_name": "Vell", "username": "anavell"}} if named else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**who, "chats": {"list": [_json_chat(BEN, "Ben Orlo", senders=[(BEN, "Ben Orlo"), (ANA, "Ana Vell")])]}}))
    return path


def _nothing_kept_of_her(conn):
    now = _everywhere(conn)
    assert not any(x in now for x in ("Ana", "anavell", str(ANA)))


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("when", ["before", "while it is read"])
def test_an_upload_waits_in_the_inbox_when_the_key_goes_after_the_rounds_look(conn, tmp_path, keys, monkeypatch, named, when):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    conn.execute("DELETE FROM handles WHERE platform_user_id = 'user1'")  # or her export could be told to be another's
    conn.commit()
    right = (keys.folder / "pseudonym.key").read_text()
    inbox = tmp_path / "inbox"
    monkeypatch.setenv("TEALEAVES__IMPORT__INBOX_DIR", str(inbox))
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    files = [_annas_own(inbox / "one" / "result.json", named).parent, _annas_own(inbox / "two" / "result.json").parent]
    if when == "before":
        keys(None)
    else:
        real = telegram_desktop.parse_export
        monkeypatch.setattr(telegram_desktop, "parse_export", lambda *a, **k: (keys(None), real(*a, **k))[1])
    c = cfg.Config.load(conn)
    assert svc.scan_inbox(c) == []
    assert all(f.exists() for f in files) and not list((inbox / "failed").iterdir()) and not list((inbox / "done").iterdir())
    if named:
        conn.execute("DELETE FROM own_names WHERE user_id <> %s", (ANA,))
    _nothing_kept_of_her(conn)
    monkeypatch.undo()
    keys(right)
    monkeypatch.setenv("SECRETS_DIR", str(keys.folder))
    monkeypatch.setenv("TEALEAVES__IMPORT__INBOX_DIR", str(inbox))
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    assert [r["status"] for r in svc.scan_inbox(c)][:1] == ["done"]
    assert not any(f.exists() for f in files)
    _nothing_kept_of_her(conn)


def test_the_start_takes_no_name_from_done_while_it_cant_tell(conn, tmp_path, keys):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    _annas_own(tmp_path / "inbox" / "done" / "a.json")
    right = (keys.folder / "pseudonym.key").read_text()
    keys(None)
    svc.names_in_read_exports(conn, tmp_path / "inbox")
    _nothing_kept_of_her(conn)
    assert not cfg.get_state(conn, svc.OWN_NAMES_READ)
    keys(right)
    svc.names_in_read_exports(conn, tmp_path / "inbox")
    assert cfg.get_state(conn, svc.OWN_NAMES_READ)
    _nothing_kept_of_her(conn)


def test_what_the_importer_said_is_over_once_the_key_is_right_or_it_was_long_ago(conn, tmp_path, keys, monkeypatch):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    right = (keys.folder / "pseudonym.key").read_text()
    other = keys()
    id_key.note_paused(conn)
    conn.commit()
    keys(right)
    assert "The import service still has an earlier pseudonym.key" in _text("/import")
    assert "nobody else can be forgotten" not in _text("/import")
    conn.execute("UPDATE settings SET value = jsonb_set(value, '{until}', '\"2026-01-01T00:00:00+00:00\"') WHERE key LIKE '%imports_paused'")
    conn.commit()
    assert "Imports are paused" not in _text("/import")  # the importer hasn't run since, or a backup brought it
    as_it_was = cfg.get_state(conn, id_key.PAUSED)
    assert as_it_was["mark"] == id_key.mark(id_key.hashlib.sha256(id_key.LABEL + id_key.base64.urlsafe_b64decode(other)).digest())


def test_an_update_that_goes_on_failing_is_said_once(conn, tmp_path, keys, as_0_13, monkeypatch, caplog):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    as_0_13(lambda: _forget(conn))

    def stops(conn):
        raise OSError("the disk is full")
    with monkeypatch.context() as m:
        m.setattr(id_key, "update", stops)
        for _ in range(3):
            assert id_key.note_paused(conn).why == id_key.NOT_YET
    assert caplog.text.count("couldn't be put under their key") == 1
    assert id_key.note_paused(conn) is None


def test_a_name_saved_with_the_newer_key_is_retired_to_go_on_with_the_earlier_one(conn, tmp_path, keys, as_0_13):
    """The steps to put a key back, where a check found a name meanwhile."""
    from tealeaves.api.app import app
    right = (keys.folder / "pseudonym.key").read_text()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    as_0_13(lambda: _forget(conn))
    keys()
    _keep_a_name(conn)
    keys(right)
    db.migrate()
    assert "retire those names on Names found" in _text("/status")
    TestClient(app).post("/requests/names/unreadable")
    assert id_key.note_paused(conn) is None
    conn.commit()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _nobody_is_back(conn)


def test_a_forget_goes_by_the_key_that_is_there_once_it_begins(conn, tmp_path, keys, monkeypatch):
    """It can wait for an import first, and for each chat after that."""
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _keep_a_name(conn)
    right = (keys.folder / "pseudonym.key").read_text()
    keys()
    wait, hold = chat_store.hold_people, chat_store.hold
    monkeypatch.setattr(chat_store, "hold_people", lambda *a, **k: (keys(right), wait(*a, **k))[1])
    monkeypatch.setattr(chat_store, "hold", lambda *a, **k: (keys(), hold(*a, **k))[1])
    _forget(conn)
    monkeypatch.undo()
    monkeypatch.setenv("SECRETS_DIR", str(keys.folder))
    keys(right)
    assert id_key.trouble(conn) is None
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _nobody_is_back(conn)


def test_a_dialog_is_listed_by_one_key(conn, tmp_path, keys, monkeypatch):
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    real = id_key.trouble
    monkeypatch.setattr(id_key, "trouble", lambda c: (real(c), keys())[0])  # replaced right after the look
    tg.record_dialog(conn, str(ANA), "direct", "Ana Vell", None, None)
    assert _one(conn, "SELECT count(*) FROM telegram_dialogs") == 0


@pytest.mark.parametrize("how", ["html", "json"])
def test_no_import_begins_while_it_cant_be_told(conn, tmp_path, keys, how):
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    keys()
    before = _everywhere(conn)
    root = tmp_path / "ChatExport"
    root.mkdir()
    (root / "messages.html").write_text(_page("Ana Vell", _html(1, "Ana Vell", "hi")))
    with pytest.raises(id_key.CantTell):
        if how == "html":
            telegram_html.import_dir(conn, root, cfg.Config.load(conn))
        else:
            _import(conn, _export(tmp_path, GROUP))
    conn.rollback()
    assert _everywhere(conn) == before


def test_a_pull_that_waits_runs_once_the_key_is_back(conn, tmp_path, keys, monkeypatch):
    """The key goes while an upload is read, with a pull asked for and the nightly one due."""
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    right = (keys.folder / "pseudonym.key").read_text()
    monkeypatch.setenv("TEALEAVES__IMPORT__INBOX_DIR", str(tmp_path / "inbox"))
    (tmp_path / "inbox").mkdir()
    svc.request_pull(conn)
    conn.commit()
    ran = []

    def pulls(c, started_by=None):
        with db.tx() as own:
            id_key.check(own)
        ran.append(started_by)
        return {"status": "done"}
    monkeypatch.setattr(svc, "run_api_pull", pulls)
    with monkeypatch.context() as m:
        m.setattr(svc, "scan_inbox", lambda c: keys(None))
        _round(m)
    assert ran == []
    _round(monkeypatch)
    assert ran == []
    keys(right)
    _round(monkeypatch)
    assert ran == ["pull_now"]
    _round(monkeypatch)
    assert ran == ["pull_now"]


def test_the_import_that_stopped_says_that_it_waits(conn, tmp_path, keys, monkeypatch):
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    real = telegram_desktop.parse_export
    monkeypatch.setattr(telegram_desktop, "parse_export", lambda *a, **k: (keys(None), real(*a, **k))[1])
    with pytest.raises(id_key.CantTell):
        _import(conn, _export(tmp_path, GROUP))
    iid, said = conn.execute("SELECT id, error FROM imports ORDER BY id DESC LIMIT 1").fetchone()
    assert said.startswith("Stopped, because tealeaves can't tell who you forgot. It waits") and said in _text(f"/import/history/{iid}")


def test_your_own_name_is_kept_without_the_key_too(conn, tmp_path, keys):
    from tealeaves.privacy import own_names
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys(None)
    assert own_names.keep(conn, 1, "Mia Orlo") and not own_names.keep(conn, 77, "Ana Vell")


def test_a_forget_whose_update_fails_says_so(conn, tmp_path, keys, as_0_13):
    from tealeaves.api.app import app
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    as_0_13(lambda: _forget(conn))
    conn.execute("""CREATE FUNCTION pg_temp_stop() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'the disk is full'; END $$;
                    CREATE TRIGGER stop BEFORE UPDATE ON handles FOR EACH ROW EXECUTE FUNCTION pg_temp_stop()""")
    conn.commit()
    try:
        r = TestClient(app).post(f"/people/{_person(conn, 'Ben Orlo')}/forget", data={"confirm": "forget"}, follow_redirects=False)
        assert r.status_code == 303 and "its+log+says+what.+Import+says" in r.headers["location"]
        assert "couldn't be put under their key" in _text("/import")
    finally:
        conn.rollback()
        conn.execute("DROP FUNCTION pg_temp_stop() CASCADE")
        conn.commit()


def test_a_state_of_an_earlier_form_is_no_news(conn, keys):
    cfg.set_state(conn, id_key.PAUSED, {"why": id_key.NO_KEY, "people": 1})
    assert id_key.for_pages(conn) is None


def _gone(monkeypatch, capsys, said):
    """The command for a key that is gone for good, and what you type at its question."""
    from tealeaves.__main__ import main
    monkeypatch.setattr("builtins.input", lambda ask: capsys.readouterr() and "" or said)
    try:
        main(["forgotten-key"])
    except SystemExit as e:
        return str(e)
    return capsys.readouterr().out


def test_a_key_that_is_gone_for_good_can_be_given_up(conn, tmp_path, keys, monkeypatch, capsys):
    """Imports go on, and can bring someone back. Nothing is deleted, so that with the earlier key everyone else is recognised again."""
    right = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    before = _rows(conn)
    newer = keys()
    for said in ("", "yes", "the key"):
        assert _gone(monkeypatch, capsys, said) == "Nothing was changed."
    assert id_key.trouble(conn).people == 1
    assert _gone(monkeypatch, capsys, "The key is gone.").endswith("What waits is imported within a minute.\n")
    assert id_key.trouble(conn) is None and id_key.for_pages(conn) is None and _rows(conn) == before
    _forget(conn, "Ben Orlo")
    keys(right)
    assert id_key.trouble(conn).why == id_key.OTHER_KEY  # who was forgotten with the newer one
    keys(newer)
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    assert _person(conn) is not None


def test_who_didnt_come_back_is_recognised_with_the_earlier_key(conn, tmp_path, keys, monkeypatch, capsys):
    right = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys()
    _gone(monkeypatch, capsys, "the key is gone")
    keys(right)
    assert id_key.trouble(conn) is None
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _nobody_is_back(conn)


def test_the_command_does_nothing_where_it_doesnt_help(conn, tmp_path, keys, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda ask: pytest.fail("it asked"))
    from tealeaves.__main__ import main
    main(["forgotten-key"])
    assert "Nothing to do" in capsys.readouterr().out
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    keys(None)
    with pytest.raises(SystemExit, match="no pseudonym.key that works"):
        main(["forgotten-key"])
    assert cfg.get_state(conn, id_key.GIVEN_UP) is None


def test_the_command_goes_on_only_with_what_it_said(conn, tmp_path, keys):
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    keys()
    with pytest.raises(id_key.CantTell):
        id_key.give_up(conn, (id_key.waits_for(conn)[0], 2))
    with pytest.raises(id_key.CantTell):
        id_key.give_up(conn, (["0123456789ab"], 1))
    assert cfg.get_state(conn, id_key.GIVEN_UP) is None


@pytest.mark.parametrize("by", ["start", "importer", "forget"])
def test_a_key_that_was_given_up_and_is_back_is_waited_for_again(conn, tmp_path, keys, monkeypatch, capsys, by):
    right = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys()
    _gone(monkeypatch, capsys, "the key is gone")
    keys(right)
    {"start": db.migrate, "importer": lambda: id_key.note_paused(conn), "forget": lambda: _forget(conn, "Ben Orlo")}[by]()
    conn.commit()
    keys()
    assert id_key.trouble(conn).why == id_key.OTHER_KEY


def test_two_keys_that_are_gone_are_both_named(conn, tmp_path, keys, monkeypatch, capsys):
    """Given up with the first: who was forgotten with the second waits too once that is gone as well, and both do with the first back."""
    first = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys()
    _gone(monkeypatch, capsys, "the key is gone")
    _forget(conn, "Ben Orlo")
    keys(first)
    db.migrate()
    keys()
    marks, people = id_key.waits_for(conn)
    conn.commit()
    assert len(marks) == 2 and people == 2
    asked = []
    monkeypatch.setattr("builtins.input", lambda ask: asked.append(capsys.readouterr().out + ask) or "the key is gone")
    from tealeaves.__main__ import main
    main(["forgotten-key"])
    assert "The ids and names of 2 people you forgot are kept under 2 earlier keys" in asked[0] and "If they are all gone for good" in asked[0]
    assert id_key.trouble(conn) is None


def test_who_came_back_can_be_forgotten_again_with_the_earlier_key(conn, tmp_path, keys, monkeypatch, capsys):
    right = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys()
    _gone(monkeypatch, capsys, "the key is gone")
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    keys(right)
    db.migrate()
    here = _one(conn, "SELECT count(*) FROM messages")
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    assert _person(conn) is not None and _one(conn, "SELECT count(*) FROM messages") == here
    _forget(conn)
    _nobody_is_back(conn, times=2)
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _nobody_is_back(conn, times=2)
    assert _one(conn, "SELECT count(*) FROM handles WHERE platform_user_id LIKE 'forgotten:%%'") == 1


def test_who_came_back_gets_no_new_messages_once_the_earlier_key_is_back(conn, tmp_path, keys, monkeypatch, capsys):
    """Their group messages too: what the docs say of people you forgot holds again. Everyone else's are added."""
    right = keys()
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    _forget(conn)
    keys()
    _gone(monkeypatch, capsys, "the key is gone")
    _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
    keys(right)
    db.migrate()

    def by(name):
        return _one(conn, "SELECT count(*) FROM messages m JOIN persons p ON p.id = m.sender_person_id WHERE p.display_name = %s", name)
    ana, ben = by("Ana Vell"), by("Ben Orlo")
    assert ana and ben
    _import(conn, _export(tmp_path, ONE_TO_ONE, LONGER))
    assert by("Ana Vell") == ana and by("Ben Orlo") == ben + 1


@pytest.mark.parametrize("plain_first", [True, False])
def test_an_id_that_is_yours_counts_beside_someone_forgotten_with_it(conn, keys, plain_first):
    """Whichever of the two the database has first."""
    me = db.ensure_me(conn, cfg.Config.load(conn))
    gone = conn.execute("INSERT INTO persons (display_name, forgotten_at) VALUES ('Forgotten person', now()) RETURNING id").fetchone()[0]
    rows = [(me, "user700"), (gone, common.suppression_key("telegram", "user700"))]
    for pid, uid in rows if plain_first else reversed(rows):
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (pid, uid))
    assert common.PersonResolver(conn, "telegram", "user1", me).known("user700") == me


@pytest.mark.parametrize("why, says", [(id_key.NO_KEY, "take the new one"), (id_key.OTHER_KEY, "restart importer")])
def test_the_command_says_what_the_importer_waits_for(conn, tmp_path, keys, monkeypatch, capsys, why, says):
    """With an older compose file the importer has no key, and this command does."""
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    right = (keys.folder / "pseudonym.key").read_text()
    keys(None if why == id_key.NO_KEY else "")
    assert id_key.note_paused(conn).why == why
    conn.commit()
    keys(right)
    assert says in _gone(monkeypatch, capsys, "the key is gone") and cfg.get_state(conn, id_key.GIVEN_UP) is None


def test_an_id_in_config_yaml_isnt_written_back_by_it(conn, tmp_path, keys, monkeypatch, capsys):
    """Nobody can say whose it is without the earlier key. The file still keeps that chat out."""
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    chat = str(ANA)
    (tmp_path / "config.yaml").write_text(json.dumps({"filters": {"exclude": {"chats": [ANA]}}}))
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    keys()
    _gone(monkeypatch, capsys, "the key is gone")
    db.migrate()
    kept = forget.hide_chats(conn, cfg.Config.load(conn).data)
    assert chat not in json.dumps(kept["filters"])
    assert chat not in str(_one(conn, "SELECT value FROM settings WHERE key = 'filters.exclude'"))
    assert chat in {str(x) for x in cfg.Config.load(conn).get("filters.exclude.chats")}


def test_those_without_a_key_count_as_waiting_for_none(conn, tmp_path, keys, as_0_13, monkeypatch, capsys):
    """Forgotten with 0.13.0, as after going back to it, beside one whose key is gone: that one alone is named, and the rest is
    put under the key that is here, or the command says what imports still wait for."""
    for known in (True, False):
        conn.execute("DELETE FROM handles; DELETE FROM chats; DELETE FROM pseudonyms")
        cfg.set_state(conn, id_key.GIVEN_UP, [])
        conn.commit()
        keys()
        _import(conn, _export(tmp_path, ONE_TO_ONE, GROUP))
        _forget(conn)
        if not known:
            _keep_a_name(conn)
        keys()
        as_0_13(lambda: _forget(conn, "Ben Orlo"))
        assert id_key.trouble(conn).people == 2 and id_key.waits_for(conn)[1] == 1
        conn.commit()
        said = _gone(monkeypatch, capsys, "the key is gone")
        assert said.startswith("Done.") if known else "imports still wait: the names tealeaves found were saved with a different pseudonym.key" in said
        assert (id_key.trouble(conn) is None) == known


def test_the_page_says_how_to_go_on_without_the_key(conn, tmp_path, keys):
    from tealeaves.api.app import app
    client = TestClient(app)
    _import(conn, _export(tmp_path, ONE_TO_ONE))
    _forget(conn)
    assert "forgotten-key" not in client.get("/import").text
    keys()
    assert "python -m tealeaves forgotten-key" in client.get("/import").text
    keys(None)
    assert "forgotten-key" not in client.get("/import").text

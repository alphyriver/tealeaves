"""The recovery checklist (#405): what the backup has, what it doesn't, and when a restore was last tried. Against a real
Postgres (DATABASE_URL, see conftest.py)."""
import os
import re
from datetime import date, datetime, timedelta, timezone
from html import unescape

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    """A new install (docker/docker-compose.yml) whose keys are the ones made on its first start."""
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TEALEAVES_SECRET_PSEUDONYM_KEY_FILE", raising=False)
    for name in ("TEALEAVES_CONFIG", "LITELLM_CONFIG", "LLM_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("tealeaves.photos._warned", set())   # what is said once is still to be said in other tests
    return tmp_path


def _items(conn) -> dict:
    from tealeaves import config as cfg, recovery
    return {i.key: i for i in recovery.items(conn, cfg.Config.load(conn))}


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def test_a_plain_install_is_told_what_to_keep(conn, secrets):
    got = _items(conn)
    assert [k for k, i in got.items() if i.held] == ["database"]
    assert [k for k, i in got.items() if not i.held] == ["files", "backup_key", "pseudonym.key", "env"]
    assert got["pseudonym.key"].command == f"docker compose exec api cat {secrets / 'pseudonym.key'}"
    assert got["env"].title == "The .env file" and "in no backup: your keys, which models" in got["env"].text


def test_an_older_install_is_told_its_own_files(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES_CONFIG", str(secrets / "config.yaml"))
    got = _items(conn)   # with every setting in .env, there is no config.yaml, and a key is still a file
    assert got["env"].title == "The .env file" and got["pseudonym.key"].text.endswith("It is the file secrets/pseudonym.key.")
    with monkeypatch.context() as m:
        m.setenv("TEALEAVES_DEMO", "1")   # the screenshots' run names a config.yaml too, and has none
        assert _items(conn)["pseudonym.key"].command
    (secrets / "config.yaml").write_text("timezone: UTC\n")
    got = _items(conn)
    assert "the model gateway's file, or set LITELLM_CONFIG" in got["env"].text
    assert got["pseudonym.key"].command == "" and "It is the file secrets/pseudonym.key." in got["pseudonym.key"].text
    assert got["env"].title == "The .env file and config.yaml"
    assert "in no backup: which models" in got["env"].text
    (secrets / "telegram_api_id").write_text("7")   # its keys are files, by these names
    assert "This install uses telegram_api_id." in _items(conn)["secrets"].text


def test_an_older_install_with_no_config_yaml_is_told_of_its_gateways_file(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES_CONFIG", str(secrets / "config.yaml"))   # not there: every setting is in .env
    monkeypatch.setenv("LITELLM_CONFIG", "./litellm/mine.yaml")
    got = _items(conn)
    assert got["env"].title == "The .env file" and got["env"].text.startswith("It is in the install folder.")
    assert "or set LITELLM_CONFIG in .env to one of your own, keep that too" in got["env"].text
    assert "It is the file secrets/pseudonym.key." in got["pseudonym.key"].text
    monkeypatch.delenv("TEALEAVES_CONFIG")   # moved to docker/docker-compose.yml, with the line still in .env
    assert _items(conn)["pseudonym.key"].command and "LITELLM_CONFIG" not in _items(conn)["env"].text


def test_the_server_token_comes_from_no_service(conn, secrets, monkeypatch):
    """tealeaves made it on installs from before 0.13.0, so nobody can get it again from "the service it is for"."""
    assert "mcp_token" not in _items(conn)   # a new install has none, or an empty file
    (secrets / "mcp_token").write_text("7")
    got = _items(conn)
    assert "secrets" not in got and got["mcp_token"].title == "The server token" and "Apps page" in got["mcp_token"].text
    assert got["mcp_token"].command == f"docker compose exec api cat {secrets / 'mcp_token'}"
    (secrets / "config.yaml").write_text("timezone: UTC\n")
    with monkeypatch.context() as m:
        m.setenv("TEALEAVES_CONFIG", str(secrets / "config.yaml"))
        assert "It is the file secrets/mcp_token." in _items(conn)["mcp_token"].text
    monkeypatch.setenv("TEALEAVES__MCP__SERVER_TOKEN", "false")   # turned off: nothing to bring back
    assert "mcp_token" not in _items(conn)


def test_status_and_settings_say_where_a_key_goes_on_each_install(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES__STORAGE__PHOTOS", "s3")
    monkeypatch.setenv("TEALEAVES__STORAGE__S3__BUCKET", "pictures")
    monkeypatch.setenv("TEALEAVES__STORAGE__S3__ENDPOINT", "https://s3.example.com")
    (secrets / "config.yaml").write_text("timezone: UTC\n")
    client = _client()

    def pages():
        return [re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", client.get(p).text)))
                for p in ("/status", "/settings/server", "/settings/signin")]
    status, server, signin = pages()
    assert "its two keys are lines in .env: S3_ACCESS_KEY and S3_SECRET_KEY." in status
    assert "Passwords and keys are lines of their own in .env and never show here." in server
    assert "with ADMIN_PASSWORD from the server's .env," in signin and "If you run app/docker-compose.yml" in signin
    monkeypatch.setenv("TEALEAVES_CONFIG", str(secrets / "config.yaml"))   # app/docker-compose.yml, where such lines do nothing
    status, server, signin = pages()
    assert "its two keys are files: s3_access_key and s3_secret_key in app/secrets. Restart api and importer" in status
    assert "Passwords and keys are files in app/secrets and never show here." in server
    assert "with the password in the file app/secrets/admin_password. To set another, write one" in signin
    door = client.get("/sign-in").text
    assert "<code>app/secrets/admin_password</code> on the server" in door and ".env" not in door
    assert "ADMIN_PASSWORD" not in signin and "keys are lines" not in status + server


def test_the_file_named_is_the_one_the_key_is_read_from(conn, secrets, monkeypatch):
    (secrets / "pseudonym_key").write_text("7")   # a secret store that takes no dots
    assert _items(conn)["pseudonym.key"].command == f"docker compose exec api cat {secrets / 'pseudonym_key'}"
    (secrets / "config.yaml").write_text("timezone: UTC\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(secrets / "config.yaml"))
    assert "It is the file secrets/pseudonym_key." in _items(conn)["pseudonym.key"].text
    monkeypatch.setenv("TEALEAVES_SECRET_PSEUDONYM_KEY_FILE", "/vault/stand-ins")
    for older in (True, False):
        if not older:
            monkeypatch.delenv("TEALEAVES_CONFIG")
        key = _items(conn)["pseudonym.key"]
        assert "It is kept where TEALEAVES_SECRET_PSEUDONYM_KEY_FILE points: /vault/stand-ins." in key.text and not key.command


def test_each_line_is_there_only_when_this_install_has_it(conn, secrets, monkeypatch):
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg
    from tealeaves.privacy import names_train
    (secrets / "session.key").write_text(Fernet.generate_key().decode())
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana') RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes) VALUES (%s, 1, 'image/png', 'x')", (pid,))
    conn.execute("INSERT INTO telegram_account (id, session_enc) VALUES (1, 'x') "
                 "ON CONFLICT (id) DO UPDATE SET session_enc = 'x'")
    got = _items(conn)
    assert got["pictures"].held and "has the Telegram login, encrypted" in got["session.key"].text
    assert got["session.key"].text.count("set it up again") == 1

    conn.execute("INSERT INTO auth_config (id, client_secret_enc) VALUES (1, 'x') "
                 "ON CONFLICT (id) DO UPDATE SET client_secret_enc = 'x'")
    cfg.set_state(conn, names_train.UNSEEN_KEY, {"2026-12-01": {"key": "k", "names": []}})
    for name in ("telegram_api_id", "s3_access_key", "backup_age_recipient"):
        (secrets / name).write_text("7")
    monkeypatch.setenv("TEALEAVES__STORAGE__PHOTOS", "s3")
    monkeypatch.setenv("TEALEAVES__STORAGE__S3__BUCKET", "pictures")
    monkeypatch.setenv("TEALEAVES__STORAGE__S3__ENDPOINT", "https://s3.example.com")
    got = _items(conn)
    assert "the Telegram login and the single sign-on secret" in got["session.key"].text
    assert "set them up again" in got["session.key"].text
    assert got["pictures"].held and "pictures_s3" not in got   # asked for, but a key is missing: still in the database
    (secrets / "s3_secret_key").write_text("7")
    got = _items(conn)
    assert got["pictures"].held and "in the bucket pictures," in got["pictures_s3"].text   # until the next pull moves it
    conn.execute("UPDATE person_photos SET bytes = NULL, object_name = 'o', data_key = 'k'")
    got = _items(conn)
    assert "pictures" not in got and not got["pictures_s3"].held
    assert "This install uses TELEGRAM_API_ID, S3_ACCESS_KEY, S3_SECRET_KEY." in got["secrets"].text
    assert not got["name_model"].held


def test_the_keys_the_web_app_cant_read_go_by_the_settings(conn, secrets, monkeypatch):
    """The compose files give the models' two keys to the services that use them, never to the web app."""
    assert "secrets" not in _items(conn)
    monkeypatch.setenv("TEALEAVES__ANALYSIS__OUTSIDE__ENABLED", "true")
    monkeypatch.setenv("TEALEAVES__LLM__MODEL_SERVER__KIND", "openai")
    assert "uses OUTSIDE_MODEL_API_KEY (if you gave one), MODEL_SERVER_API_KEY (if you gave one)." in _items(conn)["secrets"].text


@pytest.mark.parametrize("name, value", [("LLM_API_BASE", "http://192.168.1.20:8000/v1"), ("LITELLM_CONFIG", "./mine.yaml"),
                                         ("TEALEAVES__LLM__MODEL_SERVER__KIND", "none")])
def test_a_model_server_of_your_own_may_have_a_key_whatever_kind_it_is(conn, secrets, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert "uses MODEL_SERVER_API_KEY (if you gave one)." in _items(conn)["secrets"].text


def test_a_model_with_an_address_of_its_own_may_have_a_key_of_its_own(conn, secrets, monkeypatch):
    monkeypatch.setenv("LLM_EMBED_API_BASE", "http://192.168.1.20:8000/v1")
    assert "uses LLM_EMBED_API_KEY (if you gave one)." in _items(conn)["secrets"].text


def test_a_sign_on_secret_in_a_file_needs_no_session_key(conn, secrets):
    conn.execute("INSERT INTO auth_config (id, client_secret_enc) VALUES (1, 'x') "
                 "ON CONFLICT (id) DO UPDATE SET client_secret_enc = 'x'")
    assert "session.key" in _items(conn)
    (secrets / "oidc_client_secret").write_text("7")
    assert "session.key" not in _items(conn)


def test_a_sign_on_secret_the_server_names_is_listed_and_one_it_doesnt_use_isnt(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES_OIDC_ISSUER", "https://id.example.com")
    monkeypatch.setenv("TEALEAVES_OIDC_CLIENT_SECRET_FILE", str(secrets / "mine"))
    (secrets / "oidc_client_secret").write_text("7")
    assert "secrets" not in _items(conn)
    (secrets / "mine").write_text("7")
    assert "This install uses OIDC_CLIENT_SECRET." in _items(conn)["secrets"].text


def test_a_good_backup_counts_after_many_failed_tries(conn, secrets):
    conn.execute("INSERT INTO backups (status, started_at, finished_at, bytes) "
                 "VALUES ('done', now() - interval '80 days', now() - interval '80 days', 5)")
    conn.execute("INSERT INTO backups (status, started_at, finished_at) SELECT 'failed', now() - n * interval '1 day', now() "
                 "FROM generate_series(1, 60) n")
    conn.commit()
    page = _client().get("/status/recovery").text
    assert "The newest good backup is from" in page and "There is no good backup yet" not in page


def test_the_private_key_is_said_to_exist_only_once_a_backup_was_made(conn, secrets):
    assert "No backup is made until there is a key pair" in _items(conn)["backup_key"].text
    conn.execute("INSERT INTO backups (status, finished_at) VALUES ('done', now())")
    assert _items(conn)["backup_key"].text.startswith("You made it when you set up backups.")


def test_a_name_model_in_use_counts_and_one_trained_on_no_chats_doesnt(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")
    assert "nothing with free text leaves" in _items(conn)["name_model"].text
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__KIND", "gliner")
    assert "name_model" not in _items(conn)
    from tealeaves import config as cfg
    from tealeaves.privacy import gate
    for kind, listed in (("gliner", False), ("trained", True)):   # measured once, before training left a record
        cfg.set_state(conn, "anonymiser_archive_recall", {"model": {"kind": kind}})
        assert ("name_model" in _items(conn)) is listed
    conn.execute("DELETE FROM settings WHERE key = 'state.anonymiser_archive_recall'")
    cfg.set_state(conn, gate.GROUPS_KEY, {"model": {"trained_at": "2026-12-01"}})
    assert "nothing with free text leaves" not in _items(conn)["name_model"].text   # trained once, but not in use


def test_whole_months_since_the_last_try(conn):
    from tealeaves import recovery
    assert recovery.tried(conn, date(2026, 8, 31))["on"] is None
    assert recovery.record(conn, "2026-02-28", date(2026, 8, 1)) is None
    for today, months, old in ((date(2026, 8, 27), 5, False), (date(2026, 8, 28), 6, True), (date(2027, 3, 1), 12, True)):
        got = recovery.tried(conn, today)
        assert (got["months"], got["old"]) == (months, old), today


def test_the_page_lists_both_and_records_a_try(conn, secrets):
    conn.commit()
    client = _client()
    page = client.get("/status/recovery").text
    held, rest = page.split('data-key="held"')[1].split('data-key="not-held"')
    assert re.findall(r"<h3>(.*?)</h3>", held) == ["Your chats, and what was made from them"]
    assert "The private key that opens the backups" in rest and "No try is recorded." in page
    assert "There is no good backup yet" in page
    assert "can't see what you keep elsewhere" in unescape(page)
    assert "everything can be recovered" not in page

    today = datetime.now(timezone.utc).date()
    done = client.post("/status/recovery/tried", data={"on": (today - timedelta(days=2)).isoformat()})
    assert "Saved." in done.text and "You last tried a restore on" in done.text
    old = client.post("/status/recovery/tried", data={"on": (today - timedelta(days=250)).isoformat()})
    assert "You last tried a restore 8 months ago, on" in old.text and "It is time to try again." in old.text
    for day, wrong in (((today + timedelta(days=3)).isoformat(), "That day hasn't come yet."), ("soon", "That isn't a date.")):
        said = client.post("/status/recovery/tried", data={"on": day}).text
        assert wrong in unescape(said) and "8 months ago" in said
    gone = client.post("/status/recovery/tried", data={"on": ""}).text
    assert "The day was removed." in gone and "No try is recorded." in gone


def test_status_links_to_the_checklist_whatever_the_last_backup_did(conn):
    link = 'A backup holds the database only. <a href="/status/recovery">'
    conn.execute("INSERT INTO imports (platform, source, status) VALUES ('telegram', 'desktop_json', 'done')")
    conn.commit()
    client = _client()
    assert link in client.get("/status").text
    for status in ("running", "done", "failed"):
        conn.execute("INSERT INTO backups (status, finished_at) VALUES (%s, now())", (status,))
        conn.commit()
        assert client.get("/status").text.count(link) == 1, status


def test_only_an_admin_sees_the_checklist_and_its_link(conn, monkeypatch):
    from conftest import SIGNED_IN
    from tealeaves.api import signin
    conn.execute("INSERT INTO imports (platform, source, status) VALUES ('telegram', 'desktop_json', 'done')")
    conn.commit()
    client = _client()
    assert client.get("/status/recovery").status_code == 200 and "/status/recovery" in client.get("/status").text
    monkeypatch.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
    refused = client.get("/status/recovery", follow_redirects=False)
    assert refused.status_code == 303 and refused.headers["location"].startswith("/?msg=Only%20an%20admin")
    assert client.post("/status/recovery/tried").status_code == 403
    page = client.get("/status").text
    assert "A backup holds the database only." in page and "/status/recovery" not in page

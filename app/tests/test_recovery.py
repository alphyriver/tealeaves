"""The recovery checklist (#405): what the backup has, what it doesn't, and when a restore was last tried. Against a real
Postgres (DATABASE_URL, see conftest.py)."""
import os
import re
from datetime import date, timedelta
from html import unescape

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    """A new install (docker/docker-compose.yml) whose keys are the ones made on its first start."""
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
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
    assert got["pseudonym.key"].command == "docker compose exec api cat /run/secrets/tealeaves/pseudonym.key"
    assert got["env"].title == "The .env file"


def test_an_older_install_is_told_its_own_files(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES_CONFIG", str(secrets / "config.yaml"))
    got = _items(conn)
    assert got["pseudonym.key"].command == "" and "It is the file secrets/pseudonym.key." in got["pseudonym.key"].text
    assert got["env"].title == "The .env file and config.yaml"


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
    got = _items(conn)
    assert "the Telegram login and the single sign-on secret" in got["session.key"].text
    assert "set them up again" in got["session.key"].text
    assert not got["pictures"].held and "in the bucket pictures," in got["pictures"].text
    assert "This install has telegram_api_id, s3_access_key." in got["secrets"].text
    assert not got["name_model"].held


def test_a_name_model_in_use_counts_and_one_trained_on_no_chats_doesnt(conn, secrets, monkeypatch):
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")
    assert "name_model" in _items(conn)
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__KIND", "gliner")
    assert "name_model" not in _items(conn)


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

    today = date.today()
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

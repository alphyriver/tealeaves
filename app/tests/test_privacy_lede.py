"""The Requests page says what really happens with the settings in force (#101): what your own model
reads, and whether requests to an outside model wait for your OK. Needs DATABASE_URL (see conftest.py) except the
template check."""
import os
import pathlib
import re

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "tealeaves" / "api" / "templates"


@pytest.fixture
def key(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


def _page(path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = TestClient(app).get(path).text.split("<main", 1)[1]
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


@needs_db
def test_with_sending_off_only_the_reviewing_models_checks_can_ask(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", False)
    conn.commit()
    assert "Sending to an outside model is off, so only checks by the reviewing model can ask." in _page("/requests")
    assert "Your own model reads your chats here, with real names." in _page("/requests/checks")


@needs_db
def test_with_sending_on_requests_wait_for_approval(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "always")
    conn.commit()
    page = _page("/requests")
    assert "Nothing goes until you approve it. Preview shows exactly what would be sent. Nothing is waiting for your OK." in page
    assert "Approved for 30 days" not in page  # every request asks, so no kind can be let through


@needs_db
def test_send_without_asking_and_stand_ins_are_said_plainly(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "never")
    cfg.set_ui_setting(conn, "analysis.own_model_reads", "stand_ins")
    conn.commit()
    page = _page("/requests")
    assert "config.yaml lets requests go without asking, so nothing waits here." in page
    assert "until you approve it" not in page
    assert "with stand-ins in place of real names." in _page("/requests/checks")


def test_the_mcp_link_says_it_reloads():
    page = (TEMPLATES / "apps.html").read_text()
    assert ">Reload to check again</a>" in page and "Check again now" not in page

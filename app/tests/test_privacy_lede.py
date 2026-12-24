"""The Privacy page's opening says what really happens with the settings in force (#101): what your own model
reads, and whether requests to the Claude API wait for your OK. Needs DATABASE_URL (see conftest.py) except the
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


def _lede(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = TestClient(app).get("/privacy").text
    lede = page.split('<p class="lede">', 1)[1].split("</p>", 1)[0]
    return " ".join(re.sub(r"<[^>]+>", " ", lede).split())


@needs_db
def test_with_sending_off_nothing_goes_to_outside(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", False)
    conn.commit()
    lede = _lede(conn)
    assert "your own model, which sees real names." in lede
    assert "Nothing is sent to the outside model, because Sending to an outside model is set to No." in lede
    assert "until you approve it" not in lede


@needs_db
def test_with_sending_on_requests_wait_for_approval(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "always")
    conn.commit()
    assert "Nothing goes to the outside model until you approve it." in _lede(conn)


@needs_db
def test_send_without_asking_and_stand_ins_are_said_plainly(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "never")
    cfg.set_ui_setting(conn, "analysis.own_model_reads", "stand_ins")
    conn.commit()
    lede = _lede(conn)
    assert "which sees stand-ins in place of real names." in lede
    assert "Requests to the outside model go without asking" in lede and "until you approve it" not in lede


def test_the_mcp_link_says_it_reloads():
    page = (TEMPLATES / "integrations.html").read_text()
    assert ">Reload to check again</a>" in page and "Check again now" not in page

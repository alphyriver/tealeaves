"""An install set up since 0.13.0 has .env and no config.yaml, so no page sends its owner to that file (#616). Where one is
set, a page names the line for .env, which also wins over the config.yaml of an older install. Needs DATABASE_URL."""
import html
import logging
import os
import re

import pytest

from tealeaves import config as cfg

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _page(path):
    res = _client().get(path)
    assert res.status_code == 200, path
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", res.text.split("<main", 1)[1]).split()))


@pytest.fixture
def new_install(tmp_path, monkeypatch):
    """docker/docker-compose.yml: no config.yaml, and nothing set in .env yet."""
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    for name in [n for n in os.environ if n.startswith(cfg.ENV_PREFIX) or n == "TEALEAVES_CONFIG"]:
        monkeypatch.delenv(name)
    assert not cfg.has_yaml()


@pytest.fixture
def own_file(new_install, tmp_path, monkeypatch):
    """An install from before 0.13.0: writes its config.yaml."""
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    return (tmp_path / "config.yaml").write_text


def test_no_page_names_a_file_that_a_new_install_does_not_have(conn, new_install, monkeypatch):
    from tealeaves.api import settings_page
    # each text that named it, brought out: S3 half set up, a schedule that isn't a time, single sign-on, a changed setting
    for key, value in {"mcp.enabled": False, "storage.photos": "s3", "import.schedule": "*/7 * * * *",
                       "analysis.outside.enabled": True, "analysis.outside.require_preview": "never"}.items():
        monkeypatch.setenv(*cfg.env_line(key, value).split("=", 1))
    monkeypatch.setenv("TEALEAVES_OIDC_ISSUER", "https://id.example.net")
    monkeypatch.setenv("TEALEAVES_OIDC_CLIENT_ID", "tealeaves")
    cfg.set_ui_setting(conn, "filters.group_size_limit", 120)
    conn.execute("INSERT INTO photo_deletes (object_name, queued_at, next_try, tries) VALUES ('photos/one', now() - interval '1 hour', now(), 1)")
    conn.commit()
    pages = {p: _page(p) for p in ("/", "/status", "/apps", "/requests", "/requests/checks", "/import", "/settings",
                                   *(f"/settings/{s.id}" for s in settings_page.SECTIONS), "/settings/signin")}
    assert [p for p, text in pages.items() if "config.yaml" in text] == []
    lines = ("TEALEAVES__STORAGE__S3__ENDPOINT and TEALEAVES__STORAGE__S3__BUCKET in .env, and its two keys are lines in .env: "
             "S3_ACCESS_KEY and S3_SECRET_KEY.")
    assert f"The settings for S3 are {lines}" in pages["/status"] and f"Its settings are {lines}" in pages["/status"]
    assert "set TEALEAVES__TIMEZONE in .env and run docker compose up -d ." in pages["/status"]
    assert "It runs on the schedule */7 * * * * . Set in the server's environment" in pages["/settings/schedules"]
    assert "( TEALEAVES_OIDC_* environment variables)" in pages["/settings/signin"]
    assert "These are lines in .env . After a change in .env , run docker compose up -d ." in pages["/settings/server"]
    assert "Send without asking Never" not in pages["/settings/sharing"]


@pytest.mark.parametrize("older", [False, True])
def test_apps_names_the_lines_for_env(conn, new_install, tmp_path, monkeypatch, older):
    if older:   # the same line: it wins over the file
        monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
        (tmp_path / "config.yaml").write_text("mcp: {enabled: false}\n")
    else:
        monkeypatch.setenv("TEALEAVES__MCP__ENABLED", "false")
    cfg.set_state(conn, "mcp_heartbeat", "2000-01-01T00:00:00+00:00")
    conn.commit()
    page = _page("/apps")
    assert ("The MCP server is off, so no app can connect. To turn it on, set TEALEAVES__MCP__ENABLED=true in .env and run "
            "docker compose up -d .") in page
    monkeypatch.setenv("TEALEAVES__MCP__ENABLED", "true")   # what it says to do turns it on
    page = _page("/apps")
    assert "The MCP server is off" not in page
    assert ("If apps reach the server another way, set TEALEAVES__MCP__PUBLIC_URL in .env to that address and run "
            "docker compose up -d . It then shows here.") in page
    assert ("set TEALEAVES__MCP__INTERNAL_URL in .env to where tealeaves reaches it, such as http://mcp:8081 , and run "
            "docker compose up -d .") in page


def test_requests_asks_again_with_the_line_it_names(conn, own_file, monkeypatch):
    own_file("analysis: {outside: {enabled: true, require_preview: never}}\n")
    said = "To be asked first, set TEALEAVES__ANALYSIS__OUTSIDE__REQUIRE_PREVIEW=per_job_type in .env and run docker compose up -d ."
    assert f"Requests go without asking, so nothing waits here. {said}" in _page("/requests")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__OUTSIDE__REQUIRE_PREVIEW", "per_job_type")
    page = _page("/requests")
    assert "go without asking, so" not in page and "Nothing goes until you approve it" in page


def test_settings_still_names_config_yaml_where_there_is_one(conn, own_file):
    own_file("filters: {group_size_limit: 80}\nimport: {schedule: '*/7 * * * *'}\n")
    cfg.set_ui_setting(conn, "filters.group_size_limit", 120)
    conn.commit()
    page = _page("/settings/importing")
    assert "1 setting in this section differs from config.yaml. The value here wins. Use config.yaml for all" in page
    assert "Largest group to analyse: 120 members here, 80 members in config.yaml. Use config.yaml" in page
    assert "It runs on the schedule */7 * * * * . Pick a time to run it once a day instead." in _page("/settings/schedules")
    assert "or keys in config.yaml, which .env wins over. After a change" in _page("/settings/server")
    where = _client().post("/settings/importing/reset", follow_redirects=False).headers["location"]
    assert "1+setting+uses+the+config.yaml+value+again." in where


def test_the_mcp_server_says_how_to_turn_it_on(conn, new_install, monkeypatch, caplog):
    from tealeaves.mcp_server import server
    monkeypatch.setenv("TEALEAVES__MCP__ENABLED", "false")
    with caplog.at_level(logging.INFO, logger=server.log.name):
        server.main()
    assert "The MCP server is off, so it is not started. To turn it on, set TEALEAVES__MCP__ENABLED=true in .env." in caplog.text

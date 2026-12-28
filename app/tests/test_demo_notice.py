"""The demo says what doesn't run and where to start (#502), and a real install says none of it. Synthetic data only; the
tests need DATABASE_URL (see conftest.py) and skip without it."""
from __future__ import annotations

import pytest

from test_overview import _client, _flat
from test_run_pins import needs_db

pytestmark = needs_db
NOTICE = "Demo with invented data. Imports and new analysis don't run."
BROWSER = {"accept": "text/html,application/xhtml+xml"}
PAGES = ("/", "/people", "/you", "/ask", "/events", "/chats", "/import", "/requests", "/requests/checks", "/apps", "/checks",
         "/findings", "/runs", "/status", "/status/recovery", "/settings/models", "/settings/analysis", "/settings/schedules")
SWITCHED_OFF = ("/import", "/import/nightly", "/import/logout", "/import/pull", "/import/resume", "/import/dialogs/refresh",
                "/import/login/phone", "/import/login/code", "/import/login/password", "/import/login/cancel",
                "/chats/new-chats", "/ask", "/settings/models/test", "/model-server/check", "/jobs/1/retry", "/apps/tokens",
                "/apps/tokens/1/rotate", "/apps/server-token")


@pytest.fixture
def seeded(conn, monkeypatch, tmp_path):
    """The demo's own data, with the keys its app makes on the first start."""
    from cryptography.fernet import Fernet

    from tealeaves import demo
    for name, value in (("pseudonym.key", Fernet.generate_key().decode()), ("session.key", Fernet.generate_key().decode())):
        (tmp_path / name).write_text(value)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TEALEAVES_DEMO", raising=False)
    return demo.seed()


def _switch(monkeypatch, on: bool):
    monkeypatch.setenv("TEALEAVES_DEMO", "1") if on else monkeypatch.delenv("TEALEAVES_DEMO", raising=False)


def _control(html: str, start: str) -> str:
    """The first tag that begins with these words."""
    at = html.index(start)
    return html[at:html.index(">", at)]


def test_every_page_of_the_demo_says_what_it_is_and_no_page_of_a_real_install_does(seeded, monkeypatch):
    from html import unescape
    person, run = seeded["people"]["Mei Ling Tan"], seeded["pinned_run"]
    pages = (*PAGES, f"/people/{person}", f"/runs/{run}", f"/chats/{seeded['chat']}", "/ask/1", "/ask/2",
             f"/conversations/{seeded['conversation']}", f"/checks/{seeded['checks']['reviewer']}", "/no-such-page")
    c = _client()
    for on in (True, False):
        _switch(monkeypatch, on)
        for path in pages:
            html = unescape(c.get(path, headers=BROWSER).text)
            assert html.count(NOTICE) == on, path
            if not on:
                for words in ("in the demo", "came with the demo", "tag example", "demo-route", "demo-why"):
                    assert words not in html, (path, words)


def test_what_cannot_work_is_refused_by_the_server_in_the_demo_alone(seeded, monkeypatch, conn):
    c = _client()
    _switch(monkeypatch, True)
    before = conn.execute("SELECT (SELECT count(*) FROM jobs), (SELECT count(*) FROM mcp_tokens), (SELECT count(*) FROM questions)").fetchone()
    for path in SWITCHED_OFF:
        r = c.post(path, data={}, follow_redirects=False)
        assert r.status_code == 403 and r.text.startswith("Switched off in the demo"), path
    r = c.post("/import", files={"file": ("result.json", b"{}")}, headers=BROWSER)
    assert r.status_code == 403 and NOTICE.replace("'", "&#39;") in r.text and "an upload would never be read" in r.text
    r = c.post("/ask", data={"question": "When did we last talk about moving?"}, headers={**BROWSER, "hx-request": "true"})
    assert r.status_code == 403 and r.headers["content-type"].startswith("text/plain")
    for pull in ("night", "no"):
        assert c.post("/chats/pulling", data={"pull": pull, "chat": str(seeded["chat"])}).status_code == 403
    conn.rollback()
    assert conn.execute("SELECT (SELECT count(*) FROM jobs), (SELECT count(*) FROM mcp_tokens), (SELECT count(*) FROM questions)").fetchone() == before
    # Keep out works there, on the same address as the choices that don't
    r = c.post("/chats/pulling", data={"pull": "out", "chat": str(seeded["chat"])}, follow_redirects=False)
    assert r.status_code == 303
    conn.rollback()
    assert conn.execute("SELECT excluded FROM chats WHERE id = %s", (seeded["chat"],)).fetchone()[0]
    _switch(monkeypatch, False)
    for path in SWITCHED_OFF:
        assert c.post(path, data={}, follow_redirects=False).status_code != 403, path
    assert c.post("/chats/pulling", data={"pull": "night", "chat": str(seeded["chat"])}, follow_redirects=False).status_code == 303


def test_each_control_that_cannot_work_is_off_with_its_reason_beside_it(seeded, monkeypatch):
    c = _client()
    cases = {"/import": ('<input id="export-file"', 'demo-upload'),
             "/ask": ('<textarea name="question"', 'demo-ask'),
             "/chats": ('<input type="checkbox" role="switch"', 'demo-pull'),
             f"/chats/{seeded['chat']}": ('<input type="checkbox" role="switch"', 'demo-pull'),
             "/apps": ('<button class="primary" disabled', 'demo-new-token')}
    _switch(monkeypatch, True)
    for path, (start, reason) in cases.items():
        html = c.get(path).text
        tag = _control(html, start)
        assert " disabled" in tag and f'aria-describedby="{reason}"' in tag and f'id="{reason}"' in html, path
    html = c.get("/settings/models").text
    assert "No model runs in the demo." in html and 'action="/settings/models/test"' in html
    assert "disabled" in html.split('action="/settings/models/test"')[1].split("</form>")[0]
    _switch(monkeypatch, False)
    for path, (start, _) in cases.items():
        html = c.get(path).text
        if start in html:  # a real install with no token yet has its button on
            assert " disabled" not in _control(html, start), path


def test_the_demo_keeps_the_settings_that_would_have_summaries_written_again(seeded, monkeypatch, conn):
    from tealeaves import config as cfg
    c = _client()
    _switch(monkeypatch, True)
    html = c.get("/settings/analysis").text
    assert "disabled" in _control(html, '<input type="text" inputmode="numeric" id="f-analysis-session_gap_hours"')
    assert "no worker runs to write the summaries again" in html
    r = c.post("/settings/analysis", data={"analysis.session_gap_hours": "9 hours", "analysis.summary_min_messages": "3 messages",
                                           "confirmed": "1"}, follow_redirects=True)
    assert "The demo runs no worker, so the figures stay as they are." in r.text
    conn.rollback()
    now = cfg.Config.load(conn)
    assert now.get("analysis.session_gap_hours") != 9 and now.get("analysis.summary_min_messages") == 3


def test_the_demo_s_examples_are_marked_and_nothing_in_it_looks_stuck(seeded, monkeypatch, conn):
    # a week on, as for someone who tries it later: no backup service has run since, and nothing new has come in
    conn.execute("UPDATE backups SET started_at = started_at - interval '9 days', finished_at = finished_at - interval '9 days'")
    conn.execute("UPDATE imports SET finished_at = finished_at - interval '9 days'")
    conn.commit()
    c = _client()
    _switch(monkeypatch, True)
    status = _flat(c.get("/status").text)
    assert "Everything shown was read beforehand: no worker runs in the demo." in status
    assert "The worker is" not in status and "Last database backup" in status and "days old" not in status
    assert 'class="busy"' not in c.get("/status").text
    overview = _flat(c.get("/").text)
    assert "No worker runs in the demo. The jobs and backups it shows came with it. Example" in overview
    assert "days ago" not in overview
    for path in ("/status", "/status/recovery", "/runs", f"/runs/{seeded['pinned_run']}", "/ask", "/ask/1", "/ask/2",
                 "/settings/models", f"/people/{seeded['people']['Mei Ling Tan']}", "/apps"):
        assert "tag example" in c.get(path).text, path
    waiting = c.get("/ask/2").text
    assert "it gets no answer" in waiting and 'data-live-every="5"' not in waiting
    _switch(monkeypatch, False)
    assert "days old" in _flat(c.get("/status").text)


def test_the_overview_s_first_route_leads_to_pages_that_are_there(seeded, monkeypatch, conn):
    import re
    c = _client()
    _switch(monkeypatch, True)
    route = c.get("/").text.split('class="demo-route"')[1].split("</section>")[0]
    links = re.findall(r'href="([^"]+)"', route)
    assert len(links) == 4 and links[0].startswith("/people/") and links[1].startswith("/conversations/")
    assert links[2].startswith("/runs/") and links[3].endswith("/blob/main/docs/install/requirements.md")
    for link in links[:3]:
        assert c.get(link, follow_redirects=False).status_code == 200, link
    monkeypatch.setenv("TEALEAVES_COMMIT", "a" * 40)
    assert f"/blob/{'a' * 40}/docs/install/requirements.md" in c.get("/").text
    conn.execute("DELETE FROM findings WHERE kind IN ('open_loop', 'label')")  # as after forgetting everyone
    conn.commit()
    route = c.get("/").text.split('class="demo-route"')[1].split("</section>")[0]
    assert re.findall(r'href="([^"]+)"', route) == [links[3].replace("/blob/main/", f"/blob/{'a' * 40}/")]
    _switch(monkeypatch, False)
    assert "Where to start" not in c.get("/").text


def test_a_failed_job_of_the_demo_cannot_be_tried_again(seeded, monkeypatch, conn):
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, attempts) VALUES ('gpu', 'topics', 'x', 'failed', 3)")
    conn.commit()
    _switch(monkeypatch, True)
    html = _client().get("/status").text
    assert "Needs a look" in html and "disabled" in html.split("/retry")[1].split("</form>")[0]
    assert "no worker runs." in html


def test_the_demo_s_sign_in_page_leads_with_its_password_and_a_real_one_never_shows_it(seeded, monkeypatch):
    c = _client()
    _switch(monkeypatch, True)
    said = _flat(c.get("/sign-in").text)
    assert "the password is tealeaves-demo" in said and "ADMIN_PASSWORD" not in said
    _switch(monkeypatch, False)
    for older in (False, True):
        monkeypatch.setenv("TEALEAVES_CONFIG", "config.yaml") if older else monkeypatch.delenv("TEALEAVES_CONFIG", raising=False)
        assert "tealeaves-demo" not in c.get("/sign-in").text


def test_each_reason_is_tied_to_its_control(seeded, monkeypatch, conn):
    conn.execute("""INSERT INTO imports (source, platform, status, started_by, chats_total, chats_done, error, finished_at)
                    VALUES ('api', 'telegram', 'failed', 'pull_now', 5, 2, 'interrupted by a restart', now())""")
    conn.commit()
    c = _client()
    _switch(monkeypatch, True)
    from tealeaves.api import settings_page
    for name in settings_page.CONFIRM:
        section = next(s.id for s in settings_page.SECTIONS for r in s.rows for f in r.fields if f.key == name)
        html, key = c.get(f"/settings/{section}").text, name.replace(".", "-")
        assert f'aria-describedby="demo-f-{key}"' in html and f'id="demo-f-{key}"' in html, key
    html = c.get("/chats").text
    assert 'aria-describedby="demo-resume"' in html
    assert "Telegram" in html.split('id="demo-resume">')[1].split("</span>")[0]
    assert '<noscript><button disabled aria-describedby="demo-pull">Save</button></noscript>' in html
    _switch(monkeypatch, False)
    html = c.get("/chats").text
    assert "Resume now" in html and "demo-resume" not in html and "<noscript><button>Save</button></noscript>" in html


def test_the_demo_promises_no_figures_it_will_not_count(seeded, monkeypatch, conn):
    stay = "The demo runs no worker, so the figures stay as they are."
    c = _client()
    _switch(monkeypatch, True)
    chat, person = str(seeded["chat"]), seeded["people"]["Mei Ling Tan"]
    out = c.post("/chats/pulling", data={"pull": "out", "chat": chat, "back": "chat"}, follow_redirects=True).text
    assert stay in _flat(out) and "next figures" not in out
    back = c.post("/chats/pulling", data={"pull": "in", "chat": chat, "back": "chat"}, follow_redirects=True).text
    assert stay in _flat(back) and "next figures" not in back
    other = next(i for i in seeded["people"].values() if i != person)
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (other,))
    conn.commit()
    for said in (c.post(f"/chats/people/{other}/include", follow_redirects=True).text,
                 c.get(f"/people/{person}/merge/{other}").text,
                 c.post(f"/people/{person}/merge/{other}", follow_redirects=True).text):
        assert stay in _flat(said) and "from the next update" not in said and "re counted again" not in said


def test_the_overview_s_route_skips_a_chat_that_is_kept_out(seeded, monkeypatch, conn):
    c = _client()
    _switch(monkeypatch, True)
    assert "/conversations/" in c.get("/").text.split('class="demo-route"')[1].split("</section>")[0]
    conn.execute("UPDATE chats SET excluded = true WHERE id IN (SELECT chat_id FROM findings WHERE kind = 'open_loop')")
    conn.commit()
    assert "/conversations/" not in c.get("/").text.split('class="demo-route"')[1].split("</section>")[0]


def test_going_back_to_config_yaml_leaves_what_the_demo_keeps(seeded, monkeypatch, conn):
    from tealeaves import config as cfg
    c = _client()
    _switch(monkeypatch, False)
    c.post("/settings/analysis", data={"analysis.session_gap_hours": "9 hours", "analysis.summary_min_messages": "3 messages",
                                       "confirmed": "1"})
    _switch(monkeypatch, True)
    for path in ("/settings/analysis/reset/analysis.session_gap_hours", "/settings/analysis/reset"):
        assert c.post(path, data={"confirmed": "1"}, follow_redirects=False).status_code == 303
    conn.rollback()
    assert cfg.Config.load(conn).get("analysis.session_gap_hours") == 9
    assert cfg.Config.load(conn).get("analysis.summary_min_messages") != 3

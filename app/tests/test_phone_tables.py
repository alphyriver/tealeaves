"""Phone width (#57): every table whose rows end in an action marks that cell td.acts, and under 640px the
stylesheet turns those rows into a stack with the action beside them, buttons at least 44px tall.
Needs DATABASE_URL for the pages (see conftest.py)."""
import os
import re
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[1] / "tealeaves" / "api"


def _phone_css() -> str:
    css = (API / "static" / "tealeaves.css").read_text()
    m = re.search(r"@media \(max-width: 640px\) \{(.*?)\n\}", css, re.S)
    assert m, "no phone-width block"
    return m.group(1)


def test_rows_with_an_action_stack_and_buttons_are_44px():
    css = _phone_css()
    assert "table:has(td.acts) tr { display: grid; grid-template-columns: minmax(0, 1fr) auto;" in css
    assert "table:has(td.acts) tr:not(:has(> td)) { display: none; }" in css  # the header row goes
    assert "table:has(td.acts) th[scope=row] { display: block; grid-column: 1;" in css  # a row header stays, as the first line
    assert re.search(r"td\.acts \{ grid-column: 2; grid-row: 1 / span \d+;", css)
    assert "button, a.button-link { min-height: 44px; }" in css


def test_every_action_column_is_marked():
    """Pull, Track, Exclude, Stop, Include again and the sign-in account actions: each sits in a td.acts, so it stays in view on a phone."""
    for name, action in [("_telegram_connected.html", 'name="pid" value="{{ x.pid }}"'),
                         ("people.html", "compact=True %}{% include"), ("chats.html", "/exclude"),
                         ("privacy.html", "/stop"), ("privacy.html", "/include"),
                         ("_settings_signin.html", "/settings/signin/accounts/")]:
        src = (API / "templates" / name).read_text()
        i = src.index(action)
        cell = src.rfind("<td", 0, i)
        assert src[cell:cell + 16].startswith('<td class="acts"'), (name, action)


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_pages_render_their_actions_in_marked_cells(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.privacy import outbound
    from test_chats_page import _seed

    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    _seed(conn)
    outbound.approve_type(conn, "person_labels")
    conn.commit()
    c = TestClient(app)
    for path, button in [("/chats", "Exclude"), ("/privacy", "Stop")]:
        page = c.get(path).text
        assert re.search(r'<td class="acts">(?:(?!</td>).)*<button>' + button, page, re.S), path

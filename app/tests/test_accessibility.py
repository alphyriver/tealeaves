"""What every page owes a screen reader, a keyboard and a narrow phone (#163), as far as the markup and the stylesheet
show it; e2e/accessibility.py checks the same in a browser, on every page. And what a browser is shown when there is
no page to show. The pages need DATABASE_URL (see conftest.py)."""
import os
import re
from pathlib import Path

import psycopg
import pytest

from tealeaves.privacy import outbound

API = Path(__file__).resolve().parents[1] / "tealeaves" / "api"
TEMPLATES = sorted((API / "templates").glob("*.html"))
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
BROWSER = {"accept": "text/html,application/xhtml+xml"}


def _css() -> str:
    return (API / "static" / "tealeaves.css").read_text()


def _phone_css() -> str:
    return re.search(r"@media \(max-width: 640px\) \{(.*?)\n\}", _css(), re.S).group(1)


def _client(**kw):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app, **kw)


# ---- the markup ----

@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_every_table_has_a_name_and_every_column_a_heading(path):
    src = path.read_text()
    for at in re.finditer(r"<table\b[^>]*>", src):
        named = "aria-label" in at.group(0) or src[at.end():].lstrip().startswith("<caption")
        assert named, f"{path.name}: {at.group(0)} has no name"
    assert not re.search(r"<th\b[^>]*>\s*</th>", src), f"{path.name}: a column with no heading"


def test_the_way_past_the_menu_comes_first_and_leads_to_the_page():
    base = (API / "templates" / "base.html").read_text()
    body = base[base.index("<body"):]
    assert body.index('<a class="skip" href="#main">') < body.index("<nav")
    assert '<main id="main" tabindex="-1">' in base
    assert ".skip:focus" in _css()


def test_a_phone_stacks_the_wide_tables_and_says_what_each_figure_is():
    css = _phone_css()
    assert "table.phone-rows" in css and "content: attr(data-label)" in css
    for path in TEMPLATES:
        for table in re.findall(r'<table class="[^"]*\bphone-rows\b.*?</table>', path.read_text(), re.S):
            for cell in re.findall(r'<td class="[^"]*\bnum\b[^>]*>', table):  # words speak for themselves, a figure doesn't
                assert "data-label" in cell, (path.name, cell)


def test_enlarged_text_grows_everywhere():
    """Someone who sets larger text in the browser gets it on buttons and in fields too, which take the body's size (#660)."""
    sizes = re.findall(r"[{;\s]font(?:-size)?: ([^;}]*)", _css())
    assert len(sizes) > 100 and [s for s in sizes if re.search(r"\dpx", s.partition("/")[0])] == []


def test_the_header_and_a_wrapped_tag_keep_their_distance_when_text_is_enlarged():
    """In rem, so nothing moves at the ordinary size on any phone from 320 px (#660)."""
    css = _css()
    header = re.search(r"@container menu \(max-width: ([\d.]+)rem\) \{[^\n]*\n([^\n]*)", css)
    assert header and ".menu summary { position: static;" in header.group(2)
    assert float(header.group(1)) * 16 < 320 - 2 * 20  # the narrowest phone, less the menu's own margins
    assert re.search(r"\np > \.tag \{[^}]*white-space: normal; line-height: calc\(1em \+ 0\.25rem\);", css)


def test_rows_change_for_enlarged_text_alone():
    """What stands beside something goes under it by the width of the page in its text's own size, so at the ordinary size
    nothing moves from 320 px on, nor from 761 px, where the menu stands beside the page (#660)."""
    css = _css()
    phone, twice, _, wide = (float(w) * 16 for w in re.findall(r"@container page \(max-width: ([\d.]+)rem\)", css))
    assert twice < phone < 320 - 2 * 24  # where you sign in, the page has 1.5rem at each side and is 30rem wide at most
    assert wide < (30 - 2 * 1.5) * 16 and "main.door { border-left: 0; max-width: 30rem; margin: 0 auto; padding: 3.5rem 1.5rem 4rem; }" in css
    assert re.search(r"@media \(min-width: 761px\) \{[^@]*@container page \(max-width: 48rem\) \{[^@]*@container page", css) and wide < 761 - 15 * 16 - 2 * 0.04 * 761 - 1
    assert "container: page / inline-size; padding: 2.25rem clamp(1.25rem, 4vw, 3.5rem) 5rem;" in css
    assert "display: grid; grid-template-columns: 15rem minmax(0, 1fr); min-height: 100vh;" in css


def test_the_widest_tables_scroll_in_a_box_that_moves_nothing_while_they_fit():
    """This one holds at the ordinary size too, in a window up to about 1100 px: the rows stay as wide as the page (#660)."""
    rule = re.search(r"@container page \(max-width: 48rem\) \{(.*?)\n  \}", _css(), re.S).group(1)
    box, rows = re.findall(r"([^\n{]+) \{ ([^}]*)\}", rule)
    assert box[0].strip() == "#chatlist table, table.checks, table.everyone-table, .settings table.accounts"
    assert rows[0].strip() == ":is(#chatlist table, table.checks, table.everyone-table, table.accounts) > tbody"
    assert rows[1].strip() == "display: table; width: 100%;"
    side = {k: float(v) for k, v in re.findall(r"(margin|padding)-inline: (-?[\d.]+)rem", box[1])}
    assert "overflow-x: auto" in box[1] and side["margin"] == -side["padding"] < 0
    # one body holds all of the rows, so the headings stay over their columns
    for page, name in (("chats.html", "chatlist"), ("checks.html", "checks"), ("people.html", "everyone-table"), ("person_merge.html", "everyone-table"),
                       ("_settings_signin.html", "accounts")):
        tables = re.findall(rf'<table class="[^>]*\b{name}\b.*?</table>', (API / "templates" / page).read_text(), re.S)
        assert tables
        for table in tables:
            assert "<thead" not in table and "<tbody" not in table


def test_dates_and_long_names_break_where_they_should():
    css = _css()
    assert re.search(r"td\.when \{[^}]*white-space: nowrap", css)
    assert re.search(r"\nh1 \{ min-width: 0; overflow-wrap: anywhere;", css)
    assert ".chatlist td.name, .stacks td.name { min-width: 11rem; overflow-wrap: anywhere; }" in css


def test_the_menu_opens_again_when_there_is_room_for_it():
    """Turned on its side or zoomed out, a page has no button to open the menu with."""
    assert "narrow.addEventListener('change', function () { menu.open = !narrow.matches; });" in (API / "static" / "page.js").read_text()


def test_a_signed_out_page_stays_readable():
    css = _css()
    assert "body.signed-out main, body.signed-out .menu ol { filter: grayscale(0.75); }" in css
    assert not re.search(r"signed-out main[^}]*opacity", css)


# ---- wording ----

@pytest.mark.parametrize("payload, words", [
    ({"topics_so_far": ["work"]}, "1 topic so far"), ({"topics_so_far": ["work", "food"]}, "2 topics so far"),
    ({"summaries": [1], "messages": [1, 2]}, "1 summary, 2 messages"), ({"address": {"a": 1}}, "1 address"),
    ({"open_loops": [1], "people": [1]}, "1 follow-up, 1 person"), ({"open_loops": [1, 2]}, "2 follow-ups"),
    ({"text": "hi", "quotes": []}, ""), ([1], "1 item"), ([1, 2], "2 items")])
def test_what_a_request_holds_is_counted_in_words_that_agree(payload, words):
    assert outbound.counts(payload) == words


def test_the_name_finder_has_one_name():
    from tealeaves.api.pages.requests import FIND_SOURCES
    assert FIND_SOURCES["presidio"] == "Name finder"
    assert not [p.name for p in TEMPLATES if "Presidio" in p.read_text()]


# ---- when there is no page to show ----

@needs_db
@pytest.mark.parametrize("path", ["/no-such-page", "/people/abc", "/runs/none"])
def test_an_address_nothing_is_at_gets_a_page_that_leads_back(conn, path):
    r = _client().get(path, headers=BROWSER)
    assert r.status_code == 404 and "<h1>Page not found</h1>" in r.text
    assert 'href="/">Open the Overview</a>' in r.text and "Try again" not in r.text
    assert r.headers["cache-control"] == "no-store" and "script-src 'self'" in r.headers["content-security-policy"]


@needs_db
@pytest.mark.parametrize("headers", [{}, {**BROWSER, "hx-request": "true"}, {**BROWSER, "x-tealeaves-live": "1"}])
def test_what_is_not_a_browser_opening_a_page_gets_the_plain_answer(conn, headers):
    c = _client()
    assert c.get("/no-such-page", headers=headers).json() == {"detail": "Not Found"}
    r = c.get("/people/abc", headers=headers)
    assert r.status_code == 422 and r.json()["detail"]


def _breaks(monkeypatch, error):
    from tealeaves import db

    def connect(*a, **k):
        raise error
    monkeypatch.setattr(db, "connect", connect)


@needs_db
def test_an_incomplete_form_says_nothing_was_changed(conn):
    r = _client().post("/chats/new-chats", data={}, headers={**BROWSER, "origin": "http://testserver"})
    assert r.status_code == 422 and "nothing was changed" in " ".join(r.text.split())


def test_with_the_database_away_a_page_says_so_and_offers_another_try(monkeypatch):
    _breaks(monkeypatch, psycopg.OperationalError("connection to 10.0.0.9 refused"))
    r = _client(raise_server_exceptions=False).get("/people", headers=BROWSER)
    assert r.status_code == 503 and "<h1>The database isn&#39;t answering</h1>" in r.text
    assert ">Try again</a>" in r.text and "10.0.0.9" not in r.text


def test_a_fault_never_quotes_itself_and_keeps_the_security_headers(monkeypatch):
    _breaks(monkeypatch, RuntimeError("dinner on Friday"))
    c = _client(raise_server_exceptions=False)
    r = c.get("/people", headers=BROWSER)
    assert r.status_code == 500 and "<h1>Something went wrong</h1>" in r.text and "dinner" not in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    plain = c.get("/people")
    assert (plain.status_code, plain.text) == (500, "Internal Server Error")

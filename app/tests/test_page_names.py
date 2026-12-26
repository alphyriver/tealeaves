"""Page names and addresses that are no longer used stay gone (#356): none is left in the pages, the code, the tests or
the docs, and an address that was in a release still leads to where the page is now, in one step.

When a page is renamed again, add its old name and address here. The changelogs, the migrations already merged and the
dated design documents keep the names they were written with."""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent

# Old names, looked for in every file as written, also where a line break falls between two words.
NAMES = ("Waiting and sent", "Add chats", "Analysis log", "Checks before sending", "checks before sending",
         "check before sending", "Imports and pulls", "All sent requests", "Your style with each person",  # until #356
         "Approvals page", "approvals page", "Privacy page", "Preview page", "Anonymiser preview", "Telegram page",
         "Import card", "Connected apps page", "Integrations", "Everything sent out", "Sent to Claude", "Mood check-in")
# Old names that are also ordinary words: looked for only where the app names a page (a title, the menu, a link).
WORDS = ("Connected apps", "Analysis runs", "Every call", "Reading", "Your chats", "Contents", "Privacy", "Approvals", "Telegram")
# Old address: (an example with something after it, where it leads). None where it was never in a release.
ADDRESSES = {
    "/annotations": ("/annotations", "/events"),
    "/approvals": ("/approvals", "/requests#waiting"),
    "/imports": ("/imports?show=pulls&page=2", "/import/history?show=pulls&page=2"),
    "/integrations": ("/integrations/calls?page=2", "/apps/calls?page=2"),
    "/log": ("/log?run=3", "/findings?run=3"),
    "/outbound": ("/outbound?page=2", "/requests/sent?page=2"),
    "/preview": ("/preview?text=lunch%20at%20noon", "/requests/checks?text=lunch%20at%20noon#sees"),
    "/privacy": ("/privacy?msg=Saved.", "/requests?msg=Saved."),
    "/telegram": ("/telegram?error=wrong_code", "/import?error=wrong_code"),
    "/add-chats": None, "/sharing": None,
}
UNDER = {  # the addresses under them
    "/privacy/sent?page=2": "/requests/sent?page=2",
    "/privacy/finds": "/requests/names",
    "/integrations": "/apps",
}
FORMS = {  # forms on a page left open across the upgrade
    "/telegram/pull": "/import/pull",
    "/imports/resume": "/import/resume",
    "/log": "/findings",
    "/log/4/finding": "/findings/4/finding",
    "/log/4/delete": "/findings/4/delete",
    "/privacy/waiting/4": "/requests/waiting/4",
    "/privacy/approved/topics/stop": "/requests/approved/topics/stop",
    "/privacy/finds": "/requests/names",
    "/privacy/finds/ordinary": "/requests/names/ordinary",
    "/integrations/tokens/5/revoke": "/apps/tokens/5/revoke",
}

HISTORY = re.compile(r"(^|/)CHANGELOG\.md$|/migrations/|^docs/2026-|^app/tests/stability/|^app/tests/test_page_names\.py$")
TEXT = {".py", ".html", ".js", ".css", ".md", ".yaml", ".yml", ".toml", ".sh", ".json", ".example", ""}
# Files that name an old address on purpose.
OLD_ADDRESSES_IN = {
    "app/tests/test_no_human_input.py",   # checks that forms removed earlier stay removed
    "app/tests/test_cov_pages.py", "app/tests/test_life_events_page.py", "app/tests/test_sign_in.py",  # old forms still work
}


def _files():
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in filter(None, listed.split("\0")):
        path = ROOT / name
        if path.suffix in TEXT and path.is_file() and not HISTORY.search(name):
            yield name, path.read_text(encoding="utf-8", errors="ignore")


def _found(pattern: str, name: str, text: str) -> list[str]:
    return [f"{name}:{text.count(chr(10), 0, m.start()) + 1}: {m[0]}" for m in re.finditer(pattern, text)]


def _name_pattern(names) -> str:
    # between two words: spaces, or a line break with the next line's indent and comment sign
    return r"\b(?:" + "|".join(re.escape(n).replace(r"\ ", r"(?: +|\s*\n[ \t]*(?:#[ \t]*)?)") for n in names) + r")\b"


ADDRESS = r"(?<![\w.\-/{}])(?:" + "|".join(map(re.escape, ADDRESSES)) + r")(?![\w.\-])"


def test_no_old_page_name_is_left():
    found = [hit for name, text in _files() for hit in _found(_name_pattern(NAMES), name, text)]
    assert not found, "\n".join(found)


def test_no_page_is_called_by_an_old_name():
    words = "|".join(WORDS)
    named = rf"(?:title %\}}|'|<h1>|<summary>|aria-label=\"|<a [^>]*>)(?:{words})(?:\{{% endblock|'[,)]|</h1>|</summary>|\"|</a>)"
    found = [hit for name, text in _files() if name.startswith("app/tealeaves/api/templates/") for hit in _found(named, name, text)]
    assert not found, "\n".join(found)


def test_no_old_address_is_left_outside_the_redirects():
    found = []
    for name, text in _files():
        if name == "app/tealeaves/api/app.py":
            text = text.split("-- moved pages")[0]
        if name not in OLD_ADDRESSES_IN:
            found += _found(ADDRESS, name, text)
    assert not found, "\n".join(found)


def test_the_search_finds_what_it_should():
    """The searches above pass when they find nothing, so they are tried on lines that must be caught."""
    names, page = _name_pattern(NAMES), ' href="{}"'
    for line in ("on Waiting and sent.", "the Add\n    # chats page", "The\n   checks before sending"):
        assert re.search(names, line), line
    for ok in ("connected apps included", "the privacy checks", "a connected app", "an analysis run"):
        assert not re.search(names, ok), ok
    for old in ADDRESSES:
        assert re.search(ADDRESS, page.format(old)) and re.search(ADDRESS, page.format(old + "/4?page=2#top"))
    for ok in ("/settings/sharing", "tealeaves/privacy/gate.py", "/var/log", "/import/history", "/chats/imports", "/logout"):
        assert not re.search(ADDRESS, page.format(ok)), ok


needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@pytest.fixture
def key(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


@needs_db
def test_a_released_address_leads_to_its_page_in_one_step(conn, key):
    client = _client()
    for old, new in [*filter(None, ADDRESSES.values()), *UNDER.items()]:
        r = client.get(old, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (308, new), old
        assert client.get(new, follow_redirects=False).status_code == 200, new
    for bare in ADDRESSES:
        assert client.get(bare, follow_redirects=False).status_code == (308 if ADDRESSES[bare] else 404), bare
    assert client.get("/privacyx", follow_redirects=False).status_code == 404


@needs_db
def test_an_old_form_stays_a_post_and_reaches_a_form(conn):
    from starlette.routing import Match
    from tealeaves.api.app import app
    client = _client()
    for old, new in FORMS.items():
        r = client.post(old, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (308, new), old
        form = {"type": "http", "method": "POST", "path": new, "headers": []}
        assert any(r.matches(form)[0] == Match.FULL for r in app.routes), new

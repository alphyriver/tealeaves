"""Status takes in the Telegram pull history (#37): what started each pull, how far a running one has got,
the latest few imports with the rest on /imports (50 to a page), and step notes that say what they wait for.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _get(path: str) -> str:
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get(path).text


def _imports(conn, n: int, source: str = "api") -> None:
    for _ in range(n):
        conn.execute("INSERT INTO imports (platform, source, status) VALUES ('telegram', %s, 'done')", (source,))


def test_a_requested_pull_carries_its_reason(conn):
    from tealeaves import importer_service
    importer_service.request_pull(conn, "resume")
    conn.commit()
    assert importer_service.pull_requested()[1] == "resume"
    assert importer_service.pull_requested() is None  # taken once
    importer_service.request_pull(conn)
    conn.commit()
    assert importer_service.pull_requested()[1] == "pull_now"


def test_status_says_what_started_each_pull_and_where_a_running_one_is(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("INSERT INTO imports (platform, source, status, started_by) VALUES "
                 "('telegram', 'api', 'done', 'schedule'), ('telegram', 'api', 'done', 'pull_now')")
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title) VALUES ('77', 'group', 'Climbing group')")
    run = conn.execute("""INSERT INTO imports (platform, source, started_by, chats_total, chats_done, current_chat)
                          VALUES ('telegram', 'api', 'pull_now', 14, 3, '77') RETURNING id""").fetchone()[0]
    conn.commit()
    chats = _get("/chats")  # the imports table is on Chats since #222
    row = chats.split(f'data-import="{run}"')[1].split("</tr>")[0]
    assert "Running: Climbing group" in row and "3 of 14 chats done" in row and "Started with Pull now" in row
    assert "Nightly" in chats
    page = _get("/status")
    assert "A Telegram pull is running: 3 of 14 chats done," in page
    assert "Pulling from Telegram: 0 new so far" in page
    assert re.search(r"Moods scored</p>.*?; the rest once the import ends", page, re.S)


def test_status_shows_the_latest_six_and_links_to_the_rest(conn):
    _imports(conn, 9)
    conn.commit()
    page = _get("/chats")
    imports = page.split('data-key="imports"')[1].split("</section>")[0]
    assert imports.count("data-import=") == 6
    assert '<a href="/imports">See all 9 imports and pulls</a>, 50 to a page.' in imports
    assert '<a href="/import">Add chats</a>' in imports


def test_status_links_to_no_list_when_everything_fits(conn):
    _imports(conn, 2)
    conn.commit()
    assert 'href="/imports"' not in _get("/chats").split('data-key="imports"')[1].split("</section>")[0]


def test_the_full_list_pages_at_fifty_and_keeps_the_filter_in_the_url(conn):
    _imports(conn, 110)
    _imports(conn, 3, source="desktop_json")
    conn.commit()
    page = _get("/imports?page=2")
    assert page.count("data-import=") == 50
    assert "51–100 of 113" in page
    assert 'href="/imports?page=1" rel="prev">Previous</a>' in page and 'href="/imports?page=3" rel="next">Next</a>' in page
    assert re.search(r'href="/imports\?page=2" aria-current="page">2</a>', page)

    uploads = _get("/imports?show=uploads")
    assert uploads.count("data-import=") == 3 and "1–3 of 3" in uploads
    assert '<span aria-current="true">Uploaded exports</span>' in uploads
    assert 'aria-label="Pages"' in uploads and "Next</a>" not in uploads.split('aria-label="Pages"')[1]

    pulls = _get("/imports?show=pulls&page=99")  # past the end: the last page
    assert "101–110 of 110" in pulls and 'href="/imports?show=pulls&amp;page=2" rel="prev"' in pulls
    assert _get("/imports?show=nonsense").count("data-import=") == 50  # an unknown filter shows everything


def test_the_full_list_when_empty(conn):
    page = _get("/imports?show=pulls")
    assert "No Telegram pulls yet." in page and 'aria-label="Pages"' not in page


def test_the_lede_counts_only_chats_that_are_analysed(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, excluded)
                    VALUES ('telegram', 'x1', 'group', 'Kept out', true)""")
    conn.commit()
    assert re.search(r"messages in the 1 chat you analyse", _get("/status"))


def test_profiles_wait_for_summaries(conn):
    from test_reading_pages import _seed
    _seed(conn)
    conn.execute("INSERT INTO jobs (type, queue, dedupe_key) VALUES ('session_summary', 'gpu', 'test-summary')")
    conn.commit()
    assert re.search(r"Profiles</p>.*?Waits for summaries", _get("/status"), re.S)


def test_import_times_show_in_the_configured_timezone(conn, singapore):
    conn.execute("""INSERT INTO imports (platform, source, status, started_at)
                    VALUES ('telegram', 'api', 'done', '2026-12-19 16:22:00+00')""")
    conn.commit()
    assert "20 Dec, 00:22" in _get("/imports")  # in Asia/Singapore, as configured

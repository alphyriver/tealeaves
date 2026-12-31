"""Each page of the browser checks starts from the demo's seed (e2e/seed_again.py, #597), and the pages say at which widths they
have a picture. e2e/alone.py asks the server for every page in two orders. Needs DATABASE_URL (see conftest.py)."""
import os

import pytest

from e2e import seed_again as again
from e2e.screenshots import WIDTHS

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def seed(conn, monkeypatch):
    """A person with a chat, two settings and a deleted row, kept as the seed."""
    monkeypatch.setattr(again, "SEED", {})
    conn.execute("INSERT INTO persons (display_name) VALUES ('Ana'), ('Ben'), ('Cleo')")
    conn.execute("DELETE FROM persons WHERE display_name = 'Cleo'")
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id) SELECT 'telegram', '1', 'direct', min(id) FROM persons")
    conn.execute("INSERT INTO settings (key, value) VALUES ('a', '1'), ('b', '2')")
    conn.commit()
    assert again.seed_again() == []  # the first call only keeps it
    yield
    conn.rollback()
    conn.execute("DROP SCHEMA e2e CASCADE")  # with the triggers that call its function
    conn.commit()


def _all(conn):
    out = {t: sorted(map(str, conn.execute(f"SELECT * FROM {t}").fetchall())) for t in ("persons", "chats", "settings", "jobs")}
    conn.commit()
    return out


@needs_db
def test_what_a_page_changed_is_put_back_and_nothing_else_is_touched(conn, seed):
    before = _all(conn)
    conn.execute("INSERT INTO persons (display_name) VALUES ('Dana')")
    conn.execute("UPDATE settings SET value = '3' WHERE key = 'a'")
    conn.execute("DELETE FROM settings WHERE key = 'b'")
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'topics', 'x')")
    conn.commit()
    assert again.seed_again() == ["jobs", "persons", "settings"] and _all(conn) == before
    assert again.seed_again() == []  # and that isn't a change of its own


@needs_db
def test_emptied_tables_come_back_with_what_points_at_them(conn, seed):
    before = _all(conn)
    conn.execute("TRUNCATE persons CASCADE")
    conn.commit()
    assert {"persons", "chats"} <= set(again.seed_again()) and _all(conn) == before
    with pytest.raises(Exception, match="foreign key"):  # still looked after
        conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id) VALUES ('telegram', '2', 'direct', 99)")


@needs_db
def test_a_statement_that_changes_no_row_isnt_a_change(conn, seed):
    conn.execute("UPDATE settings SET value = value")
    conn.execute("DELETE FROM persons WHERE false")
    conn.commit()
    assert again.seed_again() == []


@needs_db
def test_the_next_row_gets_the_number_it_would_have_got(conn, seed):
    """Also after a write that was taken back: a page that shows a number, or has one in its address, shows the same."""
    def add():
        return conn.execute("INSERT INTO persons (display_name) VALUES ('Eve') RETURNING id").fetchone()[0]
    assert add() == 4
    conn.rollback()
    again.seed_again()
    assert add() == 4


@needs_db
def test_another_run_on_the_same_database_keeps_the_seed_it_finds(conn, seed):
    again.SEED.clear()
    conn.execute("INSERT INTO settings (key, value) VALUES ('c', '3')")
    conn.commit()
    now = _all(conn)
    assert again.seed_again() == [] == again.seed_again()
    conn.execute("DELETE FROM settings")
    conn.commit()
    assert again.seed_again() == ["settings"] and _all(conn) == now


def test_a_page_says_at_which_widths_it_has_a_picture():
    """The pages themselves need the seed, so this reads the file."""
    import re
    from pathlib import Path
    src = (Path(again.__file__).parent / "screenshots.py").read_text()
    said = re.findall(r'"pictures": \(([^)]*)\)', src)
    assert said
    assert all(w.strip(' "') in WIDTHS for one in said for w in one.split(",") if w.strip())

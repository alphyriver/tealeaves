"""The People count in the menu and on the Status page.

Your own person row is tracked (it carries your side of every chat), so a plain count of tracked rows
showed one more person than you track. Excluded and forgotten people are not counted either.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def test_counts_only_the_people_you_track(conn):
    from tealeaves import config as cfg
    from tealeaves.api.pages.shared import TRACKED_PEOPLE

    def person(name, **flags):
        cols = ", ".join(["display_name", *flags])
        marks = ", ".join(["%s"] * (1 + len(flags)))
        return conn.execute(f"INSERT INTO persons ({cols}) VALUES ({marks}) RETURNING id",
                            (name, *flags.values())).fetchone()[0]

    me = person("Me", tracked=True)
    cfg.set_state(conn, "me_person_id", me)
    person("Ana", tracked=True)
    person("Ben", tracked=False)
    person("Cleo", tracked=True, excluded=True)
    forgotten = person("Forgotten person", tracked=True)
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (forgotten,))

    assert conn.execute(TRACKED_PEOPLE).fetchone()[0] == 1


def test_counts_without_a_self_row_yet(conn):
    from tealeaves.api.pages.shared import TRACKED_PEOPLE
    conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana', true)")
    assert conn.execute(TRACKED_PEOPLE).fetchone()[0] == 1

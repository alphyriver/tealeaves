"""Collation versions (#196): db.collation_mismatches finds a database whose recorded collation version is not the
server's, migrate() logs it, and the Status page shows a notice for it. The mismatch is made inside a transaction
that is rolled back, so no other test sees it. Needs DATABASE_URL as a superuser (see conftest.py)."""
import logging
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TITLE = "The database&#39;s text indexes may sort in an old order."


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def test_a_database_with_the_servers_version_is_not_listed(conn):
    from tealeaves import db
    names = [n for n, _, _ in db.collation_mismatches(conn)]
    assert conn.execute("SELECT current_database()").fetchone()[0] not in names


def test_an_old_recorded_version_is_listed_until_it_matches_again(conn):
    from tealeaves import db
    name = conn.execute("SELECT current_database()").fetchone()[0]
    actual = conn.execute("SELECT pg_database_collation_actual_version(oid) FROM pg_database WHERE datname = %s",
                          (name,)).fetchone()[0]
    if actual is None:
        pytest.skip("this server's collation has no version")
    try:
        conn.execute("UPDATE pg_database SET datcollversion = '0.1-old' WHERE datname = %s", (name,))
        assert (name, "0.1-old", actual) in db.collation_mismatches(conn)
        conn.execute("UPDATE pg_database SET datcollversion = NULL WHERE datname = %s", (name,))
        assert name not in [n for n, _, _ in db.collation_mismatches(conn)]  # no version recorded, as template0
    finally:
        conn.rollback()
    assert name not in [n for n, _, _ in db.collation_mismatches(conn)]


def test_migrate_logs_each_mismatch(conn, monkeypatch, caplog):
    from tealeaves import db
    monkeypatch.setattr(db, "collation_mismatches", lambda c: [("example", "2.36", "2.41")])
    with caplog.at_level(logging.WARNING):
        db.migrate()
    assert any("database example records collation version 2.36" in r.getMessage()
               and "Collation versions" in r.getMessage() for r in caplog.records)


def test_status_shows_a_notice_only_while_a_version_differs(conn, monkeypatch):
    from tealeaves import db
    client = _client()
    assert TITLE not in client.get("/status").text
    monkeypatch.setattr(db, "collation_mismatches", lambda c: [("example", "2.36", "2.41")])
    page = client.get("/status").text
    assert TITLE in page
    assert "example: set up with 2.36, the server has 2.41" in page
    assert "Collation versions in docs/upgrading-postgres.md" in page

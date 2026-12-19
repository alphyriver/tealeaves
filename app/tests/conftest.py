"""Shared fixtures.

Tests that need a database take the conn fixture: DATABASE_URL must point at a pgvector Postgres that the
tests may wipe (CI starts one). Each such test module skips itself when DATABASE_URL is unset.
"""
import pytest


@pytest.fixture()
def conn():
    """A migrated database with every table emptied."""
    from tealeaves import db
    db.migrate()
    with db.connect() as c:
        tables = [r[0] for r in c.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
        c.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
        c.commit()
        yield c
        c.rollback()

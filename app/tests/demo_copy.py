"""The demo's data for tests, made once in each process that runs tests and copied from then on: making it takes 15 to
20 seconds, and some 27 tests start from it (#671)."""
import os

import pytest
from psycopg import sql

KEYS = ("pseudonym.key", "session.key", "sealing.key")
_made = {}  # what seed() gave back, the keys it was made with and what it stored


def _tables(conn) -> list[tuple[str, list[str]]]:
    """Every table but the list of migrations, with the columns that can be written."""
    return conn.execute("""SELECT c.relname, array_agg(a.attname::text ORDER BY a.attnum) FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
                           WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND c.relname <> 'schema_migrations'
                             AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = '' GROUP BY 1 ORDER BY 1""").fetchall()


def _copy(way: str, table: str, columns: list[str]) -> sql.Composed:
    return sql.SQL("COPY {} ({}) " + way + " (FORMAT binary)").format(sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))


def stored(conn) -> dict:
    """All that is stored: {"rows": {table: (columns, its rows)}, "next": {sequence: the last number it gave, if any}}."""
    rows = {}
    for table, columns in _tables(conn):
        with conn.cursor().copy(_copy("TO STDOUT", table, columns)) as copy:
            rows[table] = (columns, b"".join(copy))
    return {"rows": rows, "next": dict(conn.execute("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public'").fetchall())}


def put_back(conn, kept: dict) -> None:
    """Store it again, in a database whose tables are empty."""
    conn.execute("SET LOCAL session_replication_role = replica")  # no trigger looks at a row before what it points at is there
    for table, (columns, rows) in kept["rows"].items():
        with conn.cursor().copy(_copy("FROM STDIN", table, columns)) as copy:
            copy.write(rows)
    for sequence, last in kept["next"].items():
        if last is not None:
            conn.execute("SELECT setval(%s::regclass, %s)", (sql.Identifier(sequence).as_string(conn), last))
    conn.commit()


def fill(conn, secrets) -> dict:
    """The demo's data in the database of conn, which is empty, with the keys it was made with in the folder secrets."""
    from cryptography.fernet import Fernet

    from tealeaves import demo

    keys = _made.get("keys") or {name: Fernet.generate_key().decode() for name in KEYS}
    for name, key in keys.items():
        (secrets / name).write_text(key)
    if _made:
        put_back(conn, _made["stored"])
    else:
        with pytest.MonkeyPatch.context() as own:  # not with the settings of the test that comes first: the others get the same data
            for name in [n for n in os.environ if n.startswith("TEALEAVES__") or n == "TEALEAVES_CONFIG"]:
                own.delenv(name)
            ids = demo.seed()
        _made.update(ids=ids, keys=keys, stored=stored(conn))
        conn.commit()
    return _made["ids"]

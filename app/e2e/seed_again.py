"""Each page starts from the demo's seed, whichever pages came before it (#597). What a page's setup or the app itself writes is
taken back before the next one: the first call keeps every row of the seed, triggers note which tables change, and only those
are put back. Without this, a picture could depend on the order in which the pages are taken."""
from __future__ import annotations

from psycopg import sql

SEED: dict = {}  # {table: (its columns, its rows as COPY writes them)}, and {"": where each sequence stood}

NOTE = """
DROP SCHEMA IF EXISTS e2e CASCADE;  -- of an earlier run on this database, with its triggers
CREATE SCHEMA e2e;
CREATE TABLE e2e.written (name text PRIMARY KEY);
CREATE FUNCTION e2e.note() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
    INSERT INTO e2e.written VALUES (TG_TABLE_NAME) ON CONFLICT DO NOTHING; RETURN NULL; END $$"""
# For each row, as a statement that changes none would be noted too; the first one is all it takes.
ON_EACH = """
CREATE TRIGGER e2e_rows AFTER INSERT OR DELETE ON {} FOR EACH ROW EXECUTE FUNCTION e2e.note();
CREATE TRIGGER e2e_changes AFTER UPDATE ON {} FOR EACH ROW WHEN (OLD IS DISTINCT FROM NEW) EXECUTE FUNCTION e2e.note();
CREATE TRIGGER e2e_all AFTER TRUNCATE ON {} FOR EACH STATEMENT EXECUTE FUNCTION e2e.note()"""


def seed_again() -> list[str]:
    """Put the seed back. Returns the tables that had changed."""
    from tealeaves import db
    with db.tx() as conn:
        if not SEED:
            _keep(conn)
            return []
        changed = [r[0] for r in conn.execute("SELECT name FROM e2e.written ORDER BY 1")]
        if changed:
            conn.execute("SET LOCAL session_replication_role = replica")  # no trigger, and no look at what a row points at
            for table in changed:
                columns, rows = SEED[table]
                conn.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))
                with conn.cursor().copy(_copy(table, columns, "FROM STDIN")) as copy:
                    copy.write(rows)
            conn.execute("DELETE FROM e2e.written WHERE name = ANY(%s)", (changed,))  # not one that the server noted just now
        for sequence, last in SEED[""].items():  # also one that a write which failed has moved on
            conn.execute("SELECT setval(%s::regclass, %s, %s)", (sql.Identifier(sequence).as_string(conn), last or 1, last is not None))
        return changed


def _copy(table: str, columns: list[str], way: str) -> sql.Composed:
    return sql.SQL("COPY {} ({}) " + way + " (FORMAT binary)").format(sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))


def _keep(conn) -> None:
    conn.execute(NOTE)
    for table, columns in conn.execute(
            """SELECT c.relname, array_agg(a.attname::text ORDER BY a.attnum) FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
               WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
                 AND a.attgenerated = '' GROUP BY 1""").fetchall():
        with conn.cursor().copy(_copy(table, columns, "TO STDOUT")) as copy:
            SEED[table] = columns, b"".join(copy)
        conn.execute(sql.SQL(ON_EACH).format(*[sql.Identifier(table)] * 3))
    SEED[""] = dict(conn.execute("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public'").fetchall())

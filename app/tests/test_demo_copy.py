"""The copy of the demo that tests start from (demo_copy.py) is the demo itself (#671). Needs DATABASE_URL (see conftest.py)."""
import demo_copy

from test_run_pins import needs_db


@needs_db
def test_a_copy_holds_all_that_the_demo_stored(seeded, conn):
    made = demo_copy.stored(conn)
    filled = {table for table, (_columns, rows) in made["rows"].items() if len(rows) > 21}  # what COPY writes of an empty table
    assert {"messages", "sessions", "findings", "metric_rollups", "person_photos", "settings"} <= filled
    conn.execute("TRUNCATE " + ", ".join(made["rows"]) + " RESTART IDENTITY CASCADE")
    demo_copy.put_back(conn, made)
    assert demo_copy.stored(conn) == made
    # the next row gets a number of its own, and what a row points at is looked at again
    last = conn.execute("SELECT max(id) FROM persons").fetchone()[0]
    assert conn.execute("INSERT INTO persons (display_name) VALUES ('Next') RETURNING id").fetchone()[0] > last
    assert conn.execute("SHOW session_replication_role").fetchone()[0] == "origin"


@needs_db
def test_a_test_starts_with_nothing_and_with_every_number_at_1(conn, seeded):
    from conftest import empty
    conn.execute("DELETE FROM questions")  # its rows are gone, and its numbers go on
    conn.commit()
    assert demo_copy.stored(conn)["next"]["questions_id_seq"]
    empty(conn)
    left = demo_copy.stored(conn)
    assert all(len(rows) == 21 for _columns, rows in left["rows"].values()) and not any(left["next"].values())

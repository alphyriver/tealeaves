"""The copy of the demo that tests start from (demo_copy.py) is the demo itself (#671). Needs DATABASE_URL (see conftest.py)."""
import struct

import demo_copy

from test_run_pins import needs_db


def _in_order(kept: dict) -> dict:
    """What demo_copy.stored() read, with each table's rows sorted: Postgres may store them in another order when they are written again."""
    def rows(data: bytes) -> list[bytes]:  # as COPY writes them: 19 bytes, then each row's number of fields and each field's length
        found, at = [], 19
        while (fields := struct.unpack_from("!h", data, at)[0]) >= 0:
            start, at = at, at + 2
            for _ in range(fields):
                at += 4 + max(0, struct.unpack_from("!i", data, at)[0])
            found.append(data[start:at])
        return sorted(found)
    return {"rows": {table: (columns, rows(data)) for table, (columns, data) in kept["rows"].items()}, "next": kept["next"]}


@needs_db
def test_a_copy_holds_all_that_the_demo_stored(seeded, conn):
    made, seeds = demo_copy.stored(conn), _in_order(demo_copy._made["stored"])
    assert _in_order(made) == seeds  # what seed() stored, also when an earlier test made it and this is a copy
    filled = {table for table, (_columns, rows) in made["rows"].items() if len(rows) > 21}  # what COPY writes of an empty table
    assert {"messages", "sessions", "findings", "metric_rollups", "person_photos", "settings"} <= filled
    conn.execute("TRUNCATE " + ", ".join(made["rows"]) + " RESTART IDENTITY CASCADE")
    demo_copy.put_back(conn, made)
    assert _in_order(demo_copy.stored(conn)) == seeds
    # the next row gets a number of its own, and what a row points at is looked at again
    last = conn.execute("SELECT max(id) FROM persons").fetchone()[0]
    assert conn.execute("INSERT INTO persons (display_name) VALUES ('Next') RETURNING id").fetchone()[0] > last
    assert conn.execute("SHOW session_replication_role").fetchone()[0] == "origin"


@needs_db
def test_a_test_starts_with_nothing_and_with_every_number_at_1(conn, seeded):
    from conftest import empty
    conn.execute("DELETE FROM questions")  # its rows are gone, and its numbers go on
    conn.execute("SELECT setval('pseudonym_numbers_person', 50, false)")  # as migration 060 sets it: it looks unused
    conn.commit()
    assert demo_copy.stored(conn)["next"]["questions_id_seq"]
    empty(conn)
    assert conn.execute("SELECT nextval('pseudonym_numbers_person')").fetchone()[0] == 1
    empty(conn)
    left = demo_copy.stored(conn)
    assert all(len(rows) == 21 for _columns, rows in left["rows"].values()) and not any(left["next"].values())


@needs_db
def test_a_transaction_that_an_earlier_test_left_open_is_noticed(conn):
    import pytest
    from conftest import nobody_else_writes

    from tealeaves import db
    with db.connect() as left:
        left.execute("INSERT INTO persons (display_name) VALUES ('Left')")
        with pytest.raises(AssertionError, match="left a transaction open"):
            nobody_else_writes(conn, seconds=0.2)
        left.rollback()
        nobody_else_writes(conn, seconds=0.2)

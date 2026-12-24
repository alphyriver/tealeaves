"""Saved ratings of people (#54), kept but no longer asked for or shown (#39): the rank helpers the pages use,
the app's Big Five from a label, and the saved ratings staying inside the app (Forget, merging, the Grafana role,
no MCP tool). The pure tests need nothing; the rest need DATABASE_URL (see conftest.py) and skip without it.
"""
import json
import os

import pytest

from tealeaves import ratings

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _rate(conn, pid, instrument="ios", items=(4,)):
    """A rating saved before #39, as the table holds it."""
    conn.execute("INSERT INTO ratings (person_id, instrument, items) VALUES (%s, %s, %s)", (pid, instrument, list(items)))


def test_ordinals():
    assert [ratings.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th"]


def test_ranks_share_a_place_on_the_same_score():
    values = {1: 6.0, 2: 5.0, 3: 5.0, 4: 2.0}
    assert ratings._rank(values, 1) == "1st"
    assert ratings._rank(values, 2) == "joint 2nd"
    assert ratings._rank(values, 4) == "4th"


def test_the_apps_big_five_ignores_other_and_broken_entries():
    labels = {"big_five": {"openness": {"score": 9}, "extraversion": {"score": "high"}, "warmth": {"score": 3},
                           "agreeableness": "4"}}
    assert ratings.model_big_five(labels) == {"openness": 5.0}
    assert ratings.model_big_five(None) == {}


def _person(conn, name, labels=None):
    pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
    if labels is not None:
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                        VALUES ('label', %s, %s, 'local', 'local-reader', 'v1', %s::jsonb)""",
                     (f"label|{pid}", pid, json.dumps({"big_five": labels})))
    return pid


@needs_db
def test_forget_deletes_their_ratings(conn):
    from tealeaves.privacy import forget
    pid, other = _person(conn, "Ana"), _person(conn, "Ben")
    _rate(conn, pid)
    _rate(conn, pid, "tipi", [4] * 10)
    _rate(conn, other)
    forget.forget(conn, pid)
    assert conn.execute("SELECT count(*) FROM ratings WHERE person_id = %s", (pid,)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM ratings WHERE person_id = %s", (other,)).fetchone()[0] == 1


@needs_db
def test_merging_people_keeps_both_histories(conn):
    from tealeaves import config as cfg
    from tealeaves import db, people_merge
    db.ensure_me(conn, cfg.Config.load(conn))
    keep, gone = _person(conn, "Ana"), _person(conn, "Ana T")
    _rate(conn, keep, items=(3,))
    _rate(conn, gone, items=(5,))
    people_merge.merge(conn, keep, gone)
    assert sorted(i[0] for i, _ in ratings.history(conn, keep, "ios")) == [3, 5]


@needs_db
def test_the_grafana_role_cannot_read_ratings(conn):
    ok = conn.execute("SELECT has_table_privilege('grafana_ro', 'ratings', 'SELECT')").fetchone()[0]
    assert ok is False


def test_no_connected_app_tool_reads_ratings():
    from pathlib import Path
    from tealeaves import mcp_server
    src = "".join(p.read_text() for p in Path(mcp_server.__file__).parent.glob("*.py"))
    assert "FROM ratings" not in src and "tealeaves import ratings" not in src and "import ratings" not in src

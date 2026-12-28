"""The clock of the pictures (#442): it stands still for the app and for its database, and for nothing else."""
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")

# In a process of its own, as it changes the app's modules.
IN_THE_PICTURES = """
from datetime import date, datetime, timedelta, timezone
from tealeaves import db
from e2e import clock

db.migrate()  # a database from before keeps the real clock in its tables' defaults
clock.stop()
clock.same_tokens()
from tealeaves import auth, config, demo, health, jobs, model_download
from tealeaves.mcp_server import tokens

def close(at):
    return timedelta() <= at - clock.AT < timedelta(seconds=1)

assert close(clock.now()) and close(demo.datetime.now(timezone.utc))
assert close(datetime.fromtimestamp(model_download.time.time(), timezone.utc))
assert isinstance(datetime.now(), health.datetime) and not isinstance("now", health.datetime)
assert demo.datetime(2026, 1, 2, tzinfo=timezone.utc) == datetime(2026, 1, 2, tzinfo=timezone.utc)
assert demo.datetime.fromisoformat("2026-01-02") == datetime(2026, 1, 2) and model_download.time.monotonic() > 0
assert demo.date.today() == clock.AT.astimezone().date() and type(demo.date(2026, 1, 2)) is date
with db.connect() as conn:
    first, later, dice = conn.execute("SELECT now(), clock_timestamp(), random()").fetchone()
    assert close(first) and first <= later < clock.AT + timedelta(seconds=1) and dice == 0.5
    assert close(conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('cpu', 'x', 'x') RETURNING created_at").fetchone()[0])
    conn.rollback()
assert tokens.new_value() != tokens.new_value() and tokens.new_value().startswith(tokens.PREFIX)
"""


def test_the_app_and_its_database_stop_at_one_moment():
    app = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-c", IN_THE_PICTURES], cwd=app, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:  # anything else on that database has the real clock
        for path in ("pg_catalog, public", "public, pg_catalog"):
            conn.execute(f"SET search_path = {path}")
            assert conn.execute("SELECT now() = pg_catalog.now() AND abs(extract(epoch FROM clock_timestamp() - now())) < 60"
                                " AND random() <> random()").fetchone()[0]

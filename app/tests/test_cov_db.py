"""Database helpers (db.py): where the connection string comes from, tx() committing or rolling back,
wait_for_db retrying until Postgres answers, migrations running once, the Grafana role's password being set
from secrets, and the owner's person row. Needs DATABASE_URL (see conftest.py)."""
import os
import re
import secrets as pysecrets

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def no_url(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    for k in ("POSTGRES_PASSWORD", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_DB"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def test_database_url_wins():
    from tealeaves import db
    assert db.dsn() == os.environ["DATABASE_URL"]


def test_dsn_defaults_to_the_compose_service(no_url):
    from tealeaves import db
    assert db.dsn() == "postgresql://tealeaves:tealeaves@postgres:5432/tealeaves"


def test_dsn_from_environment_and_password_secret(no_url, monkeypatch):
    from tealeaves import db
    monkeypatch.setenv("POSTGRES_PASSWORD", "from-env")
    monkeypatch.setenv("POSTGRES_HOST", "db.lan")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    monkeypatch.setenv("POSTGRES_USER", "reader")
    monkeypatch.setenv("POSTGRES_DB", "archive")
    assert db.dsn() == "postgresql://reader:from-env@db.lan:6543/archive"
    (no_url / "postgres_password").write_text("from-secret\n")
    assert db.dsn() == "postgresql://reader:from-secret@db.lan:6543/archive"  # the secret file wins


def test_dsn_takes_any_password(no_url, monkeypatch):
    """#369: the password can be one you chose, so an @, a / or a % in it mustn't end the address early."""
    from psycopg.conninfo import conninfo_to_dict
    from tealeaves import db
    from tealeaves.notebooks import _ro
    odd = "p@ss/w%20rd:#?&= é"
    (no_url / "postgres_password").write_text(odd)
    (no_url / "grafana_db_password").write_text(odd)
    for address, user in ((db.dsn(), "tealeaves"), (_ro.dsn(), "grafana_ro")):
        got = conninfo_to_dict(address)
        assert (got["password"], got["user"], got["host"], got["dbname"]) == (odd, user, "postgres", "tealeaves")


def test_tx_commits_on_success_and_rolls_back_on_error(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    with db.tx() as c:
        cfg.set_state(c, "kept", 1)
    with pytest.raises(RuntimeError):
        with db.tx() as c:
            cfg.set_state(c, "dropped", 2)
            raise RuntimeError("boom")
    assert cfg.get_state(conn, "kept") == 1
    assert cfg.get_state(conn, "dropped") is None


def test_wait_for_db_retries_until_postgres_answers(monkeypatch):
    from tealeaves import db
    real = db.connect
    tries, sleeps = [], []

    def flaky(*a, **k):
        tries.append(1)
        if len(tries) < 3:
            raise psycopg.OperationalError("not up yet")
        return real(*a, **k)

    monkeypatch.setattr(db, "connect", flaky)
    monkeypatch.setattr(db.time, "sleep", sleeps.append)
    db.wait_for_db(timeout=60)
    assert len(tries) == 3 and sleeps == [2, 2]


def test_wait_for_db_gives_up_after_the_timeout(monkeypatch):
    from tealeaves import db

    def down(*a, **k):
        raise psycopg.OperationalError("refused")

    times = [1000.0, 1000.0, 1100.0]  # the deadline, a first failed try within it, a later one past it
    monkeypatch.setattr(db, "connect", down)
    monkeypatch.setattr(db.time, "time", lambda: times.pop(0) if len(times) > 1 else times[0])
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    with pytest.raises(psycopg.OperationalError):
        db.wait_for_db(timeout=30)


def test_migrations_apply_once(conn):
    from tealeaves import db
    assert db.migrate() == []  # conftest already migrated
    names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY name")]
    assert names[0] == "001_init.sql" and len(names) == len(set(names))
    # of config.yaml, only the chats to leave out are kept in the settings table
    assert [r[0] for r in conn.execute("SELECT key FROM settings WHERE source = 'yaml'")] == ["filters.exclude"]


def test_migrate_sets_the_grafana_password_from_secrets(conn, tmp_path, monkeypatch):
    from tealeaves import db
    pw = "gf-" + pysecrets.token_hex(8)
    (tmp_path / "grafana_db_password").write_text(pw)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    db.migrate()
    url = psycopg.conninfo.conninfo_to_dict(os.environ["DATABASE_URL"])
    url.update(user="grafana_ro", password=pw)
    with psycopg.connect(**url) as ro:
        assert ro.execute("SELECT count(*) FROM persons").fetchone()[0] == 0  # the view, by its search path
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("SELECT count(*) FROM public.messages")
        ro.rollback()
        with pytest.raises(psycopg.errors.UndefinedColumn):
            ro.execute("SELECT body FROM messages")


def test_ensure_me_creates_then_renames_the_owner(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    assert db.me_person_id(conn) is None
    pid = db.ensure_me(conn, cfg.Config({"me": {"display_name": "Test Owner"}}))
    assert db.me_person_id(conn) == pid
    conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (pid,))
    assert db.ensure_me(conn, cfg.Config({"me": {"display_name": "T. Owner"}})) == pid
    assert conn.execute("SELECT display_name, tracked FROM persons WHERE id = %s", (pid,)).fetchone() == ("T. Owner", True)
    assert db.ensure_me(conn, cfg.Config({"me": {}})) == pid
    assert conn.execute("SELECT display_name FROM persons WHERE id = %s", (pid,)).fetchone()[0] == "Me"
    assert conn.execute("SELECT count(*) FROM persons").fetchone()[0] == 1


def test_a_fresh_database_gets_every_migration_in_order(monkeypatch, tmp_path):
    """Runs the migrations into an empty database on the same server, then drops it. A whole database, not a
    schema, since the migrations make schema grafana beside public (#210)."""
    from importlib import resources
    from tealeaves import db
    base = os.environ["DATABASE_URL"]
    fresh = psycopg.conninfo.make_conninfo(base, dbname="cov_fresh")
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS cov_fresh WITH (FORCE)")
        admin.execute("CREATE DATABASE cov_fresh")
    try:
        monkeypatch.setenv("DATABASE_URL", fresh)
        monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
        applied = db.migrate()
        files = sorted(p.name for p in resources.files("tealeaves.migrations").iterdir() if p.name.endswith(".sql"))
        assert applied == files
        assert db.migrate() == []
        with psycopg.connect(fresh) as c:
            n = c.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()[0]
            views = c.execute("SELECT count(*) FROM pg_views WHERE schemaname = 'grafana'").fetchone()[0]
        assert n > 20 and views > 10
    finally:
        with psycopg.connect(base, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS cov_fresh WITH (FORCE)")


def test_migrate_makes_the_archive_id_once_and_a_restored_copy_keeps_it(conn):
    """#231: made at the first start, so every backup from then on carries it."""
    from tealeaves import config as cfg
    from tealeaves import db
    db.migrate()
    first = cfg.get_state(conn, "archive_id")
    assert re.fullmatch(r"[0-9a-f]{32}", first)
    db.migrate()
    assert cfg.archive_id(conn) == cfg.get_state(conn, "archive_id") == first
    # a restore brings the settings rows back into a new database: the id comes with them
    saved = conn.execute("SELECT key, value::text, source FROM settings").fetchall()
    conn.execute("TRUNCATE settings")
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO settings (key, value, source) VALUES (%s, %s, %s)", saved)
    conn.commit()
    db.migrate()
    assert cfg.archive_id(conn) == first
    conn.execute("TRUNCATE settings")  # a wipe: another archive
    assert cfg.archive_id(conn) != first


def test_two_callers_get_the_same_archive_id(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves import db
    real = cfg.get_state

    def raced(c, key, default=None):  # another process makes the id just after this one saw there was none
        got = real(c, key, default)
        if c is conn and got is None:
            with db.tx() as other:
                cfg.set_state(other, key, "made-first")
        return got

    monkeypatch.setattr(cfg, "get_state", raced)
    assert cfg.archive_id(conn) == "made-first"

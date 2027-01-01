"""Postgres access, migrations and small helpers."""
from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from importlib import resources
from urllib.parse import quote

import psycopg
from psycopg import conninfo, sql
from psycopg.types.json import Jsonb  # noqa: F401  (re-exported)

from . import config as cfg

log = logging.getLogger(__name__)


def dsn() -> str:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    password = cfg.read_secret("postgres_password", required=False) or os.environ.get("POSTGRES_PASSWORD", "tealeaves")
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    user = os.environ.get("POSTGRES_USER", "tealeaves")
    db = os.environ.get("POSTGRES_DB", "tealeaves")
    return f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}/{db}"  # yours may have an @ or a /


def connect(autocommit: bool = False) -> psycopg.Connection:
    """keepalives: a statement on a connection that the network lost fails after a minute, and doesn't wait for hours (#511).
    options: this version knows that the ids of forgotten people are under a key. One that doesn't may add no chat (071, #596)."""
    url = dsn()
    options = f"{conninfo.conninfo_to_dict(url).get('options') or os.environ.get('PGOPTIONS', '')} -c tealeaves.forgotten_ids=keyed".strip()
    return psycopg.connect(url, autocommit=autocommit, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
                           tcp_user_timeout=60_000, options=options)


@contextmanager
def tx():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def wait_for_db(timeout: int = 90) -> None:
    deadline = time.time() + timeout
    while True:
        try:
            with connect() as c:
                c.execute("SELECT 1")
            return
        except psycopg.OperationalError:
            if time.time() > deadline:
                raise
            time.sleep(2)


def migrate() -> list[str]:
    """Apply migrations in tealeaves/migrations in name order. Safe to run from every container."""
    from . import chats  # here: they read this module while they load
    from .privacy import id_key

    applied: list[str] = []
    with connect() as conn:
        conn.execute("SELECT pg_advisory_lock(424242)")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz DEFAULT now())"
            )
            done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
            files = sorted(
                p for p in resources.files("tealeaves.migrations").iterdir() if p.name.endswith(".sql")
            )
            if done and any(f.name not in done for f in files):
                # An import of the version before can still run: it has this for each chat, and then rows of the tables that change
                # here, in another order (#596)
                chats.hold_people(conn, alone=True)
            for f in files:
                if f.name in done:
                    continue
                log.info("applying migration %s", f.name)
                if f.name == TRIGRAMS_FROM:
                    need_trigrams(conn)
                conn.execute(f.read_text())
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                applied.append(f.name)
            conn.commit()
            pw = cfg.read_secret("grafana_db_password", required=False)
            if pw:
                conn.execute(sql.SQL("ALTER ROLE grafana_ro PASSWORD {}").format(sql.Literal(pw)))
            grafana_search_path(conn)
            id_key.update_at_start(conn)  # before config.yaml's list is read, whose ids are hashed too
            cfg.sync_yaml_to_settings(conn)
            cfg.archive_id(conn)  # made at the first start, so every backup from then on carries it (#231)
            note_first_start(conn)
            note_timezone(conn)
            if note_restore(conn):
                log.info("this database was restored from a copy")
            conn.commit()
            for name, recorded, actual in collation_mismatches(conn):
                log.warning("database %s records collation version %s, but the server's system library has %s: "
                            "rebuild its indexes once (docs/install/postgres.md, Collation versions)",
                            name, recorded, actual)
        except Exception:  # or the unlock fails too, and its error is the one the log ends with
            conn.rollback()
            raise
        finally:
            conn.execute("SELECT pg_advisory_unlock(424242)")
    return applied


TRIGRAMS_FROM = "065_search_index.sql"


def need_trigrams(conn) -> None:
    """The extension that finds the other spellings of a word (#295). It comes with Postgres and the app's own image has it,
    but a database elsewhere may not, or may not let the app make it. Then the app can't start, and its log says what to do:
    an error's own text isn't logged. Nothing of the update is applied until then."""
    try:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        conn.execute("SELECT 'word'::text % 'word'")
    except (psycopg.errors.FeatureNotSupported, psycopg.errors.UndefinedFile):
        log.error("tealeaves needs the Postgres extension pg_trgm, and this server doesn't have it. It comes with Postgres, on "
                  "some systems in a package called postgresql-contrib. Install that on the server and start tealeaves again. "
                  "Nothing was changed")
        raise
    except psycopg.errors.InsufficientPrivilege:
        name, user = conn.info.dbname, conn.info.user
        log.error("tealeaves needs the Postgres extension pg_trgm, and the user %s may not make it. Run CREATE EXTENSION pg_trgm; "
                  "in the database %s as its owner or as a superuser, and start tealeaves again. Nothing was changed", user, name)
        raise
    except psycopg.errors.UndefinedFunction:
        log.error("tealeaves needs the Postgres extension pg_trgm. This database has it in a schema where tealeaves doesn't look. "
                  "Run ALTER EXTENSION pg_trgm SET SCHEMA public; as its owner, and start tealeaves again. Nothing was changed")
        raise


SETUP_LIST = "setup_list"  # in app state: open or closed (readiness.py)


def note_first_start(conn) -> None:
    """Whether this install starts with the setup list (#394): decided once, before anything has come in."""
    if cfg.get_state(conn, SETUP_LIST) is None:
        started = conn.execute("SELECT EXISTS (SELECT 1 FROM messages) OR EXISTS (SELECT 1 FROM imports)").fetchone()[0]
        cfg.set_state(conn, SETUP_LIST, "closed" if started else "open")


TIMEZONE = "timezone"  # in app state: the zone that the app counts days in


def note_timezone(conn) -> None:
    """Keep the app's time zone where the view grafana.app_timezone reads it, so that the dashboards and the notebooks
    count days as the pages do (#618). The settings table alone doesn't have it when it is set in the environment."""
    cfg.set_state(conn, TIMEZONE, cfg.tz_name(cfg.Config.load(conn)))


DATABASE = "database"  # in app state: which database this is, by its server's identifier and its own number there


def note_restore(conn) -> bool:
    """Whether this database was restored from a copy since the last start, as it then says that it is another one. A
    backup holds its own row in backups as it was while it was made, so as still running, which it isn't here (#587). That
    row goes: a copy made by hand after a backup that was cut off holds the same, so nothing here tells whether there is
    such a backup. Backups from before 0.14.0 don't say which database they are of."""
    here = conn.execute("""SELECT system_identifier || '/' || (SELECT oid FROM pg_database WHERE datname = current_database())
                           FROM pg_control_system()""").fetchone()[0]
    if (before := cfg.get_state(conn, DATABASE)) == here:
        return False
    cfg.set_state(conn, DATABASE, here)
    if before is None:
        return False
    conn.execute("""DELETE FROM backups WHERE status = 'running' AND id = (SELECT id FROM backups ORDER BY started_at DESC, id DESC LIMIT 1)""")
    return True


def grafana_search_path(conn) -> bool:
    """Point the dashboards' role at the views in schema grafana in this database, if it isn't already (#276).
    Migration 035 sets it, but the setting belongs to the server, not the database, so a restored database (a new
    server, or a restore renamed over the live one) comes without it, and queries typed in Grafana's Explore find no
    tables. Written only when the role has none for this database, so one you set for it stays; says whether it was."""
    missing = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro')
              AND EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'grafana')
              AND NOT EXISTS (SELECT 1 FROM pg_db_role_setting s
                              JOIN pg_roles r ON r.oid = s.setrole JOIN pg_database d ON d.oid = s.setdatabase
                              WHERE r.rolname = 'grafana_ro' AND d.datname = current_database()
                                AND array_to_string(s.setconfig, ' ') ~ '(^| )search_path=')""").fetchone()[0]
    if missing:
        conn.execute(sql.SQL("ALTER ROLE grafana_ro IN DATABASE {} SET search_path = grafana").format(
            sql.Identifier(conn.execute("SELECT current_database()").fetchone()[0])))
    return missing


def collation_mismatches(conn) -> list[tuple[str, str, str]]:
    """(database, recorded version, the server's version) for each database whose recorded collation version is not
    the system library's (#196). It happens when Postgres moves onto an image with another glibc, as the data keeps
    the old version: text may then sort differently, an index built under the old one can be wrong, and Postgres
    warns on every connection. template0 records no version, so it never counts."""
    return [tuple(r) for r in conn.execute(
        """SELECT datname, datcollversion, pg_database_collation_actual_version(oid) FROM pg_database
           WHERE datcollversion IS NOT NULL AND datcollversion IS DISTINCT FROM pg_database_collation_actual_version(oid)
           ORDER BY datname""").fetchall()]


def me_person_id(conn) -> int | None:
    v = cfg.get_state(conn, "me_person_id")
    return int(v) if v is not None else None


NO_NAME = "Me"  # what the owner is called while me.display_name isn't set
FORGOTTEN = "Forgotten person"  # what forget.forget writes over a forgotten person's display name


def unnamed(name: str | None) -> bool:
    """Whether the owner's display name is only the placeholder: the ordinary word "me", and nobody's name (#548)."""
    return (name or "").strip().casefold() == NO_NAME.casefold()


def name_gone(name: str | None, forgotten_at) -> bool:
    """Whether a person's display name is only what Forget left in its place: two ordinary words, and nobody's name (#589)."""
    return forgotten_at is not None and name == FORGOTTEN


def ensure_me(conn, c: cfg.Config) -> int:
    pid = me_person_id(conn)
    name = c.get("me.display_name") or NO_NAME
    if pid is None:
        pid = conn.execute(
            "INSERT INTO persons (display_name, tracked) VALUES (%s, true) RETURNING id", (name,)
        ).fetchone()[0]
        cfg.set_state(conn, "me_person_id", pid)
    else:
        conn.execute(  # written only when it changed: an import calls this for every batch (#161)
            """UPDATE persons SET display_name = %s, tracked = true
               WHERE id = %s AND (display_name IS DISTINCT FROM %s OR NOT tracked)""", (name, pid, name))
    return pid

"""A connection as the dashboards' read-only role, which can't read message text, pseudonyms or the reviewing model's answers.

TEALEAVES_RO_URL, if set, is the whole address (postgresql://grafana_ro:...@host:port/db). Otherwise the address is
put together as db.dsn() does, with the grafana_ro user and its password from secrets/grafana_db_password, which
the app container has. Either way the session is read-only and the role is checked before any query.
"""
from __future__ import annotations

import os
from urllib.parse import quote
from zoneinfo import ZoneInfo

ROLE = "grafana_ro"


class NotReadOnly(RuntimeError):
    """A report was given a connection that isn't the read-only role."""


def check_role(conn) -> None:
    user = conn.execute("SELECT current_user").fetchone()[0]
    if user != ROLE:
        raise NotReadOnly(f"Reports read only as {ROLE}, which can't read message text; this connection is {user}.")


def zone(conn) -> ZoneInfo:
    """The app's time zone, which a report's days are in."""
    return ZoneInfo(conn.execute("SELECT name FROM grafana.app_timezone").fetchone()[0])


def dsn() -> str:
    if os.environ.get("TEALEAVES_RO_URL"):
        return os.environ["TEALEAVES_RO_URL"]
    from .. import config as cfg
    password = cfg.read_secret("grafana_db_password", required=False) or ""
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "tealeaves")
    return f"postgresql://{ROLE}:{quote(password, safe='')}@{host}:{port}/{db}"


def connect():
    import psycopg
    conn = psycopg.connect(dsn(), autocommit=True)
    conn.execute("SET default_transaction_read_only = on")
    check_role(conn)
    return conn

"""One moment for every picture, so that two runs of the same pages give the same pictures (#442).

The pages say when things happened, and the demo seed dates what it makes back from now, so nearly half the pictures
differed from one run to the next by a clock alone. From stop() on, the app and its database start at AT and go a hundred
times slower than the real clock: a whole run passes within one minute on the page, and what happened first still comes first.
Code that imports datetime inside a function keeps the real clock, so nothing a page shows may come from there.
"""
from __future__ import annotations

import importlib
import os
import pkgutil
import sys
import time as _time
from datetime import date, datetime, timezone

AT = datetime(2026, 12, 15, 10, 30, 20, tzinfo=timezone.utc)  # two weeks after the demo's messages end
SLOWER = 100
_BEGAN: list[datetime] = []

# In the schema public, which the connections of this run look in before Postgres's own. Any other connection to this
# database has no screenshots.began, and gets the real ones.
FUNCTIONS = f"""
CREATE OR REPLACE FUNCTION public.now() RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN coalesce(current_setting('screenshots.began', true), '') = '' THEN pg_catalog.now()
                ELSE '{AT.isoformat()}'::timestamptz
                     + (pg_catalog.now() - current_setting('screenshots.began')::timestamptz) / {SLOWER} END $$;
CREATE OR REPLACE FUNCTION public.clock_timestamp() RETURNS timestamptz LANGUAGE sql VOLATILE AS $$
    SELECT CASE WHEN coalesce(current_setting('screenshots.began', true), '') = '' THEN pg_catalog.clock_timestamp()
                ELSE '{AT.isoformat()}'::timestamptz
                     + (pg_catalog.clock_timestamp() - current_setting('screenshots.began')::timestamptz) / {SLOWER} END $$;
CREATE OR REPLACE FUNCTION public.random() RETURNS double precision LANGUAGE sql VOLATILE AS $$
    SELECT CASE WHEN coalesce(current_setting('screenshots.began', true), '') = '' THEN pg_catalog.random() ELSE 0.5 END $$;
"""
# A database that was migrated before has the real clock in its tables' defaults.
DEFAULTS = """
DO $$ DECLARE c record; BEGIN
    FOR c IN SELECT d.adrelid::regclass AS of, a.attname AS name FROM pg_attrdef d
             JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum
             JOIN pg_class t ON t.oid = d.adrelid AND t.relnamespace = 'public'::regnamespace
             WHERE pg_get_expr(d.adbin, d.adrelid) = 'pg_catalog.now()'
    LOOP EXECUTE format('ALTER TABLE %s ALTER COLUMN %I SET DEFAULT public.now()', c.of, c.name); END LOOP;
END $$
"""


def now() -> datetime:
    """The time in the pictures, or the real time before stop()."""
    real = datetime.now(timezone.utc)
    return AT + (real - _BEGAN[0]) / SLOWER if _BEGAN else real


def time() -> float:
    return now().timestamp()


class _Stopped(type):
    """Stands in for datetime or date in the app's modules: everything as it was, but for what the time is. What it makes
    is an ordinary datetime or date."""
    def __call__(cls, *a, **k):
        return cls.__base__(*a, **k)

    def __instancecheck__(cls, x):
        return isinstance(x, cls.__base__)


class _Datetime(datetime, metaclass=_Stopped):
    @staticmethod
    def now(tz=None):
        return now().astimezone(tz) if tz else now().astimezone().replace(tzinfo=None)


class _Date(date, metaclass=_Stopped):
    @staticmethod
    def today():
        return now().astimezone().date()


class _Time:
    """The module time, but for time.time()."""
    time = staticmethod(time)

    def __getattr__(self, name):
        return getattr(_time, name)


def stop() -> None:
    """Stops the clock for the app in this process and for its connections to the database."""
    import tealeaves
    from psycopg.conninfo import make_conninfo
    from tealeaves import db

    if _BEGAN:
        return
    began = datetime.now(timezone.utc)
    with db.connect() as conn:
        conn.execute(FUNCTIONS)
    options = f"-c search_path=public,pg_catalog -c screenshots.began={began.isoformat()}"
    os.environ["DATABASE_URL"] = make_conninfo(db.dsn(), options=options)
    _BEGAN.append(began)

    # All of them, as some are only imported when a page asks. A name imported inside a function isn't replaced: today those are
    # config.claim_state, telegram_account.mark_signed_out and telegram_api.set_flood_wait, and no page shows what they write.
    for m in pkgutil.walk_packages(tealeaves.__path__, "tealeaves."):
        importlib.import_module(m.name)
    stand_ins = {id(datetime): _Datetime, id(date): _Date, id(_time): _Time()}
    for name, module in list(sys.modules.items()):
        if name.startswith("tealeaves."):
            for key, value in list(vars(module).items()):
                if id(value) in stand_ins:
                    setattr(module, key, stand_ins[id(value)])

    db.migrate()
    with db.tx() as conn:
        conn.execute(DEFAULTS)


def same_tokens() -> None:
    """The Apps page shows how a token ends, so the tokens made in this run are the same each time."""
    import hashlib
    import itertools

    from tealeaves.mcp_server import tokens
    count = itertools.count(1)
    tokens.new_value = lambda: tokens.PREFIX + hashlib.sha256(f"screenshots {next(count)}".encode()).hexdigest()

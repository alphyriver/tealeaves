"""Settings rows are written only when their value changes (#104): a start, a save or a state note that changes
nothing leaves the row as it was, so Postgres writes no new row version and no WAL for it."""
import os

import pytest

from tealeaves import config as cfg

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _version(conn, key):
    """The row's xmin: it changes whenever Postgres writes a new version of the row."""
    return conn.execute("SELECT xmin::text, value FROM settings WHERE key = %s", (key,)).fetchone()


def _next_tx(conn):
    conn.commit()


def test_a_config_sync_with_nothing_changed_writes_nothing(conn, monkeypatch):
    yaml = {"timezone": "Asia/Singapore", "llm": {"timeout_seconds": 600}}
    monkeypatch.setattr(cfg, "load_yaml", lambda: cfg._deep_merge(cfg.DEFAULTS, yaml))
    cfg.sync_yaml_to_settings(conn)
    _next_tx(conn)
    conn.execute("SELECT count(*) FROM settings").fetchone()   # the first read of new rows sets hint bits, once
    _next_tx(conn)
    before = conn.execute("SELECT key, xmin::text FROM settings WHERE source = 'yaml' ORDER BY key").fetchall()
    # The WAL position is the whole server's, so autovacuum or a checkpoint can move it during a sync that wrote
    # nothing (CI saw 16 KB once). A sync that writes rows writes on every try: one quiet try of three is the proof.
    written = []
    for _try in range(3):
        lsn = conn.execute("SELECT pg_current_wal_lsn()").fetchone()[0]
        cfg.sync_yaml_to_settings(conn)
        _next_tx(conn)
        after = conn.execute("SELECT key, xmin::text FROM settings WHERE source = 'yaml' ORDER BY key").fetchall()
        assert len(before) > 50 and after == before   # every yaml row left as it was
        written.append(conn.execute("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), %s)", (lsn,)).fetchone()[0])
        if written[-1] == 0:
            break
    assert 0 in written, written   # it used to write a new version of every row: 21 KB of WAL for the defaults alone
    yaml["llm"]["timeout_seconds"] = 900
    cfg.sync_yaml_to_settings(conn)
    _next_tx(conn)
    changed = dict(conn.execute("SELECT key, xmin::text FROM settings WHERE source = 'yaml'").fetchall())
    assert [k for k, x in before if changed[k] != x] == ["llm.timeout_seconds"]   # only the changed value


def test_saving_a_setting_unchanged_writes_nothing(conn):
    key = next(iter(sorted(cfg.UI_KEYS)))
    cfg.set_ui_setting(conn, key, 7)
    _next_tx(conn)
    first = _version(conn, key)
    cfg.set_ui_setting(conn, key, 7)
    _next_tx(conn)
    assert _version(conn, key) == first
    cfg.set_ui_setting(conn, key, 8)
    _next_tx(conn)
    assert _version(conn, key)[0] != first[0] and _version(conn, key)[1] == 8


def test_a_yaml_row_saved_from_the_web_ui_becomes_a_ui_row_even_with_the_same_value(conn):
    key = next(iter(sorted(cfg.UI_KEYS)))
    conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, '7', 'yaml') "
                 "ON CONFLICT (key) DO UPDATE SET value = '7', source = 'yaml'", (key,))
    cfg.set_ui_setting(conn, key, 7)
    assert conn.execute("SELECT source FROM settings WHERE key = %s", (key,)).fetchone()[0] == "ui"


def test_a_state_note_with_the_same_value_writes_nothing(conn):
    cfg.set_state(conn, "probe", {"place": "lan"})
    _next_tx(conn)
    first = _version(conn, "state.probe")
    cfg.set_state(conn, "probe", {"place": "lan"})
    _next_tx(conn)
    assert _version(conn, "state.probe") == first
    cfg.set_state(conn, "probe", {"place": "outside"})
    _next_tx(conn)
    assert _version(conn, "state.probe") == (_version(conn, "state.probe")[0], {"place": "outside"})
    assert _version(conn, "state.probe")[0] != first[0]


def test_the_mcp_server_beats_every_five_minutes_and_is_down_after_two_missed():
    from tealeaves.api.pages import apps
    from tealeaves.mcp_server import server
    assert server.HEARTBEAT_SECONDS == 300
    assert apps.MCP_SILENT.total_seconds() > 2 * server.HEARTBEAT_SECONDS

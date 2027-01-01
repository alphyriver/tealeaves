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


def _copied(conn):
    return dict(conn.execute("SELECT key, value FROM settings WHERE source = 'yaml'").fetchall())


def test_a_start_with_nothing_changed_writes_nothing(conn, monkeypatch):
    yaml = {"filters": {"exclude": {"chats": [77]}}}
    monkeypatch.setattr(cfg, "load_yaml", lambda: cfg._deep_merge(cfg.DEFAULTS, yaml))
    cfg.sync_yaml_to_settings(conn)
    _next_tx(conn)
    before = _version(conn, "filters.exclude")
    # The WAL position is the whole server's, so autovacuum or a checkpoint can move it during a start that wrote
    # nothing (CI saw 16 KB once). One that writes does so on every try: one quiet try of three is the proof.
    written = []
    for _try in range(3):
        lsn = conn.execute("SELECT pg_current_wal_lsn()").fetchone()[0]
        cfg.sync_yaml_to_settings(conn)
        _next_tx(conn)
        assert _version(conn, "filters.exclude") == before
        written.append(conn.execute("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), %s)", (lsn,)).fetchone()[0])
        if written[-1] == 0:
            break
    assert 0 in written, written
    yaml["filters"]["exclude"]["chats"] = [77, 78]
    cfg.sync_yaml_to_settings(conn)
    assert _copied(conn) == {"filters.exclude": {"chats": [77, 78]}}


def test_only_the_chats_to_leave_out_are_kept_of_the_file(conn, monkeypatch, tmp_path):
    """Every setting is read from the file, and what an earlier version copied of it goes. What the page saved stays."""
    (tmp_path / "config.yaml").write_text("timezone: Europe/Berlin\nme:\n  display_name: Robin\nsomething: else\nfilters:\n  exclude:\n    chats: [77]\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    conn.execute("""INSERT INTO settings (key, value, source) VALUES ('me.display_name', '"Robin"', 'yaml'), ('something', '"else"', 'yaml')
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, source = 'yaml'""")
    cfg.set_ui_setting(conn, "llm.timeout_seconds", 900)
    cfg.sync_yaml_to_settings(conn)
    assert _copied(conn) == {"filters.exclude": {"chats": [77]}}
    c = cfg.Config.load(conn)
    assert c.get("timezone") == "Europe/Berlin" and c.get("me.display_name") == "Robin" and c.get("llm.timeout_seconds") == 900
    (tmp_path / "config.yaml").write_text("filters:\n  exclude: zorb-word\n")  # which can't be read, and isn't kept either
    cfg.sync_yaml_to_settings(conn)
    assert _copied(conn) == {}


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

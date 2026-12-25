"""Names from before #203: an older config.yaml keeps working, and stored values are renamed by migration 034."""

import json
import logging
from pathlib import Path

import tealeaves.config as cfg

MIGRATION = Path(cfg.__file__).parent / "migrations" / "034_outside_and_reviewer.sql"


def test_an_older_config_yaml_is_read_with_the_new_names(tmp_path, monkeypatch, caplog):
    p = tmp_path / "config.yaml"
    p.write_text("analysis:\n  routes:\n    topics: claude\n    open_loops: local\n"
                 "  models:\n    claude: my-outside\n"
                 "  claude:\n    enabled: true\n    monthly_token_budget: 5\n")
    monkeypatch.setattr(cfg, "config_path", lambda: p)
    monkeypatch.setattr(cfg, "_warned_old_names", False)
    with caplog.at_level(logging.WARNING, logger="tealeaves.config"):
        c = cfg.Config(cfg.load_yaml())
    assert c.get("analysis.routes.topics") == "outside" and c.get("analysis.routes.open_loops") == "local"
    assert c.get("analysis.models.outside") == "my-outside" and c.get("analysis.models.claude") is None
    assert c.get("analysis.outside.enabled") is True and c.get("analysis.outside.monthly_token_budget") == 5
    assert c.get("analysis.outside.require_preview") == "per_job_type"  # the default fills what the old block lacked
    assert c.get("analysis.claude") is None and cfg.route(c, "topics") == "outside"
    assert "retired names" in caplog.text and "analysis.claude (now analysis.outside)" in caplog.text
    assert "analysis.routes.topics: claude (now outside)" in caplog.text


def test_a_new_key_beside_its_old_one_wins():
    data = {"analysis": {"claude": {"enabled": False, "monthly_token_budget": 1},
                         "outside": {"enabled": True}, "models": {"claude": "old", "outside": "new"}}}
    found = cfg.upgrade_old_names(data)
    assert data["analysis"]["outside"] == {"enabled": True, "monthly_token_budget": 1}
    assert data["analysis"]["models"] == {"outside": "new"}
    assert found == ["analysis.claude", "analysis.models.claude"]


def test_a_current_config_says_nothing():
    assert cfg.upgrade_old_names({"analysis": {"routes": {"topics": "outside"}}}) == []
    assert cfg.upgrade_old_names({}) == []


def test_migration_034_renames_stored_values(conn):
    # the columns 037 dropped (#232), back as they were before 034, so the old values go in
    conn.execute("ALTER TABLE check_batches ADD COLUMN labeller text NOT NULL DEFAULT 'you'")
    conn.execute("ALTER TABLE check_items ADD COLUMN labelled_by text")
    for table, check in (("findings", "findings_route_check"), ("outbound_log", "outbound_log_destination_check")):
        conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT {check}")  # as before 034, so the old values go in
    bid = conn.execute("""INSERT INTO check_batches (kind, purpose, title, labeller)
                          VALUES ('pairs', 'model', 't', 'claude') RETURNING id""").fetchone()[0]
    conn.execute("INSERT INTO check_items (batch_id, position, labelled_by) VALUES (%s, 0, 'claude')", (bid,))
    conn.execute("INSERT INTO outbound_log (destination, payload_hash) VALUES ('claude', 'h')")
    conn.execute("""INSERT INTO outbound_pending (job_type, destination, payload, replacements)
                    VALUES ('topics', 'claude', '{}', '[]')""")
    conn.execute("INSERT INTO llm_usage (route, model) VALUES ('claude', 'm')")
    for key, value in (("analysis.claude.enabled", True), ("analysis.models.claude", "x"),
                       ("analysis.routes.topics", "claude"), ("analysis.routes.ask", "local"),
                       ("state.claude_approved_job_types", {"topics": "2027-01-01"})):
        conn.execute("INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')", (key, json.dumps(value)))
    conn.execute(MIGRATION.read_text())
    assert conn.execute("SELECT labeller FROM check_batches").fetchone()[0] == "reviewer"
    assert conn.execute("SELECT labelled_by FROM check_items").fetchone()[0] == "reviewer"
    assert conn.execute("SELECT destination FROM outbound_log").fetchone()[0] == "outside"
    assert conn.execute("SELECT destination FROM outbound_pending").fetchone()[0] == "outside"
    assert conn.execute("SELECT route FROM llm_usage").fetchone()[0] == "outside"
    assert dict(conn.execute("SELECT key, value FROM settings").fetchall()) == {
        "analysis.outside.enabled": True, "analysis.models.outside": "x", "analysis.routes.topics": "outside",
        "analysis.routes.ask": "local", "state.outside_approved_job_types": {"topics": "2027-01-01"}}
    conn.rollback()

"""Postgres keeps samples of a column's values to plan its queries, and none of those with texts, names or ids. A new column has to
be added to a migration like 075, or to PLAIN below when it only ever holds words of the app's own, hashes or stand-ins."""
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")

TEXTS = ("text", "text[]", "jsonb", "json", "bytea", "tsvector", "character varying", "vector", "bit")
PLAIN = set("""
accounts.access accounts.provider analysis_runs.code_version analysis_runs.config analysis_runs.config_hash analysis_runs.kind
analysis_runs.models analysis_runs.reader_model analysis_runs.reader_revision analysis_runs.status analysis_runs.versions
annotations.kind app_summaries.model auth_config.allow_kind auth_sessions.token_hash backups.file backups.status chats.kind
chats.member_count_source chats.platform chats.skipped_reason check_batches.kind check_batches.purpose check_items.label_model
check_items.language check_items.prompt_version edges.kind embedding_models.alias embedding_models.name embedding_models.revision
embeddings.model embeddings.scope findings.job_key findings.kind findings.model findings.prompt_version findings.route
follow_up_messages.model follow_up_messages.prompt_version follow_up_messages.role follow_up_rejections.text_hash
follow_ups.found_by follow_ups.kind follow_ups.model follow_ups.prompt_version follow_ups.state forgotten_name_hashes.hash
forgotten_name_hashes.key_mark handles.platform handles.yours imports.file_hash imports.platform imports.started_by imports.status
jobs.queue jobs.status jobs.type llm_usage.job_type llm_usage.model llm_usage.route mcp_calls.status mcp_calls.tool
mcp_tokens.last4 mcp_tokens.prev_hash mcp_tokens.scope mcp_tokens.token_hash message_scores.emotion message_scores.language
message_scores.model message_scores.model_version message_scores.sentiment_label messages.media_type messages.platform_message_id
messages.reply_to_message_id metric_rollups.metric metric_rollups.period metric_rollups.scope metric_rollups_history.metric
metric_rollups_history.period metric_rollups_history.scope metric_status.figure metric_status.metric metric_status.status
outbound_log.approved_by outbound_log.destination outbound_log.payload_hash outbound_log.purpose outbound_pending.destination
outbound_pending.job_type outbound_pending.status outside_answers.key own_names.kind passage_sessions.content_hash person_photos.mime
pseudonyms.kind pseudonyms.real_value_hash pseudonyms.source pseudonyms.token reactions.emoji regression_reports.baseline
regression_reports.candidate regression_reports.tolerances reminder.days schema_migrations.name sessions.content_hash settings.key
settings.source telegram_account.pending_step telegram_dialogs.kind
""".split())


def _columns(conn) -> dict[str, bool]:
    """Every column that can hold a text, and whether Postgres keeps samples of it."""
    return dict(conn.execute("""SELECT c.relname || '.' || a.attname, a.attstattarget IS DISTINCT FROM 0
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        WHERE c.relnamespace = current_schema()::regnamespace AND c.relkind IN ('r', 'p', 'm') AND a.attnum > 0 AND NOT a.attisdropped
          AND format_type(a.atttypid, NULL) = ANY(%s)""", (list(TEXTS),)).fetchall())


def test_only_columns_of_the_apps_own_words_have_samples(conn):
    sampled = {name for name, kept in _columns(conn).items() if kept}
    assert sampled - PLAIN == set(), "add these to a migration like 075, or to PLAIN"
    assert PLAIN - sampled == set(), "PLAIN has columns that are gone, or have no samples"


def test_no_index_on_an_expression_has_samples_of_a_text(conn):
    """Such an index has samples of its own, whatever its table says."""
    assert {r[0] for r in conn.execute("""SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        WHERE i.indexprs IS NOT NULL AND c.relnamespace = current_schema()::regnamespace
          AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attstattarget IS DISTINCT FROM 0
                        AND a.attname NOT IN (SELECT attname FROM pg_attribute WHERE attrelid = i.indrelid)
                        AND format_type(a.atttypid, NULL) = ANY(%s))""", (list(TEXTS),))} == set()


def test_what_was_kept_goes_with_the_migration(conn):
    from importlib import resources
    conn.execute("ALTER TABLE persons ALTER display_name SET STATISTICS 100")
    conn.execute("INSERT INTO persons (display_name) SELECT 'Zorbina Vexley' FROM generate_series(1, 50)")
    conn.execute("ANALYZE persons")

    def samples():
        return conn.execute("SELECT count(*) FROM pg_stats WHERE most_common_vals::text LIKE '%%Zorbina%%'").fetchone()[0]
    assert samples() == 1
    conn.execute((resources.files("tealeaves.migrations") / "075_statistics.sql").read_text())
    assert samples() == 0
    conn.execute("ANALYZE persons")
    assert samples() == 0

"""Postgres keeps samples of a column's values to plan its queries, and none of those with texts, names or the ids of accounts and
chats. A new column has to be added to a migration like 075, or to PLAIN below when it holds none of these: only words of the app's
own, hashes, stand-ins, emoji, or the numbers of rows and of messages within a chat."""
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL")

# Numbers, dates and times by their type. One that isn't here, as a domain or a bigint, has to be looked at
MEASURES = ("boolean", "timestamp with time zone", "time without time zone", "date", "smallint", "integer", "integer[]", "real",
            "double precision", "numeric")
# Numbers of rows here without a foreign key, of messages within a chat, and counts
ROWS = set("""
backups.bytes chats.pulled_to check_items.person_ids embeddings.ref_id follow_up_read_to.read_id handles.came_with
jobs.budget_tokens messages.sent_as metric_rollups_history.replaced_by metric_status.id outbound_log.job_id
outbound_pending.person_ids outbound_pending.session_ids outside_answers.person_ids outside_answers.session_ids
passage_sessions.next_message_id passages.first_message_id passages.last_message_id questions.read_session_ids
regression_reports.baseline_runs regression_reports.candidate_runs search_words.passages search_words_due.counts
app_passages.chat_id app_texts.chat_id app_words.passages app_words_due.counts
sessions.first_message_id sessions.last_message_id
""".split())
PLAIN = set("""
accounts.access accounts.provider analysis_runs.code_version analysis_runs.kind
analysis_runs.models analysis_runs.reader_model analysis_runs.reader_revision analysis_runs.status analysis_runs.versions
annotations.kind app_summaries.model app_texts.checks mcp_tokens.message_search auth_config.allow_kind auth_sessions.token_hash backups.file backups.status chats.kind
chats.member_count_source chats.platform chats.skipped_reason check_batches.kind check_batches.purpose check_items.label_model
check_items.language check_items.prompt_version edges.kind embedding_models.alias embedding_models.name embedding_models.revision
embeddings.model embeddings.scope findings.job_key findings.kind findings.model findings.prompt_version findings.route
follow_up_messages.model follow_up_messages.prompt_version follow_up_messages.role follow_up_rejections.text_hash
outbound_log.provider outbound_pending.target outside_key.model outside_key.provider follow_ups.found_by follow_ups.kind follow_ups.model follow_ups.prompt_version follow_ups.state forgotten_name_hashes.hash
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
""".split()) | ROWS


def _sampled(conn) -> set[str]:
    """The columns that Postgres keeps samples of, without measures and the numbers of this database's own rows."""
    return {r[0] for r in conn.execute("""SELECT c.relname || '.' || a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        WHERE c.relnamespace = current_schema()::regnamespace AND c.relkind IN ('r', 'p', 'm') AND a.attnum > 0 AND NOT a.attisdropped
          AND a.attstattarget IS DISTINCT FROM 0 AND a.attidentity = '' AND format_type(a.atttypid, NULL) <> ALL(%s)
          AND NOT EXISTS (SELECT 1 FROM pg_constraint f WHERE f.conrelid = c.oid AND f.contype = 'f' AND a.attnum = ANY(f.conkey))""",
                                       (list(MEASURES),))}


def _sampled_expressions(conn) -> set[str]:
    """The same for what an index works out, which has samples of its own whatever its table says."""
    return {r[0] for r in conn.execute("""SELECT c.relname || '.' || a.attname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE c.relnamespace = current_schema()::regnamespace AND i.indkey[a.attnum - 1] = 0 AND a.attstattarget IS DISTINCT FROM 0
          AND format_type(a.atttypid, NULL) <> ALL(%s)""", (list(MEASURES),))}


def test_only_plain_columns_have_samples(conn):
    sampled = _sampled(conn)
    assert sampled - PLAIN == set(), "add these to a migration like 075, or to PLAIN"
    assert PLAIN - sampled == set(), "PLAIN has columns that are gone, or have no samples"


def test_no_index_on_an_expression_has_samples_but_of_row_numbers(conn):
    assert _sampled_expressions(conn) == {"metric_rollups_key.coalesce", "metric_rollups_key.coalesce1"}


def test_a_new_column_or_index_is_seen(conn):
    conn.execute("CREATE DOMAIN person_name AS text")
    conn.execute("ALTER TABLE chats ADD other_id bigint, ADD said person_name")
    conn.execute("CREATE INDEX chats_as_varchar ON chats ((title::varchar))")
    assert _sampled(conn) - PLAIN == {"chats.other_id", "chats.said"}
    assert "chats_as_varchar.title" in _sampled_expressions(conn)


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

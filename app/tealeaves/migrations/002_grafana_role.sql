-- Read-only role for Grafana. It can read every table except messages.body and pseudonyms,
-- so no dashboard can show raw message text. The password is set at startup from secrets/grafana_db_password.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro') THEN
        CREATE ROLE grafana_ro LOGIN;
    END IF;
END $$;

GRANT USAGE ON SCHEMA public TO grafana_ro;
GRANT SELECT ON persons, handles, chats, chat_members, imports, reactions, sessions, message_scores,
                findings, metric_rollups, jobs, outbound_log, llm_usage, settings, annotations, edges
    TO grafana_ro;
-- messages: every column except body
GRANT SELECT (id, chat_id, platform_message_id, sender_person_id, is_me, sent_at, edited_at, word_count,
              reply_to_message_id, forwarded, media_type, import_id, needs_rescore, created_at)
    ON messages TO grafana_ro;
REVOKE ALL ON pseudonyms, outbound_pending, embeddings FROM grafana_ro;

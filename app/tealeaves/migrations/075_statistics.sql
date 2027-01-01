-- Postgres keeps samples of a column's values to plan its queries. The columns with texts, names and the ids of accounts and chats
-- get none, as those of the search have had none since 065: what is looked up in them has an index of its own. What was kept for
-- them goes too.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT split_part(line, ' ', 1) AS tab, unnest(string_to_array(split_part(line, ' ', 2), ',')) AS col
               FROM unnest(ARRAY[
        'accounts subject,username',
        'analysis_log question,expectation,finding',
        'analysis_runs config,config_hash,result,notes',
        'annotations text',
        'app_summaries words,mark,vector',
        'auth_config issuer,client_id,client_secret_enc,allow_value,last_test',
        'auth_failures key',
        'auth_sessions device',
        'backups error',
        'chats platform_chat_id,title',
        'check_batches title,question,rule,sides',
        'check_items subject,text_a,text_b,answer,note',
        'embeddings vector',
        'findings input_ref,payload',
        'follow_up_messages says',
        'follow_ups text,owner,due_by',
        'handles platform_user_id,username,phone_hash',
        'imports source,file_name,error,current_chat,report',
        'jobs scope,dedupe_key,last_error,progress',
        'mcp_calls args,detail',
        'mcp_tokens name',
        'messages body',
        'outbound_log what',
        'outbound_pending payload,replacements',
        'outside_answers answer',
        'own_names user_id,value',
        'person_merges entries',
        'person_photos telegram_photo_id,bytes,object_name,data_key',
        'persons display_name,relationship_tag,notes,nicknames',
        'photo_deletes object_name,last_error',
        'pseudonyms real_value_enc',
        'questions question',
        'regression_reports report',
        'reminder base_url,service,address_enc',
        'reminder_messages result',
        'settings value',
        'telegram_account user_id,session_enc,display_name,username,phone_hint,pending_session_enc,pending_phone_enc,pending_hash_enc',
        'telegram_dialogs platform_chat_id,title'
    ]) line
    LOOP
        EXECUTE format('ALTER TABLE %I ALTER %I SET STATISTICS 0', r.tab, r.col);
        PERFORM pg_clear_attribute_stats(current_schema(), r.tab, r.col, false);
    END LOOP;
    -- An index on an expression has samples of its own
    FOR r IN SELECT c.relname AS tab, a.attname AS col, a.attnum AS num FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
              WHERE c.oid IN ('mcp_tokens_live_name'::regclass, 'chats_telegram_id'::regclass)
    LOOP
        EXECUTE format('ALTER INDEX %I ALTER %s SET STATISTICS 0', r.tab, r.num);
        PERFORM pg_clear_attribute_stats(current_schema(), r.tab, r.col, false);
    END LOOP;
END $$;

-- The check tools become the work tools (#41): check_list, check_next and check_submit are now work_list, work_next
-- and work_submit, in the scope "Ratings and picks". Tokens given the old tools keep them under the new names.
-- Calls already recorded keep the name they were made under.
UPDATE mcp_tokens SET scope = array_replace(array_replace(array_replace(scope,
    'check_list', 'work_list'), 'check_next', 'work_next'), 'check_submit', 'work_submit')
WHERE scope && ARRAY['check_list', 'check_next', 'check_submit'];

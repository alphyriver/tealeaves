-- The work tools are the check tools again (#162): work_list, work_next and work_submit are now check_list,
-- check_next and check_submit, as every kind of task the reviewing model does is a check of the local model's work and
-- is named check_* everywhere else. Tokens given the old tools keep them under the new names; the old names still
-- answer until 0.13.0. Calls already recorded keep the name they were made under.
UPDATE mcp_tokens SET scope = array_replace(array_replace(array_replace(scope,
    'work_list', 'check_list'), 'work_next', 'check_next'), 'work_submit', 'check_submit')
WHERE scope && ARRAY['work_list', 'work_next', 'work_submit'];

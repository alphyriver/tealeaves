-- Claude labels the Checks batches (#176), through the tealeaves MCP server with Claude as the MCP client. A batch
-- records who labels it (you, or Claude), and every answer records who gave it and, for Claude's, the model as the
-- client reported it, the prompt version and the MCP token it came through. Later metrics treat Claude's labels as
-- Claude's, not as your reference.
ALTER TABLE check_batches ADD COLUMN labeller text NOT NULL DEFAULT 'you' CHECK (labeller IN ('you', 'claude'));
ALTER TABLE check_items
    ADD COLUMN labelled_by text CHECK (labelled_by IN ('you', 'claude')),
    ADD COLUMN label_model text,
    ADD COLUMN prompt_version text,
    ADD COLUMN label_token_id bigint REFERENCES mcp_tokens(id) ON DELETE SET NULL;
UPDATE check_items SET labelled_by = 'you' WHERE answered_at IS NOT NULL;

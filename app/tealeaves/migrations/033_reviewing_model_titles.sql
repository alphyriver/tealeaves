-- Wording (#199): the batches an AI client labels through the MCP server are "the reviewing model's", not named
-- after one product. Titles are stored, so the existing ones are renamed to match what new batches are called.
UPDATE check_batches SET title = replace(replace(title, ' (Claude''s labels)', ' (the reviewing model''s labels)'),
                                         'Claude''s labels: ', 'The reviewing model''s labels: ')
 WHERE title LIKE '%Claude''s labels%';

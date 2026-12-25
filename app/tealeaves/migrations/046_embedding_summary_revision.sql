-- Each conversation's vector records the summary it was made from (#278). A summary written again from the same
-- messages (a new reader model or prompt) is a new findings row with the same session, so a vector without this was
-- taken for the new text: Ask ranked by the old text and cited the new one, and the indexer never made it again.
-- Readers now use a vector only while its summary is the current one; the indexer makes a new one when it isn't.
-- Deleting the summary deletes its vector.
ALTER TABLE embeddings ADD COLUMN finding_id bigint REFERENCES findings(id) ON DELETE CASCADE;
CREATE INDEX embeddings_finding ON embeddings (finding_id);

-- A vector made after the current summary was written was made from it. Any other is left without a summary, so it
-- is made again by the next indexing, and searches leave it out until then.
UPDATE embeddings e SET finding_id = f.id
FROM findings f
WHERE e.scope = 'session' AND f.session_id = e.ref_id AND f.kind = 'summary' AND f.superseded_by IS NULL
  AND e.created_at >= f.created_at;

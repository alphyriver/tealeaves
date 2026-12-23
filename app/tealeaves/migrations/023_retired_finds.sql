-- A saved find can be retired from the Privacy page (#132): it is no longer replaced in every later text, while a
-- check that finds it again still replaces it there. Nothing is deleted, so stand-ins already sent keep their meaning.
ALTER TABLE pseudonyms ADD COLUMN retired_at timestamptz;

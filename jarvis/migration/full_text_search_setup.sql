CREATE EXTENSION unaccent SCHEMA rag;

-- function to turn unaccent from stable to immutable 
-- so that we can use unaccent in index
-- immutable: the same input must return the same output all the time
CREATE OR REPLACE FUNCTION rag.immutable_unaccent(text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
AS $$ SELECT rag.unaccent('rag.unaccent', $1) $$;




CREATE INDEX CONCURRENTLY idx_vector_fts
ON rag.vector_table
USING gin (
  to_tsvector('simple',
    rag.immutable_unaccent(coalesce(title, '') || ' ' || coalesce(job_description_chunk, '')))
);
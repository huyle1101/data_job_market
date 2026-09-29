CREATE EXTENSION unaccent SCHEMA rag;

-- function to turn unaccent from stable to immutable 
-- so that we can use unaccent in index
CREATE OR REPLACE FUNCTION rag.immutable_unaccent(text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
AS $$ SELECT rag.unaccent('rag.unaccent', $1) $$;

-- immutable: the same input must return the same output all the time
CREATE SCHEMA rag;

CREATE TABLE rag.vector_table (
    id SERIAL PRIMARY KEY,
    job_id CHAR(35) NOT NULL REFERENCES main.job(job_id) ON DELETE CASCADE ON UPDATE CASCADE,
    chunk_index INT NOT NULL,
    job_description_chunk TEXT NOT NULL,
    embedding VECTOR(3072),
    title TEXT,
    job_url VARCHAR(500),
    company_name VARCHAR(200),
    city_name TEXT,
    industry_name VARCHAR(100),
    seniority_level TEXT,
    education_level TEXT,
    employment_type TEXT,
    work_type TEXT,
    skill_names TEXT[], 
    min_salary INT,
    max_salary INT,
    salary_currency TEXT,
    salary_unit_text TEXT,
    is_salary_disclosed BOOLEAN,
    min_months_of_experience FLOAT,
    max_months_of_experience FLOAT,
    posted_date DATE,
    due_date DATE,
    inserted_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (job_id, chunk_index)
);


CREATE TABLE IF NOT EXISTS rag.etl_watermark (
    pipeline_name    TEXT PRIMARY KEY DEFAULT 'data_job_market',
    last_inserted_at TIMESTAMPTZ NOT NULL
);

ALTER TABLE rag.vector_table 
ALTER COLUMN embedding TYPE halfvec(3072);

CREATE INDEX hnsw_index ON rag.vector_table 
USING hnsw (embedding halfvec_cosine_ops)
WITH (m = 16, ef_construction = 64);
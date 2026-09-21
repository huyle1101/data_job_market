CREATE SCHEMA rag;

CREATE TABLE rag.vector_table(
	job_id CHAR(35) PRIMARY KEY REFERENCES main.job(job_id) ON DELETE CASCADE ON UPDATE CASCADE,
    job_description text NOT NULL, -- content column used for embeding model and as prompt for LLM to generate answer
    embedding vector(3072),
    title text,
    company_name varchar(200),
    city_name text,
    industry_name varchar(100),
    seniority_level text,
    employment_type text,
    work_type text,
    min_salary int,
    max_salary int,
    is_salary_disclosed boolean,
    min_months_of_experience float,
    posted_date date,
    inserted_at timestamptz DEFAULT now()
)

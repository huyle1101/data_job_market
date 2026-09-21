CREATE SCHEMA rag;

CREATE TABLE vector_table(
	id SERIAL PRIMARY KEY,
	job_id CHAR(35) REFERENCES main.job(job_id) NOT NULL
	
    job_description text NOT NULL, -- content column used for embeding model and as prompt for LLM to generate answer
    embedding vector(1536),
    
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
		
);

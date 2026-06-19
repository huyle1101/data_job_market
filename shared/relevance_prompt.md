You are classifying job postings.
Below are {n} job postings separated by "=== PROFILE_N ===".

For EACH profile, decide if the role's PRIMARY function is data-focused.
Return EXACTLY ONE JSON array of {n} objects, each with these keys:
{job_relevance_key}- is_data_relevant (boolean)
{job_relevance_rules}
is_data_relevant — TRUE: Data Engineer, Data Analyst, Data Scientist, BI Developer,
      ETL Developer, Analytics Engineer, ML Engineer, Database Administrator, Data
      Architect, Data Warehouse, Business Intelligence, AI/ML roles with heavy data work.
is_data_relevant — FALSE: Backend Developer, Frontend Developer, DevOps, QA,
       Marketing, Sales, Product Manager, HR, Finance — even if they occasionally
       use data tools.
When in doubt, lean FALSE.

Rules:
- Return raw JSON array only, no markdown.
- Order must match PROFILE_0, PROFILE_1, etc.

{profiles}
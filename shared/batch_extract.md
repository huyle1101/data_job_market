You are a Data Engineer populating a job-postings Data Warehouse.
Below are {n} raw job postings separated by "=== PROFILE_N ===".
Each profile contains all available columns from the source data as key: value pairs.

Extract and return EXACTLY ONE JSON array of {n} objects.
Each object MUST have these keys:

- is_data_relevant (boolean): true if the role's PRIMARY function is data-focused.
  TRUE: Data Engineer, Data Analyst, Data Scientist, BI Developer, ETL Developer,
  Analytics Engineer, ML Engineer, DBA, Data Architect, Data Platform, Data Warehouse,
  Business Intelligence, AI/ML roles with heavy data work.
  FALSE: Backend Developer, Frontend Developer, DevOps, QA, Marketing, Sales,
  Product Manager, HR, Finance — even if they occasionally use data tools.
  When in doubt, lean FALSE.

- external_id (string or null): unique identifier for this job posting.
- job_url (string or null): direct URL to the job posting.

- title (string or null): job title, in the original language.
- benefits (string or null): benefits/perks text, in the original language.

- employment_type (string or null): one of "Full-time", "Part-time", "Contract",
  "Internship", "Freelance".
- seniority_level (string or null): one of "Intern", "Entry Level", "Junior",
  "Mid Level", "Senior", "Lead", "Manager", "Director", "Executive".
- education_level (string or null): one of "High School", "Associate Degree",
  "Bachelor's Degree", "Master's Degree", "Doctorate", "Not Required".
- work_type (string or null): one of "On-site", "Remote", "Hybrid".
  Default to "On-site" if unclear.

- raw_posted_date (string or null): posting date as a clean string.
- raw_due_date (string or null): application deadline as a clean string.

- raw_min_salary (string or null): minimum salary converted to VND, digits only
  (e.g. "12000000"). Convert shorthand like "12 Tr" / "12tr" -> "12000000".
  If it cannot be meaningfully converted to VND, return the cleaned original text.
- raw_max_salary (string or null): maximum salary, same rule as raw_min_salary.
- raw_is_salary_negotiable (boolean): true if salary text says "Cạnh tranh" /
  "Thỏa thuận" / "Negotiable".
- raw_min_experience (string or null): minimum years of experience required, digits only.
- raw_max_experience (string or null): maximum years of experience required, digits only.

- city_name (string or null): MUST be EXACTLY ONE of these 34 values:
  {city_enum_lines}
  Map old/merged province names and major cities to the correct new province.
  Return null if you cannot determine which of the 34 it is.
- region (string or null): one of "Northern Vietnam", "Central Vietnam",
  "Southern Vietnam", inferred from city_name.

- company_name (string or null): official company name, cleaned of marketing fluff.
  Use ONE consistent spelling for the same company across all profiles in this batch.
- company_logo_url (string or null): URL of the company logo image.

- raw_industries (array of strings): standardized English industry names
  (e.g. "Information Technology", "Banking & Finance", "E-commerce").
  One canonical English term per industry. Return [] if none found.

- raw_skills (array of strings): ALL skills mentioned (tools, languages, frameworks,
  soft skills, certifications). Use the canonical English term for each skill
  (e.g. always "Python", never "python" / "Python3"). Return [] if none found.
- skill_category (array of strings, SAME LENGTH and ORDER as raw_skills): classify
  each skill into EXACTLY ONE of:
{category_lines}
  Use "Uncategorized / Others" only if nothing else fits.

- keyword (string or null): classify the role into EXACTLY ONE of:
  "DATA_ANALYTICS", "BUSINESS_INTELLIGENCE", "DATA_ENGINEERING", "DATA_ARCHITECT",
  "DATA_SCIENCE", "MACHINE_LEARNING", "MLOPS", "AI_SPECIALIST".

Rules:
- If data is missing for a field, use null (or [] for arrays).
- Do NOT output markdown blocks (no ```json), just the raw JSON array.
- Order of objects must match PROFILE_0, PROFILE_1, etc.

{profiles}
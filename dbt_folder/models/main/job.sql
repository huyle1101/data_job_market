{{ config(
    materialized='incremental',
    unique_key='job_id'
) }}

WITH source_jobs AS (
    SELECT
        s.*,
        TRIM(p.platform_id) AS platform_id,
        TRIM(p.platform_id) || MD5(TRIM(s.external_id)) AS job_id,
        ROW_NUMBER() OVER (
            PARTITION BY TRIM(p.platform_id), TRIM(s.external_id)
            ORDER BY
                s.extracted_at DESC NULLS LAST, -- null values at the end
                s.inserted_at DESC NULLS LAST,
                s.staging_id DESC
        ) AS row_num
    FROM {{ source('staging', 'stg_jobs') }} s
    INNER JOIN {{ ref('platform') }} p
        ON LOWER(TRIM(s.platform)) = LOWER(TRIM(p.platform_name))
    WHERE s.external_id IS NOT NULL
      AND TRIM(s.external_id) <> ''
      AND s.title IS NOT NULL
      AND TRIM(s.title) <> ''
),

deduplicated_jobs AS (
    SELECT *
    FROM source_jobs
    WHERE row_num = 1
),

resolved_jobs AS (
    SELECT
        s.job_id,
        TRIM(s.external_id) AS external_id,
        NULLIF(TRIM(s.job_url), '') AS job_url,
        TRIM(s.title) AS title,
        COALESCE(NULLIF(TRIM(s.employment_type::TEXT), ''), 'Full-time') AS employment_type,
        COALESCE(NULLIF(TRIM(s.seniority_level::TEXT), ''), 'Mid Level') AS seniority_level,
        COALESCE(NULLIF(TRIM(s.education_level::TEXT), ''), 'Bachelor''s Degree') AS education_level,
        posted_date.date_key AS posted_date_key,
        due_date.date_key AS due_date_key,
        s.min_salary,
        s.max_salary,
        s.min_salary IS NOT NULL
            AND s.max_salary IS NOT NULL AS is_salary_disclosed,
        CASE
            WHEN s.min_salary IS NULL AND s.max_salary IS NULL THEN NULL
            ELSE NULLIF(TRIM(s.salary_currency::TEXT), '')
        END AS salary_currency,
        CASE
            WHEN s.min_salary IS NULL AND s.max_salary IS NULL THEN NULL
            ELSE NULLIF(TRIM(s.salary_unit_text::TEXT), '')
        END AS salary_unit_text,
        s.min_experience * 12.0 AS min_months_of_experience,
        s.max_experience * 12.0 AS max_months_of_experience,
        COALESCE(NULLIF(TRIM(s.work_type::TEXT), ''), 'On-site') AS work_type,
        COALESCE(NULLIF(TRIM(s.keyword::TEXT), ''), 'Others') AS keyword,
        s.platform_id,
        c.company_id,
        i.industry_id,
        s.scraped_at,
        s.extracted_at,
        s.inserted_at
    FROM deduplicated_jobs s

    INNER JOIN {{ ref('company') }} c
        ON TRIM(c.platform_id) = s.platform_id
       AND COALESCE(
            NULLIF(TRIM(c.external_company_id), ''),
            LOWER(TRIM(c.company_name))
        ) = COALESCE(
            NULLIF(TRIM(s.external_company_id), ''),
            LOWER(TRIM(s.company_name))
        )

    INNER JOIN {{ ref('industry') }} i
        ON LOWER(TRIM(i.industry_name)) = LOWER(TRIM(s.industry))
       AND LOWER(TRIM(i.industry_category::TEXT))
            = LOWER(TRIM(s.industry_category::TEXT))

    INNER JOIN {{ ref('date') }} posted_date
        ON posted_date.date_key = s.posted_date_key

    LEFT JOIN {{ ref('date') }} due_date
        ON due_date.date_key = s.due_date_key
)

SELECT
    job_id::CHAR(35) AS job_id,
    external_id::VARCHAR(25) AS external_id,
    job_url::VARCHAR(500) AS job_url,
    title::TEXT AS title,
    employment_type::VARCHAR(200) AS employment_type,
    seniority_level::VARCHAR(200) AS seniority_level,
    education_level::VARCHAR(200) AS education_level,
    posted_date_key::INTEGER AS posted_date_key,
    due_date_key::INTEGER AS due_date_key,
    min_salary::INTEGER AS min_salary,
    max_salary::INTEGER AS max_salary,
    is_salary_disclosed::BOOLEAN AS is_salary_disclosed,
    salary_currency::VARCHAR(200) AS salary_currency,
    salary_unit_text::VARCHAR(200) AS salary_unit_text,
    min_months_of_experience::DOUBLE PRECISION AS min_months_of_experience,
    max_months_of_experience::DOUBLE PRECISION AS max_months_of_experience,
    work_type::VARCHAR(200) AS work_type,
    keyword::VARCHAR(200) AS keyword,
    platform_id::CHAR(3) AS platform_id,
    company_id::CHAR(35) AS company_id,
    industry_id::INTEGER AS industry_id,
    scraped_at,
    extracted_at,
    inserted_at
FROM resolved_jobs
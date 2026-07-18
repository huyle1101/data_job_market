{{ config(
    materialized='incremental',
    unique_key='job_id'
) }}

WITH source_ranked AS (
    SELECT
        j.job_id,
        s.job_description,
        s.benefits,
        ROW_NUMBER() OVER (
            PARTITION BY j.job_id
            ORDER BY
                s.extracted_at DESC NULLS LAST,
                s.inserted_at DESC NULLS LAST,
                s.staging_id DESC
        ) AS row_num
    FROM {{ source('staging', 'stg_jobs') }} s

    -- since source table doesn't have job_id, we need to use platform and external_id to join with job table to get job_id
    INNER JOIN {{ ref('platform') }} p
        ON LOWER(TRIM(s.platform)) = LOWER(TRIM(p.platform_name))
    INNER JOIN {{ ref('job') }} j
        ON TRIM(j.platform_id) = TRIM(p.platform_id)
       AND TRIM(j.external_id) = TRIM(s.external_id)
    
    WHERE s.external_id IS NOT NULL
      AND TRIM(s.external_id) <> ''
),

resolved_job_details AS (
    SELECT
        job_id,
        NULLIF(TRIM(job_description), '') AS job_description,
        NULLIF(TRIM(benefits), '') AS benefits
    FROM source_ranked
    WHERE row_num = 1
),

changed_job_details AS (
    SELECT s.*
    FROM resolved_job_details s

    {% if is_incremental() %}
    LEFT JOIN {{ this }} t
        ON t.job_id = s.job_id
    WHERE t.job_id IS NULL
       OR t.job_description IS DISTINCT FROM s.job_description
       OR t.benefits IS DISTINCT FROM s.benefits
    {% endif %}
)

SELECT
    job_id::CHAR(35) AS job_id,
    job_description::TEXT AS job_description,
    benefits::TEXT AS benefits
FROM changed_job_details
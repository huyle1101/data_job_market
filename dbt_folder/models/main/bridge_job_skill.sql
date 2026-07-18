{{ config(
    materialized='incremental',
    incremental_strategy='append'
) }}

WITH resolved_job_skill AS (
    SELECT
        j.job_id,
        sk.skill_id,
        s.proficiency_level[idx.position] AS proficiency_level,
        ROW_NUMBER() OVER (
            PARTITION BY j.job_id, sk.skill_id
            ORDER BY idx.position
        ) AS row_num
    FROM {{ source('staging', 'stg_jobs') }} s

    INNER JOIN {{ ref('platform') }} p
        ON LOWER(TRIM(s.platform)) = LOWER(TRIM(p.platform_name))

    INNER JOIN {{ ref('job') }} j
        ON TRIM(j.platform_id) = TRIM(p.platform_id)
       AND TRIM(j.external_id) = TRIM(s.external_id)

    CROSS JOIN LATERAL GENERATE_SUBSCRIPTS(s.skills, 1) AS idx(position) -- only returns the index, 1 means 1D array
    -- ORDINALITY returns both the value and the index 

    INNER JOIN {{ ref('skills') }} sk
        ON LOWER(TRIM(sk.skill_name))
         = LOWER(TRIM(s.skills[idx.position])) -- join based on 
       AND LOWER(TRIM(sk.skill_category::TEXT))
         = LOWER(TRIM(s.skill_category[idx.position]::TEXT))
    
    /*

    part of virtual table created by above join statements (there are many other columns in this table too)

    | job_id | position | s.skills[idx.position] | s.skill_proficiency[idx.position] |
    |--------|----------|------------|-----------------|
    | Job A  | 1        | 'Python'   | 'Advanced'  |
    | Job A  | 2        | 'SQL'      | 'Advanced'      |
    */

    WHERE s.external_id IS NOT NULL
      AND TRIM(s.external_id) <> ''
      AND s.skills[idx.position] IS NOT NULL
      AND TRIM(s.skills[idx.position]) <> ''
      AND s.proficiency_level[idx.position] IS NOT NULL
),

-- not use DISTINCT to dedup since we want to keep the first occurrence of each (job_id, skill_id) pair based on the order of proficiency_level array
deduplicated_job_skill AS (
    SELECT
        job_id,
        skill_id,
        proficiency_level
    FROM resolved_job_skill
    WHERE row_num = 1
),

new_job_skill AS (
    SELECT s.*
    FROM deduplicated_job_skill s

    {% if is_incremental() %}
    LEFT JOIN {{ this }} t
        ON TRIM(t.job_id) = TRIM(s.job_id)
       AND t.skill_id = s.skill_id
    WHERE t.job_id IS NULL
    {% endif %}
)

SELECT
    job_id::CHAR(35) AS job_id,
    skill_id::INTEGER AS skill_id,
    proficiency_level::VARCHAR(200) AS proficiency_level
FROM new_job_skill
{{ config(
    materialized='incremental',
    unique_key=['skill_name', 'skill_category']
) }}

WITH source_skills AS (
    SELECT DISTINCT
        TRIM(u.skill_name) AS skill_name,
        TRIM(s.skill_category[u.position]) AS skill_category -- map skill_name position to skill_category array to get the corresponding skill_category

    FROM {{ source('staging', 'stg_jobs') }} s
    CROSS JOIN LATERAL UNNEST(s.skills) -- LATERAL allows UNNEST to reference columns of table in the FROM clause
        WITH ORDINALITY AS u(skill_name, position) 
    /*
    ['Python', 'SQL'] -> skill_name: 'Python', position: 1
    ['Python', 'SQL'] -> skill_name: 'SQL', position: 2
    */

    /*
    CROSS JOIN result
    | s.job_id | s.skills          | s.skill_category         | u.skill_name | u.position |
    |----------|-------------------|--------------------------|--------------|------------|
    | 101      | ['Python', 'SQL'] | ['Language', 'Database'] | 'Python'     | 1          |
    | 101      | ['Python', 'SQL'] | ['Language', 'Database'] | 'SQL'        | 2          |
    */

    WHERE u.skill_name IS NOT NULL
      AND TRIM(u.skill_name) <> ''
      AND s.skill_category[u.position] IS NOT NULL
      AND TRIM(s.skill_category[u.position]) <> ''
),

new_skills AS (
    SELECT s.*
    FROM source_skills s

    {% if is_incremental() %}
    LEFT JOIN {{ this }} t
        ON LOWER(TRIM(t.skill_name)) = LOWER(s.skill_name)
       AND LOWER(TRIM(t.skill_category::TEXT)) = LOWER(s.skill_category)
    WHERE t.skill_id IS NULL
    {% endif %}
),

numbered_skills AS (
    SELECT
        CAST(
            {% if is_incremental() %}
            COALESCE((SELECT MAX(skill_id) FROM {{ this }}), 0)
            {% else %}
            0
            {% endif %}
            + ROW_NUMBER() OVER (
                ORDER BY LOWER(skill_name), LOWER(skill_category)
            )
            AS INTEGER
        ) AS skill_id,
        skill_name,
        skill_category
    FROM new_skills
)

SELECT
    skill_id::INTEGER,
    skill_name::VARCHAR(200),
    skill_category::VARCHAR(200)
FROM numbered_skills